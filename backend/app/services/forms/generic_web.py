from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse
from playwright.async_api import Locator, Page

from app.services.forms.base import BaseFormPlatformAdapter
from app.services.forms.google_forms import _clean_label, _match_option_text, _norm
from app.services.forms.models import (
    FormActionResult,
    FormFieldVerification,
    FormInspectionResult,
    FormOption,
    FormQuestion,
    FormQuestionType,
    FormSubmitResult,
)

logger = logging.getLogger("zoperator.forms.generic")


class GenericWebFormsAdapter(BaseFormPlatformAdapter):
    """Universal semantic-DOM + ARIA form adapter for non-Google websites."""

    platform_name = "generic_web"

    def supports_url(self, url: str) -> bool:
        low = (url or "").lower()
        if not low:
            return False
        if any(pat in low for pat in ("docs.google.com/forms", "forms.gle", "google.com/forms")):
            return False
        return low.startswith("http://") or low.startswith("https://") or low.startswith("file://")

    async def wait_until_ready(self, page: Page, timeout_ms: int = 15000) -> None:
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=timeout_ms)
        except Exception:
            pass
        try:
            await page.wait_for_load_state("load", timeout=min(timeout_ms, 8000))
        except Exception:
            pass
        try:
            await page.wait_for_selector(
                "form input:not([type='hidden']), form textarea, form select, [role='radiogroup'], [role='listbox']",
                timeout=min(timeout_ms, 8000),
            )
        except Exception:
            await page.wait_for_timeout(400)

    async def inspect_form(self, page: Page) -> FormInspectionResult:
        raw = await page.evaluate(
            """() => {
                const clean = (s) => (s || '').replace(/\\s+/g, ' ').trim();
                const isVisible = (el) => {
                    if (!el) return false;
                    const st = window.getComputedStyle(el);
                    if (!st || st.display === 'none' || st.visibility === 'hidden') return false;
                    const r = el.getBoundingClientRect();
                    return r.width > 0 || r.height > 0;
                };

                // Choose the primary form (the one with the most visible non-hidden fields)
                const forms = Array.from(document.querySelectorAll('form')).filter(isVisible);
                let formEl = document.body;
                let bestScore = -1;
                for (const f of forms) {
                    const cnt = f.querySelectorAll('input:not([type="hidden"]):not([type="submit"]):not([type="button"]), textarea, select').length;
                    if (cnt > bestScore) {
                        bestScore = cnt;
                        formEl = f;
                    }
                }

                const formTitle = clean(document.querySelector('h1, h2, legend')?.innerText) || document.title || '';

                const getLabelForControl = (el) => {
                    if (!el) return '';
                    const id = el.getAttribute('id');
                    if (id) {
                        const lbl = formEl.querySelector(`label[for="${CSS.escape(id)}"]`) || document.querySelector(`label[for="${CSS.escape(id)}"]`);
                        if (lbl) return clean(lbl.innerText);
                    }
                    const ariaLabel = el.getAttribute('aria-label');
                    if (ariaLabel) return clean(ariaLabel);
                    const labelledBy = el.getAttribute('aria-labelledby');
                    if (labelledBy) {
                        const txt = labelledBy.split(/\\s+/).map(i => clean(document.getElementById(i)?.innerText)).filter(Boolean).join(' ');
                        if (txt) return txt;
                    }
                    const parentLabel = el.closest('label');
                    if (parentLabel) {
                        const clone = parentLabel.cloneNode(true);
                        clone.querySelectorAll('input, select, textarea').forEach(n => n.remove());
                        const t = clean(clone.innerText);
                        if (t) return t;
                    }
                    // Look at preceding sibling or parent paragraph/label
                    const p = el.closest('p, div, li, tr');
                    if (p) {
                        const lbl = p.querySelector('label, legend, strong, span');
                        if (lbl && !lbl.contains(el)) {
                            const t = clean(lbl.innerText);
                            if (t && t.length < 120) return t;
                        }
                    }
                    return clean(el.getAttribute('placeholder') || el.getAttribute('name') || el.getAttribute('id') || '');
                };

                const questions = [];
                const handledControls = new Set();

                // 1. Discover radio groups by name or fieldset/[role="radiogroup"]
                const radiosByName = new Map();
                Array.from(formEl.querySelectorAll('input[type="radio"]')).filter(isVisible).forEach(r => {
                    const key = r.getAttribute('name') || ('__anon_' + radiosByName.size);
                    if (!radiosByName.has(key)) radiosByName.set(key, []);
                    radiosByName.get(key).push(r);
                });

                radiosByName.forEach((radios, nameKey) => {
                    radios.forEach(r => handledControls.add(r));
                    const container = radios[0].closest('fieldset, [role="radiogroup"], [role="group"]');
                    let rawLabel = '';
                    if (container) {
                        const leg = container.querySelector('legend, [role="heading"], h2, h3, h4');
                        rawLabel = clean(leg?.innerText) || clean(container.getAttribute('aria-label')) || '';
                    }
                    if (!rawLabel) rawLabel = nameKey.startsWith('__anon_') ? 'Choice' : nameKey;
                    const req = radios.some(r => r.required || r.getAttribute('aria-required') === 'true')
                        || (container && container.getAttribute('aria-required') === 'true');
                    const options = radios.map(r => {
                        let optLabel = '';
                        if (r.id) {
                            const lbl = document.querySelector(`label[for="${CSS.escape(r.id)}"]`);
                            if (lbl) optLabel = clean(lbl.innerText);
                        }
                        if (!optLabel) {
                            const pLbl = r.closest('label');
                            if (pLbl) {
                                const c = pLbl.cloneNode(true);
                                c.querySelectorAll('input').forEach(n => n.remove());
                                optLabel = clean(c.innerText);
                            }
                        }
                        optLabel = optLabel || clean(r.getAttribute('aria-label') || r.value);
                        return { label: optLabel, value: r.value || optLabel, selected: !!r.checked };
                    }).filter(o => o.label);

                    questions.push({
                        raw_label: rawLabel,
                        question_type: 'multiple_choice',
                        required: !!req,
                        options,
                        control_hint: nameKey.startsWith('__anon_') ? 'radio' : `input[type="radio"][name="${nameKey}"]`,
                        supported: true,
                    });
                });

                // 2. Discover checkbox groups (by fieldset or name)
                const checkboxes = Array.from(formEl.querySelectorAll('input[type="checkbox"]')).filter(isVisible);
                const cbByGroup = new Map();
                checkboxes.forEach((cb, idx) => {
                    const fs = cb.closest('fieldset, [role="group"]');
                    const key = fs ? ('fs_' + Array.from(formEl.querySelectorAll('fieldset, [role="group"]')).indexOf(fs)) : (cb.getAttribute('name') || ('cb_' + idx));
                    if (!cbByGroup.has(key)) cbByGroup.set(key, { fs, boxes: [] });
                    cbByGroup.get(key).boxes.push(cb);
                });

                cbByGroup.forEach(({ fs, boxes }, key) => {
                    boxes.forEach(b => handledControls.add(b));
                    let rawLabel = '';
                    if (fs) {
                        const leg = fs.querySelector('legend, [role="heading"], h2, h3, h4');
                        rawLabel = clean(leg?.innerText) || clean(fs.getAttribute('aria-label')) || '';
                    }
                    const options = boxes.map(b => {
                        let optLabel = '';
                        if (b.id) {
                            const lbl = document.querySelector(`label[for="${CSS.escape(b.id)}"]`);
                            if (lbl) optLabel = clean(lbl.innerText);
                        }
                        if (!optLabel) {
                            const pLbl = b.closest('label');
                            if (pLbl) {
                                const c = pLbl.cloneNode(true);
                                c.querySelectorAll('input').forEach(n => n.remove());
                                optLabel = clean(c.innerText);
                            }
                        }
                        optLabel = optLabel || clean(b.getAttribute('aria-label') || b.value);
                        return { label: optLabel, value: b.value || optLabel, selected: !!b.checked };
                    }).filter(o => o.label);

                    if (!rawLabel) {
                        rawLabel = options.length === 1 ? options[0].label : (boxes[0].getAttribute('name') || 'Options');
                    }
                    const req = boxes.some(b => b.required || b.getAttribute('aria-required') === 'true');
                    const nameAttr = boxes[0].getAttribute('name');
                    questions.push({
                        raw_label: rawLabel,
                        question_type: 'checkboxes',
                        required: !!req,
                        options,
                        control_hint: nameAttr ? `input[type="checkbox"][name="${nameAttr}"]` : 'input[type="checkbox"]',
                        supported: true,
                    });
                });

                // 3. Discover remaining controls in DOM order (inputs, textareas, selects)
                const otherControls = Array.from(
                    formEl.querySelectorAll('input, textarea, select')
                ).filter((el) => {
                    if (handledControls.has(el) || !isVisible(el)) return false;
                    const t = (el.getAttribute('type') || 'text').toLowerCase();
                    if (['hidden', 'submit', 'button', 'reset', 'image'].includes(t)) return false;
                    return true;
                });

                otherControls.forEach((el) => {
                    const tag = el.tagName.toLowerCase();
                    const t = (el.getAttribute('type') || 'text').toLowerCase();
                    const rawLabel = getLabelForControl(el);
                    const req = el.required || el.getAttribute('aria-required') === 'true';
                    const nameAttr = el.getAttribute('name');
                    const idAttr = el.getAttribute('id');
                    let hint = tag;
                    if (idAttr) hint = `#${idAttr}`;
                    else if (nameAttr) hint = `${tag}[name="${nameAttr}"]`;

                    if (t === 'file') {
                        questions.push({
                            raw_label: rawLabel || 'File Upload',
                            question_type: 'file_upload',
                            required: !!req,
                            options: [],
                            control_hint: hint,
                            supported: false,
                            unsupported_reason: 'File upload controls require manual human file selection.',
                        });
                        return;
                    }

                    let qType = 'short_answer';
                    let options = [];
                    if (tag === 'select') {
                        qType = 'dropdown';
                        options = Array.from(el.options)
                            .filter(o => !o.disabled && o.value !== '')
                            .map(o => ({ label: clean(o.text), value: o.value, selected: o.selected }));
                    } else if (tag === 'textarea') {
                        qType = 'paragraph';
                    } else if (t === 'date') {
                        qType = 'date';
                    } else if (t === 'time') {
                        qType = 'time';
                    }

                    questions.push({
                        raw_label: rawLabel,
                        question_type: qType,
                        required: !!req,
                        options,
                        control_hint: hint,
                        supported: true,
                    });
                });

                // Submit button detection
                let submitLabel = null;
                const subBtns = Array.from(formEl.querySelectorAll('button[type="submit"], input[type="submit"], button:not([type]), [role="button"]')).filter(isVisible);
                for (const b of subBtns) {
                    const txt = clean(b.getAttribute('aria-label') || b.value || b.innerText);
                    if (b.matches('button[type="submit"], input[type="submit"]') || /submit|send|order|register|sign up|continue/i.test(txt)) {
                        submitLabel = txt || 'Submit';
                        break;
                    }
                }

                return {
                    form_title: formTitle,
                    has_form_tag: forms.length > 0,
                    questions,
                    has_submit_button: !!submitLabel,
                    submit_label: submitLabel,
                };
            }"""
        )

        questions: List[FormQuestion] = []
        warnings: List[str] = []
        missing_label_count = 0

        for idx, item in enumerate(raw.get("questions") or [], start=1):
            label_cleaned, star_req = _clean_label(item.get("raw_label") or "")
            if not label_cleaned:
                missing_label_count += 1
                label_cleaned = f"Field {idx} (Unlabeled)"
                warnings.append(f"Field {idx} is missing a visible label.")
            options = [FormOption(**o) for o in (item.get("options") or [])]
            q_type: FormQuestionType = item.get("question_type") or "unknown"
            questions.append(
                FormQuestion(
                    question_id=f"q_{idx}",
                    index=idx,
                    label=label_cleaned,
                    question_type=q_type,
                    required=bool(item.get("required")) or star_req,
                    options=options,
                    control_hint=item.get("control_hint"),
                    supported=bool(item.get("supported", True)),
                    unsupported_reason=item.get("unsupported_reason"),
                    confidence=0.8 if "Unlabeled" in label_cleaned else 1.0,
                )
            )

        if not questions:
            confidence = 0.0
            warnings.append("No recognizable form fields were detected on the page.")
        else:
            labeled_ratio = (len(questions) - missing_label_count) / len(questions)
            confidence = round(max(0.0, min(1.0, 0.7 + 0.3 * labeled_ratio)), 2)

        return FormInspectionResult(
            platform=self.platform_name,
            url=page.url,
            title=raw.get("form_title") or None,
            questions=questions,
            has_submit_button=bool(raw.get("has_submit_button")),
            submit_label=raw.get("submit_label"),
            confidence=confidence,
            warnings=warnings,
        )

    async def _locate_control(self, page: Page, question: FormQuestion) -> Optional[Locator]:
        if question.control_hint and (
            question.control_hint.startswith("#")
            or "[" in question.control_hint
        ):
            loc = page.locator(question.control_hint).first
            if await loc.count() > 0:
                return loc
        if question.label and not question.label.startswith("Field "):
            by_lbl = page.get_by_label(question.label, exact=False).first
            if await by_lbl.count() > 0:
                return by_lbl
            by_ph = page.get_by_placeholder(question.label, exact=False).first
            if await by_ph.count() > 0:
                return by_ph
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
                note=question.unsupported_reason or f"Unsupported field type: {question.question_type}",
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

        qtype = question.question_type

        if qtype in ("short_answer", "paragraph", "date", "time"):
            loc = await self._locate_control(page, question)
            if loc is None:
                return FormActionResult(
                    question_id=question.question_id,
                    label=question.label,
                    question_type=qtype,
                    requested_value=value,
                    status="failed",
                    note=f"Could not locate control for '{question.label}'.",
                )
            if not await loc.is_enabled():
                return FormActionResult(
                    question_id=question.question_id,
                    label=question.label,
                    question_type=qtype,
                    requested_value=value,
                    status="failed",
                    note=f"Control for '{question.label}' is disabled.",
                )
            text_val = str(value).strip()
            await loc.scroll_into_view_if_needed(timeout=timeout_ms)
            await loc.fill(text_val, timeout=timeout_ms)
            return FormActionResult(
                question_id=question.question_id,
                label=question.label,
                question_type=qtype,
                requested_value=text_val,
                status="filled",
                actual_value=text_val,
            )

        if qtype == "dropdown":
            loc = await self._locate_control(page, question)
            if loc is None:
                return FormActionResult(
                    question_id=question.question_id,
                    label=question.label,
                    question_type=qtype,
                    requested_value=value,
                    status="failed",
                    note=f"Dropdown '{question.label}' not found.",
                )
            target_str = str(value).strip()
            opts = await loc.locator("option").all_inner_texts()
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
            await loc.select_option(label=matched, timeout=timeout_ms)
            return FormActionResult(
                question_id=question.question_id,
                label=question.label,
                question_type=qtype,
                requested_value=value,
                status="filled",
                actual_value=matched,
            )

        if qtype == "multiple_choice":
            target_str = str(value).strip()
            matched_opt = _match_option_text(target_str, [o.label for o in question.options])
            if not matched_opt:
                return FormActionResult(
                    question_id=question.question_id,
                    label=question.label,
                    question_type=qtype,
                    requested_value=value,
                    status="skipped",
                    note=f"Option '{target_str}' does not exist in '{question.label}'.",
                )
            radio_loc = page.get_by_label(matched_opt, exact=False).first
            if await radio_loc.count() == 0 and question.control_hint:
                radios = page.locator(question.control_hint)
                for i in range(await radios.count()):
                    r = radios.nth(i)
                    v = (await r.get_attribute("value") or "").strip()
                    if _norm(v) == _norm(matched_opt):
                        radio_loc = r
                        break
            if await radio_loc.count() == 0:
                return FormActionResult(
                    question_id=question.question_id,
                    label=question.label,
                    question_type=qtype,
                    requested_value=value,
                    status="failed",
                    note=f"Could not locate radio button '{matched_opt}'.",
                )
            await radio_loc.scroll_into_view_if_needed(timeout=timeout_ms)
            await radio_loc.check(timeout=timeout_ms)
            return FormActionResult(
                question_id=question.question_id,
                label=question.label,
                question_type=qtype,
                requested_value=value,
                status="filled",
                actual_value=matched_opt,
            )

        if qtype == "checkboxes":
            wanted = [v.strip() for v in (value if isinstance(value, list) else str(value).split(",")) if str(v).strip()]
            selected: List[str] = []
            for w in wanted:
                matched_opt = _match_option_text(w, [o.label for o in question.options])
                if not matched_opt:
                    continue
                cb_loc = page.get_by_label(matched_opt, exact=False).first
                if await cb_loc.count() == 0 and question.control_hint:
                    cbs = page.locator(question.control_hint)
                    for i in range(await cbs.count()):
                        c = cbs.nth(i)
                        v = (await c.get_attribute("value") or "").strip()
                        if _norm(v) == _norm(matched_opt):
                            cb_loc = c
                            break
                if await cb_loc.count() > 0:
                    await cb_loc.scroll_into_view_if_needed(timeout=timeout_ms)
                    if not await cb_loc.is_checked():
                        await cb_loc.check(timeout=timeout_ms)
                    selected.append(matched_opt)

            if not selected:
                return FormActionResult(
                    question_id=question.question_id,
                    label=question.label,
                    question_type=qtype,
                    requested_value=value,
                    status="skipped",
                    note=f"None of requested options {wanted} exist in '{question.label}'.",
                )
            return FormActionResult(
                question_id=question.question_id,
                label=question.label,
                question_type=qtype,
                requested_value=value,
                status="filled",
                actual_value=selected,
            )

        return FormActionResult(
            question_id=question.question_id,
            label=question.label,
            question_type=qtype,
            requested_value=value,
            status="failed",
            note=f"Unsupported field type '{qtype}'.",
        )

    async def verify_question(
        self,
        page: Page,
        question: FormQuestion,
        expected_value: Any,
    ) -> FormFieldVerification:
        if not question.supported:
            return FormFieldVerification(
                question_id=question.question_id,
                label=question.label,
                question_type=question.question_type,
                expected_value=expected_value,
                actual_value=None,
                passed=False,
                status="unsupported",
                note=question.unsupported_reason,
            )

        qtype = question.question_type
        actual: Any = None

        if qtype in ("short_answer", "paragraph", "date", "time"):
            loc = await self._locate_control(page, question)
            if loc is not None:
                actual = await loc.input_value()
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

        if qtype == "dropdown":
            loc = await self._locate_control(page, question)
            if loc is not None:
                val = await loc.input_value()
                if val:
                    opt_loc = loc.locator(f"option[value='{val}']").first
                    actual = (await opt_loc.inner_text()).strip() if await opt_loc.count() > 0 else val
            passed = bool(actual) and (_norm(expected_value) in _norm(actual) or _norm(actual) in _norm(expected_value))
            return FormFieldVerification(
                question_id=question.question_id,
                label=question.label,
                question_type=qtype,
                expected_value=expected_value,
                actual_value=actual,
                passed=passed,
                status="verified" if passed else "failed",
            )

        if qtype == "multiple_choice":
            for opt in question.options:
                r_loc = page.get_by_label(opt.label, exact=False).first
                if await r_loc.count() > 0 and await r_loc.is_checked():
                    actual = opt.label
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
            )

        if qtype == "checkboxes":
            selected: List[str] = []
            for opt in question.options:
                cb_loc = page.get_by_label(opt.label, exact=False).first
                if await cb_loc.count() > 0 and await cb_loc.is_checked():
                    selected.append(opt.label)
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
        btns = page.locator("form button[type='submit'], form input[type='submit'], form button:not([type])")
        for i in range(await btns.count()):
            b = btns.nth(i)
            try:
                if await b.is_visible():
                    txt = ((await b.get_attribute("aria-label")) or (await b.get_attribute("value")) or (await b.inner_text()) or "").strip()
                    return True, (txt or "Submit")
            except Exception:
                continue
        return False, None

    async def submit_form(self, page: Page, timeout_ms: int = 12000) -> FormSubmitResult:
        """Click the form's Submit button and verify real post-submit confirmation."""
        prev_url = page.url
        submit_loc: Optional[Locator] = None

        btns = page.locator("form button[type='submit'], form input[type='submit'], form button:not([type]), [role='button']")
        for i in range(await btns.count()):
            cand = btns.nth(i)
            try:
                if not await cand.is_visible():
                    continue
                txt = ((await cand.get_attribute("aria-label")) or (await cand.get_attribute("value")) or (await cand.inner_text()) or "").strip()
                if await cand.evaluate("el => el.matches('button[type=\"submit\"], input[type=\"submit\"]')") or re.search(
                    r"submit|send|order|register|sign up|continue", txt, re.IGNORECASE
                ):
                    submit_loc = cand
                    break
            except Exception:
                continue

        if submit_loc is None:
            return FormSubmitResult(submitted=False, confirmed=False, error="Submit button not found on the form page.")

        if not await submit_loc.is_enabled():
            return FormSubmitResult(submitted=False, confirmed=False, error="Submit button is disabled on the page.")

        # Check HTML5 native constraint validation before clicking
        invalid_msgs = await page.evaluate(
            """() => Array.from(document.querySelectorAll('form :invalid'))
                .map(el => (el.getAttribute('name') || el.getAttribute('aria-label') || el.tagName) + ': ' + (el.validationMessage || 'invalid'))"""
        )
        if invalid_msgs:
            return FormSubmitResult(
                submitted=False,
                confirmed=False,
                error=f"Form validation prevented submission: {'; '.join(invalid_msgs)}",
            )

        try:
            async with page.expect_navigation(wait_until="domcontentloaded", timeout=min(timeout_ms, 8000)):
                await submit_loc.click(timeout=timeout_ms)
        except Exception:
            try:
                await submit_loc.click(timeout=timeout_ms)
            except Exception as exc:
                return FormSubmitResult(submitted=False, confirmed=False, error=f"Failed to click Submit: {exc}")
            await page.wait_for_timeout(1200)

        state = await page.evaluate(
            """() => {
                const url = window.location.href || '';
                const bodyText = (document.body && document.body.innerText || '').replace(/\\s+/g, ' ').trim();
                const hasForm = !!document.querySelector('form input:not([type="hidden"]), form textarea, form select');
                const alerts = Array.from(document.querySelectorAll('[role="alert"], .error, .invalid-feedback'))
                    .map(e => (e.innerText || '').replace(/\\s+/g, ' ').trim())
                    .filter(Boolean);
                return { url, bodyText, hasForm, alerts };
            }"""
        )

        cur_url = state.get("url") or page.url
        body_text = state.get("bodyText") or ""
        has_form = bool(state.get("hasForm"))
        alerts = state.get("alerts") or []

        if alerts:
            return FormSubmitResult(
                submitted=True,
                confirmed=False,
                confirmation_url=cur_url,
                error=f"Submission error reported: {'; '.join(alerts)}",
            )

        confirmed_text = re.search(
            r"(thank you|thanks for|submitted|received|recorded|success|confirmation|\"form\":\s*\{)",
            body_text,
            re.IGNORECASE,
        )
        url_changed = cur_url != prev_url and urlparse(cur_url).path != urlparse(prev_url).path

        if confirmed_text or (url_changed and not has_form):
            return FormSubmitResult(
                submitted=True,
                confirmed=True,
                confirmation_message=body_text[:240] if body_text else "Form submission confirmed.",
                confirmation_url=cur_url,
            )

        return FormSubmitResult(
            submitted=True,
            confirmed=False,
            confirmation_url=cur_url,
            error="Submit was clicked, but no confirmation page or success message was detected.",
        )
