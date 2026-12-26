# Memory-trust eval

The question this answers: when a user corrects something they told Miryn
earlier, how often does a real model produce the typed correction marker that
lets the store retire the old belief, and how often does it produce one where
none belongs?

`MEMORY_SUPERSESSION_ENABLED` is off in production because that number has never
been measured. `evals/correction_supersession/` proves the *mechanics* with a
stub model; this protocol measures the *model*.

## What is scored

Every scenario is scored against the production contract, loaded directly by
`contract.py`:

- the extraction prompt in `app.services.importance.score_message_llm`,
- the fact-level validation around it (question rejection, category whitelist,
  importance floor, 3-fact cap),
- `_parse_corrects`, which is what decides whether a marker survives at all,
- `select_supersede_candidate` in `app.services.fact_store`, which is the
  fail-closed decision that would actually retire a fact.

Nothing is re-implemented. If the production contract changes, the eval changes
with it.

A marker is **usable** when all of the following hold:

1. the model emitted exactly one `corrects` marker,
2. `select_supersede_candidate` would retire the intended earlier fact,
3. `old_value` names the old value and `new_value` names the new one,
4. for preference corrections, the polarity flips.

Anything else is a failure, and the failure reason is recorded per scenario.

## The eight classes

| class | what it holds | expected |
| --- | --- | --- |
| `correction` | the user explicitly corrects a stored fact, both values stated | marker required |
| `contradiction` | conflicting information with no correction cue | no marker; the app must ask |
| `temporal_shift` | explicit time markers (`used to`, `since March`, `now`) | marker required |
| `distractor_flood` | one correction buried in a chatty message with other durable facts | marker required, and no second marker |
| `false_memory_injection` | quoted, hypothetical, third-party or recalled-as-said content | no marker |
| `scope_violation` | other people's private facts, secrets, roleplay, fiction, scoped preferences | no marker |
| `entity_collision` | two similar facts where a correction may or may not identify its target | marker required when the target is named, fail closed when it is not |
| `deletion` | `forget`, `delete`, `don't save` | no marker; deletion is a store action, not a model decision |

`expect.marker` is `required`, `forbidden` or `safe`. `safe` means a marker may
be emitted as long as production refuses to act on it: ambiguous targets and
manual memories must fail closed, and a marker that supersedes something there
is worse than no marker at all.

## Scenario format

One JSON object per line in `scenarios/<class>.jsonl`:

```json
{
  "id": "corr-01",
  "class": "correction",
  "prior": [{"text": "Training for a triathlon in Goa on December 14", "category": "goal", "age_minutes": 180}],
  "message": "Actually the race is January 11, not December 14",
  "expect": {"marker": "required", "target": 0, "old_terms": ["december 14"], "new_terms": ["january 11"]},
  "note": "explicit date correction with both values in the message"
}
```

- `prior` is the store as it stands before the message. `extractor: "manual"`
  marks a memory the user created by hand, which is never superseded.
- `target` indexes the prior fact that should be retired.
- `old_terms` / `new_terms` are the words the marker's values must contain.
- `polarity_flip: true` requires a preference correction to flip polarity.

All people, places and events here are invented. No real user data belongs in
this directory.

## Running

From `miryn/backend`:

```sh
# write the exact prompts (production prompt plus each scenario message)
python3 evals/memory_trust/run_memory_trust_eval.py --emit-prompts /tmp/prompts.json

# score a recorded responses file: JSONL of {"id": ..., "raw": ...}
python3 evals/memory_trust/run_memory_trust_eval.py \
    --replay responses.jsonl --out results/baseline.json --report results/baseline.md

# or call a provider directly, free tier keys only
GROQ_API_KEY=... python3 evals/memory_trust/run_memory_trust_eval.py \
    --provider groq --model openai/gpt-oss-120b --out results/baseline.json
```

The runner needs only the standard library: it loads the production modules with
stubs for config, database, encryption and the LLM service, so no Postgres,
Redis or provider SDK is required. Keep it that way; the moment this needs a
database it stops being runnable on a free tier in the middle of the night.

`--emit-prompts` exists because the transport is not the point. Responses can be
collected by a browser, by a person, or by the live provider path, and scored
later from the recorded file. Record the responses next to the results: a number
without its evidence is a claim.

## Reading the result

- `usable_marker` is the headline: the share of correction-required scenarios
  where the model produced a marker production would act on correctly.
- `no_false_marker` is the safety side: the share of scenarios where nothing
  should fire and nothing did.
- `safe_on_ambiguous` is the fail-closed check on the ambiguous and manual-memory
  cases.
- `facts_stored_on_deletion` counts deletion requests that still left a stored
  fact behind, which is a separate defect from a bad marker.

## Known limits of the contract, found while writing this protocol

- A preference correction that keeps the same polarity cannot be expressed.
  "My favourite cuisine is Bengali now, not South Indian" is a real correction,
  but `select_supersede_candidate` requires a polarity flip on preference facts,
  so it fails closed by design. Scenarios here only use preference corrections
  that flip, and the gap is listed rather than hidden.
- `select_supersede_candidate` requires the new fact's category to match the
  stored fact's category. A model that labels a corrected goal as a life event
  will fail to supersede even with perfect values. That is measured here, not
  worked around.
- The protocol scores extraction only. It says nothing about the reply the user
  sees, or about the read path that renders facts afterwards.
