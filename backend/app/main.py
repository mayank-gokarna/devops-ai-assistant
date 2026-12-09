"""FastAPI application entry point: ``uvicorn app.main:app``."""

from __future__ import annotations

import secrets
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import structlog
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select

from . import __version__
from .api import admin, auth, chat, explore, integrations
from .config import get_settings
from .db import SessionLocal, User, init_db
from .integrations.base import IntegrationError
from .logging_config import configure_logging, get_logger
from .mcp_server import MCPHttpApp
from .security.auth import Role, hash_password

settings = get_settings()
configure_logging(settings.log_level, settings.log_json)
log = get_logger("app")


def bootstrap_admin() -> None:
    with SessionLocal() as db:
        if db.scalar(select(User).limit(1)):
            return
        password = settings.bootstrap_admin_password or secrets.token_urlsafe(14)
        db.add(User(username=settings.bootstrap_admin_username, password_hash=hash_password(password),
                    role=Role.admin.value))
        db.commit()
        if settings.bootstrap_admin_password:
            log.warning("bootstrap.admin_created", username=settings.bootstrap_admin_username)
        else:
            # Printed once so the operator can log in; change it after first login.
            print(f"\n*** Initial admin user '{settings.bootstrap_admin_username}' created. "
                  f"Password: {password}  (change it after first login) ***\n", flush=True)


mcp_http = MCPHttpApp()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    bootstrap_admin()
    log.info("app.started", version=__version__, env=settings.environment,
             write_actions=settings.allow_write_actions)
    async with mcp_http.run():  # the MCP endpoint's session manager lives as long as the app
        yield


app = FastAPI(title=settings.app_name, version=__version__, lifespan=lifespan,
              docs_url="/api/docs", openapi_url="/api/openapi.json")

app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_credentials=False,
                   allow_methods=["*"], allow_headers=["*"])


@app.middleware("http")
async def request_context(request: Request, call_next):
    rid = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:16]
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(request_id=rid)
    start = time.perf_counter()
    response = await call_next(request)
    response.headers["X-Request-ID"] = rid
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    if request.url.path.startswith("/api") and request.url.path != "/api/health":
        log.info("http.request", method=request.method, path=request.url.path, status=response.status_code,
                 duration_ms=round((time.perf_counter() - start) * 1000, 1))
    return response


@app.exception_handler(IntegrationError)
async def integration_error_handler(_request: Request, exc: IntegrationError):
    status = 404 if exc.status_code == 404 else 502
    return JSONResponse({"detail": str(exc)}, status_code=status)


@app.get("/api/health")
def health():
    return {"status": "ok", "version": __version__}


for r in (auth.router, integrations.router, explore.router, chat.router, admin.router):
    app.include_router(r)

# MCP endpoint (Streamable HTTP) for external AI clients; same JWT as the API. See app/mcp_server.py.
app.mount("/mcp", mcp_http)

# Serve the built React app (single-container deployment).
static_dir: Path | None = settings.static_dir
if static_dir and static_dir.exists():
    app.mount("/assets", StaticFiles(directory=static_dir / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str):
        if full_path.startswith("api/"):
            return JSONResponse({"detail": "Not found"}, status_code=404)
        candidate = (static_dir / full_path).resolve()
        if full_path and candidate.is_file() and candidate.is_relative_to(static_dir.resolve()):
            return FileResponse(candidate)
        # index.html must always be revalidated so a new UI build is picked up immediately
        # (the hashed files under /assets can be cached forever).
        return FileResponse(static_dir / "index.html", headers={"Cache-Control": "no-cache"})
