from __future__ import annotations

import asyncio
import datetime
import graphlib
import hashlib
import json
import logging
import tempfile
import uuid
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import jsonschema

from . import adaptive, corrections, knowledge, revisions, runners
from .acceptance import profile_policy
from .adapters.antigravity import AntigravityAdapter
from .adapters.base import TokenUsage, WorkerOutcome
from .adapters.codex import CodexAdapter
from .config import EFFORT_ORDER, OrchestratorConfig, RoleConfig, get_project_root
from .db import StateDB, utc_now_iso
from .followup import AcceptanceWorkflow
from .proc import capture, kill_orphan_pgid
from .quota import QuotaMonitor
from .results import (
    BLOCKER_GUIDANCE,
    REVIEW_SCHEMA,
    command,
    inherited_findings,
    review_result,
    review_schema,
    verification_event,
)
from .worktree import (
    checkpoint_wip,
    create_peer_worktree,
    current_branch,
    list_deleted_test_files,
    pending_paths,
    reconcile_worktree,
    source_changes,
)

logger = logging.getLogger(__name__)

VERIFY_COMMANDS = {
    "pytest": ["pytest"],
    "pytest -q": ["pytest", "-q"],
    "python3 -m pytest": ["python3", "-m", "pytest"],
    "npm test": ["npm", "test"],
    "cargo test": ["cargo", "test"],
}


def plan_schema(roles, runner=None):
    schema = json.loads((get_project_root() / "plan.schema.json").read_text())
    schema["properties"]["tasks"]["items"]["properties"]["role"]["enum"] = list(roles)
    if runner:
        schema["properties"]["tasks"]["items"]["properties"]["verify_cmd"]["enum"].append(runners.ALIAS)
    return schema


def validate_plan(plan, roles, runner=None, *, preserved=()):
    # Keep provider schemas strict, but accept omitted and blank optional commands.
    if isinstance(plan, dict) and isinstance(plan.get("tasks"), list):
        for task in plan["tasks"]:
            if isinstance(task, dict):
                task["verify_cmd"] = command(task.get("verify_cmd"))
    jsonschema.validate(plan, plan_schema(roles, runner))
    graph = {key: set() for key in preserved}
    for t in plan["tasks"]:
        if t["id"] in graph or t["role"] not in roles:
            raise ValueError("Duplicate task ID or unknown role")
        if runner and t["verify_cmd"] == runners.ALIAS:
            t["verify_cmd"] = runners.label(runner)
        elif t["verify_cmd"] is not None and t["verify_cmd"] not in VERIFY_COMMANDS:
            raise ValueError("Unsupported verification command")
        graph[t["id"]] = set(t["depends_on"])
    if any(deps - graph.keys() for deps in graph.values()):
        raise ValueError("Unknown dependency")
    graphlib.TopologicalSorter(graph).prepare()


BroadcastFn = Callable[[dict[str, Any]], Coroutine[Any, Any, None]]


def _iso_after(seconds: int) -> str:
    dt = datetime.datetime.now(datetime.UTC) + datetime.timedelta(seconds=seconds)
    return dt.isoformat().replace("+00:00", "Z")


def _add_buffer_iso(reset_iso: str | None, fallback_sec: int, buffer_sec: int) -> str:
    if reset_iso:
        try:
            dt = datetime.datetime.fromisoformat(reset_iso.replace("Z", "+00:00"))
            dt = dt + datetime.timedelta(seconds=buffer_sec)
            return dt.isoformat().replace("+00:00", "Z")
        except ValueError:
            pass
    return _iso_after(fallback_sec + buffer_sec)


