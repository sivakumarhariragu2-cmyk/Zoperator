from __future__ import annotations

import asyncio
from dataclasses import dataclass
import difflib
import json
import logging
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple, Type, TypeVar

from fastapi import status
from pydantic import BaseModel, Field, ValidationError

from app.schemas.document import (
    DocumentAnalysisMode,
    DocumentAnalyzeResponse,
    DocumentChatMessage,
    DocumentChatResponse,
    DocumentCitation,
    DocumentCompareResponse,
    DocumentDiffItem,
)
from app.services.ai_router import (
    AIInvalidResponseError,
    AIMissingCredentialsError,
    AIProviderError,
    AIRateLimitError,
    AITimeoutError,
    RETRYABLE_STATUS_CODES,
)
from app.services.gemini_provider import GeminiProvider, _strip_markdown_fences
from app.services.groq_provider import GroqProvider, _extract_json_object

logger = logging.getLogger("zoperator.documents.ai")

_TModel = TypeVar("_TModel", bound=BaseModel)

_STOPWORDS = frozenset(
    {
        "the", "a", "an", "and", "or", "of", "to", "in", "on", "at", "for", "is",
        "are", "was", "were", "be", "been", "by", "with", "from", "this", "that",
        "what", "which", "who", "whom", "when", "where", "why", "how", "does", "do",
        "did", "can", "could", "would", "should", "about", "into", "it", "its",
    }
)


@dataclass
class PageChunk:
    page_number: int
    chunk_index: int
    text: str


class _AICitation(BaseModel):
    page_number: int = Field(..., ge=1)
    excerpt: str = ""


class _AIAnalyzeOutput(BaseModel):
    summary: str = Field(..., min_length=1)
    key_points: List[str] = Field(default_factory=list)
    citations: List[_AICitation] = Field(default_factory=list)


class _AIChatOutput(BaseModel):
    answer: str = Field(..., min_length=1)
    insufficient_context: bool = False
    citations: List[_AICitation] = Field(default_factory=list)


class _AICompareOutput(BaseModel):
    ai_summary: str = Field(..., min_length=1)
    key_changes: List[str] = Field(default_factory=list)


def chunk_document_pages(
    payload: Dict[str, Any],
    chunk_size: int = 1800,
    overlap: int = 200,
    page_numbers: Optional[Sequence[int]] = None,
) -> List[PageChunk]:
    """Split extracted/edited document pages into bounded page-aware chunks."""
    pages = payload.get("pages") or []
    allowed_pages = set(page_numbers) if page_numbers else None
    chunks: List[PageChunk] = []

    for p in pages:
        pnum = int(p.get("page_number") or 1)
        if allowed_pages is not None and pnum not in allowed_pages:
            continue
        parts: List[str] = []
        txt = (p.get("text") or "").strip()
        if txt:
            parts.append(txt)
        for tbl in p.get("tables") or []:
            headers = tbl.get("headers") or []
            rows = tbl.get("rows") or []
            if headers or rows:
                t_lines = [f"[Table: {tbl.get('name', 'Table')}]"]
                if headers:
                    t_lines.append(" | ".join(str(h) for h in headers))
                for r in rows[:50]:
                    t_lines.append(" | ".join(str(c) for c in r))
                parts.append("\n".join(t_lines))

        full_page_text = "\n\n".join(parts).strip()
        if not full_page_text:
            continue

        if len(full_page_text) <= chunk_size:
            chunks.append(PageChunk(page_number=pnum, chunk_index=0, text=full_page_text))
            continue

        step = max(chunk_size - overlap, 200)
        idx = 0
        pos = 0
        while pos < len(full_page_text):
            piece = full_page_text[pos : pos + chunk_size].strip()
            if piece:
                chunks.append(PageChunk(page_number=pnum, chunk_index=idx, text=piece))
                idx += 1
            if pos + chunk_size >= len(full_page_text):
                break
            pos += step

    return chunks


def _tokenize(text: str) -> List[str]:
    return [
        tok
        for tok in re.findall(r"[a-zA-Z0-9\u0B80-\u0BFF]{2,}", (text or "").lower())
        if tok not in _STOPWORDS
    ]


