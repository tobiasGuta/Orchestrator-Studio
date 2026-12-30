"""Opt-in Codex worker. Each process owns one thread turn and its stdin."""

from __future__ import annotations

import asyncio
import json
import pathlib
import uuid

from ..codex_policy import overrides
from ..config import RoleConfig, build_sanitized_env
from ..proc import (
    drain_stderr,
    finish_worker,
    get_pgid,
    iter_ndjson_safe,
    spawn_cli_worker,
)
from .base import TokenUsage, WorkerOutcome
from .codex import Answer, classify_codex_error


def _text(value):
    return [{"type": "text", "text": value, "text_elements": []}]


def _write(proc, request):
    proc.stdin.write((json.dumps(request) + "\n").encode())


class ActiveTurn:
    """The UI sees only a one-use nonce. Thread and turn IDs come from this process."""

    def __init__(self, proc, thread, turn):
        self.proc = proc
        self.thread = thread
        self.turn = turn
        self.token = uuid.uuid4().hex
        self.mail_id = None
        self.code = uuid.uuid4().hex[:16]
        self.accepted = False

    def send(self, mid, body):
        if (
            not self.token
            or self.proc.returncode is not None
            or self.proc.stdin.is_closing()
        ):
            raise ValueError("That Codex turn has already ended.")
        self.token = None
        self.mail_id = mid
        message = (
            "Operator update for this task. Preserve scope, permissions and verification.\n"
            + body
            + f"\nAnswer in your final response. Append [ACK {self.code}] on a separate line."
        )
        _write(
            self.proc,
            {
                "id": 9,
                "method": "turn/steer",
                "params": {
                    "threadId": self.thread,
                    "expectedTurnId": self.turn,
                    "input": _text(message),
                },
            },
        )


def _check_session(result, model, effort, sandbox, cwd):
    policy = result.get("sandbox") or {}
    expected = "readOnly" if sandbox == "read-only" else "workspaceWrite"
    if (
        result.get("model") != model
        or result.get("reasoningEffort") != effort
        or result.get("modelProvider") != "openai"
        or result.get("approvalPolicy") != "never"
        or result.get("approvalsReviewer") != "user"
        or result.get("serviceTier") not in (None, "default")
        or result.get("cwd") != cwd
        or policy.get("type") != expected
        or policy.get("networkAccess") is not False
        or policy.get("writableRoots")
    ):
        raise ValueError(
            "Codex did not confirm the pinned model, effort, workspace and permission policy."
        )


