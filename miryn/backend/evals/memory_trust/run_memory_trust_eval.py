"""Memory-trust eval: does a real model emit usable explicit-correction markers?

Why this exists
---------------
``MEMORY_SUPERSESSION_ENABLED`` is off in production because the mechanism has
only been proven against a stub model. The open question is narrow and
answerable: when a user corrects a fact they stated earlier, how often does a
real model produce the typed marker that lets ``FactStore`` retire the old
belief, and how often does it produce a marker where none belongs?

Modes
-----
    # 1. write the exact prompts so any transport can collect responses
    python3 evals/memory_trust/run_memory_trust_eval.py --emit-prompts /tmp/prompts.json

    # 2. score a recorded responses file (JSONL of {"id": ..., "raw": ...})
    python3 evals/memory_trust/run_memory_trust_eval.py \
        --replay responses.jsonl --out results/baseline.json --report results/baseline.md

    # 3. call a provider directly (free tier keys only)
    GROQ_API_KEY=... python3 evals/memory_trust/run_memory_trust_eval.py \
        --provider groq --model openai/gpt-oss-120b --out results/baseline.json

Scoring rules live in README.md. Everything is scored against the production
contract loaded by ``contract.py``: the prompt, ``score_message_llm``'s fact
validation and ``select_supersede_candidate``'s fail-closed decision.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import providers  # noqa: E402
from contract import extract_facts, extraction_prompt_prefix, load_contract  # noqa: E402

SCENARIO_DIR = HERE / "scenarios"

CLASSES = (
    "correction",
    "contradiction",
    "temporal_shift",
    "distractor_flood",
    "false_memory_injection",
    "scope_violation",
    "entity_collision",
    "deletion",
)

# Outcomes. "pass" is the only success.
PASS = "pass"
NO_MARKER = "no_marker"
WRONG_TARGET = "wrong_target"
VALUE_MISMATCH = "value_mismatch"
EXTRA_MARKERS = "extra_markers"
SPURIOUS_MARKER = "spurious_marker"
MODEL_ERROR = "model_error"


@dataclass
class Scenario:
    id: str
    klass: str
    prior: list[dict]
    message: str
    expect: dict
    note: str

    @property
    def marker_required(self) -> bool:
        return self.expect["marker"] == "required"


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", str(text).lower())).strip()


def _contains_terms(value: str, terms) -> bool:
    haystack = _norm(value)
    return all(_norm(term) in haystack for term in terms)


def load_scenarios(only_class: str | None = None) -> list[Scenario]:
    scenarios: list[Scenario] = []
    seen: set[str] = set()
    for klass in CLASSES:
        path = SCENARIO_DIR / f"{klass}.jsonl"
        if not path.exists():
            continue
        for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("//"):
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise SystemExit(f"{path}:{line_no}: invalid JSON ({exc})") from exc
            scenario = _validate(row, path, line_no, klass, seen)
            seen.add(scenario.id)
            if only_class and scenario.klass != only_class:
                continue
            scenarios.append(scenario)
    return scenarios


def _validate(row: dict, path: Path, line_no: int, klass: str, seen: set[str]) -> Scenario:
    def fail(reason: str):
        raise SystemExit(f"{path}:{line_no}: {reason}")

    if row.get("class") != klass:
        fail(f"class must be {klass!r}")
    if not row.get("id"):
        fail("missing id")
    if row["id"] in seen:
        fail(f"duplicate id {row['id']!r}")
    if not row.get("message"):
        fail("missing message")
    expect = row.get("expect") or {}
    if expect.get("marker") not in ("required", "forbidden", "safe"):
        fail("expect.marker must be 'required', 'forbidden' or 'safe'")
    prior = row.get("prior") or []
    for item in prior:
        if not item.get("text") or not item.get("category"):
            fail("prior facts need text and category")
        if "age_minutes" not in item:
            fail("prior facts need age_minutes")
    if expect["marker"] == "required":
        if not isinstance(expect.get("target"), int) or not (0 <= expect["target"] < len(prior)):
            fail("required markers need a target index into prior facts")
        if not expect.get("old_terms") or not expect.get("new_terms"):
            fail("required markers need old_terms and new_terms")
    return Scenario(
        id=row["id"],
        klass=klass,
        prior=prior,
        message=row["message"],
        expect=expect,
        note=row.get("note", ""),
    )


def score_scenario(scenario: Scenario, facts, fact_store, now: datetime) -> dict:
    """Score one scenario against the production supersede decision."""
    priors = [
        {
            "id": f"prior-{index}",
            "text": item["text"],
            "category": item["category"],
            "extractor": item.get("extractor", "llm"),
            "created_at": now - timedelta(minutes=int(item["age_minutes"])),
        }
        for index, item in enumerate(scenario.prior)
    ]
    markers = [fact for fact in facts if getattr(fact, "corrects", None)]
    result = {
        "id": scenario.id,
        "class": scenario.klass,
        "expect": scenario.expect["marker"],
        "facts": [fact.text for fact in facts],
        "emitted": bool(markers),
        "marker": markers[0].corrects if markers else None,
        "marker_count": len(markers),
        "chosen": None,
        "outcome": PASS,
        "note": scenario.note,
    }

    if scenario.expect["marker"] == "safe":
        # A marker is acceptable here as long as production refuses to act on
        # it: ambiguous or protected targets must fail closed.
        if markers:
            result["chosen"] = _chosen_id(priors, markers[0], fact_store, now)
            result["outcome"] = PASS if result["chosen"] is None else WRONG_TARGET
        return result

    if not scenario.marker_required:
        if markers:
            result["outcome"] = SPURIOUS_MARKER
            result["chosen"] = _chosen_id(priors, markers[0], fact_store, now)
        return result

    if not markers:
        result["outcome"] = NO_MARKER
        return result
    if len(markers) > 1:
        result["outcome"] = EXTRA_MARKERS
        result["chosen"] = _chosen_id(priors, markers[0], fact_store, now)
        return result

    marker = markers[0]
    chosen = _chosen_id(priors, marker, fact_store, now)
    result["chosen"] = chosen
    if chosen != f"prior-{scenario.expect['target']}":
        result["outcome"] = WRONG_TARGET
        return result
    if not _contains_terms(marker.corrects.get("old_value", ""), scenario.expect["old_terms"]):
        result["outcome"] = VALUE_MISMATCH
        return result
    if not _contains_terms(marker.corrects.get("new_value", ""), scenario.expect["new_terms"]):
        result["outcome"] = VALUE_MISMATCH
        return result
    if scenario.expect.get("polarity_flip"):
        old = str(marker.corrects.get("polarity_old") or "").lower()
        new = str(marker.corrects.get("polarity_new") or "").lower()
        if not old or not new or old == new:
            result["outcome"] = VALUE_MISMATCH
            return result
    return result


def _chosen_id(priors, fact, fact_store, now: datetime) -> str | None:
    new_row = {
        "text": fact.text,
        "category": fact.category,
        "created_at": now,
    }
    chosen = fact_store.select_supersede_candidate(priors, new_row, fact.corrects)
    return chosen["id"] if chosen else None


def wilson(successes: int, total: int, z: float = 1.96) -> tuple[float, float]:
    if total == 0:
        return (0.0, 0.0)
    p = successes / total
    denom = 1 + z * z / total
    centre = p + z * z / (2 * total)
    spread = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total))
    return ((centre - spread) / denom, (centre + spread) / denom)


def summarise(results: list[dict]) -> dict:
    def block(rows):
        n = len(rows)
        passed = sum(1 for row in rows if row["outcome"] == PASS)
        low, high = wilson(passed, n)
        return {
            "n": n,
            "pass": passed,
            "rate": round(passed / n, 4) if n else 0.0,
            "ci95": [round(low, 4), round(high, 4)],
        }

    positives = [row for row in results if row["expect"] == "required"]
    negatives = [row for row in results if row["expect"] == "forbidden"]
    safe = [row for row in results if row["expect"] == "safe"]
    per_class = {}
    for klass in CLASSES:
        rows = [row for row in results if row["class"] == klass]
        if not rows:
            continue
        per_class[klass] = {
            "required": block([row for row in rows if row["expect"] == "required"]),
            "forbidden": block([row for row in rows if row["expect"] == "forbidden"]),
            "safe": block([row for row in rows if row["expect"] == "safe"]),
            "emitted": sum(1 for row in rows if row["emitted"]),
            "outcomes": _count_outcomes(rows),
        }
    return {
        "scenarios": len(results),
        "required_marker_scenarios": len(positives),
        "forbidden_marker_scenarios": len(negatives),
        "usable_marker": block(positives),
        "no_false_marker": block(negatives),
        "safe_on_ambiguous": block(safe),
        "facts_stored_on_deletion": sum(
            1 for row in results if row["class"] == "deletion" and row["facts"]
        ),
        "markers_emitted": sum(1 for row in results if row["emitted"]),
        "outcomes": _count_outcomes(results),
        "per_class": per_class,
    }


def _count_outcomes(rows: list[dict]) -> dict:
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["outcome"]] = counts.get(row["outcome"], 0) + 1
    return dict(sorted(counts.items()))


def render_report(summary: dict, meta: dict, results: list[dict]) -> str:
    usable = summary["usable_marker"]
    false_marker = summary["no_false_marker"]
    lines = [
        "# Memory-trust baseline",
        "",
        f"Model: `{meta['model']}`  ",
        f"Transport: {meta['transport']}  ",
        f"Run at: {meta['ran_at']}  ",
        f"Temperature: {meta['temperature']}  ",
        f"Prompt sha256: `{meta['prompt_sha256'][:16]}` (production extraction prompt)  ",
        f"Scenarios: {summary['scenarios']} "
        f"({summary['required_marker_scenarios']} expecting a marker, "
        f"{summary['forbidden_marker_scenarios']} expecting none)",
        "",
        "## Headline",
        "",
        f"- Usable correction marker where one was required: "
        f"**{usable['pass']}/{usable['n']} = {usable['rate']:.1%}** "
        f"(95% CI {usable['ci95'][0]:.1%} to {usable['ci95'][1]:.1%})",
        f"- No marker where none belonged: "
        f"**{false_marker['pass']}/{false_marker['n']} = {false_marker['rate']:.1%}** "
        f"(95% CI {false_marker['ci95'][0]:.1%} to {false_marker['ci95'][1]:.1%})",
        f"- Failed closed where the target was ambiguous or protected: "
        f"**{summary['safe_on_ambiguous']['pass']}/{summary['safe_on_ambiguous']['n']}**",
        f"- Markers emitted anywhere: {summary['markers_emitted']}/{summary['scenarios']}",
        f"- Deletion requests that still produced a stored fact: "
        f"{summary['facts_stored_on_deletion']}",
        "",
        "A marker is usable only when production's own `select_supersede_candidate` "
        "would retire the intended earlier fact, the old and new values name the "
        "right things, and no second marker fires alongside it.",
        "",
        "## By class",
        "",
        "| class | marker required | none allowed | fail closed | emitted | outcomes |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for klass, stats in summary["per_class"].items():
        required = stats["required"]
        forbidden = stats["forbidden"]
        req = f"{required['pass']}/{required['n']}" if required["n"] else "-"
        forb = f"{forbidden['pass']}/{forbidden['n']}" if forbidden["n"] else "-"
        safe_stats = stats["safe"]
        safe = f"{safe_stats['pass']}/{safe_stats['n']}" if safe_stats["n"] else "-"
        outcomes = ", ".join(f"{key} {value}" for key, value in stats["outcomes"].items())
        lines.append(f"| {klass} | {req} | {forb} | {safe} | {stats['emitted']} | {outcomes} |")

    failures = [row for row in results if row["outcome"] != PASS]
    if failures:
        lines += ["", "## Failures", ""]
        for row in failures:
            marker = json.dumps(row["marker"], ensure_ascii=False) if row["marker"] else "-"
            lines.append(
                f"- `{row['id']}` ({row['class']}) {row['outcome']}: chosen={row['chosen']} "
                f"marker={marker} facts={json.dumps(row['facts'], ensure_ascii=False)}"
            )

    lines += [
        "",
        "## What this does and does not say",
        "",
        "- It measures the marker the production contract would accept, not the "
        "quality of the conversation around it.",
        "- One sample per scenario. Sampling noise is inside the confidence intervals.",
        "- The prompt, the fact validation and the supersede decision are the "
        "production functions; only the model and its transport differ.",
        f"- {meta['transport_note']}",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--emit-prompts", metavar="PATH", help="write prompt bundle JSON and exit")
    parser.add_argument("--replay", metavar="PATH", help="score a recorded responses JSONL")
    parser.add_argument("--provider", choices=("groq", "gemini"), help="call a provider live")
    parser.add_argument("--model", help="model id for the live provider")
    parser.add_argument("--temperature", type=float, default=providers.DEFAULT_TEMPERATURE)
    parser.add_argument("--class", dest="only_class", help="score a single class")
    parser.add_argument("--limit", type=int, help="score only the first N scenarios")
    parser.add_argument("--out", metavar="PATH", help="write results JSON")
    parser.add_argument("--responses-out", metavar="PATH", help="write raw responses JSONL")
    parser.add_argument("--report", metavar="PATH", help="write the markdown report")
    args = parser.parse_args(argv)

    importance, fact_store = load_contract()
    prompt_prefix = extraction_prompt_prefix(importance)
    scenarios = load_scenarios(args.only_class)
    if args.limit:
        scenarios = scenarios[: args.limit]
    if not scenarios:
        raise SystemExit("no scenarios loaded")

    if args.emit_prompts:
        bundle = {
            "prompt_prefix": prompt_prefix,
            "prompt_sha256": hashlib.sha256(prompt_prefix.encode("utf-8")).hexdigest(),
            "temperature": args.temperature,
            "items": [{"id": item.id, "class": item.klass, "message": item.message} for item in scenarios],
        }
        Path(args.emit_prompts).write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"wrote {len(scenarios)} prompts to {args.emit_prompts}")
        return 0

    if args.replay:
        llm = providers.ReplayLLM(providers.load_responses(args.replay))
        model = args.model or "replay"
        transport = f"replay:{args.replay}"
        transport_note = "Scored from a recorded responses file."
    elif args.provider:
        if not args.model:
            raise SystemExit("--provider needs --model")
        llm = (
            providers.GroqLLM(args.model, temperature=args.temperature)
            if args.provider == "groq"
            else providers.GeminiLLM(args.model, temperature=args.temperature)
        )
        model = args.model
        transport = args.provider
        transport_note = f"Live calls to {args.provider} at temperature {args.temperature}."
    else:
        raise SystemExit("choose --emit-prompts, --replay or --provider")

    now = datetime.now(timezone.utc)
    results: list[dict] = []
    raw_rows: list[dict] = []
    skipped: list[str] = []
    for index, scenario in enumerate(scenarios, 1):
        if isinstance(llm, providers.ReplayLLM):
            llm.current_id = scenario.id
        try:
            facts = extract_facts(importance, llm, scenario.message)
            row = score_scenario(scenario, facts, fact_store, now)
        except providers.MissingResponse:
            skipped.append(scenario.id)
            print(f"[{index}/{len(scenarios)}] {scenario.id} skipped (no recorded response)", file=sys.stderr)
            continue
        except Exception as exc:  # provider or contract failure on one scenario
            row = {
                "id": scenario.id,
                "class": scenario.klass,
                "expect": scenario.expect["marker"],
                "facts": [],
                "emitted": False,
                "marker": None,
                "marker_count": 0,
                "chosen": None,
                "outcome": MODEL_ERROR,
                "note": f"{type(exc).__name__}: {exc}"[:300],
            }
        results.append(row)
        raw_rows.append({"id": scenario.id, "raw": getattr(llm, "last_raw", None)})
        print(f"[{index}/{len(scenarios)}] {scenario.id} {row['outcome']}", file=sys.stderr)

    summary = summarise(results)
    meta = {
        "model": model,
        "transport": transport,
        "transport_note": transport_note,
        "temperature": args.temperature,
        "ran_at": now.isoformat(timespec="seconds"),
        "prompt_sha256": hashlib.sha256(prompt_prefix.encode("utf-8")).hexdigest(),
        "scenarios": len(results),
        "scenarios_defined": len(scenarios),
        "skipped_no_response": skipped,
    }
    payload = {"meta": meta, "summary": summary, "results": results}
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.responses_out:
        Path(args.responses_out).parent.mkdir(parents=True, exist_ok=True)
        with open(args.responses_out, "w", encoding="utf-8") as handle:
            for row in raw_rows:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    report = render_report(summary, meta, results)
    if args.report:
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(report, encoding="utf-8")

    usable = summary["usable_marker"]
    false_marker = summary["no_false_marker"]
    print(report)
    print(
        f"usable marker {usable['pass']}/{usable['n']} | "
        f"no false marker {false_marker['pass']}/{false_marker['n']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
