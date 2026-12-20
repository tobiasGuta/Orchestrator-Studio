"""Run evidence shared by persistence, the monitor and the manual merge endpoint."""

import jsonschema

from .acceptance import MODES, current_records, profile_policy, round_inputs

# Most restrictive result wins across independent reviewers.
VERDICTS = (
    "BLOCKED",
    "CHANGES_REQUIRED",
    "INCONCLUSIVE",
    "ACCEPT_FOR_CONFINED_VERIFICATION",
    "ACCEPTED",
)
REVIEW_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "verdict": {"type": "string", "enum": list(VERDICTS)},
        "findings": {"type": "string"},
        "blocker_kind": {
            "type": "string",
            "enum": ["NONE", "IMPLEMENTATION", "AUTHORITY", "EVIDENCE", "SAFETY", "UNSPECIFIED"],
        },
    },
    "required": ["verdict", "findings", "blocker_kind"],
}
BLOCKER_GUIDANCE = (
    " Set blocker_kind to NONE unless BLOCKED. For BLOCKED choose IMPLEMENTATION only if all "
    "blockers can be remediated through permitted code changes. Missing approval, unavailable "
    "evidence and unsafe conditions require AUTHORITY, EVIDENCE or SAFETY respectively. "
    "Use UNSPECIFIED if uncertain."
)
VERIFICATION_STATES = (
    "ERROR",
    "TIMED_OUT",
    "FAILED",
    "CANCELLED",
    "UNKNOWN",
    "SKIPPED",
    "RUNNING",
    "PENDING",
    "PASSED",
    "NOT_CONFIGURED",
)


def inherited_findings(run):
    edge = run.get("lineage")
    if not edge:
        return []
    return [issue["id"] for entry in edge["context"] for issue in entry["findings"]]


def review_schema(required):
    if not required:
        return REVIEW_SCHEMA
    return {
        **REVIEW_SCHEMA,
        "properties": {
            **REVIEW_SCHEMA["properties"],
            "resolved_findings": {"type": "array", "items": {"type": "string", "enum": required}},
        },
        "required": [*REVIEW_SCHEMA["required"], "resolved_findings"],
    }


def review_result(value, required=()):
    if isinstance(value, dict) and "blocker_kind" not in value:
        # Older structured responses cannot authorize remediation of a blocker.
        value = {**value, "blocker_kind": "UNSPECIFIED" if value.get("verdict") == "BLOCKED" else "NONE"}
    if required and isinstance(value, dict) and "resolved_findings" not in value:
        value = {**value, "resolved_findings": []}
    if not jsonschema.Draft202012Validator(review_schema(required)).is_valid(value):
        return "INCONCLUSIVE", ""
    if (
        required
        and value["verdict"] == "ACCEPTED"
        and sorted(value["resolved_findings"]) != sorted(required)
    ):
        return "INCONCLUSIVE", value["findings"]
    if value["verdict"] != "BLOCKED" and value["blocker_kind"] != "NONE":
        return "INCONCLUSIVE", ""
    return value["verdict"], value["findings"]


def command(value):
    return None if isinstance(value, str) and not value.strip() else value


def verification_status(cmd, status, output, simulated=False, pending=False):
    """A missing command always wins, even over a historical 'passed' flag."""
    if not command(cmd):
        return "NOT_CONFIGURED"
    if simulated:
        return "SKIPPED"
    if status in VERIFICATION_STATES:
        return status
    # The old runner prefixed actual subprocess output with its command and exit code.
    header = (output or "").split("\n", 1)[0]
    if header == f"$ {cmd} (exit 0)":
        return "PASSED"
    prefix = f"$ {cmd} (exit "
    if header.startswith(prefix) and header.endswith(")"):
        code = header[len(prefix) : -1]
        if code.isdecimal() and len(code) <= 3 and int(code):
            return "FAILED"
    if header == f"Verification timed out: {cmd}":
        return "TIMED_OUT"
    return "PENDING" if pending else "UNKNOWN"


def verification_event(cmd, status, output):
    return {
        "status": status,
        "passed": {"PASSED": True, "FAILED": False}.get(status),
        "verify_cmd": cmd,
        "output": "" if status in {"NOT_CONFIGURED", "SKIPPED"} else (output or ""),
    }


