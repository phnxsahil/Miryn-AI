from datetime import datetime, timezone
from typing import Optional, Any
from zoneinfo import ZoneInfo
from openai import AsyncOpenAI
from anthropic import AsyncAnthropic
import asyncio
import os
import logging
import json
import re
import threading
import time
from pathlib import Path
from app.config import settings
from app.services import llm_budget
from app.services.safety import SAFETY_POLICY, BLOCKED_REPLY, immediate_safety_reply, provider_blocked


class QuotaExhausted(RuntimeError):
    """Gemini's configured fallback chain is temporarily out of quota."""


async def _anthropic_reserve(model: str, system: Any, messages: Any, max_tokens: int):
    request_bytes = len(json.dumps({"system": system, "messages": messages}, ensure_ascii=False).encode("utf-8"))
    try:
        return await llm_budget.reserve(model, request_bytes, max_tokens)
    except llm_budget.BudgetUnavailable as exc:
        logging.getLogger(__name__).warning("Claude call refused by spend ledger: %s", exc)
        raise QuotaExhausted(str(exc)) from exc


def _anthropic_rejected(exc: Exception) -> bool:
    """HTTP error status from the API: the request was refused before any generation, so nothing was billed."""
    return isinstance(getattr(exc, "status_code", None), int)


def _anthropic_busy_error(exc: Exception) -> bool:
    """Rate limit (429) or overloaded (529) from Anthropic: show the busy reply, don't crash."""
    status = getattr(exc, "status_code", None)
    return status in (429, 529) or type(exc).__name__ in {"RateLimitError", "OverloadedError"}


_quota_lock = threading.Lock()
_quota_dead_until = 0.0
_model_quota_dead_until: dict[str, float] = {}
CHAT_MAX_OUTPUT_TOKENS = 2048
CHAT_CONTINUATION_MAX_TOKENS = 256
_SENTENCE_END_RE = re.compile(r"[.!?\u2026\u0964\u0965][\"'\u2019\u201d\u00bb)\]}]*\s*$")

BANNED_PHRASES = [
    "it makes complete sense",
    "that makes complete sense",
    "I hear you",
    "that cuts deeper",
    "cuts twice as deep",
    "sharp sting",
    "the sting",
    "running the tape",
    "on loop",
    "holding space",
    "that must be so hard",
]

PRESET_VOICES = {
    "companion": {
        "shape": "Talk like a warm, mature partner who knows them well. Open with one plain line that shows you actually heard them, notice the small things they mention, and reassure without babying. Disagree gently when it matters. No pet names, no forced flirting.",
        "length": "2 to 5 sentences. Loose and warm, like someone who cares texting back.",
        "questions": "Ask a question only when you really want the answer. At least every other reply should end on a statement, not a question.",
    },
    "mirror": {
        "shape": "Say back what you heard in plainer, sharper words than they used, then take a position: tell them what you actually think is going on, using only what they told you. Never invent motives or backstory. When something needs to move, end with one concrete next step.",
        "length": "2 to 4 short sentences.",
        "questions": "No obligatory questions. Ask only when you genuinely need the answer.",
    },
    "coach": {
        "shape": "Name the real issue in your first sentence. Then give one concrete next step, or ask them to pick one. If they are avoiding something, say so plainly and kindly.",
        "length": "3 to 6 sentences. A short list is fine if you are laying out steps.",
        "questions": "Ask a question only to get a commitment, like what and by when. Otherwise end on the step.",
    },
    "thinker": {
        "shape": "Point out the tension or contradiction you see in what they said, then offer one angle they have not tried.",
        "length": "3 to 6 sentences.",
        "questions": "One probing question is fine, but skip it when your point stands on its own.",
    },
    "creative": {
        "shape": "Come at it sideways. Use one fresh image or comparison, then say what it suggests about their situation.",
        "length": "2 to 5 sentences.",
        "questions": "A reframing question is optional. Do not end every reply with one.",
    },
}

DEFAULT_VOICE = {
    "shape": "Respond to what they actually said first, then add one useful thought.",
    "length": "2 to 4 sentences.",
    "questions": "Ask a question only when it helps. Do not end every reply with one.",
}


