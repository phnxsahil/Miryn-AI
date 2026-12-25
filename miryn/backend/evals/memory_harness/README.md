# Memory harness

A repeatable measurement of Miryn's memory: what gets stored from a long
message, what reaches the reply prompt, and how that changes when the code
changes. Design notes and research grounding are in `DESIGN.md`; the numbers
are in `EVAL_LOG.md`.

## Run it

From `miryn/backend`, in a venv with `requirements.txt` plus `pgserver` and
`fastembed`:

```sh
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt pgserver fastembed

# every scenario, one scoreboard (~45s)
python evals/memory_harness/harness.py --all

# or one scenario
python evals/memory_harness/harness.py --out /tmp/miryn-baseline.json
python evals/memory_harness/harness.py \
  --expectations evals/memory_harness/holdout_expectations.json \
  --out /tmp/miryn-holdout.json
```

Scenarios: `expectations.json` (tuning), `holdout`, `hinglish`,
`attribution`, `deletion`, `correction` (run with `--supersession on`),
`indirect` (oblique questions plus negative controls, run at 200 extra facts),
and `--growth-unique N` for memory at scale.

It needs no provider key, no network and no account. A throwaway PostgreSQL 16
with pgvector comes from `pgserver`; embeddings come from a local 384-dim
bge-small model so the semantic leg behaves like production without calling
Gemini.

`--profile path/to/profile.txt` runs the same probes against your own text
instead of the synthetic persona. Keep a real person's profile out of the repo.

## What it measures

Stage A (extraction): expected facts captured, duplicate groups, rows with no
grounding in the input, hypotheticals or questions that should never have been
stored, and how many rows one emotion leaves behind after 8 mentions.

Stage B (injection): for each probe question, whether the fact or rule needed
to answer it actually appears in the assembled prompt, plus the prompt size.

It does not grade the model's prose. The harness proves the prompt carries the
right material; a live-model pass is a separate, quota-consuming run.

## Adding a case

Edit `expectations.json` (or add a second pair of persona + expectations) with:

- `expected_facts`: `must` tokens that all have to appear in one stored row.
- `must_not_store`: facts that should never be stored, and why.
- `probes`: question, `kind` (`recall`, `rule`, `voice`), and `require` token
  groups that must reach the prompt.

Then add a row to `EVAL_LOG.md` with the before and after numbers. A change
that does not move a number does not belong in the branch.
