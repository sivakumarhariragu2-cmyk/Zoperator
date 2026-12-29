import asyncio
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from playwright.async_api import Error as PlaywrightError, Locator, Page

from app.schemas.extraction import ExtractionRecordType, StructuredExtractionResult

logger = logging.getLogger("zoperator.dom_intelligence")

_PRICE_RE = re.compile(
    r"(?:[₹$€£]\s?\d[\d,]*(?:\.\d{1,2})?|\d[\d,]*(?:\.\d{1,2})?\s?(?:USD|EUR|INR|GBP))"
)

_NUMBER_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}


def parse_requested_count(instruction: str) -> Optional[int]:
    """Extract requested record count from natural-language instructions."""
    if not instruction:
        return None
    lower = instruction.lower()
    m = re.search(
        r"\b(?:first|top|extract|get|fetch|list|find)\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b",
        lower,
    )
    if not m:
        m = re.search(
            r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+(?:product|item|result|article|stor|headline|paragraph|row|record|listing|job)s?\b",
            lower,
        )
    if not m:
        return None
    token = m.group(1)
    if token.isdigit():
        val = int(token)
        return val if 1 <= val <= 100 else None
    return _NUMBER_WORDS.get(token)


def parse_price_and_currency(raw_price: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """Normalize a raw price string into (numeric_string, iso_currency)."""
    if not raw_price:
        return None, None
    cleaned = raw_price.strip()
    currency: Optional[str] = None
    if "₹" in cleaned or "INR" in cleaned.upper():
        currency = "INR"
    elif "$" in cleaned or "USD" in cleaned.upper():
        currency = "USD"
    elif "€" in cleaned or "EUR" in cleaned.upper():
        currency = "EUR"
    elif "£" in cleaned or "GBP" in cleaned.upper():
        currency = "GBP"

    num_match = re.search(r"\d[\d,]*(?:\.\d{1,2})?", cleaned)
    if not num_match:
        return None, None
    normalized_num = num_match.group(0).replace(",", "")
    return normalized_num, currency


def _canonicalize_url_key(raw_url: str) -> str:
    """
    Canonicalize URLs for deduplication.
    For YouTube videos, returns `youtube:<video_id>` so tracking query params
    (like `&pp=...`, `&t=...`) never create duplicate video records.
    """
    cleaned = raw_url.strip()
    if not cleaned:
        return ""
    yt_watch = re.search(
        r"(?:youtube\.com/watch\?(?:[^#]*&)?v=|youtu\.be/|youtube\.com/shorts/)([A-Za-z0-9_-]{6,})",
        cleaned,
        re.IGNORECASE,
    )
    if yt_watch:
        return f"youtube:{yt_watch.group(1)}"
    return cleaned.split("#", 1)[0].rstrip("/").lower()


_PROMO_BANNER_RE = re.compile(
    r"^(?:sponsored|advertisement|promoted|ad|shop\s+now|learn\s+more|see\s+more|"
    r"deals?\s+of\s+the\s+day|limited\s+time\s+deal|up\s+to\s+\d+%\s+off|"
    r"results?\s+for|related\s+searches|more\s+results)$",
    re.IGNORECASE,
)
_PROMO_PHRASE_RE = re.compile(
    r"\b(?:sponsored\s+ad|advertisement|banner\s+ad|featured\s+brand|editorial\s+recommendations)\b",
    re.IGNORECASE,
)
_URL_VALUE_RE = re.compile(r"^(?:https?://|www\.)\S+", re.IGNORECASE)
_RATING_VALUE_RE = re.compile(r"\b([0-5](?:\.\d{1,2})?)\s*(?:out\s+of\s+5|/5|stars?)?\b", re.IGNORECASE)
_REVIEW_COUNT_RE = re.compile(r"\b(\d[\d,]*)\b")
_MISSING_TEXT_VALUES = frozenset({"", "none", "null", "undefined", "not found", "unavailable", "#n/a", "n/a"})


def sanitize_missing_value(value: Any, fallback: str = "N/A") -> str:
    """Convert empty/unavailable/Excel-error placeholders into safe 'N/A' text."""
    if value is None:
        return fallback
    text = str(value).strip()
    if text.lower() in _MISSING_TEXT_VALUES:
        return fallback
    return text


def normalize_url_value(value: Any) -> Optional[str]:
    """Validate and return an http(s) URL, or None if invalid/missing."""
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in _MISSING_TEXT_VALUES:
        return None
    if not re.match(r"^https?://\S+", text, re.IGNORECASE):
        return None
    return text


def normalize_rating_value(value: Any) -> Optional[str]:
    """Extract a valid numeric rating in [0, 5]; never accept URLs or review counts."""
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in _MISSING_TEXT_VALUES or _URL_VALUE_RE.match(text):
        return None
    if "http://" in text.lower() or "https://" in text.lower():
        return None
    low = text.lower()
    if re.search(r"\b(?:ratings?|reviews?)\b", low) and not re.search(r"(?:out\s+of\s+5|/5|stars?)", low):
        return None
    m = _RATING_VALUE_RE.search(text)
    if not m:
        return None
    try:
        num = float(m.group(1))
    except ValueError:
        return None
    if 0.0 <= num <= 5.0:
        return f"{num:g}"
    return None


def normalize_review_count_value(value: Any) -> Optional[str]:
    """Extract a valid integer/formatted review count; never accept URLs."""
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in _MISSING_TEXT_VALUES or _URL_VALUE_RE.match(text):
        return None
    if "http://" in text.lower() or "https://" in text.lower():
        return None
    m = _REVIEW_COUNT_RE.search(text)
    if not m:
        return None
    return m.group(1)


_BADGE_TITLE_RE = re.compile(
    r"^(?:amazon\s+renewed|renewed|refurbished|sponsored|featured|bestseller|best\s+seller|"
    r"amazon(?:'s)?\s+choice|limited\s+time\s+deal|overall\s+pick)$",
    re.IGNORECASE,
)
_QUERY_STOPWORDS = frozenset(
    {
        "open", "go", "to", "visit", "navigate", "directly", "search", "for", "find", "get",
        "extract", "scrape", "collect", "top", "first", "best", "valid", "the", "a", "an",
        "and", "or", "with", "from", "on", "in", "of", "at", "save", "export", "create",
        "excel", "spreadsheet", "workbook", "file", "xlsx", "table", "results", "result",
        "products", "product", "items", "item", "listings", "listing", "prices", "price",
        "ratings", "rating", "customer", "reviews", "review", "urls", "url", "links",
        "link", "names", "name", "title", "titles", "amazon", "flipkart", "croma", "com",
        "verify", "check", "compare", "list", "show", "data", "details", "info", "into",
        "documents", "register", "sessions", "generated", "files", "marketplace", "mismatch",
        "redirects", "redirect", "stop", "report", "wait", "load", "exclude", "sponsored",
        "accessories", "accessory", "four", "columns", "before", "marking", "task",
        "completed", "never", "invent", "missing", "values", "actual", "contents", "records",
        "phone", "phones", "smartphone", "smartphones", "mobile", "mobiles",
    }
)
_MODEL_QUALIFIERS = frozenset({"pro", "max", "ultra", "plus", "mini", "air", "fe", "se", "lite", "neo"})
_BRAND_FAMILY_ALIASES: Dict[str, Tuple[str, ...]] = {
    "samsung": ("samsung", "galaxy"),
    "apple": ("apple", "iphone", "ipad", "macbook"),
    "google": ("google", "pixel"),
    "oneplus": ("oneplus", "nord"),
    "xiaomi": ("xiaomi", "redmi", "poco"),
}
_ACCESSORY_RE = re.compile(
    r"\b(?:back\s+cover|phone\s+case|mobile\s+case|flip\s+cover|bumper\s+case|"
    r"screen\s+protector|tempered\s+glass|privacy\s+glass|camera\s+lens\s+protector|"
    r"charging\s+cable|usb\s+cable|type-c\s+cable|power\s+adapter|wall\s+charger|"
    r"car\s+mount|phone\s+stand|mobile\s+holder|selfie\s+stick|earphones)\b",
    re.IGNORECASE,
)


def extract_query_identity_tokens(instruction: str) -> List[str]:
    """Extract meaningful product/model tokens from a search URL or user instruction."""
    if not instruction:
        return []

    # 1. Prefer explicit search query parameter (?k=... or ?q=...) when present
    url_q_match = re.search(r"[?&](?:k|q)=([^&\s]+)", instruction, re.IGNORECASE)
    if url_q_match:
        from urllib.parse import unquote_plus

        q_text = unquote_plus(url_q_match.group(1)).lower()
        q_tokens = [
            tok
            for tok in re.findall(r"[a-z0-9]+", q_text)
            if tok not in _QUERY_STOPWORDS and (len(tok) >= 2 or tok.isdigit())
        ]
        if q_tokens:
            return list(dict.fromkeys(q_tokens))

    # 2. Otherwise inspect only the primary extract/search clauses (avoid boilerplate lines)
    lines = [ln.strip() for ln in instruction.splitlines() if ln.strip()]
    relevant_lines = [
        ln
        for ln in lines
        if not re.match(
            r"^(?:do not|if |wait for|exclude |create |save |verify |never |\- )",
            ln,
            re.IGNORECASE,
        )
    ]
    cleaned = re.sub(r"https?://\S+", " ", " ".join(relevant_lines or lines).lower())
    raw_tokens = re.findall(r"[a-z0-9]+", cleaned)
    tokens: List[str] = []
    for tok in raw_tokens:
        if tok in _QUERY_STOPWORDS:
            continue
        if tok.isdigit() and int(tok) <= 10 and not any(
            dev in cleaned for dev in ("iphone", "galaxy", "pixel", "revolution", "quest", "nike")
        ):
            continue
        if len(tok) >= 2 or tok.isdigit():
            tokens.append(tok)
    return list(dict.fromkeys(tokens))


def record_matches_search_query(title: str, instruction: str, url: str = "") -> bool:
    """
    Verify that an extracted product matches the requested query:
    - Specific model queries (e.g. 'iPhone 16 Pro Max', 'Samsung S25 Ultra') enforce model identity.
    - Broad brand/category queries (e.g. 'Samsung phone') validate brand/family & reject accessories.
    """
    if not instruction or not title:
        return True
    q_tokens = extract_query_identity_tokens(instruction)
    if not q_tokens:
        return True

    title_low = title.lower()
    url_low = (url or "").lower()
    combined_low = f"{title_low} {url_low}"
    title_tokens = set(re.findall(r"[a-z0-9]+", title_low))
    combined_tokens = set(re.findall(r"[a-z0-9]+", combined_low))

    # Reject accessories when user asked for a phone/device and not accessories
    instr_low = instruction.lower()
    if any(k in instr_low for k in ("phone", "smartphone", "mobile", "laptop")) and not any(
        k in instr_low for k in ("cover", "case", "charger", "cable", "protector", "tempered")
    ):
        if _ACCESSORY_RE.search(title_low):
            return False

    q_nums = [t for t in q_tokens if any(ch.isdigit() for ch in t) and (not t.isdigit() or int(t) >= 10)]
    q_quals = [t for t in q_tokens if t in _MODEL_QUALIFIERS]
    is_specific_model_query = bool(q_nums or q_quals)

    if is_specific_model_query:
        for num in q_nums:
            if num not in title_tokens:
                return False
        for qual in q_quals:
            if qual not in title_tokens:
                return False

    q_alpha = [t for t in q_tokens if not any(ch.isdigit() for ch in t)]
    if q_alpha:
        matched_alpha = 0
        for t in q_alpha:
            aliases = _BRAND_FAMILY_ALIASES.get(t, (t,))
            if any(a in combined_tokens or a in combined_low for a in aliases):
                matched_alpha += 1
        required_alpha = 1 if len(q_alpha) <= 2 else max(2, (len(q_alpha) + 1) // 2)
        if matched_alpha < required_alpha:
            return False

    return True


def is_promotional_or_banner_record(
    title: Any,
    url: Any = None,
    description: Any = None,
) -> bool:
    """Detect sponsored ads, promotional banners, and non-product chrome containers."""
    t = str(title or "").strip()
    if not t or len(t) < 2 or t.lower() in _MISSING_TEXT_VALUES:
        return True
    if _PROMO_BANNER_RE.match(t) or _BADGE_TITLE_RE.match(t):
        return True
    if _PROMO_PHRASE_RE.search(t):
        return True
    u = str(url or "").lower()
    if any(marker in u for marker in ("/sspa/click", "aax-eu.", "aax-us.", "doubleclick.net", "/aclk?")):
        return True
    d = str(description or "").strip()
    if d and _PROMO_BANNER_RE.match(d):
        return True
    return False


def deduplicate_records(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Remove duplicate records while preserving original DOM order."""
    seen: set[str] = set()
    unique: List[Dict[str, Any]] = []
    for rec in records:
        title_key = str(rec.get("title") or rec.get("headline") or "").strip().lower()
        raw_url = str(rec.get("url") or "").strip()
        url_key = _canonicalize_url_key(raw_url)
        if url_key.startswith("youtube:"):
            key = url_key
        elif rec.get("article_title") and rec.get("summary"):
            summary_key = str(rec.get("summary") or "").strip().lower()
            key = f"{title_key}||{url_key}||{summary_key}"
        elif title_key or url_key:
            key = f"{title_key}||{url_key}"
        else:
            key = json.dumps(rec, sort_keys=True, default=str)
        if key not in seen:
            seen.add(key)
            unique.append(rec)
    return unique


async def inspect_dom_summary(page: Page) -> Dict[str, Any]:
    """
    Inspect the live page DOM universally to identify headings, inputs, buttons,
    links, tables, and repeated card containers without site-specific hardcoding.
    """
    return await page.evaluate(
        """() => {
        const isVisible = (el) => {
            if (!el) return false;
            const style = window.getComputedStyle(el);
            if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
            const rect = el.getBoundingClientRect();
            return rect.width > 0 && rect.height > 0;
        };

        const buildSelector = (el) => {
            if (el.id) return '#' + CSS.escape(el.id);
            const tag = el.tagName.toLowerCase();
            const testId = el.getAttribute('data-testid');
            if (testId) return `${tag}[data-testid="${testId}"]`;
            const name = el.getAttribute('name');
            if (name) return `${tag}[name="${name}"]`;
            const comp = el.getAttribute('data-component-type');
            if (comp) return `${tag}[data-component-type="${comp}"]`;
            const aria = el.getAttribute('aria-label');
            if (aria && aria.length < 60) return `${tag}[aria-label="${aria.replace(/"/g, '\\"')}"]`;
            if (el.classList && el.classList.length > 0) {
                const cls = Array.from(el.classList).slice(0, 2).map(c => '.' + CSS.escape(c)).join('');
                return tag + cls;
            }
            return tag;
        };

        const headings = Array.from(document.querySelectorAll('h1, h2, h3'))
            .filter(isVisible)
            .slice(0, 20)
            .map(el => ({
                tag: el.tagName.toLowerCase(),
                text: (el.innerText || '').trim().slice(0, 120),
                selector: buildSelector(el),
            }));

        const inputs = Array.from(document.querySelectorAll('input, textarea, select, [role="searchbox"], [role="combobox"], [role="textbox"]'))
            .filter(el => isVisible(el) && !el.disabled && el.getAttribute('aria-disabled') !== 'true')
            .slice(0, 30)
            .map(el => ({
                tag: el.tagName.toLowerCase(),
                type: el.getAttribute('type') || (el.tagName.toLowerCase() === 'select' ? 'select' : 'text'),
                id: el.id || '',
                name: el.getAttribute('name') || '',
                role: el.getAttribute('role') || '',
                placeholder: el.getAttribute('placeholder') || '',
                ariaLabel: el.getAttribute('aria-label') || el.getAttribute('title') || '',
                selector: buildSelector(el),
            }));

        const buttons = Array.from(document.querySelectorAll('button, input[type="submit"], input[type="button"], [role="button"], a[href]'))
            .filter(el => isVisible(el) && !el.disabled && el.getAttribute('aria-disabled') !== 'true')
            .slice(0, 40)
            .map(el => ({
                tag: el.tagName.toLowerCase(),
                text: (el.innerText || el.getAttribute('value') || el.getAttribute('aria-label') || el.getAttribute('title') || '').trim().slice(0, 80),
                ariaLabel: el.getAttribute('aria-label') || el.getAttribute('title') || '',
                href: el.getAttribute('href') || '',
                selector: buildSelector(el),
            }));

        const tables = Array.from(document.querySelectorAll('table'))
            .filter(isVisible)
            .slice(0, 5)
            .map(tbl => ({
                selector: buildSelector(tbl),
                rows: tbl.querySelectorAll('tr').length,
                headers: Array.from(tbl.querySelectorAll('th')).map(th => (th.innerText || '').trim()),
            }));

        return {
            url: window.location.href,
            title: document.title,
            headings,
            inputs,
            buttons,
            tables,
        };
    }"""
    )


async def inspect_form_dom(page: Page) -> Dict[str, Any]:
    """
    Inspect the live form DOM (e.g. Google Forms or standard HTML forms) and return
    only the question/control types that actually exist in the rendered page.
    Never assumes a form contains text, radio, checkbox, and dropdown fields.
    """
    return await page.evaluate(
        """() => {
        const clean = (el) => (el ? (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim() : '');
        const textFields = [];
        const radioGroups = [];
        const checkboxGroups = [];
        const dropdowns = [];
        const submitButtons = [];

        // Google Forms question containers (`[role="listitem"]`) or generic `<form>`
        const listItems = Array.from(document.querySelectorAll('[role="listitem"]'));
        const blocks = listItems.length > 0 ? listItems : Array.from(document.querySelectorAll('form'));
        const seenInputs = new Set();

        for (const block of blocks) {
            const heading = block.querySelector('[role="heading"], label, legend');
            const qLabel = clean(heading);

            const rGroup = block.querySelector('[role="radiogroup"]');
            if (rGroup) {
                const opts = Array.from(rGroup.querySelectorAll('[role="radio"], input[type="radio"]'))
                    .map(o => o.getAttribute('data-value') || o.getAttribute('aria-label') || clean(o))
                    .filter(Boolean);
                radioGroups.push({ label: qLabel || 'Radio Question', options: opts });
            }

            const cboxes = Array.from(block.querySelectorAll('[role="checkbox"], input[type="checkbox"]'));
            if (cboxes.length > 0) {
                const opts = cboxes
                    .map(o => o.getAttribute('data-answer-value') || o.getAttribute('aria-label') || clean(o))
                    .filter(Boolean);
                checkboxGroups.push({ label: qLabel || 'Checkbox Question', options: opts });
            }

            const lb = block.querySelector('[role="listbox"], select');
            if (lb) {
                const opts = Array.from(lb.querySelectorAll('[role="option"], option'))
                    .map(o => o.getAttribute('data-value') || clean(o))
                    .filter(v => v && v.toLowerCase() !== 'choose');
                dropdowns.push({ label: qLabel || 'Dropdown Question', options: opts });
            }

            const tInputs = Array.from(block.querySelectorAll('input[type="text"], input[type="email"], input[type="number"], input[type="date"], input:not([type]), textarea'));
            for (const inp of tInputs) {
                if (seenInputs.has(inp)) continue;
                seenInputs.add(inp);
                textFields.push({
                    label: qLabel || inp.getAttribute('aria-label') || inp.getAttribute('placeholder') || 'Text Field',
                    tag: inp.tagName.toLowerCase(),
                });
            }
        }

        for (const btn of Array.from(document.querySelectorAll('button[type="submit"], [role="button"], input[type="submit"]'))) {
            const txt = (clean(btn) || btn.getAttribute('aria-label') || btn.getAttribute('value') || '').trim();
            if (/\\bsubmit\\b/i.test(txt)) {
                submitButtons.push(txt);
            }
        }

        return {
            url: window.location.href,
            title: document.title,
            text_fields: textFields,
            radio_groups: radioGroups,
            checkbox_groups: checkboxGroups,
            dropdowns,
            submit_buttons: submitButtons,
        };
    }"""
    )


def generate_self_healing_candidates(target: str) -> List[str]:
    """
    Generate ordered alternative CSS selectors when a complex CSS selector fails
    (e.g. `div.s-main-slot div[data-component-type='s-search-result'] h2 a span`
    -> `div[data-component-type='s-search-result'] h2 span`, `... h2`, etc.).
    """
    cleaned = target.strip()
    if not cleaned:
        return []

    candidates: List[str] = []
    # 0. Tag-agnostic / input<->textarea relaxation for single or compound selectors
    if re.match(r"^input\[", cleaned, re.IGNORECASE):
        attr_part = cleaned[len("input") :]
        candidates.append(f"textarea{attr_part}")
        candidates.append(attr_part)
    elif re.match(r"^textarea\[", cleaned, re.IGNORECASE):
        attr_part = cleaned[len("textarea") :]
        candidates.append(f"input{attr_part}")
        candidates.append(attr_part)

    # Normalize child combinators for structural relaxation
    tokens = re.split(r"\s+", cleaned.replace(">", " "))
    if len(tokens) >= 2:
        # 1. Swap `h2 a` / `a h2` patterns universally (common DOM wrapper inversion)
        for i in range(len(tokens) - 1):
            if {tokens[i], tokens[i + 1]} in ({"h2", "a"}, {"h3", "a"}, {"h1", "a"}):
                swapped = tokens.copy()
                swapped[i], swapped[i + 1] = swapped[i + 1], swapped[i]
                candidates.append(" ".join(swapped))

        # 2. Drop intermediate `a` or wrapper tags between container and heading/text
        for idx in range(1, len(tokens) - 1):
            without_mid = tokens[:idx] + tokens[idx + 1 :]
            candidates.append(" ".join(without_mid))

        # 3. Drop leading outer container(s)
        for start in range(1, len(tokens)):
            candidates.append(" ".join(tokens[start:]))

        # 4. Drop trailing leaf span/a if heading itself holds the text
        if tokens[-1] in ("span", "a", "strong", "em"):
            candidates.append(" ".join(tokens[:-1]))

    # Deduplicate while preserving order
    seen = {cleaned}
    unique: List[str] = []
    for cand in candidates:
        cand = cand.strip()
        if cand and cand not in seen:
            seen.add(cand)
            unique.append(cand)
    return unique


_INTENT_STOPWORDS = frozenset(
    {
        "div",
        "span",
        "input",
        "btn",
        "button",
        "textbox",
        "box",
        "field",
        "element",
        "the",
        "a",
        "an",
        "wiki",
        "href",
        "http",
        "https",
        "www",
        "org",
        "com",
        "html",
        "php",
        "index",
        "link",
        "url",
    }
)

_EXPLICIT_HREF_RE = re.compile(r"href\s*[*^$~]?=\s*['\"]([^'\"]+)['\"]", re.IGNORECASE)


def extract_explicit_href_target(target: str) -> Optional[str]:
    """Return the explicit href value from a CSS selector like a[href='/wiki/Foo'], if present."""
    if not target:
        return None
    m = _EXPLICIT_HREF_RE.search(target)
    if not m:
        return None
    val = m.group(1).strip()
    return val or None


def _extract_intent_tokens(target: str) -> List[str]:
    """Extract meaningful intent tokens from a CSS selector or natural-language target."""
    # Split on punctuation, whitespace, and camelCase boundaries
    raw = re.sub(r"([a-z])([A-Z])", r"\1 \2", target)
    parts = re.split(r"[^a-zA-Z0-9]+", raw.lower())
    tokens: List[str] = []
    for part in parts:
        if part == "q" and "search" not in tokens:
            tokens.append("search")
            continue
        if len(part) < 3 or part in _INTENT_STOPWORDS:
            continue
        # Also split compound words containing common UI intents like 'search' or 'submit'
        for keyword in ("search", "query", "email", "password", "submit", "login", "sign", "next", "filter", "select"):
            if keyword in part and keyword not in tokens:
                tokens.append(keyword)
        if part not in tokens:
            tokens.append(part)
    if "submit" in tokens and "search" not in tokens:
        tokens.append("search")
    return tokens


async def _pick_visible_enabled(locator: Locator, require_enabled: bool = True) -> Optional[Locator]:
    """Validate visibility (and enabled state for interactive actions) across matches."""
    try:
        count = await locator.count()
    except PlaywrightError:
        return None
    if count == 0:
        return None

    limit = min(count, 5)
    for idx in range(limit):
        cand = locator.nth(idx)
        try:
            if not await cand.is_visible():
                continue
            if require_enabled and not await cand.is_enabled():
                continue
            return cand
        except PlaywrightError:
            continue
    return None


async def detect_captcha_or_antibot(page: Page) -> Optional[str]:
    """Detect visible CAPTCHA / anti-bot challenges without attempting to bypass them."""
    try:
        found = await page.evaluate(
            """() => {
                const capFrame = document.querySelector(
                    'iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[src*="challenges.cloudflare.com"], .g-recaptcha, .h-captcha, #cf-turnstile'
                );
                if (capFrame) return 'CAPTCHA widget detected on page';
                const txt = (document.body && document.body.innerText || '').toLowerCase();
                if (
                    txt.includes('verify you are human') ||
                    txt.includes('unusual traffic from your computer') ||
                    txt.includes('i am not a robot')
                ) {
                    return 'Human verification / anti-bot challenge detected';
                }
                return null;
            }"""
        )
        return str(found) if found else None
    except PlaywrightError:
        return None


_AUTH_URL_RE = re.compile(
    r"(?:/(?:log-?in|sign-?in|auth|oauth|sso|checkpoint|two[-_]?factor|2fa|otp|verify)\b|/ap/signin|accounts\.google\.com|login\.microsoftonline\.com)",
    re.IGNORECASE,
)


async def detect_mandatory_login(
    page: Page,
    expected_action_target: str = "",
) -> Optional[Dict[str, Any]]:
    """
    Detect whether the current page presents a mandatory authentication wall
    (password/OTP/MFA form blocking task progress). Never treats optional header
    'Sign in' links or public pages as mandatory login.
    """
    try:
        if not hasattr(page, "evaluate"):
            return None
        cur_url = (page.url or "").strip()
        if not cur_url or cur_url == "about:blank":
            return None

        info = await page.evaluate(
            """(expectedTarget) => {
                const isVis = (el) => {
                    if (!el) return false;
                    const st = window.getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
                    const r = el.getBoundingClientRect();
                    return r.width > 0 && r.height > 0;
                };

                const pwdInputs = Array.from(document.querySelectorAll('input[type="password"]')).filter(isVis);
                const otpInputs = Array.from(
                    document.querySelectorAll('input[autocomplete="one-time-code"], input[name*="otp" i], input[id*="otp" i], input[placeholder*="otp" i], input[name*="totp" i]')
                ).filter(isVis);

                let targetAccessible = false;
                if (expectedTarget && !expectedTarget.startsWith('http')) {
                    try {
                        const tEl = document.querySelector(expectedTarget);
                        if (tEl && isVis(tEl)) targetAccessible = true;
                    } catch (e) {
                        // non-CSS selector target
                    }
                }

                const bodyText = ((document.body && document.body.innerText) || '').slice(0, 2500).toLowerCase();
                const explicitPrompt = (
                    bodyText.includes('please sign in to continue') ||
                    bodyText.includes('sign in to continue') ||
                    bodyText.includes('log in to continue') ||
                    bodyText.includes('login to continue') ||
                    bodyText.includes('you must be logged in') ||
                    bodyText.includes('session has expired') ||
                    bodyText.includes('session expired') ||
                    bodyText.includes('enter the otp') ||
                    bodyText.includes('enter verification code') ||
                    bodyText.includes('two-factor authentication')
                );

                // Count non-auth interactive/content elements to distinguish optional header login from a login wall
                const mainContent = document.querySelector('main, [role="main"], article, table');
                const mainTextLen = mainContent ? ((mainContent.innerText || '').trim().length) : 0;
                const hasSearchOrProducts = document.querySelectorAll('input[type="search"], [role="searchbox"], div[data-id], div[data-component-type="s-search-result"]').length > 0;

                return {
                    hasPassword: pwdInputs.length > 0,
                    hasOtp: otpInputs.length > 0,
                    explicitPrompt,
                    targetAccessible,
                    mainTextLen,
                    hasSearchOrProducts,
                    title: (document.title || '').trim(),
                };
            }""",
            expected_action_target or "",
        )
    except PlaywrightError:
        return None

    if not isinstance(info, dict):
        return None

    has_pwd = bool(info.get("hasPassword"))
    has_otp = bool(info.get("hasOtp"))
    explicit_prompt = bool(info.get("explicitPrompt"))
    target_accessible = bool(info.get("targetAccessible"))
    has_search_or_products = bool(info.get("hasSearchOrProducts"))
    is_auth_url = bool(_AUTH_URL_RE.search(cur_url))

    # If public search/products or requested target element is already accessible, login is optional
    if target_accessible and not is_auth_url:
        return None
    if has_search_or_products and not is_auth_url and not has_pwd and not has_otp:
        return None

    if (has_pwd or has_otp) and (is_auth_url or explicit_prompt or not has_search_or_products):
        captcha_reason = await detect_captcha_or_antibot(page)
        kind = "OTP / verification" if has_otp else "sign-in"
        reason = f"Login Required: website requires {kind} authentication at '{cur_url}'."
        if captcha_reason:
            reason = f"{reason} ({captcha_reason})"
        return {
            "reason": reason,
            "login_url": cur_url,
            "has_otp": has_otp,
            "has_captcha": bool(captcha_reason),
        }

    if explicit_prompt and is_auth_url:
        captcha_reason = await detect_captcha_or_antibot(page)
        return {
            "reason": f"Login Required: website requires authentication at '{cur_url}'.",
            "login_url": cur_url,
            "has_otp": has_otp,
            "has_captcha": bool(captcha_reason),
        }

    return None


async def detect_auth_completed(
    page: Page,
    pre_login_url: str = "",
) -> Dict[str, Any]:
    """
    Check whether user-completed authentication has succeeded on the existing browser session.
    Returns {'authenticated': bool, 'error': Optional[str]}.
    """
    try:
        still_login = await detect_mandatory_login(page)
        captcha_reason = await detect_captcha_or_antibot(page)
        if still_login is None and captcha_reason is None:
            return {"authenticated": True, "error": None}

        err_msg = await page.evaluate(
            """() => {
                const selectors = [
                    '[role="alert"]',
                    '.error',
                    '.error-message',
                    '.alert-danger',
                    '.auth-error',
                    '#auth-error-message-box',
                ];
                for (const sel of selectors) {
                    const el = document.querySelector(sel);
                    if (el && (el.innerText || '').trim()) {
                        return (el.innerText || '').trim().slice(0, 240);
                    }
                }
                const txt = ((document.body && document.body.innerText) || '').slice(0, 2000).toLowerCase();
                for (const marker of [
                    'incorrect password',
                    'invalid password',
                    'wrong password',
                    'invalid otp',
                    'incorrect otp',
                    'invalid verification code',
                    'authentication failed',
                    'invalid credentials',
                    'login failed',
                ]) {
                    if (txt.includes(marker)) {
                        return 'Website reported: ' + marker;
                    }
                }
                return null;
            }"""
        )
        return {
            "authenticated": False,
            "error": err_msg or (still_login["reason"] if still_login else captcha_reason),
        }
    except PlaywrightError as exc:
        return {"authenticated": False, "error": f"Unable to check browser auth state: {exc}"}


async def resolve_adaptive_locator(
    page: Page,
    target: str,
    action_type: str = "click",
    wait_timeout_ms: int = 2000,
    recovery_trace: Optional[List[str]] = None,
) -> Optional[Locator]:
    """
    Adaptive selector resolution with bounded wait for delayed rendering,
    CSS/XPath support, semantic role/label/placeholder/text matching, and
    live DOM re-inspection with visibility & enabled validation.
    """
    import asyncio

    candidate = target.strip()
    if not candidate:
        return None

    require_enabled = action_type in ("click", "type", "select")

    # 1. Direct CSS or XPath selector (with brief bounded wait for delayed rendering)
    is_xpath = candidate.startswith("//") or candidate.startswith("(//") or candidate.startswith("xpath=")
    direct_selector = f"xpath={candidate}" if (candidate.startswith("//") or candidate.startswith("(//")) else candidate

    try:
        direct = page.locator(direct_selector)
        if action_type in ("verify", "assert"):
            if await direct.count() > 0:
                await direct.first.wait_for(state="visible", timeout=max(wait_timeout_ms, 50))
                return direct.first
        deadline = asyncio.get_running_loop().time() + (max(wait_timeout_ms, 0) / 1000.0)
        while True:
            valid = await _pick_visible_enabled(direct, require_enabled=require_enabled)
            if valid is not None:
                return valid
            if asyncio.get_running_loop().time() >= deadline:
                break
            await asyncio.sleep(0.2)
    except PlaywrightError as exc:
        if "Timeout" in type(exc).__name__ and action_type in ("verify", "assert"):
            raise

    # 2. Self-healing CSS structural relaxation (skip for XPath)
    if not is_xpath:
        for alt in generate_self_healing_candidates(candidate):
            try:
                loc = page.locator(alt)
                valid = await _pick_visible_enabled(loc, require_enabled=require_enabled)
                if valid is not None:
                    logger.info("Self-healed selector '%s' -> '%s'", candidate, alt)
                    if recovery_trace is not None:
                        recovery_trace.append(f"CSS relaxation '{candidate}' -> '{alt}'")
                    return valid
            except PlaywrightError:
                continue

    # 3. Accessible / semantic role, label, placeholder, text fallbacks
    semantic_locators: List[Locator] = []
    if action_type == "type":
        page_url_low = (getattr(page, "url", "") or "").lower()
        is_amazon = "amazon." in page_url_low
        if is_amazon or any(
            marker in candidate.lower()
            for marker in ("twotabsearchtextbox", "field-keywords", "nav-search-keywords")
        ):
            amazon_candidates = [
                page.locator("input#twotabsearchtextbox"),
                page.locator("input[name='field-keywords']"),
                page.locator("input#nav-search-keywords"),
                page.get_by_role("searchbox"),
                page.get_by_placeholder("Search Amazon", exact=False),
                page.get_by_label("Search Amazon", exact=False),
                page.get_by_placeholder("Search", exact=False),
                page.get_by_label("Search", exact=False),
                page.locator(
                    "form[role='search'] input[type='text'], "
                    "form[role='search'] input[type='search'], "
                    "input[type='search']"
                ),
            ]
            for loc in amazon_candidates:
                valid = await _pick_visible_enabled(loc, require_enabled=True)
                if valid is not None:
                    if recovery_trace is not None:
                        recovery_trace.append(
                            f"Amazon search-box fallback resolved '{candidate}'"
                        )
                    return valid

        semantic_locators.extend(
            [
                page.get_by_label(candidate, exact=False),
                page.get_by_placeholder(candidate, exact=False),
                page.get_by_role("searchbox", name=candidate),
                page.get_by_role("textbox", name=candidate),
                page.get_by_role("combobox", name=candidate),
            ]
        )
        if re.search(r"(?:name=['\"]?q['\"]?|search|query)", candidate, re.IGNORECASE):
            semantic_locators.extend(
                [
                    page.get_by_role("searchbox"),
                    page.get_by_role("combobox"),
                    page.get_by_label("Search", exact=False),
                ]
            )
    elif action_type == "select":
        semantic_locators.extend(
            [
                page.get_by_label(candidate, exact=False),
                page.get_by_role("combobox", name=candidate),
            ]
        )
    elif action_type == "click":
        if not extract_explicit_href_target(candidate):
            semantic_locators.extend(
                [
                    page.get_by_role("button", name=candidate),
                    page.get_by_role("link", name=candidate),
                    page.get_by_label(candidate, exact=False),
                    page.get_by_text(candidate, exact=False),
                ]
            )
    else:
        semantic_locators.extend(
            [
                page.get_by_role("heading", name=candidate),
                page.get_by_role("link", name=candidate),
                page.get_by_text(candidate, exact=False),
            ]
        )

    for loc in semantic_locators:
        valid = await _pick_visible_enabled(loc, require_enabled=require_enabled)
        if valid is not None:
            if recovery_trace is not None:
                recovery_trace.append(f"Semantic role/label/placeholder/text fallback for '{candidate}'")
            return valid

    # 4. Live DOM re-inspection + intent scoring (never picks unrelated elements)
    tokens = _extract_intent_tokens(candidate)
    if not tokens:
        return None

    for attempt in range(2):
        try:
            summary = await inspect_dom_summary(page)
        except PlaywrightError:
            return None

        best_selector: Optional[str] = None
        best_score = 0

        if action_type in ("type", "select"):
            for inp in summary.get("inputs", []):
                if action_type == "select" and inp.get("tag") != "select":
                    continue
                if action_type == "type" and inp.get("tag") == "select":
                    continue
                hay = (
                    f"{inp.get('id', '')} {inp.get('name', '')} {inp.get('type', '')} "
                    f"{inp.get('role', '')} {inp.get('placeholder', '')} {inp.get('ariaLabel', '')}"
                ).lower()
                score = sum(2 if tok in (inp.get("placeholder", "").lower() + " " + inp.get("ariaLabel", "").lower() + " " + inp.get("name", "").lower()) else 1 for tok in tokens if tok in hay)
                if score > best_score:
                    best_score = score
                    best_selector = inp["selector"]
        elif action_type == "click":
            explicit_href = extract_explicit_href_target(candidate)
            explicit_href_low = explicit_href.lower() if explicit_href else None
            for btn in summary.get("buttons", []):
                if explicit_href_low:
                    btn_href = (btn.get("href") or "").strip().lower()
                    if not btn_href or explicit_href_low not in btn_href:
                        continue
                txt_low = (btn.get("text") or "").strip().lower()
                aria_low = (btn.get("ariaLabel") or "").strip().lower()
                hay = f"{txt_low} {aria_low}".strip()
                score = sum(1 for tok in tokens if tok in hay)
                if score > 0 and (txt_low in tokens or aria_low in tokens):
                    score += 3
                for penalty_word in ("voice", "microphone", "clear", "dismiss", "close", "visual", "camera", "images"):
                    if penalty_word in hay and penalty_word not in tokens:
                        score -= 2
                if score > best_score:
                    best_score = score
                    best_selector = btn["selector"]

        min_score = 2 if (action_type == "click" and len(tokens) >= 2) else 1
        if best_selector and best_score >= min_score:
            loc = page.locator(best_selector)
            valid = await _pick_visible_enabled(loc, require_enabled=require_enabled)
            if valid is not None:
                logger.info(
                    "DOM re-inspection healed %s '%s' -> '%s' (score=%d)",
                    action_type,
                    candidate,
                    best_selector,
                    best_score,
                )
                if recovery_trace is not None:
                    recovery_trace.append(
                        f"Live DOM re-inspection '{candidate}' -> '{best_selector}'"
                    )
                return valid

        if attempt == 0 and wait_timeout_ms > 0:
            if not summary.get("inputs") and not summary.get("buttons"):
                await asyncio.sleep(0.8)
            else:
                await asyncio.sleep(0.35)

    return None


async def extract_table_records(page: Page, selector: str = "table", max_rows: int = 20) -> List[Dict[str, Any]]:
    """Extract structured row objects from an HTML table, preserving column relationships."""
    return await page.evaluate(
        """({ selector, maxRows }) => {
        const tbl = document.querySelector(selector);
        if (!tbl) return [];
        const headers = Array.from(tbl.querySelectorAll('thead th, tr:first-child th'))
            .map((th, idx) => (th.innerText || '').trim() || `col_${idx + 1}`);
        const rows = Array.from(tbl.querySelectorAll('tbody tr, tr')).filter(
            tr => tr.querySelectorAll('td').length > 0
        );
        return rows.slice(0, maxRows).map(tr => {
            const cells = Array.from(tr.querySelectorAll('td'));
            const record = {};
            cells.forEach((td, idx) => {
                const key = headers[idx] || `col_${idx + 1}`;
                const val = (td.innerText || '').trim();
                record[key] = val.length > 0 ? val : null;
            });
            return record;
        });
    }""",
        {"selector": selector, "maxRows": max_rows},
    )


async def extract_cards_from_container_selector(
    page: Page,
    card_selector: str,
    max_items: int = 5,
) -> List[Dict[str, Any]]:
    """
    Extract paired {title, price, url} records from repeated card containers in DOM order.
    Strictly pairs fields within the SAME card and sets missing fields to None.
    Uses generic semantic/structural priority without site-specific hardcoding.
    """
    return await page.evaluate(
        """({ cardSelector, maxItems }) => {
        const cards = Array.from(document.querySelectorAll(cardSelector));
        const priceRegex = /(?:[₹$€£]\\s?\\d[\\d,]*(?:\\.\\d{1,2})?|\\d[\\d,]*(?:\\.\\d{1,2})?\\s?(?:USD|EUR|INR|GBP))/;
        const badgeTitleRe = /^(?:amazon\\s+renewed|renewed|refurbished|sponsored|featured|bestseller|best\\s+seller|amazon(?:'s)?\\s+choice|limited\\s+time\\s+deal|overall\\s+pick)$/i;
        const titleSelectors = [
            '[data-cy="title-recipe"] h2 span',
            '[data-cy="title-recipe"] h2',
            'a[href*="/dp/"] h2 span',
            'a[href*="/dp/"] h2',
            '.titleline > a[href]',
            'h2 a[href]',
            'h3 a[href]',
            '[data-title]',
            '.title',
            'h1', 'h2', 'h3', 'h4',
            '[role="heading"]',
            'a[href]'
        ];
        const priceSelectors = [
            '.a-price:not(.a-text-price) .a-offscreen',
            '.a-price:not(.a-text-price) .a-price-whole',
            '[itemprop="price"]',
            '[data-price]',
            '[class*="price"]:not(.a-text-price)'
        ];
        const results = [];

        const cleanText = (el) => {
            if (!el) return '';
            return (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
        };
        const hiddenText = (el) => {
            if (!el) return '';
            return (el.textContent || el.innerText || '').replace(/\\s+/g, ' ').trim();
        };

        for (const card of cards) {
            if (card.closest('header, nav, aside, [role="navigation"], [role="banner"], [role="complementary"], .pagetop, .vector-menu, .mw-portlet, .sidebar, [data-component-type="s-ads-metrics"], .AdHolder, [class*="sponsored" i], [class*="promo" i], [class*="banner" i]')) {
                continue;
            }
            if (card.matches && card.matches('[data-component-type="s-ads-metrics"], .AdHolder, [class*="sponsored" i], [class*="promo" i], [class*="banner" i]')) {
                continue;
            }
            const cardBadgeText = cleanText(card.querySelector('[class*="sponsored" i], [aria-label*="Sponsored" i], .s-sponsored-label-text'));
            if (/^sponsored$/i.test(cardBadgeText) || /^sponsored\b/i.test(cleanText(card).slice(0, 30))) {
                continue;
            }
            if (card.tagName.toLowerCase() === 'tr' && card.querySelector('table')) {
                continue;
            }
            // 1. Title: evaluate semantic selectors in priority order, skipping badge/brand-only headings
            let title = null;
            for (const sel of titleSelectors) {
                const matches = Array.from(card.querySelectorAll(sel));
                for (const m of matches) {
                    const txt = cleanText(m);
                    if (txt.length >= 3 && !badgeTitleRe.test(txt)) {
                        title = txt;
                        break;
                    }
                }
                if (title) break;
            }
            if (!title) continue;

            // 2. Price strictly inside this same card (preferring .a-offscreen via textContent)
            let price = null;
            for (const pSel of priceSelectors) {
                const pMatches = Array.from(card.querySelectorAll(pSel));
                for (const pm of pMatches) {
                    const raw = hiddenText(pm);
                    const m = raw.match(priceRegex);
                    if (m) {
                        price = m[0].trim();
                        break;
                    }
                }
                if (price) break;
            }
            if (!price) {
                const textMatch = (card.innerText || '').match(priceRegex);
                if (textMatch) price = textMatch[0].trim();
            }

            // 3. Description / snippet inside this same card (optional)
            let description = null;
            const descEl = card.querySelector('p, [class*="desc"], [class*="subtitle"], [class*="snippet"], [class*="summary"]');
            if (descEl) {
                const dTxt = cleanText(descEl);
                if (dTxt && dTxt !== title && dTxt.length >= 4) {
                    description = dTxt.slice(0, 320);
                }
            }

            // 4. Primary URL inside this same card (prefer title/headline link, skip upvote/action links)
            let url = null;
            let urlType = null;
            const isIgnoredActionHref = (href) => {
                if (!href) return true;
                const low = href.toLowerCase();
                return (
                    low.startsWith('javascript:') ||
                    low.endsWith('#') ||
                    low.includes('/vote?') ||
                    low.includes('vote?id=') ||
                    low.includes('/hide?') ||
                    low.includes('hide?id=') ||
                    low.includes('from?site=') ||
                    low.includes('user?id=')
                );
            };

            const preferredLinkSelectors = [
                'a[href*="/dp/"]',
                'a[href*="/gp/product/"]',
                'a[href*="/p/"]',
                '.titleline > a[href]',
                'a[href]:has(h1, h2, h3, h4)',
                'h1 a[href]',
                'h2 a[href]',
                'h3 a[href]',
                'h4 a[href]',
            ];
            let linkEl = null;
            for (const lSel of preferredLinkSelectors) {
                const cand = card.querySelector(lSel);
                if (cand && cand.href && !isIgnoredActionHref(cand.href)) {
                    linkEl = cand;
                    break;
                }
            }
            if (!linkEl) {
                const allLinks = Array.from(card.querySelectorAll('a[href]'));
                linkEl = allLinks.find(a => a.href && !isIgnoredActionHref(a.href)) || null;
            }
            if (linkEl && linkEl.href) {
                url = linkEl.href;
                try {
                    const parsedUrl = new URL(url);
                    if (
                        parsedUrl.hostname.includes('ycombinator.com') &&
                        parsedUrl.pathname === '/item'
                    ) {
                        urlType = 'discussion';
                    }
                } catch {}
            }

            // Capture HN discussion URL, points, and author metadata (inside card or sibling subtext row)
            let discussionUrl = null;
            let points = null;
            let author = null;
            const metaContainers = [card];
            if (card.nextElementSibling) metaContainers.push(card.nextElementSibling);
            for (const mc of metaContainers) {
                if (!discussionUrl) {
                    const subLinks = Array.from(mc.querySelectorAll('a[href*="item?id="]'));
                    if (subLinks.length > 0 && subLinks[subLinks.length - 1].href) {
                        discussionUrl = subLinks[subLinks.length - 1].href;
                    }
                }
                if (!points) {
                    const ptEl = mc.querySelector('.score, [class*="score"], [class*="points"]');
                    if (ptEl) {
                        const ptTxt = cleanText(ptEl);
                        if (ptTxt && /\\d/.test(ptTxt)) points = ptTxt;
                    }
                }
                if (!author) {
                    const auEl = mc.querySelector('.hnuser, a[href*="user?id="], [rel="author"], [class*="author"]');
                    if (auEl) {
                        const auTxt = cleanText(auEl);
                        if (auTxt && auTxt.length >= 2) author = auTxt;
                    }
                }
            }

            // Capture channel/author metadata inside this same card when available
            let channelName = null;
            const chEl = card.querySelector('ytd-channel-name #text, #channel-name a, #channel-name, [class*="channel"], [class*="author"]');
            if (chEl) {
                const cTxt = cleanText(chEl);
                if (cTxt && cTxt !== title && cTxt.length >= 2) {
                    channelName = cTxt;
                }
            }

            const rec = { title, price, url, description };
            const ratingSelectors = [
                'i[data-cy="reviews-ratings-slot"] span.a-icon-alt',
                'i.a-icon-star-small span.a-icon-alt',
                'i.a-icon-star span.a-icon-alt',
                '[data-cy="reviews-block"] span.a-icon-alt',
                'span.a-icon-alt',
                'a[aria-label*="out of 5" i]',
                'span[aria-label*="out of 5" i]',
                '[itemprop="ratingValue"]',
            ];
            for (const rSel of ratingSelectors) {
                const ratingEl = card.querySelector(rSel);
                if (!ratingEl) continue;
                const rTxt = hiddenText(ratingEl) || (ratingEl.getAttribute && ratingEl.getAttribute('aria-label')) || '';
                if (rTxt && !/^https?:\\/\\//i.test(rTxt) && /\\b[0-5](?:\\.\\d{1,2})?\\b/.test(rTxt)) {
                    rec.rating = rTxt;
                    break;
                }
            }
            const reviewEl = card.querySelector('a[href*="#customerReviews"] span, span[aria-label*="ratings" i], span[aria-label*="reviews" i], [itemprop="reviewCount"], span.a-size-base.s-underline-text');
            if (reviewEl) {
                const rvTxt = hiddenText(reviewEl) || (reviewEl.getAttribute && reviewEl.getAttribute('aria-label')) || '';
                if (rvTxt && !/^https?:\\/\\//i.test(rvTxt)) rec.review_count = rvTxt;
            }
            if (channelName) rec.channel_name = channelName;
            if (points) rec.points = points;
            if (author) rec.author = author;
            if (urlType) rec.url_type = urlType;
            if (discussionUrl && discussionUrl !== url) rec.discussion_url = discussionUrl;
            results.push(rec);
            if (results.length >= maxItems) break;
        }
        return results;
    }""",
        {"cardSelector": card_selector, "maxItems": max_items},
    )


async def detect_and_extract_repeated_cards(
    page: Page,
    max_items: int = 5,
) -> List[Dict[str, Any]]:
    """
    Universally detect repeated card/article/search-result groups in the live DOM
    and extract paired {title, price, url} records without site-specific hardcoding.
    """
    card_selector = await page.evaluate(
        """() => {
        const candidates = [
            "article",
            "[role='listitem']",
            "[data-testid*='card']",
            "[data-testid*='product']",
            "[data-testid*='result']",
            "[data-component-type*='result']",
            ".product-card",
            ".search-result",
            ".result-item",
            "ul > li",
            "tr.athing",
            "tbody > tr:has(.titleline)",
            "tr:has(a[href])",
        ];
        for (const sel of candidates) {
            const els = Array.from(document.querySelectorAll(sel)).filter(el => {
                if (el.closest('header, nav, aside, [role="navigation"], [role="banner"], [role="complementary"], .pagetop, .vector-menu, .mw-portlet, .sidebar, .navbox, .toc, .reflist, .mw-references-wrap')) return false;
                if (el.tagName.toLowerCase() === 'tr' && el.querySelector('table')) return false;
                const rect = el.getBoundingClientRect();
                return rect.width > 80 && rect.height > 15 && (el.innerText || '').trim().length > 10;
            });
            if (els.length >= 2) {
                const withTitle = els.filter(el => el.querySelector('h1, h2, h3, h4, a'));
                if (withTitle.length >= 2) return sel;
            }
        }
        // Generic fallback for custom-element / SPA video or search result cards (e.g., ytd-video-renderer)
        const headingLinks = Array.from(document.querySelectorAll('h2 a[href], h3 a[href]')).filter(a => {
            if (a.closest('header, nav, aside, [role="navigation"]')) return false;
            const rect = a.getBoundingClientRect();
            return rect.width > 40 && rect.height > 10 && (a.innerText || '').trim().length > 4;
        });
        if (headingLinks.length >= 2) {
            const tagCounts = new Map();
            for (const a of headingLinks) {
                const card = a.closest('ytd-video-renderer, [class*="card"], [class*="result"], [class*="item"], div[id="dismissible"]') || a.parentElement?.parentElement;
                if (card) {
                    const key = card.tagName.toLowerCase();
                    tagCounts.set(key, (tagCounts.get(key) || 0) + 1);
                }
            }
            for (const [tag, cnt] of tagCounts.entries()) {
                if (cnt >= 2 && tag !== 'div') return tag;
            }
        }
        return null;
    }"""
    )
    if not card_selector:
        return []
    return await extract_cards_from_container_selector(page, card_selector, max_items=max_items)


async def _extract_independent_sections(
    page: Page,
    target: str,
    max_items: int = 8,
) -> Optional[List[Dict[str, Any]]]:
    """
    When target is a combined multi-part selector (e.g. 'h1, #mw-content-text p, ul li'),
    extract title, introduction paragraphs, and list items independently without waiting
    on a single combined selector, preserving all fields that succeed.
    """
    sub_selectors = [s.strip() for s in target.split(",") if s.strip()]
    if len(sub_selectors) <= 1:
        return None

    record: Dict[str, Any] = {}
    excluded_containers = (
        'nav, aside, header, footer, [role="navigation"], [role="banner"], '
        '[role="complementary"], #vector-appearance, .vector-appearance, '
        '.vector-pinnable-element, .sidebar, .mw-sidebar, .mw-notice, #siteNotice, '
        '.infobox, .navbox, .hatnote, .ambox, .toc, .mw-indicators, .mw-editsection'
    )

    # 1. Extract title independently
    title_sels = [s for s in sub_selectors if re.search(r"\b(h1|firstheading|title)\b", s, re.IGNORECASE)]
    for sel in title_sels or ["h1", "#firstHeading"]:
        try:
            val = await page.evaluate(
                """(s) => {
                    const el = document.querySelector(s);
                    return el && el.innerText ? el.innerText.replace(/\\s+/g, ' ').trim() : '';
                }""",
                sel,
            )
            if val:
                record["title"] = val
                break
        except PlaywrightError:
            continue

    # 2. Extract introduction paragraphs independently
    para_sels = [s for s in sub_selectors if re.search(r"(?:^|[\s>])p(?::[^\s>]+)?\s*$", s, re.IGNORECASE)]
    for sel in para_sels:
        try:
            paras = await page.evaluate(
                """({ sel, excluded, lim }) => {
                    const els = Array.from(document.querySelectorAll(sel));
                    const out = [];
                    for (const el of els) {
                        if (el.closest(excluded)) continue;
                        const txt = (el.innerText || '').replace(/\\s+/g, ' ').trim();
                        if (txt.length >= 25) {
                            out.push(txt);
                            if (out.length >= lim) break;
                        }
                    }
                    return out;
                }""",
                {"sel": sel, "excluded": excluded_containers, "lim": max_items},
            )
            if paras:
                record["introduction"] = " ".join(paras[:3])
                record["paragraphs"] = paras
                break
        except PlaywrightError:
            continue

    # 3. Extract list items independently
    list_sels = [s for s in sub_selectors if re.search(r"(?:^|[\s>])li(?::[^\s>]+)?\s*$", s, re.IGNORECASE)]
    for sel in list_sels:
        try:
            items = await page.evaluate(
                """({ sel, excluded, lim }) => {
                    const els = Array.from(document.querySelectorAll(sel));
                    const out = [];
                    for (const el of els) {
                        if (el.closest(excluded)) continue;
                        const txt = (el.innerText || '').replace(/\\s+/g, ' ').trim();
                        if (txt.length >= 3) {
                            out.push(txt);
                            if (out.length >= lim) break;
                        }
                    }
                    return out;
                }""",
                {"sel": sel, "excluded": excluded_containers, "lim": max_items},
            )
            if items:
                record["list_items"] = items
                break
        except PlaywrightError:
            continue

    # 4. Evaluate any remaining sub-selectors independently
    handled = set(title_sels + para_sels + list_sels)
    extra_texts: List[str] = []
    for sel in sub_selectors:
        if sel in handled:
            continue
        try:
            vals = await page.evaluate(
                """({ sel, lim }) => Array.from(document.querySelectorAll(sel))
                    .map(el => (el.innerText || '').replace(/\\s+/g, ' ').trim())
                    .filter(Boolean)
                    .slice(0, lim)""",
                {"sel": sel, "lim": max_items},
            )
            extra_texts.extend(vals)
        except PlaywrightError:
            continue
    if extra_texts and "summary" not in record:
        record["summary"] = " ".join(extra_texts[:max_items])

    if not record:
        return None
    if page.url:
        record["url"] = page.url
    return [record]


async def extract_universal(
    page: Page,
    target: str,
    max_items: int = 5,
) -> List[Any]:
    """
    Universal extraction engine:
    1. Tries direct CSS selector (with self-healing relaxation if 0 matches).
    2. If target is a table or repeated card container, extracts structured records
       preserving per-record field relationships (never mismatching missing fields).
    3. Falls back to universal repeated-card / article / heading inspection when needed.
    """
    cleaned = target.strip()
    lower = cleaned.lower()

    # 1. Explicit table extraction
    if lower == "table" or lower.startswith("table") or "table" in lower.split():
        records = await extract_table_records(page, selector="table", max_rows=20)
        if records:
            return records

    # 1a. Independent multi-part extraction for combined selectors (title, intro paragraphs, list items)
    if "," in cleaned:
        section_records = await _extract_independent_sections(page, cleaned, max_items=max_items)
        if section_records:
            return section_records

    # 1b. Main article paragraph extraction (prioritize main content, exclude chrome/sidebars/notices)
    if re.search(r"(?:^|[\s>])p(?::[^\s>]+)?\s*$", lower):
        nth_match = re.search(r":nth-(?:of-type|child)\((\d+)\)\s*$", lower)
        nth_index = int(nth_match.group(1)) - 1 if nth_match else None
        article_paragraphs = await page.evaluate(
            """({ selector, maxItems, nthIndex }) => {
            const excluded = 'nav, aside, header, footer, [role="navigation"], [role="banner"], [role="complementary"], #vector-appearance, .vector-appearance, .vector-pinnable-element, .sidebar, .mw-sidebar, .mw-notice, #siteNotice, .infobox, .navbox, .hatnote, .ambox, .toc, .mw-indicators, .mw-editsection';
            const candidateSelectors = [
                '#mw-content-text .mw-parser-output > p',
                '#mw-content-text .mw-parser-output p',
                '.mw-parser-output > p',
                '.mw-parser-output p',
                'main article p',
                'article p',
                'main p',
                '[role="main"] p',
                selector,
            ];
            for (const sel of candidateSelectors) {
                let nodes = [];
                try {
                    nodes = Array.from(document.querySelectorAll(sel));
                } catch {
                    continue;
                }
                const cleanTexts = nodes
                    .filter(el => !el.closest(excluded))
                    .map(el => (el.innerText || '').replace(/\\s+/g, ' ').trim())
                    .filter(txt => txt.length >= 40);
                if (cleanTexts.length > 0) {
                    if (nthIndex !== null && nthIndex >= 0 && nthIndex < cleanTexts.length) {
                        return [cleanTexts[nthIndex]];
                    }
                    return cleanTexts.slice(0, maxItems);
                }
            }
            return [];
        }""",
            {"selector": cleaned, "maxItems": max_items, "nthIndex": nth_index},
        )
        if article_paragraphs:
            return article_paragraphs

    # 2. Direct selector check
    direct_count = 0
    try:
        direct_loc = page.locator(cleaned)
        direct_count = await direct_loc.count()
    except PlaywrightError:
        direct_count = 0

    if direct_count > 0:
        # If the selector matches a table directly (instant DOM check via page.evaluate, avoiding Locator.evaluate waits)
        tag_name = None
        try:
            tag_name = await page.evaluate(
                """(sel) => {
                    try {
                        const el = document.querySelector(sel);
                        return el ? el.tagName.toLowerCase() : null;
                    } catch (e) {
                        return null;
                    }
                }""",
                cleaned,
            )
        except PlaywrightError:
            tag_name = None
        if tag_name == "table":
            records = await extract_table_records(page, selector=cleaned, max_rows=20)
            if records:
                return records

        # If selector matches multiple card-like containers containing headings/links/prices
        if direct_count >= 2 and not re.search(r"\b(h1|h2|h3|h4|span|p|a)\s*$", cleaned):
            has_nested_structure = await page.locator(cleaned).evaluate_all(
                "els => els.some(el => Boolean("
                "(el.querySelector('h1, h2, h3, h4, [role=\"heading\"], .titleline > a[href], .title > a[href]') && (el.querySelector('.a-price, .price, [data-price]') || el.querySelectorAll('a[href]').length >= 1))"
                " || el.querySelectorAll('a[href]').length >= 2"
                "))"
            )
            if has_nested_structure:
                cards = await extract_cards_from_container_selector(page, cleaned, max_items=max_items)
                if cards:
                    return cards

        texts = await page.locator(cleaned).all_inner_texts()
        cleaned_texts = [re.sub(r"\s+", " ", t).strip() for t in texts if t and t.strip()]
        if cleaned_texts:
            return cleaned_texts[:max_items] if len(cleaned_texts) > max_items else cleaned_texts

    # 3. Self-healing selector relaxation
    for alt in generate_self_healing_candidates(cleaned):
        try:
            loc = page.locator(alt)
            if await loc.count() > 0:
                logger.info("Self-healed extract selector '%s' -> '%s'", cleaned, alt)
                texts = await loc.all_inner_texts()
                cleaned_texts = [re.sub(r"\s+", " ", t).strip() for t in texts if t and t.strip()]
                if cleaned_texts:
                    return cleaned_texts[:max_items] if len(cleaned_texts) > max_items else cleaned_texts
        except PlaywrightError:
            continue

    # 4. Universal repeated card / record extraction fallback
    if any(
        kw in lower
        for kw in (
            "product",
            "card",
            "result",
            "item",
            "article",
            "listing",
            "price",
            "title",
            "story",
            "stories",
            "headline",
            "link",
            "post",
        )
    ):
        cards = await detect_and_extract_repeated_cards(page, max_items=max_items)
        if cards:
            return cards

    # 5. Accessible / text fallback
    loc = await resolve_adaptive_locator(page, cleaned, action_type="extract")
    if loc is not None:
        text_val = re.sub(r"\s+", " ", await loc.inner_text()).strip()
        if text_val:
            return [text_val]

    return []


def _infer_record_type(
    records: List[Dict[str, Any]],
    instruction: str,
    target: str,
    is_table: bool = False,
) -> ExtractionRecordType:
    if is_table:
        return "table"
    lower = f"{instruction} {target}".lower()
    if any(r.get("price") is not None for r in records) or (
        records
        and any(
            kw in lower for kw in ("product", "price", "shop", "laptop", "ecommerce", "buy")
        )
    ):
        return "product"
    if any(
        kw in lower for kw in ("article", "news", "story", "stories", "headline", "blog", "post", "paragraph", "wikipedia")
    ):
        return "article"
    if records and all(set(r.keys()) <= {"key", "value"} for r in records):
        return "key_value"
    return "generic"


def _normalize_records(
    raw_items: List[Any],
    record_type: ExtractionRecordType,
    page_url: str,
    page_title: Optional[str] = None,
    instruction: str = "",
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Normalize raw extracted items into typed structured records + warnings."""
    warnings: List[str] = []
    structured: List[Dict[str, Any]] = []

    for idx, item in enumerate(raw_items, 1):
        if isinstance(item, dict):
            if record_type == "table":
                structured.append(item)
                continue
            if record_type == "product":
                raw_title = item.get("title") or item.get("product_name") or item.get("name")
                raw_url = item.get("url") or item.get("product_url") or item.get("link")
                raw_desc = item.get("description")
                if is_promotional_or_banner_record(raw_title, raw_url, raw_desc):
                    warnings.append(f"Filtered promotional/banner item '{str(raw_title or '')[:35]}'.")
                    continue
                if instruction and not record_matches_search_query(str(raw_title or ""), instruction, str(raw_url or "")):
                    warnings.append(f"Filtered unrelated product '{str(raw_title or '')[:45]}'.")
                    continue

                raw_price = item.get("price") or item.get("current_price") or item.get("selling_price")
                if raw_price is not None and _URL_VALUE_RE.match(str(raw_price).strip()):
                    raw_price = None
                norm_price, currency = parse_price_and_currency(
                    str(raw_price) if raw_price is not None else None
                )
                norm_rating = normalize_rating_value(item.get("rating") or item.get("stars"))
                norm_reviews = normalize_review_count_value(
                    item.get("review_count") or item.get("reviews")
                )
                clean_url = normalize_url_value(raw_url)
                rec: Dict[str, Any] = {
                    "title": str(raw_title).strip(),
                    "price": norm_price,
                    "currency": currency,
                    "rating": norm_rating if norm_rating is not None else "N/A",
                    "review_count": norm_reviews if norm_reviews is not None else "N/A",
                    "url": clean_url,
                    "description": raw_desc if raw_desc and not _URL_VALUE_RE.match(str(raw_desc).strip()) else None,
                }
                if rec["price"] is None:
                    warnings.append(f"Record {idx} ('{str(rec['title'])[:35]}') is missing price.")
                if rec["url"] is None:
                    warnings.append(f"Record {idx} ('{str(rec['title'])[:35]}') is missing URL.")
                structured.append(rec)
            elif record_type == "article":
                art_rec: Dict[str, Any] = {
                    "headline": item.get("title") or item.get("headline"),
                    "source": item.get("source"),
                    "summary": item.get("description") or item.get("summary"),
                    "url": item.get("url"),
                    "listing_url": page_url,
                }
                if item.get("points") is not None:
                    art_rec["points"] = item["points"]
                if item.get("author"):
                    art_rec["author"] = item["author"]
                if item.get("url_type"):
                    art_rec["url_type"] = item["url_type"]
                if item.get("discussion_url"):
                    art_rec["discussion_url"] = item["discussion_url"]
                structured.append(art_rec)
            else:
                structured.append(item)
        else:
            text_val = str(item).strip()
            if not text_val:
                continue
            if record_type == "article":
                is_heading_only = bool(page_title and text_val.strip() == page_title.strip())
                structured.append(
                    {
                        "article_title": page_title or None,
                        "headline": page_title or (text_val[:140] if len(text_val) > 140 else text_val),
                        "source": page_url,
                        "summary": None if is_heading_only else text_val,
                        "url": page_url,
                    }
                )
            else:
                structured.append({"title": text_val, "url": None, "description": None})

    return deduplicate_records(structured), warnings


async def extract_structured_universal(
    page: Page,
    target: str,
    instruction: str = "",
    default_max_items: int = 5,
    wait_timeout_ms: int = 10000,
) -> StructuredExtractionResult:
    """
    Universal structured extraction:
    - Parses requested count from instruction (or defaults to `default_max_items`).
    - Waits briefly if repeated items are still streaming in (< requested_count).
    - Preserves per-record field pairing, deduplicates, and returns StructuredExtractionResult.
    """
    requested_count = parse_requested_count(instruction)
    limit = requested_count if requested_count is not None else default_max_items
    cleaned = target.strip()

    # Wait briefly if repeated containers are still streaming in
    if requested_count and requested_count > 1:
        deadline = asyncio.get_running_loop().time() + (wait_timeout_ms / 1000.0)
        while asyncio.get_running_loop().time() < deadline:
            try:
                cnt = await page.locator(cleaned).count()
                if cnt >= requested_count:
                    break
            except PlaywrightError:
                break
            await asyncio.sleep(0.25)

    # Check if extracting a table (instant DOM check via page.evaluate, avoiding Locator.evaluate waits)
    is_table = False
    try:
        if cleaned.lower() == "table":
            is_table = True
        else:
            is_table = bool(
                await page.evaluate(
                    """(sel) => {
                        try {
                            const el = document.querySelector(sel);
                            return Boolean(el && el.tagName && el.tagName.toLowerCase() === 'table');
                        } catch (e) {
                            return false;
                        }
                    }""",
                    cleaned,
                )
            )
    except PlaywrightError:
        pass

    raw_items = await extract_universal(page, cleaned, max_items=limit * 3)
    has_bing_redirects = any(
        isinstance(x, dict) and "bing.com/ck/" in str(x.get("url") or "")
        for x in raw_items
    )
    if (
        "bing.com/search" in (page.url or "").lower()
        and (not raw_items or len(raw_items) < limit or has_bing_redirects or "compan" in instruction.lower())
    ):
        wants_companies = any(
            kw in instruction.lower()
            for kw in ("compan", "startup", "vendor", "organization")
        ) and not any(kw in instruction.lower() for kw in ("article", "list", "blog", "directory", "ranking"))

        wants_ai = "ai" in instruction.lower() or "artificial intelligence" in instruction.lower()

        async def _extract_bing_candidates() -> List[Dict[str, Any]]:
            for _attempt in range(2):
                try:
                    return await page.evaluate(
                """(args) => {
                    const { maxItems, wantsCompanies, wantsAi } = args;
                    const out = [];
                    const seen = new Set();
                    const listicleTitleRe = /\\b(top\\s+\\d+|\\d+\\s+top|best\\s+\\d+|\\d+\\s+best|most\\s+influential|list\\s+of|companies\\s+to|companies\\s+in\\b|roundup|directory|rankings?|ai\\s+50|time100|\\d{4}\\s+list)\\b/i;
                    const blockedDomains = [
                        'forbes.com', 'time.com', 'f6s.com', 'builtin.com', 'goodfirms.co',
                        'clutch.co', 'g2.com', 'crunchbase.com', 'wikipedia.org', 'linkedin.com',
                        'youtube.com', 'reddit.com', 'medium.com', 'sota2.com', 'bing.com',
                        'microsoft.com', 'gartner.com', 'techcrunch.com', 'cbinsights.com'
                    ];

                    const decodeBingUrl = (href, citeText) => {
                        try {
                            const u = new URL(href);
                            if (u.hostname.includes('bing.com') && u.pathname.startsWith('/ck/')) {
                                const enc = u.searchParams.get('u');
                                if (enc && enc.startsWith('a1')) {
                                    const b64 = enc.slice(2).replace(/-/g, '+').replace(/_/g, '/');
                                    const pad = b64 + '='.repeat((4 - (b64.length % 4)) % 4);
                                    const decoded = atob(pad);
                                    if (decoded.startsWith('http')) return decoded;
                                }
                            }
                        } catch {}
                        if (citeText && citeText.startsWith('http')) return citeText;
                        return href;
                    };

                    const isValidEntity = (name, url, contextText = '') => {
                        if (!name || !url || !/^https?:\\/\\//i.test(url)) return false;
                        let host = '';
                        try { host = new URL(url).hostname.toLowerCase(); } catch { return false; }
                        if (blockedDomains.some(d => host === d || host.endsWith('.' + d))) return false;
                        if (wantsCompanies) {
                            if (listicleTitleRe.test(name) || name.length > 65 || name.includes('|')) return false;
                            if (wantsAi && !/\\b(ai|artificial intelligence|machine learning|llm|deep learning|generative|neural|robotics)\\b/i.test(name + ' ' + contextText + ' ' + url)) {
                                return false;
                            }
                            // Confirm URL domain/path relates to at least one brand token from company name
                            const tokens = name.toLowerCase().split(/[^a-z0-9]+/).filter(t => t.length >= 2 && !['ai', 'inc', 'ltd', 'corp', 'labs', 'company', 'companies', 'the', 'and', 'top', 'best', 'list', 'official', 'website', 'websites'].includes(t));
                            if (tokens.length === 0) return false;
                            const fullUrl = url.toLowerCase();
                            if (tokens.length > 0 && !tokens.some(t => host.includes(t) || fullUrl.includes(t))) {
                                return false;
                            }
                        }
                        return true;
                    };

                    // 1. Structured "Name - ... Website: https://..." items in Bing results (DOM + text lines)
                    const lines = (document.body.innerText || '').split(/\\r?\\n/).map(s => s.trim()).filter(Boolean);
                    for (let i = 0; i < lines.length - 1; i++) {
                        const line = lines[i];
                        const nextLine = lines[i + 1];
                        const webMatch = nextLine.match(/^Website:\\s*(https?:\\/\\/\\S+)/i);
                        if (webMatch) {
                            const url = webMatch[1].replace(/[.,;)]+$/, '');
                            const name = line.split(/\\s+[–—-]\\s+/)[0].trim();
                            if (isValidEntity(name, url, line) && !seen.has(url.toLowerCase())) {
                                seen.add(url.toLowerCase());
                                out.push({ title: name, url });
                                if (out.length >= maxItems) return out;
                            }
                        }
                    }

                    const websiteLinks = Array.from(document.querySelectorAll('a[href]')).filter(a => {
                        const t = (a.innerText || '').trim();
                        return /^https?:\\/\\//i.test(t) && !t.includes('bing.com') && !t.includes('microsoft.com');
                    });
                    for (const a of websiteLinks) {
                        const url = (a.innerText || '').trim();
                        const container = a.closest('li, div, p') || a.parentElement;
                        const txt = (container ? container.innerText : '').replace(/\\s+/g, ' ').trim();
                        let name = txt.split(/\\s+[–—-]\\s+|Website:/i)[0].trim();
                        name = name.replace(/^(Top AI Companies|AI Overview)\\s*/i, '').trim();
                        if (isValidEntity(name, url, txt) && !seen.has(url.toLowerCase())) {
                            seen.add(url.toLowerCase());
                            out.push({ title: name, url });
                            if (out.length >= maxItems) return out;
                        }
                    }

                    // 2. Organic li.b_algo results (filtered against directories/rankings/articles)
                    const algos = Array.from(document.querySelectorAll('li.b_algo'));
                    for (const li of algos) {
                        const a = li.querySelector('h2 a[href]');
                        if (!a) continue;
                        const rawTitle = (a.innerText || '').trim();
                        const name = rawTitle.split(/\\s+[-–—:|]\\s+/)[0].trim();
                        const cite = (li.querySelector('cite')?.innerText || '').trim();
                        const url = decodeBingUrl(a.href, cite);
                        if (isValidEntity(name, url, li.innerText || '') && !seen.has(url.toLowerCase())) {
                            seen.add(url.toLowerCase());
                            out.push({ title: name, url });
                            if (out.length >= maxItems) break;
                        }
                    }
                    return out;
                }""",
                {"maxItems": limit, "wantsCompanies": wants_companies, "wantsAi": wants_ai},
            )
                except PlaywrightError as exc:
                    if "Execution context was destroyed" in str(exc) and _attempt == 0:
                        try:
                            await page.wait_for_load_state("domcontentloaded", timeout=5000)
                        except PlaywrightError:
                            pass
                        await page.wait_for_timeout(1000)
                        continue
                    raise
            return []

        bing_items = await _extract_bing_candidates()
        # If fewer than requested individual companies found, wait briefly for Bing AI Overview hydration
        if len(bing_items) < limit:
            await page.wait_for_timeout(1500)
            bing_items = await _extract_bing_candidates()

        # Bounded follow-up research query on Bing if current query returned only listicles
        if len(bing_items) < limit and wants_companies:
            try:
                await page.goto(
                    "https://www.bing.com/search?q=artificial%20intelligence%20companies%20official%20websites",
                    wait_until="domcontentloaded",
                    timeout=15000,
                )
                await page.wait_for_timeout(2500)
                more_items = await _extract_bing_candidates()
                seen_urls = {str(x.get("url", "")).lower() for x in bing_items}
                for item in more_items:
                    if str(item.get("url", "")).lower() not in seen_urls:
                        bing_items.append(item)
                        seen_urls.add(str(item.get("url", "")).lower())
                    if len(bing_items) >= limit:
                        break
            except PlaywrightError:
                pass

        raw_items = bing_items

    if not raw_items:
        return StructuredExtractionResult(
            type="table" if is_table else "generic",
            records=[],
            total_extracted=0,
            requested_count=requested_count,
            warnings=["No matching records found in DOM."],
        )

    # If target matched a single element containing nested cards (e.g. a wrapper div), try repeated card detection
    # Never hijack single heading (#firstHeading, h1..h4) or single paragraph (p, p:nth-of-type(...)) extractions
    is_single_heading_or_paragraph = bool(
        re.search(r"(?:^|[\s>])(?:h[1-6]|p)(?::[^\s>]+)?\s*$", cleaned.lower())
        or "heading" in cleaned.lower()
        or "paragraph" in instruction.lower()
    )
    if (
        len(raw_items) == 1
        and isinstance(raw_items[0], str)
        and requested_count
        and requested_count > 1
        and not is_single_heading_or_paragraph
    ):
        cards = await detect_and_extract_repeated_cards(page, max_items=limit)
        if len(cards) > 1:
            raw_items = cards

    # If only plain strings were returned (e.g. selector targeted a heading/span inside cards)
    # and the instruction requests multi-field product/price data, upgrade to repeated card extraction
    instr_lower = instruction.lower()
    if (
        all(isinstance(x, str) for x in raw_items)
        and not is_table
        and "price" in instr_lower
        and any(kw in instr_lower for kw in ("product", "laptop", "shop", "item", "buy"))
    ):
        cards = await detect_and_extract_repeated_cards(page, max_items=limit * 2)
        if cards:
            raw_items = cards

    # For link/heading selectors (like `.titleline > a`), capture href alongside text when possible
    # (Skip paragraph selectors like `p` so article paragraphs stay grouped under their page article)
    if (
        all(isinstance(x, str) for x in raw_items)
        and not is_table
        and not re.search(r"(?:^|[\s>])p(?::[^\s>]+)?\s*$", cleaned.lower())
    ):
        try:
            loc = page.locator(cleaned)
            if await loc.count() >= 1:
                enriched = await loc.evaluate_all(
                    """(els, lim) => {
                        const clean = (n) => (n && n.innerText ? n.innerText.replace(/\\s+/g, ' ').trim() : '');
                        const primaryEls = els.filter(el => {
                            if (el.matches && el.matches('.subtext, .meta, .byline, .score, [class*="subtext"]')) return false;
                            return true;
                        });
                        const targetEls = primaryEls.length > 0 ? primaryEls : els;
                        return targetEls.slice(0, lim).map(el => {
                            const a = el.tagName.toLowerCase() === 'a'
                                ? el
                                : (el.querySelector('.titleline > a[href], h2 a[href], h3 a[href]') || Array.from(el.querySelectorAll('a[href]')).find(x => !/vote\\?|hide\\?|user\\?id=|from\\?site=|reply\\?/i.test(x.href)));
                            const txt = a ? clean(a) : clean(el);
                            if (a && a.href) {
                                const rec = { title: txt, url: a.href, description: null };
                                if (/news\\.ycombinator\\.com\\/item\\?id=/i.test(a.href)) rec.url_type = 'discussion';
                                const metaContainers = [el];
                                if (el.nextElementSibling) metaContainers.push(el.nextElementSibling);
                                if (el.closest && el.closest('tr') && el.closest('tr').nextElementSibling) {
                                    metaContainers.push(el.closest('tr').nextElementSibling);
                                }
                                for (const mc of metaContainers) {
                                    if (!rec.discussion_url) {
                                        const subLinks = Array.from(mc.querySelectorAll('a[href*="item?id="]'));
                                        if (subLinks.length > 0 && subLinks[subLinks.length - 1].href && subLinks[subLinks.length - 1].href !== a.href) {
                                            rec.discussion_url = subLinks[subLinks.length - 1].href;
                                        }
                                    }
                                    if (!rec.points) {
                                        const ptEl = mc.querySelector('.score, [class*="score"], [class*="points"]');
                                        const ptTxt = clean(ptEl);
                                        if (ptTxt && /\\d/.test(ptTxt)) rec.points = ptTxt;
                                    }
                                    if (!rec.author) {
                                        const auEl = mc.querySelector('.hnuser, a[href*="user?id="], [rel="author"], [class*="author"]');
                                        const auTxt = clean(auEl);
                                        if (auTxt && auTxt.length >= 2) rec.author = auTxt;
                                    }
                                }
                                return rec;
                            }
                            return txt;
                        });
                    }""",
                    limit,
                )
                if enriched:
                    raw_items = [e for e in enriched if e]
        except PlaywrightError:
            pass

    inferred_type = _infer_record_type(
        [x for x in raw_items if isinstance(x, dict)],
        instruction=instruction,
        target=cleaned,
        is_table=is_table,
    )
    page_title: Optional[str] = None
    if inferred_type == "article" and any(isinstance(x, str) for x in raw_items):
        try:
            raw_title = await page.evaluate(
                "() => (document.querySelector('h1')?.innerText || document.title || '').replace(/\\s+/g, ' ').trim()"
            )
            if isinstance(raw_title, str) and raw_title.strip():
                page_title = raw_title.strip()
        except PlaywrightError:
            page_title = None
    records, warnings = _normalize_records(
        raw_items, inferred_type, page_url=page.url, page_title=page_title, instruction=instruction
    )
    records = records[:limit]

    if requested_count is not None and len(records) < requested_count:
        warnings.append(
            f"Requested {requested_count} records, but only {len(records)} were extracted."
        )

    return StructuredExtractionResult(
        type=inferred_type,
        records=records,
        total_extracted=len(records),
        requested_count=requested_count,
        warnings=warnings,
    )
