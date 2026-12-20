from __future__ import annotations

import asyncio
import json
import pathlib

from ..adaptive import check_dispatch
from ..config import OrchestratorConfig, RoleConfig, build_sanitized_env
from ..knowledge import event_text, final_object
from ..proc import (
    drain_stderr,
    finish_worker,
    get_pgid,
    iter_ndjson_safe,
    reap_process_group,
    spawn_cli_worker,
)
from ..worktree import worktree_fingerprint
from .base import EventCallback, SessionCallback, TokenUsage, WorkerOutcome

QUOTA_PATTERNS = (
    "usage_limit_reached",
    "usagelimitexceeded",
    "usage limit",
    "rate_limit_exceeded",
    "rate limit reached",
    "quota exceeded",
    "too many requests",
)

OVERLOAD_PATTERNS = (
    "server_is_overloaded",
    "serveroverloaded",
    "selected model is at capacity",
    "-32001",
    "model_at_capacity",
    "502 bad gateway",
    "503 service unavailable",
    "504 gateway timeout",
    "overloaded",
)


def classify_codex_error(message: str) -> str:
    low = (message or "").lower()
    if any(p in low for p in QUOTA_PATTERNS):
        return "QUOTA_EXHAUSTED"
    if any(p in low for p in OVERLOAD_PATTERNS):
        return "OVERLOAD"
    return "HARD_ERROR"


