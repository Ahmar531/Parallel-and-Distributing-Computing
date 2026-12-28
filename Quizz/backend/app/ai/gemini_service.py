"""Google Gemini API integration with Structured Outputs, parallel 50-100Q batching & strict Pydantic validation."""

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import logging
from typing import Any

from fastapi import HTTPException, status
from pydantic import BaseModel, Field, ValidationError

from app.ai.prompt_builder import build_quiz_generation_prompt
from app.config import settings
from app.schemas.ai import (
    AIGeneratedQuestionPreview,
    AIGeneratePreviewResponse,
    AIGenerateRequest,
    AIStatusResponse,
)
from app.schemas.quiz import QuestionCreateRequest, QuestionOptionInput

logger = logging.getLogger("quizzhub.ai")

MAX_SINGLE_BATCH_SIZE = 20
MAX_PARALLEL_WORKERS = 5


class _GeminiOptionSchema(BaseModel):
    option_text: str = Field(description="Answer option text")
    is_correct: bool = Field(description="True if this option is a correct answer")


class _GeminiQuestionSchema(BaseModel):
    statement: str = Field(description="Clear, complete examination question statement")
    options: list[_GeminiOptionSchema] = Field(description="Answer options")
    explanation: str = Field(description="Concise explanation of why the correct answer is right")


class _GeminiBatchSchema(BaseModel):
    questions: list[_GeminiQuestionSchema]


def get_ai_status() -> AIStatusResponse:
    """Report Gemini configuration status safely without exposing API keys."""
    return AIStatusResponse(
        configured=bool(settings.GEMINI_API_KEY and settings.GEMINI_API_KEY.strip()),
        provider="Google Gemini",
        model=settings.GEMINI_MODEL,
    )


def call_gemini_raw(system_instruction: str, user_prompt: str) -> str:
    """Invoke Google Gemini with native JSON schema enforcement (isolated for clean mocking)."""
    api_key = (settings.GEMINI_API_KEY or "").strip()
    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Gemini AI is not configured yet. Add GEMINI_API_KEY to backend/.env "
                "and restart the FastAPI server."
            ),
        )

    try:
        from google import genai
        from google.genai import types
    except ImportError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="google-genai SDK is not installed on the backend.",
        ) from exc

    try:
        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model=settings.GEMINI_MODEL,
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=system_instruction,
                response_mime_type="application/json",
                response_schema=_GeminiBatchSchema,
                temperature=0.45,
            ),
        )
        raw_text = response.text
        if not raw_text or not raw_text.strip():
            raise ValueError("Empty response received from Gemini API.")
        return raw_text
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Gemini API generation call failed.")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"AI generation request failed: {exc}",
        ) from exc


def _parse_and_validate_batch(
    raw_json: str,
    req: AIGenerateRequest,
    max_items: int,
) -> tuple[list[AIGeneratedQuestionPreview], int]:
    """Parse raw JSON text and strictly validate every question via QuestionCreateRequest."""
    try:
        parsed: Any = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        logger.warning("Gemini returned non-JSON payload: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="AI provider returned malformed JSON. Please retry generation.",
        ) from exc

    raw_questions = parsed.get("questions") if isinstance(parsed, dict) else None
    if not isinstance(raw_questions, list) or len(raw_questions) == 0:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="AI provider returned an empty or unexpected question structure. Please retry.",
        )

    validated: list[AIGeneratedQuestionPreview] = []
    dropped_invalid = 0

    for item in raw_questions[:max_items]:
        if not isinstance(item, dict):
            dropped_invalid += 1
            continue

        raw_options = item.get("options")
        if not isinstance(raw_options, list):
            dropped_invalid += 1
            continue

        try:
            checked = QuestionCreateRequest(
                question_type=req.question_type,
                statement=str(item.get("statement") or "").strip(),
                marks=req.marks_per_question,
                explanation=(str(item.get("explanation") or "").strip() or None),
                source="ai",
                options=[
                    QuestionOptionInput(
                        option_text=str(opt.get("option_text") or "").strip(),
                        is_correct=bool(opt.get("is_correct", False)),
                    )
                    for opt in raw_options
                    if isinstance(opt, dict)
                ],
            )
            validated.append(
                AIGeneratedQuestionPreview(
                    question_type=checked.question_type,
                    statement=checked.statement,
                    marks=checked.marks,
                    explanation=checked.explanation,
                    options=checked.options,
                )
            )
        except ValidationError:
            dropped_invalid += 1
            continue

    return validated, dropped_invalid


