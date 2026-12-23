"""MeetingMind FastAPI application entrypoint with explicit router registration."""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import Connection
from sqlalchemy.exc import IntegrityError

from app.core.config import settings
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


def create_app() -> FastAPI:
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

    local_ports = local_allowed_ports(settings.backend_port)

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

    # Register all API and WebSocket routers explicitly (PyInstaller-safe).
    app.include_router(admin_router)
    app.include_router(transcription_router)
    app.include_router(knowledge_router)
    app.include_router(agent_router)
    app.state.loaded_routers = list(LOADED_ROUTERS)

    @app.get("/")
    def root() -> dict[str, object]:
        return {
            "app": settings.app_name,
            "version": settings.app_version,
            "port": settings.backend_port,
            "docs": "/docs",
            "health": "/api/health",
            "loaded_routers": app.state.loaded_routers,
        }

    return app


app = create_app()
