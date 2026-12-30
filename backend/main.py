from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import verify_env

from . import collaboration
from .config import (
    DEFAULT_ANTIGRAVITY_MODELS,
    MODEL_EFFORT_CATALOG,
    OPENAI_ALLOWED_MODELS,
    OrchestratorConfig,
    get_project_root,
    load_config,
    parse_agy_models_output,
    remember_models,
    restore_models,
    save_config,
)
from .db import StateDB
from .engine import OrchestratorEngine
from .office import OfficeRequest
from .proc import capture
from .quota import QuotaMonitor
from .worktree import GitFilterError, bind_peer, get_unified_diff, merge_worktree_to_main


class WebSocketHub:
    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    @property
    def has_clients(self) -> bool:
        return bool(self._clients)

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept(subprotocol="studio")
        async with self._lock:
            self._clients.add(ws)

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.discard(ws)

    async def broadcast(self, message: dict[str, Any]) -> None:
        async with self._lock:
            clients = list(self._clients)
        stale: list[WebSocket] = []
        for ws in clients:
            try:
                await ws.send_json(message)
            except Exception:
                stale.append(ws)
        for ws in stale:
            await self.disconnect(ws)


STUDIO_TOKEN = secrets.token_urlsafe(32)


def valid_token(value: str) -> bool:
    return value.isascii() and secrets.compare_digest(value, STUDIO_TOKEN)


config_lock = asyncio.Lock()
cfg: OrchestratorConfig = load_config()
db = StateDB(get_project_root() / "data" / "orchestrator.sqlite3")
quota_monitor = QuotaMonitor(cfg)
ws_hub = WebSocketHub()
engine = OrchestratorEngine(cfg=cfg, db=db, quota=quota_monitor, broadcast=ws_hub.broadcast)
startup_preflight: dict[str, Any] = {}
boot_recovery: list[dict[str, Any]] = []
discovered_provider_models: dict[str, list[str]] = {
    "antigravity": list(DEFAULT_ANTIGRAVITY_MODELS),
    "openai": list(OPENAI_ALLOWED_MODELS),
}


async def discover_provider_models() -> dict[str, list[str]]:
    agy_models = restore_models() or list(DEFAULT_ANTIGRAVITY_MODELS)
    try:
        rc, out, _ = await capture([cfg.providers.antigravity.binary, "models"])
        if rc == 0 and out:
            parsed_models, parsed_efforts = parse_agy_models_output(
                out.decode("utf-8", errors="replace")
            )
            parsed_models = [slug for slug in parsed_models if slug not in OPENAI_ALLOWED_MODELS]
            if parsed_models:
                agy_models = parsed_models
                for m_slug, effs in parsed_efforts.items():
                    if m_slug not in OPENAI_ALLOWED_MODELS:
                        MODEL_EFFORT_CATALOG[m_slug] = effs
                remember_models(parsed_efforts)
    except Exception:
        pass
    return {
        "antigravity": agy_models,
        "openai": list(OPENAI_ALLOWED_MODELS),
    }


DASHBOARD_QUOTA_INTERVAL_SEC = 30


async def refresh_dashboard_quotas() -> None:
    """Share fresh readings across connected dashboards without storing periodic snapshots."""
    loop = asyncio.get_running_loop()
    next_check = loop.time() + DASHBOARD_QUOTA_INTERVAL_SEC
    while True:
        await asyncio.sleep(next_check - loop.time())
        next_check = loop.time() + DASHBOARD_QUOTA_INTERVAL_SEC
        if not ws_hub.has_clients:
            continue
        try:
            quotas = await quota_monitor.get_all(force=True)
            await ws_hub.broadcast({"type": "quota_update", "quotas": quotas})
        except Exception:
            logging.getLogger(__name__).exception("Dashboard quota refresh failed")
        # Skip a missed tick instead of immediately repeating a slow probe.
        if next_check <= loop.time():
            next_check = loop.time() + DASHBOARD_QUOTA_INTERVAL_SEC


