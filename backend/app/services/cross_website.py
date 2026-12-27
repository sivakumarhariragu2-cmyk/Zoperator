from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from app.schemas.cross_website import (
    ComparisonOutcome,
    ConflictingFieldEntry,
    CrossWebsiteComparisonReport,
    CrossWebsiteSiteResult,
    DuplicateRecordEntry,
    LowestPriceSummary,
    MissingFieldEntry,
    NormalizedComparisonRecord,
)
from app.services.dom_intelligence import _canonicalize_url_key, parse_price_and_currency

_MD_URL_RE = re.compile(
    r"""^\[[^\]]*\]\(\s*(https?://[^)\s]+)(?:\s+["'][^"']*["'])?\s*\)$""",
    re.IGNORECASE,
)
_ANGLE_URL_RE = re.compile(r"^<\s*(https?://[^>\s]+)\s*>$", re.IGNORECASE)
_RAM_RE = re.compile(r"\b(\d{1,3})\s*GB\s*(?:RAM|Memory)?\b", re.IGNORECASE)
_STORAGE_RE = re.compile(
    r"\b(\d{2,4}\s*GB|\d{1,2}\s*TB)\s*(?:ROM|Storage|SSD|Internal)?\b", re.IGNORECASE
)
_RATING_RE = re.compile(
    r"\b([0-5](?:\.\d{1,2})?)\s*(?:out\s+of\s+5|/\s*5|★|stars?)(?=\s|$|,|;|\))",
    re.IGNORECASE,
)
_NA_VALUES = frozenset({"n/a", "na", "none", "null", "unavailable", "unknown", "-", "--"})
_OBJECTIVE_STOPWORDS = frozenset(
    {
        "compare",
        "find",
        "get",
        "extract",
        "search",
        "check",
        "show",
        "list",
        "fetch",
        "across",
        "between",
        "from",
        "for",
        "with",
        "and",
        "or",
        "the",
        "a",
        "an",
        "on",
        "in",
        "of",
        "to",
        "prices",
        "price",
        "ram",
        "storage",
        "rating",
        "ratings",
        "url",
        "urls",
        "availability",
        "stock",
        "specs",
        "specifications",
        "details",
        "product",
        "products",
        "website",
        "websites",
        "site",
        "sites",
        "top",
        "best",
        "amazon",
        "flipkart",
        "croma",
        "nykaa",
        "myntra",
        "meesho",
        "ajio",
        "snapdeal",
        "tatacliq",
        "reliance",
        "reliancedigital",
    }
)
_GENERIC_BRAND_TITLES = frozenset(
    {
        "oppo",
        "samsung",
        "apple",
        "iphone",
        "sony",
        "vivo",
        "realme",
        "oneplus",
        "xiaomi",
        "redmi",
        "poco",
        "nokia",
        "motorola",
        "lg",
        "hp",
        "dell",
        "lenovo",
        "asus",
        "acer",
        "boat",
        "jbl",
        "amazon",
        "flipkart",
        "croma",
        "nykaa",
        "home",
        "shop",
        "store",
        "product",
        "products",
    }
)
_PRODUCT_QUERY_KEYS = frozenset({"pid", "id", "sku", "product_id", "item", "asin", "p"})


def _clean_optional_text(raw: Any) -> Optional[str]:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text or text.lower() in _NA_VALUES:
        return None
    return text


def is_incomplete_brand_title(title: str, website_label: str = "") -> bool:
    """Return True if a title is empty, a site name, or only a generic brand name."""
    cleaned = re.sub(r"\s+", " ", (title or "").strip())
    if not cleaned:
        return True
    low = cleaned.lower()
    if low in _NA_VALUES or low in _GENERIC_BRAND_TITLES:
        return True
    site_base = (website_label or "").split(".")[0].lower()
    if site_base and (low == website_label.lower() or low == site_base):
        return True
    words = re.findall(r"[a-z0-9]+", low)
    if len(words) <= 1 and not any(ch.isdigit() for ch in low):
        return True
    return False


_NON_PRODUCT_PATH_PREFIXES = (
    "/search",
    "/s/",
    "/brand",
    "/brands",
    "/category",
    "/categories",
    "/collection",
    "/collections",
    "/store",
    "/stores",
    "/deals",
    "/offers",
    "/help",
    "/support",
    "/cart",
    "/checkout",
    "/login",
    "/account",
)
_PRODUCT_PATH_MARKERS = (
    "/dp/",
    "/gp/product/",
    "/p/",
    "/product/",
    "/products/",
    "/pd/",
    "/ip/",
    "/item/",
    "/buy/",
)


def is_individual_product_url(url: str) -> bool:
    """Return True if url points to an individual product page rather than a homepage, search, or category/brand page."""
    cleaned = (url or "").strip()
    if not cleaned.lower().startswith(("http://", "https://")):
        return False
    parsed = urlparse(cleaned)
    if not parsed.netloc:
        return False
    path = (parsed.path or "").strip()
    path_low = path.lower().rstrip("/")
    query_low = (parsed.query or "").lower()

    if not path_low or path_low == "/":
        return any(f"{key}=" in query_low for key in _PRODUCT_QUERY_KEYS)

    # Reject explicit search endpoints (e.g., /s?k=..., /search?q=...)
    if path_low in ("/s", "/search", "/find") or any(
        path_low.startswith(prefix) for prefix in _NON_PRODUCT_PATH_PREFIXES
    ):
        return False

    if any(marker in path_low for marker in _PRODUCT_PATH_MARKERS):
        return True

    if any(f"{key}=" in query_low for key in _PRODUCT_QUERY_KEYS):
        return True

    # Single-segment paths without digits/model codes (e.g., /apple, /electronics) are brand/category pages
    segments = [seg for seg in path_low.split("/") if seg]
    if len(segments) == 1:
        seg = segments[0]
        if "-" in seg and len(seg.split("-")) >= 2:
            return True
        if any(ch.isdigit() for ch in seg) and len(seg) >= 4:
            return True
        return False

    return True


