"""Operator-controlled collaboration. Agent output never invokes a control route."""

from __future__ import annotations

import json
import re
import uuid
from typing import Literal

from pydantic import BaseModel, Field

from . import office
from .db import utc_now_iso


class Memory(BaseModel, extra="forbid"):
    scope: Literal["project", "role", "personal"]
    category: Literal["preference", "fact", "lesson", "decision"]
    role: str = Field(default="", max_length=128)
    text: str = Field(min_length=1, max_length=2000)


def memory_key(run, entry):
    if entry.scope == "role":
        if entry.role not in {m["role"] for m in run.get("team", [])}:
            raise ValueError("Select a role from this run.")
    elif entry.role:
        raise ValueError("Only role memories have a role.")
    return "" if entry.scope == "personal" else run["repo_path"]


def memories(db, run):
    with db.read() as conn:
        return [dict(row) for row in conn.execute(
            """SELECT id,scope,category,role,body AS text,updated_at,source_run,revision
               FROM memories WHERE project=? OR scope='personal' ORDER BY updated_at DESC""",
            (run["repo_path"],),
        )]


def save_memory(db, run, entry, key=None, revision=None):
    project = memory_key(run, entry)
    body = entry.text.strip()
    if not body or re.search(
        r"(?i)-----BEGIN .*PRIVATE KEY|\bBearer\s+|(?:password|api[_ -]?key|token|secret)\s*[:=]|"
        r"\b(?:sk-|ghp_|github_pat_|ya29\.)[\w.-]{8,}|[\x00-\x08\x0b-\x1f\x7f\u061c\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]", body
    ):
        raise ValueError("Enter a note without credentials or hidden controls.")
    with db.tx() as conn:
        if key:
            result = conn.execute(
                """UPDATE memories SET body=?, category=?,updated_at=?,revision=revision+1
                   WHERE id=? AND project=? AND role=? AND scope=? AND revision=?""",
                (body, entry.category, utc_now_iso(), key, project, entry.role, entry.scope, revision),
            )
            if not result.rowcount:
                raise ValueError("Memory changed or unavailable. Reopen the library.")
        else:
            key = uuid.uuid4().hex
            conn.execute(
                """INSERT INTO memories(id,project,scope,category,role,body,source_run,updated_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (key, project, entry.scope, entry.category, entry.role, body, run["id"], utc_now_iso()),
            )
    return key


class Control(BaseModel, extra="forbid"):
    action: Literal["hold", "release", "message", "withdraw", "assign", "steer"]
    turn_token: str = ""
    step_id: str
    role: str
    target: str = ""
    message: str = Field(default="", max_length=4000)
    message_id: str = ""
    confirm_live: bool = Field(default=False, strict=True)


def control(db, rid, req):
    with db.tx() as conn:
        run = db.get_run(rid)
        if not run or run["status"] not in ("RUNNING", "AWAITING_VERIFICATION", "PAUSED_QUOTA"):
            raise ValueError("This run is no longer active.")
        s = next((s for s in run["steps"] if s["id"] == req.step_id), None)
        if not s or s["role"] != req.role or s["task_id"] == "plan":
            raise ValueError("Assignment changed. Refresh the task.")
        sid, action = s["id"], req.action
        if not run["simulate"] and action in ("message", "assign", "steer") and not req.confirm_live:
            raise ValueError("Confirm the live worker and subscription use.")
        if s["status"] not in ("QUEUED", "RUNNING", "PREFLIGHT", "PAUSED_QUOTA") and not (
            s["status"] == "VERIFICATION_GATE" and s["held"]
        ):
            raise ValueError("This turn has already reached verification or finished.")
        payload = {"role": s["role"]}
        if action == "hold":
            if s["held"]:
                raise ValueError("Already on hold.")
            conn.execute("INSERT INTO office_holds VALUES (?)", (sid,))
        elif action == "release":
            if not conn.execute("DELETE FROM office_holds WHERE step_id=?", (sid,)).rowcount:
                raise ValueError("No hold to release.")
        elif action == "withdraw":
            if not conn.execute(
                "DELETE FROM office_messages WHERE step_id=? AND id=? AND state='queued'",
                (sid, req.message_id),
            ).rowcount:
                raise ValueError("This message is no longer queued.")
        elif action == "assign":
            if s["status"] != "QUEUED" or req.target == s["role"] or s["mail"]:
                raise ValueError("Only untouched queued work without messages can move.")
            office.reassign(conn, db.run_profile(rid), s, req.target, queued=True)
            payload["target"] = req.target
        else:
            if run.get("discussion"):
                raise ValueError("Use a follow-up meeting for additional discussion turns.")
            if not req.message.strip() or len(s["mail"]) >= 3 or any(
                m["state"] in ("queued", "scheduled", "sent") for m in s["mail"]
            ):
                raise ValueError("One pending message and three total messages per task are allowed.")
            if action == "steer" and (
                not run.get("steering") or run["simulate"] or s["provider"] != "openai"
                or s["status"] != "RUNNING" or not req.turn_token
            ):
                raise ValueError("Live Codex steering is unavailable for this task.")
            mid = uuid.uuid4().hex
            conn.execute(
                """INSERT INTO office_messages(id,step_id,body,state,created_at)
                   VALUES (?,?,?,?,?)""",
                (mid, sid, req.message.strip(), "sent" if action == "steer" else "queued", utc_now_iso()),
            )
            payload["message_id"] = mid
        db.record_event(rid, "office_" + action, payload, sid)
        return payload.get("message_id")


def schedule_followup(db, step):
    """Commit the extra turn before preflight so a withdrawal cannot leave an empty dispatch."""
    with db.tx() as conn:
        claimed = conn.execute(
            "UPDATE office_messages SET state='scheduled' WHERE step_id=? AND state='queued'",
            (step["id"],),
        )
        if claimed.rowcount != 1:
            raise ValueError("The operator message is no longer available.")
        db.transition_step(step["id"], "PREFLIGHT")


def prepare_turn(db, step, prompt, refs):
    """Persist routing before dispatch. Interrupted delivery is uncertain, never auto-resend it."""
    with db.tx() as conn:
        mail = conn.execute(
            "SELECT id,body FROM office_messages WHERE step_id=? AND state IN ('queued','scheduled')", (step["id"],)
        ).fetchone()
        if mail:
            conn.execute("UPDATE office_messages SET state='sent' WHERE id=?", (mail["id"],))
            prompt += (
                "\nOperator message for this task. Keep the original scope and verification rules. "
                "Answer the question in your final reply.\n" + mail["body"]
            )
        receipts = {r["task"]: uuid.uuid4().hex[:16] for r in refs}
        if mail:
            receipts["operator"] = uuid.uuid4().hex[:16]
        if receipts:
            prompt += (
                "\nFor each received excerpt or message append its exact [ACK code] on a separate line "
                "after your substantive answer. Receipt codes: " + json.dumps(receipts)
            )
    return prompt, mail, receipts


def record_reply(db, step, outcome, mail, receipts):
    if not receipts:
        return
    reply = outcome.response_text or ""
    acknowledged = []
    for sender, code in receipts.items():
        marker = "[ACK " + code + "]"
        if marker in reply.splitlines():
            acknowledged.append(sender)
            reply = reply.replace(marker, "").strip()
    if not reply.strip():
        outcome.status = "HARD_ERROR"
        outcome.error_message = "Worker returned only receipt markers."
        return
    outcome.response_text = reply
    with db.tx() as conn:
        if mail:
            conn.execute(
                "UPDATE office_messages SET state=?,reply=? WHERE id=?",
                ("acknowledged" if "operator" in acknowledged else "answered", reply[:4000], mail["id"]),
            )
        db.record_event(step["run_id"], "office_reply", {
            "included": list(receipts), "acknowledged": acknowledged,
            "message_id": mail["id"] if mail else None,
        }, step["id"])
