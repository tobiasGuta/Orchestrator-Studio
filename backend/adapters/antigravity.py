from __future__ import annotations

import asyncio
import contextlib
import json
import pathlib
import re
from typing import Any

from ..adaptive import check_dispatch
from ..config import (
    OrchestratorConfig,
    RoleConfig,
    build_sanitized_env,
    check_antigravity_zero_overage,
)
from ..knowledge import event_text, final_object
from ..proc import (
    drain_stderr,
    get_pgid,
    iter_ndjson_safe,
    reap_process_group,
    spawn_cli_worker,
)
from .base import EventCallback, SessionCallback, TokenUsage, WorkerOutcome

DURATION_RE = re.compile(
    r"Resets in\s+(?:(?P<d>\d+)d)?\s*(?:(?P<h>\d+)h)?\s*(?:(?P<m>\d+)m)?\s*(?:(?P<s>\d+)s)?",
    re.IGNORECASE,
)


def parse_agy_reset_duration_seconds(text: str) -> int | None:
    m = DURATION_RE.search(text or "")
    if not m:
        return None
    days = int(m.group("d") or 0)
    hours = int(m.group("h") or 0)
    mins = int(m.group("m") or 0)
    secs = int(m.group("s") or 0)
    total = days * 86400 + hours * 3600 + mins * 60 + secs
    return total if total > 0 else None


def classify_agy_stderr_error(
    agy_errors: list[dict[str, Any]],
    stderr_lines: list[str],
    exit_code: int,
) -> tuple[str, str, int | None]:
    if exit_code == 3 and "resource_exhausted" in json.dumps(agy_errors).lower():
        msg = next(
            str(e.get("short_error") or e) for e in agy_errors if "resource_exhausted" in str(e).lower()
        )
        return "QUOTA_EXHAUSTED", msg, parse_agy_reset_duration_seconds(msg)
    for err in agy_errors:
        status = str(err.get("status", "")).upper()
        short = str(err.get("short_error", ""))
        code = err.get("error_code")
        if status == "RESOURCE_EXHAUSTED" or "individual quota reached" in short.lower() or code == 429:
            return (
                "QUOTA_EXHAUSTED",
                short or "Antigravity quota exhausted",
                parse_agy_reset_duration_seconds(short),
            )
        if status in ("DEADLINE_EXCEEDED", "UNAVAILABLE") or code in (
            500,
            502,
            503,
            504,
        ):
            return ("OVERLOAD", short or status, None)

    joined = "\n".join(stderr_lines[-20:])
    if exit_code == 3 and (
        "resource_exhausted" in joined.lower() or "individual quota reached" in joined.lower()
    ):
        return ("QUOTA_EXHAUSTED", joined, parse_agy_reset_duration_seconds(joined))
    if exit_code == 3 and "deadline_exceeded" in joined.lower():
        return ("OVERLOAD", joined, None)
    return ("HARD_ERROR", joined or f"agy exited with code {exit_code}", None)


def build_agy_settings(worktree_path: str, sandbox: str, enable_sandbox: bool) -> dict[str, Any]:
    abs_wt = str(pathlib.Path(worktree_path).resolve())
    if sandbox == "read-only":
        return {
            "agentMode": "",
            "toolPermission": "request-review",
            "permissions": {
                "allow": [
                    "command(git status)",
                    "command(git diff)",
                    "command(git log)",
                    "command(git show)",
                ]
            },
            "trustedWorkspaces": [abs_wt],
            "useG1Credits": False,
        }

    return {
        "agentMode": "auto",
        "enableTerminalSandbox": enable_sandbox,
        "toolPermission": "proceed-in-sandbox" if enable_sandbox else "always-proceed",
        "trustedWorkspaces": [abs_wt],
        "useG1Credits": False,
        "permissions": {
            "allow": [
                "command(pytest)",
                "command(python)",
                "command(python3)",
                "command(npm test)",
                "command(git diff)",
                "command(git status)",
            ],
            "deny": [
                "command(git push)",
                "command(git stash)",
                "command(git clean)",
                "command(git reset)",
                "command(rm -rf /)",
                "command(rm -rf ~)",
                "command(regex:git push .*(--force|-f|--force-with-lease).*)",
            ],
        },
    }


def _diff_agy_usage(prev: dict[str, int], curr: dict[str, int]) -> TokenUsage:
    inp = max(0, int(curr.get("input_tokens", 0)) - int(prev.get("input_tokens", 0)))
    out = max(0, int(curr.get("output_tokens", 0)) - int(prev.get("output_tokens", 0)))
    think = max(0, int(curr.get("thinking_tokens", 0)) - int(prev.get("thinking_tokens", 0)))
    cache = max(0, int(curr.get("cache_read_tokens", 0)) - int(prev.get("cache_read_tokens", 0)))
    return TokenUsage(
        input_tokens=inp,
        cache_read_tokens=cache,
        output_tokens=out,
        thinking_tokens=think,
        total_tokens=inp + out,
    )


