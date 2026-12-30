"""Subscription and context isolation shared by Codex transports."""

import json


def overrides() -> list[str]:
    settings = {
        "model_provider": "openai",
        "forced_login_method": "chatgpt",
        "approval_policy": "never",
        "approvals_reviewer": "user",
        "web_search": "disabled",
        "service_tier": "default",
        "memories.generate_memories": False,
        "memories.use_memories": False,
        "memories.dedicated_tools": False,
        "features.multi_agent": False,
        "features.multi_agent_v2": False,
        "sandbox_workspace_write.network_access": False,
        "sandbox_workspace_write.writable_roots": [],
    }
    return [
        part
        for key, value in settings.items()
        for part in ("-c", f"{key}={json.dumps(value)}")
    ]
