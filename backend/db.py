from __future__ import annotations

import contextlib
import datetime
import json
import pathlib
import sqlite3
import threading
import uuid
from collections.abc import Iterator
from typing import Any

from .results import command, summarize, verification_event, verification_status

_STEP_QUERY = "SELECT steps.*, runs.simulate AS simulated FROM steps JOIN runs ON runs.id=steps.run_id"

TASK_STATES: set[str] = {
    "QUEUED",
    "AWAITING_APPROVAL",
    "PREFLIGHT",
    "RUNNING",
    "PAUSED_QUOTA",
    "OVERLOAD_BACKOFF",
    "CRASH_RECOVERY",
    "REPLAN_REQUESTED",
    "VERIFICATION_GATE",
    "SUCCEEDED",
    "FAILED",
}

VALID_STEP_TRANSITIONS: dict[str, set[str]] = {
    "QUEUED": {"AWAITING_APPROVAL", "PREFLIGHT", "FAILED"},
    "AWAITING_APPROVAL": {"QUEUED", "PREFLIGHT", "FAILED"},
    "PREFLIGHT": {"RUNNING", "PAUSED_QUOTA", "FAILED"},
    "REPLAN_REQUESTED": {"FAILED"},
    "RUNNING": {
        "REPLAN_REQUESTED",
        "VERIFICATION_GATE",
        "PAUSED_QUOTA",
        "OVERLOAD_BACKOFF",
        "CRASH_RECOVERY",
        "FAILED",
    },
    "PAUSED_QUOTA": {"PREFLIGHT", "FAILED"},
    "OVERLOAD_BACKOFF": {"RUNNING", "PREFLIGHT", "FAILED"},
    "CRASH_RECOVERY": {"PREFLIGHT", "FAILED"},
    "VERIFICATION_GATE": {"SUCCEEDED", "RUNNING", "PREFLIGHT", "FAILED"},
    "SUCCEEDED": set(),
    "FAILED": set(),
}


def utc_now_iso() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")