class CodexAdapter:
    def __init__(self, cfg: OrchestratorConfig):
        self.cfg = cfg
        self._active_procs: dict[str, asyncio.subprocess.Process] = {}

    def build_command(
        self,
        worktree_path: str,
        model: str,
        effort: str,
        sandbox: str,
        resume_thread_id: str | None = None,
        output_schema_path: pathlib.Path | None = None,
        evidence_only: bool = False,
    ) -> list[str]:
        abs_wt = str(pathlib.Path(worktree_path).resolve())
        RoleConfig(provider="openai", model=model, effort=effort, sandbox=sandbox)
        cmd: list[str] = [
            self.cfg.providers.openai.binary,
            "exec",
            "-C",
            abs_wt,
            "-s",
            sandbox,
            "--json",
            "-m",
            model,
            "-c",
            f"model_reasoning_effort={json.dumps(effort)}",
        ]
        if evidence_only:
            if sandbox != "read-only" or not output_schema_path:
                raise ValueError("Evidence review requires read-only structured output")
            cmd.extend(
                [
                    "--skip-git-repo-check",
                    "-c",
                    "features.shell_tool=false",
                    "-c",
                    "features.unified_exec=false",
                    "-c",
                    "mcp_servers={}",
                    "-c",
                    'web_search="disabled"',
                ]
            )
        if output_schema_path is not None:
            cmd.extend(["--output-schema", str(output_schema_path.resolve())])
        if resume_thread_id:
            cmd.extend(["resume", resume_thread_id])
        cmd.append("-")
        return cmd

    async def execute_step(
        self,
        run_id: str,
        step_id: str,
        worktree_path: str,
        model: str,
        effort: str,
        sandbox: str,
        prompt: str,
        resume_thread_id: str | None,
        on_event: EventCallback,
        on_session_id: SessionCallback,
        output_schema_path: pathlib.Path | None = None,
        evidence_only: bool = False,
    ) -> WorkerOutcome:
        cmd = self.build_command(
            worktree_path=worktree_path,
            model=model,
            effort=effort,
            sandbox=sandbox,
            resume_thread_id=resume_thread_id,
            output_schema_path=output_schema_path,
            evidence_only=evidence_only,
        )
        abs_wt = str(pathlib.Path(worktree_path).resolve())
        before = None if output_schema_path else await worktree_fingerprint(abs_wt)
        check_dispatch()
        proc = await spawn_cli_worker(cmd, cwd=abs_wt, env=build_sanitized_env())
        key = f"{run_id}:{step_id}"
        self._active_procs[key] = proc

        assert proc.stdin is not None and proc.stdout is not None
        stderr_task = asyncio.create_task(drain_stderr(proc.stderr))

        thread_id = resume_thread_id
        turn_completed = False
        turn_failed_msg: str | None = None
        last_stream_error: str | None = None
        final_message = ""
        usage = TokenUsage()

        async def _consume() -> None:
            nonlocal thread_id, turn_completed, turn_failed_msg, last_stream_error, usage, final_message
            async for ev in iter_ndjson_safe(proc.stdout):
                etype = ev.get("type")
                if etype in {"turn.completed", "turn.failed", "error"} and ev.get("usage"):
                    u = ev.get("usage") or {}
                    inp = int(u.get("input_tokens", 0))
                    cached = int(u.get("cached_input_tokens", 0))
                    out = int(u.get("output_tokens", 0))
                    think = int(u.get("reasoning_output_tokens", 0))
                    usage = TokenUsage(
                        input_tokens=inp,
                        cache_read_tokens=cached,
                        output_tokens=out,
                        thinking_tokens=think,
                        total_tokens=inp + out,
                    )
                    await on_event("usage_reported", {"engine": "openai", "usage": usage.to_dict()})
                if etype == "thread.started":
                    tid = ev.get("thread_id")
                    if tid:
                        thread_id = tid
                        await on_session_id(tid, proc.pid, get_pgid(proc))
                    await on_event("worker_init", {"engine": "openai", "thread_id": tid})
                elif etype == "turn.started":
                    await on_event("turn_started", {"engine": "openai", "thread_id": thread_id})
                elif etype in ("item.started", "item.updated", "item.completed"):
                    item = ev.get("item") or {}
                    itype = item.get("type")
                    if evidence_only and itype not in {"reasoning", "agent_message", "plan"}:
                        turn_failed_msg = "Unexpected tool activity during evidence review"
                    if etype == "item.completed" and itype == "agent_message":
                        txt = str(item.get("text") or "")
                        final_message = txt
                    await on_event(
                        "item_event",
                        {
                            "engine": "openai",
                            "event_type": etype,
                            "item_type": itype,
                            "status": item.get("status"),
                            "command": item.get("command"),
                            "exit_code": item.get("exit_code"),
                            "changes": item.get("changes"),
                            "text": event_text(item.get("text"))
                            if itype in ("agent_message", "reasoning")
                            else None,
                        },
                    )
                elif etype == "turn.completed":
                    turn_completed = True
                    await on_event("turn_completed", {"engine": "openai", "usage": usage.to_dict()})
                elif etype == "turn.failed":
                    err_obj = ev.get("error") or {}
                    turn_failed_msg = str(err_obj.get("message") or "Codex turn.failed")
                    await on_event("turn_failed", {"engine": "openai", "error": turn_failed_msg})
                elif etype == "error":
                    last_stream_error = str(ev.get("message") or "")
                    await on_event(
                        "stream_warning",
                        {"engine": "openai", "message": last_stream_error},
                    )
                else:
                    await on_event("raw_event", {"engine": "openai", "event": ev})

        try:
            async with asyncio.timeout(self.cfg.policy.turn_timeout_sec):
                try:
                    check_dispatch()
                    proc.stdin.write(prompt.encode())
                    await proc.stdin.drain()
                    proc.stdin.close()
                except (BrokenPipeError, ConnectionResetError):
                    turn_failed_msg = "Codex closed stdin before receiving the prompt"
                await _consume()
                rc = await proc.wait()
                stderr_lines, _ = await stderr_task
        except TimeoutError:
            return WorkerOutcome(
                status="OVERLOAD",
                usage=usage,
                external_session_id=thread_id,
                error_message=f"Codex exec exceeded wall-clock timeout ({self.cfg.policy.turn_timeout_sec}s)",
            )
        finally:
            self._active_procs.pop(key, None)
            await finish_worker(proc, stderr_task)

        stderr_tail = "\n".join(stderr_lines[-20:])

        if turn_failed_msg:
            cls = classify_codex_error(f"{turn_failed_msg}\n{stderr_tail}")
            return WorkerOutcome(
                status=cls,  # type: ignore[arg-type]
                external_session_id=thread_id,
                usage=usage,
                error_message=turn_failed_msg,
                exit_code=rc,
            )

        if rc != 0 or not turn_completed:
            combined = "\n".join(x for x in (last_stream_error, stderr_tail) if x)
            cls = classify_codex_error(combined)
            return WorkerOutcome(
                status=cls,  # type: ignore[arg-type]
                external_session_id=thread_id,
                usage=usage,
                error_message=combined or f"Codex exited with rc={rc} without turn.completed",
                exit_code=rc,
            )

        # Codex can emit progress messages before the final structured reply.
        final_text = final_message.strip()
        structured = None
        if output_schema_path is not None and final_text:
            try:
                structured = json.loads(final_text)
                if not isinstance(structured, dict):
                    raise ValueError("Expected a plan object")
            except ValueError:
                return WorkerOutcome(
                    status="HARD_ERROR",
                    response_text=final_text,
                    external_session_id=thread_id,
                    usage=usage,
                    error_message="Codex output failed JSON schema parse",
                    exit_code=rc,
                )

        if not final_text:
            after = await worktree_fingerprint(abs_wt) if before is not None else None
            if after is None or before == after:
                return WorkerOutcome(
                    status="HARD_ERROR",
                    external_session_id=thread_id,
                    usage=usage,
                    error_message="Fail-closed guard: Codex exited 0 with no agent_message and no worktree edits (#56875)",
                    exit_code=rc,
                )

        return WorkerOutcome(
            status="SUCCESS",
            response_text=final_text,
            structured_output=structured if output_schema_path else final_object(final_text),
            external_session_id=thread_id,
            usage=usage,
            exit_code=0,
        )

    async def cancel_run(self, run_id: str) -> None:
        keys = [k for k in self._active_procs if k.startswith(f"{run_id}:")]
        for k in keys:
            proc = self._active_procs.pop(k, None)
            if proc:
                await reap_process_group(proc)