def _external(records, policy, stale):
    if stale and records:
        return "STALE"
    if not records:
        return "MISSING"
    outcomes = {item["outcome"] for item in records.values()}
    for value in ("FAILED", "INCONCLUSIVE", "CANCELLED"):
        if value in outcomes:
            return value
    if outcomes != {"PASSED"} or any(
        not (r.get("references") or r.get("sha256")) for r in records.values()
    ):
        return "INCOMPLETE"
    if policy["external_assurance"] != "operator":
        return "INSUFFICIENT_ASSURANCE"
    if (
        policy["verification_mode"] in {"both", "either", "external"}
        and set(policy["external_scopes"]) - records.keys()
    ):
        return "MISSING_SCOPES"
    return "PASSED"


def _review(reviews, history, checkpoint, stale):
    rounds = [i for i in history if i["kind"] == "review"]
    last = rounds[-1] if rounds else None
    active = last and last["status"] not in {"SUCCEEDED", "FAILED"}
    results = last["results"] if last else reviews
    previous = reviews + [s for r in rounds for s in r["results"]]
    # A blocking finding requires a separate implementation, never just a new vote.
    hard = next(
        (v for v in ("BLOCKED", "CHANGES_REQUIRED") if any(s["review_verdict"] == v for s in previous)),
        None,
    )
    if hard:
        return hard, "UNRESOLVED", active
    if not results:
        return None, "NOT_PLANNED", active
    if stale or (last and last["inputs"] != round_inputs(history)) or (reviews and not last and history):
        return None, "STALE", active
    if last and (not last["share_summaries"] or len(results) != len(last["reviewers"])):
        return None, "INCOMPLETE", active
    if last and last["status"] != "SUCCEEDED":
        return None, last["status"], active
    if any(s["status"] != "SUCCEEDED" for s in results):
        return None, "INCOMPLETE", active
    if any(s["checkpoint_sha"] != checkpoint for s in results):
        return None, "STALE", active
    verdicts = {
        s["review_verdict"] if s["review_verdict"] in VERDICTS else "INCONCLUSIVE" for s in results
    }
    return next(v for v in VERDICTS if v in verdicts), "COMPLETED", active


