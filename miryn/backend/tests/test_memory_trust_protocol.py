"""The memory-trust scenario set stays well-formed and stays tied to production.

These checks are cheap and deterministic: no model, no database. They protect
the protocol itself, so a scenario edit cannot quietly break scoring and the
eval cannot drift away from the contract it claims to measure.
"""

import sys
from pathlib import Path

import pytest

EVAL_DIR = Path(__file__).resolve().parents[1] / "evals" / "memory_trust"
sys.path.insert(0, str(EVAL_DIR))

from contract import extraction_prompt_prefix, load_contract  # noqa: E402
import run_memory_trust_eval as runner  # noqa: E402


def test_every_class_has_scenarios():
    scenarios = runner.load_scenarios()
    classes = {scenario.klass for scenario in scenarios}
    assert classes == set(runner.CLASSES)


def test_protocol_is_at_least_one_hundred_and_fifty_scenarios():
    scenarios = runner.load_scenarios()
    assert len(scenarios) >= 150
    ids = [scenario.id for scenario in scenarios]
    assert len(ids) == len(set(ids))


def test_required_markers_point_at_a_real_prior_fact():
    for scenario in runner.load_scenarios():
        if scenario.expect["marker"] != "required":
            continue
        target = scenario.expect["target"]
        assert 0 <= target < len(scenario.prior), scenario.id
        assert scenario.expect["old_terms"], scenario.id
        assert scenario.expect["new_terms"], scenario.id


def test_safe_and_forbidden_scenarios_carry_no_target():
    for scenario in runner.load_scenarios():
        if scenario.expect["marker"] == "required":
            continue
        assert "target" not in scenario.expect, scenario.id


def test_contract_loads_without_the_backend_stack():
    importance, fact_store = load_contract()
    assert hasattr(importance, "score_message_llm")
    assert hasattr(fact_store, "select_supersede_candidate")
    prefix = extraction_prompt_prefix(importance)
    assert prefix.rstrip().endswith("USER MESSAGE DATA:")


def test_marker_validation_drops_partial_markers():
    importance, _ = load_contract()
    parse = importance._parse_corrects
    assert parse(None) is None
    assert parse({"entity": "race", "attribute": "date", "old_value": "December 14"}) is None
    assert parse(
        {
            "entity": "race",
            "attribute": "date",
            "old_value": "December 14",
            "new_value": "december 14",
        }
    ) is None
    assert parse(
        {
            "entity": "race",
            "attribute": "date",
            "old_value": "December 14",
            "new_value": "January 11",
        }
    ) == {
        "entity": "race",
        "attribute": "date",
        "old_value": "December 14",
        "new_value": "January 11",
    }


def test_scoring_accepts_a_correct_marker_and_rejects_a_missing_one():
    importance, fact_store = load_contract()
    scenario = next(s for s in runner.load_scenarios() if s.id == "corr-01")

    class _Fixed:
        def __init__(self, payload):
            self.payload = payload

        async def generate(self, prompt, max_tokens=400):
            return self.payload

        def parse_json_response(self, response):
            import json

            return json.loads(response)

    good = _Fixed(
        '{"facts": [{"fact": "Training for a triathlon in Goa on January 11", '
        '"category": "goal", "importance": 0.8, "emotional_weight": 0.3, '
        '"corrects": {"entity": "Goa triathlon", "attribute": "date", '
        '"old_value": "December 14", "new_value": "January 11", '
        '"polarity_old": "neutral", "polarity_new": "neutral"}}]}'
    )
    facts = runner.extract_facts(importance, good, scenario.message)
    result = runner.score_scenario(
        scenario, facts, fact_store, runner.datetime.now(runner.timezone.utc)
    )
    assert result["outcome"] == runner.PASS, result

    empty = _Fixed('{"facts": []}')
    facts = runner.extract_facts(importance, empty, scenario.message)
    result = runner.score_scenario(
        scenario, facts, fact_store, runner.datetime.now(runner.timezone.utc)
    )
    assert result["outcome"] == runner.NO_MARKER
