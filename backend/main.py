"""TORQVA backend entry point.

Serves only the TORQVA API (`/api/torqva/*`, including the read-only device WebSocket `/api/torqva/ws`). The earlier monitoring backend (unauthenticated `/api/ingest`,
`/api/motor`, device-command polling, the TCP 5001 telemetry server and its WebSocket) belonged to the retired standalone firmware and was removed.

Run: python -m uvicorn main:app --host 0.0.0.0 --port 8000 (set TORQVA_TOKENS and restrict the host firewall to the trusted LAN).
Only loopback Host names are answered unless TORQVA_ALLOWED_HOSTS lists the names or addresses other machines use (torqva/access/web_guard.py).
TORQVA_FRONTEND_DIST points at a built app elsewhere than ../frontend/dist; TORQVA_API_DOCS=1 serves /docs, /redoc and /openapi.json.
"""
import gc
import logging
import os
from contextlib import asynccontextmanager
from typing import Dict

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import RedirectResponse, FileResponse
from fastapi.staticfiles import StaticFiles

from torqva.api.routes import create_router, install_error_handlers
from torqva.api.recording_routes import create_recording_router
from torqva.api.simulation_routes import create_simulation_router
from torqva.api.warehouse_routes import create_warehouse_router
from torqva.access.auth import TokenAuth
from torqva.access.hardening import install_access_log_redaction, without_public_dev_token
from torqva.access.web_guard import HostGuard, RefusalLog, SecurityHeaders, content_security_policy
from torqva.api.request_guard import RequestGuard
from torqva.api.software_health import STATS, RequestStats
from torqva import storage_paths
from torqva.service import SimulationService
from torqva.telemetry.recording import recorder as _global_recorder

logging.basicConfig(level=logging.INFO, format="%(levelname)s:%(name)s:%(message)s")
logger = logging.getLogger("torqva.main")

try:
    _auth = TokenAuth.from_env()
except Exception as _e:                      # malformed configuration must never open the API
    logger.error(f"TORQVA_TOKENS invalid ({_e}); the TORQVA API stays disabled")
    _auth = TokenAuth([])

_auth, _dropped_public = without_public_dev_token(_auth)
if _dropped_public:
    logger.error("the published development token is not accepted by this backend (it is only honoured when the launcher reports loopback-only listeners); "
                 + ("no other token is configured, so the TORQVA API stays disabled" if not _auth.configured else "the other configured tokens are unaffected"))
install_access_log_redaction()

# The composition root is the ONLY place that names the real data directory (torqva/storage_paths.py): every engine built without an explicit path persists
# nothing. TORQVA_DATA_DIR still overrides it (review environments and tests work on a copy).
storage_paths.set_app_data_dir(storage_paths.REAL_DATA_DIR)
_torqva_service = SimulationService()


def shutdown_torqva_bridge(reason: str = "backend shutdown") -> None:
    """Close the USB serial port (if one is open) so the OS releases it when the backend stops."""
    svc = _torqva_service
    if svc is None:
        return
    try:
        svc.bridge.disconnect(reason)
        ac = getattr(svc.bridge, "autoconnect", None)
        if ac is not None:
            ac.stop()
    except Exception as e:                   # shutdown must never raise
        logger.warning(f"serial bridge shutdown: {e}")