@contextlib.asynccontextmanager
async def lifespan(_app: FastAPI):
    global startup_preflight, boot_recovery, discovered_provider_models
    startup_preflight, discovered_provider_models = await asyncio.gather(
        verify_env.run_preflight_checks(probe_quota=False),
        discover_provider_models(),
    )
    boot_recovery = await engine.recover_on_boot()
    engine.start_background_loops()
    quota_refresh = asyncio.create_task(refresh_dashboard_quotas())
    print(
        f"[orch] Private launch link: http://127.0.0.1:{cfg.server.port}/#token={STUDIO_TOKEN}", flush=True
    )
    try:
        yield
    finally:
        quota_refresh.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await quota_refresh
        await engine.shutdown()
        db.close()


app = FastAPI(title="Orchestrator Studio (Local Cross-Subscription)", lifespan=lifespan)
app.mount(
    "/assets",
    StaticFiles(directory=Path(__file__).resolve().parents[1] / "ui" / "assets"),
    name="assets",
)


def allowed_headers(headers, *, websocket=False):
    hosts = headers.getlist("host")
    origins = headers.getlist("origin")
    if len(hosts) != 1 or hosts[0].lower() not in cfg.server.allowed_hosts:
        return False
    if not origins:
        return not websocket
    return len(origins) == 1 and origins[0].lower() in cfg.server.allowed_origins


@app.middleware("http")
async def validate_loopback_host_and_origin(request: Request, call_next):
    if not allowed_headers(request.headers):
        return JSONResponse(status_code=403, content={"detail": "Disallowed Host or Origin"})
    path = request.scope["path"]
    if path == "/api" or path.startswith("/api/"):
        tokens = request.headers.getlist("x-studio-token")
        if len(tokens) != 1 or not valid_token(tokens[0]):
            return JSONResponse(
                status_code=401, content={"detail": "Open the private link printed by Studio."}
            )
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    # Revalidate local dashboard assets after upgrades, retaining ETag-based 304s.
    if request.url.path == "/" or request.url.path.startswith("/assets/"):
        response.headers["Cache-Control"] = "no-cache"
    else:
        response.headers["Cache-Control"] = "no-store"
    return response


class LaunchRunRequest(BaseModel):
    profile: str | None = None
    repo_path: str = "."
    goal: str
    simulate: bool = False
    require_approval: bool | None = None
    simulate_quota_pause: bool = False
    steering: bool = Field(default=False, strict=True)
    reserve_pct: int = Field(default=0, ge=0, le=90, strict=True)


class ApproveRunRequest(BaseModel):
    role_overrides: dict[str, str] = Field(default_factory=dict)
    effort_overrides: dict[str, str] = Field(default_factory=dict)
    approved_commands: list[str] = Field(default_factory=list)
    auto_replan: bool = Field(default=False, strict=True)


@app.get("/", response_class=HTMLResponse)
async def serve_ui():
    ui_file = get_project_root() / "ui" / "index.html"
    return HTMLResponse(ui_file.read_text(encoding="utf-8"))


class BrowseRequest(BaseModel):
    path: str = "."


@app.post("/api/folders")
def browse_folders(req: BrowseRequest, request: Request):
    """List immediate directories only, on the machine running Studio."""
    origin = request.headers.get("origin", "").lower()
    if origin != "http://" + request.headers["host"].lower():
        raise HTTPException(403, "Open the folder picker from Studio.")
    try:
        current = Path(req.path).expanduser().resolve(strict=True)
        folders = []
        for entry in current.iterdir():
            try:
                if entry.is_dir():
                    folders.append({"name": entry.name, "path": str(entry)})
            except OSError:
                continue
        return JSONResponse(
            {
                "path": str(current),
                "parent": str(current.parent) if current.parent != current else None,
                "repository": (current / ".git").exists(),
                "folders": sorted(folders, key=lambda item: item["name"].casefold()),
            },
            headers={"Cache-Control": "no-store"},
        )
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(400, "Cannot open this folder. Check the path and permissions.") from exc


