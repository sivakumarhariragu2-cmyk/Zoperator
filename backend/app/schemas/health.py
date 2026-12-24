from pydantic import BaseModel


class HealthResponse(BaseModel):
    """Response schema for GET /api/health."""

    status: str
    version: str
    environment: str
    database: str
    active_workers: int
    browser_pool_available: int