def build_cross_website_search_query(
    objective: str,
    urls: Optional[List[str]] = None,
) -> str:
    """Build a concise product search query preserving model/brand tokens from objective."""
    clean_subject = extract_clean_comparison_subject(objective, urls=urls)
    keywords = extract_product_keywords(clean_subject, urls=urls)
    if not keywords:
        return ""
    # Preserve original casing for tokens found in clean_subject
    raw_tokens = re.findall(r"[A-Za-z0-9\-]+", clean_subject)
    kw_set = set(keywords)
    ordered: List[str] = []
    seen = set()
    for tok in raw_tokens:
        norm = re.sub(r"[^a-z0-9]", "", tok.lower())
        parts = [p for p in re.findall(r"[a-z0-9]+", tok.lower()) if p in kw_set]
        if parts and norm not in seen:
            seen.add(norm)
            ordered.append(tok)
    return " ".join(ordered) if ordered else " ".join(keywords)


def extract_clean_comparison_subject(
    prompt: str,
    urls: Optional[List[str]] = None,
) -> str:
    """
    Extract only the clean product/comparison subject from a potentially
    multi-paragraph natural-language prompt, stripping retailer names and
    extraction/reporting instructions.
    """
    text = (prompt or "").strip()
    if not text:
        return ""
    if text.startswith("[Cross-Website]"):
        text = text[len("[Cross-Website]") :].strip()
    if "| URLs:" in text:
        text = text.split("| URLs:", 1)[0].strip()

    # Take the first meaningful line/sentence before instruction blocks
    first_block = ""
    for line in text.splitlines():
        cleaned_line = line.strip()
        if cleaned_line:
            first_block = cleaned_line
            break
    if not first_block:
        first_block = text

    # Split at instruction-only sentences if multiple sentences appear on line 1
    first_sentence = re.split(
        r"(?<=[.!?])\s+(?=(?:Extract|Rules?|For\s+each|Return|Do\s+not|Report|Use|Note|Complete|Verify|Only|Never|Continue)\b)",
        first_block,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0].strip()

    # Remove explicit URLs
    subject = re.sub(r"https?://\S+", " ", first_sentence, flags=re.IGNORECASE)

    # Cut off trailing "across / between / on / from <retailers/websites>" clause
    retailer_pattern = "|".join(
        sorted((re.escape(n) for n in _RETAIL_SITE_NAMES), key=len, reverse=True)
    )
    subject = re.split(
        rf"\s+\b(?:across|between|versus|vs\.?)\b\s+.*$|\s+\b(?:on|from)\b\s+(?:these\s+websites|websites|sites|retailers|{retailer_pattern})\b.*$",
        subject,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0].strip()

    # Strip leading action/comparison verbs
    subject = re.sub(
        r"^(?:please\s+)?(?:compare|comparison\s+of|find|get|check|search(?:\s+for)?|fetch|extract|show|list)\s+(?:the\s+)?(?:prices?\s+(?:of|for)\s+|details\s+(?:of|for)\s+)?",
        "",
        subject,
        flags=re.IGNORECASE,
    ).strip()

    # Strip trailing generic nouns like "prices", "price", "specs", "details"
    subject = re.sub(
        r"\s+\b(?:prices?|specs|specifications|details|ratings?|availability)\b\s*[:.]*$",
        "",
        subject,
        flags=re.IGNORECASE,
    ).strip()

    # Remove any leftover retailer names (e.g., "Amazon India")
    subject = re.sub(
        rf"\b(?:{retailer_pattern})(?:\s+india)?\b",
        " ",
        subject,
        flags=re.IGNORECASE,
    )

    # Preserve alphanumeric model/variant/color tokens and hyphens, strip wrapper punctuation
    subject = re.sub(r"[(),:;\[\]\"'!?]+", " ", subject)
    subject = re.sub(r"\s+", " ", subject).strip(" .-/")
    return subject or first_block


def extract_product_keywords(
    objective: str,
    urls: Optional[List[str]] = None,
) -> List[str]:
    """Extract meaningful product keywords from a Cross-Website comparison objective."""
    clean_subject = extract_clean_comparison_subject(objective, urls=urls)
    site_tokens = set()
    for u in urls or []:
        host = site_label_from_url(u)
        for part in host.split("."):
            if len(part) >= 2:
                site_tokens.add(part.lower())

    keywords: List[str] = []
    seen = set()
    for tok in re.findall(r"[a-z0-9]+", clean_subject.lower()):
        if tok in _OBJECTIVE_STOPWORDS or tok in site_tokens:
            continue
        if len(tok) <= 1 and not tok.isdigit():
            continue
        if tok not in seen:
            seen.add(tok)
            keywords.append(tok)
    return keywords


