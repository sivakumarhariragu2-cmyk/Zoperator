from contextlib import asynccontextmanager
import logging
import sys

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.router import api_router
from app.core.config import get_settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging
from app.db.migrations import run_startup_migrations
from app.services.browser_engine import get_browser_engine
from app.services.excel_engine import get_excel_engine

settings = get_settings()
configure_logging(settings.log_level)
logger = logging.getLogger("zoperator.main")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    logger.info(
        "Starting %s v%s (%s) | python=%s | executable=%s",
        settings.app_name,
        settings.app_version,
        settings.environment,
        sys.version.split()[0],
        sys.executable,
    )
    logger.debug("Backend sys.path: %s", sys.path)
    run_startup_migrations()
    get_browser_engine().log_startup_browser_status()
    yield
    await get_browser_engine().close_all()
    get_excel_engine().shutdown()
    logger.info("Shutting down %s", settings.app_name)


def create_app() -> FastAPI:
    """Create and configure the FastAPI application instance."""
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        debug=settings.debug,
        lifespan=lifespan,
    )

    required_prod_origins = [
        "https://zoperator.vercel.app",
        "https://zoperator-an7re09wt-hariharans-projects-e1441220.vercel.app",
        "https://zoperator-6h19i5ob9-hariharans-projects-e1441220.vercel.app",
    ]
    allowed_origins = list(
        dict.fromkeys(
            [o for o in [*settings.cors_origins, *required_prod_origins] if o and o != "*"]
        )
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_origin_regex=r"^(?:https://zoperator(?:-[a-z0-9-]+)?-hariharans-projects-e1441220\.vercel\.app|chrome-extension://[a-z]{32})$",
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Content-Type",
            "Authorization",
            "Accept",
            "Origin",
            "X-Requested-With",
            "X-Extension-Token",
        ],
    )

    register_exception_handlers(app)
    app.include_router(api_router)
    return app


app = create_app()
