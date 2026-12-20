from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import secrets
from pathlib import Path
from typing import Any, Literal

import yaml
from fastapi import (
    FastAPI,
    Header,
    HTTPException,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import verify_env

from . import corrections
from .acceptance import (
    MISSION_LIMIT,
    BoundRequest,
    Evidence,
    Requirements,
    ReviewRequest,
)
from .adaptive import RevisionAction, Scenario
from .config import (
    DEFAULT_ANTIGRAVITY_MODELS,
    MODEL_EFFORT_CATALOG,
    OPENAI_ALLOWED_MODELS,
    OrchestratorConfig,
    get_config_path,
    get_project_root,
    load_config,
    parse_agy_models_output,
    remember_models,
    restore_models,
    save_config,
)
from .db import StateDB
from .engine import OrchestratorEngine
from .proc import capture
from .quota import QuotaMonitor
from .worktree import get_unified_diff, merge_worktree_to_main


class WebSocketHub:
    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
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


config_lock = asyncio.Lock()
cfg: OrchestratorConfig = load_config()
# Runtime host overrides are separate from the immutable on-disk settings.
disk_settings = cfg.model_dump(include={"server", "providers", "version"})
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


@contextlib.asynccontextmanager
async def lifespan(_app: FastAPI):
    global startup_preflight, boot_recovery, discovered_provider_models
    startup_preflight, discovered_provider_models = await asyncio.gather(
        verify_env.run_preflight_checks(probe_quota=False),
        discover_provider_models(),
    )
    boot_recovery = await engine.recover_on_boot()
    engine.start_background_loops()
    try:
        yield
    finally:
        await engine.shutdown()
        db.close()


app = FastAPI(title="Orchestrator Studio (Local Cross-Subscription)", lifespan=lifespan)
app.mount(
    "/assets",
    StaticFiles(directory=Path(__file__).resolve().parents[1] / "ui" / "assets"),
    name="assets",
)


def authorized(connection):
    if connection.client and connection.client.host in ("127.0.0.1", "::1"):
        return True
    password = getattr(connection.app.state, "remote_password", None)
    if not password:
        return False
    expected = b"Basic " + base64.b64encode(f"studio:{password}".encode())
    return secrets.compare_digest(connection.headers.get("authorization", "").encode(), expected)


def allowed_headers(connection, *, websocket=False):
    headers = connection.headers
    hosts = headers.getlist("host")
    origins = headers.getlist("origin")
    if len(hosts) != 1:
        return False
    # Accept a literal interface address only when it matches the actual socket.
    server = connection.scope.get("server")
    if cfg.server.host == "0.0.0.0" and server and hosts[0] == f"{server[0]}:{server[1]}":
        return (not origins and not websocket) or origins == [f"http://{hosts[0]}"]
    if hosts[0].lower() not in cfg.server.allowed_hosts:
        return False
    if not origins:
        return not websocket
    return len(origins) == 1 and origins[0].lower() in cfg.server.allowed_origins


@app.middleware("http")
async def validate_host_and_origin(request: Request, call_next):
    if not allowed_headers(request):
        return JSONResponse(status_code=403, content={"detail": "Disallowed Host or Origin"})
    if not authorized(request):
        return JSONResponse(
            status_code=401,
            content={"detail": "Sign in to Studio"},
            headers={"WWW-Authenticate": 'Basic realm="Orchestrator Studio"'},
        )
    response = await call_next(request)
    # Revalidate local dashboard assets after upgrades, retaining ETag-based 304s.
    if request.url.path == "/" or request.url.path.startswith("/assets/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


class LaunchRunRequest(BaseModel):
    profile: str | None = None
    repo_path: str = "."
    goal: str = Field(max_length=MISSION_LIMIT, pattern=r"^[^\x00]+$")
    simulate: bool = False
    require_approval: bool | None = None
    simulate_quota_pause: bool = False
    scenario: Scenario = "standard"


LaunchRunRequest.model_rebuild(_types_namespace=globals())


class ApproveRunRequest(BaseModel):
    effort_overrides: dict[str, str] = {}
    approved_commands: list[str] = []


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


def config_revision(raw: bytes) -> str:
    return '"' + hashlib.sha256(raw).hexdigest() + '"'


def config_payload(raw: bytes):
    return {
        "config": cfg.model_dump(mode="json"),
        "yaml": raw.decode(),
        "revision": config_revision(raw),
        "missing_reviewers": cfg.missing_reviewers(),
        "mission_limit": MISSION_LIMIT,
    }


def check_fixed_settings(candidate):
    if (candidate.server, candidate.providers, candidate.version) != (
        cfg.server,
        cfg.providers,
        cfg.version,
    ):
        raise HTTPException(
            403, "Server and provider settings are read-only. Restart after manual changes."
        )


@app.get("/api/config")
async def get_config():
    global cfg
    async with config_lock:
        try:
            raw = get_config_path().read_bytes()
            disk = OrchestratorConfig.model_validate(yaml.safe_load(raw), context={"repair": True})
        except (OSError, ValueError, yaml.YAMLError) as exc:
            raise HTTPException(
                409, "Check orchestrator.yaml for invalid or missing settings."
            ) from exc
        if disk.model_dump(include=set(disk_settings)) != disk_settings:
            raise HTTPException(409, "Server or provider settings changed on disk. Restart Studio.")
        disk.server = cfg.server
        if disk != cfg:
            cfg = disk
            engine.reload_config(cfg)
        return {
            **config_payload(raw),
            "model_catalog": MODEL_EFFORT_CATALOG,
            "provider_models": discovered_provider_models,
        }


@app.put("/api/config")
async def update_config(new_cfg: OrchestratorConfig, if_match: str | None = Header(default=None)):
    global cfg
    async with config_lock:
        check_fixed_settings(new_cfg)
        if not if_match:
            raise HTTPException(428, "Load settings first and supply the revision in If-Match.")
        try:
            current = get_config_path().read_bytes()
        except OSError as exc:
            raise HTTPException(409, "Configuration unavailable. Check orchestrator.yaml.") from exc
        if if_match != config_revision(current):
            raise HTTPException(412, "Settings changed. Review your draft and reload before saving.")
        persisted = new_cfg.model_dump()
        persisted.update(disk_settings)
        yaml_text = save_config(OrchestratorConfig.model_validate(persisted))
        cfg = new_cfg
        engine.reload_config(cfg)
        payload = config_payload(yaml_text.encode())
        await ws_hub.broadcast({"type": "config_updated", **payload})
        return payload


@app.get("/api/quota")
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
    return {"runs": db.list_runs(limit=30)}


@app.post("/api/runs")
async def create_run(req: LaunchRunRequest):
    if (req.profile or cfg.default_profile) in cfg.missing_reviewers():
        raise HTTPException(
            409, "Edit profile and assign an enabled independent reviewer before launch."
        )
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
            scenario=req.scenario,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"run": run}


@app.get("/api/runs/{run_id}/adaptive")
async def get_revisions(run_id: str):
    try:
        return engine.workflow.details(run_id)
    except KeyError as exc:
        raise HTTPException(404, "Run not found") from exc


@app.post("/api/runs/{run_id}/adaptive")
async def revision_action(run_id: str, req: RevisionAction):
    try:
        return {
            "run": await engine.workflow.act(
                run_id, req.action, req.version, req.binding, req.approved_commands
            )
        }
    except KeyError as exc:
        raise HTTPException(404, "Run not found") from exc
    except (ValueError, OSError, RuntimeError, TimeoutError) as exc:
        raise HTTPException(409, str(exc)) from exc


async def _acceptance_action(run_id, payload):
    try:
        return {"run": await engine.acceptance.submit(run_id, payload)}
    except KeyError as exc:
        raise HTTPException(404, "Run not found") from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/runs/{run_id}/corrections")
async def start_correction(run_id: str, payload: corrections.CorrectionRequest):
    try:
        return {"run": await corrections.start(engine, run_id, payload)}
    except KeyError as exc:
        raise HTTPException(404, "Run not found") from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/runs/{run_id}/evidence")
async def record_evidence(run_id: str, payload: Evidence):
    return await _acceptance_action(run_id, payload)


@app.post("/api/runs/{run_id}/requirements")
async def apply_requirements(run_id: str, payload: Requirements):
    return await _acceptance_action(run_id, payload)


@app.post("/api/runs/{run_id}/reviews")
async def request_review(run_id: str, payload: ReviewRequest):
    return await _acceptance_action(run_id, payload)


@app.get("/api/runs/{run_id}")
async def get_run(run_id: str):
    try:
        run = await engine.acceptance.inspect(run_id)
    except KeyError as exc:
        raise HTTPException(404, "Run not found") from exc
    events = db.list_events(run_id, limit=300)
    return {"run": run, "events": events}


@app.get("/api/runs/{run_id}/events")
async def get_run_events(run_id: str):
    """Fetch the entire saved stream only when explicitly requested."""
    if not db.get_run(run_id):
        raise HTTPException(status_code=404, detail="Run not found")
    return {"events": db.list_events(run_id, limit=-1)}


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
    return {"run": await engine.acceptance.inspect(run_id)}


@app.delete("/api/runs/{run_id}")
async def delete_run(run_id: str):
    if not db.get_run(run_id):
        raise HTTPException(404, "Run not found")
    async with engine.acceptance.lock(run_id):
        if not db.delete_history(run_id):
            raise HTTPException(409, "Active runs, lineage and acceptance history cannot be deleted.")
    await ws_hub.broadcast({"type": "run_deleted", "run_id": run_id})
    return {"ok": True}


@app.post("/api/runs/{run_id}/approve")
async def approve_run(run_id: str, req: ApproveRunRequest):
    try:
        run = await engine.approve_run(
            run_id, effort_overrides=req.effort_overrides, approved_commands=req.approved_commands
        )
        return {"run": run}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except KeyError:
        raise HTTPException(status_code=404, detail="Run not found")


@app.post("/api/runs/{run_id}/resume")
async def resume_run(run_id: str):
    try:
        run = await engine.resume_run(run_id, force_probe=True)
        if run["status"] == "SUCCEEDED":
            run = await engine.acceptance.inspect(run_id)
        return {"run": run}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except KeyError:
        raise HTTPException(status_code=404, detail="Run not found")


@app.post("/api/runs/{run_id}/cancel")
async def cancel_run(run_id: str):
    run = await engine.cancel_run(run_id)
    if run.get("status") == "SUCCEEDED":
        run = await engine.acceptance.inspect(run_id)
    return {"run": run}


@app.get("/api/runs/{run_id}/diff")
async def get_run_diff(run_id: str, scope: Literal["cumulative", "correction"] = "cumulative"):
    run = db.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    if scope == "correction" and not run["lineage"]:
        raise HTTPException(409, "Correction-only diff requires a corrective implementation")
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
    base = run["lineage"]["start_sha"] if scope == "correction" else run.get("base_sha")
    if not wt or not base:
        return {"stat": "", "diff": ""}
    stat, diff = await get_unified_diff(wt, base)
    warnings = db.file_warnings(run_id)
    if warnings:
        stat = "\n".join(item["message"] for item in warnings) + "\n" + stat
    return {"stat": stat, "diff": diff, "warnings": warnings}


@app.post("/api/runs/{run_id}/merge")
async def merge_run(run_id: str, expected: BoundRequest | None = None, squash: bool = False):
    async with engine.acceptance.lock(run_id):
        try:
            run = await engine.acceptance.inspect(run_id)
            if not run["summary"]["merge_allowed"]:
                raise HTTPException(409, ". ".join(run["summary"]["merge_blockers"]))
            if (expected or run["revision"] or run["lineage"]) and (
                not expected
                or expected.revision != run["revision"]
                or expected.checkpoint != run["wip_commit_sha"]
            ):
                raise HTTPException(409, "Refresh the checkpoint and acceptance history before merging")

            async def recheck_correction():
                current = await engine.acceptance.inspect(run_id)
                if (
                    not current["summary"]["merge_allowed"]
                    or current["identity"] != run["identity"]
                    or current["revision"] != run["revision"]
                    or current["lineage"] != run["lineage"]
                ):
                    raise HTTPException(
                        409,
                        "Corrective lineage or destination changed. Recheck the original branch and checkpoint.",
                    )

            ok, msg = await merge_worktree_to_main(
                run["repo_path"],
                run["branch_name"],
                run["worktree_path"],
                run["wip_commit_sha"],
                identity=run["identity"],
                base_branch=run["base_branch"] or "",
                squash=squash,
                **({"revalidate": recheck_correction} if run["lineage"] else {}),
            )
        except KeyError as exc:
            raise HTTPException(404, "Run not found") from exc
        except (OSError, RuntimeError, ValueError, TimeoutError) as exc:
            raise HTTPException(409, "Cannot validate or merge the checkpoint") from exc
        if not ok:
            raise HTTPException(status_code=409, detail=msg)
        await engine.emit(
            run_id,
            "run_merged",
            {
                "branch": run["branch_name"],
                "checkpoint": run["wip_commit_sha"],
                "squash": squash,
                "revision": run["revision"],
            },
        )
        await engine.broadcast_run_state(run_id)
        return {"ok": True, "message": msg}


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    if not allowed_headers(ws, websocket=True) or not authorized(ws):
        await ws.close(code=1008)
        return
    await ws_hub.connect(ws)
    try:
        await ws.send_json({"type": "hello", "runs": db.list_runs(limit=15)})
        while True:
            msg = await ws.receive_text()
            if msg == "ping":
                await ws.send_text("pong")
    except WebSocketDisconnect:
        await ws_hub.disconnect(ws)
    except Exception:
        await ws_hub.disconnect(ws)