_VARIANT_REQUIRED_TOKENS = frozenset(
    {
        "black",
        "white",
        "blue",
        "red",
        "green",
        "yellow",
        "pink",
        "purple",
        "gold",
        "silver",
        "titanium",
        "starlight",
        "midnight",
        "pro",
        "plus",
        "max",
        "ultra",
        "mini",
        "fe",
    }
)
_MODEL_MODIFIER_TOKENS = frozenset({"pro", "plus", "max", "ultra", "mini", "fe", "lite", "edge"})
_GENERIC_CATEGORY_TOKENS = frozenset(
    {
        "men",
        "mens",
        "women",
        "womens",
        "kids",
        "boys",
        "girls",
        "unisex",
        "running",
        "walking",
        "training",
        "sports",
        "casual",
        "shoes",
        "shoe",
        "sneakers",
        "smartphone",
        "smartphones",
        "mobile",
        "phone",
        "phones",
        "laptop",
        "laptops",
        "tablet",
        "tablets",
        "watch",
        "watches",
        "headphones",
        "earbuds",
        "camera",
        "tv",
        "television",
        "5g",
        "4g",
        "ai",
        "edition",
        "new",
        "latest",
        "for",
    }
)
_PLUS_SUFFIX_RE = re.compile(r"\b([a-z0-9]+)\+(?=\s|$|,|\)|/)", re.IGNORECASE)
_SPEC_PLUS_ALLOWLIST = frozenset({"qhd", "fhd", "uhd", "hd", "hdr", "hdr10", "amoled", "oled", "ltpo"})