@app.get("/api/health")
async def get_health():
    return {
        "status": "ok",
        "preflight": startup_preflight,
        "boot_recovery": boot_recovery,
        "model_catalog": MODEL_EFFORT_CATALOG,
        "provider_models": discovered_provider_models,
    }


@app.post("/api/health/recheck")
async def recheck_health():
    global startup_preflight, discovered_provider_models
    startup_preflight, discovered_provider_models = await asyncio.gather(
        verify_env.run_preflight_checks(probe_quota=False),
        discover_provider_models(),
    )
    return {
        "status": "ok",
        "preflight": startup_preflight,
        "model_catalog": MODEL_EFFORT_CATALOG,
        "provider_models": discovered_provider_models,
    }


@app.get("/api/config")
async def get_config():
    yaml_text = (get_project_root() / "orchestrator.yaml").read_text(encoding="utf-8")
    return {
        "config": cfg.model_dump(mode="json"),
        "yaml": yaml_text,
        "model_catalog": MODEL_EFFORT_CATALOG,
        "provider_models": discovered_provider_models,
    }


@app.put("/api/config")
async def update_config(new_cfg: OrchestratorConfig):
    global cfg
    async with config_lock:
        if (new_cfg.server, new_cfg.providers, new_cfg.version) != (
            cfg.server,
            cfg.providers,
            cfg.version,
        ):
            raise HTTPException(403, "Server and provider settings are read-only")
        yaml_text = save_config(new_cfg)
        cfg = new_cfg
        engine.reload_config(cfg)
        await ws_hub.broadcast(
            {"type": "config_updated", "config": cfg.model_dump(mode="json"), "yaml": yaml_text}
        )
        return {"config": new_cfg.model_dump(mode="json"), "yaml": yaml_text}


@app.get("/api/quota")
async def cached_quota():
    return quota_monitor.cached_reports()


@app.post("/api/quota")
async def get_quota(force: bool = False):
    quotas = await quota_monitor.get_all(force=force)
    for prov, rep in quotas.items():
        if rep.get("ok"):
            for b in rep.get("buckets", []):
                db.save_quota_snapshot(
                    provider=prov,
                    pool_name=b["pool_name"],
                    bucket_id=b["bucket_id"],
                    window_type=b["window_type"],
                    remaining_fraction=b["remaining_fraction"],
                    disabled=b["disabled"],
                    reset_time=b.get("reset_time"),
                    raw_json=b,
                )
    await ws_hub.broadcast({"type": "quota_update", "quotas": quotas})
    return quotas


@app.get("/api/runs")
async def list_runs():
    return {"runs": db.list_runs(limit=30, include_active=True)}


@app.post("/api/runs")
async def create_run(req: LaunchRunRequest):
    if not req.goal.strip():
        raise HTTPException(status_code=400, detail="Goal must not be empty.")
    if req.profile is not None and req.profile not in cfg.profiles:
        raise HTTPException(400, "Unknown profile. Refresh the saved profiles.")
    try:
        repo_path = str(Path(req.repo_path).expanduser())
    except RuntimeError as exc:
        raise HTTPException(400, "Cannot expand repository path") from exc
    try:
        run = await engine.launch_run(
            profile=req.profile,
            repo_path=repo_path,
            goal=req.goal.strip(),
            simulate=req.simulate,
            require_approval=req.require_approval,
            simulate_quota_pause=req.simulate_quota_pause,
            steering=req.steering,
            reserve_pct=req.reserve_pct,
        )
    except GitFilterError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"run": run}


@app.get("/api/runs/{run_id}")
async def get_run(run_id: str):
    run = engine.public_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    events = db.list_events(run_id, limit=300)
    return {"run": run, "events": events}


