"""Admin, meetings, action items, dashboard, health, and system settings API package."""

from fastapi import APIRouter

from app.routers.admin.meeting_routes import router as meeting_router
from app.routers.admin.resource_routes import router as resource_router
from app.routers.admin.serializers import (
    ACTION_STATUS_LABELS,
    ExtendedHealthResponse,
    MEETING_STATUS_LABELS,
    PRIORITY_LABELS,
    SCENE_LABELS,
)
from app.routers.admin.system_routes import (
    reset_demo_database,
    router as system_router,
)

router = APIRouter(tags=["admin"])
router.include_router(system_router)
router.include_router(resource_router)
router.include_router(meeting_router)

__all__ = [
    "ACTION_STATUS_LABELS",
    "ExtendedHealthResponse",
    "MEETING_STATUS_LABELS",
    "PRIORITY_LABELS",
    "SCENE_LABELS",
    "reset_demo_database",
    "router",
]