class OrchestratorEngine:
    def __init__(
        self,
        cfg: OrchestratorConfig,
        db: StateDB,
        quota: QuotaMonitor,
        broadcast: BroadcastFn,
    ):
        self.cfg = cfg
        self.db = db
        self.acceptance = AcceptanceWorkflow(self)
        self.workflow = adaptive.Workflow(self)
        self.quota = quota
        self.broadcast = broadcast
        log_dir = get_project_root() / "data" / "worker_logs"
        self.agy = AntigravityAdapter(cfg, log_dir=log_dir)
        self.codex = CodexAdapter(cfg)
        self._run_tasks: dict[str, asyncio.Task[None]] = {}
        self._checkpoint_locks: dict[str, asyncio.Lock] = {}
        self._wake_task: asyncio.Task[None] | None = None
        self._cancelled_runs: set[str] = set()
        self._resuming: set[str] = set()

    def reload_config(self, cfg: OrchestratorConfig) -> None:
        self.cfg = cfg
        self.quota.cfg = cfg
        self.agy.cfg = cfg
        self.codex.cfg = cfg

    async def emit(
        self,
        run_id: str,
        kind: str,
        payload: dict[str, Any],
        step_id: str | None = None,
    ) -> None:
        ev = self.db.record_event(run_id=run_id, kind=kind, payload=payload, step_id=step_id)
        await self.broadcast({"type": "event", "event": ev})

    async def broadcast_run_state(self, run_id: str) -> None:
        run = self.db.get_run(run_id)
        if run:
            if run["status"] == "SUCCEEDED" and not run["simulate"] and not run["review_of"]:
                run = await self.acceptance.inspect(run_id)
            # Full reports and discovery evidence are fetched by the selected monitor only.
            for step in run["steps"]:
                record = step.pop("handoff", None)
                if not step["reviewer"] and step["task_id"] != "plan":
                    step["output_text"] = (
                        None
                        if step.get("structured_json")
                        else knowledge.event_text(step["output_text"])
                    )
                    step["structured_json"] = None
                if record:
                    step["has_handoff"] = True
                    if not step["reviewer"] and record["validation"] != "fallback":
                        step["output_text"] = record.get("summary") or record.get("excerpt")
            if run["adaptive"]:
                run["adaptive"] = {k: run["adaptive"][k] for k in ("active", "pass", "limit")}
            await self.broadcast({"type": "run_state", "run": run})
            if run["review_of"]:
                await self.broadcast({"type": "review_update", "parent": run["review_of"]})
            if run["lineage"] and run["status"] in {"FAILED", "SUCCEEDED"}:
                await self.broadcast({"type": "review_update", "parent": run["lineage"]["parent"]})

    async def recover_on_boot(self) -> list[dict[str, Any]]:
        summary: list[dict[str, Any]] = []
        for rid in self.db.interrupted_runs():
            run = self.db.get_run(rid)
            wt = run["worktree_path"]
            try:
                expected = run["wip_commit_sha"]
                for sess in run["sessions"]:
                    binary = getattr(self.cfg.providers, sess["engine"]).binary
                    kill_orphan_pgid(
                        sess["pgid"], binary, sess["worktree_path"] if run["review_of"] else wt
                    )
                    expected = expected or sess["wip_commit_sha"]
                if run["status"] == adaptive.PAUSING:
                    for step in run["steps"]:
                        if step["status"] in {"RUNNING", "VERIFICATION_GATE", "OVERLOAD_BACKOFF"}:
                            self.db.record_event(rid, "attempt_interrupted", {}, step["id"])
                            self.db.transition_step(
                                step["id"],
                                "PREFLIGHT" if step["status"] != "RUNNING" else "CRASH_RECOVERY",
                                execution_status="INTERRUPTED",
                            )
                    await self.workflow.settle(rid, recovery=True)
                    summary.append(
                        {"run_id": rid, "reconciled": True, "detail": "Restored replan barrier"}
                    )
                    continue
                if run["status"] == adaptive.PLANNING:
                    planner = self.db.get_step(run["adaptive"]["planner"])
                    if planner["status"] == "PAUSED_QUOTA":
                        self.db.update_run(rid, status=adaptive.QUOTA)
                    else:
                        if planner["status"] not in {"FAILED", "SUCCEEDED"}:
                            self.db.transition_step(
                                planner["id"], "FAILED", execution_status="INTERRUPTED"
                            )
                        self.db.update_run(
                            rid,
                            status=adaptive.FAILED,
                            error="Planner interrupted. Authorize another pass.",
                        )
                    summary.append({"run_id": rid, "reconciled": True, "detail": "Planner stopped"})
                    continue
                msg = "Ready to resume"
                if run["review_of"]:
                    await self.acceptance.validate_round(run)
                elif wt and not run["simulate"]:
                    run["wip_commit_sha"] = expected
                    if run["lineage"]:
                        await corrections.check_workspace(
                            self.db, run, allow_dirty=True, recovering=True
                        )
                    await self._warn_files(run)
                    head = await reconcile_worktree(run, recovery=True)
                    await self._save_checkpoint(run, head)
                    msg = f"Worktree recovered at {head[:8]}"
                for step in run["steps"]:
                    if step["status"] in {"RUNNING", "VERIFICATION_GATE"}:
                        self.db.record_event(rid, "attempt_interrupted", {}, step["id"])
                        if step["verification_status"] == "RUNNING":
                            self._record_check(step, "ERROR", "Interrupted by server restart")
                    if (
                        step["status"] == "VERIFICATION_GATE"
                        and step["task_id"] != "plan"
                        and step["execution_status"] == "SUCCEEDED"
                        and step["verification_status"]
                        in {"PENDING", "RUNNING", "PASSED", "NOT_CONFIGURED"}
                    ):
                        # Preserve confirmed exits. Recheck the recovered tree without another agent turn.
                        continue
                    if step["status"] == "RUNNING":
                        self.db.transition_step(
                            step["id"], "CRASH_RECOVERY", execution_status="INTERRUPTED"
                        )
                    if step["status"] in {
                        "RUNNING",
                        "OVERLOAD_BACKOFF",
                        "VERIFICATION_GATE",
                        "CRASH_RECOVERY",
                    }:
                        self.db.transition_step(step["id"], "PREFLIGHT")
                states = {s["status"] for s in run["steps"]}
                status = "AWAITING_APPROVAL" if "AWAITING_APPROVAL" in states else "RECOVERED"
                self.db.update_run(rid, status=status)
                summary.append(dict(run_id=rid, reconciled=True, detail=msg))
            except Exception as exc:
                self.db.update_run(rid, status="FAILED", error=str(exc))
                summary.append(dict(run_id=rid, reconciled=False, detail=str(exc)))
        return summary

    def start_background_loops(self) -> None:
        if self._wake_task is None or self._wake_task.done():
            self._wake_task = asyncio.create_task(self._quota_wake_loop())

    async def shutdown(self) -> None:
        if self._wake_task and not self._wake_task.done():
            self._wake_task.cancel()
        for t in list(self._run_tasks.values()):
            if not t.done():
                t.cancel()
        await asyncio.gather(
            *self._run_tasks.values(),
            *([self._wake_task] if self._wake_task else []),
            return_exceptions=True,
        )
        await self.agy.close_all()

    def _schedule(self, rid, planning=False, simulate_quota_pause=False, replanning=False):
        async def dispatch():
            try:
                if replanning:
                    await self.workflow.run_planner(rid)
                elif planning:
                    await self._run_planning_and_dispatch(rid, simulate_quota_pause)
                else:
                    await self._execute_dag(rid, simulate_quota_pause)
            except Exception as exc:
                pending = self.db.get_run(rid)
                if pending and pending["status"] == adaptive.PAUSING:
                    await self.workflow.settle(rid)
                    return
                if pending and pending["status"] == adaptive.PLANNING:
                    self.db.update_run(rid, status=adaptive.FAILED, error="Interrupted planner pass")
                    logger.exception("Planner pass failed")
                    await self.broadcast_run_state(rid)
                    return
                for step in self.db.list_steps(rid):
                    if step["status"] not in {"FAILED", "SUCCEEDED"}:
                        self.db.transition_step(
                            step["id"],
                            "FAILED",
                            pause_reason=str(exc),
                            execution_status="FAILED"
                            if step["execution_status"] == "RUNNING"
                            else step["execution_status"],
                        )
                self.db.update_run(rid, status="FAILED", error=str(exc))
                await self.emit(rid, "run_error", {"error": str(exc)})
                await self.broadcast_run_state(rid)
            finally:
                if self._run_tasks.get(rid) is asyncio.current_task():
                    try:
                        await self.agy.close_run_workers(rid)
                    finally:
                        if self._run_tasks.get(rid) is asyncio.current_task():
                            self._run_tasks.pop(rid, None)
                            self._checkpoint_locks.pop(rid, None)

        self._run_tasks[rid] = asyncio.create_task(dispatch())

    async def _quota_wake_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(15)
                if self.cfg.policy.on_quota_exhausted != "wait_and_resume":
                    continue
                paused = self.db.list_steps_by_status(["PAUSED_QUOTA"])
                now_iso = utc_now_iso()
                runs_to_wake: set[str] = set()
                for step in paused:
                    wake_at = step.get("wake_at")
                    if wake_at and wake_at <= now_iso:
                        current = self.db.get_run(step["run_id"])
                        if current and (
                            current["status"] == "PAUSED_QUOTA"
                            and not step["retired"]
                            or current["status"] == adaptive.QUOTA
                            and current["adaptive"]["planner"] == step["id"]
                        ):
                            runs_to_wake.add(step["run_id"])
                for rid in runs_to_wake:
                    try:
                        await self.resume_run(rid, force_probe=True)
                    except (ValueError, OSError, RuntimeError, TimeoutError):
                        logger.exception("Cannot resume %s", rid)
            except asyncio.CancelledError:
                return
            except Exception:
                logger.exception("Quota wake loop failed")
                await asyncio.sleep(5)

    async def launch_run(
        self,
        repo_path: str,
        goal: str,
        simulate: bool = False,
        require_approval: bool | None = None,
        simulate_quota_pause: bool = False,
        profile: str | None = None,
        scenario: str = "standard",
    ) -> dict[str, Any]:
        run_id = f"run-{uuid.uuid4().hex[:8]}"
        if scenario != "standard" and not simulate:
            raise ValueError("Scenarios are dry-run only")
        req_app = (
            self.cfg.policy.require_plan_approval if require_approval is None else require_approval
        )
        # Pin the destination before returning control to the caller, even if planning is delayed.
        branch = None
        if not simulate:
            try:
                branch = await current_branch(repo_path)
            except (OSError, TimeoutError):
                branch = ""
        if scenario != "standard":
            adaptive.simulation_tasks(self.cfg.snapshot(profile), scenario)
        run = self.db.create_run(
            base_branch=branch,
            run_id=run_id,
            repo_path=repo_path,
            goal=goal,
            simulate=simulate,
            require_approval=req_app,
            profile=self.cfg.snapshot(profile),
        )
        self.db.update_run(
            run_id, adaptive_json=json.dumps(adaptive.initial(self.cfg.policy.max_replans, scenario))
        )
        run = self.db.get_run(run_id)
        self._schedule(run_id, True, simulate_quota_pause)
        await self.broadcast_run_state(run_id)
        return run

    async def approve_run(
        self,
        run_id: str,
        effort_overrides: dict[str, str] | None = None,
        approved_commands: list[str] | None = None,
    ) -> dict[str, Any]:
        run = self.db.get_run(run_id)
        if not run:
            raise KeyError(f"Run {run_id} not found")
        if run["status"] != "AWAITING_APPROVAL" or run_id in self._cancelled_runs:
            raise ValueError("Run is not awaiting approval")
        if run["lineage"]:
            await corrections.check_workspace(self.db, run)
            if (
                self.db.get_run(run_id)["status"] != "AWAITING_APPROVAL"
                or run_id in self._cancelled_runs
            ):
                raise ValueError("Plan changed while validating the correction")
        overrides = effort_overrides or {}
        pending = [s for s in run["steps"] if s["status"] == "AWAITING_APPROVAL"]
        commands = [s["verify_cmd"] for s in pending if s["verify_cmd"]]
        if not run["simulate"]:
            if commands != (approved_commands or []):
                raise ValueError("Explicit approval required for each host verification command")
            for command_name in commands:
                runners.resolve(run["repo_path"], command_name, VERIFY_COMMANDS)
        if overrides.keys() - {k for s in pending for k in (s["task_id"], s["id"])}:
            raise ValueError("Unknown effort override")
        with self.db.tx():
            for step in pending:
                keys = [k for k in (step["task_id"], step["id"]) if k in overrides]
                if len(keys) > 1:
                    raise ValueError("Duplicate override")
                effort = overrides[keys[0]] if keys else step["effort"]
                RoleConfig(provider=step["provider"], model=step["model"], effort=effort)
                self.db.transition_step(step["id"], "QUEUED", effort=effort, base_effort=effort)
            self.db.update_run(run_id, status="RUNNING")
            event = self.db.record_event(
                run_id,
                "plan_approved",
                {
                    "effort_overrides": overrides,
                    "commands": {s["id"]: s["verify_cmd"] for s in pending if s["verify_cmd"]},
                },
            )
            if not run["adaptive"] and self.db.run_profile(run_id):
                self.db.update_run(
                    run_id, adaptive_json=json.dumps(adaptive.initial(self.cfg.policy.max_replans))
                )
            revisions.first(self.db, run_id, {"approval_event": event["id"], **event["payload"]})
        self._schedule(run_id)
        await self.broadcast({"type": "event", "event": event})
        await self.broadcast_run_state(run_id)

        return self.db.get_run(run_id)  # type: ignore[return-value]

    async def resume_run(self, run_id: str, force_probe: bool = True) -> dict[str, Any]:
        if run_id in self._resuming:
            return self.db.get_run(run_id)
        self._resuming.add(run_id)
        try:
            return await self._resume(run_id)
        finally:
            self._resuming.discard(run_id)

    async def _resume(self, run_id):
        run = self.db.get_run(run_id)
        if not run:
            raise KeyError(f"Run {run_id} not found")
        if run["status"] == adaptive.QUOTA and run_id not in self._run_tasks:
            return await self.workflow.resume(run)
        if (
            run["status"] not in {"PAUSED_QUOTA", "RECOVERED"}
            or run_id in self._run_tasks
            or run_id in self._cancelled_runs
        ):
            return run
        if run["review_of"]:
            try:
                await self.acceptance.validate_round(run)
            except ValueError as exc:
                with self.db.tx():
                    for step in run["steps"]:
                        if step["status"] not in {"SUCCEEDED", "FAILED"}:
                            self.db.transition_step(step["id"], "FAILED", pause_reason=str(exc))
                    self.db.update_run(run_id, status="FAILED", error=str(exc))
                await self.broadcast_run_state(run_id)
                raise
        if run["lineage"] and run["worktree_path"]:
            await corrections.check_workspace(self.db, run)
        resumed = []
        for step in run["steps"]:
            if step["status"] != "PAUSED_QUOTA":
                continue
            if not run["simulate"]:
                report = await self.quota.get_quota(step["provider"], force=True)
                if (
                    run_id in self._cancelled_runs
                    or run_id in self._run_tasks
                    or self.db.get_run(run_id)["status"] != run["status"]
                ):
                    return self.db.get_run(run_id)
                headroom, reset, bucket = report.effective_headroom_for_model(step["model"])
                if not report.ok or headroom <= 0:
                    wake = _add_buffer_iso(reset, 300, self.cfg.policy.quota_resume_buffer_sec)
                    self.db.update_step_fields(
                        step["id"],
                        wake_at=wake,
                        pause_reason=report.error
                        or f"No confirmed headroom for {bucket or step['model']}",
                    )
                    continue
            resumed.append(step)
        if resumed or run["status"] == "RECOVERED":
            if not run["simulate"] and (run["worktree_path"] or run["steps"]):
                await reconcile_worktree(run)
                if run_id in self._cancelled_runs or self.db.get_run(run_id)["status"] != run["status"]:
                    return self.db.get_run(run_id)
            with self.db.tx():
                for step in resumed:
                    self.db.transition_step(step["id"], "PREFLIGHT", wake_at=None, pause_reason=None)
                self.db.update_run(run_id, status="RUNNING", error=None)
            planning = not run["steps"] or any(
                s["task_id"] == "plan" and s["status"] != "SUCCEEDED" for s in run["steps"]
            )
            self._schedule(run_id, planning)
            await self.emit(run_id, "run_resumed", {"resumed_steps": [s["task_id"] for s in resumed]})
        await self.broadcast_run_state(run_id)
        return self.db.get_run(run_id)

    async def cancel_run(self, run_id: str) -> dict[str, Any]:
        existing = self.db.get_run(run_id)
        if not existing or existing["status"] in {"SUCCEEDED", "FAILED"}:
            return existing or {}
        self._cancelled_runs.add(run_id)
        planner = existing["adaptive"].get("planner")
        if planner:
            current = self.db.get_step(planner)
            if current and current["status"] not in {"SUCCEEDED", "FAILED"}:
                self.db.transition_step(planner, "FAILED", execution_status="CANCELLED")
        t = self._run_tasks.get(run_id)
        if t and not t.done():
            t.cancel()
            await asyncio.gather(t, return_exceptions=True)
        self._run_tasks.pop(run_id, None)
        await self.agy.close_run_workers(run_id)
        await self.codex.cancel_run(run_id)
        run = self.db.get_run(run_id)
        if run:
            for s in run["steps"]:
                if s["status"] not in ("SUCCEEDED", "FAILED"):
                    if s["verification_status"] in {"PENDING", "RUNNING"}:
                        event = self._record_check(s, "CANCELLED", "Cancelled by operator")
                        await self.broadcast({"type": "event", "event": event})
                    self.db.transition_step(
                        s["id"],
                        "FAILED",
                        pause_reason="Cancelled by operator",
                        execution_status="CANCELLED"
                        if s["execution_status"] in {"RUNNING", "FINALIZING"}
                        else s["execution_status"],
                    )
            with self.db.tx():
                if run["status"] == adaptive.PROPOSED:
                    self.db.decide_revision(run_id, run["adaptive"]["pass"] + 1, "cancelled", {})
                self.db.update_run(run_id, status="FAILED", error="Cancelled by operator")
            await self.emit(run_id, "run_cancelled", {})
            await self.broadcast_run_state(run_id)
        return self.db.get_run(run_id) or {}

    def _profile(self, run_id):
        # Runs created before profiles existed retain their stored step pins.
        return self.db.run_profile(run_id) or self.cfg.snapshot()

    async def _run_planning_and_dispatch(
        self,
        run_id: str,
        simulate_quota_pause: bool = False,
    ) -> None:
        run = self.db.get_run(run_id)
        if not run:
            return
        self.db.update_run(run_id, status="PLANNING")
        await self.broadcast_run_state(run_id)
        if run["simulate"]:
            await self._plan_simulated(run_id, run["goal"], run["require_approval"])
        else:
            if not run["worktree_path"]:
                if (
                    run["base_branch"] is not None
                    and await current_branch(run["repo_path"]) != run["base_branch"]
                ):
                    raise ValueError("Destination branch changed before planning. Launch a new run.")
                if run["lineage"]:
                    await corrections.validate_chain(self.db, run)
                    start = run["lineage"]["start_sha"]
                    wt = await create_peer_worktree(run["repo_path"], run_id, start_sha=start)
                    workspace = {**vars(wt), "base_sha": run["base_sha"], "start_sha": start}
                else:
                    wt = await create_peer_worktree(run["repo_path"], run_id)
                    workspace = vars(wt)
                with self.db.tx():
                    self.db.update_run(
                        run_id,
                        repo_path=wt.repo_root,
                        worktree_path=wt.worktree_path,
                        branch_name=wt.branch_name,
                        base_branch=wt.base_branch
                        if run["base_branch"] is None
                        else run["base_branch"],
                        base_sha=workspace["base_sha"],
                    )
                    event = self.db.record_event(run_id, "worktree_ready", workspace)
                await self.broadcast({"type": "event", "event": event})
                if run["lineage"]:
                    await corrections.check_workspace(self.db, self.db.get_run(run_id))
            if not run["steps"]:
                self._insert_plan_steps(
                    run_id,
                    [
                        dict(
                            id="plan",
                            title="Plan",
                            role=self._profile(run_id)["planner"],
                            goal=run["goal"],
                        )
                    ],
                    False,
                )
            run = self.db.get_run(run_id)
            planner = next(s for s in run["steps"] if s["task_id"] == "plan")
            if planner["status"] != "PAUSED_QUOTA":
                await self._execute_single_step(run, planner)
            planner = self.db.get_step(planner["id"])
            if planner["status"] != "SUCCEEDED":
                self.db.update_run(run_id, status=planner["status"], error=planner["pause_reason"])
                await self.broadcast_run_state(run_id)
                return
        if self.db.get_run(run_id)["require_approval"]:
            self.db.update_run(run_id, status="AWAITING_APPROVAL", error=None)
            await self.broadcast_run_state(run_id)
            return
        self.db.update_run(run_id, status="RUNNING", error=None)
        await self._execute_dag(run_id, simulate_quota_pause)

    async def _plan_simulated(self, run_id: str, goal: str, require_approval: bool) -> None:
        self.db.update_run(
            run_id,
            worktree_path=f"../.orch-worktrees/sim-{run_id}",
            branch_name=f"orch/{run_id}",
            base_sha="a1b2c3d4e5f60718",
        )
        await self.emit(
            run_id,
            "worktree_ready",
            {
                "worktree_path": f"../.orch-worktrees/sim-{run_id}",
                "branch_name": f"orch/{run_id}",
                "base_sha": "a1b2c3d4e5f60718",
                "simulated": True,
            },
        )
        profile = self._profile(run_id)
        planner = RoleConfig.model_validate(profile["roles"][profile["planner"]])
        await self.emit(
            run_id,
            "worker_init",
            {
                "engine": planner.provider,
                "model": planner.model,
                "effort": planner.effort,
                "conversation_id": f"sim-plan-{run_id}",
            },
        )
        await asyncio.sleep(0.5)
        tasks = []
        limit = plan_schema(profile["workers"])["properties"]["tasks"]["maxItems"]
        ordered = sorted(profile["workers"], key=lambda k: profile["roles"][k].get("reviewer", False))
        for index, key in enumerate(ordered[:limit], 1):
            role = profile["roles"][key]
            purpose = role["description"] or role["name"] or key
            tasks.append(
                {
                    "id": f"t{index}",
                    "title": role["name"] or key,
                    "role": key,
                    "goal": f"{purpose}: {goal}",
                    "target_files": [],
                    "verify_cmd": None if role["sandbox"] == "read-only" else "pytest -q",
                    "depends_on": [f"t{index - 1}"] if index > 1 else [],
                }
            )
        scenario = self.db.get_run(run_id)["adaptive"].get("scenario", "standard")
        if scenario != "standard":
            tasks = adaptive.simulation_tasks(profile, scenario)
            validate_plan({"summary": "Simulation", "tasks": tasks}, profile["workers"])
        summary = f"Simulated {profile['name']} plan for: {goal}"
        self.db.update_run(run_id, plan_summary=summary)
        with self.db.tx():
            self._insert_plan_steps(run_id, tasks, require_approval)
            if not require_approval:
                revisions.first(self.db, run_id, {"automatic": True})
        await self.emit(run_id, "plan_generated", {"summary": summary, "tasks": tasks})

    def _insert_plan_steps(
        self,
        run_id: str,
        tasks: list[dict[str, Any]],
        require_approval: bool,
        version: int = 1,
        preserved=(),
    ) -> None:
        initial_status = "AWAITING_APPROVAL" if require_approval else "QUEUED"
        profile = self._profile(run_id)
        by_id = {**{key: {} for key in preserved}, **{t["id"]: t for t in tasks}}
        writers = {
            t["id"] for t in tasks if profile["roles"][t["role"]]["sandbox"] == "workspace-write"
        }

        def ancestors(task):
            deps = set(task.get("depends_on", []))
            return deps.union(*(ancestors(by_id[dep]) for dep in deps))

        for t in tasks:
            role_name = t["role"]
            rcfg = RoleConfig.model_validate(profile["roles"][role_name])
            reviewer = t["id"] != "plan" and rcfg.reviewer
            if reviewer and not writers.issubset(ancestors(t)):
                raise ValueError("Independent review must depend on all implementation tasks")
            self.db.create_step(
                {
                    "id": f"{run_id}:{t['id']}" if version == 1 else f"{run_id}:v{version}:{t['id']}",
                    "plan_version": version,
                    "run_id": run_id,
                    "task_id": t["id"],
                    "title": t["title"],
                    "role": role_name,
                    "reviewer": reviewer,
                    "provider": rcfg.provider,
                    "model": rcfg.model,
                    "effort": t["base_effort"] if version > 1 else rcfg.effort,
                    "base_effort": t["base_effort"] if version > 1 else rcfg.effort,
                    "sandbox": rcfg.sandbox,
                    "escalate_to": list(rcfg.escalate_to),
                    "goal": t["goal"],
                    "target_files": t.get("target_files") or [],
                    "verify_cmd": t.get("verify_cmd"),
                    "depends_on": t.get("depends_on") or [],
                    "status": initial_status,
                }
            )

    async def _execute_dag(self, run_id: str, simulate_quota_pause: bool = False) -> None:
        sim_pause_triggered = False

        while True:
            if run_id in self._cancelled_runs:
                return
            run = self.db.get_run(run_id)
            if not run:
                return
            if run["status"] == adaptive.PAUSING:
                await self.workflow.settle(run_id)
                return
            if run["status"] in adaptive.BARRIERS:
                return
            steps = run["steps"]
            by_task_id = {s["task_id"]: s for s in steps}
            paused_providers = {s["provider"] for s in steps if s["status"] == "PAUSED_QUOTA"}

            ready: list[dict[str, Any]] = []
            for s in steps:
                if s["status"] not in ("QUEUED", "PREFLIGHT", "VERIFICATION_GATE"):
                    continue
                if s["provider"] in paused_providers:
                    continue
                deps = s.get("depends_on") or []
                if all(by_task_id.get(d, {}).get("status") == "SUCCEEDED" for d in deps):
                    ready.append(s)

            if not ready:
                statuses = {s["status"] for s in steps}
                if "PAUSED_QUOTA" in statuses:
                    self.db.update_run(run_id, status="PAUSED_QUOTA")
                elif "FAILED" in statuses:
                    for blocked in steps:
                        if blocked["status"] in {"QUEUED", "PREFLIGHT"}:
                            self.db.transition_step(
                                blocked["id"], "FAILED", pause_reason="Dependency failed"
                            )
                    self.db.update_run(run_id, status="FAILED")
                elif statuses and statuses <= {"SUCCEEDED"}:
                    if run["review_of"]:
                        await self.acceptance.validate_round(run)
                    elif run["lineage"]:
                        await corrections.inspect_changes(self.db, run)
                    self.db.update_run(run_id, status="SUCCEEDED")
                else:
                    raise ValueError("No runnable tasks in unfinished plan")
                await self.broadcast_run_state(run_id)
                return

            # Concurrent readers may share a snapshot. Writes and Git checkpoints are exclusive.
            readers = {}
            for step in ready:
                if step["sandbox"] == "read-only" and not step["verify_cmd"]:
                    readers.setdefault(step["provider"], step)
            if len(readers) > 1:
                async with asyncio.TaskGroup() as group:
                    for step in readers.values():
                        group.create_task(self._execute_single_step(run, step))
                continue
            step = ready[0]
            if run_id in self._cancelled_runs:
                return
            do_sim_pause = (
                run["simulate"]
                and simulate_quota_pause
                and not sim_pause_triggered
                and step["task_id"] == ("t2" if len(steps) > 1 else "t1")
            )
            if do_sim_pause:
                sim_pause_triggered = True
            await self._execute_single_step(run, step, trigger_sim_pause=do_sim_pause)

    async def _warn_files(self, run, step=None):
        if step and not step.get("target_files"):
            return
        tracked, new = await pending_paths(run["worktree_path"])
        if step:
            targets = {name.removeprefix("./") for name in step.get("target_files", [])}
            paths = sorted(set(tracked + new) - targets)
            reason = f"{step['task_id']} outside target_files"
        else:
            paths = new
            reason = "Untracked files pending checkpoint"
        if paths:
            await self.emit(
                run["id"],
                "file_warning",
                {
                    "message": f"{reason} ({len(paths)}): {json.dumps(paths[:32])}",
                    "count": len(paths),
                    "task_id": step["task_id"] if step else None,
                },
                step["id"] if step else None,
            )

    async def _checkpoint(self, run, message: str) -> str | None:
        if run["review_of"]:
            await self.acceptance.validate_round(run)
            return run["wip_commit_sha"]
        # Concurrent readers share one worktree and Git index.
        rid = run["id"]
        async with self._checkpoint_locks.setdefault(rid, asyncio.Lock()):
            if run["lineage"]:
                await corrections.check_workspace(self.db, self.db.get_run(rid), allow_dirty=True)
            await self._warn_files(run)
            sha = await checkpoint_wip(run["worktree_path"], message)
            if not sha:
                raise RuntimeError("Checkpoint HEAD unavailable")
            await self._save_checkpoint(run, sha)
            return sha

    async def _save_checkpoint(self, run, sha):
        changed = None
        if run["base_sha"]:
            try:
                changed = await source_changes(run["worktree_path"], run["base_sha"], sha)
            except (OSError, RuntimeError, TimeoutError):
                logger.exception("Could not compare checkpoint %s", sha)
        self.db.update_run(run["id"], wip_commit_sha=sha, source_changes=changed)

    async def _dispatch_attempt(self, run, step, attempt, trigger_sim_pause) -> WorkerOutcome | None:
        run_id, step_id = run["id"], step["id"]
        if step["status"] != "PREFLIGHT":
            step = self.db.transition_step(step_id, "PREFLIGHT")
        if not run["simulate"]:
            if run["lineage"]:
                await corrections.check_workspace(
                    self.db,
                    self.db.get_run(run_id),
                    allow_dirty=attempt > 1 and step["sandbox"] == "workspace-write",
                )
            if (
                step["plan_version"] > 1
                and not step["retired"]
                and not any(
                    s["plan_version"] == step["plan_version"] and s["dispatch_count"]
                    for s in run["steps"]
                )
                and await adaptive.identity(run) != run["adaptive"]["snapshot"]
            ):
                raise ValueError("Approved starting checkpoint changed before dispatch")
            if step["verify_cmd"] and not self.db.command_approved(run_id, step_id, step["verify_cmd"]):
                raise ValueError("Missing command approval. Replan this run before execution.")
            report = await self.quota.get_quota(step["provider"], force=True)
            headroom, reset, bucket = report.effective_headroom_for_model(step["model"])
            if not report.ok or headroom <= 0:
                sha = await self._checkpoint(run, "chore(orch): quota preflight checkpoint")
                wake = _add_buffer_iso(reset, 300, self.cfg.policy.quota_resume_buffer_sec)
                self.db.transition_step(
                    step_id,
                    "PAUSED_QUOTA",
                    wake_at=wake,
                    pause_reason=report.error or f"No confirmed headroom for {bucket or step['model']}",
                )
                await self.emit(
                    run_id,
                    "paused_quota",
                    dict(bucket=bucket, wake_at=wake, wip_commit_sha=sha),
                    step_id,
                )
                return
        try:
            self.workflow.guard(run_id, step)
        except adaptive.DispatchStopped:
            return
        dispatch = step["dispatch_count"] + 1
        sess = self.db.get_worker_session(run_id, step_id)
        resume_sid = sess["external_session_id"] if sess else None
        block, supplied = knowledge.dependencies(run, step)
        prompt = self._build_step_prompt(run, step, resume_sid, dependency_block=block)
        step = self.db.transition_step(
            step_id,
            "RUNNING",
            dispatch_count=dispatch,
            supplied_json=json.dumps(supplied),
            execution_status="RUNNING",
            verification_status="PENDING" if step["verify_cmd"] else "NOT_CONFIGURED",
            review_verdict=None,
            blocker_kind=None,
            resolved_json=None,
            output_text=None,
            structured_json=None,
            verify_output=None,
        )

        if supplied:
            await self.emit(
                run_id,
                "handoff_injected",
                {"sources": supplied, "bytes": len(block.encode()), "attempt": dispatch},
                step_id,
            )
        await self.emit(
            run_id,
            "step_dispatched",
            {
                "task_id": step["task_id"],
                "provider": step["provider"],
                "model": step["model"],
                "effort": step["effort"],
                "sandbox": step["sandbox"],
                "attempt": dispatch,
                "resumed_session": resume_sid,
            },
            step_id=step_id,
        )

        await self.broadcast_run_state(run_id)
        token = adaptive.dispatch_guard.set(lambda: self.workflow.guard(run_id, step))
        try:
            adaptive.check_dispatch()
            if run["simulate"]:
                outcome = await self._run_simulated_worker(run, step, attempt, trigger_sim_pause)
            else:
                outcome = await self._run_live_worker(run, step, prompt, resume_sid)
        except adaptive.DispatchStopped:
            self.db.transition_step(
                step_id, "CRASH_RECOVERY", execution_status="INTERRUPTED", supplied_json=None
            )
            await self.emit(run_id, "attempt_interrupted", {}, step_id)
            self.db.transition_step(step_id, "PREFLIGHT")
            return
        finally:
            adaptive.dispatch_guard.reset(token)
        if run_id in self._cancelled_runs:
            return
        self._store_usage(step, vars(outcome.usage))
        return outcome

    def _required_findings(self, run):
        return inherited_findings(self.db.get_run(run["review_of"]) if run["review_of"] else run)

    async def _execute_single_step(
        self,
        run: dict[str, Any],
        step: dict[str, Any],
        trigger_sim_pause: bool = False,
    ) -> None:
        run_id = run["id"]
        step_id = step["id"]

        if step["status"] == "QUEUED":
            step = self.db.transition_step(step_id, "PREFLIGHT")
            await self.broadcast_run_state(run_id)

        resume_gate = step["status"] == "VERIFICATION_GATE"
        while True:
            step = self.db.get_step(step_id)
            attempt = int(step["attempt"]) + 1
            if resume_gate:
                resume_gate = False
                if step["execution_status"] != "SUCCEEDED":
                    raise ValueError("Cannot recover verification without a completed agent turn")
                outcome = WorkerOutcome("SUCCESS", response_text=step["output_text"] or "")
            else:
                outcome = await self._dispatch_attempt(run, step, attempt, trigger_sim_pause)
                trigger_sim_pause = False
                if outcome is None:
                    return
                if outcome.status == "SUCCESS":
                    current = self.db.get_step(step_id)
                    request = adaptive.discovery(run, current, outcome)
                    if request:
                        if step["provider"] == "antigravity" and not run["simulate"]:
                            outcome = await self.agy.finish_step(run_id, step_id, outcome)
                        if outcome.status == "SUCCESS":
                            await self.workflow.request(run_id, current, request)
                            return
                if outcome.status == "SUCCESS":
                    verdict, findings = None, ""
                    if step["reviewer"] and not run["simulate"]:
                        verdict, findings = review_result(
                            outcome.structured_output, self._required_findings(run)
                        )
                        if (
                            (run["review_of"] or run["lineage"])
                            and verdict == "ACCEPTED"
                            and not findings.strip()
                        ):
                            verdict = "INCONCLUSIVE"
                    resident = (
                        step["provider"] == "antigravity"
                        and outcome.exit_code is None
                        and not run["simulate"]
                    )
                    self.db.transition_step(
                        step_id,
                        "VERIFICATION_GATE",
                        output_text=findings or outcome.response_text,
                        structured_json=knowledge.stored_result(step, outcome),
                        execution_status="FINALIZING" if resident else "SUCCEEDED",
                        review_verdict=verdict,
                        resolved_json=(
                            json.dumps(outcome.structured_output.get("resolved_findings", []))
                            if verdict == "ACCEPTED"
                            else None
                        ),
                        blocker_kind=(
                            outcome.structured_output.get("blocker_kind", "UNSPECIFIED")
                            if verdict == "BLOCKED"
                            else None
                        ),
                        checkpoint_sha=(run["wip_commit_sha"] or run["base_sha"]) if verdict else None,
                    )
                    if verdict:
                        await self.emit(run_id, "review_result", {"verdict": verdict}, step_id)
            if outcome.status == "SUCCESS":
                if step["task_id"] == "plan":
                    plan = outcome.structured_output
                    if step["retired"]:
                        await self.workflow.propose(run, step, plan)
                        return
                    validate_plan(
                        plan, self._profile(run_id)["workers"], runners.project_runner(run["repo_path"])
                    )
                    if run["lineage"]:
                        roles = self._profile(run_id)["roles"]
                        assigned = [roles[t["role"]] for t in plan["tasks"]]
                        if not any(r["reviewer"] for r in assigned) or not any(
                            r["sandbox"] == "workspace-write" for r in assigned
                        ):
                            raise ValueError(
                                "Corrective plans require a writer and independent cumulative review."
                            )
                    approval = run["require_approval"] or any(t["verify_cmd"] for t in plan["tasks"])
                    with self.db.tx():
                        self.db.update_run(
                            run_id, plan_summary=plan["summary"], require_approval=int(approval)
                        )
                        self._insert_plan_steps(run_id, plan["tasks"], approval)
                        if not approval:
                            revisions.first(self.db, run_id, {"automatic": True})
                        self.db.transition_step(
                            step_id,
                            "SUCCEEDED",
                            attempt=attempt,
                            pause_reason=None,
                            execution_status="SUCCEEDED",
                        )
                    await self.emit(run_id, "plan_generated", plan)
                    return
                await self.broadcast_run_state(run_id)

                try:
                    status, v_out = await self._run_verification_gate(run, step, attempt)
                except (OSError, RuntimeError, ValueError, TimeoutError) as exc:
                    status, v_out = "ERROR", str(exc) or type(exc).__name__
                event = self._record_check(step, status, v_out)
                await self.broadcast({"type": "event", "event": event})

                demo_failure = (
                    run["simulate"] and step["task_id"] == "t2" and attempt == 1 and step["verify_cmd"]
                )
                v_ok = status in {"PASSED", "NOT_CONFIGURED", "SKIPPED"} and not demo_failure
                if v_ok:
                    self.db.update_step_fields(step_id, last_error_hash=None, consecutive_same_error=0)
                if (
                    not run["simulate"]
                    and step["provider"] == "antigravity"
                    and (
                        v_ok
                        or status in {"ERROR", "TIMED_OUT"}
                        or attempt > self.cfg.policy.max_retries_per_task
                    )
                ):
                    outcome = await self.agy.finish_step(run_id, step_id, outcome)
                    if outcome.status != "SUCCESS":
                        self.db.transition_step(step_id, "RUNNING")
                if outcome.status == "SUCCESS" and not v_ok:
                    self.db.update_step_fields(step_id, attempt=attempt, execution_status="SUCCEEDED")

            if outcome.status != "SUCCESS":
                self.db.update_step_fields(
                    step_id,
                    execution_status="INTERRUPTED"
                    if outcome.status in {"QUOTA_EXHAUSTED", "OVERLOAD"}
                    else "FAILED",
                    review_verdict=None,
                )
            if outcome.status == "QUOTA_EXHAUSTED":
                wip_sha = run.get("wip_commit_sha")
                if not run["simulate"] and run.get("worktree_path"):
                    await self._warn_files(run, step)
                    wip_sha = await self._checkpoint(
                        run,
                        f"chore(orch): WIP checkpoint on quota pause ({step['task_id']})",
                    )
                    if self.db.get_worker_session(run_id, step_id):
                        self.db.upsert_worker_session(
                            run_id=run_id,
                            step_id=step_id,
                            engine=step["provider"],
                            model=step["model"],
                            effort=step["effort"],
                            worktree_path=run["worktree_path"],
                            status="PAUSED_QUOTA",
                            external_session_id=outcome.external_session_id,
                            wip_commit_sha=wip_sha,
                        )

                self.db.transition_step(
                    step_id,
                    "PAUSED_QUOTA",
                    wake_at=_iso_after(3600),
                    pause_reason=outcome.error_message or "Quota limit reached",
                )
                reset_iso: str | None = None
                if not run["simulate"]:
                    try:
                        fresh = await self.quota.get_quota(step["provider"], force=True)
                        if fresh.ok:
                            _, reset_iso, _ = fresh.effective_headroom_for_model(step["model"])
                    except Exception:
                        logger.exception("Quota reset time unavailable for %s", step_id)
                wake_at = _add_buffer_iso(
                    reset_iso,
                    outcome.reset_after_seconds or 3600,
                    self.cfg.policy.quota_resume_buffer_sec,
                )
                self.db.update_step_fields(step_id, wake_at=wake_at)
                await self.emit(
                    run_id,
                    "paused_quota",
                    {
                        "provider": step["provider"],
                        "model": step["model"],
                        "effort": step["effort"],
                        "wip_commit_sha": wip_sha,
                        "wake_at": wake_at,
                        "reason": outcome.error_message,
                    },
                    step_id=step_id,
                )
                await self.broadcast_run_state(run_id)
                return

            if outcome.status == "OVERLOAD":
                ov = int(step["overload_retries"]) + 1
                if ov > self.cfg.policy.max_overload_retries:
                    self.db.transition_step(
                        step_id,
                        "FAILED",
                        pause_reason=f"Exceeded max overload retries ({ov}): {outcome.error_message}",
                    )
                    await self.broadcast_run_state(run_id)
                    return
                delay = min(60, 5 * (2 ** (ov - 1)))
                self.db.transition_step(
                    step_id,
                    "OVERLOAD_BACKOFF",
                    overload_retries=ov,
                    pause_reason=f"Transient overload ({outcome.error_message}); retrying in {delay}s",
                )
                await self.emit(
                    run_id,
                    "overload_backoff",
                    {"retry": ov, "delay_sec": delay, "error": outcome.error_message},
                    step_id=step_id,
                )
                await self.broadcast_run_state(run_id)
                await asyncio.sleep(delay)
                continue

            if outcome.status != "SUCCESS":
                self.db.transition_step(
                    step_id,
                    "FAILED",
                    output_text=outcome.response_text,
                    pause_reason=outcome.error_message or f"Worker failed ({outcome.status})",
                )
                await self.emit(
                    run_id,
                    "step_failed",
                    {"error": outcome.error_message, "denied_actions": outcome.denied_actions},
                    step_id=step_id,
                )
                await self.broadcast_run_state(run_id)
                return

            if status in {"ERROR", "TIMED_OUT"}:
                self.db.transition_step(step_id, "FAILED", pause_reason=v_out)
                await self.broadcast_run_state(run_id)
                return

            if v_ok:
                sha = None
                if not run["simulate"] and run.get("worktree_path"):
                    sha = await self._checkpoint(
                        run,
                        f"feat(orch): completed {step['task_id']} - {step['title']}",
                    )
                if step["reviewer"]:
                    # The verdict covers the tree inspected before any host command ran.
                    sha = self.db.get_step(step_id)["checkpoint_sha"]
                event = self.db.complete_worker(
                    step_id,
                    pause_reason=None,
                    checkpoint_sha=sha,
                    execution_status="SUCCEEDED",
                    attempt=attempt,
                )
                if event:
                    await self.broadcast({"type": "event", "event": event})
                await self.broadcast_run_state(run_id)
                return

            err_hash = hashlib.sha256(v_out.strip().encode("utf-8")).hexdigest()[:16]
            same_cnt = (
                int(step["consecutive_same_error"]) + 1
                if step.get("last_error_hash") == err_hash
                else 1
            )
            self.db.update_step_fields(
                step_id, last_error_hash=err_hash, consecutive_same_error=same_cnt
            )

            if same_cnt >= self.cfg.policy.max_consecutive_same_error:
                self.db.transition_step(
                    step_id,
                    "FAILED",
                    pause_reason=f"Loop guard tripped: identical verification failure repeated {same_cnt}x",
                )
                await self.broadcast_run_state(run_id)
                return

            if attempt > self.cfg.policy.max_retries_per_task:
                self.db.transition_step(
                    step_id,
                    "FAILED",
                    pause_reason=f"Verification failed after {attempt} attempts",
                )
                await self.broadcast_run_state(run_id)
                return

            ladder: list[str] = step.get("escalate_to") or []
            next_effort = step["effort"]
            for level in ladder:
                if EFFORT_ORDER.index(level) > EFFORT_ORDER.index(step["effort"]):
                    next_effort = level
                    break

            self.db.update_step_fields(step_id, effort=next_effort)
            await self.emit(
                run_id,
                "effort_escalated",
                {
                    "task_id": step["task_id"],
                    "provider": step["provider"],
                    "model": step["model"],
                    "from_effort": step["effort"],
                    "to_effort": next_effort,
                    "next_attempt": step["dispatch_count"] + 2,
                },
                step_id=step_id,
            )
            await self.broadcast_run_state(run_id)

    def _build_step_prompt(self, run, step, resume_sid, *, dependency_block=None):
        cmd = step.get("verify_cmd")
        if cmd and cmd.startswith(runners.ALIAS + " "):
            # The operator sees the exact host command. Agents only need the alias and results.
            step = {
                **step,
                "verify_cmd": runners.ALIAS,
                "verify_output": (step.get("verify_output") or "").replace(cmd, runners.ALIAS),
            }
        prompt = self._task_prompt(run, step, resume_sid)
        if dependency_block is None:
            dependency_block, _ = knowledge.dependencies(run, step)
        return prompt + dependency_block

    def _task_prompt(
        self,
        run: dict[str, Any],
        step: dict[str, Any],
        resume_sid: str | None,
    ) -> str:
        if (
            resume_sid
            and step.get("verify_output")
            and step.get("last_error_hash")
            and int(step["attempt"]) >= 1
        ):
            return (
                f"Verification command `{step.get('verify_cmd')}` failed on the previous attempt.\n\n"
                f"Exact verification output:\n```\n{step['verify_output'][-3000:]}\n```\n\n"
                f"Fix the root cause without weakening or deleting existing tests, then summarize your fix."
            )
        if resume_sid and run.get("wip_commit_sha"):
            return (
                f"Execution has resumed. "
                f"Your worktree is preserved at WIP commit {run['wip_commit_sha']}. "
                f"Inspect `git status` and `git diff`, then continue task '{step['title']}' "
                f"without redoing already-completed edits.\n\nGoal: {step['goal']}"
            )
        files_hint = (
            "\nScoped target files: " + ", ".join(step["target_files"])
            if step.get("target_files")
            else ""
        )
        return (
            f"Task {step['task_id']}: {step['title']}\n"
            f"Role: {step['role']} (sandbox={step['sandbox']})\n"
            f"Goal: {step['goal']}{files_hint}\n"
            f"Verification command to satisfy: {step.get('verify_cmd') or 'not configured'}"
        )

    def _store_usage(self, step, reported):
        # Both the stream and final outcome are relative to the same dispatch snapshot.
        if not any(reported.values()):
            return
        usage = TokenUsage(
            **{
                key: step["token_usage"].get(key, 0) + reported.get(key, 0)
                for key in vars(TokenUsage())
            }
        )
        if not reported.get("total_tokens"):
            usage.total_tokens += reported.get("input_tokens", 0) + reported.get("output_tokens", 0)
        totals = usage.to_dict()
        if step["provider"] == "openai" and usage.input_tokens:
            totals["cache_hit_pct"] = round(100 * usage.cache_read_tokens / usage.input_tokens, 1)
        self.db.update_step_fields(step["id"], token_usage=totals)

    async def _run_live_worker(
        self,
        run: dict[str, Any],
        step: dict[str, Any],
        prompt: str,
        resume_sid: str | None,
    ) -> WorkerOutcome:
        run_id = run["id"]
        step_id = step["id"]
        wt = run["worktree_path"]

        async def _on_ev(kind: str, payload: dict[str, Any]) -> None:
            if kind == "usage_reported":
                self._store_usage(step, payload["usage"])
                return
            if kind in {"raw_event", "item_event", "step_update"} and knowledge.size(payload) > 8192:
                payload = {"engine": step["provider"], "truncated": True}
            await self.emit(run_id, kind, payload, step_id=step_id)

        async def _on_sid(sid: str, pid: int | None, pgid: int | None) -> None:
            self.db.upsert_worker_session(
                run_id=run_id,
                step_id=step_id,
                engine=step["provider"],
                model=step["model"],
                effort=step["effort"],
                worktree_path=wt,
                status="RUNNING",
                external_session_id=sid,
                base_sha=run.get("base_sha"),
                pid=pid,
                pgid=pgid,
            )

        profile = self.db.run_profile(run_id)
        if profile:
            role = profile["roles"][step["role"]]
            context = (
                f"Role: {role['name'] or step['role']}\n{role['description']}\n{role['instructions']}\n"
            )
        else:
            context = ""
        if step["task_id"] == "plan" or step["reviewer"]:
            if step["reviewer"]:
                required = self._required_findings(run)
                schema = review_schema(required) if required else REVIEW_SCHEMA
                prompt = (
                    context
                    + prompt
                    + f"\nReview the cumulative changes from baseline {run['base_sha']}. "
                    "Return your own independent verdict and findings using the supplied schema. "
                    "Use INCONCLUSIVE if the evidence is insufficient."
                )
            else:
                profile = profile or self.cfg.snapshot()
                roster = {
                    key: {
                        k: profile["roles"][key].get(k)
                        for k in ("name", "description", "sandbox", "reviewer")
                    }
                    for key in profile["workers"]
                }
                runner = runners.project_runner(run["repo_path"])
                schema = plan_schema(roster, runner)
                choices = list(VERIFY_COMMANDS) + ([runners.ALIAS] if runner else [])
                prompt = (
                    context
                    + "Inspect the repository read-only. Plan only the tasks needed for the goal. "
                    "Choose role IDs from this roster and respect sandbox permissions. "
                    "Reviewers must depend on all workspace-write tasks. "
                    f"Review required for merge: {profile.get('require_review', False)}. "
                    f"Verification mode for merge: {profile_policy(profile)['verification_mode']}. "
                    "External verification is recorded separately by the operator. "
                    "Never plan external procedures as worker tasks or host commands. "
                    f"Workers: {json.dumps(roster)}\n"
                    f"Use only {choices} or null for verify_cmd. "
                    f"{'Prefer studio-test for this project. ' if runner else ''}Goal: {run['goal']}"
                )
            if step.get("retired"):
                schema = revisions.revision_schema(schema)
                prompt += await self.workflow.planner_context(run)
            followup = bool(run["review_of"])
            if followup:
                prompt = context + await self.acceptance.prompt(run)
            if run["lineage"]:
                prompt += corrections.mission(run)
            if step["reviewer"]:
                prompt = BLOCKER_GUIDANCE + "\n" + prompt
                if "resolved_findings" in schema["properties"]:
                    prompt = (
                        "List only fully resolved historical finding IDs in resolved_findings. "
                        "ACCEPTED requires every inherited finding ID exactly once. Explain each resolution.\n"
                        + prompt
                    )
            with tempfile.TemporaryDirectory(prefix="orch-schema-") as directory:
                if followup:
                    # Only the supplied diff is needed. Do not load project tools or instructions.
                    wt = directory
                path = Path(directory) / (
                    "review.schema.json" if step["reviewer"] else "plan.schema.json"
                )
                path.write_text(json.dumps(schema), encoding="utf-8")
                if step["provider"] == "antigravity":
                    return await self.agy.run_structured_plan(
                        run_id,
                        wt,
                        step["model"],
                        step["effort"],
                        prompt,
                        path,
                        _on_ev,
                        _on_sid,
                        resume_conversation_id=resume_sid,
                        evidence_only=followup,
                    )
                return await self.codex.execute_step(
                    run_id,
                    step_id,
                    wt,
                    step["model"],
                    step["effort"],
                    "read-only",
                    prompt,
                    resume_sid,
                    _on_ev,
                    _on_sid,
                    output_schema_path=path,
                    evidence_only=followup,
                )
        contract = (
            adaptive.worker_instruction(step) if run.get("adaptive") else knowledge.REPORT_INSTRUCTION
        )
        prompt = context + contract + prompt
        if run["lineage"]:
            prompt += corrections.mission(run)
        if step["provider"] == "antigravity":
            return await self.agy.execute_step(
                run_id=run_id,
                step_id=step_id,
                worktree_path=wt,
                model=step["model"],
                effort=step["effort"],
                sandbox=step["sandbox"],
                prompt=prompt,
                resume_conversation_id=resume_sid,
                on_event=_on_ev,
                on_session_id=_on_sid,
            )
        return await self.codex.execute_step(
            run_id=run_id,
            step_id=step_id,
            worktree_path=wt,
            model=step["model"],
            effort=step["effort"],
            sandbox=step["sandbox"],
            prompt=prompt,
            resume_thread_id=resume_sid,
            on_event=_on_ev,
            on_session_id=_on_sid,
        )

    def _record_check(self, step, status, output):
        cmd = step["verify_cmd"]
        if not cmd:
            status = "NOT_CONFIGURED"
        with self.db.tx():
            self.db.update_step_fields(
                step["id"], verification_status=status, verify_output=output or None
            )
            return self.db.record_event(
                step["run_id"],
                "verification_result",
                verification_event(cmd, status, output),
                step["id"],
            )

    async def _run_verification_gate(self, run, step, attempt) -> tuple[str, str]:
        if run["review_of"]:
            return "NOT_CONFIGURED", ""
        cmd = step.get("verify_cmd")
        if run["simulate"]:
            if not cmd:
                return "NOT_CONFIGURED", ""
            await asyncio.sleep(0.4)
            return "SKIPPED", "Dry run. No host command executed."

        wt = run["worktree_path"]
        await self._warn_files(run, step)
        deleted_tests = await list_deleted_test_files(wt, run["base_sha"])
        if deleted_tests:
            return "ERROR", f"Tamper check failed: test files removed or disabled: {deleted_tests}"
        if not cmd:
            return "NOT_CONFIGURED", ""
        if not self.db.command_approved(run["id"], step["id"], cmd):
            raise ValueError("Unapproved verification command")
        self.db.update_step_fields(step["id"], verification_status="RUNNING", verify_output=None)
        await self.emit(run["id"], "verification_started", {"verify_cmd": cmd}, step["id"])
        await self.broadcast_run_state(run["id"])
        self.workflow.guard(run["id"], step)
        if not self.db.command_approved(run["id"], step["id"], cmd):
            raise ValueError("Verification approval changed")
        try:
            rc, out, err = await capture(
                runners.resolve(run["repo_path"], cmd, VERIFY_COMMANDS), wt, timeout=300
            )
        except TimeoutError:
            return "TIMED_OUT", f"Verification timed out: {cmd}"
        output = (out + b"\n" + err).decode(errors="replace").strip()
        status = "ERROR" if rc < 0 else "PASSED" if rc == 0 else "FAILED"
        return status, f"$ {cmd} (exit {rc})\n{output}"

    async def _run_simulated_worker(
        self,
        run: dict[str, Any],
        step: dict[str, Any],
        attempt: int,
        trigger_sim_pause: bool,
    ) -> WorkerOutcome:
        run_id = run["id"]
        step_id = step["id"]
        if step.get("retired") or run["adaptive"].get("scenario", "standard") != "standard":
            return adaptive.simulate(run, step)
        sid = f"sim-{step['provider']}-{step['task_id']}"
        self.db.upsert_worker_session(
            run_id=run_id,
            step_id=step_id,
            engine=step["provider"],
            model=step["model"],
            effort=step["effort"],
            worktree_path=run["worktree_path"],
            status="RUNNING",
            external_session_id=sid,
            base_sha=run.get("base_sha"),
        )
        await self.emit(
            run_id,
            "worker_init",
            {
                "engine": step["provider"],
                "session_id": sid,
                "model": step["model"],
                "effort": step["effort"],
            },
            step_id=step_id,
        )
        await asyncio.sleep(0.5)

        if trigger_sim_pause:
            return WorkerOutcome(
                status="QUOTA_EXHAUSTED",
                external_session_id=sid,
                usage=TokenUsage(
                    input_tokens=4200,
                    cache_read_tokens=18500,
                    output_tokens=190,
                    thinking_tokens=110,
                    total_tokens=4390,
                ),
                error_message=f"Simulated 5h usage limit on {step['model']} (WIP checkpoint saved)",
                reset_after_seconds=180,
            )

        await self.emit(
            run_id,
            "step_update",
            {
                "engine": step["provider"],
                "step_type": "tool",
                "tool_name": "write_to_file" if step["sandbox"] == "workspace-write" else "git_diff",
                "state": "DONE",
                "text_delta": f"[{step['model']} @ {step['effort']}] Completed attempt {attempt} for {step['task_id']}.",
            },
            step_id=step_id,
        )
        await asyncio.sleep(0.4)

        cache_tokens = 24600 if attempt > 1 or step["task_id"] != "t1" else 6400
        inp_tokens = 3100 if attempt > 1 else 11200
        out_tokens = 840 if step["effort"] in ("high", "xhigh") else 420
        think_tokens = int(out_tokens * 0.55)

        text = f"Completed {step['title']} using pinned {step['model']} (effort={step['effort']})."
        return WorkerOutcome(
            status="SUCCESS",
            response_text=text,
            external_session_id=sid,
            usage=TokenUsage(
                input_tokens=inp_tokens,
                cache_read_tokens=cache_tokens,
                output_tokens=out_tokens,
                thinking_tokens=think_tokens,
                total_tokens=inp_tokens + out_tokens,
            ),
            exit_code=0,
        )
