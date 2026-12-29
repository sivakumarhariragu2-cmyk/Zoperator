import asyncio
from dataclasses import dataclass, field
import json
import logging
from pathlib import Path
import re
import shutil
import tempfile
import time
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import urlparse

from fastapi import status
from pydantic import BaseModel

from app.core.config import Settings, get_settings
from app.core.exceptions import AppError
from app.schemas.extraction import StructuredExtractionResult

logger = logging.getLogger("zoperator.browser_use")

_ASIN_RE = re.compile(r"/dp/([A-Z0-9]{10})(?:[/?#]|$)", re.IGNORECASE)


class BrowserUseError(AppError):
    """Base error for Browser Use autonomous execution failures."""

    def __init__(
        self,
        message: str,
        status_code: int = status.HTTP_502_BAD_GATEWAY,
    ) -> None:
        super().__init__(message=message, status_code=status_code)


class BrowserUseUnavailableError(BrowserUseError):
    """Raised when browser-use is not installed, disabled, or missing LLM keys."""

    def __init__(self, message: str) -> None:
        super().__init__(
            message=message,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        )


class _AgentNavOutcome(BaseModel):
    status: Literal["READY", "LOGIN_REQUIRED", "BLOCKED", "FAILED"]
    detail: str
    dom_extract_file: Optional[str] = None


@dataclass
class BrowserUseExecutionResult:
    """Normalized execution result returned by BrowserUseEngine."""

    status: str  # completed | login_required | blocked | failed
    duration_ms: int
    steps_taken: int
    llm_calls: int
    provider: str
    model: str
    current_url: str = ""
    page_title: str = ""
    error_message: Optional[str] = None
    login_reason: Optional[str] = None
    usage: Optional[Dict[str, Any]] = None
    structured_extraction: Optional[StructuredExtractionResult] = None
    extracted_data: List[Dict[str, Any]] = field(default_factory=list)
    url_verification: Dict[str, Any] = field(default_factory=dict)
    errors: List[str] = field(default_factory=list)


_UNIVERSAL_DOM_EXTRACT_JS = r"""(() => {
  const allDomHrefs = Array.from(document.querySelectorAll('a[href]'))
    .map(a => a.href)
    .filter(h => typeof h === 'string' && h.startsWith('http'));

  const clean = (el) => (el && el.innerText ? el.innerText.replace(/\s+/g, ' ').trim() : '');

  // 1. Amazon search result cards
  const amazonCards = Array.from(document.querySelectorAll('div[data-component-type="s-search-result"][data-asin]'));
  if (amazonCards.length > 0) {
    const seenAsins = new Set();
    const seenUrls = new Set();
    const products = [];
    for (const card of amazonCards) {
      const asin = (card.getAttribute('data-asin') || '').trim();
      if (!asin || seenAsins.has(asin)) continue;
      const linkCandidates = Array.from(card.querySelectorAll('a[href*="/dp/"]'));
      const linkEl = linkCandidates.find(a => a.querySelector('h2') || a.closest('h2')) || linkCandidates[0] || card.querySelector('h2 a[href], h2 a');
      const productUrl = linkEl && linkEl.href ? String(linkEl.href).trim() : '';
      if (!productUrl || !productUrl.startsWith('http') || seenUrls.has(productUrl)) continue;

      const titleCandidates = Array.from(
        card.querySelectorAll('a[href*="/dp/"] h2 span, a[href*="/dp/"] h2, [data-cy="title-recipe"] h2 span, h2 span, h2')
      ).map(clean).filter(Boolean);
      const productName = titleCandidates.sort((a, b) => b.length - a.length)[0] || 'NOT FOUND';
      if (productName === 'NOT FOUND') continue;

      const offscreenPrice = card.querySelector('.a-price .a-offscreen');
      const wholePrice = card.querySelector('.a-price-whole');
      const symbolPrice = card.querySelector('.a-price-symbol');
      let currentPrice = clean(offscreenPrice);
      if (!currentPrice && wholePrice) {
        currentPrice = `${clean(symbolPrice) || '₹'}${clean(wholePrice)}`;
      }
      if (!currentPrice) currentPrice = 'NOT FOUND';

      const ratingEl = card.querySelector('i[data-cy="reviews-ratings-slot"] span.a-icon-alt, span.a-icon-alt');
      const rating = clean(ratingEl) || 'NOT FOUND';

      const reviewLink = card.querySelector('a[href*="#customerReviews"] span, span[aria-label*="ratings"], [data-csa-c-slot-id="alf-reviews"] span.s-underline-text, span.a-size-base.s-underline-text');
      const reviewCount = clean(reviewLink) || 'NOT FOUND';

      const cardText = (card.innerText || '');
      let availability = 'NOT FOUND';
      const availMatch = cardText.match(/\b(In stock|Only \d+ left in stock|Currently unavailable|Temporarily out of stock)\b/i);
      if (availMatch) availability = availMatch[1];

      seenAsins.add(asin);
      seenUrls.add(productUrl);
      products.push({
        asin,
        product_name: productName,
        current_price: currentPrice,
        rating,
        review_count: reviewCount,
        product_url: productUrl,
        availability,
      });
      if (products.length >= 12) break;
    }
    return JSON.stringify({
      record_type: 'product',
      page_url: window.location.href,
      page_title: document.title,
      total_cards_found: amazonCards.length,
      dom_hrefs: allDomHrefs,
      records: products,
    });
  }

  // 2. Generic product/article cards fallback
  const genericCards = Array.from(document.querySelectorAll('div[data-id], article, main li, .s-result-item'));
  const seen = new Set();
  const genericRecords = [];
  for (const el of genericCards) {
    const a = el.querySelector('a[href^="http"]');
    const url = a && a.href ? String(a.href).trim() : '';
    const titleEl = el.querySelector('h1, h2, h3, h4, [class*="title"], a');
    const title = clean(titleEl);
    if (!title || title.length < 3) continue;
    const key = url || title;
    if (seen.has(key)) continue;
    seen.add(key);
    const priceEl = el.querySelector('[class*="price"], .a-price .a-offscreen');
    genericRecords.push({
      title,
      price: clean(priceEl) || 'NOT FOUND',
      url: url || 'NOT FOUND',
      description: clean(el).slice(0, 240) || 'NOT FOUND',
    });
    if (genericRecords.length >= 10) break;
  }

  return JSON.stringify({
    record_type: 'generic',
    page_url: window.location.href,
    page_title: document.title,
    total_cards_found: genericCards.length,
    dom_hrefs: allDomHrefs,
    records: genericRecords,
  });
})()"""