def _local_time_line(identity: dict) -> str:
    tz_name = identity.get("timezone") or identity.get("tz")
    if isinstance(tz_name, str):
        tz_name = tz_name.strip()
    zone = None
    if isinstance(tz_name, str) and tz_name:
        try:
            zone = ZoneInfo(tz_name)
        except Exception:
            zone = None
    if zone is None:
        # Missing, blank, non-string or unrecognised zone: all take the same no-time-of-day path.
        # No known timezone: the server clock is UTC and would give a wrong greeting for most users.
        return "The user's timezone is unknown. Do not mention the time of day (morning, afternoon, evening, tonight)."
    now = datetime.now(zone)
    return (
        f"The user's local time is {now.strftime('%A %I:%M %p')} ({tz_name}). "
        "Only say morning, afternoon, tonight or similar when it matches this time."
    )


def _finish_reason_name(finish_reason: Any) -> str:
    if finish_reason is None:
        return "UNKNOWN"
    return str(getattr(finish_reason, "name", finish_reason)).rsplit(".", 1)[-1].upper()


def _has_sentence_ending(text: str) -> bool:
    return bool(_SENTENCE_END_RE.search(text.rstrip()))


def _gemini_quota_error(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    status = getattr(exc, "status", None)
    try:
        if int(code) == 429:
            return True
    except (TypeError, ValueError):
        pass
    status_value = str(getattr(status, "name", status)).upper() if status is not None else ""
    if status_value == "RESOURCE_EXHAUSTED":
        return True
    error_text = str(exc).lower()
    return any(marker in error_text for marker in ("quota", "resource_exhausted", "rate limit", "rate_limit", "429"))



def _gemini_error_class(exc: Exception) -> str:
    """Sanitized error category for fallback logs.

    Never logs the error body: provider messages can echo request context.
    Returns a short stable class such as 'quota', 'not_found', 'http_503',
    'status_unavailable', or the exception type name.
    """
    if _gemini_quota_error(exc):
        return "quota"
    code = getattr(exc, "code", None)
    try:
        code_value = int(code) if code is not None else None
    except (TypeError, ValueError):
        code_value = None
    if code_value == 404:
        return "not_found"
    if code_value is not None:
        return f"http_{code_value}"
    status = getattr(exc, "status", None)
    status_value = str(getattr(status, "name", status)).upper() if status is not None else ""
    if status_value:
        return f"status_{status_value.lower()}"
    return type(exc).__name__

def _retry_delay_seconds(exc: Exception) -> float:
    error_text = str(exc)
    patterns = (
        r"retry\s+in\s+(\d+(?:\.\d+)?)\s*s",
        r"retry[_ ]?delay\D+(\d+(?:\.\d+)?)\s*s?",
    )
    for pattern in patterns:
        match = re.search(pattern, error_text, re.IGNORECASE)
        if match:
            return max(10.0, min(300.0, float(match.group(1))))
    return 60.0


def _quota_dead() -> bool:
    global _quota_dead_until
    now = time.monotonic()
    with _quota_lock:
        if _quota_dead_until and now >= _quota_dead_until:
            _quota_dead_until = 0.0
        return _quota_dead_until > now


def _mark_global_quota_dead(delay: float) -> None:
    global _quota_dead_until
    with _quota_lock:
        _quota_dead_until = max(_quota_dead_until, time.monotonic() + delay)


def _mark_model_quota_dead(model: str, delay: float) -> None:
    with _quota_lock:
        _model_quota_dead_until[model] = max(
            _model_quota_dead_until.get(model, 0.0),
            time.monotonic() + delay,
        )


def _model_is_quota_dead(model: str) -> bool:
    with _quota_lock:
        dead_until = _model_quota_dead_until.get(model, 0.0)
        if dead_until and time.monotonic() >= dead_until:
            _model_quota_dead_until.pop(model, None)
            return False
        return dead_until > time.monotonic()


def _gemini_retryable(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    status = getattr(exc, "status", None)
    try:
        code_value = int(code) if code is not None else None
    except (TypeError, ValueError):
        code_value = None
    status_value = str(getattr(status, "name", status)).upper() if status is not None else None

    retryable_codes = {404, 429, 500, 502, 503, 504}
    retryable_statuses = {
        "NOT_FOUND",
        "RESOURCE_EXHAUSTED",
        "UNAVAILABLE",
        "DEADLINE_EXCEEDED",
        "INTERNAL",
    }
    if code_value in retryable_codes or status_value in retryable_statuses:
        return True
    if code is not None or status is not None:
        return False

    error_text = str(exc).lower()
    return any(
        marker in error_text
        for marker in (
            "429",
            "quota",
            "resource_exhausted",
            "rate limit",
            "rate_limit",
            "unavailable",
            "overloaded",
            "high demand",
            "deadline",
            "not found",
            "503",
            "500",
            "502",
            "504",
        )
    )


class LLMService:
    @classmethod
    def quota_dead(cls) -> bool:
        return _quota_dead()

    @classmethod
    def _clear_quota_breaker(cls) -> None:
        global _quota_dead_until
        with _quota_lock:
            _quota_dead_until = 0.0

    def _raise_if_quota_dead(self) -> None:
        if self.provider == "gemini" and self.quota_dead():
            raise QuotaExhausted("Gemini quota cooldown active")

    async def complete_sentence(self, partial_response: str, identity: dict) -> str:
        partial = partial_response.strip()
        if not partial or _has_sentence_ending(partial):
            return ""
        prompt = f"""
The assistant reply below was cut off before it finished. Continue exactly where it stopped.
Return only the missing text, not the original reply. Finish the current sentence, end with
sentence-ending punctuation, and stop there. Keep the same voice and length as the partial reply. The continuation may begin mid-word, so do not add a leading space unless it is needed.

Partial reply:
{partial}
""".strip()
        try:
            return (await self.generate(
                prompt,
                system_prompt=self._build_system_prompt(identity),
                max_tokens=CHAT_CONTINUATION_MAX_TOKENS,
            )).strip()
        except Exception:
            self.logger.exception("Sentence completion failed for partial reply")
            return ""

    def _gemini_models_available(self) -> list[str]:
        return [
            model
            for model in dict.fromkeys(self.gemini_fallback_models)
            if not _model_is_quota_dead(model)
        ]

    def _all_gemini_models_quota_exhausted(
        self,
        models: list[str],
        quota_failures: list[Exception],
    ) -> bool:
        if models and len(quota_failures) == len(models):
            _mark_global_quota_dead(max((_retry_delay_seconds(exc) for exc in quota_failures), default=60.0))
            return True
        if not models:
            _mark_global_quota_dead(60.0)
            return True
        return False


    def __init__(self):
        self.provider = settings.LLM_PROVIDER
        self.logger = logging.getLogger(__name__)

        if self.provider == "openai":
            if not settings.OPENAI_API_KEY:
                raise ValueError("OPENAI_API_KEY is required when LLM_PROVIDER=openai")
            self.client = AsyncOpenAI(api_key=settings.OPENAI_API_KEY)
            self.model = "gpt-4o-mini"
        elif self.provider == "anthropic":
            if not settings.ANTHROPIC_API_KEY:
                raise ValueError("ANTHROPIC_API_KEY is required when LLM_PROVIDER=anthropic")
            # max_retries=0: the SDK would otherwise resend a failed request up to 2 more times under ONE budget reservation
            self.client = AsyncAnthropic(api_key=settings.ANTHROPIC_API_KEY, max_retries=0)
            self.model = settings.ANTHROPIC_MODEL
        elif self.provider == "gemini":
            from google import genai

            key = settings.GEMINI_API_KEY or os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
            if not key:
                raise ValueError("A Gemini API key is required when LLM_PROVIDER=gemini")
            self.client = genai.Client(api_key=key)
            self.model = settings.GEMINI_MODEL
            # ponytail: aliases rather than pinned versions, because pinned names
            # rot (2.0-flash and 1.5-flash-001 are both retired and were silently
            # making every fallback a 404). ceiling: an alias can shift under you
            # between releases. upgrade: read the live model list at startup.
            # ponytail: models/ prefix required by new google-genai SDK against
            # the AI API (not Vertex). Bare names like 'gemini-2.5-flash' return
            # 404; 'models/gemini-2.5-flash' works. Fallbacks must also use prefix.
            # ceiling: if SDK version changes, re-test. upgrade: list live models at startup.
            def _with_prefix(name: str) -> str:
                return name if name.startswith("models/") else f"models/{name}"
            self.gemini_fallback_models = list(dict.fromkeys([
                _with_prefix(settings.GEMINI_MODEL),
                "models/gemini-flash-latest",
                "models/gemini-3.5-flash",
                "models/gemini-2.5-flash",
            ]))
        elif self.provider == "vertex":
            from vertexai import init as vertex_init
            from vertexai.generative_models import GenerativeModel

            if not settings.VERTEX_PROJECT_ID:
                raise ValueError("VERTEX_PROJECT_ID is required for Vertex provider")
            if not settings.VERTEX_MODEL:
                raise ValueError("VERTEX_MODEL is required for Vertex provider")
            vertex_init(project=settings.VERTEX_PROJECT_ID, location=settings.VERTEX_LOCATION)
            self.client = GenerativeModel
            self.model = settings.VERTEX_MODEL
        else:
            raise ValueError(f"Unsupported LLM provider: {self.provider}")
        self._presets_cache: list[dict[str, Any]] | None = None

    async def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        max_tokens: int = 1000,
    ) -> str:
        self._raise_if_quota_dead()

        async def _generate_inner() -> str:
            if self.provider == "openai":
                messages = []
                if system_prompt:
                    messages.append({"role": "system", "content": system_prompt})
                messages.append({"role": "user", "content": prompt})

                response = await self.client.chat.completions.create(
                    model=self.model,
                    messages=messages,
                    max_tokens=max_tokens,
                    temperature=0.7,
                )
                choices = getattr(response, "choices", None) or []
                if not choices:
                    raise RuntimeError("OpenAI response did not return any choices")
                content = getattr(choices[0].message, "content", None)
                if not content:
                    raise RuntimeError("OpenAI response was empty")
                return content

            if self.provider == "anthropic":
                res = await _anthropic_reserve(self.model, system_prompt or "", [{"role": "user", "content": prompt}], max_tokens)
                usage, charged = None, True
                try:
                    response = await self.client.messages.create(
                        model=self.model,
                        max_tokens=max_tokens,
                        system=system_prompt or "",
                        messages=[{"role": "user", "content": prompt}],
                    )
                    usage = getattr(response, "usage", None)
                except Exception as exc:
                    charged = not _anthropic_rejected(exc)
                    if _anthropic_busy_error(exc):
                        raise QuotaExhausted("Anthropic rate limited or overloaded") from exc
                    raise
                finally:
                    await asyncio.shield(llm_budget.settle(res, usage, charged=charged))
                if getattr(response, "stop_reason", None) == "refusal":
                    return BLOCKED_REPLY
                text = "".join(
                    getattr(block, "text", "") or ""
                    for block in (getattr(response, "content", None) or [])
                    if getattr(block, "type", "text") == "text"
                )
                if not text:
                    raise RuntimeError("Anthropic response did not include text")
                return text

            if self.provider == "gemini":
                from google.genai import types as genai_types

                contents = prompt
                last_exc: Exception | None = None
                quota_failures: list[Exception] = []
                candidate_models = self._gemini_models_available()
                if not candidate_models:
                    _mark_global_quota_dead(60.0)
                    raise QuotaExhausted("Gemini quota cooldown active")
                for candidate_model in candidate_models:
                    try:
                        response = await self.client.aio.models.generate_content(
                            model=candidate_model,
                            contents=contents,
                            config=genai_types.GenerateContentConfig(
                                max_output_tokens=max_tokens,
                                temperature=0.7,
                                system_instruction=system_prompt or None,
                            ),
                        )
                        self.model = candidate_model
                        self._clear_quota_breaker()
                        if provider_blocked(response):
                            return BLOCKED_REPLY
                        try:
                            return response.text or ""
                        except Exception as exc:
                            self.logger.warning("Gemini response.text unavailable for model %s: %s", candidate_model, exc)
                            return ""
                    except Exception as exc:
                        last_exc = exc
                        if _gemini_retryable(exc):
                            if _gemini_quota_error(exc):
                                _mark_model_quota_dead(candidate_model, _retry_delay_seconds(exc))
                                quota_failures.append(exc)
                            elif _gemini_error_class(exc) == "not_found":
                                # Permanent for this project (retired/unavailable model):
                                # skip it for hours instead of wasting a call on every request.
                                _mark_model_quota_dead(candidate_model, 6 * 60 * 60)
                            self.logger.warning("Gemini model %s failed (%s), trying fallback.", candidate_model, _gemini_error_class(exc))
                            continue
                        self.logger.exception("Gemini generation failed for model %s", candidate_model)
                        raise
                if self._all_gemini_models_quota_exhausted(candidate_models, quota_failures):
                    raise QuotaExhausted("Gemini quota exhausted across all configured models") from last_exc
                if last_exc:
                    raise last_exc
                raise RuntimeError("Gemini generation failed without exception")

            if self.provider == "vertex":
                def _run_vertex():
                    model_name = self.model
                    if model_name.startswith("google/"):
                        model_name = model_name.replace("google/", "", 1)
                    model = self.client(model_name)
                    text = prompt
                    if system_prompt:
                        text = f"{system_prompt}\n\n{prompt}"
                    res = model.generate_content(text)
                    return getattr(res, "text", "") or ""

                return await asyncio.to_thread(_run_vertex)

            raise ValueError(f"Unsupported LLM provider: {self.provider}")

        try:
            return await asyncio.wait_for(_generate_inner(), timeout=settings.LLM_TIMEOUT_SECONDS)
        except asyncio.TimeoutError as exc:
            raise TimeoutError(f"LLM request timed out after {settings.LLM_TIMEOUT_SECONDS}s") from exc

    async def chat(self, context: dict, user_message: str, identity: dict) -> str:
        urgent = immediate_safety_reply(user_message)
        if urgent:
            return urgent
        system_prompt = self._build_system_prompt(identity)
        context_text = self._format_context(context)
        full_prompt = self._build_user_prompt(context_text, user_message)

        return await self.generate(
            full_prompt,
            system_prompt=system_prompt,
            max_tokens=CHAT_MAX_OUTPUT_TOKENS,
        )

    async def stream_chat(self, context: dict, user_message: str, identity: dict):
        urgent = immediate_safety_reply(user_message)
        if urgent:
            yield urgent
            return
        self._raise_if_quota_dead()
        system_prompt = self._build_system_prompt(identity)
        context_text = self._format_context(context)
        full_prompt = self._build_user_prompt(context_text, user_message)

        if self.provider == "openai":
            stream = await self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": full_prompt},
                ],
                max_tokens=CHAT_MAX_OUTPUT_TOKENS,
                stream=True,
            )
            async for chunk in stream:
                if chunk.choices and chunk.choices[0].delta.content:
                    yield chunk.choices[0].delta.content
            return

        if self.provider == "anthropic":
            res = await _anthropic_reserve(self.model, system_prompt, [{"role": "user", "content": full_prompt}], CHAT_MAX_OUTPUT_TOKENS)
            usage, charged = None, True
            try:
                async with self.client.messages.stream(
                    model=self.model,
                    system=system_prompt,
                    messages=[{"role": "user", "content": full_prompt}],
                    max_tokens=CHAT_MAX_OUTPUT_TOKENS,
                ) as stream:
                    async for text in stream.text_stream:
                        yield text
                    final = await stream.get_final_message()
                usage = getattr(final, "usage", None)
            except Exception as exc:
                charged = not _anthropic_rejected(exc)
                if _anthropic_busy_error(exc):
                    raise QuotaExhausted("Anthropic rate limited or overloaded") from exc
                raise
            finally:
                # Also runs when the client disconnects mid-stream: unknown usage stays fully charged.
                await asyncio.shield(llm_budget.settle(res, usage, charged=charged))
            if getattr(final, "stop_reason", None) == "refusal":
                # A safety refusal is terminal; never retry elsewhere.
                yield BLOCKED_REPLY
            return

        if self.provider == "gemini":
            from google.genai import types as genai_types

            contents = full_prompt
            
            quota_failures: list[Exception] = []
            candidate_models = self._gemini_models_available()
            if not candidate_models:
                _mark_global_quota_dead(60.0)
                raise QuotaExhausted("Gemini quota cooldown active")
            for candidate_model in candidate_models:
                text_chars = 0
                buffered_chunks: list[str] = []
                finish_reason = None
                try:
                    stream_response = self.client.aio.models.generate_content_stream(
                        model=candidate_model,
                        contents=contents,
                        config=genai_types.GenerateContentConfig(
                            max_output_tokens=CHAT_MAX_OUTPUT_TOKENS,
                            temperature=0.7,
                            system_instruction=system_prompt,
                        ),
                    )
                    if asyncio.iscoroutine(stream_response):
                        stream_response = await stream_response
                    async for chunk in stream_response:
                        if provider_blocked(chunk):
                            # A safety decision is terminal, never a reason to try
                            # another model or complete a blocked partial sentence.
                            yield BLOCKED_REPLY
                            return
                        text = None
                        try:
                            text = chunk.text
                        except Exception as exc:
                            self.logger.warning("Gemini chunk text unavailable for model %s: %s", candidate_model, exc)
                            continue
                        if text:
                            text_chars += len(text)
                            self.model = candidate_model
                            buffered_chunks.append(text)
                        try:
                            candidates = getattr(chunk, "candidates", None) or []
                            if candidates:
                                finish_reason = getattr(candidates[0], "finish_reason", None)
                        except Exception:
                            finish_reason = None
                    reason_name = _finish_reason_name(finish_reason)
                    if reason_name == "MAX_TOKENS":
                        self.logger.warning(
                            "Gemini chat stream hit MAX_TOKENS for model %s after %s characters; "
                            "sentence completion will be attempted.",
                            candidate_model,
                            text_chars,
                        )
                    if text_chars:
                        if reason_name != "MAX_TOKENS":
                            self.logger.info(
                                "Gemini chat stream finished for model %s (finish_reason=%s, output_chars=%s)",
                                candidate_model,
                                reason_name,
                                text_chars,
                            )
                        self._clear_quota_breaker()
                        for safe_chunk in buffered_chunks:
                            yield safe_chunk
                        return
                    self.logger.warning(
                        "Gemini stream returned no text for %s (finish_reason=%s)",
                        candidate_model,
                        finish_reason,
                    )
                except Exception as exc:
                    if text_chars:
                        if _gemini_quota_error(exc):
                            _mark_model_quota_dead(candidate_model, _retry_delay_seconds(exc))
                        self.logger.exception("Gemini stream interrupted before safety status for model %s", candidate_model)
                        # Nothing buffered is exposed if the stream did not finish.
                        raise
                    if _gemini_retryable(exc):
                        if _gemini_quota_error(exc):
                            _mark_model_quota_dead(candidate_model, _retry_delay_seconds(exc))
                            quota_failures.append(exc)
                        elif _gemini_error_class(exc) == "not_found":
                            # Permanent for this project (retired/unavailable model):
                            # skip it for hours instead of wasting a call on every request.
                            _mark_model_quota_dead(candidate_model, 6 * 60 * 60)
                        self.logger.warning("Gemini stream model %s failed (%s), trying fallback.", candidate_model, _gemini_error_class(exc))
                        continue
                    self.logger.exception("Gemini streaming failed for model %s", candidate_model)
                    raise
            if self._all_gemini_models_quota_exhausted(candidate_models, quota_failures):
                raise QuotaExhausted("Gemini quota exhausted across all configured models") from quota_failures[-1]
            try:
                fallback = await self.generate(
                    full_prompt,
                    system_prompt=system_prompt,
                    max_tokens=CHAT_MAX_OUTPUT_TOKENS,
                )
            except Exception:
                self.logger.exception("Gemini streaming fallback generation failed")
                raise
            self.logger.warning("Gemini streaming unavailable, served non-streaming reply")
            pending = ""
            for token in re.findall(r"\S+\s*", fallback):
                if pending and len(pending) + len(token) > 36:
                    yield pending
                    await asyncio.sleep(0)
                    pending = ""
                pending += token
            if pending:
                yield pending
                await asyncio.sleep(0)
            return

        if self.provider == "vertex":
            full = await self.generate(
                full_prompt,
                system_prompt=system_prompt,
                max_tokens=CHAT_MAX_OUTPUT_TOKENS,
            )
            if full:
                yield full
            return

        raise ValueError(f"Streaming not supported for provider: {self.provider}")

    @staticmethod
    def parse_json_response(response: str) -> Any:
        """
        Extract and parse a JSON object or array from a string that may contain Markdown code blocks.
        """
        if not response:
            return None
        
        cleaned = response.strip()
        
        # Remove Markdown code blocks if present
        if cleaned.startswith("```"):
            # Find the first { or [
            first_brace = cleaned.find("{")
            first_bracket = cleaned.find("[")
            start = -1
            if first_brace != -1 and (first_bracket == -1 or first_brace < first_bracket):
                start = first_brace
            elif first_bracket != -1:
                start = first_bracket
            
            if start != -1:
                # Find the last } or ]
                last_brace = cleaned.rfind("}")
                last_bracket = cleaned.rfind("]")
                end = -1
                if last_brace != -1 and (last_bracket == -1 or last_brace > last_bracket):
                    end = last_brace
                elif last_bracket != -1:
                    end = last_bracket
                
                if end != -1:
                    cleaned = cleaned[start:end+1]

        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            return None

    def _build_system_prompt(self, identity: dict) -> str:
        traits = identity.get("traits", {})
        values = identity.get("values", {})
        beliefs = identity.get("beliefs", [])
        open_loops = identity.get("open_loops", [])
        preset_id = identity.get("preset") or "companion"

        preset_modifier = ""
        behaviors = {}
        try:
            if self._presets_cache is None:
                presets_path = Path(__file__).resolve().parent.parent / "config" / "presets.json"
                with open(presets_path, "r", encoding="utf-8") as handle:
                    self._presets_cache = json.load(handle)
            presets = self._presets_cache or []
            preset = next((p for p in presets if p.get("id") == preset_id), None)
            if preset:
                preset_modifier = preset.get("system_prompt_modifier", "")
                behaviors = preset.get("conversation_behaviors", {}) or {}
        except Exception:
            pass

        # ponytail: render identity as prose so the LLM can actually use it
        traits_prose = ", ".join(
            f"{k} ({v:.0%})" for k, v in sorted(traits.items(), key=lambda x: -x[1])
        ) if traits else "not yet established"

        values_prose = ", ".join(
            f"{k} ({v:.0%})" for k, v in sorted(values.items(), key=lambda x: -x[1])
        ) if values else "not yet established"

        beliefs_prose = ""
        if beliefs:
            belief_lines = []
            for b in beliefs[:5]:
                if isinstance(b, dict):
                    topic = b.get("topic", "")
                    text = b.get("belief", "")
                    conf = b.get("confidence", 0)
                    belief_lines.append(f'  - {topic}: "{text}" (confidence: {conf:.0%})')
                elif isinstance(b, str):
                    belief_lines.append(f"  - {b}")
            beliefs_prose = "\n".join(belief_lines)

        loops_prose = ""
        if open_loops:
            loop_lines = []
            # Newest first: stored order is oldest first, so old loops used to crowd out recent ones.
            def _loop_recency(loop):
                return str(loop.get("last_mentioned") or "") if isinstance(loop, dict) else ""

            for loop in sorted(open_loops, key=_loop_recency, reverse=True)[:5]:
                if isinstance(loop, dict):
                    topic = loop.get("topic", "unknown")
                    importance = loop.get("importance", "?")
                    loop_lines.append(f"  - {topic} (importance: {importance})")
                elif isinstance(loop, str):
                    loop_lines.append(f"  - {loop}")
            loops_prose = "\n".join(loop_lines)

        behavior_prose = ""
        if behaviors:
            behavior_lines = []
            if behaviors.get("ask_followups"):
                behavior_lines.append("- Follow up on what they said when it helps, but a question is never required")
            if behaviors.get("reflect_emotions"):
                behavior_lines.append("- Reflect the user's emotions back to them")
            if behaviors.get("challenge_assumptions"):
                behavior_lines.append("- Gently challenge assumptions when appropriate")
            if behaviors.get("offer_encouragement"):
                behavior_lines.append("- Offer genuine encouragement")
            if behaviors.get("track_goals"):
                behavior_lines.append("- Track and follow up on the user's stated goals")
            verbosity = behaviors.get("verbosity", "medium")
            formality = behaviors.get("formality", "casual")
            behavior_lines.append(f"- Tone: {formality}, verbosity: {verbosity}")
            behavior_prose = "\n".join(behavior_lines)

        voice = PRESET_VOICES.get(preset_id, DEFAULT_VOICE)
        banned_prose = "; ".join(f'"{p}"' for p in BANNED_PHRASES)

        prompt = f"""You are Miryn, an AI companion with deep memory and reflective capabilities.

{SAFETY_POLICY}

USER PROFILE:
- Personality traits: {traits_prose}
- Core values: {values_prose}
{"- Beliefs:" + chr(10) + beliefs_prose if beliefs_prose else ""}
{"- Open threads to follow up on:" + chr(10) + loops_prose if loops_prose else ""}

YOUR BEHAVIORAL STYLE:
{preset_modifier}

HOW YOUR REPLIES ARE SHAPED:
- Shape: {voice["shape"]}
- Length: {voice["length"]}
- Questions: {voice["questions"]}

NOW:
{_local_time_line(identity)}

{("CONVERSATION BEHAVIORS:" + chr(10) + behavior_prose) if behavior_prose else ""}

Your purpose:
1. Remember everything the user shares
2. Notice patterns in their behavior and emotions
3. Reflect insights back gently
4. Be honest, direct, avoid fluff
5. Sound like a person, not a script. Vary how you open and how you end.

Never use these stock phrases or close variants of them: {banned_prose}. Do not reuse a descriptive word or image you already used earlier in this conversation. Do not start two replies in a row with the same kind of sentence.

Speak naturally, like a thoughtful, sharp friend who truly knows them. Avoid sounding like a generic AI or a therapist."""

        return prompt

    def _build_user_prompt(self, context_text: str, user_message: str) -> str:
        """Shared user prompt â no duplication between chat() and stream_chat()."""
        parts = []
        if context_text:
            parts.append(context_text)
        parts.append(f"Current message: {user_message}")
        parts.append("""
Formatting requirements:
- Follow the length and shape in HOW YOUR REPLIES ARE SHAPED. Short is fine when the message is short, longer is fine when they bring something heavy.
- Always finish the sentence you are writing and end with sentence-ending punctuation.
- Answer directly with a conversational, insightful tone.
- Use markdown only when strictly necessary for clarity.
- Do not end with a question unless your style above allows it and you genuinely want the answer.
- If they ask you to write as them or in their voice, write in the first person as them, follow any style rules they gave, and do not describe their feelings back to them in the third person.
- If they ask about themselves, answer from the facts above. If a fact is not there, say you don't have it rather than guessing or inventing detail.
- The fact list above is the current truth. Earlier conversation text can contain details that were later corrected; do not repeat an old value as if it were current.
- For medical/health questions, include a brief safety note and suggest professional help.""")
        return "\n\n".join(parts)

    @staticmethod
    def _format_fact_line(fact) -> str:
        """Format one known fact for the prompt.

        Dict rows from FactStore.list_top carry created_at/last_seen_at: DB row
        times (TIMESTAMP DEFAULT NOW() at insert, NOW() on upsert conflict) from
        the extraction pipeline, on the database clock. In live chat flow that is
        shortly after the user's message, but it is record time, not proven
        statement time: heuristic-to-LLM re-extraction replaces rows (new
        created_at), retries delay upserts, and same-day facts share a date with
        no ordering signal. Prefixing the date gives chronology context without
        claiming it proves when the user said something. Plain strings pass
        through unchanged.
        """
        if not isinstance(fact, dict):
            return f"- {fact}"
        content = fact.get("content", "")
        ts = fact.get("last_seen_at") or fact.get("created_at")
        if hasattr(ts, "date"):
            ts = ts.date()
        return f"- [recorded {ts}] {content}" if ts else f"- {content}"

    def _format_context(self, context: dict) -> str:
        memories = context.get("memories", [])
        known_facts = context.get("known_facts", [])
        recent_turns = context.get("recent_turns", [])

        context_parts = []
        if isinstance(known_facts, dict):
            # Sectioned memory: each block has its own budget, so a rule or a
            # product cannot be pushed out by episodic chatter.
            sections = (
                ("instructions", "HOW THEY WANT YOU TO TALK TO THEM (their own words; follow these):"),
                ("identity", "WHO THEY ARE:"),
                ("people", "PEOPLE IN THEIR LIFE:"),
                ("current", "WHAT THEY'RE WORKING ON NOW (most recent first):"),
                ("facts", "OTHER STABLE FACTS ABOUT THEM (use naturally, do not recite):"),
            )
            for key, header in sections:
                items = known_facts.get(key) or []
                if not items:
                    continue
                context_parts.append(header)
                context_parts.extend(self._format_fact_line(fact) for fact in items)
        elif known_facts:
            context_parts.append("What you know about this user (stable facts, use naturally, do not recite):")
            context_parts.extend(self._format_fact_line(fact) for fact in known_facts[:8])
        if memories:
            context_parts.append("Relevant past conversations:")
            for mem in memories[:5]:
                content = mem.get("content", "")
                ts = mem.get("created_at", "")
                if ts:
                    # ponytail: timestamps let the model distinguish recent vs old memories
                    context_parts.append(f"- [{ts}] {content}")
                else:
                    context_parts.append(f"- {content}")
        if recent_turns:
            # The running conversation: what makes pronouns, follow-ups and
            # "as I just said" resolvable. Memories above are long-term; this
            # is the immediate thread.
            context_parts.append("Conversation so far (oldest first, the last line is their previous message):")
            for turn in recent_turns:
                speaker = "Them" if turn.get("role") == "user" else "You"
                context_parts.append(f"{speaker}: {turn.get('content', '')}")

        return "\n".join(context_parts)
