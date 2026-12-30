from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

OutcomeStatus = Literal[
    "SUCCESS",
    "QUOTA_EXHAUSTED",
    "OVERLOAD",
    "HARD_ERROR",
    "CANCELLED",
]

EventCallback = Callable[[str, dict[str, Any]], Awaitable[None]]
SessionCallback = Callable[[str, int | None, int | None], Awaitable[None]]


@dataclass
class TokenUsage:
    input_tokens: int = 0
    cache_read_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    total_tokens: int = 0

    @property
    def cache_hit_pct(self) -> float:
        denom = self.input_tokens + self.cache_read_tokens
        if denom <= 0:
            return 0.0
        return round((self.cache_read_tokens / denom) * 100.0, 1)

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_tokens": self.input_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "output_tokens": self.output_tokens,
            "thinking_tokens": self.thinking_tokens,
            "total_tokens": self.total_tokens,
            "cache_hit_pct": self.cache_hit_pct,
        }


@dataclass
class WorkerOutcome:
    status: OutcomeStatus
    response_text: str = ""
    structured_output: dict[str, Any] | None = None
    external_session_id: str | None = None
    usage: TokenUsage = field(default_factory=TokenUsage)
    error_message: str | None = None
    reset_after_seconds: int | None = None
    denied_actions: list[dict[str, Any]] = field(default_factory=list)
    exit_code: int | None = None
    steered: tuple[str, str] | None = None
