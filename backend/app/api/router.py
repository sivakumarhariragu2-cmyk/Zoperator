from fastapi import APIRouter

from app.api.routes import (
    cross_website,
    documents,
    gmail,
    health,
    sessions,
    tasks,
    workflows,
)

api_router = APIRouter(prefix="/api")
api_router.include_router(health.router)
api_router.include_router(tasks.router)
api_router.include_router(workflows.router)
api_router.include_router(sessions.router)
api_router.include_router(gmail.router)
api_router.include_router(documents.router)
api_router.include_router(cross_website.router)