def _split_batch_sizes(total: int) -> list[int]:
    """Split large requests (e.g., 50 or 100) into balanced chunks of <=20 questions."""
    if total <= MAX_SINGLE_BATCH_SIZE:
        return [total]
    sizes: list[int] = []
    remaining = total
    while remaining > 0:
        chunk = min(MAX_SINGLE_BATCH_SIZE, remaining)
        sizes.append(chunk)
        remaining -= chunk
    return sizes


def generate_quiz_questions_preview(req: AIGenerateRequest) -> AIGeneratePreviewResponse:
    """Generate 1-100 structured questions via Gemini (parallel chunked for >20), validate, and return preview ONLY."""
    batch_sizes = _split_batch_sizes(req.num_questions)

    # Single-batch fast path (1-20 questions)
    if len(batch_sizes) == 1:
        system_instruction, user_prompt = build_quiz_generation_prompt(req)
        raw_json = call_gemini_raw(system_instruction, user_prompt)
        validated_previews, dropped_invalid = _parse_and_validate_batch(
            raw_json, req, req.num_questions
        )
    else:
        # Multi-batch parallel generation for 21-100 questions (avoids token truncation & fits serverless timeout)
        total_batches = len(batch_sizes)
        batch_results: dict[int, tuple[list[AIGeneratedQuestionPreview], int]] = {}
        last_error: HTTPException | None = None

        def _run_batch(idx_one_based: int, count: int) -> tuple[list[AIGeneratedQuestionPreview], int]:
            sys_p, usr_p = build_quiz_generation_prompt(
                req,
                batch_count=count,
                batch_index=idx_one_based,
                total_batches=total_batches,
            )
            # Retry once per batch on transient provider errors
            for attempt in range(2):
                try:
                    raw = call_gemini_raw(sys_p, usr_p)
                    return _parse_and_validate_batch(raw, req, count)
                except HTTPException as exc:
                    if exc.status_code == status.HTTP_503_SERVICE_UNAVAILABLE:
                        raise
                    if attempt == 1:
                        raise
            return [], 0

        with ThreadPoolExecutor(max_workers=min(MAX_PARALLEL_WORKERS, total_batches)) as pool:
            future_map = {
                pool.submit(_run_batch, idx + 1, size): idx
                for idx, size in enumerate(batch_sizes)
            }
            for fut in as_completed(future_map):
                idx = future_map[fut]
                try:
                    batch_results[idx] = fut.result()
                except HTTPException as exc:
                    if exc.status_code == status.HTTP_503_SERVICE_UNAVAILABLE:
                        raise
                    last_error = exc
                    logger.warning("AI batch %d/%d failed: %s", idx + 1, total_batches, exc.detail)

        if not batch_results and last_error is not None:
            raise last_error

        validated_previews = []
        dropped_invalid = 0
        seen_statements: set[str] = set()
        for idx in sorted(batch_results.keys()):
            items, dropped = batch_results[idx]
            dropped_invalid += dropped
            for q in items:
                norm_key = " ".join(q.statement.lower().split())
                if norm_key in seen_statements:
                    continue
                seen_statements.add(norm_key)
                validated_previews.append(q)
                if len(validated_previews) >= req.num_questions:
                    break

    if not validated_previews:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=(
                "AI-generated questions failed strict answer-key and option validation. "
                "Please adjust the topic or retry."
            ),
        )

    return AIGeneratePreviewResponse(
        model_used=settings.GEMINI_MODEL,
        subject=req.subject.strip(),
        topic=req.topic.strip(),
        difficulty=req.difficulty,
        requested_count=req.num_questions,
        generated_count=len(validated_previews),
        dropped_invalid_count=dropped_invalid,
        questions=validated_previews,
    )