def summarize(run, steps, profile):
    profile = profile or {}
    tasks = [s for s in steps if s["task_id"] != "plan"]
    writers = [s for s in tasks if s["sandbox"] == "workspace-write"]
    reviews = [s for s in tasks if s["reviewer"]]
    completed = [s for s in reviews if s["execution_status"] == "SUCCEEDED" and not run["simulate"]]
    history = run.get("acceptance_history", [])
    original = profile_policy(profile)
    policy = next((i["policy"] for i in reversed(history) if i["kind"] == "requirements"), original)
    mode = policy["verification_mode"]
    records = current_records(history)
    rounds = [i for i in history if i["kind"] == "review"]
    stale = bool(run.get("identity_error")) or any(
        i["identity"]["checkpoint"] != run.get("wip_commit_sha") for i in history
    )
    external = _external(records, policy, stale)
    verdict, review_status, active = _review(reviews, history, run.get("wip_commit_sha"), stale)
    if review_status == "NOT_PLANNED" and any(s["sandbox"] == "read-only" for s in tasks):
        review_status = "UNCONFIRMED"
    review_required = bool(policy["require_review"] or reviews or rounds or run.get("lineage"))
    checks = [s for s in tasks if s["verify_cmd"]]
    states = {s["verification_status"] for s in checks}
    verification = next((v for v in VERIFICATION_STATES if v in states), "NOT_CONFIGURED")
    checkpoint = run.get("wip_commit_sha")
    at_checkpoint = sum(
        s["verification_status"] == "PASSED" and s["checkpoint_sha"] == checkpoint
        for s in checks
        if checkpoint
    )
    changed = run.get("source_changes")
    reasons = []
    superseded = any(c["status"] != "FAILED" for c in run.get("corrections", ()))
    if superseded:
        reasons.append("Superseded by a corrective implementation")
    if run.get("destination_error"):
        reasons.append(run["destination_error"])
    if run.get("lineage") and (not writers or not run.get("identity")):
        reasons.append("Corrective changes and lineage must be validated")
    if run.get("lineage") and verdict == "ACCEPTED":
        current = rounds[-1]["results"] if rounds else reviews
        if any(sorted(s["resolved_findings"]) != sorted(inherited_findings(run)) for s in current):
            verdict, review_status = "INCONCLUSIVE", "INCOMPLETE"
    if run["simulate"]:
        reasons.append("Dry run")
    if run.get("status") != "SUCCEEDED" or not tasks or any(s["status"] != "SUCCEEDED" for s in steps):
        reasons.append("Orchestration incomplete")
    if not run["simulate"]:
        if not all((run.get("base_sha"), checkpoint, run.get("branch_name"), run.get("worktree_path"))):
            reasons.append("Missing checkpoint information")
        if changed is None:
            reasons.append("Source changes unknown")
        elif not changed:
            reasons.append("No source changes")
        if any(s["verification_status"] != "PASSED" for s in checks):
            reasons.append("Verification incomplete or unsuccessful")
        if run.get("review_of"):
            reasons.append("Merge only from the original run")
        if stale:
            reasons.append(run.get("identity_error") or "Stale checkpoint")
        if records and external != "PASSED" and external != "MISSING_SCOPES":
            reasons.append("Resolve external evidence · " + external.lower().replace("_", " "))
        method = (
            ("both" if at_checkpoint else "external")
            if external == "PASSED"
            else ("studio" if at_checkpoint else "neither")
        )
        if method not in MODES.get(mode, set()):
            reasons.append("Verification required at final checkpoint · " + mode)
        if verdict == "ACCEPT_FOR_CONFINED_VERIFICATION":
            reasons.append("Further verification required")
        elif verdict in {"BLOCKED", "CHANGES_REQUIRED"}:
            reasons.append("Unresolved findings require a new implementation run")
        elif review_required and verdict != "ACCEPTED":
            reasons.append("Review in progress" if active else "Independent acceptance required")
    eligible = (
        not run["simulate"]
        and not superseded
        and not run.get("review_of")
        and not run.get("merged")
        and run.get("status") == "SUCCEEDED"
        and bool(changed and checkpoint and tasks)
        and not stale
    )
    implementation = "NOT_PLANNED"
    if writers:
        implementation = (
            "SUCCEEDED" if all(s["execution_status"] == "SUCCEEDED" for s in writers) else "INCOMPLETE"
        )
    if run.get("unchecked"):
        reasons.append("Open the run to validate the checkout")
        eligible = False
        if records:
            external = "UNCHECKED"
        if verdict == "ACCEPTED":
            review_status, verdict = "UNCHECKED", None
    if verdict == "ACCEPTED" and not reasons:
        acceptance = "ACCEPTED"
    elif verdict in {"BLOCKED", "CHANGES_REQUIRED"}:
        acceptance = "UNRESOLVED"
    else:
        acceptance = "PENDING" if review_required or reasons else "NOT_REQUIRED"
    if run.get("merged"):
        reasons.append("Already merged")
    return {
        "implementation": "SIMULATED" if run["simulate"] else implementation,
        "verification_status": verification,
        "checks_configured": len(checks),
        "checks_at_checkpoint": at_checkpoint,
        "checks_passed": sum(s["verification_status"] == "PASSED" for s in checks),
        "review_count": len(completed)
        + sum(s["status"] == "SUCCEEDED" for r in rounds for s in r["results"]),
        "original_policy": original,
        "policy": policy,
        "external_status": external,
        "missing_scopes": sorted(set(policy["external_scopes"]) - records.keys()),
        "active_review": rounds[-1]["child"] if active else None,
        "can_record": eligible,
        "can_review": eligible
        and bool(records)
        and not active
        and verdict not in {"BLOCKED", "CHANGES_REQUIRED"},
        "acceptance": acceptance,
        "review_verdict": verdict,
        "review_status": "SIMULATED" if run["simulate"] else review_status,
        "require_review": policy["require_review"],
        "require_verification": mode in {"studio", "both"},
        "merge_allowed": not reasons,
        "merge_blockers": reasons,
    }
