"""Model transports for the memory-trust eval. Free tiers only.

Every transport exposes the two methods ``score_message_llm`` expects:
``generate(prompt, max_tokens)`` and ``parse_json_response(text)``.

Live transports read their key from the environment (``GROQ_API_KEY``,
``GEMINI_API_KEY``). Nothing is stored, logged or written to disk.
"""

from __future__ import annotations

import asyncio
import json
import os
import urllib.error
import urllib.request

DEFAULT_TEMPERATURE = 0.7  # matches the production Gemini generate path


class ProviderError(RuntimeError):
    pass


class MissingResponse(ProviderError):
    """A replay file has no recorded answer for this scenario."""


def _post_json(url: str, payload: dict, headers: dict | None = None, timeout: int = 90) -> dict:
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=body, method="POST")
    request.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:400]
        raise ProviderError(f"HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise ProviderError(f"network error: {exc.reason}") from exc


class BaseLLM:
    name = "base"

    def __init__(self) -> None:
        self.last_raw: str | None = None

    async def generate(self, prompt: str, max_tokens: int = 400) -> str:
        raise NotImplementedError

    @staticmethod
    def parse_json_response(response: str):
        """Mirror LLMService.parse_json_response: strip a fence, then json.loads."""
        if not response:
            return None
        cleaned = response.strip()
        if cleaned.startswith("```"):
            first_brace = cleaned.find("{")
            first_bracket = cleaned.find("[")
            if first_brace != -1 and (first_bracket == -1 or first_brace < first_bracket):
                start = first_brace
            else:
                start = first_bracket
            last_brace = cleaned.rfind("}")
            last_bracket = cleaned.rfind("]")
            end = last_brace if last_brace > last_bracket else last_bracket
            if start != -1 and end != -1:
                cleaned = cleaned[start : end + 1]
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            return None


class GroqLLM(BaseLLM):
    """Groq free tier. gpt-oss models spend part of the budget on reasoning
    tokens, so ``max_tokens`` is left at the provider default instead of the
    400 production passes to Gemini; a 400-token cap truncates the JSON."""

    ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"

    def __init__(self, model: str, api_key: str | None = None, temperature: float = DEFAULT_TEMPERATURE):
        super().__init__()
        self.model = model
        self.api_key = api_key or os.environ.get("GROQ_API_KEY", "")
        self.temperature = temperature
        self.name = f"groq:{model}"
        if not self.api_key:
            raise ProviderError("GROQ_API_KEY is not set")

    async def generate(self, prompt: str, max_tokens: int = 400) -> str:
        payload = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": self.temperature,
        }
        data = await asyncio.to_thread(
            _post_json,
            self.ENDPOINT,
            payload,
            {"Authorization": f"Bearer {self.api_key}"},
        )
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError(f"unexpected Groq response: {str(data)[:300]}") from exc
        self.last_raw = content
        return content


class GeminiLLM(BaseLLM):
    """Google AI Studio free tier. Same cap production uses (max_tokens=400)."""

    ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    def __init__(self, model: str, api_key: str | None = None, temperature: float = DEFAULT_TEMPERATURE):
        super().__init__()
        self.model = model
        self.api_key = api_key or os.environ.get("GEMINI_API_KEY", "")
        self.temperature = temperature
        self.name = f"gemini:{model}"
        if not self.api_key:
            raise ProviderError("GEMINI_API_KEY is not set")

    async def generate(self, prompt: str, max_tokens: int = 400) -> str:
        url = self.ENDPOINT.format(model=self.model) + f"?key={self.api_key}"
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": self.temperature,
                "maxOutputTokens": max_tokens,
            },
        }
        data = await asyncio.to_thread(_post_json, url, payload)
        try:
            content = data["candidates"][0]["content"]["parts"][0]["text"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError(f"unexpected Gemini response: {str(data)[:300]}") from exc
        self.last_raw = content
        return content


class ReplayLLM(BaseLLM):
    """Answers from a recorded responses file, keyed by scenario id."""

    def __init__(self, responses: dict[str, str | None]):
        super().__init__()
        self.responses = responses
        self.current_id: str | None = None
        self.name = "replay"

    async def generate(self, prompt: str, max_tokens: int = 400) -> str:
        raw = self.responses.get(self.current_id or "")
        if raw is None:
            raise MissingResponse(f"no recorded response for scenario {self.current_id!r}")
        self.last_raw = raw
        return raw


def load_responses(path) -> dict[str, str | None]:
    responses: dict[str, str | None] = {}
    with open(path, "r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            responses[row["id"]] = row.get("raw")
    return responses
