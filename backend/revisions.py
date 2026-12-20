"""Plan content, structural validation, and approval identities. No process launches."""

import hashlib
import json
from collections import Counter
from typing import Annotated, Literal

import jsonschema
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from . import knowledge
from .config import RoleConfig

Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
Notes = Annotated[list[Note], Field(max_length=10)]


class Discovery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    outcome: Literal["REPLAN_REQUESTED"]
    request_for: Note
    reason: Note
    evidence: Notes = Field(min_length=1)
    affected_tasks: list[Note] = Field(min_length=1, max_length=8)
    discovered_constraints: Notes
    recommended_changes: Notes
    work_completed: Notes
    partial_changes: bool


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def work(run):
    return [s for s in run["steps"] if s["task_id"] != "plan"]


def definition(s):
    return {
        k: s[k]
        for k in (
            "id",
            "task_id",
            "title",
            "goal",
            "role",
            "provider",
            "model",
            "base_effort",
            "sandbox",
            "escalate_to",
            "target_files",
            "verify_cmd",
            "depends_on",
            "reviewer",
            "plan_version",
        )
    }


def bind_task(rid, version, t, profile):
    role = RoleConfig.model_validate(profile["roles"][t["role"]])
    return definition(
        {
            **t,
            "task_id": t["id"],
            "id": f"{rid}:v{version}:{t['id']}",
            "plan_version": version,
            "provider": role.provider,
            "model": role.model,
            "base_effort": role.effort,
            "sandbox": role.sandbox,
            "escalate_to": role.escalate_to,
            "reviewer": role.reviewer,
        }
    )


def planner_pin(profile):
    role = profile["roles"][profile["planner"]]
    return {
        "role": profile["planner"],
        **{k: role[k] for k in ("provider", "model", "effort", "sandbox")},
    }


def execution_snapshot(run, profile):
    return digest(
        [
            run["id"],
            run["goal"],
            profile,
            run["base_sha"],
            run["wip_commit_sha"],
            run["branch_name"],
            run["worktree_path"],
            run["repo_path"],
            run["simulate"],
            work(run),
        ]
    )


def first(db, rid, approval):
    run = db.get_run(rid)
    profile = db.run_profile(rid)
    if not profile or db.revisions(rid):
        return
    payload = {
        "run": rid,
        "parent": None,
        "version": 1,
        "planner": planner_pin(profile),
        "summary": run["plan_summary"],
        "tasks": [definition(s) for s in work(run)],
        "preserved": [],
        "snapshot": run["base_sha"],
        "profile": digest(profile),
    }
    db.add_revision(rid, 1, payload, digest(payload))
    db.decide_revision(rid, 1, "activated", approval)


def revision_schema(schema):
    task = schema["properties"]["tasks"]["items"]
    task["properties"].update(
        replaces={"type": "array", "items": {"type": "string"}, "maxItems": 8},
        reason={"type": "string", "minLength": 1, "maxLength": 1000},
    )
    task["required"] += ["replaces", "reason"]
    schema["properties"]["summary"].update(minLength=1, maxLength=2000)
    return schema


def proposal(run, profile, raw, schema, validate, runner, used):
    state = run["adaptive"]
    version = state["pass"] + 1
    if knowledge.size(raw) > 65536:
        raise ValueError("Proposal exceeds 64 KiB")
    jsonschema.validate(raw, revision_schema(schema))
    completed = {s["task_id"]: s for s in work(run) if s["status"] == "SUCCEEDED"}
    unfinished = {s["task_id"]: s for s in work(run) if s["status"] != "SUCCEEDED"}
    if not raw["summary"].strip() or len(raw["tasks"]) + len(completed) > 8:
        raise ValueError("Explain continuity and keep the active DAG within eight tasks")
    tasks = []
    covers = []
    changes = []
    for item in raw["tasks"]:
        t = dict(item)
        old = t.pop("replaces")
        reason = t.pop("reason").strip()
        if (
            t["id"] in used
            or len(t["id"]) > 32
            or not reason
            or not t["title"].strip()
            or not t["goal"].strip()
            or len(t["depends_on"]) != len(set(t["depends_on"]))
        ):
            raise ValueError("Use fresh IDs, distinct dependencies, goals and change reasons")
        covers.extend(old)
        changes.append({"task": t["id"], "replaces": old, "reason": reason})
        tasks.append(t)
    if Counter(covers) != Counter(unfinished.keys()):
        raise ValueError("Explicitly replace each unfinished task exactly once")
    validate(
        {"summary": raw["summary"], "tasks": tasks}, profile["workers"], runner, preserved=completed
    )
    bound = [bind_task(run["id"], version, t, profile) for t in tasks]
    writers = {t["task_id"] for t in bound if t["sandbox"] == "workspace-write"}
    previous = [*completed.values(), *unfinished.values()]
    if writers and not any(s["sandbox"] == "workspace-write" for s in previous):
        raise ValueError("Cannot introduce writes to a read-only plan")
    if writers and any(s["reviewer"] for s in completed.values()):
        raise ValueError("Cannot invalidate an already completed independent review")

    def commands(rows):
        return Counter(s["verify_cmd"] for s in rows if s["verify_cmd"])

    if commands(unfinished.values()) - commands(bound):
        raise ValueError("Preserve outstanding verification commands")
    by_id = {t["task_id"]: t for t in bound}

    def ancestors(t):
        deps = set(t["depends_on"])
        return deps.union(*(ancestors(by_id[key]) for key in deps if key in by_id))

    for t, change in zip(bound, changes):
        old = [unfinished[key] for key in change["replaces"]]
        if old and t["sandbox"] == "workspace-write" and all(s["sandbox"] == "read-only" for s in old):
            raise ValueError("Cannot elevate a read-only assignment")
        if any(s["reviewer"] for s in old) and not t["reviewer"]:
            raise ValueError("Independent review cannot be removed")
        if t["reviewer"] and not writers.issubset(ancestors(t)):
            raise ValueError("Review must follow every writer")
        prior = {s["base_effort"] for s in old if s["role"] == t["role"]}
        if len(prior) > 1:
            raise ValueError("Keep assignments with different approved efforts separate")
        if prior:
            t["base_effort"] = prior.pop()
    return {
        "run": run["id"],
        "version": version,
        "parent": state["active"],
        "snapshot": state["snapshot"],
        "state": execution_snapshot(run, profile),
        "profile": digest(profile),
        "planner": planner_pin(profile),
        "summary": raw["summary"],
        "tasks": bound,
        "changes": changes,
        "requests": state["requests"],
        "preserved": [definition(s) for s in completed.values()],
        "superseded": [definition(s) for s in unfinished.values()],
    }


def authorized(db, step):
    """No mutable executable field can change after approval except an approved retry ladder."""
    if step["plan_version"] == 1 or step["task_id"] == "plan":
        return
    run = db.get_run(step["run_id"])
    row = next((r for r in db.revisions(run["id"]) if r["version"] == step["plan_version"]), None)
    persisted = db.get_step(step["id"])
    if (
        not row
        or row["decision"] != "activated"
        or row["version"] != run["adaptive"]["active"]
        or digest(row["payload"]) != row["binding"]
        or row["evidence"]["binding"] != row["binding"]
        or row["payload"]["profile"] != digest(db.run_profile(run["id"]))
        or definition(step) not in row["payload"]["tasks"]
        or not persisted
        or persisted["retired"]
        or persisted["effort"] != step["effort"]
        or definition(persisted) != definition(step)
        or step["effort"] not in [step["base_effort"], *step["escalate_to"]]
    ):
        raise ValueError("Execution differs from approved revision")
