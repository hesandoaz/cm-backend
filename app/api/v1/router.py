from fastapi import APIRouter

from app.api.v1.auth import router as auth_router
from app.api.v1.projects import router as projects_router
from app.api.v1.superadmin import router as superadmin_router
from app.api.v1.worker import router as worker_router
from app.api.v1.ai import router as ai_router
from app.api.v1.dashboard import router as dashboard_router
from app.api.v1.tasks import router as tasks_router, shared_router
from app.api.v1.search import router as search_router
from app.api.v1.notifications import router as notifications_router
from app.api.v1.app_store import router as app_store_router

api_router = APIRouter()
api_router.include_router(auth_router)
api_router.include_router(projects_router)
api_router.include_router(worker_router)
api_router.include_router(superadmin_router)
api_router.include_router(ai_router)
api_router.include_router(dashboard_router)
api_router.include_router(tasks_router)
api_router.include_router(shared_router)
api_router.include_router(search_router)
api_router.include_router(notifications_router)
api_router.include_router(app_store_router)
