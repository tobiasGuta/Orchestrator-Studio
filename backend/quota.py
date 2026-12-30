from __future__ import annotations

import asyncio
import datetime
import json
import time
from dataclasses import dataclass, field
from typing import Any

from .codex_policy import overrides
from .config import OrchestratorConfig, build_sanitized_env
from .proc import drain_stderr, finish_worker, iter_ndjson_safe, spawn_cli_worker

_reapers = set()


EPOCH_SENTINEL = "1970-01-01T00:00:00Z"


@dataclass
class QuotaBucket:
    provider: str
    pool_name: str
    bucket_id: str
    window_type: str
    remaining_fraction: float
    disabled: bool = False
    reset_time: str | None = None


@dataclass
class ProviderQuotaReport:
    provider: str
    ok: bool
    captured_at: float
    buckets: list[QuotaBucket] = field(default_factory=list)
    error: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    included: bool | None = None
    chatgpt: bool | None = None
    blocked: str | None = None

    def effective_headroom_for_model(self, model_slug: str) -> tuple[float, str | None, str | None]:
        if not self.ok or not self.buckets:
            return (0.0, None, None)

        target_pool = None
        if self.provider == "antigravity":
            lower = model_slug.lower()
            if "claude" in lower or "gpt" in lower:
                target_pool = "Claude and GPT models"
            else:
                target_pool = "Gemini Models"

        relevant = [
            b
            for b in self.buckets
            if not b.disabled and (target_pool is None or b.pool_name.lower() == target_pool.lower())
        ]
        if not relevant or any(not 0 <= b.remaining_fraction <= 1 for b in relevant):
            return (0.0, None, None)

        binding = min(relevant, key=lambda b: b.remaining_fraction)
        reset_iso = binding.reset_time
        if reset_iso == EPOCH_SENTINEL:
            reset_iso = None
        return (0.0 if self.blocked else binding.remaining_fraction, reset_iso, binding.bucket_id)

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "ok": self.ok,
            "captured_at": self.captured_at,
            "error": self.error,
            "blocked": self.blocked,
            "included": self.included,
            "chatgpt": self.chatgpt,
            "buckets": [
                {
                    "provider": b.provider,
                    "pool_name": b.pool_name,
                    "bucket_id": b.bucket_id,
                    "window_type": b.window_type,
                    "remaining_fraction": b.remaining_fraction,
                    "remaining_pct": round(b.remaining_fraction * 100.0, 1),
                    "disabled": b.disabled,
                    "reset_time": None if b.reset_time == EPOCH_SENTINEL else b.reset_time,
                }
                for b in self.buckets
            ],
        }


def parse_antigravity_usage_json(payload: dict[str, Any]) -> ProviderQuotaReport:
    now = time.time()
    buckets: list[QuotaBucket] = []
    groups = payload.get("command", {}).get("data", {}).get("groups", [])
    for grp in groups:
        pool_name = grp.get("name", "Unknown")
        for b in grp.get("buckets", []):
            reset_time = b.get("reset_time")
            if reset_time == EPOCH_SENTINEL:
                reset_time = None
            buckets.append(
                QuotaBucket(
                    provider="antigravity",
                    pool_name=pool_name,
                    bucket_id=b.get("id", "unknown"),
                    window_type=b.get("window", "unknown"),
                    remaining_fraction=float(b.get("remaining_fraction", 0.0)),
                    disabled=bool(b.get("disabled", False)),
                    reset_time=reset_time,
                )
            )
    return ProviderQuotaReport(
        provider="antigravity",
        ok=bool(buckets),
        error=None if buckets else "No quota buckets returned",
        captured_at=now,
        buckets=buckets,
        raw=payload,
    )


