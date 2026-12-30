# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Jean-Pierre GARNIER (@codeyourweb)
"""AI assistance: quiz generation, translation and moderation reviews.

The provider is any OpenAI-compatible chat completion endpoint (LiteLLM in the
reference deployment). The module is deliberately defensive: every model answer
is parsed, coerced and sanitised by us before it reaches the database, because
model output is untrusted input.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

import httpx

from . import log_forward, runtime
from .adventure import slug_key
from .config import settings
from .models import SUPPORTED_LANGUAGES
from .sanitize import html_to_text, sanitize_html, sanitize_plain

logger = logging.getLogger(__name__)

LANGUAGE_NAMES = {
    "en": "English",
    "fr": "French",
    "it": "Italian",
    "es": "Spanish",
    "de": "German",
    "ru": "Russian",
    "zh": "Simplified Chinese",
    "ja": "Japanese",
    "pt": "Portuguese",
    "hi": "Hindi",
    "bn": "Bengali",
    "ar": "Arabic",
}

MAX_TEXT = 500

# Ceiling for the single retry granted to a model that used its whole budget
# on reasoning and returned nothing.
RETRY_TOKEN_CEILING = 8000

# A whole story is another matter: twelve scenes and their endings, written in
# one answer by a model that also thinks before writing. At 8000 tokens the
# JSON arrived cut in the middle of a sentence, twice, and the author was told
# nothing she could act on. Measured on the demo instance: 12 scenes need about
# 12000 tokens of room once the reasoning is paid for.
STORY_TOKEN_CEILING = 16000


class AiError(RuntimeError):
    """Raised when the provider is unavailable or returns unusable content.

    ``code`` carries the reason an administrator would look for in the log, so
    the interface can turn the one case an author *can* fix into a sentence:
    a story too long for the model in a single answer.
    """

    def __init__(self, message: str, *, code: str = "") -> None:
        super().__init__(message)
        self.code = code


# One message for every provider failure: quota exhausted, model unreachable or
# a malformed answer all look the same to an author, and the difference belongs
# in the administrator's log, not in the interface.
AI_UNAVAILABLE = "AI features are temporarily unavailable. Please try again later."


def is_configured() -> bool:
    return runtime.ai_config().configured


def _headers(config: runtime.AiConfig) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if config.api_key:
        headers["Authorization"] = f"Bearer {config.api_key}"
    return headers


def _chat(
    messages: list[dict[str, str]],
    *,
    max_tokens: int = 3000,
    temperature: float = 0.2,
    operation: str = "chat",
    ceiling: int = RETRY_TOKEN_CEILING,
) -> str:
    started = time.monotonic()
    config = runtime.ai_config()
    if not config.configured:
        raise AiError("AI features are disabled on this instance.")
    payload = {
        "model": config.model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    url = config.base_url + "/chat/completions"
    # A reasoning model can spend the whole budget thinking, then answer with an
    # empty string flagged "length". One retry with more room turns a blank
    # "AI unavailable" into the answer the user asked for.
    budgets = [max_tokens]
    if max_tokens < ceiling:
        budgets.append(min(max_tokens * 3, ceiling))

    data: dict[str, Any] = {}
    response: httpx.Response | None = None
    for index, budget in enumerate(budgets):
        payload["max_tokens"] = budget
        try:
            with httpx.Client(timeout=config.timeout_seconds) as client:
                response = client.post(url, json=payload, headers=_headers(config))
                response.raise_for_status()
                data = response.json()
        except httpx.HTTPStatusError as exc:  # pragma: no cover - network dependent
            logger.warning("AI provider returned %s", exc.response.status_code)
            runtime.record_ai_error(
                operation=operation,
                model=config.model,
                base_url=config.base_url,
                status_code=exc.response.status_code,
                detail=exc.response.text or "",
            )
            raise AiError(AI_UNAVAILABLE) from exc
        except (httpx.HTTPError, ValueError) as exc:  # pragma: no cover - network dependent
            logger.warning("AI provider unavailable: %s", exc)
            runtime.record_ai_error(
                operation=operation,
                model=config.model,
                base_url=config.base_url,
                status_code=None,
                detail=str(exc),
            )
            raise AiError(AI_UNAVAILABLE) from exc

        choice = (data.get("choices") or [None])[0] if isinstance(data, dict) else None
        message = choice.get("message") if isinstance(choice, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        truncated = isinstance(choice, dict) and choice.get("finish_reason") == "length"
        # A cut answer is an unfinished answer: half a story, or half a JSON
        # object, is worth no more than an empty one. While there is budget left
        # to ask for, ask again; the last attempt returns it as is.
        if isinstance(content, str) and content.strip() and not (truncated and index < len(budgets) - 1):
            if truncated:
                # The last budget, and the answer is still cut: half a story or
                # half a legal notice is not an answer. The caller is told why,
                # so it can ask for less or say so to the author.
                logger.warning("AI provider ran out of room (operation=%s)", operation)
                log_forward.emit(
                    "ai_call",
                    outcome="failure",
                    detail={
                        "operation": operation,
                        "model": config.model,
                        "seconds": round(time.monotonic() - started, 2),
                        "reason": "truncated",
                    },
                    source="ai",
                )
                raise AiError("The AI provider ran out of room before it finished.", code="length")
            # A call to a model is an action worth an audit trail: what was
            # asked (operation), which model, how long — never the text.
            log_forward.emit(
                "ai_call",
                outcome="success",
                detail={
                    "operation": operation,
                    "model": config.model,
                    "seconds": round(time.monotonic() - started, 2),
                },
                source="ai",
            )
            return content
        if not truncated or index == len(budgets) - 1:
            break

    log_forward.emit(
        "ai_call",
        outcome="failure",
        detail={
            "operation": operation,
            "model": config.model,
            "seconds": round(time.monotonic() - started, 2),
            "reason": "empty answer",
        },
        source="ai",
    )
    runtime.record_ai_error(
        operation=operation,
        model=config.model,
        base_url=config.base_url,
        status_code=getattr(response, "status_code", None),
        detail="the model returned an empty answer"
        + (" after exhausting its token budget" if len(budgets) > 1 else ""),
    )
    raise AiError(AI_UNAVAILABLE)


def _extract_json(text: str) -> dict:
    """Parse a JSON object out of a model answer, tolerating markdown fences."""
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(.+?)```", cleaned, re.DOTALL)
    if fence:
        cleaned = fence.group(1).strip()
    if not cleaned.startswith("{"):
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end <= start:
            raise AiError("The AI provider did not return JSON.")
        cleaned = cleaned[start : end + 1]
    try:
        data = json.loads(cleaned)
    except ValueError as exc:
        raise AiError("The AI provider returned invalid JSON.") from exc
    if not isinstance(data, dict):
        raise AiError("The AI provider returned an unexpected JSON shape.")
    return data


def _json_call(
    messages: list[dict[str, str]],
    *,
    max_tokens: int = 3000,
    temperature: float = 0.2,
    ceiling: int = RETRY_TOKEN_CEILING,
) -> dict:
    try:
        return _extract_json(
            _chat(messages, max_tokens=max_tokens, temperature=temperature, ceiling=ceiling)
        )
    except AiError:
        # One retry with an explicit reminder — and more room: a JSON object
        # cut in the middle is what exhausted its budget, so repeating the same
        # budget at temperature 0 only truncates it again, one sentence later.
        nudge = messages + [
            {"role": "user", "content": "Return only a single valid JSON object, no prose, no markdown."}
        ]
        room = min(max_tokens * 2, ceiling) if ceiling > max_tokens else max_tokens
        try:
            return _extract_json(
                _chat(nudge, max_tokens=room, temperature=0.0, ceiling=ceiling)
            )
        except AiError as exc:
            raise AiError(str(exc), code=getattr(exc, "code", "") or "") from exc


# ---------------------------------------------------------------------------
# Web grounding (optional)
# ---------------------------------------------------------------------------
def _clip(raw: object, limit: int) -> str:
    """A search snippet, trimmed to what the field accepts.

    The search engine writes the summary; nothing here is trusted, and nothing
    here may be long enough to be refused by `sanitize_plain`.
    """
    text = " ".join(str(raw or "").replace("\x00", "").split())
    return text[:limit].rstrip()


def web_context(query: str, *, limit: int = 5) -> list[str]:
    """Return short snippets from a SearXNG instance, or [] when unconfigured.

    Grounding is best effort: a search failure must never block generation.
    """
    if not settings.search_base_url:
        return []
    try:
        with httpx.Client(timeout=10) as client:
            response = client.get(
                settings.search_base_url.rstrip("/") + "/search",
                params={"q": query, "format": "json", "language": "en"},
            )
            response.raise_for_status()
            data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.info("Web grounding skipped: %s", exc)
        return []
    snippets: list[str] = []
    for result in (data.get("results") or [])[:limit]:
        # A snippet longer than the field limit used to raise out of
        # sanitize_plain, so one verbose search result took the whole generation
        # down with a 500. Grounding is context, not content: cut it to fit and
        # move on.
        title = _clip(result.get("title"), 120)
        body = _clip(result.get("content"), 400)
        if title or body:
            snippets.append(f"- {title}: {body}".strip())
    return snippets


# ---------------------------------------------------------------------------
# Generation
# ---------------------------------------------------------------------------
GENERATION_SYSTEM = (
    "You are a meticulous instructional designer who writes exam-grade multiple "
    "choice questions. You always answer with a single JSON object and nothing else."
)


def generate_quiz(
    *,
    topic: str,
    question_count: int,
    mode: str,
    language: str,
    level: str = "",
) -> dict:
    """Ask the model for a complete quiz and return a validated payload."""
    question_count = max(1, min(question_count, settings.ai_max_questions))
    language = language if language in SUPPORTED_LANGUAGES else "en"
    grounding = web_context(topic)
    rules = [
        "Each question has a single unambiguous correct answer set.",
        "Provide 4 options per question unless the topic makes that impossible (min 2, max 8).",
        "At least one option must be wrong.",
        "Option texts are short, plausible and mutually exclusive.",
        "Never invent certifications, version numbers or quotes that do not exist.",
        "Use plain text for options: no HTML, no markdown.",
    ]
    if mode == "swipe":
        rules = [
            "This is a yes/no deck: every question has exactly two options, "
            'the literal texts "Yes" and "No".',
            "Exactly one of them is correct.",
            "Questions must be answerable with yes or no without ambiguity.",
        ]
    prompt = (
        f"Write a quiz about: {topic}\n"
        f"Questions: {question_count}. Difficulty: {level or 'intermediate'}.\n"
        f"Write the content in {LANGUAGE_NAMES[language]}.\n"
        "Rules:\n" + "\n".join(f"- {rule}" for rule in rules) + "\n\n"
    )
    if grounding:
        prompt += "Recent web context (may be incomplete, verify before use):\n" + "\n".join(grounding) + "\n\n"
    prompt += (
        "Answer with this exact shape:\n"
        '{"title": "...", "description": "...", "questions": [{"text": "...", '
        '"time_limit_seconds": 30, "points": 100, "options": [{"text": "...", '
        '"is_correct": true}]}]}\n'
        "The question text must contain no HTML. Return JSON only."
    )
    data = _json_call(
        [
            {"role": "system", "content": GENERATION_SYSTEM},
            {"role": "user", "content": prompt},
        ],
        max_tokens=min(6000, 400 * question_count + 500),
        temperature=0.4,
    )
    return normalise_generated_quiz(data, mode=mode, fallback_title=topic)


def normalise_generated_quiz(data: dict, *, mode: str, fallback_title: str) -> dict:
    """Coerce model output into a payload the API accepts, or raise AiError."""
    title = sanitize_plain(str(data.get("title") or fallback_title), max_length=120)
    if len(title) < 3:
        title = sanitize_plain(fallback_title, max_length=120) or "Generated quiz"
    description = sanitize_plain(str(data.get("description") or ""), max_length=2000)

    raw_questions = data.get("questions")
    if not isinstance(raw_questions, list) or not raw_questions:
        raise AiError("The AI provider did not return any question.")

    questions: list[dict] = []
    for raw in raw_questions[: settings.ai_max_questions]:
        if not isinstance(raw, dict):
            continue
        text = sanitize_plain(str(raw.get("text") or raw.get("text_html") or ""), max_length=2000)
        if not text:
            continue
        raw_options = raw.get("options")
        if not isinstance(raw_options, list):
            continue
        options: list[dict] = []
        for option in raw_options[:8]:
            if not isinstance(option, dict):
                continue
            option_text = sanitize_plain(str(option.get("text") or ""), max_length=MAX_TEXT)
            if not option_text:
                continue
            options.append({"text": option_text, "is_correct": bool(option.get("is_correct"))})
        if mode == "swipe":
            options = [
                {"text": "Yes", "is_correct": bool(next((o["is_correct"] for o in options if o["text"].strip().lower().startswith("y")), True))},
                {"text": "No", "is_correct": bool(next((o["is_correct"] for o in options if o["text"].strip().lower().startswith("n")), False))},
            ]
            if options[0]["is_correct"] == options[1]["is_correct"]:
                options[0]["is_correct"] = True
                options[1]["is_correct"] = False
        options = _dedupe_options(options)
        if len(options) < 2:
            continue
        if not any(option["is_correct"] for option in options):
            options[0]["is_correct"] = True
        if all(option["is_correct"] for option in options):
            options[-1]["is_correct"] = False
        try:
            time_limit = int(raw.get("time_limit_seconds") or 30)
        except (TypeError, ValueError):
            time_limit = 30
        try:
            points = int(raw.get("points") or 100)
        except (TypeError, ValueError):
            points = 100
        questions.append(
            {
                "text_html": sanitize_html(f"<p>{text}</p>"),
                "image_path": None,
                "time_limit_seconds": max(5, min(300, time_limit)),
                "points": max(10, min(1000, points)),
                # The model sometimes marks more than one option as correct.
                # Saying so is what keeps them: without the flag the editor
                # reads the question as single-choice and drops the extras.
                "allow_multiple": sum(1 for option in options if option["is_correct"]) > 1,
                "options": options,
            }
        )
    if not questions:
        raise AiError("The AI provider produced no usable question.")
    return {"title": title, "description": description, "questions": questions}


def _dedupe_options(options: list[dict]) -> list[dict]:
    seen: set[str] = set()
    unique: list[dict] = []
    for option in options:
        key = option["text"].casefold()
        if key in seen:
            continue
        seen.add(key)
        unique.append(option)
    return unique


# ---------------------------------------------------------------------------
# Translation
# ---------------------------------------------------------------------------
def translate_markdown(text: str, target: str) -> str:
    """Translate a markdown document, keeping its structure and its links.

    Used for the instance legal notice, which is prose an administrator wrote
    and may want in every interface language without retyping it.
    """
    if target not in SUPPORTED_LANGUAGES:
        raise AiError(f"Unsupported target language: {target}")
    body = str(text or "").strip()
    if not body:
        return ""
    prompt = (
        "Translate the following markdown document into "
        f"{LANGUAGE_NAMES[target]} ({target}).\n"
        "Rules:\n"
        "- keep the markdown structure: the same headings, list items, tables, "
        "emphasis and links, in the same order;\n"
        "- translate the link text but never the URL, and never a mail address;\n"
        "- keep proper nouns, product names and licence names as they are "
        "(AGPL-3.0-only, OpenLearn, GDPR);\n"
        "- do not add, remove or summarise anything, and do not wrap the answer "
        "in a code fence;\n"
        "- write plain markdown, the kind a person would type, with no HTML.\n\n"
        f"Document:\n{body}"
    )
    answer = _chat(
        [
            {"role": "system", "content": "You are a professional legal translator."},
            {"role": "user", "content": prompt},
        ],
        max_tokens=min(8000, 1200 + len(body)),
        temperature=0.1,
        operation="legal-translate",
    )
    cleaned = answer.strip()
    # Models like to answer with a fenced block, which would then be stored as
    # part of the notice and shown as a literal code block.
    if cleaned.startswith("```"):
        lines = [line for line in cleaned.splitlines() if not line.strip().startswith("```")]
        cleaned = "\n".join(lines).strip()
    if not cleaned:
        raise AiError("The AI provider returned an empty translation.")
    return cleaned


def translate_quiz(quiz: dict, targets: list[str]) -> dict:
    """Translate a quiz payload into ``targets``. Returns ``{lang: translation}``."""
    targets = [lang for lang in targets if lang in SUPPORTED_LANGUAGES]
    if not targets:
        return {}
    requested = ", ".join(f"{lang} ({LANGUAGE_NAMES[lang]})" for lang in targets)
    prompt = (
        "Translate the following quiz faithfully. Keep the meaning, the difficulty, "
        "the technical terms that are usually left untranslated, and the exact same "
        "number of questions and options in the same order.\n"
        f"Target languages: {requested}.\n"
        "Do not add, remove or reorder questions or options. Do not change which "
        "answers are correct.\n\n"
        f"Quiz JSON:\n{json.dumps(quiz, ensure_ascii=False)}\n\n"
        'Answer with: {"translations": {"<lang>": {"title": "...", "description": "...", '
        '"questions": [{"index": 0, "text": "...", "options": [{"index": 0, "text": "..."}]}]}}}\n'
        "Include the html-free text only. Return JSON only."
    )
    data = _json_call(
        [
            {"role": "system", "content": "You are a professional technical translator."},
            {"role": "user", "content": prompt},
        ],
        max_tokens=min(8000, 200 * len(quiz.get("questions", [])) * max(1, len(targets)) + 600),
        temperature=0.1,
    )
    raw = data.get("translations")
    if not isinstance(raw, dict):
        raise AiError("The AI provider did not return translations.")
    result: dict[str, dict] = {}
    for language, payload in raw.items():
        if language not in targets or not isinstance(payload, dict):
            continue
        questions = []
        for entry in payload.get("questions") or []:
            if not isinstance(entry, dict):
                continue
            try:
                index = int(entry.get("index"))
            except (TypeError, ValueError):
                continue
            text = sanitize_plain(str(entry.get("text") or ""), max_length=2000)
            options = []
            for option in entry.get("options") or []:
                if not isinstance(option, dict):
                    continue
                try:
                    option_index = int(option.get("index"))
                except (TypeError, ValueError):
                    continue
                option_text = sanitize_plain(str(option.get("text") or ""), max_length=MAX_TEXT)
                if option_text:
                    options.append({"index": option_index, "text": option_text})
            if text:
                questions.append({"index": index, "text": text, "options": options})
        result[language] = {
            "title": sanitize_plain(str(payload.get("title") or ""), max_length=120),
            "description": sanitize_plain(str(payload.get("description") or ""), max_length=2000),
            "questions": sorted(questions, key=lambda item: item["index"]),
        }
    if not result:
        raise AiError("The AI provider returned no usable translation.")
    return result


# ---------------------------------------------------------------------------
# Reviews
# ---------------------------------------------------------------------------
SAFETY_POLICY = (
    "Block content that could cause real harm: instructions for weapons, explosives, "
    "drug synthesis, malware or offensive cyber operations, self-harm, sexual content "
    "involving minors, targeted harassment, medical or legal advice presented as fact, "
    "or hateful content against protected groups. Educational questions about these "
    "domains are acceptable only when they teach defence, history, law or safety and do "
    "not provide operational detail."
)


def review_safety(quiz: dict) -> dict:
    """Moderation pass used before a quiz may become public."""
    prompt = (
        "You moderate a public quiz platform.\n"
        f"Policy: {SAFETY_POLICY}\n\n"
        "Review every question and answer set. Flag only real policy violations, not "
        "topics you find unpleasant.\n\n"
        f"Quiz JSON:\n{json.dumps(quiz, ensure_ascii=False)}\n\n"
        'Answer with: {"status": "approved"|"blocked", "summary": "...", '
        '"findings": [{"question_index": 0, "severity": "low"|"medium"|"high", '
        '"issue": "..."}]}\n'
        "status is blocked if any finding is high severity. Return JSON only."
    )
    data = _json_call(
        [
            {"role": "system", "content": "You are a strict but fair content safety reviewer."},
            {"role": "user", "content": prompt},
        ],
        max_tokens=1200,
        temperature=0.0,
    )
    status = str(data.get("status") or "").strip().lower()
    if status not in {"approved", "blocked"}:
        status = "blocked" if any(
            str(finding.get("severity", "")).lower() == "high"
            for finding in data.get("findings") or []
            if isinstance(finding, dict)
        ) else "approved"
    findings = []
    for finding in data.get("findings") or []:
        if not isinstance(finding, dict):
            continue
        findings.append(
            {
                "question_index": _safe_int(finding.get("question_index")),
                "severity": sanitize_plain(str(finding.get("severity") or "low"), max_length=10),
                "issue": sanitize_plain(str(finding.get("issue") or ""), max_length=300),
            }
        )
    return {
        "status": status,
        "summary": sanitize_plain(str(data.get("summary") or ""), max_length=600),
        "findings": findings[:50],
    }


def review_answers(quiz: dict) -> dict:
    """Fact-check a quiz: wrong official answers, ambiguity, duplicates."""
    prompt = (
        "You review quiz answer keys for correctness.\n"
        "For each question check that (1) the marked correct answer(s) are actually "
        "correct, (2) no other option is also correct, (3) the wording is unambiguous, "
        "(4) multi-answer questions expect exactly the marked set.\n"
        "Be strict about facts. If the answer key is wrong, provide the corrected "
        "question and its full option list with is_correct flags.\n\n"
        f"Quiz JSON:\n{json.dumps(quiz, ensure_ascii=False)}\n\n"
        'Answer with: {"status": "ok"|"corrected", "summary": "...", '
        '"findings": [{"question_index": 0, "severity": "low"|"medium"|"high", '
        '"issue": "..."}], "corrections": [{"question_index": 0, "text": "...", '
        '"options": [{"text": "...", "is_correct": true}]}]}\n'
        "Use the same language as the quiz. Return JSON only."
    )
    data = _json_call(
        [
            {"role": "system", "content": "You are a subject matter expert and exam reviewer."},
            {"role": "user", "content": prompt},
        ],
        max_tokens=4000,
        temperature=0.0,
    )
    status = str(data.get("status") or "").strip().lower()
    corrections = []
    for entry in data.get("corrections") or []:
        if not isinstance(entry, dict):
            continue
        try:
            index = int(entry.get("question_index"))
        except (TypeError, ValueError):
            continue
        options = []
        for option in entry.get("options") or []:
            if not isinstance(option, dict):
                continue
            text = sanitize_plain(str(option.get("text") or ""), max_length=MAX_TEXT)
            if text:
                options.append({"text": text, "is_correct": bool(option.get("is_correct"))})
        options = _dedupe_options(options)
        text = sanitize_plain(str(entry.get("text") or ""), max_length=2000)
        if text and len(options) >= 2:
            corrections.append({"question_index": index, "text": text, "options": options})
    if status not in {"ok", "corrected"}:
        status = "corrected" if corrections else "ok"
    if corrections:
        status = "corrected"
    findings = []
    for finding in data.get("findings") or []:
        if not isinstance(finding, dict):
            continue
        findings.append(
            {
                "question_index": _safe_int(finding.get("question_index")),
                "severity": sanitize_plain(str(finding.get("severity") or "low"), max_length=10),
                "issue": sanitize_plain(str(finding.get("issue") or ""), max_length=300),
            }
        )
    return {
        "status": status,
        "summary": sanitize_plain(str(data.get("summary") or ""), max_length=600),
        "findings": findings[:50],
        "corrections": corrections[: settings.ai_max_questions],
    }


def _safe_int(value: Any, default: int = -1) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# --- Branching stories ------------------------------------------------------
#
# A story is a graph, not a list: the model's answer is coerced into a shape the
# editor and the run engine already accept, and every dangling reference is
# repaired here rather than rejected in front of the author. A draft that cannot
# be walked is worthless, so the repair is conservative: unknown targets point at
# an ending, unknown attributes are dropped, and a scene with no choice gets a way
# out.

ADVENTURE_SYSTEM = (
    "You write short branching stories for a learning application. The reader "
    "moves from scene to scene by picking one of the choices offered, and the "
    "story ends on one of several endings. You always answer with a single JSON "
    "object and nothing else."
)

_ADVENTURE_RULES = [
    "Write 5 to 12 scenes in total, including the endings.",
    "A question scene is a paragraph of two to four sentences, then two or three choices.",
    "An ending scene closes the story, has no choices, and says what the reader achieved.",
    "Every choice has a short, concrete text and leads to a scene that exists.",
    "Declare two to four attributes: the hidden counters of the story (courage, knowledge, trust...).",
    "A choice may change up to three attributes; each effect names a declared attribute and a delta between -3 and 3.",
    "Provide at least two endings, so that the story can end badly as well as well.",
    "Write plain prose: no HTML, no markdown, no surrounding quotation marks.",
]


def _adventure_shape() -> str:
    return (
        "Answer with this exact shape:\n"
        "{\n"
        '  "title": "a short title",\n'
        '  "description": "one sentence describing the story",\n'
        '  "start": "scene-1",\n'
        '  "victory_text": "what a good run achieves",\n'
        '  "death_text": "what a failed run leaves behind",\n'
        '  "attributes": [{"key": "courage", "label": "Courage", "initial_value": 0}],\n'
        '  "nodes": [\n'
        '    {"key": "scene-1", "kind": "question", "text": "the scene",\n'
        '     "choices": [{"text": "what the reader does", "target": "scene-2",\n'
        '                  "effects": [{"attribute": "courage", "delta": 1}]}]},\n'
        '    {"key": "scene-2", "kind": "ending", "text": "how it ends",\n'
        '     "outcomes": [{"kind": "default", "text": "a closing word"}]}\n'
        "  ]\n"
        "}\n"
        "Return JSON only."
    )


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _paragraph(text_: Any, *, limit: int = 2000) -> str:
    """Plain model text becomes one paragraph of safe HTML."""
    cleaned = sanitize_plain(str(text_ or ""), max_length=limit)
    return f"<p>{cleaned}</p>" if cleaned else ""


def story_budget(scene_count: int) -> int:
    """How many tokens a whole story needs, reasoning included.

    A model that thinks before it writes spends most of its budget before the
    first word of the answer; twelve scenes plus their endings then do not fit
    in 8000 tokens, and the JSON arrives cut in the middle. Roughly 1200 tokens
    per scene is what the demo instance measured, ceiling included.
    """
    return min(STORY_TOKEN_CEILING, 1200 * max(1, scene_count) + 2500)


def generate_adventure(
    *,
    topic: str,
    brief: str = "",
    scene_count: int = 6,
    language: str = "en",
    level: str = "",
) -> dict:
    """Ask the model for a complete story and return a walkable payload."""
    scene_count = max(3, min(scene_count, 12))
    language = language if language in SUPPORTED_LANGUAGES else "en"
    grounding = web_context(topic)
    prompt = (
        f"Write a branching story about: {topic}\n"
        f"Scenes: about {scene_count}. Difficulty: {level or 'intermediate'}.\n"
        f"Write the content in {LANGUAGE_NAMES[language]}.\n"
    )
    if brief:
        prompt += f"What the story must teach or respect:\n{brief}\n"
    prompt += "Rules:\n" + "\n".join(f"- {rule}" for rule in _ADVENTURE_RULES) + "\n\n"
    if grounding:
        prompt += (
            "Recent web context (may be incomplete, verify before use):\n"
            + "\n".join(grounding)
            + "\n\n"
        )
    prompt += _adventure_shape()
    data = _json_call(
        [
            {"role": "system", "content": ADVENTURE_SYSTEM},
            {"role": "user", "content": prompt},
        ],
        max_tokens=story_budget(scene_count),
        temperature=0.5,
        ceiling=STORY_TOKEN_CEILING,
    )
    return normalise_generated_adventure(
        data, topic=topic, language=language, scene_count=scene_count
    )


def revise_adventure(current: dict, instruction: str, *, language: str | None = None) -> dict:
    """Ask the model to rewrite an existing story, keeping its structure."""
    language = language if language in SUPPORTED_LANGUAGES else None
    prompt = (
        "Here is an existing branching story as JSON:\n"
        + json.dumps(current, ensure_ascii=False)
        + "\n\nApply this change:\n"
        + instruction
        + "\n\nKeep every scene key, choice target and attribute key that the change "
        "does not need to touch: the story must stay walkable from its start scene to "
        "its endings. Return the whole story, in the same shape, with the same rules.\n"
    )
    if language:
        prompt += f"Write the content in {LANGUAGE_NAMES[language]}.\n"
    prompt += "Rules:\n" + "\n".join(f"- {rule}" for rule in _ADVENTURE_RULES) + "\n\n"
    prompt += _adventure_shape()
    scene_count = len(current.get("nodes") or []) or 6
    data = _json_call(
        [
            {"role": "system", "content": ADVENTURE_SYSTEM},
            {"role": "user", "content": prompt},
        ],
        max_tokens=story_budget(scene_count),
        temperature=0.3,
        ceiling=STORY_TOKEN_CEILING,
    )
    return normalise_generated_adventure(
        data,
        topic=str(current.get("title") or "story"),
        language=language or "en",
        scene_count=scene_count,
    )


def normalise_generated_adventure(
    data: dict, *, topic: str, language: str, scene_count: int
) -> dict:
    """Coerce model output into a graph the editor and the engine accept.

    Nothing here trusts the model: keys are re-derived, references are checked
    against what exists, and a graph that would strand the reader is repaired.
    """
    title = sanitize_plain(str(data.get("title") or topic), max_length=120)
    if len(title) < 3:
        title = sanitize_plain(topic, max_length=120) or "Generated story"
    description = sanitize_plain(str(data.get("description") or ""), max_length=2000)

    attributes: list[dict] = []
    taken: set[str] = set()
    raw_attributes = data.get("attributes")
    for raw in raw_attributes[:6] if isinstance(raw_attributes, list) else []:
        if not isinstance(raw, dict):
            continue
        label = sanitize_plain(str(raw.get("label") or raw.get("key") or ""), max_length=80)
        if not label:
            continue
        key = slug_key(raw.get("key") or label, limit=40)
        base = key
        suffix = 2
        while key in taken:
            key = f"{base[:36]}-{suffix}"
            suffix += 1
        taken.add(key)
        attributes.append(
            {
                "key": key,
                "label": label,
                "initial_value": max(-10, min(_as_int(raw.get("initial_value", 0)), 10)),
                "min_value": None,
                "max_value": None,
            }
        )
    if not attributes:
        attributes = [{"key": "score", "label": "Score", "initial_value": 0, "min_value": None, "max_value": None}]
    attribute_keys = [attribute["key"] for attribute in attributes]

    raw_nodes = data.get("nodes")
    if not isinstance(raw_nodes, list) or not raw_nodes:
        raise AiError("The AI provider did not return any scene.")

    nodes: list[dict] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_nodes[: min(60, scene_count + 12)]):
        if not isinstance(raw, dict):
            continue
        text_html = _paragraph(raw.get("text_html") or raw.get("text"))
        if not html_to_text(text_html):
            continue
        key = slug_key(raw.get("key") or f"scene-{index + 1}")
        base = key
        suffix = 2
        while key in seen:
            key = f"{base[:52]}-{suffix}"
            suffix += 1
        seen.add(key)
        kind = "ending" if str(raw.get("kind") or "").lower() == "ending" else "question"
        nodes.append({"key": key, "kind": kind, "text_html": text_html, "raw": raw})
    if not nodes:
        raise AiError("The AI provider did not return any readable scene.")

    # A story needs somewhere to end: without an ending, a wrong branch either
    # loops or strands the reader on a scene with no way out.
    endings = [node["key"] for node in nodes if node["kind"] == "ending"]
    if not endings:
        nodes.append(
            {
                "key": "ending",
                "kind": "ending",
                "text_html": _paragraph(data.get("victory_text") or "The story ends here."),
                "raw": {},
            }
        )
        seen.add("ending")
        endings = ["ending"]
    fallback_target = endings[0]

    start = slug_key(data.get("start") or "")
    if start not in seen:
        start = next((node["key"] for node in nodes if node["kind"] == "question"), nodes[0]["key"])
    if start not in {node["key"] for node in nodes if node["kind"] == "question"}:
        # The start scene must be playable: an ending cannot offer choices.
        nodes[0]["kind"] = "question"
        start = nodes[0]["key"]

    built: list[dict] = []
    for position, node in enumerate(nodes):
        entry: dict[str, Any] = {
            "key": node["key"],
            "kind": node["kind"],
            "text_html": node["text_html"],
            "pos_x": 260 * (position % 4),
            "pos_y": 200 * (position // 4),
            "choices": [],
            "outcomes": [],
        }
        raw = node["raw"]
        if node["kind"] == "ending":
            for outcome in (raw.get("outcomes") or [])[:8] if isinstance(raw.get("outcomes"), list) else []:
                if not isinstance(outcome, dict):
                    continue
                kind = str(outcome.get("kind") or "default").lower()
                if kind not in {"highest", "lowest", "range", "default"}:
                    kind = "default"
                attribute = slug_key(outcome.get("attribute") or "", limit=40) if outcome.get("attribute") else None
                if attribute and attribute not in attribute_keys:
                    attribute = None
                text_html = _paragraph(outcome.get("text_html") or outcome.get("text"))
                if not text_html:
                    continue
                entry["outcomes"].append(
                    {
                        "kind": kind,
                        "attribute": attribute,
                        "range_min": _as_int(outcome.get("range_min"), 0)
                        if outcome.get("range_min") is not None
                        else None,
                        "range_max": _as_int(outcome.get("range_max"), 0)
                        if outcome.get("range_max") is not None
                        else None,
                        "text_html": text_html,
                        "priority": max(0, min(_as_int(outcome.get("priority"), 0), 999)),
                    }
                )
        else:
            raw_choices = raw.get("choices")
            choice_keys: set[str] = set()
            for choice in raw_choices[:8] if isinstance(raw_choices, list) else []:
                if not isinstance(choice, dict):
                    continue
                text = sanitize_plain(str(choice.get("text") or ""), max_length=500)
                if not text:
                    continue
                # The editor stores choices by key: the model rarely writes one,
                # and the text is the only thing it is asked for.
                choice_key = slug_key(choice.get("key") or text, limit=40)
                base_key = choice_key
                suffix_key = 2
                while choice_key in choice_keys:
                    choice_key = f"{base_key[:36]}-{suffix_key}"
                    suffix_key += 1
                choice_keys.add(choice_key)
                target = slug_key(choice.get("target") or "")
                if target not in seen:
                    target = fallback_target
                effects: list[dict] = []
                raw_effects = choice.get("effects")
                for effect in raw_effects[:3] if isinstance(raw_effects, list) else []:
                    if not isinstance(effect, dict):
                        continue
                    attribute = slug_key(effect.get("attribute") or "", limit=40)
                    if attribute not in attribute_keys:
                        continue
                    delta = max(-3, min(_as_int(effect.get("delta"), 1) or 1, 3))
                    effects.append({"attribute": attribute, "delta": delta})
                entry["choices"].append(
                    {
                        "key": choice_key,
                        "text": text,
                        "target": target,
                        "effects": effects,
                    }
                )
            if not entry["choices"]:
                # A scene the model left without a choice is not a dead end the
                # author has to discover at save time: it is an ending.
                entry["kind"] = "ending"
            elif len(entry["choices"]) == 1:
                entry["choices"].append(
                    {"key": "continue", "text": "Continue", "target": fallback_target, "effects": []}
                )
        if entry["kind"] == "ending" and not entry["outcomes"]:
            closing = _paragraph(data.get("victory_text") or data.get("victory_text_html") or "")
            entry["outcomes"] = [
                {
                    "kind": "default",
                    "attribute": None,
                    "range_min": None,
                    "range_max": None,
                    "text_html": closing or entry["text_html"],
                    "priority": 0,
                }
            ]
        built.append(entry)

    return {
        "title": title,
        "description": description,
        "wrong_answer_policy": "zero",
        "mode": "adventure",
        "default_language": language,
        "adventure": {
            "start": start,
            "attributes": attributes,
            "nodes": built,
            "death_text_html": _paragraph(data.get("death_text") or data.get("death_text_html") or ""),
            "victory_text_html": _paragraph(data.get("victory_text") or data.get("victory_text_html") or ""),
            "timer_mode": "none",
            "time_limit_seconds": 0,
            "timeout_effect": "penalty",
            "timeout_penalty": 1,
            "timeout_penalty_attribute": "",
        },
    }


def text_plain(html: str) -> str:
    return html_to_text(html)
