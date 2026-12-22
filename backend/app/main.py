"""MeetingMind FastAPI application entrypoint with explicit router registration and single-origin SPA serving."""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import Connection
from sqlalchemy.exc import IntegrityError

from app.core.config import get_frontend_dist_dir, settings
from app.core.database import SessionLocal, init_db
from app.core.web_origin import (
    is_browser_write_allowed,
    local_allowed_ports,
    local_origin_regex,
)
from app.routers.admin import router as admin_router
from app.routers.agent import router as agent_router
from app.routers.knowledge import router as knowledge_router
from app.routers.transcription import router as transcription_router
from app.seed.seed_data import seed_demo_data
from app.services.agent_service import MeetingWriteConflict

logger = logging.getLogger("meetingmind")

LOADED_ROUTERS: tuple[str, ...] = ("admin", "transcription", "knowledge", "agent")


def _seed_new_database(conn: Connection) -> None:
    with SessionLocal(bind=conn) as db:
        seed_demo_data(db, commit=False)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Create a fresh demo workspace once, leaving existing user data alone."""
    skip_seed = os.getenv("MEETINGMIND_SKIP_SEED", "").strip().lower() in {"1", "true", "yes", "on"}
    init_db(on_create=None if skip_seed else _seed_new_database)
    yield


def _mount_frontend_spa(app: FastAPI, dist_root: Path) -> None:
    """Serve pre-built Vite/React frontend assets and SPA fallback with strict traversal guards."""
    index_html = dist_root / "index.html"
    assets_dir = dist_root / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="frontend_assets")

    @app.get("/", include_in_schema=False)
    def serve_spa_root() -> FileResponse:
        return FileResponse(index_html, headers={"Cache-Control": "no-cache"})

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa_fallback(full_path: str) -> FileResponse:
        cleaned = (full_path or "").lstrip("/")

        # Unmatched API/WebSocket paths must return JSON 404, never silently return index.html.
        if (
            cleaned == "api"
            or cleaned.startswith("api/")
            or cleaned == "ws"
            or cleaned.startswith("ws/")
        ):
            raise HTTPException(status_code=404, detail="API endpoint not found")

        # Strict path traversal guard before touching the filesystem.
        if "\x00" in cleaned or "\\" in cleaned or any(part == ".." for part in Path(cleaned).parts):
            raise HTTPException(status_code=404, detail="Not found")

        candidate = (dist_root / cleaned).resolve()
        try:
            is_inside = candidate.is_relative_to(dist_root)
        except AttributeError:  # pragma: no cover
            is_inside = str(candidate).startswith(str(dist_root))

        if not is_inside:
            raise HTTPException(status_code=404, detail="Not found")

        if cleaned and candidate.is_file():
            return FileResponse(candidate)

        return FileResponse(index_html, headers={"Cache-Control": "no-cache"})


def create_app(
    serve_frontend: bool | None = None,
    frontend_dist_dir: Path | None = None,
) -> FastAPI:
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description="多语种实时转写、混合 RAG 知识库与纪要 Agent 协同平台后端 API",
        lifespan=lifespan,
    )

    @app.exception_handler(MeetingWriteConflict)
    async def meeting_conflict(_: Request, exc: MeetingWriteConflict) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(IntegrityError)
    async def integrity_conflict(_: Request, exc: IntegrityError) -> JSONResponse:
        logger.warning("Rejected write with invalid or conflicting references: %s", type(exc).__name__)
        return JSONResponse(
            status_code=409,
            content={"detail": "数据约束冲突：请检查关联的数据是否存在、是否重复，或稍后重试。"},
        )

    local_ports = local_allowed_ports(settings.backend_port, settings.frontend_port)

    @app.middleware("http")
    async def reject_cross_site_writes(request: Request, call_next):
        if not is_browser_write_allowed(
            request.method,
            request.headers.get("origin"),
            request.headers.get("sec-fetch-site"),
            request.headers.get("host"),
            allowed_origins=settings.cors_origins,
            local_ports=local_ports,
        ):
            return JSONResponse(
                status_code=403,
                content={"detail": "已拦截来自未受信任网页来源的写请求，请在 MeetingMind 应用内操作。"},
            )
        return await call_next(request)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_origin_regex=local_origin_regex(local_ports),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Register all API and WebSocket routers explicitly (PyInstaller-safe) before any SPA fallback.
    app.include_router(admin_router)
    app.include_router(transcription_router)
    app.include_router(knowledge_router)
    app.include_router(agent_router)
    app.state.loaded_routers = list(LOADED_ROUTERS)

    should_serve_frontend = settings.serve_frontend if serve_frontend is None else bool(serve_frontend)
    dist_root = (frontend_dist_dir or get_frontend_dist_dir()).resolve()
    index_html = dist_root / "index.html"

    if should_serve_frontend and index_html.is_file():
        _mount_frontend_spa(app, dist_root)
        app.state.serving_frontend = True
    else:
        app.state.serving_frontend = False

        @app.get("/")
        def root() -> dict[str, object]:
            return {
                "app": settings.app_name,
                "version": settings.app_version,
                "port": settings.backend_port,
                "frontend_port": settings.frontend_port,
                "docs": "/docs",
                "health": "/api/health",
                "loaded_routers": app.state.loaded_routers,
            }

    return app


app = create_app()