def parse_codex_ratelimits_response(payload: dict[str, Any], *, chatgpt: bool | None = None) -> ProviderQuotaReport:
    now = time.time()
    result = payload.get("result", payload)
    legacy = result.get("rateLimits") or {}
    groups = result.get("rateLimitsByLimitId") or {}
    rl = groups.get("codex") or legacy
    allowed = result.get("ordinaryUsageAllowed")
    blocked = None
    if allowed is not True:
        blocked = ("Included Codex usage is unavailable." if allowed is False
                   else "Included Codex usage could not be verified.")
    elif chatgpt is not True:
        blocked = "A verified ChatGPT subscription login is required."
    elif (groups and "codex" not in groups) or rl.get("limitId") != "codex":
        blocked = "Codex quota group is unverified."
    elif rl.get("spendControlReached") is True or rl.get("rateLimitReachedType"):
        blocked = "Codex reports an active usage or spending limit."
    buckets: list[QuotaBucket] = []

    def _window_label(mins: int | None, fallback: str) -> str:
        if mins == 300:
            return "5h"
        if mins == 10080:
            return "weekly"
        return f"{mins}m" if mins else fallback

    for key in ("primary", "secondary"):
        entry = rl.get(key)
        if not isinstance(entry, dict):
            continue
        value = entry.get("usedPercent")
        used_pct = float(value) if type(value) in (int, float) else 100.0
        if not 0 <= used_pct <= 100:
            used_pct = 100
        remaining = max(0.0, min(1.0, (100.0 - used_pct) / 100.0))
        mins = entry.get("windowDurationMins")
        wtype = _window_label(mins, key)
        resets_at = entry.get("resetsAt")
        reset_iso: str | None = None
        if isinstance(resets_at, (int, float)) and resets_at > 0:
            reset_iso = (
                datetime.datetime.fromtimestamp(resets_at, tz=datetime.UTC)
                .isoformat()
                .replace("+00:00", "Z")
            )
        buckets.append(
            QuotaBucket(
                provider="openai",
                pool_name=rl.get("limitId", "codex"),
                bucket_id=f"codex-{wtype}",
                window_type=wtype,
                remaining_fraction=remaining,
                disabled=False,
                reset_time=reset_iso,
            )
        )

    if {b.window_type for b in buckets} != {"5h", "weekly"}:
        blocked = blocked or "Codex five-hour and weekly quota windows must both be confirmed."
    return ProviderQuotaReport(
        provider="openai",
        included=allowed if isinstance(allowed, bool) else None,
        chatgpt=chatgpt,
        blocked=blocked,
        ok=bool(buckets),
        error=None if buckets else "No quota buckets returned",
        captured_at=now,
        buckets=buckets,
        raw=payload,
    )


async def probe_antigravity_quota(
    binary: str = "agy",
    timeout_sec: float = 15.0,
) -> ProviderQuotaReport:
    env = build_sanitized_env()
    try:
        proc = await spawn_cli_worker([binary, "usage", "--json"], cwd=".", env=env)
    except OSError:
        return ProviderQuotaReport(
            provider="antigravity",
            ok=False,
            captured_at=time.time(),
            error=f"Binary '{binary}' not found on PATH",
        )

    assert proc.stdout is not None
    stderr_task = asyncio.create_task(drain_stderr(proc.stderr))
    decoder = json.JSONDecoder()
    buf = ""

    async def _read_first_json() -> dict[str, Any] | None:
        nonlocal buf
        while True:
            chunk = await proc.stdout.read(65536)
            if not chunk:
                break
            if len(buf) > 16 * 1024 * 1024:
                raise ValueError("Oversized quota response")
            buf += chunk.decode("utf-8", errors="replace")
            stripped = buf.lstrip()
            if stripped.startswith("{"):
                try:
                    obj, _ = decoder.raw_decode(stripped)
                    if isinstance(obj, dict):
                        return obj
                except json.JSONDecodeError:
                    continue
        return None

    try:
        parsed = await asyncio.wait_for(_read_first_json(), timeout=timeout_sec)
        if parsed is None:
            raise ValueError("Empty or invalid agy usage response")
        return parse_antigravity_usage_json(parsed)
    except Exception as exc:
        return ProviderQuotaReport(
            "antigravity", False, time.time(), error=str(exc) or "Quota probe timed out"
        )
    finally:
        task = asyncio.create_task(finish_worker(proc, stderr_task))
        _reapers.add(task)
        task.add_done_callback(_reapers.discard)


