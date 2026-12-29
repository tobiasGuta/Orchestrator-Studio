from __future__ import annotations

import asyncio
import contextlib
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
from collections.abc import AsyncIterator
from typing import Any

# 16 MiB prevents Python asyncio's default 64 KiB StreamReader LimitOverrunError on large tool outputs
STREAM_LIMIT = 16 * 1024 * 1024


async def spawn_cli_worker(
    cmd: list[str],
    cwd: str,
    env: dict[str, str],
    *,
    stdin: int = asyncio.subprocess.PIPE,
) -> asyncio.subprocess.Process:
    """Spawn a subprocess in its own process group with a 16 MiB StreamReader limit."""
    kwargs: dict[str, Any] = {}
    if sys.platform != "win32":
        kwargs["start_new_session"] = True
    else:
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

    return await asyncio.create_subprocess_exec(
        *cmd,
        cwd=cwd,
        env=env,
        stdin=stdin,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        limit=STREAM_LIMIT,
        **kwargs,
    )


def get_pgid(proc: asyncio.subprocess.Process) -> int | None:
    if proc.pid is None:
        return None
    if sys.platform == "win32":
        return proc.pid
    try:
        return os.getpgid(proc.pid)
    except OSError:
        return proc.pid


async def reap_process_group(
    proc: asyncio.subprocess.Process,
    grace_sec: float = 3.0,
) -> None:
    """Terminate the full process group cleanly to prevent orphaned child processes."""

    def terminate(hard=False):
        with contextlib.suppress(ProcessLookupError):
            if sys.platform != "win32":
                # Every worker starts a new session. Descendants may outlive the leader.
                os.killpg(proc.pid, signal.SIGKILL if hard else signal.SIGTERM)
            elif proc.returncode is None:
                proc.kill() if hard else proc.terminate()

    terminate()
    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(proc.wait(), grace_sec)
    terminate(True)
    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(proc.wait(), 2)


async def finish_worker(proc, stderr_task):
    try:
        await reap_process_group(proc)
    finally:
        stderr_task.cancel()
        await asyncio.gather(stderr_task, return_exceptions=True)


async def capture(
    cmd,
    cwd=".",
    timeout=15,
    *,
    env_keys: tuple[str, ...] | None = None,
    env_overrides: dict[str, str] | None = None,
):
    from .config import build_sanitized_env

    # No input is sent. Give the child EOF at launch so a fast exit cannot
    # race a write to an already closed stdin transport under uvloop.
    env = build_sanitized_env(env_overrides)
    if cmd[0] == "git":
        # GIT_CONFIG redirects only "git config", not the operation it checks.
        env.pop("GIT_CONFIG", None)
    if env_keys is not None:
        env = {key: env[key] for key in (*env_keys, "AGY_CLI_DISABLE_AUTO_UPDATE") if key in env}
    proc = await spawn_cli_worker(list(cmd), cwd, env, stdin=asyncio.subprocess.DEVNULL)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
        return proc.returncode, out, err
    finally:
        await reap_process_group(proc)


def _matches_worker(argv: list[bytes], binary: str) -> bool:
    if not argv:
        return False
    name = os.path.basename(binary)
    program = os.path.basename(os.fsdecode(argv[0]))
    if program == name:
        return True
    if name != "codex":
        return False
    if program in {"node", "nodejs"} and len(argv) > 1:
        # Only accept the configured npm entry point, never a repo-local codex.js.
        installed = shutil.which(binary)
        script = pathlib.Path(os.fsdecode(argv[1]))
        return bool(installed and script.is_absolute() and script.samefile(installed))
    return bool(re.fullmatch(r"codex-(?:x86_64|aarch64)-unknown-linux-(?:gnu|musl)", program))


def kill_orphan_pgid(pgid, binary, worktree):
    """Skip unverifiable or reused group IDs."""
    if not pgid or pgid <= 1 or not worktree or sys.platform == "win32":
        return
    try:
        root = pathlib.Path("/proc") / str(pgid)
        argv = (root / "cmdline").read_bytes().split(b"\0")
        if (
            os.getpgid(pgid) == pgid
            and (root / "cwd").resolve() == pathlib.Path(worktree).resolve()
            and _matches_worker(argv, binary)
        ):
            os.killpg(pgid, signal.SIGTERM)
    except OSError:
        pass


async def iter_ndjson_safe(stream: asyncio.StreamReader) -> AsyncIterator[dict[str, Any]]:
    """Stream NDJSON safely without pipe deadlock even if a line exceeds STREAM_LIMIT."""
    while True:
        try:
            raw = await stream.readuntil(b"\n")
        except asyncio.IncompleteReadError as exc:
            if not exc.partial:
                break
            raw = exc.partial
        except asyncio.LimitOverrunError as exc:
            await stream.readexactly(exc.consumed)
            while True:
                try:
                    await stream.readuntil(b"\n")
                    break
                except asyncio.LimitOverrunError as inner:
                    await stream.readexactly(inner.consumed)
                except asyncio.IncompleteReadError:
                    yield {"_orchestrator_warning": "oversized_ndjson_line_dropped"}
                    return
            yield {"_orchestrator_warning": "oversized_ndjson_line_dropped"}
            continue

        text = raw.decode("utf-8", errors="replace").strip()
        if not text:
            continue
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                yield parsed
            else:
                yield {"_orchestrator_json_scalar": parsed}
        except json.JSONDecodeError:
            yield {"_orchestrator_raw": text}


async def drain_stderr(
    stream: asyncio.StreamReader | None,
    max_lines: int = 200,
) -> tuple[list[str], list[dict[str, Any]]]:
    """Concurrently drain stderr so pipes never fill; parse any AGY_ERROR: JSON lines."""
    lines: list[str] = []
    agy_errors: list[dict[str, Any]] = []
    if stream is None:
        return lines, agy_errors

    while True:
        try:
            raw = await stream.readuntil(b"\n")
        except asyncio.IncompleteReadError as exc:
            if not exc.partial:
                break
            raw = exc.partial
        except asyncio.LimitOverrunError as exc:
            await stream.readexactly(exc.consumed)
            continue

        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        if not line:
            continue
        lines.append(line)
        if len(lines) > max_lines:
            lines.pop(0)

        if line.startswith("AGY_ERROR:"):
            payload_str = line[len("AGY_ERROR:") :].strip()
            try:
                parsed = json.loads(payload_str)
                if isinstance(parsed, dict):
                    agy_errors.append(parsed)
            except json.JSONDecodeError:
                agy_errors.append({"short_error": payload_str, "raw": True})

    return lines, agy_errors
