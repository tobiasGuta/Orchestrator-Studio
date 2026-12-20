"""Operator-owned verification commands. Never interpret repository settings or shell text."""

import json
from pathlib import Path

ALIAS = "studio-test"


def project_runner(repo: str) -> list[str] | None:
    path = Path.home() / ".config" / "orchestrator-studio" / "runners.json"
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    try:
        registry = json.loads(raw)
    except ValueError as exc:
        raise ValueError("Invalid Studio runners.json") from exc
    if not isinstance(registry, dict):
        raise ValueError("Expected a repository map in Studio runners.json")
    key = str(Path(repo).resolve(strict=True))
    if key not in registry:
        return None
    argv = registry[key]
    if not (
        isinstance(argv, list)
        and 1 <= len(argv) <= 64
        and all(isinstance(arg, str) and arg and arg.isprintable() for arg in argv)
        and Path(argv[0]).is_absolute()
        and len(json.dumps(argv)) <= 4096
    ):
        raise ValueError("Expected a fixed argument list with an absolute executable in runners.json")
    return argv


def label(argv: list[str]) -> str:
    return ALIAS + " " + json.dumps(argv)


def resolve(repo: str, command: str, builtins: dict[str, list[str]]) -> list[str]:
    if command in builtins:
        return builtins[command]
    argv = project_runner(repo)
    if argv and command == label(argv):
        return argv
    raise ValueError("Unknown or changed verification runner. Replan and approve again.")
