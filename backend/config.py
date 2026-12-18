from __future__ import annotations

import itertools
import json
import os
import pathlib
import re
import tempfile
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator

STRIPPED_ENV_VARS = (
    "GEMINI_API_KEY",
    "OPENAI_API_KEY",
    "CODEX_API_KEY",
    "AGY_ADC_AUTH",
)

# Model -> allowed reasoning efforts per December 2026 specification
MODEL_EFFORT_CATALOG: dict[str, list[str]] = {
    "gpt-6.3-astra": ["low", "medium", "high", "xhigh", "max"],
    "gemini-4-neon": ["low", "medium", "high", "xhigh"],
    "gemini-4-carbon": ["low", "medium", "high"],
    "gemini-helium": ["low", "medium", "high", "xhigh"],
    "gemini-4-hydrogen": ["low", "medium", "high", "xhigh"],
    "gemini-pro-orchestrator-neon": ["default"],
    "gemini-pro-orchestrator": ["default"],
    "gemini-4-argon": ["low", "medium", "high"],
    "gemini-3.8-flash": ["low", "medium", "high"],
    "gemini-3.7-flash": ["low", "medium", "high"],
    "gemini-3.6-flash": ["low", "medium", "high"],
    "gemini-3.1-pro": ["low", "high"],
    "claude-opus-5-5": ["low", "medium", "high"],
    "claude-sonnet-5-5": ["low", "medium", "high"],
}

OPENAI_ALLOWED_MODELS: list[str] = ["gpt-6.3-astra"]
DEFAULT_ANTIGRAVITY_MODELS: list[str] = [
    m for m in MODEL_EFFORT_CATALOG if m not in OPENAI_ALLOWED_MODELS
]
EFFORT_ORDER: list[str] = ["none", "low", "medium", "high", "xhigh", "max", "default"]
_EFFORT_SUFFIX_RE = re.compile(r"^(?P<base>.+)-(?P<effort>none|low|medium|high|xhigh|max)$")


def parse_agy_models_output(raw_output: str) -> tuple[list[str], dict[str, list[str]]]:
    models_order: list[str] = []
    efforts_map: dict[str, list[str]] = {}

    for raw_line in (raw_output or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        low_line = line.lower()
        if low_line.startswith(("available", "model", "slug", "---", "===")):
            continue
        line = re.sub(r"^[*\-•|>]\s*", "", line)
        parts = line.split()
        if not parts:
            continue
        slug = parts[0].strip(",:`")
        if not re.match(r"^[a-z0-9][a-z0-9._-]+$", slug):
            continue

        m = _EFFORT_SUFFIX_RE.match(slug)
        if m:
            base = m.group("base")
            eff = m.group("effort")
        else:
            base = slug
            eff = "default"

        if base not in efforts_map:
            models_order.append(base)
            efforts_map[base] = []
        if eff not in efforts_map[base]:
            efforts_map[base].append(eff)

    for base, effs in efforts_map.items():
        if len(effs) > 1 and "default" in effs:
            effs = [e for e in effs if e != "default"]
        efforts_map[base] = sorted(
            effs, key=lambda e: EFFORT_ORDER.index(e) if e in EFFORT_ORDER else 99
        )

    return models_order, efforts_map


class ServerConfig(BaseModel):
    host: Literal["127.0.0.1"] = "127.0.0.1"
    port: int = 8765
    allowed_hosts: list[str] = Field(
        default_factory=lambda: [
            "127.0.0.1:8765",
            "localhost:8765",
            "[::1]:8765",
            "127.0.0.1",
            "localhost",
        ]
    )
    allowed_origins: list[str] = Field(
        default_factory=lambda: [
            "http://127.0.0.1:8765",
            "http://localhost:8765",
        ]
    )


class PolicyConfig(BaseModel):
    allow_model_fallback: bool = False
    allow_effort_downgrade: bool = False
    on_quota_exhausted: Literal["checkpoint_and_pause", "wait_and_resume"] = "wait_and_resume"
    quota_resume_buffer_sec: int = Field(default=90, ge=15, le=600)
    max_retries_per_task: int = Field(default=2, ge=0, le=5)
    max_consecutive_same_error: int = Field(default=2, ge=1, le=5)
    max_overload_retries: int = Field(default=3, ge=0, le=6)
    turn_timeout_sec: int = Field(default=900, ge=30, le=7200)
    require_plan_approval: bool = True

    @model_validator(mode="after")
    def enforce_strict_pinning(self) -> PolicyConfig:
        if self.allow_model_fallback:
            raise ValueError("Strict pinning policy forbids allow_model_fallback=True.")
        if self.allow_effort_downgrade:
            raise ValueError("Strict pinning policy forbids allow_effort_downgrade=True.")
        return self


class AntigravityProviderConfig(BaseModel):
    binary: str = "agy"
    min_version: str = "1.5.28"
    transport: Literal["stream-json"] = "stream-json"
    keep_session_warm: bool = True
    enable_sandbox: bool = True
    enforce_no_overage_credits: Literal[True] = True
    quota_cache_ttl_sec: int = Field(default=60, ge=10, le=600)


class OpenAIProviderConfig(BaseModel):
    binary: str = "codex"
    min_version: str = "0.177.4"
    transport: Literal["exec-json"] = "exec-json"
    keep_session_warm: bool = True
    quota_cache_ttl_sec: int = Field(default=60, ge=10, le=600)


class ProvidersConfig(BaseModel):
    antigravity: AntigravityProviderConfig = Field(default_factory=AntigravityProviderConfig)
    openai: OpenAIProviderConfig = Field(default_factory=OpenAIProviderConfig)


class RoleConfig(BaseModel):
    provider: Literal["antigravity", "openai"]
    model: str
    effort: str
    sandbox: Literal["read-only", "workspace-write"] = "workspace-write"
    escalate_to: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_model_and_effort(self) -> RoleConfig:
        allowed = MODEL_EFFORT_CATALOG.get(self.model)
        if not allowed or (self.provider == "antigravity" and self.model in OPENAI_ALLOWED_MODELS):
            raise ValueError(f"Unsupported model for {self.provider}: {self.model}")
        if allowed is not None:
            if self.effort not in allowed:
                raise ValueError(
                    f"Model '{self.model}' does not support effort '{self.effort}'. Allowed: {allowed}"
                )
            for lvl in self.escalate_to:
                if lvl not in allowed:
                    raise ValueError(
                        f"Model '{self.model}' does not support escalation effort '{lvl}'. "
                        f"Allowed: {allowed}"
                    )
        if self.provider == "openai":
            if self.model not in OPENAI_ALLOWED_MODELS:
                raise ValueError(
                    f"OpenAI provider is strictly pinned to {OPENAI_ALLOWED_MODELS}; got '{self.model}'."
                )
            if self.effort == "none":
                raise ValueError("OpenAI Astra models reject reasoning effort 'none'.")
        levels = [EFFORT_ORDER.index(e) for e in [self.effort, *self.escalate_to]]
        if any(b <= a for a, b in itertools.pairwise(levels)):
            raise ValueError("Escalation must strictly increase effort")
        return self


class OrchestratorConfig(BaseModel):
    version: int = 1
    server: ServerConfig = Field(default_factory=ServerConfig)
    policy: PolicyConfig = Field(default_factory=PolicyConfig)
    providers: ProvidersConfig = Field(default_factory=ProvidersConfig)
    roles: dict[str, RoleConfig]

    @model_validator(mode="after")
    def required_roles(self):
        if set(self.roles) != {"planner", "boilerplate", "core_logic", "security_review"}:
            raise ValueError("Expected planner, boilerplate, core_logic and security_review roles")
        if self.roles["planner"].sandbox != "read-only":
            raise ValueError("Planner must be read-only")
        return self


def get_project_root() -> pathlib.Path:
    return pathlib.Path(__file__).resolve().parent.parent


def get_config_path() -> pathlib.Path:
    return get_project_root() / "orchestrator.yaml"


def load_config(path: pathlib.Path | None = None) -> OrchestratorConfig:
    cfg_path = path or get_config_path()
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    return OrchestratorConfig.model_validate(raw)


def save_config(cfg: OrchestratorConfig, path: pathlib.Path | None = None) -> str:
    cfg_path = path or get_config_path()
    dumped = yaml.safe_dump(cfg.model_dump(mode="json"), sort_keys=False, indent=2)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=cfg_path.parent, delete=False
    ) as tmp:
        tmp_path = pathlib.Path(tmp.name)
        try:
            tmp.write(dumped)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            os.replace(tmp_path, cfg_path)
        finally:
            tmp_path.unlink(missing_ok=True)
    return dumped