class RenameRequest(BaseModel):
    name: str


@app.patch("/api/runs/{run_id}")
async def rename_run(run_id: str, req: RenameRequest):
    name = req.name.strip()
    if not name or len(name) > 100:
        raise HTTPException(400, "Enter a name of 1 to 100 characters.")
    if not db.get_run(run_id):
        raise HTTPException(404, "Run not found")
    db.update_run(run_id, display_name=name)
    await engine.broadcast_run_state(run_id)
    return {"run": db.get_run(run_id)}


@app.delete("/api/runs/{run_id}")
async def delete_run(run_id: str):
    if not db.get_run(run_id):
        raise HTTPException(404, "Run not found")
    if not db.delete_history(run_id):
        raise HTTPException(409, "Finish or cancel the run before deleting its history.")
    await ws_hub.broadcast({"type": "run_deleted", "run_id": run_id})
    return {"ok": True}


@app.get("/api/runs/{run_id}/office")
async def office_history(run_id: str):
    run = db.get_run(run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    if run["status"] not in {"SUCCEEDED", "FAILED", "BLOCKED"}:
        raise HTTPException(409, "Replay is available when the run has finished.")
    return {"history": db.office_history(run_id)}


@app.post("/api/runs/{run_id}/office")
async def office_followup(run_id: str, req: OfficeRequest):
    try:
        return {"run": await engine.office_followup(run_id, req)}
    except KeyError:
        raise HTTPException(404, "Source run not found")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except GitFilterError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/runs/{run_id}/office/control")
async def office_control(run_id: str, req: collaboration.Control):
    try:
        await engine.control_step(run_id, req)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True}


def memory_source(run_id):
    run = db.get_run(run_id)
    if not run or not run.get("repo_path"):
        raise HTTPException(404, "Project unavailable.")
    return run


@app.get("/api/runs/{run_id}/memory")
async def list_memory(run_id: str):
    return {"entries": collaboration.memories(db, memory_source(run_id))}


@app.post("/api/runs/{run_id}/memory")
async def add_memory(run_id: str, req: collaboration.Memory):
    try:
        return {"id": collaboration.save_memory(db, memory_source(run_id), req)}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.put("/api/runs/{run_id}/memory/{key}")
async def edit_memory(run_id: str, key: str, revision: int, req: collaboration.Memory):
    try:
        return {"id": collaboration.save_memory(db, memory_source(run_id), req, key, revision)}
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.delete("/api/runs/{run_id}/memory/{key}")
async def forget_memory(run_id: str, key: str, revision: int):
    run = memory_source(run_id)
    with db.tx() as conn:
        if not conn.execute(
            "DELETE FROM memories WHERE id=? AND revision=? AND (project=? OR scope='personal')",
            (key, revision, run["repo_path"]),
        ).rowcount:
            raise HTTPException(409, "Memory changed or unavailable. Reopen the library.")
    return {"ok": True}


@app.post("/api/runs/{run_id}/approve")
async def approve_run(run_id: str, req: ApproveRunRequest):
    try:
        run = await engine.approve_run(
            run_id, effort_overrides=req.effort_overrides, approved_commands=req.approved_commands,
            role_overrides=req.role_overrides, auto_replan=req.auto_replan,
        )
        return {"run": run}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except KeyError:
        raise HTTPException(status_code=404, detail="Run not found")


class VerificationApproval(BaseModel):
    request_id: str
    step_id: str
    command: str
    sha: str


@app.post("/api/runs/{run_id}/verify")
async def approve_verification(run_id: str, req: VerificationApproval):
    try:
        await engine.approve_verification(run_id, req.model_dump())
        return {"ok": True}
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except KeyError:
        raise HTTPException(404, "Run not found")


@app.post("/api/runs/{run_id}/resume")
async def resume_run(run_id: str):
    try:
        run = await engine.resume_run(run_id, force_probe=True)
        return {"run": run}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except KeyError:
        raise HTTPException(status_code=404, detail="Run not found")


