from __future__ import annotations

import contextlib
import datetime
import json
import pathlib
import sqlite3
import threading
from collections.abc import Iterator
from typing import Any

from .office import character_slots

TASK_STATES: set[str] = {
    "QUEUED",
    "AWAITING_APPROVAL",
    "PREFLIGHT",
    "RUNNING",
    "PAUSED_QUOTA",
    "OVERLOAD_BACKOFF",
    "CRASH_RECOVERY",
    "VERIFICATION_GATE",
    "SUCCEEDED",
    "FAILED",
    "BLOCKED",
}

VALID_STEP_TRANSITIONS: dict[str, set[str]] = {
    "QUEUED": {"AWAITING_APPROVAL", "PREFLIGHT", "FAILED"},
    "AWAITING_APPROVAL": {"QUEUED", "PREFLIGHT", "FAILED"},
    "PREFLIGHT": {"RUNNING", "PAUSED_QUOTA", "FAILED"},
    "RUNNING": {"VERIFICATION_GATE", "PAUSED_QUOTA", "OVERLOAD_BACKOFF", "CRASH_RECOVERY", "FAILED"},
    "PAUSED_QUOTA": {"PREFLIGHT", "FAILED"},
    "OVERLOAD_BACKOFF": {"RUNNING", "PREFLIGHT", "FAILED"},
    "CRASH_RECOVERY": {"PREFLIGHT", "FAILED"},
    "VERIFICATION_GATE": {"BLOCKED", "SUCCEEDED", "RUNNING", "PREFLIGHT", "FAILED"},
    "SUCCEEDED": set(),
    "FAILED": set(),
    "BLOCKED": set(),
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

                CREATE TABLE IF NOT EXISTS memories (
                    id TEXT PRIMARY KEY, project TEXT NOT NULL, scope TEXT NOT NULL,
                    category TEXT NOT NULL, role TEXT NOT NULL, body TEXT NOT NULL,
                    source_run TEXT NOT NULL, updated_at TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1
                );
                CREATE INDEX IF NOT EXISTS memory_project ON memories(project);
                CREATE TABLE IF NOT EXISTS office_holds (
                    step_id TEXT PRIMARY KEY REFERENCES steps(id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS office_messages (
                    id TEXT PRIMARY KEY, step_id TEXT NOT NULL REFERENCES steps(id) ON DELETE CASCADE,
                    body TEXT NOT NULL, state TEXT NOT NULL, reply TEXT, created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS mail_step ON office_messages(step_id);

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
            if not any(row["name"] == "pending_verification_sha" for row in conn.execute("PRAGMA table_info(steps)")):
                conn.execute("ALTER TABLE steps ADD COLUMN pending_verification_sha TEXT")
            if not any(row["name"] == "display_name" for row in conn.execute("PRAGMA table_info(runs)")):
                conn.execute("ALTER TABLE runs ADD COLUMN display_name TEXT")
            if not any(row["name"] == "base_branch" for row in conn.execute("PRAGMA table_info(runs)")):
                conn.execute("ALTER TABLE runs ADD COLUMN base_branch TEXT")

    def delete_history(self, run_id: str) -> bool:
        with self.tx() as conn:
            return (
                conn.execute(
                    "DELETE FROM runs WHERE id = ? AND status IN ('SUCCEEDED', 'FAILED', 'BLOCKED')", (run_id,)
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
            if not row:
                return None
            profile = json.loads(row[0])
            # Older discussions did not store the original roster positions.
            if profile.get("discussion") and "character_slots" not in profile and profile.get("source_run"):
                parent = conn.execute(
                    "SELECT snapshot FROM run_profiles WHERE run_id=?", (profile["source_run"],)
                ).fetchone()
                if parent:
                    profile["character_slots"] = character_slots(json.loads(parent[0]))
            return profile

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self.read() as conn:
            row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if not row:
                return None
            run = dict(row)
            run["simulate"] = bool(run["simulate"])
            run["require_approval"] = bool(run["require_approval"])
            profile = self.run_profile(run_id)
            run["profile"] = profile["id"] if profile else None
            run["profile_name"] = profile["name"] if profile else None
            run["steps"] = self.list_steps(run_id)
            if profile:
                # Dry planning has no executable step. Expose only its recorded display fields.
                planner_id = profile.get("planner")
                run["team"] = [
                    {"role": key, "role_name": role.get("name") or key, "planner": key == planner_id,
                     **{k: role.get(k) for k in ("provider", "model", "effort", "sandbox")}}
                    for key, role in profile.get("roles", {}).items()
                ]
                for member in run["team"]:
                    if slot := profile.get("character_slots", {}).get(member["role"]):
                        member["character_slot"] = slot
                run["discussion"] = bool(profile.get("discussion"))
                run["steering"] = bool(profile.get("steering"))
                run["source_run"] = profile.get("source_run")
                run["rounds"] = profile.get("rounds", 1)
                run["reserve_pct"] = profile.get("reserve_pct", 0)
                planner = profile.get("roles", {}).get(planner_id)
                if run["simulate"] and planner:
                    run["simulated_planner"] = {
                        "role": planner_id,
                        "role_name": planner.get("name") or planner_id,
                        "provider": planner["provider"],
                        "model": planner["model"],
                        "effort": planner["effort"],
                        "sandbox": planner["sandbox"],
                    }
                for step in run["steps"]:
                    step["role_name"] = (
                        profile.get("roles", {}).get(step["role"], {}).get("name") or step["role"]
                    )
            run["sessions"] = self.list_worker_sessions(run_id)
            run["receipts"] = [
                {"step_id": row[0], "created_at": row[1], **json.loads(row[2])}
                for row in conn.execute(
                    "SELECT step_id,created_at,payload_json FROM events WHERE run_id=? AND kind='office_reply' ORDER BY id",
                    (run_id,),
                )
            ]
            if run.get("status") == "FAILED":
                replan = conn.execute(
                    """SELECT kind, json_extract(payload_json, '$.run_id') AS child
                       FROM events WHERE run_id=? AND kind IN ('replan_started','replan_failed')
                       ORDER BY id DESC LIMIT 1""",
                    (run_id,),
                ).fetchone()
                if replan:
                    run["replacement_plan"] = replan["child"]
            if run.get("status") in {"AWAITING_VERIFICATION", "SUCCEEDED"}:
                run["review_warnings"] = [
                    warning["message"]
                    for warning in self.file_warnings(run_id)
                    if warning.get("review_truncated")
                ]
            if run.get("status") == "AWAITING_VERIFICATION":
                request = conn.execute(
                    "SELECT payload_json FROM events WHERE run_id=? AND kind='verification_requested' "
                    "ORDER BY id DESC LIMIT 1",
                    (run_id,),
                ).fetchone()
                run["verification"] = json.loads(request[0]) if request else None
            # Keep all attempt boundaries even after verbose logs exceed the UI event limit.
            run["timeline"] = [
                dict(event)
                for event in conn.execute(
                    """SELECT step_id, kind, created_at,
                          json_extract(payload_json,'$.followup') AS followup,
                          CASE WHEN kind='step_dispatched' THEN json_extract(payload_json,'$.report_context') END AS context_json,
                          CASE WHEN kind='verification_result' THEN json_extract(payload_json,'$.passed') END AS passed
                   FROM events WHERE run_id = ?
                   AND kind IN ('step_dispatched','verification_result','step_failed','step_blocked',
                                'paused_quota','overload_backoff','plan_generated',
                                'run_cancelled','run_error','attempt_interrupted')
                   ORDER BY id""",
                    (run_id,),
                )
            ]
            for event in run["timeline"]:
                if not event.get("followup"):
                    del event["followup"]
                refs = event.pop("context_json")
                if refs is not None:
                    event["report_context"] = json.loads(refs)
                if event["passed"] is None:
                    del event["passed"]
            return run

    def office_history(self, run_id):
        """Compact replay metadata only. Never return prompts, arguments, responses or errors."""
        with self.read() as conn:
            rows = conn.execute(
                """SELECT step_id, kind, created_at,
                          json_extract(payload_json, '$.passed') AS passed,
                          json_extract(payload_json, '$.effort') AS effort,
                          json_extract(payload_json, '$.followup') AS followup,
                          json_extract(payload_json, '$.report_context') AS refs,
                          CASE WHEN kind='step_failed' THEN
                            CASE WHEN json_array_length(payload_json,'$.denied_actions') > 0 THEN 'denied'
                                 WHEN json_extract(payload_json,'$.error') LIKE 'Verification environment/setup error%'
                                 THEN 'setup' END END AS failure
                   FROM events WHERE run_id=? AND kind IN
                      ('step_dispatched','verification_requested','verification_approved','verification_result',
                       'step_failed','step_blocked','step_succeeded','paused_quota','overload_backoff','plan_generated',
                       'plan_approved','run_resumed','run_cancelled','run_error','attempt_interrupted')
                   ORDER BY id""", (run_id,)
            )
            history = []
            for row in rows:
                event = {k: v for k, v in dict(row).items() if v is not None}
                if "refs" in event:
                    event["report_context"] = json.loads(event.pop("refs"))
                history.append(event)
            return history

    def list_runs(self, limit: int = 30, *, include_active: bool = False) -> list[dict[str, Any]]:
        with self.read() as conn:
            rows = conn.execute(
                """SELECT runs.*, (SELECT MAX(id) FROM events WHERE run_id=runs.id) AS last_event_id,
                          json_extract(snapshot, '$.id') AS profile,
                          json_extract(snapshot, '$.name') AS profile_name,
                          json_extract(snapshot, '$.reserve_pct') AS reserve_pct,
                          json_extract(snapshot, '$.steering') AS steering,
                          json_extract(snapshot, '$.discussion') AS discussion
                   FROM runs LEFT JOIN run_profiles ON run_id=runs.id
                   WHERE runs.id IN (SELECT id FROM runs ORDER BY created_at DESC LIMIT ?)
                      OR (? AND status NOT IN ('SUCCEEDED', 'FAILED', 'BLOCKED'))
                   ORDER BY created_at DESC""",
                (limit, include_active),
            ).fetchall()
            out = []
            for row in rows:
                d = dict(row)
                d["simulate"] = bool(d["simulate"])
                d["require_approval"] = bool(d["require_approval"])
                d["floor"] = [dict(item) for item in conn.execute(
                    """SELECT role,status,provider,steps.updated_at,json_extract(token_usage_json,'$.total_tokens') AS tokens,
                              h.step_id IS NOT NULL AS held
                       FROM steps LEFT JOIN office_holds h ON h.step_id=steps.id WHERE run_id=?""",
                    (d["id"],),
                )]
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
                    status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    step.get("verify_cmd"),
                    json.dumps(step.get("depends_on", [])),
                    step.get("status", "QUEUED"),
                    now,
                    now,
                ),
            )
        return self.get_step(step["id"])  # type: ignore[return-value]

    def _hydrate_step(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        with self.read() as conn:
            d["held"] = bool(conn.execute("SELECT 1 FROM office_holds WHERE step_id=?", (d["id"],)).fetchone())
            d["mail"] = [dict(m) for m in conn.execute(
                "SELECT id,state,body,reply,created_at FROM office_messages WHERE step_id=? ORDER BY created_at",
                (d["id"],),
            )]
        d["escalate_to"] = json.loads(d.pop("escalate_json") or "[]")
        d["target_files"] = json.loads(d.pop("target_files_json") or "[]")
        d["depends_on"] = json.loads(d.pop("depends_on_json") or "[]")
        d["token_usage"] = json.loads(d.pop("token_usage_json") or "{}")
        return d

    def get_step(self, step_id: str) -> dict[str, Any] | None:
        with self.read() as conn:
            row = conn.execute("SELECT * FROM steps WHERE id = ?", (step_id,)).fetchone()
            return self._hydrate_step(row) if row else None

    def list_steps(self, run_id: str) -> list[dict[str, Any]]:
        with self.read() as conn:
            rows = conn.execute(
                "SELECT * FROM steps WHERE run_id = ? ORDER BY created_at ASC, task_id ASC",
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
            "pending_verification_sha",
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
            if current == "RUNNING" and new_status != current:
                # A successful turn has already saved its answer. Never resend uncertain mail.
                conn.execute(
                    "UPDATE office_messages SET state='unconfirmed' WHERE step_id=? AND state='sent'",
                    (step_id,),
                )
            updates = self._step_updates(fields)
            if "token_usage" in updates:
                updates["token_usage_json"] = json.dumps(updates.pop("token_usage"))
            if current == "VERIFICATION_GATE" and new_status != current:
                updates["pending_verification_sha"] = None
            updates["status"] = new_status
            updates["updated_at"] = utc_now_iso()
            cols = ", ".join(f"{k} = ?" for k in updates)
            vals = list(updates.values()) + [step_id]
            conn.execute(f"UPDATE steps SET {cols} WHERE id = ?", vals)
            return self.get_step(step_id)  # type: ignore[return-value]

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
                f"SELECT * FROM steps WHERE status IN ({placeholders}) ORDER BY updated_at ASC",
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

    def claim_replan(self, run_id, failed_ids):
        """Consume an explicit one-plan approval only for exhausted verification retries."""
        with self.tx() as conn:
            row = conn.execute(
                """SELECT payload_json FROM events WHERE run_id=?
                   AND kind IN ('plan_approved','replan_requested') ORDER BY id DESC LIMIT 1""",
                (run_id,),
            ).fetchone()
            if not row or json.loads(row[0]).get("auto_replan") is not True:
                return False
            exhausted = {
                row[0] for row in conn.execute(
                    """SELECT step_id FROM events WHERE run_id=? AND kind='step_failed'
                       AND json_extract(payload_json, '$.verification_exhausted')=1""",
                    (run_id,),
                )
            }
            if not failed_ids or set(failed_ids) != exhausted:
                return False
            self.record_event(run_id, "replan_requested", {})
            return True

    def command_approved(self, run_id, step_id, command):
        with self.read() as conn:
            row = conn.execute(
                "SELECT payload_json FROM events WHERE run_id=? AND kind='plan_approved' ORDER BY id DESC LIMIT 1",
                (run_id,),
            ).fetchone()
            return bool(row and json.loads(row[0]).get("commands", {}).get(step_id) == command)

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
            for r in reversed(rows):
                out.append(
                    {
                        "id": r["id"],
                        "run_id": r["run_id"],
                        "step_id": r["step_id"],
                        "kind": r["kind"],
                        "payload": json.loads(r["payload_json"]),
                        "created_at": r["created_at"],
                    }
                )
            return out