def select_relevant_chunks(
    chunks: List[PageChunk],
    query: Optional[str] = None,
    max_chunks: int = 8,
    max_chars: int = 12000,
) -> List[PageChunk]:
    """
    Select relevant chunks for Q&A or representative chunks across large documents
    without sending the entire document blindly to AI.
    """
    if not chunks:
        return []

    if query and query.strip():
        q_tokens = _tokenize(query)
        q_low = query.strip().lower()
        scored: List[Tuple[float, int, PageChunk]] = []
        for pos, ch in enumerate(chunks):
            c_low = ch.text.lower()
            c_tokens = set(_tokenize(ch.text))
            overlap_score = sum(1.0 for t in q_tokens if t in c_tokens)
            phrase_bonus = 2.0 if len(q_low) >= 6 and q_low in c_low else 0.0
            scored.append((overlap_score + phrase_bonus, -pos, ch))

        # Sort highest score first; tie-break by earlier appearance
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        chosen: List[PageChunk] = []
        total_chars = 0
        for score, _neg_pos, ch in scored:
            if len(chosen) >= max_chunks:
                break
            if total_chars + len(ch.text) > max_chars and chosen:
                continue
            chosen.append(ch)
            total_chars += len(ch.text)
        chosen.sort(key=lambda c: (c.page_number, c.chunk_index))
        return chosen

    # For summarize / explain / key_points: sample evenly across the entire document
    if len(chunks) <= max_chunks and sum(len(c.text) for c in chunks) <= max_chars:
        return chunks

    selected: List[PageChunk] = []
    total_chars = 0
    step = max(len(chunks) / max_chunks, 1.0)
    used_indices = set()
    for i in range(max_chunks):
        idx = min(int(round(i * step)), len(chunks) - 1)
        if idx in used_indices:
            continue
        used_indices.add(idx)
        ch = chunks[idx]
        if total_chars + len(ch.text) > max_chars and selected:
            break
        selected.append(ch)
        total_chars += len(ch.text)
    return selected


def compute_structural_diff(
    payload_a: Dict[str, Any],
    payload_b: Dict[str, Any],
    max_diffs: int = 40,
) -> Tuple[int, int, int, List[DocumentDiffItem]]:
    """Compute deterministic line-by-line additions, removals, and modifications between two documents."""
    pages_a = {int(p.get("page_number") or i + 1): (p.get("text") or "") for i, p in enumerate(payload_a.get("pages") or [])}
    pages_b = {int(p.get("page_number") or i + 1): (p.get("text") or "") for i, p in enumerate(payload_b.get("pages") or [])}
    all_page_nums = sorted(set(pages_a.keys()) | set(pages_b.keys()))

    additions = 0
    removals = 0
    modifications = 0
    diffs: List[DocumentDiffItem] = []

    for pnum in all_page_nums:
        lines_a = [ln.strip() for ln in pages_a.get(pnum, "").splitlines() if ln.strip()]
        lines_b = [ln.strip() for ln in pages_b.get(pnum, "").splitlines() if ln.strip()]
        sm = difflib.SequenceMatcher(None, lines_a, lines_b)
        loc = f"Page {pnum}"
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag == "equal":
                continue
            if tag == "insert":
                for line in lines_b[j1:j2]:
                    additions += 1
                    if len(diffs) < max_diffs:
                        diffs.append(DocumentDiffItem(change_type="added", location=loc, after=line))
            elif tag == "delete":
                for line in lines_a[i1:i2]:
                    removals += 1
                    if len(diffs) < max_diffs:
                        diffs.append(DocumentDiffItem(change_type="removed", location=loc, before=line))
            elif tag == "replace":
                before_blk = "\n".join(lines_a[i1:i2])
                after_blk = "\n".join(lines_b[j1:j2])
                modifications += max(i2 - i1, j2 - j1)
                if len(diffs) < max_diffs:
                    diffs.append(
                        DocumentDiffItem(
                            change_type="modified",
                            location=loc,
                            before=before_blk,
                            after=after_blk,
                        )
                    )

    return additions, removals, modifications, diffs