@app.post("/api/runs/{run_id}/cancel")
async def cancel_run(run_id: str):
    run = await engine.cancel_run(run_id)
    return {"run": run}


@app.get("/api/runs/{run_id}/diff")
async def get_run_diff(run_id: str):
    run = db.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    if run["simulate"]:
        sample_diff = (
            "diff --git a/src/core.py b/src/core.py\n"
            "index 11a2b3c..88f9e01 100644\n"
            "--- a/src/core.py\n"
            "+++ b/src/core.py\n"
            "@@ -12,3 +12,13 @@\n"
            " class TokenBucket:\n"
            "-    def allow(self):\n"
            "-        return True\n"
            "+    def __init__(self, rate: float, capacity: int):\n"
            "+        self._lock = threading.Lock()\n"
            "+        self.rate = rate\n"
            "+        self.capacity = capacity\n"
            "+        self.tokens = float(capacity)\n"
            "+    def allow(self) -> bool:\n"
            "+        with self._lock:\n"
            "+            self._refill()\n"
            "+            if self.tokens >= 1.0:\n"
            "+                self.tokens -= 1.0\n"
            "+                return True\n"
            "+            return False\n"
        )
        return {
            "stat": " src/core.py | 14 ++++++++++++--\n 1 file changed, 12 insertions(+), 2 deletions(-)",
            "diff": sample_diff,
        }

    wt = run.get("worktree_path")
    base = run.get("base_sha")
    if not wt or not base:
        return {"stat": "", "diff": ""}
    try:
        await bind_peer(run["repo_path"], wt)
        approval = run.get("verification")
        stat, diff = await get_unified_diff(wt, base, approval["sha"] if approval else None)
    except (OSError, RuntimeError) as exc:
        raise HTTPException(409, str(exc)) from exc
    warnings = db.file_warnings(run_id)
    if warnings:
        stat = "\n".join(item["message"] for item in warnings) + "\n" + stat
    return {"stat": stat, "diff": diff, "warnings": warnings, "verification": approval}


@app.post("/api/runs/{run_id}/merge")
async def merge_run(run_id: str, squash: bool = False):
    run = db.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    if run.get("discussion"):
        raise HTTPException(400, "Read-only discussions cannot be merged.")
    if run["status"] != "SUCCEEDED":
        raise HTTPException(status_code=400, detail="Only SUCCEEDED runs can be merged.")
    if run["simulate"]:
        await engine.emit(run_id, "run_merged", {"branch": run["branch_name"], "simulate": True})
        return {"ok": True, "message": "Simulated merge completed."}
    try:
        ok, msg = await merge_worktree_to_main(
            run["repo_path"],
            run["branch_name"],
            run["worktree_path"],
            run.get("wip_commit_sha"),
            base_branch=run["base_branch"] or "",
            base_sha=run["base_sha"] or "HEAD",
            squash=squash,
        )
    except (OSError, RuntimeError, TypeError) as exc:
        raise HTTPException(409, str(exc)) from exc
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    await engine.emit(run_id, "run_merged", {"branch": run["branch_name"], "squash": squash})
    return {"ok": True, "message": msg}


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    protocols = ws.scope["subprotocols"]
    if not (
        allowed_headers(ws.headers, websocket=True)
        and len(protocols) == 2
        and protocols[0] == "studio"
        and valid_token(protocols[1])
    ):
        await ws.close(code=1008)
        return
    await ws_hub.connect(ws)
    try:
        await ws.send_json({"type": "hello", "runs": db.list_runs(limit=15, include_active=True)})
        while True:
            msg = await ws.receive_text()
            if msg == "ping":
                await ws.send_text("pong")
    except WebSocketDisconnect:
        await ws_hub.disconnect(ws)
    except Exception:
        await ws_hub.disconnect(ws)
