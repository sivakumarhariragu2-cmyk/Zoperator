/**
 * Z-Operator Content Script — Allowlisted DOM Action Executor
 *
 * Security rules:
 * - Never executes arbitrary JS strings (no eval / new Function).
 * - Never reads password/OTP field values or document.cookie.
 * - Detects mandatory login walls and CAPTCHA/anti-bot gates without bypassing them.
 */

const ALLOWLIST = new Set([
  "read_page",
  "find_element",
  "click",
  "type",
  "submit",
  "scroll",
  "wait",
  "extract",
  "verify",
  "check_auth",
]);

function isVisible(el) {
  if (!el) return false;
  const st = window.getComputedStyle(el);
  if (st.display === "none" || st.visibility === "hidden" || st.opacity === "0") return false;
  const r = el.getBoundingClientRect();
  return r.width > 0 && r.height > 0;
}

function cleanText(el) {
  return el && el.innerText ? el.innerText.replace(/\s+/g, " ").trim() : "";
}

function capturePageDiagnostics() {
  const cards = Array.from(
    document.querySelectorAll('div[data-component-type="s-search-result"], .s-main-slot .s-result-item')
  );
  const visibleCards = cards.filter(isVisible).length;
  const rawHtml = (document.documentElement && document.documentElement.outerHTML) || "";
  const redactedHtml = rawHtml
    .replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, "<script>[REDACTED]</script>")
    .replace(/<input[^>]*type=["']password["'][^>]*>/gi, '<input type="password" value="[REDACTED]">')
    .replace(/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g, "[REDACTED_EMAIL]");
  return {
    url: window.location.href || "",
    title: document.title || "",
    readyState: document.readyState || "",
    totalCards: cards.length,
    visibleCards,
    html: redactedHtml.slice(0, 100000),
  };
}

function detectCaptchaOrAntibot() {
  const url = (window.location.href || "").toLowerCase();
  const title = (document.title || "").toLowerCase();
  const body = ((document.body && document.body.innerText) || "").slice(0, 2500).toLowerCase();
  if (
    url.includes("/errors/validatecaptcha") ||
    title.includes("robot check") ||
    body.includes("enter the characters you see below") ||
    body.includes("sorry, we just need to make sure you're not a robot") ||
    body.includes("verify you are human") ||
    document.querySelector('form[action*="validateCaptcha"], iframe[src*="recaptcha"], iframe[src*="turnstile"], .g-recaptcha')
  ) {
    return "CAPTCHA or anti-bot verification detected on page.";
  }
  return null;
}

function detectMandatoryLogin(expectedTarget = "") {
  const url = (window.location.href || "").trim();
  const lowUrl = url.toLowerCase();
  const pwdInputs = Array.from(document.querySelectorAll('input[type="password"]')).filter(isVisible);
  const otpInputs = Array.from(
    document.querySelectorAll(
      'input[autocomplete="one-time-code"], input[name*="otp" i], input[id*="otp" i], input[placeholder*="otp" i]'
    )
  ).filter(isVisible);

  const isAuthUrl = /\/(?:ap\/signin|signin|login|auth|oauth|sso|verify|checkpoint)\b/i.test(lowUrl);
  const hasSearchOrProducts =
    document.querySelectorAll(
      'input[type="search"], #twotabsearchtextbox, div[data-component-type="s-search-result"], div[data-id]'
    ).length > 0;

  let targetAccessible = false;
  if (expectedTarget && !expectedTarget.startsWith("http")) {
    try {
      const el = document.querySelector(expectedTarget);
      if (el && isVisible(el)) targetAccessible = true;
    } catch {
      // non-CSS target description
    }
  }

  if (targetAccessible && !isAuthUrl) return null;
  if (hasSearchOrProducts && !isAuthUrl && pwdInputs.length === 0 && otpInputs.length === 0) return null;

  const body = ((document.body && document.body.innerText) || "").slice(0, 2500).toLowerCase();
  const explicitPrompt =
    body.includes("sign in to continue") ||
    body.includes("please sign in") ||
    body.includes("log in to continue") ||
    body.includes("enter the otp") ||
    body.includes("enter verification code");

  if ((pwdInputs.length > 0 || otpInputs.length > 0) && (isAuthUrl || explicitPrompt || !hasSearchOrProducts)) {
    const kind = otpInputs.length > 0 ? "OTP / verification" : "sign-in";
    return `Login Required: please complete ${kind} directly in Chrome at '${url}'.`;
  }
  if (explicitPrompt && isAuthUrl) {
    return `Login Required: authentication required at '${url}'.`;
  }
  return null;
}

function findElementByTarget(target) {
  const raw = (target || "").trim();
  if (!raw) return null;

  // 1. Try direct CSS selector if plausible
  if (/^[#.\[\w:-]/.test(raw) && !raw.includes(" ")) {
    try {
      const el = document.querySelector(raw);
      if (el && isVisible(el)) return el;
    } catch {
      // fall through
    }
  }

  // 2. Common search input heuristics
  const low = raw.toLowerCase();
  if (low.includes("search") || low.includes("twotabsearchtextbox") || low.includes("field-keywords")) {
    for (const sel of [
      "#twotabsearchtextbox",
      'input[name="field-keywords"]',
      "#nav-search-keywords",
      'input[name="q"]',
      'input[type="search"]',
      '[role="searchbox"]',
      'input[placeholder*="search" i]',
      'input[aria-label*="search" i]',
    ]) {
      const el = document.querySelector(sel);
      if (el && isVisible(el) && !el.disabled) return el;
    }
  }

  // 3. Match interactive elements by text, aria-label, placeholder, or name
  const candidates = Array.from(
    document.querySelectorAll("a, button, input, textarea, select, [role='button']")
  ).filter(isVisible);

  for (const el of candidates) {
    if (el.type && el.type.toLowerCase() === "password") continue;
    const text = (
      cleanText(el) ||
      el.getAttribute("aria-label") ||
      el.getAttribute("placeholder") ||
      el.getAttribute("name") ||
      ""
    ).toLowerCase();
    if (text && (text === low || text.includes(low))) {
      return el;
    }
  }
  return null;
}

function extractDomRecords() {
  const domHrefs = Array.from(document.querySelectorAll("a[href]"))
    .map((a) => a.href)
    .filter((h) => typeof h === "string" && h.startsWith("http"));

  // Amazon search result cards
  const amazonCards = Array.from(
    document.querySelectorAll('.s-result-item[data-component-type="s-search-result"], div[data-component-type="s-search-result"][data-asin]')
  );
  if (amazonCards.length > 0) {
    const seenAsins = new Set();
    const seenUrls = new Set();
    const records = [];
    for (const card of amazonCards) {
      const asin = (card.getAttribute("data-asin") || "").trim();
      const linkCandidates = Array.from(card.querySelectorAll('a[href*="/dp/"]'));
      const linkEl =
        linkCandidates.find((a) => a.querySelector("h2") || a.closest("h2")) ||
        linkCandidates[0] ||
        card.querySelector("h2 a[href], h2 a, a.a-link-normal[href]");
      const productUrl = linkEl && linkEl.href ? String(linkEl.href).trim() : "";
      if (!productUrl || !productUrl.startsWith("http") || seenUrls.has(productUrl)) continue;
      if (asin && seenAsins.has(asin)) continue;

      const titleCandidates = Array.from(
        card.querySelectorAll('a[href*="/dp/"] h2 span, a[href*="/dp/"] h2, [data-cy="title-recipe"] h2 span, h2 span, h2')
      )
        .map(cleanText)
        .filter(Boolean);
      const productName = titleCandidates.sort((a, b) => b.length - a.length)[0] || "NOT FOUND";
      if (productName === "NOT FOUND") continue;

      const offscreenPrice = card.querySelector('.a-price:not(.a-text-price) .a-offscreen, .a-price .a-offscreen');
      const wholePrice = card.querySelector('.a-price:not(.a-text-price) .a-price-whole, .a-price-whole');
      const symbolPrice = card.querySelector('.a-price:not(.a-text-price) .a-price-symbol, .a-price-symbol');
      let currentPrice = cleanText(offscreenPrice);
      if (!currentPrice && wholePrice) {
        currentPrice = `${cleanText(symbolPrice) || "₹"}${cleanText(wholePrice)}`;
      }
      if (!currentPrice) currentPrice = "NOT FOUND";

      const mrpEl = card.querySelector('.a-price.a-text-price .a-offscreen, span[data-a-strike="true"] .a-offscreen');
      const mrp = cleanText(mrpEl) || "NOT FOUND";

      const ratingEl = card.querySelector('i[data-cy="reviews-ratings-slot"] span.a-icon-alt, span.a-icon-alt');
      const rating = cleanText(ratingEl) || "NOT FOUND";

      const reviewLink = card.querySelector(
        'a[href*="#customerReviews"] span, span[aria-label*="ratings"], span.a-size-base.s-underline-text'
      );
      const reviewCount = cleanText(reviewLink) || "NOT FOUND";

      const cardText = card.innerText || "";
      let availability = "NOT FOUND";
      const availMatch = cardText.match(
        /\b(In stock|Only \d+ left in stock|Currently unavailable|Temporarily out of stock)\b/i
      );
      if (availMatch) availability = availMatch[1];

      if (asin) seenAsins.add(asin);
      seenUrls.add(productUrl);
      if (!domHrefs.includes(productUrl)) domHrefs.push(productUrl);
      records.push({
        asin: asin || "NOT FOUND",
        product_name: productName,
        current_price: currentPrice,
        mrp,
        rating,
        review_count: reviewCount,
        product_url: productUrl,
        availability,
      });
      if (records.length >= 10) break;
    }
    if (records.length > 0) {
      return { recordType: "product", domHrefs, records };
    }
  }

  // Generic cards/articles fallback
  const genericCards = Array.from(document.querySelectorAll("div[data-id], article, main li, .s-result-item"));
  const seen = new Set();
  const genericRecords = [];
  for (const el of genericCards) {
    if (!isVisible(el)) continue;
    const a = el.querySelector('a[href^="http"]');
    const url = a && a.href ? String(a.href).trim() : "";
    const titleEl = el.querySelector('h1, h2, h3, h4, [class*="title"], a');
    const title = cleanText(titleEl);
    if (!title || title.length < 3) continue;
    const key = url || title;
    if (seen.has(key)) continue;
    seen.add(key);
    const priceEl = el.querySelector('[class*="price"], .a-price .a-offscreen');
    genericRecords.push({
      title,
      price: cleanText(priceEl) || "NOT FOUND",
      url: url || "NOT FOUND",
      description: cleanText(el).slice(0, 240) || "NOT FOUND",
    });
    if (genericRecords.length >= 10) break;
  }
  if (genericRecords.length > 0) {
    return { recordType: "generic", domHrefs, records: genericRecords };
  }

  // General / landing page structured DOM extraction: separate typed records
  const curUrl = (window.location.href || "").trim();
  if (!curUrl || curUrl.startsWith("about:") || curUrl.startsWith("chrome")) {
    return { recordType: "generic", domHrefs: [], records: [] };
  }

  const pageTitle = (document.title || "").trim();
  const bodyText = ((document.body && document.body.innerText) || "").replace(/\s+/g, " ").trim();

  // Deduplicated visible headings (h1-h3)
  const seenHeadings = new Set();
  const headingRecords = [];
  for (const el of Array.from(document.querySelectorAll("h1, h2, h3"))) {
    if (!isVisible(el)) continue;
    const text = cleanText(el);
    if (!text || seenHeadings.has(text)) continue;
    seenHeadings.add(text);
    const tag = el.tagName.toLowerCase();
    headingRecords.push({
      record_type: "heading",
      tag,
      title: text,
      url: "NOT FOUND",
      price: "NOT FOUND",
      description: `Visible ${tag} heading`,
    });
    if (headingRecords.length >= 10) break;
  }

  // Deduplicated visible search / non-sensitive inputs (never passwords/OTPs/hidden)
  const seenInputs = new Set();
  const searchInputRecords = [];
  const inputNodes = Array.from(
    document.querySelectorAll(
      '#twotabsearchtextbox, input[name="field-keywords"], input[name="q"], input[type="search"], [role="searchbox"], input[placeholder*="search" i], input, textarea'
    )
  );
  for (const el of inputNodes) {
    if (!isVisible(el)) continue;
    const t = (el.getAttribute("type") || el.tagName.toLowerCase()).toLowerCase();
    const name = (el.getAttribute("name") || el.getAttribute("id") || "").trim();
    if (
      t === "password" ||
      t === "hidden" ||
      t === "submit" ||
      t === "button" ||
      /otp|password|passwd|pin|cvv|secret|token/i.test(name)
    ) {
      continue;
    }
    const placeholder = (el.getAttribute("placeholder") || el.getAttribute("aria-label") || "").trim();
    const isSearch =
      t === "search" ||
      el.id === "twotabsearchtextbox" ||
      el.getAttribute("role") === "searchbox" ||
      /search/i.test(placeholder) ||
      /search|query|^q$|field-keywords/i.test(name);
    if (!isSearch) continue;
    const key = `${name}:${placeholder}`;
    if (seenInputs.has(key)) continue;
    seenInputs.add(key);
    searchInputRecords.push({
      record_type: "search_input",
      input_type: t,
      name: name || "NOT FOUND",
      placeholder: placeholder || "NOT FOUND",
      title: placeholder || name || "Search input",
      url: "NOT FOUND",
      price: "NOT FOUND",
      description: `Search input (${placeholder || name || t})`,
    });
    if (searchInputRecords.length >= 5) break;
  }

  // Deduplicated visible links (max 10)
  const seenLinks = new Set();
  const linkRecords = [];
  for (const a of Array.from(document.querySelectorAll('a[href^="http"]'))) {
    if (!isVisible(a)) continue;
    const href = String(a.href || "").trim();
    if (!href || seenLinks.has(href)) continue;
    const text = (cleanText(a) || a.getAttribute("aria-label") || "").trim();
    if (!text) continue;
    seenLinks.add(href);
    linkRecords.push({
      record_type: "link",
      title: text,
      url: href,
      price: "NOT FOUND",
      description: "Visible page link",
    });
    if (linkRecords.length >= 10) break;
  }

  // Deduplicated visible buttons (max 10)
  const seenButtons = new Set();
  const buttonRecords = [];
  for (const el of Array.from(
    document.querySelectorAll('button, input[type="submit"], input[type="button"], [role="button"]')
  )) {
    if (!isVisible(el)) continue;
    const label = (cleanText(el) || el.getAttribute("value") || el.getAttribute("aria-label") || "").trim();
    if (!label || seenButtons.has(label)) continue;
    seenButtons.add(label);
    buttonRecords.push({
      record_type: "button",
      title: label,
      url: "NOT FOUND",
      price: "NOT FOUND",
      description: "Visible button",
    });
    if (buttonRecords.length >= 10) break;
  }

  // Visible tables (max 3)
  const tableRecords = [];
  for (const tbl of Array.from(document.querySelectorAll("table")).slice(0, 3)) {
    if (!isVisible(tbl)) continue;
    const headers = Array.from(tbl.querySelectorAll("thead th, tr:first-child th"))
      .map(cleanText)
      .filter(Boolean);
    const rows = Array.from(tbl.querySelectorAll("tbody tr, tr"))
      .slice(headers.length > 0 ? 0 : 1, 10)
      .map((tr) => Array.from(tr.querySelectorAll("td, th")).map(cleanText))
      .filter((r) => r.some(Boolean));
    if (headers.length > 0 || rows.length > 0) {
      tableRecords.push({
        record_type: "table",
        title: headers.join(" | ") || "Visible table",
        url: "NOT FOUND",
        price: "NOT FOUND",
        headers,
        rows,
        description: `Table with ${rows.length} row(s)`,
      });
    }
  }

  if (
    !bodyText &&
    !pageTitle &&
    headingRecords.length === 0 &&
    searchInputRecords.length === 0 &&
    linkRecords.length === 0 &&
    buttonRecords.length === 0 &&
    tableRecords.length === 0
  ) {
    return { recordType: "generic", domHrefs, records: [] };
  }

  // Ensure current page URL is in domHrefs for page_metadata URL verification
  if (!domHrefs.includes(curUrl)) {
    domHrefs.unshift(curUrl);
  }

  const pageMetaRecord = {
    record_type: "page_metadata",
    title: pageTitle || "NOT FOUND",
    url: curUrl,
    price: "NOT FOUND",
    search_placeholder:
      searchInputRecords.length > 0 ? searchInputRecords[0].placeholder : "NOT FOUND",
    heading_count: headingRecords.length,
    search_input_count: searchInputRecords.length,
    link_count: linkRecords.length,
    button_count: buttonRecords.length,
    headings_status: headingRecords.length > 0 ? "FOUND" : "NOT FOUND",
    search_inputs_status: searchInputRecords.length > 0 ? "FOUND" : "NOT FOUND",
    links_status: linkRecords.length > 0 ? "FOUND" : "NOT FOUND",
    buttons_status: buttonRecords.length > 0 ? "FOUND" : "NOT FOUND",
    visible_text: bodyText.slice(0, 1200) || "NOT FOUND",
    description: bodyText.slice(0, 400) || "NOT FOUND",
  };

  return {
    recordType: "generic",
    domHrefs,
    records: [
      pageMetaRecord,
      ...headingRecords,
      ...searchInputRecords,
      ...linkRecords,
      ...buttonRecords,
      ...tableRecords,
    ],
  };
}

function executeAllowlistedAction(cmd) {
  const action = (cmd.action || "").trim().toLowerCase();
  if (!ALLOWLIST.has(action)) {
    return {
      status: "failed",
      current_url: window.location.href,
      page_title: document.title,
      error_message: `Action '${action}' is not in the allowlist.`,
    };
  }

  const captchaReason = detectCaptchaOrAntibot();
  if (captchaReason) {
    return {
      status: "blocked",
      current_url: window.location.href,
      page_title: document.title,
      error_message: captchaReason,
    };
  }

  if (action === "check_auth") {
    const loginReason = detectMandatoryLogin(cmd.target || "");
    if (loginReason) {
      return {
        status: "login_required",
        authenticated: false,
        current_url: window.location.href,
        page_title: document.title,
        login_reason: loginReason,
      };
    }
    return {
      status: "completed",
      authenticated: true,
      current_url: window.location.href,
      page_title: document.title,
      note: "Authenticated session verified in Chrome tab.",
    };
  }

  const loginReason = detectMandatoryLogin(cmd.target || "");
  if (loginReason) {
    return {
      status: "login_required",
      authenticated: false,
      current_url: window.location.href,
      page_title: document.title,
      login_reason: loginReason,
    };
  }

  if (action === "verify") {
    const bodyText = ((document.body && document.body.innerText) || "").trim();
    const pageTitle = (document.title || "").trim();
    if (!bodyText && !pageTitle) {
      return {
        status: "failed",
        current_url: window.location.href,
        page_title: pageTitle,
        error_message: "Page verification failed: document has no visible content or title.",
      };
    }
    const target = (cmd.target || "").trim();
    if (target && !["page", "title", "url", "body", "loaded", "document"].includes(target.toLowerCase())) {
      const found = findElementByTarget(target);
      const textMatch = bodyText.toLowerCase().includes(target.toLowerCase()) || pageTitle.toLowerCase().includes(target.toLowerCase());
      if (!found && !textMatch) {
        return {
          status: "failed",
          current_url: window.location.href,
          page_title: pageTitle,
          error_message: `Verification failed: target '${target}' was not found on the page.`,
        };
      }
    }
    return {
      status: "completed",
      current_url: window.location.href,
      page_title: pageTitle,
      note: `Page verified: ${pageTitle || window.location.href}`,
    };
  }

  if (action === "scroll") {
    window.scrollBy({ top: 650, behavior: "smooth" });
    return {
      status: "completed",
      current_url: window.location.href,
      page_title: document.title,
      note: "Scrolled page down.",
    };
  }

  if (action === "find_element") {
    const el = findElementByTarget(cmd.target);
    if (!el) {
      return {
        status: "failed",
        current_url: window.location.href,
        page_title: document.title,
        error_message: `Element not found for target '${cmd.target}'.`,
      };
    }
    return {
      status: "completed",
      current_url: window.location.href,
      page_title: document.title,
      note: `Found element <${el.tagName.toLowerCase()}>.`,
    };
  }

function isAmazonHost() {
  const host = (window.location.hostname || "").toLowerCase();
  return host === "amazon.com" || host.startsWith("amazon.") || host.includes(".amazon.");
}

function isAmazonSearchTarget(target) {
  const low = (target || "").toLowerCase();
  return (
    low.includes("twotabsearchtextbox") ||
    low.includes("field-keywords") ||
    low.includes("nav-search-keywords") ||
    low.includes("search")
  );
}

function isAmazonSubmitTarget(target) {
  const low = (target || "").toLowerCase();
  return (
    low.includes("nav-search-submit") ||
    low.includes("submit") ||
    low.includes("search") ||
    low === "go"
  );
}

function hasAmazonSearchResults() {
  const cards = document.querySelectorAll(
    'div[data-component-type="s-search-result"], .s-main-slot .s-result-item'
  );
  return Array.from(cards).some(isVisible);
}

  if (action === "click") {
    if (
      isAmazonHost() &&
      (window.location.pathname || "").toLowerCase().startsWith("/s") &&
      isAmazonSubmitTarget(cmd.target)
    ) {
      if (hasAmazonSearchResults()) {
        return {
          status: "completed",
          current_url: window.location.href,
          page_title: document.title,
          note: "Amazon search results already loaded.",
        };
      }
      return {
        status: "failed",
        current_url: window.location.href,
        page_title: document.title,
        error_message: "Amazon search results did not become visible.",
      };
    }
    const el = findElementByTarget(cmd.target);
    if (!el) {
      return {
        status: "failed",
        current_url: window.location.href,
        page_title: document.title,
        error_message: `Clickable element not found for '${cmd.target}'.`,
        diagnostics: capturePageDiagnostics(),
      };
    }
    el.scrollIntoView({ block: "center" });
    el.click();
    return {
      status: "completed",
      current_url: window.location.href,
      page_title: document.title,
      note: `Clicked '${cmd.target}'.`,
    };
  }

  if (action === "type") {
    const val = String(cmd.value || "");
    const el = findElementByTarget(cmd.target);
    if (!el) {
      if (isAmazonHost() && isAmazonSearchTarget(cmd.target) && val.trim()) {
        const searchUrl = `${window.location.origin}/s?k=${encodeURIComponent(val.trim())}`;
        window.location.assign(searchUrl);
        return {
          status: "completed",
          current_url: searchUrl,
          page_title: document.title,
          note: `Amazon search input unavailable; navigated directly to '${searchUrl}'.`,
        };
      }
      return {
        status: "failed",
        current_url: window.location.href,
        page_title: document.title,
        error_message: `Input field not found for '${cmd.target}'.`,
        diagnostics: capturePageDiagnostics(),
      };
    }
    if (el.type && el.type.toLowerCase() === "password") {
      return {
        status: "login_required",
        current_url: window.location.href,
        page_title: document.title,
        login_reason: "Password fields must be entered manually by the user.",
      };
    }
    el.focus();
    el.value = val;
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));

    // If it's a search box, submit via submit button or parent form
    const lowTarget = (cmd.target || "").toLowerCase();
    if (isAmazonHost() && isAmazonSearchTarget(cmd.target)) {
      const submitBtn = document.querySelector("#nav-search-submit-button, input[type='submit'][value='Go']");
      if (submitBtn && isVisible(submitBtn)) {
        submitBtn.click();
      } else if (el.form) {
        el.form.submit();
      }
    } else if (lowTarget.includes("search") && el.form) {
      el.form.submit();
    }
    return {
      status: "completed",
      current_url: window.location.href,
      page_title: document.title,
      note: `Filled '${cmd.target}'.`,
    };
  }

  if (action === "submit") {
    const el = findElementByTarget(cmd.target) || document.querySelector("form");
    if (!el) {
      return {
        status: "failed",
        current_url: window.location.href,
        page_title: document.title,
        error_message: `Form/submit target not found for '${cmd.target}'.`,
      };
    }
    if (el.tagName.toLowerCase() === "form") {
      el.submit();
    } else if (el.form) {
      el.form.submit();
    } else {
      el.click();
    }
    return {
      status: "completed",
      current_url: window.location.href,
      page_title: document.title,
      note: `Submitted '${cmd.target}'.`,
    };
  }

  if (action === "extract" || action === "read_page") {
    const { recordType, domHrefs, records } = extractDomRecords();
    if (!records || records.length === 0) {
      return {
        status: "failed",
        current_url: window.location.href,
        page_title: document.title,
        error_message: "No structured DOM records found on the current page.",
      };
    }
    return {
      status: "completed",
      current_url: window.location.href,
      page_title: document.title,
      record_type: recordType,
      dom_hrefs: domHrefs,
      extracted_data: records,
      note: `Extracted ${records.length} DOM record(s).`,
    };
  }

  return {
    status: "failed",
    current_url: window.location.href,
    page_title: document.title,
    error_message: `Unhandled action '${action}'.`,
  };
}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (!msg || msg.type !== "ZOP_EXECUTE_ACTION") return false;
  try {
    const res = executeAllowlistedAction(msg.command || {});
    sendResponse(res);
  } catch (err) {
    sendResponse({
      status: "failed",
      current_url: window.location.href,
      page_title: document.title,
      error_message: err instanceof Error ? err.message : String(err),
    });
  }
  return true;
});