def build_sanitized_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return a worker environment stripped of pay-as-you-go API keys and ADC overrides."""
    env = {**os.environ, **(extra or {})}
    for var in STRIPPED_ENV_VARS:
        env.pop(var, None)
    env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
    return env


def check_antigravity_zero_overage() -> tuple[bool, list[str]]:
    """Verify both ~/.gemini/config/config.json and ~/.gemini/antigravity-cli/settings.json
    explicitly disable Google AI credit overages and do not force Gemini API key mode."""
    issues: list[str] = []
    home = pathlib.Path.home()
    shared_cfg = home / ".gemini" / "config" / "config.json"
    cli_cfg = home / ".gemini" / "antigravity-cli" / "settings.json"

    if shared_cfg.exists():
        try:
            data = json.loads(shared_cfg.read_text(encoding="utf-8"))
            if data.get("useAiCredits") is not False:
                issues.append(
                    f"{shared_cfg}: expected 'useAiCredits': false (found {data.get('useAiCredits')!r})"
                )
        except Exception as exc:
            issues.append(f"{shared_cfg}: failed to parse JSON ({exc})")
    else:
        issues.append(f'{shared_cfg}: file missing (create with {{"useAiCredits": false}})')

    if cli_cfg.exists():
        try:
            data = json.loads(cli_cfg.read_text(encoding="utf-8"))
            if data.get("useG1Credits") is not False:
                issues.append(
                    f"{cli_cfg}: expected 'useG1Credits': false (found {data.get('useG1Credits')!r})"
                )
            if data.get("modelProvider") == "gemini":
                issues.append(
                    f"{cli_cfg}: 'modelProvider' is set to 'gemini' (API key mode); remove it for subscription auth"
                )
        except Exception as exc:
            issues.append(f"{cli_cfg}: failed to parse JSON ({exc})")
    else:
        issues.append(f'{cli_cfg}: file missing (create with {{"useG1Credits": false}})')

    return (len(issues) == 0), issues


def parse_semver(version_str: str) -> tuple[int, int, int]:
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", version_str)
    if not m:
        return (0, 0, 0)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))