def finalize_open_recordings() -> None:
    """Finalize (checksums, stopped_at) any recording still open when the backend stops, so it is not left incomplete."""
    try:
        from torqva.telemetry.recording import recorder
        if recorder.is_active():
            recorder.stop_session()
    except Exception as e:                   # shutdown must never raise
        logger.warning(f"recording finalize on shutdown: {e}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # No simulation model is fitted at boot: Physical mode never needs one. The first Simulation need (a start, a scenario run, or the workspace's warm
    # request, POST /api/torqva/simulation/models/warm) fits or loads them (torqva/sim_model_store.py).
    _torqva_service.diagnostics.start()      # live diagnostic monitoring: reads telemetry about once a second, never writes to the device
    _torqva_service.hardware_watch.start(_torqva_service.bridge.snapshot)    # hardware registry memory: reads the snapshot every 2 s, sends nothing
    # The modules and routes loaded so far live as long as the process. Without this, every full garbage collection walks all of them and stops every thread for
    # 60 to 80 ms (measured), a STOP request included.
    gc.collect()
    gc.freeze()
    yield
    _torqva_service.hardware_watch.stop()
    _torqva_service.diagnostics.stop()
    finalize_open_recordings()
    shutdown_torqva_bridge()
    _torqva_service.close_warehouse()        # last: it may wait for a step of the data platform, and the device must not wait for that


_api_docs = os.environ.get("TORQVA_API_DOCS") == "1"       # off by default: the pages load scripts from a CDN and describe the whole API to anyone
app = FastAPI(title="TORQVA API", description="Motor monitoring, diagnostics and intervention platform", version="3.0.0", lifespan=lifespan,
              docs_url="/docs" if _api_docs else None, redoc_url="/redoc" if _api_docs else None, openapi_url="/openapi.json" if _api_docs else None)
_dist_dir = os.path.abspath(os.environ.get("TORQVA_FRONTEND_DIST") or os.path.join(os.path.dirname(__file__), "..", "frontend", "dist"))

class _SmartGZipMiddleware(GZipMiddleware):
    """Compress responses >= minimum_size while bypassing live NDJSON streams so tokens flush immediately."""

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("path", "").endswith("/copilot/chat"):
            await self.app(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


# Innermost layer: authenticate a request that carries a body and bound its size before the framework reads it (CORS and compression wrap its answers).
app.add_middleware(RequestGuard, auth=_auth)

# Counts requests, durations and server errors for GET /api/torqva/health/software.
app.add_middleware(RequestStats, stats=STATS)

# Compress HTTP payloads > 1 KB (~80-90% wire reduction for JSON state responses).
app.add_middleware(_SmartGZipMiddleware, minimum_size=1024, compresslevel=6)

# CORS: only the listed origins (default: the local Vite dev server). The API uses bearer tokens, not cookies, so credentials are not allowed cross-origin.
# Set TORQVA_CORS_ORIGINS="https://a.example,https://b.example" to change it; a wildcard is ignored on purpose.
_cors_origins = [o.strip() for o in os.environ.get("TORQVA_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",") if o.strip() and o.strip() != "*"]
app.add_middleware(CORSMiddleware, allow_origins=_cors_origins, allow_credentials=False, allow_methods=["GET", "POST", "PUT"], allow_headers=["Authorization", "Content-Type"])

# Added last, so outermost: every answer gets the browser headers, an unknown Host name is refused before anything else looks at the request, and refusals of
# every inner layer and router are noted in one place.
app.add_middleware(RefusalLog)
app.add_middleware(HostGuard)
app.add_middleware(SecurityHeaders, csp=content_security_policy(os.path.join(_dist_dir, "index.html")))

app.include_router(create_recording_router(_torqva_service, _global_recorder, _auth))
app.include_router(create_simulation_router(_torqva_service, _auth))
app.include_router(create_warehouse_router(_torqva_service, _auth))
app.include_router(create_router(_torqva_service, _auth))
try:                                    # Edge Neural AI is an optional, read-only extension: a failure here must never stop the rest of the application
    from torqva.api.edge_ai_routes import create_edge_ai_router
    _edge_router = create_edge_ai_router(_torqva_service, _auth)
    app.include_router(_edge_router)
    _torqva_service.edge_ai = _edge_router.edge_service
except Exception as _edge_err:
    logger.error(f"Edge AI API disabled ({type(_edge_err).__name__}: {_edge_err}); every other API is unaffected")
install_error_handlers(app)


@app.get("/api/health")
def health() -> Dict[str, str]:
    """Liveness only (no data, no device state)."""
    return {"status": "ok"}


@app.get("/")
def root():
    index_file = os.path.join(_dist_dir, "index.html")
    if os.path.isfile(index_file):
        return FileResponse(index_file)
    return RedirectResponse(os.environ.get("TORQVA_FRONTEND_PUBLIC_URL", "http://localhost:5173/"))

@app.get("/favicon.svg", include_in_schema=False)
def favicon():
    ico = os.path.join(_dist_dir, "favicon.svg")
    if os.path.isfile(ico):
        return FileResponse(ico, media_type="image/svg+xml")
    from fastapi import Response
    return Response(status_code=204)

if os.path.isdir(os.path.join(_dist_dir, "assets")):
    app.mount("/assets", StaticFiles(directory=os.path.join(_dist_dir, "assets")), name="assets")
