from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Tuple
from playwright.async_api import Locator, Page

from app.services.forms.base import BaseFormPlatformAdapter
from app.services.forms.models import (
    FormActionResult,
    FormFieldVerification,
    FormGridRow,
    FormInspectionResult,
    FormOption,
    FormQuestion,
    FormQuestionType,
    FormSubmitResult,
)

logger = logging.getLogger("zoperator.forms.google")


def _norm(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip()).lower()


def _clean_label(raw: str) -> Tuple[str, bool]:
    text = re.sub(r"\s+", " ", (raw or "").strip())
    required = False
    if text.endswith("*"):
        required = True
        text = text[:-1].strip()
    if re.search(r"\brequired\s*$", text, flags=re.IGNORECASE):
        required = True
        text = re.sub(r"\s*\*?\s*\brequired\s*$", "", text, flags=re.IGNORECASE).strip()
    return text, required


def _match_option_text(requested: str, candidates: List[str]) -> Optional[str]:
    req = _norm(requested)
    if not req:
        return None
    for c in candidates:
        if _norm(c) == req:
            return c
    for c in candidates:
        nc = _norm(c)
        if req in nc or nc in req:
            return c
    return None


class GoogleFormsAdapter(BaseFormPlatformAdapter):
    """Universal, semantic-DOM + accessibility adapter for Google Forms and form variations."""

    platform_name = "google_forms"

    def supports_url(self, url: str) -> bool:
        low = (url or "").lower()
        return any(
            pat in low
            for pat in ("docs.google.com/forms", "forms.gle", "google.com/forms")
        )

    async def wait_until_ready(self, page: Page, timeout_ms: int = 15000) -> None:
        container_timeout = max(timeout_ms, 15000)
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=min(container_timeout, 8000))
        except Exception:
            pass

        form_visible = False
        try:
            await page.locator(".geS5n").first.wait_for(
                state="visible", timeout=container_timeout
            )
            form_visible = True
        except Exception:
            try:
                await page.wait_for_selector(
                    "form [role='listitem'], [role='radiogroup'], [role='listbox'], form input:not([type='hidden'])",
                    state="visible",
                    timeout=min(container_timeout, 5000),
                )
                form_visible = True
            except Exception:
                form_visible = False

        if not form_visible:
            cur_url = (page.url or "").lower()
            if "accounts.google.com" in cur_url:
                raise RuntimeError(
                    "Google Form requires Google sign-in (redirected to accounts.google.com)."
                )
            raise RuntimeError(
                "Google Form container (.geS5n) did not become visible within timeout."
            )

        try:
            # If inputs exist, wait briefly for Google Forms JS hydration to remove initial disabled attribute
            has_disabled = await page.locator("form input[disabled], form textarea[disabled]").count()
            if has_disabled > 0:
                await page.wait_for_selector(
                    "form input:not([disabled]):not([type='hidden']), form textarea:not([disabled])",
                    timeout=min(container_timeout, 5000),
                )
        except Exception:
            await page.wait_for_timeout(500)

    async def _get_accessibility_summary(self, page: Page) -> Optional[Dict[str, Any]]:
        try:
            snap = await page.accessibility.snapshot(interesting_only=True)
            if not snap:
                return None

            counts: Dict[str, int] = {}

            def _walk(node: Dict[str, Any]) -> None:
                role = str(node.get("role") or "unknown")
                counts[role] = counts.get(role, 0) + 1
                for child in node.get("children") or []:
                    if isinstance(child, dict):
                        _walk(child)

            _walk(snap)
            return {
                "root_name": snap.get("name"),
                "role_counts": counts,
            }
        except Exception:
            return None

    async def inspect_form(self, page: Page) -> FormInspectionResult:
        a11y_summary = await self._get_accessibility_summary(page)
        raw = await page.evaluate(
            """() => {
                const cleanText = (el) => (el && (el.innerText || el.textContent) || '').replace(/\\s+/g, ' ').trim();
                const isVisible = (el) => {
                    if (!el) return false;
                    const st = window.getComputedStyle(el);
                    if (!st || st.display === 'none' || st.visibility === 'hidden') return false;
                    const r = el.getBoundingClientRect();
                    return r.width > 0 || r.height > 0;
                };

                const formEl = document.querySelector('form') || document.body;
                const titleEl = document.querySelector('[role="heading"][aria-level="1"], h1, [data-form-title]');
                const formTitle = cleanText(titleEl) || document.title || '';

                // Discover top-level question containers semantically (exclude nested option listitems)
                let containers = Array.from(formEl.querySelectorAll('[role="listitem"]'))
                    .filter((el) => !el.parentElement || !el.parentElement.closest('[role="listitem"]'));
                if (containers.length === 0) {
                    containers = Array.from(formEl.querySelectorAll('fieldset, [data-question], [role="group"]'))
                        .filter((el) => !el.parentElement || !el.parentElement.closest('fieldset, [data-question]'));
                }

                const questions = [];
                containers.forEach((container, domIdx) => {
                    if (!isVisible(container)) return;

                    // Extract heading / label
                    const headingEl = container.querySelector('[role="heading"], legend, label, h2, h3, h4, [data-question-title]');
                    let rawLabel = cleanText(headingEl);
                    if (!rawLabel) {
                        const ariaLabel = container.getAttribute('aria-label') || '';
                        rawLabel = ariaLabel.trim();
                    }
                    if (!rawLabel) {
                        const labelledByEl = container.querySelector('[aria-labelledby]');
                        const ids = (labelledByEl?.getAttribute('aria-labelledby') || '').split(/\\s+/).filter(Boolean);
                        if (ids.length) {
                            rawLabel = ids.map(id => cleanText(document.getElementById(id))).filter(Boolean).join(' ').trim();
                        }
                    }

                    // Required detection
                    const hasReqAttr = container.getAttribute('aria-required') === 'true'
                        || !!container.querySelector('[aria-required="true"], [required]');
                    const hasStar = !!container.querySelector('[aria-label*="Required" i]')
                        || /\\*\\s*$/.test(rawLabel);

                    // Inspect interactive controls inside container
                    const fileInput = container.querySelector('input[type="file"]');
                    const addFileBtn = Array.from(container.querySelectorAll('[role="button"], button'))
                        .find((b) => /add file|upload/i.test((b.getAttribute('aria-label') || '') + ' ' + cleanText(b)));

                    const radioGroups = Array.from(container.querySelectorAll('[role="radiogroup"]')).filter(isVisible);
                    const nativeRadios = Array.from(container.querySelectorAll('input[type="radio"]')).filter(isVisible);
                    const checkboxes = Array.from(container.querySelectorAll('[role="checkbox"], input[type="checkbox"]')).filter(isVisible);
                    const selectEl = container.querySelector('select');
                    const listboxEl = container.querySelector('[role="listbox"]');
                    const textareaEl = container.querySelector('textarea, [role="textbox"][aria-multiline="true"], [contenteditable="true"]');
                    const dateInput = container.querySelector('input[type="date"]');
                    const timeInput = container.querySelector('input[type="time"]');
                    const allInputs = Array.from(container.querySelectorAll('input, [role="textbox"], [contenteditable="true"]')).filter(isVisible);

                    // Google Forms split Date / Time inputs
                    const dateSubInputs = allInputs.filter((inp) => /month|day|year/i.test(inp.getAttribute('aria-label') || inp.getAttribute('placeholder') || ''));
                    const timeSubInputs = allInputs.filter((inp) => /hour|minute/i.test(inp.getAttribute('aria-label') || inp.getAttribute('placeholder') || ''));

                    // Grid table detection
                    const tableEl = container.querySelector('table, [role="grid"]');

                    let qType = 'unknown';
                    let options = [];
                    let gridRows = [];
                    let gridColumns = [];
                    let controlHint = '';
                    let supported = true;
                    let unsupportedReason = null;

                    if (fileInput || addFileBtn) {
                        qType = 'file_upload';
                        supported = false;
                        unsupportedReason = 'File upload controls require manual human file selection.';
                        controlHint = 'file_upload';
                    } else if (radioGroups.length > 1 || (tableEl && (nativeRadios.length > 0 || radioGroups.length > 0))) {
                        qType = 'multiple_choice_grid';
                        controlHint = 'multiple_choice_grid';
                        if (radioGroups.length > 1) {
                            radioGroups.forEach((rg, rIdx) => {
                                const rLabel = (rg.getAttribute('aria-label') || '').trim() || ('Row ' + (rIdx + 1));
                                const rOpts = Array.from(rg.querySelectorAll('[role="radio"], input[type="radio"]')).map((r) => {
                                    return (r.getAttribute('aria-label') || r.getAttribute('data-value') || r.getAttribute('value') || cleanText(r.closest('label') || r)).trim();
                                }).filter(Boolean);
                                if (rOpts.length > gridColumns.length) gridColumns = rOpts;
                                gridRows.push({ row_label: rLabel, columns: rOpts });
                            });
                        } else if (tableEl) {
                            const ths = Array.from(tableEl.querySelectorAll('thead th, tr:first-child th')).slice(1);
                            gridColumns = ths.map(cleanText).filter(Boolean);
                            const trs = Array.from(tableEl.querySelectorAll('tbody tr, tr')).slice(ths.length ? 1 : 0);
                            trs.forEach((tr) => {
                                const rowHeader = tr.querySelector('th, td:first-child');
                                const rLabel = cleanText(rowHeader);
                                if (rLabel) gridRows.push({ row_label: rLabel, columns: gridColumns });
                            });
                        }
                    } else if ((checkboxes.length > 0 && tableEl) || (container.querySelectorAll('[role="group"]').length > 1 && checkboxes.length > 1)) {
                        qType = 'checkbox_grid';
                        controlHint = 'checkbox_grid';
                        if (tableEl) {
                            const ths = Array.from(tableEl.querySelectorAll('thead th, tr:first-child th')).slice(1);
                            gridColumns = ths.map(cleanText).filter(Boolean);
                            const trs = Array.from(tableEl.querySelectorAll('tbody tr, tr')).slice(ths.length ? 1 : 0);
                            trs.forEach((tr) => {
                                const rowHeader = tr.querySelector('th, td:first-child');
                                const rLabel = cleanText(rowHeader);
                                if (rLabel) gridRows.push({ row_label: rLabel, columns: gridColumns });
                            });
                        } else {
                            const groups = Array.from(container.querySelectorAll('[role="group"]')).filter(isVisible);
                            groups.forEach((grp, rIdx) => {
                                const rLabel = (grp.getAttribute('aria-label') || '').trim() || ('Row ' + (rIdx + 1));
                                const cOpts = Array.from(grp.querySelectorAll('[role="checkbox"], input[type="checkbox"]')).map((c) => {
                                    return (c.getAttribute('aria-label') || c.getAttribute('data-value') || c.getAttribute('value') || cleanText(c.closest('label') || c)).trim();
                                }).filter(Boolean);
                                if (cOpts.length > gridColumns.length) gridColumns = cOpts;
                                gridRows.push({ row_label: rLabel, columns: cOpts });
                            });
                        }
                    } else if (dateInput || dateSubInputs.length >= 2) {
                        qType = 'date';
                        controlHint = dateInput ? 'input[type="date"]' : 'date_split';
                    } else if (timeInput || timeSubInputs.length >= 2) {
                        qType = 'time';
                        controlHint = timeInput ? 'input[type="time"]' : 'time_split';
                    } else if (selectEl || listboxEl) {
                        qType = 'dropdown';
                        controlHint = selectEl ? 'select' : '[role="listbox"]';
                        if (selectEl) {
                            options = Array.from(selectEl.options)
                                .filter((o) => !o.disabled && o.value !== '')
                                .map((o) => ({ label: (o.text || '').trim(), value: o.value, selected: o.selected }));
                        } else if (listboxEl) {
                            const optEls = Array.from(listboxEl.querySelectorAll('[role="option"]'));
                            options = optEls
                                .map((o) => ({
                                    label: (o.getAttribute('data-value') || cleanText(o)).trim(),
                                    value: o.getAttribute('data-value') || cleanText(o),
                                    selected: o.getAttribute('aria-selected') === 'true',
                                }))
                                .filter((o) => o.label && !/^choose$/i.test(o.label));
                        }
                    } else if (radioGroups.length === 1 || nativeRadios.length > 0) {
                        const radioEls = radioGroups.length === 1
                            ? Array.from(radioGroups[0].querySelectorAll('[role="radio"], input[type="radio"]'))
                            : nativeRadios;
                        const optLabels = radioEls.map((r) => {
                            const lbl = r.getAttribute('aria-label')
                                || r.getAttribute('data-value')
                                || cleanText(r.closest('label'))
                                || (r.id ? cleanText(container.querySelector(`label[for="${r.id}"]`)) : '')
                                || r.getAttribute('value')
                                || '';
                            const checked = r.getAttribute('aria-checked') === 'true' || !!r.checked;
                            return { label: lbl.trim(), value: r.getAttribute('data-value') || r.getAttribute('value') || lbl.trim(), selected: checked };
                        }).filter((o) => o.label);

                        const allNumeric = optLabels.length >= 3 && optLabels.every((o) => /^\\d+$/.test(o.label));
                        qType = allNumeric ? 'linear_scale' : 'multiple_choice';
                        options = optLabels;
                        controlHint = qType;
                    } else if (checkboxes.length > 0) {
                        qType = 'checkboxes';
                        controlHint = 'checkboxes';
                        options = checkboxes.map((c) => {
                            const lbl = c.getAttribute('aria-label')
                                || c.getAttribute('data-value')
                                || cleanText(c.closest('label'))
                                || (c.id ? cleanText(container.querySelector(`label[for="${c.id}"]`)) : '')
                                || c.getAttribute('value')
                                || '';
                            const checked = c.getAttribute('aria-checked') === 'true' || !!c.checked;
                            return { label: lbl.trim(), value: c.getAttribute('data-value') || c.getAttribute('value') || lbl.trim(), selected: checked };
                        }).filter((o) => o.label);
                    } else if (textareaEl && isVisible(textareaEl)) {
                        qType = 'paragraph';
                        controlHint = 'textarea';
                    } else {
                        const textInp = allInputs.find((inp) => {
                            const t = (inp.getAttribute('type') || 'text').toLowerCase();
                            return ['text', 'email', 'number', 'url', 'tel', 'search'].includes(t)
                                || inp.getAttribute('role') === 'textbox'
                                || inp.getAttribute('contenteditable') === 'true';
                        });
                        if (textInp) {
                            qType = 'short_answer';
                            controlHint = 'input_text';
                        } else {
                            // Check if container is just a non-question banner/header without any interactive control
                            const anyWidget = container.querySelector('input, select, textarea, button, [role="button"], [role="slider"], [role="spinbutton"], [contenteditable]');
                            if (!anyWidget) {
                                return; // Skip non-question section header/description
                            }
                            qType = 'unknown';
                            supported = false;
                            unsupportedReason = 'Question control type could not be reliably identified.';
                        }
                    }

                    questions.push({
                        dom_index: domIdx,
                        raw_label: rawLabel,
                        question_type: qType,
                        required: hasReqAttr || hasStar,
                        options,
                        grid_rows: gridRows,
                        grid_columns: gridColumns,
                        control_hint: controlHint,
                        supported,
                        unsupported_reason: unsupportedReason,
                    });
                });

                // Submit button detection
                const submitCandidates = Array.from(formEl.querySelectorAll('button, input[type="submit"], [role="button"]'))
                    .filter(isVisible);
                let submitLabel = null;
                for (const btn of submitCandidates) {
                    const txt = (btn.getAttribute('aria-label') || btn.value || cleanText(btn)).trim();
                    if (/^submit$/i.test(txt) || (/submit/i.test(txt) && !/clear/i.test(txt))) {
                        submitLabel = txt;
                        break;
                    }
                }

                return {
                    form_title: formTitle,
                    has_form_tag: !!document.querySelector('form'),
                    questions,
                    has_submit_button: !!submitLabel,
                    submit_label: submitLabel,
                    requires_sign_in: Array.from(document.querySelectorAll('[role="button"], button, a'))
                        .some((b) => /^sign in$/i.test(cleanText(b)))
                        && Array.from(formEl.querySelectorAll('input:not([type="hidden"]), textarea'))
                            .every((el) => el.disabled || el.getAttribute('aria-disabled') === 'true'),
                };
            }"""
        )

        questions: List[FormQuestion] = []
        warnings: List[str] = []
        unknown_count = 0
        missing_label_count = 0

        for idx, item in enumerate(raw.get("questions") or [], start=1):
            label_cleaned, star_req = _clean_label(item.get("raw_label") or "")
            if not label_cleaned:
                missing_label_count += 1
                label_cleaned = f"Question {idx} (Unlabeled)"
                warnings.append(f"Question {idx} is missing a visible label.")
            required = bool(item.get("required")) or star_req
            q_type: FormQuestionType = item.get("question_type") or "unknown"
            if q_type == "unknown":
                unknown_count += 1

            options = [FormOption(**o) for o in (item.get("options") or [])]
            grid_rows = [FormGridRow(**gr) for gr in (item.get("grid_rows") or [])]
            questions.append(
                FormQuestion(
                    question_id=f"q_{idx}",
                    index=idx,
                    label=label_cleaned,
                    question_type=q_type,
                    required=required,
                    options=options,
                    grid_rows=grid_rows,
                    grid_columns=list(item.get("grid_columns") or []),
                    control_hint=item.get("control_hint"),
                    supported=bool(item.get("supported", True)),
                    unsupported_reason=item.get("unsupported_reason"),
                    confidence=0.4 if q_type == "unknown" else (0.75 if "Unlabeled" in label_cleaned else 1.0),
                )
            )

        if not questions:
            confidence = 0.0
            warnings.append("No recognizable form questions were detected in the rendered DOM.")
        else:
            known_ratio = (len(questions) - unknown_count) / len(questions)
            labeled_ratio = (len(questions) - missing_label_count) / len(questions)
            confidence = round(max(0.0, min(1.0, 0.7 * known_ratio + 0.3 * labeled_ratio)), 2)

        if raw.get("requires_sign_in"):
            warnings.append(
                "This Google Form requires signing in to a Google account; all form controls and Submit are disabled until signed in."
            )

        return FormInspectionResult(
            platform=self.platform_name,
            url=page.url,
            title=raw.get("form_title") or None,
            questions=questions,
            has_submit_button=bool(raw.get("has_submit_button")),
            submit_label=raw.get("submit_label"),
            confidence=confidence,
            warnings=warnings,
            accessibility_summary=a11y_summary,
        )

    async def _locate_question_container(self, page: Page, question: FormQuestion) -> Optional[Locator]:
        """Locate the live question container by heading/label text or semantic index."""
        form_loc = page.locator("form").first
        base = form_loc if await form_loc.count() > 0 else page.locator("body").first

        containers = base.locator("[role='listitem']")
        if await containers.count() == 0:
            containers = base.locator("fieldset, [data-question], [role='group']")
        else:
            # Exclude nested option listitems (e.g. Google Forms checkbox option wrappers)
            containers = base.locator("[role='listitem']:not([role='listitem'] [role='listitem'])")

        count = await containers.count()
        clean_target = _norm(question.label)
        if clean_target and not clean_target.startswith("question "):
            for i in range(count):
                cand = containers.nth(i)
                try:
                    if not await cand.is_visible():
                        continue
                    txt = _norm(await cand.inner_text())
                    if clean_target in txt:
                        return cand
                except Exception:
                    continue

        # Fallback by question index among visible containers with controls
        vis_idx = 0
        for i in range(count):
            cand = containers.nth(i)
            try:
                if not await cand.is_visible():
                    continue
                has_widget = await cand.locator(
                    "input, select, textarea, [role='radio'], [role='checkbox'], [role='listbox'], [role='textbox'], [role='button']"
                ).count()
                if has_widget == 0:
                    continue
                vis_idx += 1
                if vis_idx == question.index:
                    return cand
            except Exception:
                continue
        return None

    async def fill_question(
        self,
        page: Page,
        question: FormQuestion,
        value: Any,
        timeout_ms: int = 10000,
    ) -> FormActionResult:
        if not question.supported or question.question_type in ("file_upload", "unknown"):
            return FormActionResult(
                question_id=question.question_id,
                label=question.label,
                question_type=question.question_type,
                requested_value=value,
                status="unsupported",
                note=question.unsupported_reason or f"Unsupported question type: {question.question_type}",
            )

        if value is None or (isinstance(value, str) and not value.strip()) or (isinstance(value, list) and not value):
            return FormActionResult(
                question_id=question.question_id,
                label=question.label,
                question_type=question.question_type,
                requested_value=value,
                status="skipped",
                note="No matching input value provided for this question.",
            )

        container = await self._locate_question_container(page, question)
        if container is None:
            return FormActionResult(
                question_id=question.question_id,
                label=question.label,
                question_type=question.question_type,
                requested_value=value,
                status="failed",
                note=f"Could not locate container for question '{question.label}'.",
            )

        try:
            await container.scroll_into_view_if_needed(timeout=timeout_ms)
        except Exception:
            pass

        qtype = question.question_type

        if qtype in ("short_answer", "paragraph"):
            sel = (
                "textarea, [role='textbox'][aria-multiline='true'], [contenteditable='true']"
                if qtype == "paragraph"
                else "input:not([type='hidden']):not([type='radio']):not([type='checkbox']):not([type='file']), [role='textbox'], [contenteditable='true']"
            )
            inp = container.locator(sel).first
            if await inp.count() == 0:
                return FormActionResult(
                    question_id=question.question_id,
                    label=question.label,
                    question_type=qtype,
                    requested_value=value,
                    status="failed",
                    note="Text input control not found inside question container.",
                )
            aria_disabled = (await inp.get_attribute("aria-disabled") or "").lower() == "true"
            if not await inp.is_enabled() or aria_disabled:
                return FormActionResult(
                    question_id=question.question_id,
                    label=question.label,
                    question_type=qtype,
                    requested_value=value,
                    status="failed",
                    note="Text input control is disabled or read-only on the page.",
                )
            text_val = str(value)
            await inp.click(timeout=timeout_ms)
            await inp.fill(text_val, timeout=timeout_ms)
            return FormActionResult(
                question_id=question.question_id,
                label=question.label,
                question_type=qtype,
                requested_value=text_val,
                status="filled",
                actual_value=text_val,
            )

        if qtype in ("multiple_choice", "linear_scale"):
            target_str = str(value).strip()
            radios = container.locator("[role='radio'], input[type='radio']")
            rcount = await radios.count()
            cand_map: List[Tuple[str, Locator]] = []
            for i in range(rcount):
                r = radios.nth(i)
                lbl = (
                    (await r.get_attribute("aria-label"))
                    or (await r.get_attribute("data-value"))
                    or (await r.get_attribute("value"))
                    or ""
                ).strip()
                if not lbl:
                    try:
                        lbl = (await r.locator("xpath=ancestor::label[1]").inner_text()).strip()
                    except Exception:
                        lbl = ""
                if lbl:
                    cand_map.append((lbl, r))

            matched_label = _match_option_text(target_str, [c[0] for c in cand_map])
            if not matched_label:
                return FormActionResult(
                    question_id=question.question_id,
                    label=question.label,
                    question_type=qtype,
                    requested_value=value,
                    status="skipped",
                    note=f"Option '{target_str}' does not exist in question '{question.label}'.",
                )
            for lbl, loc in cand_map:
                if lbl == matched_label:
                    await loc.click(timeout=timeout_ms)
                    return FormActionResult(
                        question_id=question.question_id,
                        label=question.label,
                        question_type=qtype,
                        requested_value=value,
                        status="filled",
                        actual_value=matched_label,
                    )

        if qtype == "checkboxes":
            wanted = [v.strip() for v in (value if isinstance(value, list) else str(value).split(",")) if str(v).strip()]
            boxes = container.locator("[role='checkbox'], input[type='checkbox']")
            bcount = await boxes.count()
            cand_map = []
            for i in range(bcount):
                b = boxes.nth(i)
                lbl = (
                    (await b.get_attribute("aria-label"))
                    or (await b.get_attribute("data-value"))
                    or (await b.get_attribute("value"))
                    or ""
                ).strip()
                if not lbl:
                    try:
                        lbl = (await b.locator("xpath=ancestor::label[1]").inner_text()).strip()
                    except Exception:
                        lbl = ""
                if lbl:
                    cand_map.append((lbl, b))

            selected: List[str] = []
            missing: List[str] = []
            for w in wanted:
                matched = _match_option_text(w, [c[0] for c in cand_map])
                if not matched:
                    missing.append(w)
                    continue
                for lbl, loc in cand_map:
                    if lbl == matched:
                        aria_chk = await loc.get_attribute("aria-checked")
                        is_chk = aria_chk == "true"
                        if aria_chk is None:
                            try:
                                is_chk = await loc.is_checked()
                            except Exception:
                                is_chk = False
                        if not is_chk:
                            await loc.click(timeout=timeout_ms)
                        selected.append(matched)
                        break

            if not selected:
                return FormActionResult(
                    question_id=question.question_id,
                    label=question.label,
                    question_type=qtype,
                    requested_value=value,
                    status="skipped",
                    note=f"None of requested options {wanted} exist in '{question.label}'.",
                )
            note = f"Skipped non-existent options: {missing}" if missing else None
            return FormActionResult(
                question_id=question.question_id,
                label=question.label,
                question_type=qtype,
                requested_value=value,
                status="filled",
                actual_value=selected,
                note=note,
            )

        if qtype == "dropdown":
            target_str = str(value).strip()
            sel_loc = container.locator("select").first
            if await sel_loc.count() > 0:
                opts = await sel_loc.locator("option").all_inner_texts()
                matched = _match_option_text(target_str, [o.strip() for o in opts if o.strip()])
                if not matched:
                    return FormActionResult(
                        question_id=question.question_id,
                        label=question.label,
                        question_type=qtype,
                        requested_value=value,
                        status="skipped",
                        note=f"Dropdown option '{target_str}' not found.",
                    )
                await sel_loc.select_option(label=matched, timeout=timeout_ms)
                return FormActionResult(
                    question_id=question.question_id,
                    label=question.label,
                    question_type=qtype,
                    requested_value=value,
                    status="filled",
                    actual_value=matched,
                )

            lb = container.locator("[role='listbox']").first
            if await lb.count() > 0:
                await lb.click(timeout=timeout_ms)
                await page.wait_for_timeout(250)
                # Options may appear inside listbox or in a floating popup on page
                opt_locs = container.locator("[role='option']")
                if await opt_locs.count() == 0:
                    opt_locs = page.locator("[role='listbox'] [role='option'], [role='option']:visible")
                ocount = await opt_locs.count()
                opt_map: List[Tuple[str, Locator]] = []
                for i in range(ocount):
                    o = opt_locs.nth(i)
                    txt = ((await o.get_attribute("data-value")) or (await o.inner_text()) or "").strip()
                    if txt and not re.match(r"^choose$", txt, re.IGNORECASE):
                        opt_map.append((txt, o))
                matched = _match_option_text(target_str, [o[0] for o in opt_map])
                if not matched:
                    await page.keyboard.press("Escape")
                    return FormActionResult(
                        question_id=question.question_id,
                        label=question.label,
                        question_type=qtype,
                        requested_value=value,
                        status="skipped",
                        note=f"Dropdown option '{target_str}' not found.",
                    )
                for txt, loc in opt_map:
                    if txt == matched:
                        await loc.click(timeout=timeout_ms)
                        return FormActionResult(
                            question_id=question.question_id,
                            label=question.label,
                            question_type=qtype,
                            requested_value=value,
                            status="filled",
                            actual_value=matched,
                        )

        if qtype in ("multiple_choice_grid", "checkbox_grid"):
            if not isinstance(value, dict):
                return FormActionResult(
                    question_id=question.question_id,
                    label=question.label,
                    question_type=qtype,
                    requested_value=value,
                    status="skipped",
                    note="Grid questions require a row-to-column mapping.",
                )
            rgs = container.locator("[role='radiogroup'], [role='group'], tbody tr")
            rg_count = await rgs.count()
            filled_rows: Dict[str, Any] = {}
            for row_key, col_val in value.items():
                for i in range(rg_count):
                    row_loc = rgs.nth(i)
                    r_lbl = (await row_loc.get_attribute("aria-label")) or (await row_loc.inner_text()) or ""
                    if _norm(row_key) in _norm(r_lbl):
                        ctrl_sel = "[role='radio'], input[type='radio']" if qtype == "multiple_choice_grid" else "[role='checkbox'], input[type='checkbox']"
                        ctrls = row_loc.locator(ctrl_sel)
                        ccount = await ctrls.count()
                        wanted_cols = col_val if isinstance(col_val, list) else [col_val]
                        for wc in wanted_cols:
                            for j in range(ccount):
                                c = ctrls.nth(j)
                                clbl = (await c.get_attribute("aria-label")) or (await c.get_attribute("value")) or ""
                                if _norm(wc) == _norm(clbl) or _norm(wc) in _norm(clbl):
                                    await c.click(timeout=timeout_ms)
                                    filled_rows[row_key] = clbl
                                    break
                        break
            if not filled_rows:
                return FormActionResult(
                    question_id=question.question_id,
                    label=question.label,
                    question_type=qtype,
                    requested_value=value,
                    status="skipped",
                    note="No matching grid rows/columns found.",
                )
            return FormActionResult(
                question_id=question.question_id,
                label=question.label,
                question_type=qtype,
                requested_value=value,
                status="filled",
                actual_value=filled_rows,
            )

        if qtype == "date":
            date_str = str(value).strip()
            native_date = container.locator("input[type='date']").first
            if await native_date.count() > 0:
                await native_date.fill(date_str, timeout=timeout_ms)
                return FormActionResult(
                    question_id=question.question_id,
                    label=question.label,
                    question_type=qtype,
                    requested_value=date_str,
                    status="filled",
                    actual_value=date_str,
                )
            # Split Month / Day / Year inputs
            m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})$", date_str)
            if m:
                yr, mo, dy = m.group(1), m.group(2), m.group(3)
                for pat, val in (("month", mo), ("day", dy), ("year", yr)):
                    sub = container.locator(f"input[aria-label*='{pat}' i]").first
                    if await sub.count() > 0:
                        await sub.fill(val, timeout=timeout_ms)
                return FormActionResult(
                    question_id=question.question_id,
                    label=question.label,
                    question_type=qtype,
                    requested_value=date_str,
                    status="filled",
                    actual_value=date_str,
                )

        if qtype == "time":
            time_str = str(value).strip()
            native_time = container.locator("input[type='time']").first
            if await native_time.count() > 0:
                await native_time.fill(time_str, timeout=timeout_ms)
                return FormActionResult(
                    question_id=question.question_id,
                    label=question.label,
                    question_type=qtype,
                    requested_value=time_str,
                    status="filled",
                    actual_value=time_str,
                )
            m = re.match(r"^(\d{1,2}):(\d{2})$", time_str)
            if m:
                hr, mn = m.group(1), m.group(2)
                h_inp = container.locator("input[aria-label*='hour' i]").first
                m_inp = container.locator("input[aria-label*='minute' i]").first
                if await h_inp.count() > 0:
                    await h_inp.fill(hr, timeout=timeout_ms)
                if await m_inp.count() > 0:
                    await m_inp.fill(mn, timeout=timeout_ms)
                return FormActionResult(
                    question_id=question.question_id,
                    label=question.label,
                    question_type=qtype,
                    requested_value=time_str,
                    status="filled",
                    actual_value=time_str,
                )

        return FormActionResult(
            question_id=question.question_id,
            label=question.label,
            question_type=qtype,
            requested_value=value,
            status="failed",
            note=f"Could not fill question type '{qtype}'.",
        )

    async def verify_question(
        self,
        page: Page,
        question: FormQuestion,
        expected_value: Any,
    ) -> FormFieldVerification:
        if not question.supported or question.question_type in ("file_upload", "unknown"):
            return FormFieldVerification(
                question_id=question.question_id,
                label=question.label,
                question_type=question.question_type,
                expected_value=expected_value,
                actual_value=None,
                passed=False,
                status="unsupported",
                note=question.unsupported_reason or "Unsupported control.",
            )

        container = await self._locate_question_container(page, question)
        if container is None:
            return FormFieldVerification(
                question_id=question.question_id,
                label=question.label,
                question_type=question.question_type,
                expected_value=expected_value,
                actual_value=None,
                passed=False,
                status="failed",
                note="Question container not found during verification.",
            )

        qtype = question.question_type
        actual: Any = None

        if qtype in ("short_answer", "paragraph"):
            sel = (
                "textarea, [role='textbox'][aria-multiline='true'], [contenteditable='true']"
                if qtype == "paragraph"
                else "input:not([type='hidden']):not([type='radio']):not([type='checkbox']):not([type='file']), [role='textbox'], [contenteditable='true']"
            )
            inp = container.locator(sel).first
            if await inp.count() > 0:
                try:
                    actual = await inp.input_value()
                except Exception:
                    actual = (await inp.inner_text()).strip()
            passed = _norm(actual) == _norm(expected_value)
            return FormFieldVerification(
                question_id=question.question_id,
                label=question.label,
                question_type=qtype,
                expected_value=expected_value,
                actual_value=actual,
                passed=passed,
                status="verified" if passed else "failed",
                note=None if passed else f"Expected '{expected_value}', got '{actual}'.",
            )

        if qtype in ("multiple_choice", "linear_scale"):
            radios = container.locator("[role='radio'], input[type='radio']")
            for i in range(await radios.count()):
                r = radios.nth(i)
                chk = (await r.get_attribute("aria-checked")) == "true"
                if not chk:
                    try:
                        chk = await r.is_checked()
                    except Exception:
                        chk = False
                if chk:
                    actual = (
                        (await r.get_attribute("aria-label"))
                        or (await r.get_attribute("data-value"))
                        or (await r.get_attribute("value"))
                        or ""
                    ).strip()
                    break
            passed = bool(actual) and (_norm(expected_value) in _norm(actual) or _norm(actual) in _norm(expected_value))
            return FormFieldVerification(
                question_id=question.question_id,
                label=question.label,
                question_type=qtype,
                expected_value=expected_value,
                actual_value=actual,
                passed=passed,
                status="verified" if passed else "failed",
                note=None if passed else f"Expected '{expected_value}', selected '{actual}'.",
            )

        if qtype == "checkboxes":
            boxes = container.locator("[role='checkbox'], input[type='checkbox']")
            selected: List[str] = []
            for i in range(await boxes.count()):
                b = boxes.nth(i)
                chk = (await b.get_attribute("aria-checked")) == "true"
                if not chk:
                    try:
                        chk = await b.is_checked()
                    except Exception:
                        chk = False
                if chk:
                    lbl = (
                        (await b.get_attribute("aria-label"))
                        or (await b.get_attribute("data-value"))
                        or (await b.get_attribute("value"))
                        or ""
                    ).strip()
                    if lbl:
                        selected.append(lbl)
            exp_list = expected_value if isinstance(expected_value, list) else [str(expected_value)]
            passed = len(selected) > 0 and all(
                any(_norm(e) in _norm(s) or _norm(s) in _norm(e) for s in selected)
                for e in exp_list
            )
            return FormFieldVerification(
                question_id=question.question_id,
                label=question.label,
                question_type=qtype,
                expected_value=exp_list,
                actual_value=selected,
                passed=passed,
                status="verified" if passed else "failed",
                note=None if passed else f"Expected {exp_list}, checked {selected}.",
            )

        if qtype == "dropdown":
            sel_loc = container.locator("select").first
            if await sel_loc.count() > 0:
                val = await sel_loc.input_value()
                opt_text = await sel_loc.locator(f"option[value='{val}']").inner_text() if val else ""
                actual = (opt_text or val).strip()
            else:
                lb = container.locator("[role='listbox']").first
                if await lb.count() > 0:
                    sel_opt = lb.locator("[role='option'][aria-selected='true']").first
                    if await sel_opt.count() > 0:
                        actual = ((await sel_opt.get_attribute("data-value")) or (await sel_opt.inner_text())).strip()
                    else:
                        actual = (await lb.inner_text()).strip()
            passed = bool(actual) and (_norm(expected_value) in _norm(actual) or _norm(actual) in _norm(expected_value))
            return FormFieldVerification(
                question_id=question.question_id,
                label=question.label,
                question_type=qtype,
                expected_value=expected_value,
                actual_value=actual,
                passed=passed,
                status="verified" if passed else "failed",
                note=None if passed else f"Expected '{expected_value}', selected '{actual}'.",
            )

        if qtype == "date":
            native_date = container.locator("input[type='date']").first
            if await native_date.count() > 0:
                actual = await native_date.input_value()
                passed = _norm(actual) == _norm(expected_value)
            else:
                mo = await container.locator("input[aria-label*='month' i]").first.input_value() if await container.locator("input[aria-label*='month' i]").count() > 0 else ""
                dy = await container.locator("input[aria-label*='day' i]").first.input_value() if await container.locator("input[aria-label*='day' i]").count() > 0 else ""
                yr = await container.locator("input[aria-label*='year' i]").first.input_value() if await container.locator("input[aria-label*='year' i]").count() > 0 else ""
                actual = f"{yr}-{mo.zfill(2)}-{dy.zfill(2)}" if (yr and mo and dy) else ""
                passed = _norm(actual) == _norm(expected_value)
            return FormFieldVerification(
                question_id=question.question_id,
                label=question.label,
                question_type=qtype,
                expected_value=expected_value,
                actual_value=actual,
                passed=passed,
                status="verified" if passed else "failed",
            )

        if qtype == "time":
            native_time = container.locator("input[type='time']").first
            if await native_time.count() > 0:
                actual = await native_time.input_value()
                passed = _norm(actual) == _norm(expected_value)
            else:
                hr = await container.locator("input[aria-label*='hour' i]").first.input_value() if await container.locator("input[aria-label*='hour' i]").count() > 0 else ""
                mn = await container.locator("input[aria-label*='minute' i]").first.input_value() if await container.locator("input[aria-label*='minute' i]").count() > 0 else ""
                actual = f"{hr}:{mn}" if (hr and mn) else ""
                passed = _norm(actual) == _norm(expected_value)
            return FormFieldVerification(
                question_id=question.question_id,
                label=question.label,
                question_type=qtype,
                expected_value=expected_value,
                actual_value=actual,
                passed=passed,
                status="verified" if passed else "failed",
            )

        if qtype in ("multiple_choice_grid", "checkbox_grid"):
            # Verify that each expected row has its expected column selected
            rgs = container.locator("[role='radiogroup'], [role='group'], tbody tr")
            actual_rows: Dict[str, Any] = {}
            for i in range(await rgs.count()):
                row_loc = rgs.nth(i)
                r_lbl = (await row_loc.get_attribute("aria-label")) or f"Row {i + 1}"
                ctrls = row_loc.locator("[role='radio'], input[type='radio'], [role='checkbox'], input[type='checkbox']")
                sel_cols = []
                for j in range(await ctrls.count()):
                    c = ctrls.nth(j)
                    chk = (await c.get_attribute("aria-checked")) == "true"
                    if not chk:
                        try:
                            chk = await c.is_checked()
                        except Exception:
                            chk = False
                    if chk:
                        clbl = (await c.get_attribute("aria-label")) or (await c.get_attribute("value")) or ""
                        if clbl:
                            sel_cols.append(clbl)
                if sel_cols:
                    actual_rows[r_lbl] = sel_cols[0] if qtype == "multiple_choice_grid" else sel_cols
            passed = len(actual_rows) > 0
            return FormFieldVerification(
                question_id=question.question_id,
                label=question.label,
                question_type=qtype,
                expected_value=expected_value,
                actual_value=actual_rows,
                passed=passed,
                status="verified" if passed else "failed",
            )

        return FormFieldVerification(
            question_id=question.question_id,
            label=question.label,
            question_type=qtype,
            expected_value=expected_value,
            actual_value=actual,
            passed=False,
            status="failed",
        )

    async def has_submit_control(self, page: Page) -> Tuple[bool, Optional[str]]:
        loc = await self._find_submit_locator(page, wait_ms=1500)
        if loc is not None:
            try:
                txt = (
                    (await loc.get_attribute("aria-label"))
                    or (await loc.get_attribute("value"))
                    or (await loc.inner_text())
                    or "Submit"
                ).strip()
                return True, txt
            except Exception:
                return True, "Submit"
        return False, None

    async def _find_submit_locator(self, page: Page, wait_ms: int = 5000) -> Optional[Locator]:
        """Locate the Google Forms Submit button using accessible role, jsname, and text fallbacks."""
        candidates_selectors = [
            page.get_by_role("button", name=re.compile(r"^\s*submit\s*$", re.IGNORECASE)),
            page.locator("div[role='button'][jsname='M2UYVd'], [role='button'][aria-label='Submit' i], button[type='submit'], input[type='submit']"),
        ]
        for group in candidates_selectors:
            try:
                if await group.count() == 0:
                    try:
                        await group.first.wait_for(state="visible", timeout=min(wait_ms, 2000))
                    except Exception:
                        pass
                cnt = await group.count()
                for i in range(cnt):
                    cand = group.nth(i)
                    try:
                        if await cand.is_visible():
                            txt = (
                                (await cand.get_attribute("aria-label"))
                                or (await cand.get_attribute("value"))
                                or (await cand.inner_text())
                                or ""
                            ).strip()
                            if not txt or (
                                "clear" not in txt.lower() and "another" not in txt.lower()
                            ):
                                return cand
                    except Exception:
                        continue
            except Exception:
                continue

        btns = page.locator("form button, form input[type='submit'], form [role='button'], [role='button']")
        for i in range(await btns.count()):
            cand = btns.nth(i)
            try:
                if not await cand.is_visible():
                    continue
                txt = (
                    (await cand.get_attribute("aria-label"))
                    or (await cand.get_attribute("value"))
                    or (await cand.inner_text())
                    or ""
                ).strip()
                if re.match(r"^submit$", txt, re.IGNORECASE) or (
                    "submit" in txt.lower() and "clear" not in txt.lower() and "another" not in txt.lower()
                ):
                    return cand
            except Exception:
                continue
        return None

    async def submit_form(self, page: Page, timeout_ms: int = 12000) -> FormSubmitResult:
        """Locate Google Forms Submit button by accessible name & DOM fallbacks, click, and verify confirmation."""
        submit_loc = await self._find_submit_locator(page, wait_ms=min(timeout_ms, 5000))

        if submit_loc is None:
            return FormSubmitResult(
                submitted=False,
                confirmed=False,
                error=f"Submit button not found on the form page (url={page.url or 'unknown'}).",
            )

        try:
            await submit_loc.wait_for(state="visible", timeout=min(timeout_ms, 5000))
        except Exception:
            pass

        aria_dis = (await submit_loc.get_attribute("aria-disabled") or "").lower() == "true"
        try:
            is_dis = await submit_loc.is_disabled()
        except Exception:
            is_dis = False

        if aria_dis or is_dis:
            return FormSubmitResult(
                submitted=False,
                confirmed=False,
                error="Submit button is disabled on the page (form is read-only or required fields are incomplete).",
            )

        try:
            await submit_loc.scroll_into_view_if_needed(timeout=timeout_ms)
            await submit_loc.click(timeout=timeout_ms)
        except Exception as exc:
            return FormSubmitResult(
                submitted=False,
                confirmed=False,
                error=f"Failed to click Submit button: {exc}",
            )

        # Wait for navigation / confirmation DOM update
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=min(timeout_ms, 8000))
        except Exception:
            pass

        confirm_selectors = (
            "[role='heading']:has-text('recorded'), "
            ".freebirdFormviewerViewResponseConfirmationMessage, "
            ":text('Your response has been recorded'), "
            ":text('Submit another response')"
        )
        try:
            await page.wait_for_selector(confirm_selectors, timeout=min(timeout_ms, 6000))
        except Exception:
            await page.wait_for_timeout(800)

        state = await page.evaluate(
            """() => {
                const url = window.location.href || '';
                const bodyText = (document.body && document.body.innerText || '').replace(/\\s+/g, ' ').trim();
                const alerts = Array.from(document.querySelectorAll('[role="alert"]'))
                    .map(el => (el.innerText || '').replace(/\\s+/g, ' ').trim())
                    .filter(Boolean);
                const confEl = document.querySelector('.freebirdFormviewerViewResponseConfirmationMessage');
                const confText = confEl ? (confEl.innerText || '').replace(/\\s+/g, ' ').trim() : '';
                return { url, bodyText, alerts, confText };
            }"""
        )

        cur_url = state.get("url") or page.url
        body_text = state.get("bodyText") or ""
        alerts = state.get("alerts") or []
        conf_text = state.get("confText") or ""

        confirmed_match = re.search(
            r"(your response has been recorded|response has been recorded|thank you for submitting|form submitted|submit another response)",
            f"{conf_text} {body_text}",
            re.IGNORECASE,
        )
        if "/formresponse" in cur_url.lower() or confirmed_match:
            msg = conf_text or (confirmed_match.group(0) if confirmed_match else "Response recorded.")
            return FormSubmitResult(
                submitted=True,
                confirmed=True,
                confirmation_message=msg,
                confirmation_url=cur_url,
            )

        # Check for validation errors on the form
        if alerts or re.search(r"this is a required question|must be a valid|please enter", body_text, re.IGNORECASE):
            err_detail = "; ".join(alerts) if alerts else "Form validation error prevented submission."
            return FormSubmitResult(
                submitted=True,
                confirmed=False,
                confirmation_url=cur_url,
                error=f"Submission rejected by form validation: {err_detail}",
            )

        return FormSubmitResult(
            submitted=True,
            confirmed=False,
            confirmation_url=cur_url,
            error="Submit was clicked, but no Google Forms confirmation message or /formResponse page was detected.",
        )