class DocumentAIService:
    """
    Grounded Document Intelligence AI service reusing Gemini (primary) + Groq (fallback).
    Never invents facts absent from the document and never sends entire large documents blindly.
    """

    def __init__(
        self,
        gemini: Optional[GeminiProvider] = None,
        groq: Optional[GroqProvider] = None,
    ) -> None:
        self.gemini = gemini or GeminiProvider()
        self.groq = groq or GroqProvider()

    async def _call_gemini_json(
        self,
        system_instruction: str,
        user_prompt: str,
        schema: Type[_TModel],
    ) -> Tuple[_TModel, str, Optional[str]]:
        from google.genai import errors as genai_errors
        from google.genai import types as genai_types

        client = self.gemini._get_client()
        config = genai_types.GenerateContentConfig(
            system_instruction=system_instruction,
            response_mime_type="application/json",
            response_schema=schema,
            temperature=0.1,
        )
        try:
            response = await asyncio.wait_for(
                client.aio.models.generate_content(
                    model=self.gemini.model,
                    contents=user_prompt,
                    config=config,
                ),
                timeout=self.gemini.timeout_seconds,
            )
        except (asyncio.TimeoutError, TimeoutError) as exc:
            raise AITimeoutError("gemini", self.gemini.timeout_seconds) from exc
        except genai_errors.APIError as exc:
            code = getattr(exc, "code", None)
            if code == 429:
                raise AIRateLimitError("gemini", str(exc)) from exc
            raise AIProviderError(
                f"Gemini document AI error: {exc}",
                status_code=code if isinstance(code, int) and 400 <= code < 600 else status.HTTP_502_BAD_GATEWAY,
                provider="gemini",
                retryable=code in RETRYABLE_STATUS_CODES,
            ) from exc
        except Exception as exc:
            raise AIProviderError(
                f"Gemini document AI failed: {exc}",
                status_code=status.HTTP_502_BAD_GATEWAY,
                provider="gemini",
                retryable=True,
            ) from exc

        raw_text = (getattr(response, "text", None) or "").strip()
        if not raw_text:
            raise AIInvalidResponseError("gemini", "empty response")
        try:
            parsed = schema.model_validate_json(_strip_markdown_fences(raw_text))
            return parsed, "gemini", self.gemini.model
        except ValidationError as exc:
            raise AIInvalidResponseError("gemini", f"schema validation failed: {exc}") from exc

    async def _call_groq_json(
        self,
        system_instruction: str,
        user_prompt: str,
        schema: Type[_TModel],
    ) -> Tuple[_TModel, str, Optional[str]]:
        import groq as groq_sdk

        client = self.groq._get_client()
        messages = [
            {"role": "system", "content": system_instruction},
            {"role": "user", "content": user_prompt},
        ]
        try:
            completion = await asyncio.wait_for(
                client.chat.completions.create(
                    model=self.groq.model,
                    messages=messages,
                    temperature=0.1,
                    max_completion_tokens=4096,
                    response_format={"type": "json_object"},
                ),
                timeout=self.groq.timeout_seconds,
            )
        except (asyncio.TimeoutError, TimeoutError) as exc:
            raise AITimeoutError("groq", self.groq.timeout_seconds) from exc
        except groq_sdk.RateLimitError as exc:
            raise AIRateLimitError("groq", str(exc)) from exc
        except groq_sdk.APIStatusError as exc:
            code = getattr(exc, "status_code", None)
            raise AIProviderError(
                f"Groq document AI error: {exc}",
                status_code=code if isinstance(code, int) and 400 <= code < 600 else status.HTTP_502_BAD_GATEWAY,
                provider="groq",
                retryable=code in RETRYABLE_STATUS_CODES,
            ) from exc
        except Exception as exc:
            raise AIProviderError(
                f"Groq document AI failed: {exc}",
                status_code=status.HTTP_502_BAD_GATEWAY,
                provider="groq",
                retryable=False,
            ) from exc

        choices = getattr(completion, "choices", None) or []
        raw_text = (getattr(choices[0].message, "content", None) or "").strip() if choices else ""
        if not raw_text:
            raise AIInvalidResponseError("groq", "empty response")
        try:
            parsed = schema.model_validate_json(_extract_json_object(raw_text))
            return parsed, "groq", self.groq.model
        except ValidationError as exc:
            raise AIInvalidResponseError("groq", f"schema validation failed: {exc}") from exc

    async def _invoke_with_fallback(
        self,
        system_instruction: str,
        user_prompt: str,
        schema: Type[_TModel],
    ) -> Tuple[_TModel, str, Optional[str]]:
        try:
            return await self._call_gemini_json(system_instruction, user_prompt, schema)
        except AIProviderError as exc:
            if not exc.retryable:
                raise
            logger.warning("Gemini document AI retryable failure (%s); falling back to Groq", exc.message)
            return await self._call_groq_json(system_instruction, user_prompt, schema)

    async def analyze_document(
        self,
        doc_id: str,
        filename: str,
        payload: Dict[str, Any],
        mode: DocumentAnalysisMode,
        page_numbers: Optional[List[int]] = None,
    ) -> DocumentAnalyzeResponse:
        all_chunks = chunk_document_pages(payload, page_numbers=page_numbers)
        if not all_chunks:
            raise AIProviderError(
                "Document contains no extracted text or tables to analyze.",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                retryable=False,
            )
        selected = select_relevant_chunks(all_chunks, query=None, max_chunks=8, max_chars=12000)
        context_block = "\n\n".join(
            f"[Page {ch.page_number}]\n{ch.text}" for ch in selected
        )

        mode_instructions = {
            "summarize": "Provide a clear, concise summary grounded strictly in the provided excerpts.",
            "key_points": "Extract the most important key points, facts, dates, figures, and action items.",
            "explain": "Explain the document content in simple, easy-to-understand language without jargon.",
        }[mode]

        system_inst = (
            "You are Z-Operator's Document Intelligence analyst. "
            "Return ONLY valid JSON with keys: `summary` (string), `key_points` (list of strings), "
            "`citations` (list of `{page_number: int, excerpt: string}`).\n"
            "Rules:\n"
            "- Ground EVERY statement strictly in the provided document excerpts.\n"
            "- NEVER invent facts, numbers, or details absent from the excerpts.\n"
            "- Cite exact `page_number` values from `[Page N]` markers."
        )
        user_prompt = (
            f"Document: {filename}\n"
            f"Task ({mode}): {mode_instructions}\n\n"
            f"Excerpts:\n{context_block}"
        )
        out, provider, model = await self._invoke_with_fallback(
            system_inst, user_prompt, _AIAnalyzeOutput
        )
        return DocumentAnalyzeResponse(
            document_id=doc_id,
            mode=mode,
            summary=out.summary.strip(),
            key_points=[kp.strip() for kp in out.key_points if kp.strip()],
            citations=[
                DocumentCitation(page_number=c.page_number, excerpt=c.excerpt.strip())
                for c in out.citations
            ],
            pages_analyzed=sorted({ch.page_number for ch in selected}),
            total_chunks=len(all_chunks),
            chunks_used=len(selected),
            provider=provider,
            model=model,
        )

    async def chat_with_document(
        self,
        doc_id: str,
        filename: str,
        payload: Dict[str, Any],
        question: str,
        page_numbers: Optional[List[int]] = None,
        history: Optional[List[DocumentChatMessage]] = None,
    ) -> DocumentChatResponse:
        all_chunks = chunk_document_pages(payload, page_numbers=page_numbers)
        if not all_chunks:
            raise AIProviderError(
                "Document contains no extracted text or tables to answer questions from.",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                retryable=False,
            )
        selected = select_relevant_chunks(all_chunks, query=question, max_chunks=6, max_chars=10000)
        context_block = "\n\n".join(
            f"[Page {ch.page_number}]\n{ch.text}" for ch in selected
        )
        history_block = ""
        if history:
            recent = history[-6:]
            history_block = "Recent conversation:\n" + "\n".join(
                f"{m.role.upper()}: {m.content}" for m in recent
            ) + "\n\n"

        system_inst = (
            "You are Z-Operator's Document Q&A assistant. "
            "Return ONLY valid JSON with keys: `answer` (string), `insufficient_context` (boolean), "
            "`citations` (list of `{page_number: int, excerpt: string}`).\n"
            "Rules:\n"
            "- Answer ONLY using the provided `[Page N]` excerpts.\n"
            "- If the answer is NOT present in the excerpts, set `insufficient_context` to true and "
            "state clearly that the document does not contain that information. NEVER invent or guess.\n"
            "- Include page citations for every supported claim."
        )
        user_prompt = (
            f"Document: {filename}\n"
            f"{history_block}"
            f"Question: {question.strip()}\n\n"
            f"Relevant Excerpts:\n{context_block}"
        )
        out, provider, model = await self._invoke_with_fallback(
            system_inst, user_prompt, _AIChatOutput
        )
        return DocumentChatResponse(
            document_id=doc_id,
            question=question.strip(),
            answer=out.answer.strip(),
            grounded=not out.insufficient_context,
            insufficient_context=out.insufficient_context,
            citations=[
                DocumentCitation(page_number=c.page_number, excerpt=c.excerpt.strip())
                for c in out.citations
            ],
            pages_consulted=sorted({ch.page_number for ch in selected}),
            total_chunks=len(all_chunks),
            chunks_used=len(selected),
            provider=provider,
            model=model,
        )

    async def compare_documents(
        self,
        doc_id_a: str,
        filename_a: str,
        payload_a: Dict[str, Any],
        doc_id_b: str,
        filename_b: str,
        payload_b: Dict[str, Any],
    ) -> DocumentCompareResponse:
        additions, removals, modifications, diffs = compute_structural_diff(payload_a, payload_b)
        if not diffs:
            return DocumentCompareResponse(
                doc_id_a=doc_id_a,
                doc_id_b=doc_id_b,
                filename_a=filename_a,
                filename_b=filename_b,
                additions_count=0,
                removals_count=0,
                modifications_count=0,
                diffs=[],
                ai_summary="Both documents contain identical extracted text.",
                key_changes=[],
                provider="deterministic",
                model=None,
            )

        diff_lines = []
        for d in diffs[:30]:
            if d.change_type == "added":
                diff_lines.append(f"[{d.location}] ADDED: {d.after}")
            elif d.change_type == "removed":
                diff_lines.append(f"[{d.location}] REMOVED: {d.before}")
            else:
                diff_lines.append(f"[{d.location}] MODIFIED:\n  BEFORE: {d.before}\n  AFTER: {d.after}")
        diff_block = "\n".join(diff_lines)[:10000]

        system_inst = (
            "You are Z-Operator's Document Comparison analyst. "
            "Return ONLY valid JSON with keys: `ai_summary` (string), `key_changes` (list of strings).\n"
            "Rules:\n"
            "- Summarize ONLY the additions, removals, and modifications shown in the diff.\n"
            "- Never invent changes not present in the diff."
        )
        user_prompt = (
            f"Comparing '{filename_a}' (A) -> '{filename_b}' (B).\n"
            f"Counts: {additions} addition(s), {removals} removal(s), {modifications} modification(s).\n\n"
            f"Diff Excerpts:\n{diff_block}"
        )
        out, provider, model = await self._invoke_with_fallback(
            system_inst, user_prompt, _AICompareOutput
        )
        return DocumentCompareResponse(
            doc_id_a=doc_id_a,
            doc_id_b=doc_id_b,
            filename_a=filename_a,
            filename_b=filename_b,
            additions_count=additions,
            removals_count=removals,
            modifications_count=modifications,
            diffs=diffs,
            ai_summary=out.ai_summary.strip(),
            key_changes=[kc.strip() for kc in out.key_changes if kc.strip()],
            provider=provider,
            model=model,
        )


def get_document_ai_service() -> DocumentAIService:
    return DocumentAIService()