async def probe_codex_quota(
    binary: str = "codex",
    timeout_sec: float = 10.0,
) -> ProviderQuotaReport:
    env = build_sanitized_env()
    try:
        proc = await spawn_cli_worker([binary, "app-server", "--listen", "stdio://", *overrides()], cwd=".", env=env)
    except OSError:
        return ProviderQuotaReport(
            provider="openai",
            ok=False,
            captured_at=time.time(),
            error=f"Binary '{binary}' not found on PATH",
        )

    assert proc.stdin is not None and proc.stdout is not None

    async def _send(obj: dict[str, Any]) -> None:
        line = (json.dumps(obj) + "\n").encode("utf-8")
        proc.stdin.write(line)
        await proc.stdin.drain()

    async def _await_id(target_id: int) -> dict[str, Any]:
        async for msg in iter_ndjson_safe(proc.stdout):
            if msg.get("id") == target_id:
                return msg
        raise EOFError("codex app-server closed stdout before responding")

    stderr_task = asyncio.create_task(drain_stderr(proc.stderr))
    try:

        async def _rpc_flow() -> dict[str, Any]:
            await _send(
                {
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "clientInfo": {
                            "name": "local-orchestrator",
                            "title": "Local Orchestrator",
                            "version": "1.0.0",
                        },
                        "capabilities": {
                            "experimentalApi": False,
                            "optOutNotificationMethods": [
                                "item/agentMessage/delta",
                                "item/reasoning/summaryTextDelta",
                            ],
                        },
                    },
                }
            )
            init_resp = await _await_id(1)
            if "error" in init_resp:
                raise RuntimeError(f"initialize error: {init_resp['error']}")

            await _send({"method": "initialized", "params": {}})
            await _send({"id": 3, "method": "account/read", "params": {"refreshToken": False}})
            account = (await _await_id(3)).get("result", {}).get("account") or {}
            if account.get("type") != "chatgpt":
                return {"error": "Sign in to Codex with ChatGPT to verify included usage."}
            await _send({"id": 2, "method": "account/rateLimits/read", "params": {}})
            return await _await_id(2)

        resp = await asyncio.wait_for(_rpc_flow(), timeout=timeout_sec)
        if "error" in resp:
            return ProviderQuotaReport(
                provider="openai",
                ok=False,
                captured_at=time.time(),
                error=str(resp["error"]),
            )
        return parse_codex_ratelimits_response(resp, chatgpt=True)
    except Exception as exc:
        return ProviderQuotaReport(provider="openai", ok=False, captured_at=time.time(), error=str(exc))
    finally:
        try:
            proc.stdin.close()
        except Exception:
            pass
        await finish_worker(proc, stderr_task)


class QuotaMonitor:
    def __init__(self, cfg: OrchestratorConfig):
        self.cfg = cfg
        self._cache: dict[str, ProviderQuotaReport] = {}
        self._locks: dict[str, asyncio.Lock] = {
            "antigravity": asyncio.Lock(),
            "openai": asyncio.Lock(),
        }

    async def get_quota(self, provider: str, force: bool = False) -> ProviderQuotaReport:
        ttl = (
            self.cfg.providers.antigravity.quota_cache_ttl_sec
            if provider == "antigravity"
            else self.cfg.providers.openai.quota_cache_ttl_sec
        )
        cached = self._cache.get(provider)
        if not force and cached and (time.time() - cached.captured_at) < ttl:
            return cached

        async with self._locks[provider]:
            cached = self._cache.get(provider)
            if not force and cached and (time.time() - cached.captured_at) < ttl:
                return cached

            if provider == "antigravity":
                report = await probe_antigravity_quota(self.cfg.providers.antigravity.binary)
            else:
                report = await probe_codex_quota(self.cfg.providers.openai.binary)

            if report.ok and report.buckets:
                self._cache[provider] = report
            else:
                self._cache.pop(provider, None)
            return report

    def cached_reports(self) -> dict[str, dict[str, Any]]:
        return {provider: report.to_dict() for provider, report in self._cache.items()}

    async def get_all(self, force: bool = False) -> dict[str, dict[str, Any]]:
        agy_rep, oai_rep = await asyncio.gather(
            self.get_quota("antigravity", force=force),
            self.get_quota("openai", force=force),
        )
        return {
            "antigravity": agy_rep.to_dict(),
            "openai": oai_rep.to_dict(),
        }