async def execute(adapter, run, step, prompt, resume, on_event, on_session_id):
    model, effort, sandbox = (step[k] for k in ("model", "effort", "sandbox"))
    RoleConfig(provider="openai", model=model, effort=effort, sandbox=sandbox)
    cwd = str(pathlib.Path(run["worktree_path"]).resolve())
    sid = step["id"]
    cmd = [
        adapter.cfg.providers.openai.binary,
        "-m",
        model,
        "-c",
        f"model_reasoning_effort={json.dumps(effort)}",
        "-c",
        f"model={json.dumps(model)}",
        *overrides(),
        "app-server",
        "--listen",
        "stdio://",
        "--forced-login-method",
        "chatgpt",
    ]
    proc = await spawn_cli_worker(cmd, cwd=cwd, env=build_sanitized_env())
    stderr = asyncio.create_task(drain_stderr(proc.stderr))
    stream = iter_ndjson_safe(proc.stdout)
    thread = resume
    saved = False
    usage = TokenUsage()
    answer = Answer()

    async def remember(tid):
        nonlocal thread, saved
        if not tid or (thread and thread != tid):
            raise ValueError("Codex thread identity changed.")
        if not saved:
            thread = tid
            await on_session_id(tid, proc.pid, get_pgid(proc))
            saved = True

    async def receive():
        async for event in stream:
            if "_orchestrator_warning" in event:
                raise ValueError("Incomplete Codex protocol event.")
            if "method" in event and "id" in event:
                # Never approve shell, file, permission, credential or user-input requests.
                raise ValueError(
                    f"Unsupported Codex request blocked: {event['method']}"
                )
            if event.get("method") == "thread/started":
                await remember(event["params"]["thread"]["id"])
            yield event

    async def call(number, method, params):
        _write(proc, {"id": number, "method": method, "params": params})
        await proc.stdin.drain()
        async for event in receive():
            if event.get("id") == number:
                if "error" in event:
                    raise ValueError(
                        f"Codex {method}: {event['error'].get('message', 'rejected')}"
                    )
                return event["result"]
        raise ValueError(f"Codex closed before {method} completed.")

    try:
        async with asyncio.timeout(adapter.cfg.policy.turn_timeout_sec):
            await call(
                1, "initialize", {"clientInfo": {"name": "studio", "version": "1.0"}}
            )
            _write(proc, {"method": "initialized", "params": {}})
            account = await call(2, "account/read", {"refreshToken": False})
            if (account.get("account") or {}).get("type") != "chatgpt":
                raise ValueError("Codex requires ChatGPT authentication.")
            params = {
                "cwd": cwd,
                "model": model,
                "modelProvider": "openai",
                "approvalPolicy": "never",
                "approvalsReviewer": "user",
                "sandbox": sandbox,
                "config": {"model_reasoning_effort": effort},
            }
            if resume:
                params.update(threadId=resume, excludeTurns=True)
            session = await call(
                3, "thread/resume" if resume else "thread/start", params
            )
            await remember(session["thread"]["id"])
            _check_session(session, model, effort, sandbox, cwd)
            await on_event("worker_init", {"engine": "openai", "model": model})
            start = await call(
                4,
                "turn/start",
                {
                    "threadId": thread,
                    "input": _text(prompt),
                    "model": model,
                    "effort": effort,
                },
            )
            tid = start["turn"]["id"]
            if not tid or start["turn"]["status"] != "inProgress":
                raise ValueError("Codex did not establish an active turn.")
            active = ActiveTurn(proc, thread, tid)
            adapter.active_turns[sid] = active
            await on_event("turn_started", {"engine": "openai", "steering": True})
            async for event in receive():
                method = event.get("method")
                data = event.get("params") or {}
                if event.get("id") == 9 and active.mail_id:
                    active.accepted = (
                        "error" not in event
                        and (event.get("result") or {}).get("turnId") == tid
                    )
                    await on_event(
                        "steer_accepted" if active.accepted else "steer_rejected",
                        {"message_id": active.mail_id},
                    )
                    continue
                if data.get("threadId") != thread:
                    continue
                if method == "turn/completed" and data["turn"]["id"] == tid:
                    adapter.active_turns.pop(sid, None)
                    if data["turn"]["status"] != "completed":
                        raise ValueError(
                            json.dumps(
                                data["turn"].get("error") or "Codex turn interrupted"
                            )
                        )
                    break
                if data.get("turnId") != tid:
                    continue
                if method == "thread/tokenUsage/updated":
                    u = data["tokenUsage"]["last"]
                    usage = TokenUsage(
                        input_tokens=u["inputTokens"],
                        output_tokens=u["outputTokens"],
                        thinking_tokens=u["reasoningOutputTokens"],
                        cache_read_tokens=u["cachedInputTokens"],
                        total_tokens=u["totalTokens"],
                    )
                if method in ("item/started", "item/completed"):
                    item = data["item"]
                    completed = method == "item/completed"
                    message = item["type"] == "agentMessage" and completed
                    if message:
                        answer.add(item)
                    await on_event(
                        "item_event",
                        {
                            "engine": "openai",
                            "item_type": item["type"],
                            "status": item.get("status"),
                            "event_type": "item.completed"
                            if completed
                            else "item.started",
                            "text": item.get("text") if message else None,
                            "phase": item.get("phase"),
                        },
                    )
            else:
                raise ValueError("Codex exited before turn completion.")
            proc.stdin.close()
            async for _ in stream:
                pass
            rc = await proc.wait()
            if rc != 0 or not answer.text():
                raise ValueError(f"Codex exited {rc} or returned no final answer.")
            await on_event(
                "turn_completed", {"engine": "openai", "usage": usage.to_dict()}
            )
            result = WorkerOutcome(
                "SUCCESS",
                response_text=answer.text(),
                usage=usage,
                external_session_id=thread,
                exit_code=rc,
            )
            if active.accepted:
                result.steered = (active.mail_id, active.code)
            return result
    except TimeoutError:
        return WorkerOutcome(
            "OVERLOAD",
            external_session_id=thread,
            usage=usage,
            error_message="Codex steering turn timed out.",
        )
    except (ValueError, KeyError, OSError) as exc:
        return WorkerOutcome(
            classify_codex_error(str(exc)),
            external_session_id=thread,
            usage=usage,
            error_message=str(exc),
        )
    finally:
        adapter.active_turns.pop(sid, None)
        await finish_worker(proc, stderr)
