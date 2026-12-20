"""Checkpoint validation and linked review rounds for a single-user Studio process."""

import asyncio
import uuid
from weakref import WeakValueDictionary

from . import corrections
from .acceptance import (
    Evidence,
    Requirements,
    ReviewRequest,
    evidence_data,
    review_prompt,
    round_inputs,
    strengthen,
)
from .config import RoleConfig
from .results import summarize
from .worktree import (
    checkpoint_identity,
    corrective_destination,
    review_diff,
    source_changes,
)


class AcceptanceWorkflow:
    def __init__(self, engine):
        self.engine = engine
        self.db = engine.db
        self.locks = WeakValueDictionary()

    def lock(self, parent):
        return self.locks.setdefault(parent, asyncio.Lock())

    def roster(self, run):
        """Reassign all original reviewers, or explicitly choose an enabled worker for legacy runs."""
        previous = next((i for i in run["acceptance_history"] if i["kind"] == "review"), None)
        if previous:
            return self.db.run_profile(previous["child"])["roles"], True
        saved = self.db.run_profile(run["id"]) or {}
        assigned = [s for s in run["steps"] if s["reviewer"]]
        roles = {}
        for step in assigned:
            role = saved.get("roles", {}).get(step["role"])
            if not role or not role.get("reviewer") or role["sandbox"] != "read-only":
                return {}, True
            if (role["provider"], role["model"]) != (step["provider"], step["model"]):
                return {}, True
            roles[step["task_id"]] = {**role, "effort": step["effort"], "escalate_to": []}
        if assigned:
            return roles, True
        cfg = self.engine.cfg
        for profile in cfg.profiles.values():
            for key in profile.workers:
                role = cfg.roles[key]
                if role.reviewer and role.enabled and role.sandbox == "read-only":
                    roles[key] = role.model_dump()
        return roles, False

    @staticmethod
    def labels(roles):
        return [f"{key} · {r['provider']} · {r['model']} · {r['effort']}" for key, r in roles.items()]

    async def inspect(self, rid):
        run = self.db.get_run(rid)
        if not run:
            raise KeyError(rid)
        if run["simulate"] or run["status"] != "SUCCEEDED" or run["review_of"]:
            return run
        try:
            identity = (
                await corrections.inspect_changes(self.db, run)
                if run["lineage"]
                else await checkpoint_identity(run)
            )
            original = self.db.original_workspace(rid)
            expected = {
                "repo_root": run["repo_path"],
                "worktree_path": run["worktree_path"],
                "base_sha": run["base_sha"],
                "branch_name": run["branch_name"],
            }
            if any(original[k] != v for k, v in expected.items() if k in original):
                raise ValueError("Original workspace identity changed")
            if any(s["base_sha"] and s["base_sha"] != run["base_sha"] for s in run["sessions"]):
                raise ValueError("Session baseline mismatch")
            changed = await source_changes(run["worktree_path"], run["base_sha"], run["wip_commit_sha"])
        except (ValueError, OSError, RuntimeError, TimeoutError) as exc:
            error = str(exc) if isinstance(exc, ValueError) else "Checkpoint unavailable"
        else:
            error = None
        # Child completion or evidence submission can happen during Git I/O.
        current = self.db.get_run(rid)
        if not current:
            raise KeyError(rid)
        if not error and (
            any(
                current[k] != run[k]
                for k in ("repo_path", "worktree_path", "branch_name", "base_sha", "wip_commit_sha")
            )
            or any(i["identity"] != identity for i in current["acceptance_history"])
        ):
            error = "Recorded identity differs from this checkout"
        if error:
            current["identity_error"] = "Checkpoint validation failed · " + error
        else:
            current.update(identity=identity, source_changes=changed)
            if current["lineage"] and not current["merged"]:
                try:
                    await corrective_destination(
                        current["repo_path"], current["base_sha"], current["lineage"]["destination"]
                    )
                except (ValueError, OSError, RuntimeError, TimeoutError) as exc:
                    current["destination_error"] = (
                        str(exc) if isinstance(exc, ValueError) else "Cannot validate destination"
                    )
        current["summary"] = summarize(current, current["steps"], self.db.run_profile(rid))
        if (
            current["summary"]["can_record"]
            and not current["summary"]["active_review"]
            and current["summary"]["review_verdict"] in {"BLOCKED", "CHANGES_REQUIRED"}
        ):
            try:
                current["correction_offer"] = await corrections.prepare(current, self.engine)
            except (ValueError, OSError, RuntimeError, TimeoutError) as exc:
                current["correction_error"] = (
                    str(exc) if isinstance(exc, ValueError) else "Cannot validate destination"
                )
        roles, fixed = self.roster(current)
        current["reviewers"] = self.labels(roles)
        current["fixed_reviewers"] = fixed
        return current

    async def submit(self, rid, request):
        async with self.lock(rid):
            run = await self.inspect(rid)
            if not run["summary"]["can_record"]:
                raise ValueError(
                    run.get("identity_error") or "Requires a successful changed implementation"
                )
            if request.revision != run["revision"] or request.checkpoint != run["wip_commit_sha"]:
                raise ValueError("Stale request. Refresh the checkpoint and history.")
            if isinstance(request, Evidence):
                self.db.append_acceptance(
                    run, "evidence", evidence_data(run["acceptance_history"], request)
                )
            elif isinstance(request, Requirements):
                policy = strengthen(run["summary"]["policy"], request)
                self.db.append_acceptance(
                    run, "requirements", {"policy": policy, "reason": request.reason}
                )
            elif isinstance(request, ReviewRequest):
                self.start_review(run, request)
            else:
                raise TypeError("Unknown action")
        await self.engine.broadcast_run_state(rid)
        return await self.inspect(rid)

    def start_review(self, run, request):
        if not request.share_summaries or not run["summary"]["can_review"] or not run["reviewers"]:
            raise ValueError(
                "Review requires evidence, explicit sharing and no active or blocking review"
            )
        roles, fixed = self.roster(run)
        if fixed:
            if request.reviewers != self.labels(roles):
                raise ValueError("All prior reviewers must participate")
        elif len(request.reviewers) == 1 and request.reviewers[0] in self.labels(roles):
            key = list(roles)[self.labels(roles).index(request.reviewers[0])]
            roles = {key: roles[key]}
        else:
            raise ValueError("Select one eligible independent reviewer")
        for role in roles.values():
            validated = RoleConfig.model_validate(role)
            if not validated.enabled or validated.sandbox != "read-only" or not validated.reviewer:
                raise ValueError("Invalid reviewer")
        child = "review-" + uuid.uuid4().hex
        profile = {"id": "followup", "name": "Follow-up review", "roles": roles, "workers": list(roles)}
        tasks = [
            {
                "id": f"t{n}",
                "title": role["name"] or key,
                "goal": "Independent final review",
                "role": key,
            }
            for n, (key, role) in enumerate(roles.items(), 1)
        ]
        with self.db.tx():
            self.db.create_run(
                child, run["repo_path"], "Follow-up review of " + run["id"], False, False, profile
            )
            self.db.update_run(
                child,
                status="RUNNING",
                **{
                    k: run[k]
                    for k in (
                        "base_sha",
                        "branch_name",
                        "worktree_path",
                        "wip_commit_sha",
                        "source_changes",
                    )
                },
            )
            self.engine._insert_plan_steps(child, tasks, False)
            self.db.append_acceptance(
                run,
                "review",
                {
                    "inputs": round_inputs(run["acceptance_history"]),
                    "reviewers": request.reviewers,
                    "share_summaries": True,
                },
                child,
            )
        self.engine._schedule(child)

    async def validate_round(self, child):
        parent = await self.inspect(child["review_of"])
        history = parent["acceptance_history"]
        if (
            not parent["summary"]["can_record"]
            or not history
            or history[-1]["child"] != child["id"]
            or not history[-1]["share_summaries"]
            or history[-1]["reviewers"]
            != [f"{s['role']} · {s['provider']} · {s['model']} · {s['effort']}" for s in child["steps"]]
            or history[-1]["inputs"] != round_inputs(history)
            or any(
                parent[k] != child[k]
                for k in ("repo_path", "worktree_path", "branch_name", "base_sha", "wip_commit_sha")
            )
            or not child["steps"]
            or any(
                not s["reviewer"] or s["sandbox"] != "read-only" or s["verify_cmd"]
                for s in child["steps"]
            )
        ):
            raise ValueError(
                parent.get("identity_error")
                or "Checkpoint or review inputs changed. Request a new review."
            )
        return parent

    async def prompt(self, child):
        diff = await review_diff(child)
        parent = await self.validate_round(child)
        delta = None
        if parent["lineage"]:
            delta = await review_diff({**child, "base_sha": parent["lineage"]["start_sha"]})
            parent = await self.validate_round(child)
        return review_prompt(parent, parent["acceptance_history"][:-1], diff, delta)
