import jsonschema
import pytest

from backend import engine
from backend import revisions as rev
from backend.config import get_project_root, load_config
from backend.db import StateDB


def candidate():
    profile = load_config(get_project_root() / "examples/hybrid.yaml").snapshot()

    def task(i):
        return {
            "id": f"t{i}",
            "title": "work",
            "goal": "fix it",
            "depends_on": [],
            "role": "core_logic",
            "verify_cmd": None,
            "target_files": ["code"],
        }

    steps = [
        dict(rev.bind_task("r", 1, task(i), profile), status=status)
        for i, status in enumerate(["SUCCEEDED", "REPLAN_REQUESTED"])
    ]
    state = {"active": 1, "pass": 1, "snapshot": {}, "requests": []}
    run = {
        "adaptive": state,
        "id": "r",
        "steps": steps,
        "goal": "test",
        "simulate": True,
        "repo_path": ".",
        "branch_name": "b",
        "worktree_path": ".",
        "wip_commit_sha": "w",
        "base_sha": "b",
    }
    raw = {
        "summary": "change",
        "tasks": [dict(task(2), depends_on=["t0"], replaces=["t1"], reason="scope")],
    }
    return run, profile, raw


def build(run, profile, raw):
    return rev.proposal(
        run,
        profile,
        raw,
        engine.plan_schema(profile["workers"]),
        engine.validate_plan,
        None,
        {"t0", "t1"},
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"replaces": []},
        {"replaces": ["t0"]},
        {"id": "t0"},
        {"id": "t1"},
        {"role": "planner"},
        {"sandbox": "workspace-write"},
        {"verify_cmd": "make"},
        {"reason": " "},
        {"depends_on": ["t1"]},
        {"depends_on": ["t2"]},
        {"depends_on": ["bad"]},
    ],
)
def test_reject(fields):
    run, profile, raw = candidate()
    raw["tasks"][0].update(fields)
    with pytest.raises((ValueError, jsonschema.ValidationError)):
        build(run, profile, raw)


def test_identity_and_atomicity(tmp_path):
    run, profile, raw = candidate()
    data = build(run, profile, raw)
    assert data["tasks"][0]["id"] == "r:v2:t2" and len(data["preserved"]) == 1
    db = StateDB(tmp_path / "db")
    db.create_run("r", ".", "test", True, True)
    with pytest.raises(RuntimeError), db.tx():
        db.add_revision("r", 2, data, rev.digest(data))
        raise RuntimeError()
    assert not db.revisions("r")
    db.add_revision("r", 2, data, rev.digest(data))
    db.decide_revision("r", 2, "rejected", {})
    with pytest.raises(ValueError):
        db.decide_revision("r", 2, "activated", {})
    db.update_run("r", status="FAILED")
    assert db.delete_history("r") and not db.revisions("r")
    db.close()


@pytest.mark.parametrize(
    "case", ["permission", "command", "reviewer", "cycle", "count", "duplicate", "no_reason"]
)
def test_continuity(case):
    run, profile, raw = candidate()
    old = run["steps"][1]
    current = raw["tasks"][0]
    if case == "permission":
        old["sandbox"] = "read-only"
    if case == "command":
        old["verify_cmd"] = "pytest -q"
    if case == "reviewer":
        old["reviewer"] = True
    if case == "cycle":
        raw["tasks"].append(dict(current, id="t3", depends_on=["t2"], replaces=[]))
        current["depends_on"] = ["t3"]
    if case == "count":
        raw["tasks"].extend(dict(current, id=f"t{i}", replaces=[]) for i in range(3, 10))
    if case == "duplicate":
        raw["tasks"].append(dict(current, replaces=[]))
    if case == "no_reason":
        raw["summary"] = " "
    with pytest.raises((ValueError, jsonschema.ValidationError)):
        build(run, profile, raw)