class AgyResidentWorker:
    def __init__(
        self,
        binary: str,
        model: str,
        effort: str,
        sandbox: str,
        enable_sandbox: bool,
        worktree_path: str,
        log_file: str,
        resume_conversation_id: str | None = None,
        schema_path: pathlib.Path | None = None,
        evidence_only: bool = False,
    ):
        self.schema_path = schema_path
        self.evidence_only = evidence_only
        self.binary = binary
        self.model = model
        self.effort = effort
        self.sandbox = sandbox
        self.enable_sandbox = enable_sandbox
        self.worktree_path = str(pathlib.Path(worktree_path).resolve())
        self.log_file = log_file
        self.conversation_id = resume_conversation_id
        self.proc: asyncio.subprocess.Process | None = None
        self._stderr_task: asyncio.Task[tuple[list[str], list[dict[str, Any]]]] | None = None
        self._stdout_iter = None
        self._prev_usage: dict[str, int] = {}
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        if self.proc is not None and self.proc.returncode is None:
            return

        settings = build_agy_settings(self.worktree_path, self.sandbox, self.enable_sandbox)
        if self.evidence_only:
            if self.sandbox != "read-only" or not self.schema_path:
                raise ValueError("Evidence review requires read-only structured output")
            settings["permissions"] = {"allow": [], "deny": ["command(regex:.*)"]}
        settings_json = json.dumps(settings)
        cmd: list[str] = [
            self.binary,
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--model",
            self.model,
            *(["--effort", self.effort] if self.effort and self.effort != "default" else []),
            "--add-dir",
            self.worktree_path,
            "--disable-slash-commands",
            "--settings",
            settings_json,
            "--log-file",
            self.log_file,
        ]
        if self.schema_path:
            cmd.extend(["--json-schema", str(self.schema_path.resolve())])
        if self.enable_sandbox and self.sandbox == "workspace-write":
            cmd.append("--sandbox")
        if self.conversation_id:
            cmd.extend(["--conversation", self.conversation_id])

        check_dispatch()
        self.proc = await spawn_cli_worker(cmd, cwd=self.worktree_path, env=build_sanitized_env())
        self._stderr_task = asyncio.create_task(drain_stderr(self.proc.stderr))
        assert self.proc.stdout is not None
        self._stdout_iter = iter_ndjson_safe(self.proc.stdout)

    async def send_turn(
        self,
        prompt: str,
        timeout_sec: float,
        on_event: EventCallback,
        on_session_id: SessionCallback,
    ) -> WorkerOutcome:
        async with self._lock:
            RoleConfig(
                provider="antigravity",
                model=self.model,
                effort=self.effort,
                sandbox=self.sandbox,
            )
            ok, issues = check_antigravity_zero_overage()
            if not ok:
                await self.close()
                return WorkerOutcome(
                    status="HARD_ERROR",
                    error_message="Zero-overage check failed: " + ", ".join(issues),
                )
            try:
                async with asyncio.timeout(timeout_sec):
                    outcome = await self._turn(prompt, on_event, on_session_id)
            except TimeoutError:
                outcome = WorkerOutcome(
                    status="OVERLOAD",
                    external_session_id=self.conversation_id,
                    error_message="Antigravity timed out",
                )
            except BaseException:
                await self.close()
                raise
            if self.schema_path or outcome.status != "SUCCESS":
                await self.close()
            return outcome

    async def _turn(self, prompt, on_event, on_session_id):
        check_dispatch()
        await self.start()
        check_dispatch()
        assert self.proc is not None and self.proc.stdin is not None and self._stdout_iter is not None

        frame = {"event": "user", "message": {"content": prompt}}
        write_failed = False
        try:
            self.proc.stdin.write((json.dumps(frame) + "\n").encode())
            await self.proc.stdin.drain()
            if self.schema_path:
                self.proc.stdin.close()

        except (BrokenPipeError, ConnectionResetError):
            write_failed = True

        turn_had_fresh_error = write_failed
        result_obj: dict[str, Any] | None = None

        turn_usage = TokenUsage()

        async def _consume_turn() -> None:
            nonlocal turn_had_fresh_error, result_obj, turn_usage
            async for ev in self._stdout_iter:
                ev_type = ev.get("event")
                if ev_type == "init":
                    cid = ev.get("conversation_id")
                    if cid:
                        self.conversation_id = cid
                        await on_session_id(cid, self.proc.pid, get_pgid(self.proc))
                    await on_event(
                        "worker_init",
                        {
                            "engine": "antigravity",
                            "conversation_id": cid,
                            "init": ev.get("init"),
                        },
                    )
                elif ev_type == "step_update":
                    su = ev.get("step_update", {})
                    stype = su.get("step_type")
                    if stype == "error_message" or (
                        self.evidence_only and (su.get("tool_name") or stype == "tool")
                    ):
                        turn_had_fresh_error = True
                    await on_event(
                        "step_update",
                        {
                            "engine": "antigravity",
                            "step_type": stype,
                            "state": su.get("state"),
                            "tool_name": su.get("tool_name"),
                            "text_delta": event_text(su.get("text_delta")),
                            "duration_seconds": su.get("duration_seconds"),
                        },
                    )
                elif ev_type == "result":
                    result_obj = ev.get("result", {})
                    cid = result_obj.get("conversation_id")
                    if cid:
                        self.conversation_id = cid
                        await on_session_id(cid, self.proc.pid, get_pgid(self.proc))
                    raw_usage = result_obj.get("usage")
                    if raw_usage:
                        turn_usage = _diff_agy_usage(self._prev_usage, raw_usage)
                        self._prev_usage = dict(raw_usage)
                        await on_event("usage_reported", {"engine": "antigravity", "usage": turn_usage.to_dict()})
                    if not self.schema_path:
                        return
                else:
                    await on_event("raw_event", {"engine": "antigravity", "event": ev})

        await _consume_turn()
        rc = self.proc.returncode
        lines, errors = [], []
        if not result_obj or self.schema_path or rc is not None:
            rc = await self.proc.wait()
            lines, errors = await self._stderr_task
            # Stderr includes diagnostics from earlier turns and internal retries.
            if rc or not result_obj:
                status, msg, reset = classify_agy_stderr_error(errors, lines, rc)
                return WorkerOutcome(
                    status=status,
                    external_session_id=self.conversation_id,
                    error_message=msg,
                    usage=turn_usage,
                    reset_after_seconds=reset,
                    exit_code=rc,
                )

        status_str = str(result_obj.get("status", "")).upper()
        response_text = str(result_obj.get("response") or "")
        structured = result_obj.get("structured_output")
        finished_reason = result_obj.get("finished_reason")
        denied = result_obj.get("denied_actions") or []

        if self.schema_path and structured is None:
            with contextlib.suppress(json.JSONDecodeError):
                structured = json.loads(response_text)
        if status_str != "SUCCESS" or turn_had_fresh_error or finished_reason == "print_timeout":
            error = str(
                result_obj.get("error") or result_obj.get("message") or finished_reason or status_str
            )
            details = f"{status_str} {error} {result_obj.get('error_code', '')}".lower()
            status = "HARD_ERROR"
            if re.search(
                r"resource_exhausted|quota_exhausted|individual quota reached|quota exceeded|\b429\b",
                details,
            ):
                status = "QUOTA_EXHAUSTED"
            elif finished_reason == "print_timeout" or re.search(
                r"deadline_exceeded|unavailable|overload|\b5[0-9]{2}\b", details
            ):
                status = "OVERLOAD"
            elif status_str != "SUCCESS" and errors:
                # Only use stderr as a fallback for an unclassified failed result.
                status, diagnostic, _ = classify_agy_stderr_error(errors, lines, rc)
                error = diagnostic or error
            return WorkerOutcome(
                status=status,
                external_session_id=self.conversation_id,
                usage=turn_usage,
                error_message=error,
                reset_after_seconds=parse_agy_reset_duration_seconds(error),
                denied_actions=denied,
            )

        if denied:
            return WorkerOutcome(
                status="HARD_ERROR",
                response_text=response_text,
                external_session_id=self.conversation_id,
                usage=turn_usage,
                error_message=f"Headless policy blocked required actions: {denied}",
                denied_actions=denied,
            )

        if not structured and (self.schema_path or not response_text.strip()):
            return WorkerOutcome(
                status="HARD_ERROR",
                external_session_id=self.conversation_id,
                usage=turn_usage,
                error_message="Fail-closed guard: Antigravity emitted empty response with status=SUCCESS (#902)",
            )

        return WorkerOutcome(
            status="SUCCESS",
            response_text=response_text,
            structured_output=structured if structured is not None or self.schema_path else final_object(response_text),
            external_session_id=self.conversation_id,
            usage=turn_usage,
            exit_code=rc,
        )

    async def finish(self, outcome):
        """A resident turn is provisional until the stream exits cleanly."""
        if self.proc is None:
            if outcome.status == "SUCCESS" and outcome.exit_code != 0:
                outcome.status = "HARD_ERROR"
                outcome.error_message = "Antigravity closed without a confirmed exit code"
            return outcome
        try:
            async with asyncio.timeout(10):
                self.proc.stdin.close()
                async for _ in self._stdout_iter:
                    pass
                rc = await self.proc.wait()
                lines, errors = await self._stderr_task
                outcome.exit_code = rc
                if rc:
                    outcome.status, outcome.error_message, outcome.reset_after_seconds = (
                        classify_agy_stderr_error(errors, lines, rc)
                    )
        except TimeoutError:
            outcome.status = "OVERLOAD"
            outcome.error_message = "Antigravity did not exit after stdin closed"
        finally:
            await self.close()
        return outcome

    async def close(self) -> None:
        if self.proc is not None:
            try:
                if self.proc.stdin and not self.proc.stdin.is_closing():
                    self.proc.stdin.close()
            except Exception:
                pass
            await reap_process_group(self.proc, grace_sec=2.0)
            self.proc = None
        if self._stderr_task is not None:
            self._stderr_task.cancel()
            await asyncio.gather(self._stderr_task, return_exceptions=True)
            self._stderr_task = None


