"""Offline checks for the preset text used in onboarding and chat."""
import json
import re
from pathlib import Path

import pytest

from app.services.llm_service import BANNED_PHRASES


PRESETS = json.loads(
    (Path(__file__).parents[1] / "app" / "config" / "presets.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize("preset", PRESETS, ids=lambda p: p["id"])
def test_preset_avoids_banned_phrases(preset):
    text = json.dumps(preset, ensure_ascii=False).casefold()
    # Mirror used the infinitive of the service's "holding space" ban.
    for phrase in (*BANNED_PHRASES, "hold space"):
        assert phrase.casefold() not in text


@pytest.mark.parametrize("preset", PRESETS, ids=lambda p: p["id"])
def test_preset_does_not_require_a_question(preset):
    modifier = " ".join(preset["system_prompt_modifier"].casefold().split())
    for sentence in re.split(r"(?<=[.!?]) ", modifier):
        if sentence.startswith(("never ", "do not ", "don't ")):
            continue
        # Coach previously scripted a literal question after "You ask:".
        assert not re.match(r"(?:you )?ask:\s*.+\?", sentence), sentence
        if "question" in sentence:
            assert not re.search(r"\b(?:per|every|each) (?:reply|response|message|turn)\b", sentence), sentence
            assert not re.search(r"\b(?:always|must) (?:ask|end|finish|close)\b", sentence), sentence
            assert not re.match(r"(?:you )?(?:end|finish|close) with\b", sentence), sentence