class StateDB:
    """Durable SQLite WAL (synchronous=FULL) state store with BEGIN IMMEDIATE transactions."""

    def __init__(self, db_path: pathlib.Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = self._connect()
        self._init_schema()

    def close(self):
        with self._lock:
            self._conn.close()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=30.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=FULL;")
        conn.execute("PRAGMA busy_timeout=30000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    @contextlib.contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self._conn
            if conn.in_transaction:
                yield conn
                return
            try:
                conn.execute("BEGIN IMMEDIATE;")
                yield conn
                if conn.in_transaction:
                    conn.execute("COMMIT;")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK;")
                raise

    @contextlib.contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self._conn
            yield conn

    def _init_schema(self) -> None:
        with self.read() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY,
                    repo_path TEXT NOT NULL,
                    goal TEXT NOT NULL,
                    status TEXT NOT NULL,
                    simulate INTEGER NOT NULL DEFAULT 0,
                    require_approval INTEGER NOT NULL DEFAULT 1,
                    worktree_path TEXT,
                    branch_name TEXT,
                    base_sha TEXT,
                    wip_commit_sha TEXT,
                    plan_summary TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS run_profiles (
                    run_id TEXT PRIMARY KEY REFERENCES runs(id) ON DELETE CASCADE,
                    snapshot TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS steps (
                    id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
                    task_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    role TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    model TEXT NOT NULL,
                    effort TEXT NOT NULL,
                    base_effort TEXT NOT NULL,
                    sandbox TEXT NOT NULL,
                    escalate_json TEXT NOT NULL DEFAULT '[]',
                    goal TEXT NOT NULL,
                    target_files_json TEXT NOT NULL DEFAULT '[]',
                    verify_cmd TEXT,
                    depends_on_json TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL,
                    attempt INTEGER NOT NULL DEFAULT 0,
                    last_error_hash TEXT,
                    consecutive_same_error INTEGER NOT NULL DEFAULT 0,
                    overload_retries INTEGER NOT NULL DEFAULT 0,
                    wake_at TEXT,
                    pause_reason TEXT,
                    output_text TEXT,
                    structured_json TEXT,
                    verify_output TEXT,
                    token_usage_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS worker_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
                    step_id TEXT NOT NULL REFERENCES steps(id) ON DELETE CASCADE,
                    engine TEXT NOT NULL,
                    external_session_id TEXT,
                    model TEXT NOT NULL,
                    effort TEXT NOT NULL,
                    worktree_path TEXT NOT NULL,
                    base_sha TEXT,
                    wip_commit_sha TEXT,
                    pid INTEGER,
                    pgid INTEGER,
                    status TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(run_id, step_id)
                );

                CREATE TABLE IF NOT EXISTS quota_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    provider TEXT NOT NULL,
                    pool_name TEXT NOT NULL,
                    bucket_id TEXT NOT NULL,
                    window_type TEXT NOT NULL,
                    remaining_fraction REAL NOT NULL,
                    disabled INTEGER NOT NULL DEFAULT 0,
                    reset_time TEXT,
                    raw_json TEXT NOT NULL,
                    captured_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
                    step_id TEXT,
                    kind TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_steps_run_id ON steps(run_id);
                CREATE INDEX IF NOT EXISTS idx_steps_status ON steps(status);
                CREATE INDEX IF NOT EXISTS idx_events_run_id ON events(run_id);
                """
            )

        with self.tx() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS acceptance (
                    id TEXT PRIMARY KEY,
                    parent TEXT NOT NULL REFERENCES runs(id),
                    revision INTEGER NOT NULL,
                    kind TEXT NOT NULL CHECK(kind IN ('evidence','requirements','review')),
                    child TEXT UNIQUE REFERENCES runs(id),
                    identity TEXT NOT NULL,
                    details TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(parent, revision)
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS corrections (
                    child TEXT PRIMARY KEY REFERENCES runs(id),
                    parent TEXT NOT NULL REFERENCES runs(id),
                    root TEXT NOT NULL REFERENCES runs(id),
                    generation INTEGER NOT NULL CHECK(generation > 0),
                    attempt INTEGER NOT NULL CHECK(attempt > 0),
                    start_sha TEXT NOT NULL,
                    parent_revision INTEGER NOT NULL,
                    details TEXT NOT NULL,
                    CHECK(child != parent AND child != root),
                    UNIQUE(parent, attempt)
                )
            """)
            conn.execute("""CREATE TABLE IF NOT EXISTS plan_revisions (
                run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
                version INTEGER NOT NULL, created TEXT NOT NULL,
                payload TEXT NOT NULL, binding TEXT NOT NULL,
                decision TEXT, decided TEXT, evidence TEXT,
                PRIMARY KEY(run_id, version)
            )""")
            additions = {
                "runs": {
                    "adaptive_json": "TEXT",
                    "base_branch": "TEXT",
                    "display_name": "TEXT",
                    "source_changes": "INTEGER",
                    "status": "TEXT",
                },
                "steps": {
                    "verification_status": "TEXT",
                    "execution_status": "TEXT",
                    "reviewer": "INTEGER NOT NULL DEFAULT 0",
                    "review_verdict": "TEXT",
                    "blocker_kind": "TEXT",
                    "resolved_json": "TEXT",
                    "checkpoint_sha": "TEXT",
                    "dispatch_count": "INTEGER NOT NULL DEFAULT 0",
                    "plan_version": "INTEGER NOT NULL DEFAULT 1",
                    "retired": "INTEGER NOT NULL DEFAULT 0",
                    "handoff_json": "TEXT",
                    "supplied_json": "TEXT",
                },
            }
            for table, columns in additions.items():
                existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
                for name, definition in columns.items():
                    if name not in existing:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")

    def link_correction(self, child, parent, details):
        prior = parent["lineage"]
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO corrections VALUES (?,?,?,?,?,?,?,?)",
                (
                    child,
                    parent["id"],
                    prior["root"] if prior else parent["id"],
                    prior["generation"] + 1 if prior else 1,
                    len(parent["corrections"]) + 1,
                    parent["wip_commit_sha"],
                    parent["revision"],
                    json.dumps(details),
                ),
            )

    def is_task_worktree(self, path):
        with self.read() as conn:
            return bool(
                conn.execute("SELECT 1 FROM runs WHERE worktree_path=? LIMIT 1", (path,)).fetchone()
            )

    def append_acceptance(self, run, kind, details, child=None):
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO acceptance VALUES (?,?,?,?,?,?,?,?)",
                (
                    uuid.uuid4().hex,
                    run["id"],
                    run["revision"] + 1,
                    kind,
                    child,
                    json.dumps(run["identity"]),
                    json.dumps(details),
                    utc_now_iso(),
                ),
            )

    def acceptance_history(self, run_id):
        with self.read() as conn:
            rows = conn.execute(
                """SELECT * FROM acceptance
                   WHERE parent=? ORDER BY revision""",
                (run_id,),
            )
            history = []
            for row in rows:
                item = dict(row)
                item.update(json.loads(item.pop("details")))
                item["identity"] = json.loads(item["identity"])
                if item["child"]:
                    item.update(
                        conn.execute(
                            "SELECT status,error FROM runs WHERE id=?", (item["child"],)
                        ).fetchone()
                    )
                    item["results"] = [
                        {
                            k: step[k]
                            for k in (
                                "id",
                                "role",
                                "model",
                                "provider",
                                "effort",
                                "status",
                                "review_verdict",
                                "blocker_kind",
                                "resolved_findings",
                                "output_text",
                                "checkpoint_sha",
                                "dispatch_count",
                                "token_usage",
                            )
                        }
                        for step in self.list_steps(item["child"])
                    ]
                history.append(item)
            return history

    def original_workspace(self, run_id):
        with self.read() as conn:
            row = conn.execute(
                "SELECT payload_json FROM events WHERE run_id=? AND kind='worktree_ready' ORDER BY id LIMIT 1",
                (run_id,),
            ).fetchone()
            return json.loads(row[0]) if row else {}

    def delete_history(self, run_id: str) -> bool:
        with self.tx() as conn:
            if conn.execute(
                "SELECT 1 FROM corrections WHERE parent=? OR child=? OR root=?", (run_id,) * 3
            ).fetchone():
                return False
            if conn.execute(
                "SELECT 1 FROM acceptance WHERE parent=? OR child=?", (run_id, run_id)
            ).fetchone():
                return False
            return (
                conn.execute(
                    "DELETE FROM runs WHERE id = ? AND status IN ('SUCCEEDED', 'FAILED')", (run_id,)
                ).rowcount
                == 1
            )

    def create_run(
        self,
        run_id: str,
        repo_path: str,
        goal: str,
        simulate: bool,
        require_approval: bool,
        profile: dict | None = None,
        base_branch: str | None = None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self.tx() as conn:
            conn.execute(
                """
                INSERT INTO runs (id, repo_path, goal, status, simulate, require_approval, created_at, updated_at, base_branch)
                VALUES (?, ?, ?, 'QUEUED', ?, ?, ?, ?, ?)
                """,
                (run_id, repo_path, goal, int(simulate), int(require_approval), now, now, base_branch),
            )
            if profile:
                conn.execute("INSERT INTO run_profiles VALUES (?, ?)", (run_id, json.dumps(profile)))
        return self.get_run(run_id)  # type: ignore[return-value]

    def update_run(self, run_id: str, **fields: Any) -> None:
        if not fields:
            return
        if fields.keys() - {
            "repo_path",
            "status",
            "worktree_path",
            "branch_name",
            "base_branch",
            "base_sha",
            "wip_commit_sha",
            "source_changes",
            "adaptive_json",
            "plan_summary",
            "display_name",
            "error",
            "require_approval",
        }:
            raise ValueError("Invalid run field")
        fields["updated_at"] = utc_now_iso()
        cols = ", ".join(f"{k} = ?" for k in fields)
        vals = list(fields.values()) + [run_id]
        with self.tx() as conn:
            conn.execute(f"UPDATE runs SET {cols} WHERE id = ?", vals)

    def run_profile(self, run_id: str) -> dict | None:
        with self.read() as conn:
            row = conn.execute("SELECT snapshot FROM run_profiles WHERE run_id=?", (run_id,)).fetchone()
            return json.loads(row[0]) if row else None

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self.read() as conn:
            row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if not row:
                return None
            run = dict(row)
            run["adaptive"] = json.loads(run.pop("adaptive_json") or "{}")
            run["simulate"] = bool(run["simulate"])
            run["require_approval"] = bool(run["require_approval"])
            profile = self.run_profile(run_id)
            run["profile"] = profile["id"] if profile else None
            run["profile_name"] = profile["name"] if profile else None
            run["steps"] = self.list_steps(run_id)
            if profile:
                # History must reflect launch settings, including roles with no assignment.
                # Never serialize the profile itself (instructions, policy, retry ladders).
                planner_id = profile.get("planner")
                run["team"] = [
                    {
                        "role": key,
                        "role_name": role.get("name") or key,
                        "planner": key == planner_id,
                        "reviewer": bool(role.get("reviewer")),
                        **{k: role.get(k) for k in ("provider", "model", "effort", "sandbox")},
                    }
                    for key, role in profile.get("roles", {}).items()
                ]
                if run["simulate"]:
                    for member in run["team"]:
                        if member["planner"]:
                            run["simulated_planner"] = {
                                k: v for k, v in member.items() if k not in {"planner", "reviewer"}
                            }
                for step in run["steps"]:
                    step["role_name"] = (
                        profile.get("roles", {}).get(step["role"], {}).get("name") or step["role"]
                    )
            # A revision planner lives outside the executable graph. Keep it there.
            if planner := run["adaptive"].get("planner"):
                attempt = conn.execute(
                    """SELECT id, role, task_id, title, status, provider, model, effort, sandbox,
                              plan_version, execution_status, dispatch_count, wake_at, updated_at
                       FROM steps WHERE id=? AND run_id=? AND retired=1 AND task_id='plan'""",
                    (planner, run_id),
                ).fetchone()
                if attempt:
                    run["revision_planner"] = dict(attempt)
            self._summarize(run, run["steps"], profile)
            run["sessions"] = self.list_worker_sessions(run_id)
            # Keep all attempt boundaries even after verbose logs exceed the UI event limit.
            run["timeline"] = [
                dict(event)
                for event in conn.execute(
                    """SELECT step_id, kind, created_at,
                       json_extract(payload_json, '$.status') AS verification_status,
                       json_extract(payload_json, '$.output') AS output
                   FROM events WHERE run_id = ?
                   AND kind IN ('step_dispatched','verification_result','step_failed',
                                'paused_quota','overload_backoff','plan_generated',
                                'run_cancelled','run_error','attempt_interrupted','replan_requested','replan_proposed',
                                'replan_rejected','replan_approved','replan_started','replan_paused','replan_validation_failed',
                                'replan_checkpointed','replan_limit_reached','plan_revision_activated',
                                'replan_retry_limit','replan_checkpoint_failed',
                                'handoff_created','handoff_injected','handoff_diagnostic')
                   ORDER BY id""",
                    (run_id,),
                )
            ]
            commands = {s["id"]: s["verify_cmd"] for s in run["steps"]}
            for event in run["timeline"]:
                output = event.pop("output")
                if event["kind"] == "verification_result":
                    event["verification_status"] = verification_status(
                        commands.get(event["step_id"]),
                        event["verification_status"],
                        output,
                        run["simulate"],
                    )
            return run

    def _summarize(self, run, steps, profile):
        with self.read() as conn:
            edge = conn.execute("SELECT * FROM corrections WHERE child=?", (run["id"],)).fetchone()
            run["lineage"] = None
            if edge:
                link = dict(edge)
                link.update(json.loads(link.pop("details")))
                run["lineage"] = link
            run["corrections"] = [
                dict(r)
                for r in conn.execute(
                    """SELECT child, generation, attempt, status FROM corrections JOIN runs ON child=runs.id
                   WHERE parent=? ORDER BY attempt""",
                    (run["id"],),
                )
            ]
            row = conn.execute("SELECT parent FROM acceptance WHERE child=?", (run["id"],)).fetchone()
            run["review_of"] = row[0] if row else None
            run["merged"] = not run["simulate"] and bool(
                conn.execute(
                    "SELECT 1 FROM events WHERE run_id=? AND kind='run_merged' LIMIT 1", (run["id"],)
                ).fetchone()
            )
        history = self.acceptance_history(run["id"])
        run["revision"] = len(history)
        run["acceptance_history"] = history
        if run.get("source_changes") is not None:
            run["source_changes"] = bool(run["source_changes"])
        run["summary"] = summarize(run, steps, profile)

    def interrupted_runs(self) -> list[str]:
        with self.read() as conn:
            return [
                row["id"]
                for row in conn.execute(
                    "SELECT id FROM runs WHERE status IN ('QUEUED','RUNNING','PLANNING','PAUSING_FOR_REPLAN','REPLANNING')"
                )
            ]

    def list_runs(self, limit: int = 30) -> list[dict[str, Any]]:
        with self.read() as conn:
            rows = conn.execute(
                """SELECT runs.*, json_extract(snapshot, '$.id') AS profile,
                          json_extract(snapshot, '$.name') AS profile_name
                   FROM runs LEFT JOIN run_profiles ON run_id=runs.id ORDER BY created_at DESC LIMIT ?""",
                (limit,),
            ).fetchall()
            out = []
            for row in rows:
                d = dict(row)
                d.pop("adaptive_json", None)
                d["simulate"] = bool(d["simulate"])
                d["require_approval"] = bool(d["require_approval"])
                if d["status"] == "SUCCEEDED" and d["source_changes"] != 0 and not d["simulate"]:
                    d["unchecked"] = True
                self._summarize(d, self.list_steps(d["id"]), self.run_profile(d["id"]))
                d.pop("acceptance_history")
                if d["lineage"]:
                    d["lineage"].pop("context")
                out.append(d)
            return out

    def create_step(self, step: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        with self.tx() as conn:
            conn.execute(
                """
                INSERT INTO steps (
                    id, run_id, task_id, title, role, provider, model, effort, base_effort,
                    sandbox, escalate_json, goal, target_files_json, verify_cmd, depends_on_json,
                    reviewer, verification_status, status, created_at, updated_at,plan_version,retired
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,?,?)
                """,
                (
                    step["id"],
                    step["run_id"],
                    step["task_id"],
                    step["title"],
                    step["role"],
                    step["provider"],
                    step["model"],
                    step["effort"],
                    step["base_effort"],
                    step["sandbox"],
                    json.dumps(step.get("escalate_to", [])),
                    step["goal"],
                    json.dumps(step.get("target_files", [])),
                    command(step.get("verify_cmd")),
                    json.dumps(step.get("depends_on", [])),
                    int(step.get("reviewer", False)),
                    "PENDING" if command(step.get("verify_cmd")) else "NOT_CONFIGURED",
                    step.get("status", "QUEUED"),
                    now,
                    now,
                    step.get("plan_version", 1),
                    int(step.get("retired", False)),
                ),
            )
        return self.get_step(step["id"])  # type: ignore[return-value]

    def _hydrate_step(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["escalate_to"] = json.loads(d.pop("escalate_json") or "[]")
        d["target_files"] = json.loads(d.pop("target_files_json") or "[]")
        d["depends_on"] = json.loads(d.pop("depends_on_json") or "[]")
        d["token_usage"] = json.loads(d.pop("token_usage_json") or "{}")
        d["handoff"] = json.loads(d.pop("handoff_json") or "null")
        d["supplied"] = json.loads(d.pop("supplied_json") or "[]")
        d["reviewer"] = bool(d["reviewer"])
        d["resolved_findings"] = json.loads(d.pop("resolved_json") or "[]")
        d["verify_cmd"] = command(d["verify_cmd"])
        d["dispatch_count"] = max(d["attempt"], d["dispatch_count"])
        d["execution_status"] = d["execution_status"] or (
            "SUCCEEDED"
            if d["status"] == "SUCCEEDED"
            else "UNKNOWN"
            if d["status"] == "FAILED"
            else "PENDING"
        )
        d["verification_status"] = verification_status(
            d["verify_cmd"],
            d["verification_status"],
            d["verify_output"],
            d.pop("simulated"),
            pending=d["status"] not in {"SUCCEEDED", "FAILED"},
        )
        if d["verification_status"] in {"NOT_CONFIGURED", "SKIPPED"}:
            d["verify_output"] = None
        return d

    def get_step(self, step_id: str) -> dict[str, Any] | None:
        with self.read() as conn:
            row = conn.execute(
                _STEP_QUERY + " WHERE steps.id = ?",
                (step_id,),
            ).fetchone()
            return self._hydrate_step(row) if row else None

    def list_steps(self, run_id: str) -> list[dict[str, Any]]:
        with self.read() as conn:
            rows = conn.execute(
                _STEP_QUERY
                + " WHERE run_id = ? AND retired=0 ORDER BY steps.created_at ASC, task_id ASC",
                (run_id,),
            ).fetchall()
            return [self._hydrate_step(r) for r in rows]

    @staticmethod
    def _step_updates(fields):
        if fields.keys() - {
            "effort",
            "base_effort",
            "attempt",
            "last_error_hash",
            "consecutive_same_error",
            "overload_retries",
            "wake_at",
            "pause_reason",
            "output_text",
            "structured_json",
            "verify_output",
            "verification_status",
            "execution_status",
            "review_verdict",
            "blocker_kind",
            "resolved_json",
            "checkpoint_sha",
            "dispatch_count",
            "supplied_json",
            "token_usage",
        }:
            raise ValueError("Invalid step field")
        return dict(fields)

    def transition_step(self, step_id: str, new_status: str, **fields: Any) -> dict[str, Any]:
        if new_status not in TASK_STATES:
            raise ValueError(f"Unknown task state: {new_status}")
        with self.tx() as conn:
            row = conn.execute("SELECT status FROM steps WHERE id = ?", (step_id,)).fetchone()
            if not row:
                raise KeyError(f"Step {step_id} not found")
            current = row["status"]
            if current != new_status and new_status not in VALID_STEP_TRANSITIONS[current]:
                raise ValueError(
                    f"Illegal step state transition for {step_id}: {current} -> {new_status}"
                )
            updates = self._step_updates(fields)
            if "token_usage" in updates:
                updates["token_usage_json"] = json.dumps(updates.pop("token_usage"))
            if new_status == "FAILED":
                current_step = self.get_step(step_id)
                if current_step["execution_status"] == "PENDING":
                    updates.setdefault("execution_status", "SKIPPED")
                if current_step["verification_status"] == "PENDING":
                    updates.setdefault("verification_status", "SKIPPED")
            updates["status"] = new_status
            updates["updated_at"] = utc_now_iso()
            cols = ", ".join(f"{k} = ?" for k in updates)
            vals = list(updates.values()) + [step_id]
            conn.execute(f"UPDATE steps SET {cols} WHERE id = ?", vals)
            if new_status in {
                "SUCCEEDED",
                "FAILED",
                "PAUSED_QUOTA",
                "CRASH_RECOVERY",
                "REPLAN_REQUESTED",
            }:
                conn.execute(
                    "UPDATE worker_sessions SET status=?, pid=NULL, pgid=NULL, updated_at=? WHERE step_id=?",
                    (new_status, updates["updated_at"], step_id),
                )
            return self.get_step(step_id)  # type: ignore[return-value]

    def complete_worker(self, step_id, **fields):
        from . import knowledge

        with self.tx() as conn:
            if self.get_step(step_id)["status"] == "SUCCEEDED":
                return None
            step = self.transition_step(step_id, "SUCCEEDED", **fields)
            record = knowledge.build(step, utc_now_iso())
            if record is None:
                return self.record_event(step["run_id"], "handoff_omitted", {}, step_id)
            conn.execute(
                "UPDATE steps SET handoff_json=? WHERE id=?", (knowledge.encode(record), step_id)
            )
            if record["validation"] != "fallback" or record["truncated"]:
                return self.record_event(
                    step["run_id"],
                    "handoff_created" if record["validation"] == "validated" else "handoff_diagnostic",
                    {k: record[k] for k in ("validation", "attempt", "truncated")},
                    step_id,
                )

    def update_step_fields(self, step_id: str, **fields: Any) -> dict[str, Any]:
        if not fields:
            return self.get_step(step_id)  # type: ignore[return-value]
        updates = self._step_updates(fields)
        if "token_usage" in updates:
            updates["token_usage_json"] = json.dumps(updates.pop("token_usage"))
        updates["updated_at"] = utc_now_iso()
        cols = ", ".join(f"{k} = ?" for k in updates)
        vals = list(updates.values()) + [step_id]
        with self.tx() as conn:
            conn.execute(f"UPDATE steps SET {cols} WHERE id = ?", vals)
            return self.get_step(step_id)  # type: ignore[return-value]

    def list_steps_by_status(self, statuses: list[str]) -> list[dict[str, Any]]:
        placeholders = ",".join("?" for _ in statuses)
        with self.read() as conn:
            rows = conn.execute(
                _STEP_QUERY + f" WHERE steps.status IN ({placeholders}) ORDER BY steps.updated_at ASC",
                statuses,
            ).fetchall()
            return [self._hydrate_step(r) for r in rows]

    def upsert_worker_session(
        self,
        run_id: str,
        step_id: str,
        engine: str,
        model: str,
        effort: str,
        worktree_path: str,
        status: str,
        external_session_id: str | None = None,
        base_sha: str | None = None,
        wip_commit_sha: str | None = None,
        pid: int | None = None,
        pgid: int | None = None,
    ) -> None:
        now = utc_now_iso()
        with self.tx() as conn:
            conn.execute(
                """
                INSERT INTO worker_sessions (
                    run_id, step_id, engine, external_session_id, model, effort,
                    worktree_path, base_sha, wip_commit_sha, pid, pgid, status, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id, step_id) DO UPDATE SET
                    external_session_id = COALESCE(excluded.external_session_id, worker_sessions.external_session_id),
                    model = excluded.model,
                    effort = excluded.effort,
                    wip_commit_sha = COALESCE(excluded.wip_commit_sha, worker_sessions.wip_commit_sha),
                    pid = excluded.pid,
                    pgid = excluded.pgid,
                    status = excluded.status,
                    updated_at = excluded.updated_at
                """,
                (
                    run_id,
                    step_id,
                    engine,
                    external_session_id,
                    model,
                    effort,
                    worktree_path,
                    base_sha,
                    wip_commit_sha,
                    pid,
                    pgid,
                    status,
                    now,
                ),
            )

    def get_worker_session(self, run_id: str, step_id: str) -> dict[str, Any] | None:
        with self.read() as conn:
            row = conn.execute(
                "SELECT * FROM worker_sessions WHERE run_id = ? AND step_id = ?",
                (run_id, step_id),
            ).fetchone()
            return dict(row) if row else None

    def list_worker_sessions(self, run_id: str) -> list[dict[str, Any]]:
        with self.read() as conn:
            rows = conn.execute(
                "SELECT * FROM worker_sessions WHERE run_id = ? ORDER BY id ASC",
                (run_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def save_quota_snapshot(
        self,
        provider: str,
        pool_name: str,
        bucket_id: str,
        window_type: str,
        remaining_fraction: float,
        disabled: bool,
        reset_time: str | None,
        raw_json: dict[str, Any],
    ) -> None:
        now = utc_now_iso()
        with self.tx() as conn:
            conn.execute(
                """
                INSERT INTO quota_snapshots (
                    provider, pool_name, bucket_id, window_type, remaining_fraction,
                    disabled, reset_time, raw_json, captured_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    provider,
                    pool_name,
                    bucket_id,
                    window_type,
                    remaining_fraction,
                    int(disabled),
                    reset_time,
                    json.dumps(raw_json),
                    now,
                ),
            )

    def record_event(
        self,
        run_id: str,
        kind: str,
        payload: dict[str, Any],
        step_id: str | None = None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self.tx() as conn:
            cur = conn.execute(
                """
                INSERT INTO events (run_id, step_id, kind, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (run_id, step_id, kind, json.dumps(payload), now),
            )
            ev_id = cur.lastrowid
        return {
            "id": ev_id,
            "run_id": run_id,
            "step_id": step_id,
            "kind": kind,
            "payload": payload,
            "created_at": now,
        }

    def command_approved(self, run_id, step_id, command):
        with self.read() as conn:
            row = conn.execute(
                "SELECT payload_json FROM events WHERE run_id=? AND kind='plan_approved' ORDER BY id DESC LIMIT 1",
                (run_id,),
            ).fetchone()
            return bool(row and json.loads(row[0]).get("commands", {}).get(step_id) == command)

    def revisions(self, rid):
        with self.read() as conn:
            records = []
            for row in conn.execute(
                "SELECT * FROM plan_revisions WHERE run_id=? ORDER BY version", (rid,)
            ):
                item = dict(row)
                item["payload"] = json.loads(item["payload"])
                item["evidence"] = json.loads(item["evidence"] or "null")
                records.append(item)
            return records

    def add_revision(self, rid, version, payload, binding):
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO plan_revisions(run_id, version, created, payload, binding) VALUES(?,?,?,?,?)",
                (rid, version, utc_now_iso(), json.dumps(payload), binding),
            )

    def decide_revision(self, rid, version, decision, evidence):
        with self.tx() as conn:
            if not conn.execute(
                """UPDATE plan_revisions SET decision=?, decided=?, evidence=?
                WHERE run_id=? AND version=? AND decision IS NULL""",
                (decision, utc_now_iso(), json.dumps(evidence), rid, version),
            ).rowcount:
                raise ValueError("Revision is no longer pending")

    def file_warnings(self, run_id: str) -> list[dict]:
        with self.read() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM events WHERE run_id=? AND kind='file_warning' ORDER BY id",
                (run_id,),
            )
            return [json.loads(row[0]) for row in rows]

    def list_events(self, run_id: str, limit: int = 300) -> list[dict[str, Any]]:
        with self.read() as conn:
            rows = conn.execute(
                """
                SELECT * FROM events WHERE run_id = ? ORDER BY id DESC LIMIT ?
                """,
                (run_id, limit),
            ).fetchall()
            out = []
            commands = {s["id"]: s["verify_cmd"] for s in self.list_steps(run_id)}
            simulated = conn.execute("SELECT simulate FROM runs WHERE id=?", (run_id,)).fetchone()
            for r in reversed(rows):
                payload = json.loads(r["payload_json"])
                if r["kind"] == "verification_result":
                    cmd = commands.get(r["step_id"])
                    status = verification_status(
                        cmd, payload.get("status"), payload.get("output"), simulated[0]
                    )
                    payload = verification_event(cmd, status, payload.get("output"))
                out.append(
                    {
                        "id": r["id"],
                        "run_id": r["run_id"],
                        "step_id": r["step_id"],
                        "kind": r["kind"],
                        "payload": payload,
                        "created_at": r["created_at"],
                    }
                )
            return out