class AntigravityAdapter:
    def __init__(self, cfg: OrchestratorConfig, log_dir: pathlib.Path):
        self.cfg = cfg
        self.log_dir = log_dir
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._workers: dict[str, AgyResidentWorker] = {}

    async def run_structured_plan(
        self,
        run_id: str,
        worktree_path: str,
        model: str,
        effort: str,
        prompt: str,
        schema_path: pathlib.Path,
        on_event: EventCallback,
        on_session_id: SessionCallback,
        resume_conversation_id=None,
        evidence_only=False,
    ) -> WorkerOutcome:
        worker = AgyResidentWorker(
            self.cfg.providers.antigravity.binary,
            model,
            effort,
            "read-only",
            False,
            worktree_path,
            str(self.log_dir / f"agy-plan-{run_id}.log"),
            resume_conversation_id,
            schema_path,
            evidence_only=evidence_only,
        )
        return await worker.send_turn(prompt, self.cfg.policy.turn_timeout_sec, on_event, on_session_id)

    async def execute_step(
        self,
        run_id: str,
        step_id: str,
        worktree_path: str,
        model: str,
        effort: str,
        sandbox: str,
        prompt: str,
        resume_conversation_id: str | None,
        on_event: EventCallback,
        on_session_id: SessionCallback,
    ) -> WorkerOutcome:
        worker_key = f"{run_id}:{step_id}:{model}:{effort}:{sandbox}"
        for key in list(self._workers):
            if key.startswith(f"{run_id}:{step_id}:") and key != worker_key:
                await self.close_worker(key)
        worker = self._workers.get(worker_key)
        if worker is None or (worker.proc is not None and worker.proc.returncode is not None):
            await self.close_worker(worker_key)
            log_file = str(self.log_dir / f"agy-{run_id}-{step_id}.log")
            worker = AgyResidentWorker(
                binary=self.cfg.providers.antigravity.binary,
                model=model,
                effort=effort,
                sandbox=sandbox,
                enable_sandbox=self.cfg.providers.antigravity.enable_sandbox,
                worktree_path=worktree_path,
                log_file=log_file,
                resume_conversation_id=resume_conversation_id,
            )
            self._workers[worker_key] = worker

        outcome = await worker.send_turn(
            prompt=prompt,
            timeout_sec=self.cfg.policy.turn_timeout_sec,
            on_event=on_event,
            on_session_id=on_session_id,
        )
        if outcome.status != "SUCCESS":
            await self.close_worker(worker_key)
        elif not self.cfg.providers.antigravity.keep_session_warm:
            return await self.finish_step(run_id, step_id, outcome)
        return outcome

    async def finish_step(self, run_id, step_id, outcome):
        for key in list(self._workers):
            if key.startswith(f"{run_id}:{step_id}:"):
                return await self._workers.pop(key).finish(outcome)
        return outcome

    async def close_worker(self, worker_key: str) -> None:
        w = self._workers.pop(worker_key, None)
        if w:
            await w.close()

    async def close_run_workers(self, run_id: str) -> None:
        keys = [k for k in self._workers if k.startswith(f"{run_id}:")]
        for k in keys:
            await self.close_worker(k)

    async def close_all(self) -> None:
        for k in list(self._workers.keys()):
            await self.close_worker(k)
