from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from pydantic import BaseModel

# Ensure `app` package is importable when run directly as a standalone script
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings
from stagehand import Stagehand, local_browser


class ExamplePageInfo(BaseModel):
    page_title: str
    main_heading: str


async def run_smoke_test() -> None:
    settings = get_settings()
    if not settings.gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is not configured in backend/.env")

    gemini_model = settings.gemini_model
    model_name = gemini_model if "/" in gemini_model else f"google/{gemini_model}"

    browser = await local_browser.launch(headless=True)
    stagehand = None
    try:
        stagehand = await Stagehand.create(
            browser=browser,
            model=model_name,
            model_api_key=settings.gemini_api_key,
        )
        pages = await browser.context.pages()
        page = pages[0] if pages else await browser.context.new_page()
        await page.goto("https://example.com", wait_until="domcontentloaded")

        result = await stagehand.extract(
            "Extract the page title and the main heading.",
            schema=ExamplePageInfo,
            page=page,
        )
        current_url = await page.url()
        print(
            json.dumps(
                {
                    "status": "passed",
                    "url": current_url,
                    "model": model_name,
                    "extracted": result.data.model_dump() if hasattr(result, "data") else str(result),
                },
                indent=2,
            )
        )
    finally:
        if stagehand is not None:
            await stagehand.close()
        await browser.close()


if __name__ == "__main__":
    asyncio.run(run_smoke_test())