def record_matches_product_keywords(
    raw_record: Dict[str, Any],
    keywords: List[str],
) -> bool:
    """Return True if the extracted record matches the requested product keywords and exact model tier."""
    if not keywords:
        return True
    parts: List[str] = []
    for k in (
        "full_title",
        "product_title",
        "title",
        "headline",
        "article_title",
        "name",
        "description",
        "summary",
    ):
        val = str(raw_record.get(k) or "").strip()
        if val:
            parts.append(val)
    for k in ("url", "product_url"):
        val = str(raw_record.get(k) or "").split("?", 1)[0].strip()
        if val:
            parts.append(val)
    haystack = " ".join(parts).lower()
    haystack_norm = re.sub(r"(\d)[\s\-]+(gb|tb|mb)\b", r"\1\2", haystack)
    haystack_tokens = set(re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", haystack_norm))
    kw_set = set(keywords)

    # Reject '+' model variants (e.g. 'S24+', '15+', 'Pro+') unless 'plus' was requested;
    # allow display/spec terms like 'QHD+', 'FHD+', 'HDR10+'.
    if "plus" not in kw_set:
        for plus_m in _PLUS_SUFFIX_RE.finditer(haystack):
            base = plus_m.group(1).lower()
            if base in _SPEC_PLUS_ALLOWLIST:
                continue
            if any(ch.isdigit() for ch in base) or base in kw_set or base in _MODEL_MODIFIER_TOKENS:
                return False

    # Reject unrequested model-tier modifiers (e.g. Plus, Ultra, FE, Pro, Max, Mini)
    for mod in _MODEL_MODIFIER_TOKENS:
        if mod in haystack_tokens and mod not in kw_set:
            return False

    digit_keywords = [k for k in keywords if any(ch.isdigit() for ch in k)]
    alpha_keywords = [k for k in keywords if not any(ch.isdigit() for ch in k)]

    for dk in digit_keywords:
        if dk not in haystack_tokens:
            if dk.isdigit() or len(dk) <= 3:
                return False
            if dk not in haystack_norm:
                return False

    for vk in alpha_keywords:
        if vk in _VARIANT_REQUIRED_TOKENS and vk not in haystack_tokens:
            return False

    # Enforce exact model identity: every non-generic brand/model alpha token
    # (e.g., 'nike', 'revolution') must appear in the candidate title/URL.
    model_alpha_keywords = [
        ak for ak in alpha_keywords if ak not in _GENERIC_CATEGORY_TOKENS
    ]
    for mk in model_alpha_keywords:
        if mk not in haystack_tokens and mk not in haystack_norm:
            return False

    if alpha_keywords:
        matched_alpha = sum(
            1
            for ak in alpha_keywords
            if ak in haystack_tokens or ak in haystack_norm
        )
        required_alpha = len(alpha_keywords) if len(alpha_keywords) <= 2 else max(2, (len(alpha_keywords) + 1) // 2)
        if matched_alpha < required_alpha:
            return False

    return True


def score_product_candidate(title: str, url: str, keywords: List[str]) -> int:
    """Rank matching product candidates, preferring exact model/variant without extra modifiers."""
    path_only = (url or "").split("?", 1)[0].lower()
    combined = re.sub(r"(\d)\s+(gb|tb|mb)\b", r"\1\2", f"{title} {path_only}".lower())
    tokens = set(re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", combined))
    kw_set = set(keywords or [])

    score = len(title or "")
    if any(m in path_only for m in ("/dp/", "/gp/product/", "/p/", "/product/")):
        score += 500
    for kw in kw_set:
        if kw in tokens:
            score += 100
    for mod in _MODEL_MODIFIER_TOKENS:
        if mod in tokens and mod not in kw_set:
            score -= 300
    return score


def filter_relevant_cross_website_records(
    raw_records: List[Dict[str, Any]],
    *,
    objective: str,
    website_url: str,
    urls: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """
    Filter raw extracted records to keep only relevant products with complete
    titles and individual product URLs.
    """
    keywords = extract_product_keywords(objective, urls=urls)
    label = site_label_from_url(website_url)
    kept: List[Dict[str, Any]] = []
    for rec in raw_records:
        if not isinstance(rec, dict):
            continue
        title = str(
            rec.get("full_title")
            or rec.get("product_title")
            or rec.get("title")
            or rec.get("headline")
            or rec.get("article_title")
            or rec.get("name")
            or ""
        ).strip()
        if is_incomplete_brand_title(title, website_label=label):
            continue
        raw_url = str(
            rec.get("product_url")
            or rec.get("url")
            or rec.get("link")
            or rec.get("href")
            or ""
        ).strip()
        if not is_individual_product_url(raw_url):
            continue
        if not record_matches_product_keywords(rec, keywords):
            continue
        kept.append(rec)
    return kept


KNOWN_WEBSITE_URLS: Dict[str, str] = {
    "flipkart": "https://www.flipkart.com/",
    "flipkart.com": "https://www.flipkart.com/",
    "amazon": "https://www.amazon.in/",
    "amazon.in": "https://www.amazon.in/",
    "amazon.com": "https://www.amazon.com/",
    "nykaa": "https://www.nykaa.com/",
    "nykaa.com": "https://www.nykaa.com/",
    "croma": "https://www.croma.com/",
    "croma.com": "https://www.croma.com/",
    "myntra": "https://www.myntra.com/",
    "myntra.com": "https://www.myntra.com/",
    "meesho": "https://www.meesho.com/",
    "meesho.com": "https://www.meesho.com/",
    "ajio": "https://www.ajio.com/",
    "ajio.com": "https://www.ajio.com/",
    "snapdeal": "https://www.snapdeal.com/",
    "snapdeal.com": "https://www.snapdeal.com/",
    "tatacliq": "https://www.tatacliq.com/",
    "tata cliq": "https://www.tatacliq.com/",
    "tatacliq.com": "https://www.tatacliq.com/",
    "reliancedigital": "https://www.reliancedigital.in/",
    "reliance digital": "https://www.reliancedigital.in/",
    "reliancedigital.in": "https://www.reliancedigital.in/",
    "jiomart": "https://www.jiomart.com/",
    "jiomart.com": "https://www.jiomart.com/",
    "bigbasket": "https://www.bigbasket.com/",
    "bigbasket.com": "https://www.bigbasket.com/",
    "blinkit": "https://blinkit.com/",
    "blinkit.com": "https://blinkit.com/",
    "zepto": "https://www.zeptonow.com/",
    "zeptonow.com": "https://www.zeptonow.com/",
    "vijaysales": "https://www.vijaysales.com/",
    "vijay sales": "https://www.vijaysales.com/",
    "vijaysales.com": "https://www.vijaysales.com/",
    "ebay": "https://www.ebay.com/",
    "ebay.com": "https://www.ebay.com/",
    "walmart": "https://www.walmart.com/",
    "walmart.com": "https://www.walmart.com/",
    "bestbuy": "https://www.bestbuy.com/",
    "best buy": "https://www.bestbuy.com/",
    "bestbuy.com": "https://www.bestbuy.com/",
    "wikipedia": "https://www.wikipedia.org/",
    "wikipedia.org": "https://www.wikipedia.org/",
    "hacker news": "https://news.ycombinator.com/",
    "hackernews": "https://news.ycombinator.com/",
}


def normalize_cross_website_url(raw: str) -> str:
    """Normalize plain URLs, Markdown/angle-bracket URLs, or known website names."""
    text = (raw or "").strip()
    md = _MD_URL_RE.match(text)
    if md:
        text = md.group(1).strip()
    else:
        ang = _ANGLE_URL_RE.match(text)
        if ang:
            text = ang.group(1).strip()
    if not text:
        return ""
    if "://" not in text:
        lookup = re.sub(r"\s+", " ", text.lower()).strip().rstrip("/")
        if lookup.startswith("www."):
            lookup = lookup[4:]
        if lookup in KNOWN_WEBSITE_URLS:
            return KNOWN_WEBSITE_URLS[lookup]
    return text


def _cross_website_dedup_key(url: str) -> str:
    parsed = urlparse(url)
    host = (parsed.netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]
    path = (parsed.path or "").rstrip("/")
    query = f"?{parsed.query}" if parsed.query else ""
    return f"{host}{path}{query}"


_RETAIL_SITE_NAMES = frozenset(
    {
        "flipkart",
        "amazon",
        "nykaa",
        "croma",
        "myntra",
        "meesho",
        "ajio",
        "snapdeal",
        "tatacliq",
        "tata cliq",
        "reliancedigital",
        "reliance digital",
        "jiomart",
        "bigbasket",
        "blinkit",
        "zepto",
        "vijaysales",
        "vijay sales",
        "ebay",
        "walmart",
        "bestbuy",
        "best buy",
    }
)


def extract_retail_urls_from_prompt(prompt: str) -> List[str]:
    """Extract explicit HTTP/HTTPS URLs and known retailer names from a natural-language prompt."""
    text = (prompt or "").strip()
    if not text:
        return []
    found: List[str] = []
    seen = set()

    for raw_url in re.findall(r"https?://[^\s<>\"]+", text, re.IGNORECASE):
        cleaned = raw_url.rstrip(".,;:)")
        key = _cross_website_dedup_key(cleaned)
        if key and key not in seen:
            seen.add(key)
            found.append(cleaned)

    low = text.lower()
    # Sort longer names first (e.g. 'tata cliq', 'reliance digital', 'vijay sales')
    for name in sorted(_RETAIL_SITE_NAMES, key=len, reverse=True):
        if re.search(rf"\b{re.escape(name)}\b", low):
            resolved = KNOWN_WEBSITE_URLS.get(name)
            if resolved:
                key = _cross_website_dedup_key(resolved)
                if key not in seen:
                    seen.add(key)
                    found.append(resolved)
    return found


def detect_cross_website_intent(
    prompt: str,
    *,
    mode: Optional[str] = None,
    structured_results: Optional[Any] = None,
) -> Optional[Tuple[str, List[str]]]:
    """
    Detect whether a task prompt/mode represents a Cross-Website comparison request.
    Returns (objective, resolved_urls) if at least 2 distinct comparison websites are
    identified, else None.
    """
    text = (prompt or "").strip()
    low = text.lower()
    explicit_cw = (
        (mode or "").strip().lower() == "cross_website"
        or text.startswith("[Cross-Website]")
        or (isinstance(structured_results, dict) and "cross_website_report" in structured_results)
    )

    urls: List[str] = []
    objective = text
    if isinstance(structured_results, dict) and isinstance(structured_results.get("cross_website_report"), dict):
        rep = structured_results["cross_website_report"]
        objective = str(rep.get("objective") or "").strip() or objective
        if isinstance(rep.get("urls"), list):
            urls = [str(u).strip() for u in rep["urls"] if str(u).strip()]

    if not urls and "| URLs:" in text:
        obj_part, urls_part = text.split("| URLs:", 1)
        objective = obj_part.replace("[Cross-Website]", "").strip() or objective
        urls = [u.strip() for u in urls_part.split(",") if u.strip()]

    if not urls:
        urls = extract_retail_urls_from_prompt(text)

    if explicit_cw and len(urls) >= 2:
        clean_obj = extract_clean_comparison_subject(objective, urls=urls)
        return clean_obj, urls

    has_comparison_cue = bool(
        re.search(r"\b(?:compare|comparison|across|versus|vs\.?|between)\b", low)
    )
    if has_comparison_cue and len(urls) >= 2:
        clean_obj = extract_clean_comparison_subject(objective, urls=urls)
        return clean_obj, urls

    return None


def validate_cross_website_urls(urls: List[str]) -> List[str]:
    """Resolve known website names, validate HTTP/HTTPS URLs, and deduplicate domains."""
    cleaned: List[str] = []
    seen = set()
    for raw in urls:
        norm = normalize_cross_website_url(raw)
        if not norm:
            continue
        if "://" not in norm:
            raise ValueError(
                f"Unknown website '{raw}'. Please provide the full URL (starting with https:// or http://) for this website."
            )
        parsed = urlparse(norm)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
            raise ValueError(f"Invalid website URL: '{raw}'. Only http:// and https:// URLs are supported.")
        key = _cross_website_dedup_key(norm)
        if key not in seen:
            seen.add(key)
            cleaned.append(norm)
    if len(cleaned) < 2:
        raise ValueError("Please provide at least 2 distinct valid websites or URLs to compare.")
    return cleaned


def site_label_from_url(url: str) -> str:
    """Derive a readable website label (e.g. 'amazon.in', 'flipkart.com') from a URL."""
    host = (urlparse(url).netloc or url).lower()
    if host.startswith("www."):
        host = host[4:]
    return host or url


def _format_inr_amount(num_str: str) -> str:
    try:
        val = float(num_str)
    except ValueError:
        return f"₹{num_str}"
    if val.is_integer():
        s = str(int(val))
        if len(s) <= 3:
            return f"₹{s}"
        last3 = s[-3:]
        rest = s[:-3]
        parts = []
        while len(rest) > 2:
            parts.append(rest[-2:])
            rest = rest[:-2]
        if rest:
            parts.append(rest)
        return "₹" + ",".join(reversed(parts)) + "," + last3
    return f"₹{val:,.2f}"


def normalize_memory_unit(raw: Any) -> Optional[str]:
    """Normalize RAM/storage strings such as '8GB' or '8 gb' -> '8 GB'."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    m = re.search(r"(\d+(?:\.\d+)?)\s*(GB|TB|MB)\b", text, re.IGNORECASE)
    if m:
        return f"{m.group(1)} {m.group(2).upper()}"
    return text


def normalize_rating_value(raw: Any) -> Optional[str]:
    """Normalize rating strings such as '4.5 out of 5 stars 191' or '4.3/5' -> '4.5 / 5'."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    m = _RATING_RE.search(text)
    if m:
        return f"{m.group(1)} / 5"
    if re.fullmatch(r"[0-5](?:\.\d{1,2})?", text):
        return f"{text} / 5"
    return text


def normalize_review_count(raw_review: Any, raw_rating: Any = None) -> Optional[int]:
    """
    Extract integer review/rating count without converting missing values into 0.
    Handles e.g. '(6,168)', '1,234 Ratings & 56 Reviews', and trailing counts in
    rating strings like '4.5 out of 5 stars 191'.
    """
    def _extract_positive_int(text: str) -> Optional[int]:
        if re.search(r"\b(?:no|0)\s+customer\s+reviews?\b", text, re.IGNORECASE):
            return None
        m = re.search(r"([0-9][0-9,]*)", text)
        if not m:
            return None
        try:
            val = int(m.group(1).replace(",", ""))
            return val if val > 0 else None
        except ValueError:
            return None

    if raw_review is not None:
        txt = str(raw_review).strip()
        if txt and txt.lower() not in _NA_VALUES:
            parsed = _extract_positive_int(txt)
            if parsed is not None:
                return parsed

    if raw_rating is not None:
        r_txt = str(raw_rating).strip()
        trailing_m = re.search(
            r"(?:out\s+of\s+5(?:\s+stars?)?|stars?|/\s*5)\s+([0-9][0-9,]*)\b",
            r_txt,
            re.IGNORECASE,
        )
        if trailing_m:
            try:
                val = int(trailing_m.group(1).replace(",", ""))
                return val if val > 0 else None
            except ValueError:
                return None

    return None


def calculate_discount_percent(
    parsed_price: Optional[str],
    parsed_mrp: Optional[str],
) -> Optional[str]:
    """Calculate discount percentage only when both selling price and MRP are valid and MRP > price."""
    if not parsed_price or not parsed_mrp:
        return None
    p_num_s, _ = parse_price_and_currency(parsed_price)
    m_num_s, _ = parse_price_and_currency(parsed_mrp)
    if not p_num_s or not m_num_s:
        return None
    try:
        p_val = float(p_num_s)
        m_val = float(m_num_s)
    except ValueError:
        return None
    if p_val <= 0 or m_val <= 0 or m_val <= p_val:
        return None
    pct = round(((m_val - p_val) / m_val) * 100)
    return f"{pct}%" if pct > 0 else None


def normalize_price_value(raw_price: Any, raw_currency: Any = None) -> Optional[str]:
    """Normalize price and currency while rejecting non-numeric strings and never inventing values."""
    if raw_price is None:
        return None
    text = str(raw_price).strip()
    if not text or text.lower() in _NA_VALUES:
        return None
    num_str, inferred_curr = parse_price_and_currency(text)
    if not num_str:
        return None
    try:
        if float(num_str) <= 0:
            return None
    except ValueError:
        return None
    currency = (str(raw_currency).strip().upper() if raw_currency else inferred_curr) or ""
    if currency == "INR" or "₹" in text or re.search(r"\bRs\.?\b", text, re.IGNORECASE):
        return _format_inr_amount(num_str)
    if currency == "USD" or "$" in text:
        return f"${num_str}"
    if currency == "EUR" or "€" in text:
        return f"€{num_str}"
    if currency:
        return f"{currency} {num_str}"
    return num_str


def normalize_record_fields(
    raw_record: Dict[str, Any],
    website_url: str,
    requested_fields: Optional[List[str]] = None,
) -> NormalizedComparisonRecord:
    """
    Convert a raw extracted dict into separated original_values and normalized_values.
    Never invents missing values.
    """
    label = site_label_from_url(website_url)
    original: Dict[str, Any] = {}
    normalized: Dict[str, Any] = {}

    title = str(
        raw_record.get("full_title")
        or raw_record.get("product_title")
        or raw_record.get("title")
        or raw_record.get("headline")
        or raw_record.get("article_title")
        or raw_record.get("name")
        or ""
    ).strip()
    if title:
        original["title"] = title
        normalized["title"] = title

    raw_url = str(
        raw_record.get("product_url")
        or raw_record.get("url")
        or raw_record.get("link")
        or raw_record.get("href")
        or ""
    ).strip()
    record_url = raw_url if is_individual_product_url(raw_url) else None
    original["url"] = raw_url or None
    normalized["url"] = record_url

    desc_text = str(raw_record.get("description") or raw_record.get("summary") or "").strip()
    if desc_text:
        original["description"] = desc_text

    # Price
    raw_price = _clean_optional_text(raw_record.get("price"))
    raw_currency = raw_record.get("currency")
    parsed_price = normalize_price_value(raw_price, raw_currency) if raw_price is not None else None
    if parsed_price is not None:
        original["price"] = raw_price
        normalized["price"] = parsed_price
    else:
        normalized["price"] = None

    # MRP
    raw_mrp = _clean_optional_text(
        raw_record.get("mrp")
        or raw_record.get("original_price")
        or raw_record.get("list_price")
    )
    parsed_mrp = normalize_price_value(raw_mrp, raw_currency) if raw_mrp is not None else None
    if parsed_mrp is not None:
        original["mrp"] = raw_mrp
        normalized["mrp"] = parsed_mrp
    else:
        normalized["mrp"] = None

    # RAM
    raw_ram = _clean_optional_text(raw_record.get("ram"))
    if not raw_ram and desc_text:
        ram_m = _RAM_RE.search(desc_text)
        if ram_m:
            raw_ram = f"{ram_m.group(1)} GB"
    if raw_ram is not None:
        original["ram"] = raw_ram
        normalized["ram"] = normalize_memory_unit(raw_ram)

    # Storage
    raw_storage = _clean_optional_text(raw_record.get("storage") or raw_record.get("rom"))
    if not raw_storage and desc_text:
        # Look for storage sizes >= 32 GB or TB
        for st_m in _STORAGE_RE.finditer(desc_text):
            val_str = st_m.group(1).upper()
            if "TB" in val_str or int(re.match(r"\d+", val_str).group(0)) >= 32:
                raw_storage = val_str
                break
    if raw_storage is not None:
        original["storage"] = raw_storage
        normalized["storage"] = normalize_memory_unit(raw_storage)

    # Rating
    raw_rating = _clean_optional_text(raw_record.get("rating"))
    if not raw_rating and desc_text:
        rat_m = _RATING_RE.search(desc_text)
        if rat_m:
            raw_rating = rat_m.group(0)
    if raw_rating is not None:
        original["rating"] = raw_rating
        normalized["rating"] = normalize_rating_value(raw_rating)
    else:
        normalized["rating"] = None

    # Review Count (extract from raw review_count or trailing count in rating string)
    raw_review = _clean_optional_text(
        raw_record.get("review_count")
        or raw_record.get("reviews_count")
        or raw_record.get("rating_count")
    )
    if raw_review is not None:
        original["review_count"] = raw_review
    parsed_review_count = normalize_review_count(raw_review, raw_rating)
    if parsed_review_count is not None or (
        requested_fields and any(f.strip().lower() == "review_count" for f in requested_fields)
    ):
        normalized["review_count"] = parsed_review_count

    # Discount (calculate only when selling price and MRP are valid and MRP > price)
    raw_discount = _clean_optional_text(raw_record.get("discount"))
    if raw_discount is not None:
        original["discount"] = raw_discount
    computed_discount = raw_discount or calculate_discount_percent(
        normalized.get("price"), normalized.get("mrp")
    )
    if computed_discount is not None or (
        requested_fields and any(f.strip().lower() == "discount" for f in requested_fields)
    ):
        normalized["discount"] = computed_discount

    # Extraction timestamp
    ts = raw_record.get("timestamp") or raw_record.get("extraction_timestamp")
    normalized["extraction_timestamp"] = (
        str(ts).strip() if ts else datetime.now(timezone.utc).isoformat()
    )

    # Availability
    raw_avail = raw_record.get("availability")
    if raw_avail is None:
        raw_avail = raw_record.get("stock")
    if raw_avail is None and "in_stock" in raw_record and raw_record.get("in_stock") is not None:
        raw_avail = "In Stock" if bool(raw_record.get("in_stock")) else "Out of Stock"
    cleaned_avail = _clean_optional_text(raw_avail)
    if cleaned_avail is not None:
        original["availability"] = cleaned_avail
        normalized["availability"] = cleaned_avail
    else:
        normalized["availability"] = None

    # Any extra requested fields present on raw_record
    for req_f in requested_fields or []:
        fk = req_f.strip().lower()
        if not fk or fk in normalized:
            continue
        for rk, rv in raw_record.items():
            if rk.strip().lower() == fk and rv is not None and str(rv).strip():
                original[fk] = rv
                normalized[fk] = str(rv).strip()
                break

    return NormalizedComparisonRecord(
        website_url=website_url,
        website_label=label,
        record_url=record_url,
        original_values=original,
        normalized_values=normalized,
    )


def build_comparison_report(
    task_id: str,
    objective: str,
    urls: List[str],
    site_results: List[CrossWebsiteSiteResult],
    requested_fields: Optional[List[str]] = None,
) -> CrossWebsiteComparisonReport:
    """Detect duplicates, missing values, and conflicting values across websites."""
    # Determine comparison fields
    default_order = ["title", "price", "mrp", "ram", "storage", "rating", "availability", "url"]
    fields: List[str] = []
    for f in (requested_fields or []):
        fk = f.strip().lower()
        if fk and fk not in fields:
            fields.append(fk)
    for sr in site_results:
        for rec in sr.records:
            for k, v in rec.normalized_values.items():
                if v is not None and k not in fields:
                    fields.append(k)
    if not fields:
        fields = [f for f in default_order if f != "url"] + ["url"]
    else:
        # Sort standard fields nicely while keeping custom fields
        ordered = [f for f in default_order if f in fields]
        extras = [f for f in fields if f not in ordered]
        fields = ordered + extras

    # Duplicate detection across all records (by canonical URL or normalized title+price)
    seen_keys: Dict[str, str] = {}
    duplicates: List[DuplicateRecordEntry] = []
    for sr in site_results:
        for rec in sr.records:
            title_val = str(rec.normalized_values.get("title") or "").strip()
            rec_url = str(rec.record_url or "").strip()
            dedup_key = ""
            if rec_url and rec_url != sr.website_url:
                dedup_key = _canonicalize_url_key(rec_url)
            elif title_val:
                dedup_key = f"title:{title_val.lower()}|price:{str(rec.normalized_values.get('price') or '').lower()}"
            if dedup_key:
                if dedup_key in seen_keys:
                    rec.is_duplicate = True
                    duplicates.append(
                        DuplicateRecordEntry(
                            website_url=sr.website_url,
                            website_label=sr.website_label,
                            title=title_val or "(untitled)",
                            record_url=rec.record_url,
                            duplicate_of_site=seen_keys[dedup_key],
                        )
                    )
                else:
                    seen_keys[dedup_key] = sr.website_label

    # Missing & conflicting values across succeeded websites (comparing primary non-duplicate record per site)
    missing_values: List[MissingFieldEntry] = []
    conflicting_values: List[ConflictingFieldEntry] = []
    comparison_rows: List[Dict[str, Any]] = []

    primary_by_site: Dict[str, Optional[NormalizedComparisonRecord]] = {}
    for sr in site_results:
        non_dup = [r for r in sr.records if not r.is_duplicate]
        primary_by_site[sr.website_label] = non_dup[0] if non_dup else (sr.records[0] if sr.records else None)

    for field in fields:
        row: Dict[str, Any] = {"field": field, "values": {}, "originals": {}, "hasConflict": False}
        distinct_non_null: Dict[str, str] = {}
        for sr in site_results:
            prim = primary_by_site.get(sr.website_label)
            val = prim.normalized_values.get(field) if prim else None
            orig = prim.original_values.get(field) if prim else None
            row["values"][sr.website_label] = val
            row["originals"][sr.website_label] = orig
            if sr.status == "completed" and (val is None or str(val).strip() == ""):
                missing_values.append(
                    MissingFieldEntry(
                        website_url=sr.website_url,
                        website_label=sr.website_label,
                        field=field,
                        reason="missing_field",
                    )
                )
            elif sr.status != "completed":
                missing_values.append(
                    MissingFieldEntry(
                        website_url=sr.website_url,
                        website_label=sr.website_label,
                        field=field,
                        reason="retailer_blocked" if sr.status == "blocked" else "retailer_unavailable",
                    )
                )
            elif val is not None and str(val).strip():
                distinct_non_null[sr.website_label] = str(val).strip()

        if field != "url" and len(set(distinct_non_null.values())) > 1:
            row["hasConflict"] = True
            conflicting_values.append(
                ConflictingFieldEntry(field=field, values_by_site=distinct_non_null)
            )
        comparison_rows.append(row)

    attempted_count = len(site_results)
    succeeded = sum(1 for sr in site_results if sr.status == "completed")
    blocked_count = sum(1 for sr in site_results if sr.status == "blocked")
    failed_count = sum(1 for sr in site_results if sr.status in ("not_found", "failed"))
    unavailable_retailers = [sr.website_label for sr in site_results if sr.status != "completed"]
    if succeeded == len(site_results) and succeeded > 0:
        outcome: ComparisonOutcome = "success"
    elif succeeded > 0:
        outcome = "partial_success"
    else:
        outcome = "failed"

    # Lowest-price calculation using ONLY completed matching product records
    valid_price_candidates: List[Tuple[float, CrossWebsiteSiteResult, str]] = []
    for sr in site_results:
        if sr.status != "completed":
            continue
        prim = primary_by_site.get(sr.website_label)
        if not prim:
            continue
        p_val = prim.normalized_values.get("price")
        if p_val is None:
            continue
        num_str, _ = parse_price_and_currency(str(p_val))
        if not num_str:
            continue
        try:
            num_float = float(num_str)
        except ValueError:
            continue
        if num_float > 0:
            valid_price_candidates.append((num_float, sr, str(p_val)))

    lowest_price_summary: Optional[LowestPriceSummary] = None
    if valid_price_candidates:
        valid_price_candidates.sort(key=lambda item: item[0])
        best_num, best_sr, best_price_str = valid_price_candidates[0]
        valid_count = len(valid_price_candidates)
        total_sites = len(site_results)
        if valid_count == 1:
            lowest_price_summary = LowestPriceSummary(
                website_label=best_sr.website_label,
                website_url=best_sr.website_url,
                price=best_price_str,
                numeric_price=best_num,
                valid_price_count=1,
                is_confirmed_cheapest_overall=False,
                label=(
                    f"Lowest observed price: {best_price_str} on {best_sr.website_label} "
                    "(only 1 retailer had a valid price; not a confirmed cheapest retailer overall)"
                ),
            )
        else:
            confirmed = valid_count == total_sites
            lowest_price_summary = LowestPriceSummary(
                website_label=best_sr.website_label,
                website_url=best_sr.website_url,
                price=best_price_str,
                numeric_price=best_num,
                valid_price_count=valid_count,
                is_confirmed_cheapest_overall=confirmed,
                label=(
                    f"Lowest price: {best_price_str} on {best_sr.website_label}"
                    if confirmed
                    else f"Lowest observed price: {best_price_str} on {best_sr.website_label} ({valid_count} of {total_sites} retailers extracted)"
                ),
            )

    return CrossWebsiteComparisonReport(
        task_id=task_id,
        objective=objective,
        outcome=outcome,
        urls=urls,
        fields=fields,
        site_results=site_results,
        comparison_rows=comparison_rows,
        missing_values=missing_values,
        conflicting_values=conflicting_values,
        duplicates=duplicates,
        lowest_price=lowest_price_summary,
        attempted_count=attempted_count,
        successful_count=succeeded,
        blocked_count=blocked_count,
        failed_count=failed_count,
        unavailable_retailers=unavailable_retailers,
        created_at=datetime.now(timezone.utc),
    )
