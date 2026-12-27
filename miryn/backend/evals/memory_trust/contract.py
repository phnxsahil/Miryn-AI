"""Load Miryn's production fact-extraction contract without booting the app.

Why this exists
---------------
A memory-trust eval is only worth anything if it scores the contract production
actually runs: the extraction prompt in ``app.services.importance``, the
fact-level validation around it, and the typed explicit-correction marker
(``entity`` / ``attribute`` / ``old_value`` / ``new_value`` / polarity) that
``FactStore.link_explicit_corrections`` consumes through
``select_supersede_candidate``.

Importing those modules normally drags in the whole backend stack (pydantic
settings, Supabase, Redis, provider SDKs) and expects a live database. This
module registers minimal stubs for ``app.config``, ``app.core.database``,
``app.core.encryption`` and ``app.services.llm_service`` first, so the real
modules import on the standard library alone.

Nothing is re-implemented here. The prompt, the parsing and the supersede
decision are the production functions, called directly.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
import types
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]

PROBE_MESSAGE = "PROBE: what do you remember about me?"


def _stub(name: str, **attrs) -> None:
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    sys.modules[name] = module


def _install_stubs() -> None:
    if "app.config" not in sys.modules:
        class _Settings:
            # The eval never writes facts, so the production gate stays as it
            # ships. Kept here so any module that reads it still imports.
            MEMORY_SUPERSESSION_ENABLED = False

        _stub("app.config", settings=_Settings())

    if "app.core.database" not in sys.modules:
        def _unavailable(*args, **kwargs):
            raise RuntimeError("database access is stubbed out for this eval")

        _stub(
            "app.core.database",
            get_db=_unavailable,
            get_sql_session=_unavailable,
            has_sql=lambda: False,
        )

    if "app.core.encryption" not in sys.modules:
        _stub(
            "app.core.encryption",
            decrypt_text=lambda value: value,
            encrypt_text=lambda value: value,
            encryption_available=lambda: False,
        )

    if "app.services.llm_service" not in sys.modules:
        class _LLMService:
            @classmethod
            def quota_dead(cls) -> bool:
                return False

        _stub("app.services.llm_service", LLMService=_LLMService)


def load_contract():
    """Return the production (importance, fact_store) modules."""
    if str(BACKEND) not in sys.path:
        sys.path.insert(0, str(BACKEND))
    _install_stubs()
    importance = importlib.import_module("app.services.importance")
    fact_store = importlib.import_module("app.services.fact_store")
    return importance, fact_store


class _CaptureLLM:
    """Records the prompt production sends and answers with no facts."""

    def __init__(self) -> None:
        self.prompt: str | None = None

    async def generate(self, prompt: str, max_tokens: int = 400) -> str:
        self.prompt = prompt
        return json.dumps({"facts": []})

    def parse_json_response(self, response: str):
        return json.loads(response)


def extraction_prompt_prefix(importance) -> str:
    """The exact production prompt, minus the user message appended to it."""
    llm = _CaptureLLM()
    asyncio.run(importance.score_message_llm(llm, PROBE_MESSAGE))
    prompt = llm.prompt or ""
    if not prompt.endswith(PROBE_MESSAGE):
        raise RuntimeError(
            "production extraction prompt no longer ends with the raw user "
            "message; the eval's prompt assembly needs updating"
        )
    return prompt[: -len(PROBE_MESSAGE)]


def extract_facts(importance, llm, message: str):
    """Run production extraction over one user message."""
    return asyncio.run(importance.score_message_llm(llm, message))
