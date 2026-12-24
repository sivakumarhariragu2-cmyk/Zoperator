from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import List, Optional

from pydantic import BaseModel, Field

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings
from app.services.stagehand_layer import resolve_dom_product_urls
from stagehand import Stagehand, local_browser


class ProductItem(BaseModel):
    name: str
    price: Optional[str] = None
    url: Optional[str] = None


class FlipkartSearchResults(BaseModel):
    products: List[ProductItem] = Field(default_factory=list)


REPORT_PATH = Path(__file__).resolve().with_name("stagehand_flipkart_report.json")


async def run_flipkart_test() -> None:
    settings = get_settings()
    if not settings.gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is not configured in backend/.env")

    gemini_model = settings.gemini_model
    model_name = gemini_model if "/" in gemini_model else f"google/{gemini_model}"

    report: dict = {
        "url": "https://www.flipkart.com",
        "query": "OPPO A78 case",
        "model": model_name,
        "status": "failed",
        "observed_search_input": None,
        "act_result": None,
        "final_url": None,
        "valid_products_count": 0,
        "products": [],
        "error": None,
    }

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
        await page.goto("https://www.flipkart.com", wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(2.0)

        # 1. Identify actual search input using Stagehand observe
        obs = await stagehand.observe("Find the main product search input box", page=page)
        report["observed_search_input"] = obs.model_dump(mode="json") if hasattr(obs, "model_dump") else str(obs)

        # 2. Search for "OPPO A78 case" using Stagehand act, then explicitly submit via Enter
        act = await stagehand.act(
            "Type 'OPPO A78 case' into the search input box",
            page=page,
        )
        report["act_result"] = act.model_dump(mode="json") if hasattr(act, "model_dump") else str(act)
        # Explicitly press Enter / submit search
        await page.key_press("Enter")
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=15000)
        except Exception:
            pass
        await asyncio.sleep(4.0)

        report["final_url"] = await page.url()

        # Check for CAPTCHA / security challenge before extraction
        eval_res = await page.evaluate("(document.body && document.body.innerText || '').slice(0, 1500)")
        page_text_low = str(eval_res or "").lower()
        if any(sig in page_text_low for sig in ("verify you are human", "captcha", "unusual traffic", "recaptcha", "access denied")):
            report["status"] = "blocked_by_security_check"
            report["error"] = "Security/CAPTCHA challenge detected on target site; stopped without bypassing."
            return

        # 3. Extract product names, prices (if available), and product URLs
        ext = await stagehand.extract(
            "Extract the visible product listings for OPPO A78 case, including product name, price (if available), and product URL.",
            schema=FlipkartSearchResults,
            page=page,
        )
        raw_products = ext.data.products if hasattr(ext, "data") and ext.data else []
        serialized = [p.model_dump(mode="json") for p in raw_products]
        resolved_products = await resolve_dom_product_urls(
            page,
            serialized,
            report["final_url"],
            name_key="name",
        )
        valid = [
            p
            for p in resolved_products
            if (p.get("name") or "").strip()
            and (p.get("url") or "").strip().startswith("https://")
        ]
        report["products"] = resolved_products
        report["valid_products_count"] = len(valid)
        report["status"] = "passed" if len(valid) > 0 else "completed_no_valid_products"
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if stagehand is not None:
            try:
                await stagehand.close()
            except Exception:
                pass
        try:
            await browser.close()
        except Exception:
            pass
        REPORT_PATH.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    asyncio.run(run_flipkart_test())
