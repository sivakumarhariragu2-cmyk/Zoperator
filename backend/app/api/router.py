from fastapi import APIRouter

from app.api.routes import (
    auth,
    cross_website,
    documents,
    extension,
    generated_files,
    gmail,
    health,
    sessions,
    tasks,
    voice,
    workflows,
)

api_router = APIRouter(prefix="/api")
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(tasks.router)
api_router.include_router(workflows.router)
api_router.include_router(sessions.router)
api_router.include_router(gmail.router)
api_router.include_router(documents.router)
api_router.include_router(generated_files.router)
api_router.include_router(cross_website.router)
api_router.include_router(extension.router)
api_router.include_router(voice.router)
