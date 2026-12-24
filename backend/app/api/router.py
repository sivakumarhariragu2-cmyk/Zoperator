from fastapi import APIRouter

from app.api.routes import gmail, health, sessions, tasks, workflows

api_router = APIRouter(prefix="/api")
api_router.include_router(health.router)
api_router.include_router(tasks.router)
api_router.include_router(workflows.router)
api_router.include_router(sessions.router)
api_router.include_router(gmail.router)