class BrowserUseEngine:
    """
    Optional autonomous browser execution engine powered by open-source `browser-use`.
    Reuses existing Gemini and Groq API configuration without paid browser services,
    and performs deterministic DOM extraction + URL verification against live DOM hrefs.
    """

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()

    @staticmethod
    def _import_browser_use() -> Dict[str, Any]:
        try:
            from browser_use import Agent, Browser, ChatGoogle, ChatOpenAI  # type: ignore

            return {
                "Agent": Agent,
                "Browser": Browser,
                "ChatGoogle": ChatGoogle,
                "ChatOpenAI": ChatOpenAI,
            }
        except Exception as exc:
            raise BrowserUseUnavailableError(
                f"browser-use package is unavailable in this Python environment: {exc}"
            ) from exc

    def is_available(self) -> bool:
        if not self.settings.browser_use_enabled:
            return False
        if not (self.settings.gemini_api_key or self.settings.groq_api_key):
            return False
        try:
            self._import_browser_use()
            return True
        except BrowserUseUnavailableError:
            return False

    def _build_llm(self, bu: Dict[str, Any], prefer_provider: Optional[str] = None) -> tuple[Any, str, str]:
        gemini_key = (self.settings.gemini_api_key or "").strip()
        groq_key = (self.settings.groq_api_key or "").strip()
        gemini_model = (self.settings.gemini_model or "gemini-3.5-flash-lite").strip()
        groq_model = (self.settings.groq_model or "openai/gpt-oss-20b").strip()

        if prefer_provider == "groq" and groq_key:
            llm = bu["ChatOpenAI"](
                model=groq_model,
                api_key=groq_key,
                base_url="https://api.groq.com/api/openai/v1",
            )
            return llm, "groq", groq_model

        if gemini_key:
            llm = bu["ChatGoogle"](model=gemini_model, api_key=gemini_key)
            return llm, "gemini", gemini_model

        if groq_key:
            llm = bu["ChatOpenAI"](
                model=groq_model,
                api_key=groq_key,
                base_url="https://api.groq.com/api/openai/v1",
            )
            return llm, "groq", groq_model

        raise BrowserUseUnavailableError(
            "Neither GEMINI_API_KEY nor GROQ_API_KEY is configured for Browser Use."
        )

    @staticmethod
    def validate_and_normalize_records(
        raw_dom: Dict[str, Any],
        limit: int = 5,
    ) -> Dict[str, Any]:
        """
        Validate every extracted URL against actual DOM hrefs from the live page,
        reject duplicates and unverified URLs, and normalize missing fields to NOT FOUND.
        """
        record_type = str(raw_dom.get("record_type") or "generic")
        dom_hrefs = {str(h).strip() for h in (raw_dom.get("dom_hrefs") or []) if h}
        candidates = raw_dom.get("records") or []

        verified: List[Dict[str, Any]] = []
        rejected: List[Dict[str, str]] = []
        seen_keys: set[str] = set()

        for item in candidates:
            if not isinstance(item, dict):
                continue

            if record_type == "product":
                url = str(item.get("product_url") or "").strip()
                name = str(item.get("product_name") or "").strip() or "NOT FOUND"
                if not url or url == "NOT FOUND":
                    rejected.append({"name": name, "url": url, "reason": "missing_url"})
                    continue
                parsed = urlparse(url)
                if parsed.scheme not in ("http", "https"):
                    rejected.append({"name": name, "url": url, "reason": "invalid_scheme"})
                    continue
                if dom_hrefs and url not in dom_hrefs:
                    rejected.append({"name": name, "url": url, "reason": "url_not_in_actual_dom_hrefs"})
                    continue
                asin_match = _ASIN_RE.search(parsed.path or "")
                asin = asin_match.group(1).upper() if asin_match else str(item.get("asin") or "").strip().upper()
                dedup_key = asin or url
                if dedup_key in seen_keys or url in seen_keys:
                    rejected.append({"name": name, "url": url, "reason": "duplicate_product"})
                    continue
                seen_keys.add(dedup_key)
                seen_keys.add(url)
                verified.append(
                    {
                        "title": name,
                        "product_name": name,
                        "price": str(item.get("current_price") or "").strip() or "NOT FOUND",
                        "current_price": str(item.get("current_price") or "").strip() or "NOT FOUND",
                        "mrp": str(item.get("mrp") or "").strip() or "NOT FOUND",
                        "rating": str(item.get("rating") or "").strip() or "NOT FOUND",
                        "review_count": str(item.get("review_count") or "").strip() or "NOT FOUND",
                        "url": url,
                        "product_url": url,
                        "availability": str(item.get("availability") or "").strip() or "NOT FOUND",
                        "asin": asin or "NOT FOUND",
                        "url_verified_in_dom": True,
                    }
                )
            else:
                url = str(item.get("url") or "").strip()
                title = str(item.get("title") or "").strip() or "NOT FOUND"
                if url and url != "NOT FOUND":
                    parsed = urlparse(url)
                    if parsed.scheme not in ("http", "https"):
                        rejected.append({"name": title, "url": url, "reason": "invalid_scheme"})
                        continue
                    if dom_hrefs and url not in dom_hrefs:
                        rejected.append({"name": title, "url": url, "reason": "url_not_in_actual_dom_hrefs"})
                        continue
                rec_subtype = str(item.get("record_type") or "generic").strip()
                dedup_key = (
                    rec_subtype,
                    url if (url and url != "NOT FOUND") else title,
                    title,
                )
                if dedup_key in seen_keys:
                    rejected.append({"name": title, "url": url, "reason": "duplicate_record"})
                    continue
                seen_keys.add(dedup_key)
                extra_fields = {
                    k: v
                    for k, v in item.items()
                    if k not in ("title", "price", "url", "description", "url_verified_in_dom")
                }
                verified.append(
                    {
                        **extra_fields,
                        "title": title,
                        "price": str(item.get("price") or "").strip() or "NOT FOUND",
                        "url": url or "NOT FOUND",
                        "description": str(item.get("description") or "").strip() or "NOT FOUND",
                        "url_verified_in_dom": bool(url and url != "NOT FOUND" and (not dom_hrefs or url in dom_hrefs)),
                    }
                )

            if len(verified) >= limit:
                break

        return {
            "record_type": record_type,
            "verified_records": verified,
            "rejected_candidates": rejected,
            "total_candidates_from_dom": len(candidates),
            "total_dom_hrefs_checked": len(dom_hrefs),
            "all_urls_verified": len(verified) > 0 and all(bool(r.get("url_verified_in_dom")) for r in verified),
        }

    async def run_task(
        self,
        instruction: str,
        target_url: Optional[str] = None,
        headless: bool = True,
        max_steps: Optional[int] = None,
        cdp_url: Optional[str] = None,
        timeout_seconds: float = 180.0,
        prefer_provider: Optional[str] = None,
    ) -> BrowserUseExecutionResult:
        """
        Execute an autonomous browser task via Browser Use using local Chromium
        (or attached via shared CDP URL), with deterministic DOM extraction.
        """
        if not self.settings.browser_use_enabled:
            raise BrowserUseUnavailableError("Browser Use engine is disabled in configuration.")

        bu = self._import_browser_use()
        llm, provider_name, model_name = self._build_llm(bu, prefer_provider=prefer_provider)

        workspace_dir = Path(tempfile.mkdtemp(prefix="zop_bu_"))
        extract_js_path = workspace_dir / "extract_dom.js"
        extract_js_path.write_text(_UNIVERSAL_DOM_EXTRACT_JS, encoding="utf-8")

        browser_kwargs: Dict[str, Any] = {}
        if cdp_url:
            browser_kwargs["cdp_url"] = cdp_url
            browser_kwargs["keep_alive"] = True
            bu_browser = bu["Browser"](**browser_kwargs)
        else:
            bu_browser = bu["Browser"]("chromium", headless=headless)

        step_limit = min(max_steps or self.settings.browser_use_max_steps, 20)
        url_hint = f"Start by opening {target_url}.\n" if target_url else ""
        agent_task = (
            f"{url_hint}"
            f"User objective: {instruction.strip()}\n\n"
            "Rules:\n"
            "1. If a CAPTCHA, robot check, or HTTP 403/503 block page appears, STOP immediately and finish with status='BLOCKED'. Never bypass anti-bot protections.\n"
            "2. If a mandatory sign-in/login wall blocks progress, STOP immediately and finish with status='LOGIN_REQUIRED'. Never enter or request passwords or OTPs.\n"
            "3. Complete the requested navigation, search, or interaction cleanly.\n"
            "4. Once on the target results/content page, run in Python REPL:\n"
            "   raw = js(open('extract_dom.js', encoding='utf-8').read())\n"
            "   open('dom_extract.json', 'w', encoding='utf-8').write(raw)\n"
            "5. Finish with status='READY' and dom_extract_file='dom_extract.json'."
        )

        started = time.perf_counter()
        errors: List[str] = []
        steps_taken = 0
        usage_info: Optional[Dict[str, Any]] = None
        nav_outcome: Optional[Dict[str, Any]] = None

        try:
            agent = bu["Agent"](
                task=agent_task,
                llm=llm,
                browser=bu_browser,
                workspace=workspace_dir,
                output_model_schema=_AgentNavOutcome,
                judge=False,
            )
            history = await asyncio.wait_for(agent.run(max_steps=step_limit), timeout=timeout_seconds)

            steps_taken = (
                history.number_of_steps()
                if hasattr(history, "number_of_steps")
                else len(getattr(history, "history", []))
            )
            if hasattr(history, "errors"):
                errors = [str(e) for e in (history.errors() or []) if e]
            if hasattr(history, "usage") and history.usage is not None:
                try:
                    usage_info = (
                        history.usage.model_dump()
                        if hasattr(history.usage, "model_dump")
                        else dict(history.usage)
                    )
                except Exception:
                    usage_info = {"raw": str(history.usage)}
            if hasattr(history, "structured_output") and history.structured_output is not None:
                so = history.structured_output
                nav_outcome = so.model_dump() if hasattr(so, "model_dump") else dict(so)

            dom_extract_path = workspace_dir / "dom_extract.json"
            page_url = ""
            page_title = ""
            records: List[Dict[str, Any]] = []
            structured: Optional[StructuredExtractionResult] = None
            url_verification: Dict[str, Any] = {}

            if nav_outcome and nav_outcome.get("status") == "LOGIN_REQUIRED":
                elapsed = int((time.perf_counter() - started) * 1000)
                return BrowserUseExecutionResult(
                    status="login_required",
                    duration_ms=elapsed,
                    steps_taken=steps_taken,
                    llm_calls=steps_taken,
                    provider=provider_name,
                    model=model_name,
                    current_url=page_url,
                    page_title=page_title,
                    login_reason=str(nav_outcome.get("detail") or "Login Required: website authentication required."),
                    usage=usage_info,
                    errors=errors,
                )

            if nav_outcome and nav_outcome.get("status") == "BLOCKED":
                elapsed = int((time.perf_counter() - started) * 1000)
                return BrowserUseExecutionResult(
                    status="blocked",
                    duration_ms=elapsed,
                    steps_taken=steps_taken,
                    llm_calls=steps_taken,
                    provider=provider_name,
                    model=model_name,
                    error_message=str(nav_outcome.get("detail") or "Website blocked automated access (CAPTCHA/anti-bot)."),
                    usage=usage_info,
                    errors=errors,
                )

            if dom_extract_path.exists():
                raw_dom = json.loads(dom_extract_path.read_text(encoding="utf-8"))
                if isinstance(raw_dom, str):
                    raw_dom = json.loads(raw_dom)
                page_url = str(raw_dom.get("page_url") or "")
                page_title = str(raw_dom.get("page_title") or "")

                # Respect explicit count requests up to 10; default 5
                count_match = re.search(r"\b(\d+)\s+(?:products|items|results|records)\b", instruction, re.IGNORECASE)
                limit = min(max(int(count_match.group(1)), 1), 10) if count_match else 5

                v_report = self.validate_and_normalize_records(raw_dom, limit=limit)
                records = v_report["verified_records"]
                url_verification = {
                    "total_candidates_from_dom": v_report["total_candidates_from_dom"],
                    "total_dom_hrefs_checked": v_report["total_dom_hrefs_checked"],
                    "verified_count": len(records),
                    "rejected_count": len(v_report["rejected_candidates"]),
                    "all_urls_verified": v_report["all_urls_verified"],
                }
                rec_type = "product" if v_report["record_type"] == "product" else "generic"
                warnings: List[str] = []
                if v_report["rejected_candidates"]:
                    warnings.append(f"Rejected {len(v_report['rejected_candidates'])} unverified or duplicate DOM candidates.")
                if not records:
                    warnings.append("No verified DOM records matched the requested criteria.")
                structured = StructuredExtractionResult(
                    type=rec_type,
                    records=records,
                    total_extracted=len(records),
                    requested_count=limit,
                    warnings=warnings,
                )

            elapsed = int((time.perf_counter() - started) * 1000)
            if records:
                return BrowserUseExecutionResult(
                    status="completed",
                    duration_ms=elapsed,
                    steps_taken=steps_taken,
                    llm_calls=steps_taken,
                    provider=provider_name,
                    model=model_name,
                    current_url=page_url,
                    page_title=page_title,
                    usage=usage_info,
                    structured_extraction=structured,
                    extracted_data=records,
                    url_verification=url_verification,
                    errors=errors,
                )

            err_detail = (
                (nav_outcome.get("detail") if nav_outcome else None)
                or ("; ".join(errors) if errors else None)
                or "Browser Use finished without verified DOM extraction results."
            )
            return BrowserUseExecutionResult(
                status="failed",
                duration_ms=elapsed,
                steps_taken=steps_taken,
                llm_calls=steps_taken,
                provider=provider_name,
                model=model_name,
                current_url=page_url,
                page_title=page_title,
                error_message=err_detail,
                usage=usage_info,
                structured_extraction=structured,
                extracted_data=records,
                url_verification=url_verification,
                errors=errors,
            )

        except asyncio.TimeoutError:
            elapsed = int((time.perf_counter() - started) * 1000)
            return BrowserUseExecutionResult(
                status="failed",
                duration_ms=elapsed,
                steps_taken=steps_taken,
                llm_calls=steps_taken,
                provider=provider_name,
                model=model_name,
                error_message=f"Browser Use execution timed out after {timeout_seconds:.0f}s.",
                errors=[*errors, "timeout"],
            )
        except BrowserUseUnavailableError:
            raise
        except Exception as exc:
            elapsed = int((time.perf_counter() - started) * 1000)
            return BrowserUseExecutionResult(
                status="failed",
                duration_ms=elapsed,
                steps_taken=steps_taken,
                llm_calls=steps_taken,
                provider=provider_name,
                model=model_name,
                error_message=f"Browser Use execution error: {exc}",
                errors=[*errors, str(exc)],
            )
        finally:
            try:
                await bu_browser.stop()
            except Exception:
                pass
            shutil.rmtree(workspace_dir, ignore_errors=True)
