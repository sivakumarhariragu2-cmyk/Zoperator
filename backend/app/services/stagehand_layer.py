from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin

from pydantic import BaseModel, Field

from app.core.config import get_settings

logger = logging.getLogger("zoperator.stagehand")

try:
    from stagehand import Stagehand, local_browser

    _STAGEHAND_AVAILABLE = True
except Exception:  # pragma: no cover
    Stagehand = None  # type: ignore[assignment]
    local_browser = None  # type: ignore[assignment]
    _STAGEHAND_AVAILABLE = False


class _GenericExtractedItem(BaseModel):
    title: str
    price: Optional[str] = None
    url: Optional[str] = None
    description: Optional[str] = None


class _GenericExtractionList(BaseModel):
    items: List[_GenericExtractedItem] = Field(default_factory=list)


def _norm_text(val: Optional[str]) -> str:
    return re.sub(r"\s+", " ", (val or "").strip()).lower()


async def resolve_dom_product_urls(
    page: Any,
    items: List[Dict[str, Any]],
    base_url: str,
    name_key: str = "title",
) -> List[Dict[str, Any]]:
    """
    Resolve internal Stagehand node IDs (e.g. '6458') or missing URLs to real absolute
    HTTPS product URLs from live DOM anchor hrefs, preserving name-price-URL pairing.
    Never fabricates or guesses URLs.
    """
    if not items:
        return items

    eval_res = await page.evaluate(
        """(() => {
            const anchors = Array.from(document.querySelectorAll('a[href]'));
            return anchors.map(a => {
                const href = a.getAttribute('href') || '';
                if (!href || href.startsWith('#') || href.startsWith('javascript:')) return null;
                let container = a.closest('[data-id], [data-tkid], li, article, div');
                for (let step = 0; step < 3 && container && (container.innerText || '').length < 25; step++) {
                    if (container.parentElement) container = container.parentElement;
                }
                return {
                    href,
                    anchorText: (a.innerText || a.getAttribute('title') || a.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim(),
                    cardText: (container ? container.innerText : '').replace(/\\s+/g, ' ').trim().slice(0, 400),
                };
            }).filter(Boolean);
        })()"""
    )
    anchors: List[Dict[str, str]] = eval_res if isinstance(eval_res, list) else []

    resolved: List[Dict[str, Any]] = []
    for item in items:
        row = dict(item)
        raw_url = str(row.get("url") or "").strip()
        if raw_url.startswith(("http://", "https://")):
            resolved.append(row)
            continue

        item_name = _norm_text(row.get(name_key) or row.get("name"))
        item_price = _norm_text(row.get("price"))
        matched_href: Optional[str] = None

        if item_name:
            name_tokens = [t for t in re.split(r"[^a-z0-9]+", item_name) if len(t) >= 3]
            best_score = 0
            for anc in anchors:
                href = anc.get("href") or ""
                if "/search?" in href:
                    continue
                a_txt = _norm_text(anc.get("anchorText"))
                c_txt = _norm_text(anc.get("cardText"))
                hay = f"{a_txt} {c_txt}"
                score = 0
                if item_name in a_txt:
                    score += 10
                elif item_name in c_txt:
                    score += 6
                else:
                    tok_hits = sum(1 for t in name_tokens if t in hay)
                    if name_tokens and tok_hits >= max(2, len(name_tokens) // 2):
                        score += tok_hits
                if score > 0 and item_price and item_price in c_txt:
                    score += 4
                if score > best_score:
                    best_score = score
                    matched_href = href

        if matched_href:
            abs_url = urljoin(base_url, matched_href)
            row["url"] = abs_url if abs_url.startswith(("http://", "https://")) else None
        else:
            row["url"] = None

        resolved.append(row)

    return resolved


class StagehandAssistant:
    """
    Intelligent browser interaction/extraction fallback powered by Stagehand 4.5.0.
    Reuses existing Gemini configuration and shares the active Playwright Chrome CDP
    session when available.
    """

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled

    def is_available(self) -> bool:
        if not self.enabled or not _STAGEHAND_AVAILABLE:
            return False
        settings = get_settings()
        return bool(settings.gemini_api_key)

    @staticmethod
    def _resolve_model() -> tuple[str, str]:
        settings = get_settings()
        if not settings.gemini_api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured.")
        model = settings.gemini_model
        model_name = model if "/" in model else f"google/{model}"
        return model_name, settings.gemini_api_key

    @staticmethod
    async def _acquire_browser(cdp_url: Optional[str], headless: bool) -> tuple[Any, bool]:
        if cdp_url:
            try:
                browser = await local_browser.connect(cdp_url=cdp_url)
                return browser, True
            except Exception as exc:
                logger.warning("CDP connect to %s failed (%s); launching isolated local Chrome", cdp_url, exc)
        browser = await local_browser.launch(headless=headless)
        return browser, False

    @staticmethod
    async def _pick_or_open_page(browser: Any, url: str, connected_via_cdp: bool) -> Any:
        pages = await browser.context.pages()
        if connected_via_cdp and pages:
            for p in pages:
                try:
                    cur = (await p.url()).rstrip("/")
                    if cur == url.rstrip("/"):
                        return p
                except Exception:
                    continue
            return pages[0]
        page = pages[0] if pages else await browser.context.new_page()
        await page.goto(url, wait_until="domcontentloaded", timeout=20000)
        await asyncio.sleep(1.5)
        return page

    async def discover_selector(
        self,
        url: str,
        target_description: str,
        action_type: str = "click",
        headless: bool = True,
        cdp_url: Optional[str] = None,
    ) -> Optional[str]:
        """Use Stagehand observe() on an HTTP(S) page to discover a selector when Playwright locators fail."""
        if not self.is_available() or not url.lower().startswith(("http://", "https://")):
            return None

        model_name, api_key = self._resolve_model()
        browser, via_cdp = await self._acquire_browser(cdp_url, headless)
        sh = None
        try:
            sh = await Stagehand.create(browser=browser, model=model_name, model_api_key=api_key)
            page = await self._pick_or_open_page(browser, url, via_cdp)
            instruction = f"Find the element to {action_type}: {target_description}"
            obs = await sh.observe(instruction, page=page)
            items = getattr(obs, "data", None) or []
            if items and getattr(items[0], "selector", None):
                sel = str(items[0].selector).strip()
                logger.info("Stagehand discovered selector for '%s': %s", target_description, sel)
                return sel
            return None
        except Exception as exc:
            logger.warning("Stagehand observe fallback failed: %s", exc)
            return None
        finally:
            if sh is not None:
                try:
                    await sh.close()
                except Exception:
                    pass
            try:
                if via_cdp:
                    await browser.disconnect()
                else:
                    await browser.close()
            except Exception:
                pass

    async def intelligent_extract(
        self,
        url: str,
        instruction: str,
        headless: bool = True,
        cdp_url: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Use Stagehand extract() + DOM URL resolution when DOM extraction finds no items."""
        if not self.is_available() or not url.lower().startswith(("http://", "https://")):
            return []

        model_name, api_key = self._resolve_model()
        browser, via_cdp = await self._acquire_browser(cdp_url, headless)
        sh = None
        try:
            sh = await Stagehand.create(browser=browser, model=model_name, model_api_key=api_key)
            page = await self._pick_or_open_page(browser, url, via_cdp)

            eval_res = await page.evaluate("(document.body && document.body.innerText || '').slice(0, 1200)")
            body_low = str(eval_res or "").lower()
            if any(sig in body_low for sig in ("verify you are human", "captcha", "unusual traffic", "recaptcha")):
                logger.warning("Stagehand extract aborted: security/CAPTCHA gate detected on %s", url)
                return []

            ext = await sh.extract(instruction, schema=_GenericExtractionList, page=page)
            items = ext.data.items if hasattr(ext, "data") and ext.data else []
            raw_list = [item.model_dump(mode="json") for item in items if (item.title or "").strip()]
            cur_url = await page.url()
            return await resolve_dom_product_urls(page, raw_list, cur_url, name_key="title")
        except Exception as exc:
            logger.warning("Stagehand extract fallback failed: %s", exc)
            return []
        finally:
            if sh is not None:
                try:
                    await sh.close()
                except Exception:
                    pass
            try:
                if via_cdp:
                    await browser.disconnect()
                else:
                    await browser.close()
            except Exception:
                pass
