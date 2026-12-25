# Miryn memory: what is broken, what the good systems do, what we copy

Written 13 Dec 2026, after the 2:45am test run. Read this before changing
memory code again, so none of it gets relitigated from scratch.

## The failure, in one paragraph

A 3,800-character profile message went in and 7 facts came out. The product
names, the writing identity, the family block, the habits and every "how to be
with me" rule were dropped. "Felt anxiety" was logged 8 times. Asked what the
user was working on, Miryn named nothing and said "four finished projects".
Asked for two lines in the user's voice it produced a second-person comfort
paragraph. It invented small details. In short: memory behaves like a resume
summary, not like a person who knows you.

## Measured baseline (harness, `evals/memory_harness`)

| metric | baseline (v1 extraction + v1 injection) |
| --- | --- |
| profile chars in | 3,653 |
| facts stored | 3 |
| expected facts captured | 4 / 32 (12%) |
| probes answerable from the injected context | 0 / 9 (0%) |
| forbidden facts stored (a hypothetical question) | 1 |
| near-duplicate emotion rows after 8 repeats | 2 rows, 1 cluster |

Root causes, in code:

1. `IMPORTANCE_MAX_FACTS_PER_MESSAGE = 3`. The extractor throws away
   everything after the third fact of a message. A profile is one message.
2. Scoring is sentence-level. "my mother X ... my father Y ... my sister Z"
   becomes one 160-character fact, truncated mid-sentence, so Pippin the dog
   is lost to the truncation, not to the filter.
3. There is no category for instructions. "Don't open with I understand" is
   not a first-person assertion, so it can never be stored, let alone
   injected ahead of episodic chatter.
4. There is no category for the user's projects, so "Kettle is my main
   product" scores as chitchat and is dropped.
5. Storage floor is `IMPORTANCE_CORE_THRESHOLD * 0.8 = 0.6`, so ordinary
   preferences (0.55) are never persisted.
6. Dedupe is an exact hash of the normalised text. "Feels anxious about the
   interview" and "Feels anxious again about the interview" are two rows.
7. The prompt gets `list_top(8)` - eight importance-ordered facts with a
   lexical relevance tie-break - and five message snippets. Behavioural rules
   and identity compete with everything else for those eight slots, and
   nothing guarantees a rule is ever included.
8. Question detection only catches "do you / do I / would you" inversion, so
   "If I moved to Bangalore next year would that be a mistake?" is stored as
   an identity fact.

## What the good systems actually do (read 13 Dec 2026)

### Mem0 (Chhikara et al., 2025, arXiv:2504.19413)

Two phases: **extraction** of candidate facts from a message pair with a
conversation summary plus a recent-message window, then an **update** phase
that retrieves the top-s semantically similar existing memories and asks the
model to choose one of `ADD`, `UPDATE`, `DELETE`, `NOOP` for each candidate.
The point is that memory writes are a decision against existing memory, not
an append. Their graph variant additionally marks contradicted relationships
invalid instead of deleting them, so temporal questions still work.

Copy: the update-as-decision idea, at the granularity Miryn can afford
(no second model call per message; a deterministic near-duplicate check plus
the existing LLM refinement pass in the worker).

### Letta / MemGPT (Packer et al., 2023; Letta memory blocks, 2025)

The context window is split into named blocks - `persona`, `human`, and
whatever else the app needs - each with a label, a value and a **character
limit**. The blocks are always in context and the agent can edit them. The
limit is the whole design: you decide up front how much of the window belongs
to "who this person is" and "how they want to be treated", and that budget
cannot be eaten by retrieval.

Copy: Miryn needs exactly this. A small always-injected block for identity and
interaction rules, with a character cap, separate from ranked retrieval.

### Zep / Graphiti (Rasmussen et al., 2025, arXiv:2501.13956)

Three tiers: an episode subgraph (raw messages, non-lossy), a semantic entity
subgraph (entities and relations extracted from episodes, resolved against
existing entities), and a community subgraph (summaries of clusters). Edges
carry **periods of validity**, so a fact is invalidated rather than deleted
and "what was true in March" stays answerable.

Copy: the separation of raw episodes from derived semantic facts (Miryn
already has messages vs memory_facts), and the validity idea, which is what
supersession should become. Not copying the graph database: pgvector plus
typed rows is enough at this size, and a graph store is a new service to run.

### What we deliberately do NOT copy

- A graph database (Neo4j) or community summarisation. Cost and operational
  weight for a single-user companion with a few hundred facts.
- An LLM call on the write path for every message. The free Gemini key is
  20 requests/day; a write-path model call would eat the whole quota.
- A novel architecture. Every piece below is one of the above, applied to
  Miryn's actual code.

## The design we are moving to

Three stores, mapped onto the existing schema (no migration needed):

1. **Always-injected block** (`category in ('instruction', 'identity')`,
   character-capped). Interaction rules and core identity. Never ranked
   against episodic facts. This is Letta's `human` block.
2. **Current focus** (`category in ('project', 'goal', 'work_career')`,
   recency-ordered). What the user is building right now. Answers "what am I
   working on".
3. **Ranked facts** (everything else), hybrid relevance + importance, filling
   the remaining budget.
Plus the existing episodic messages for narrative recall.

Extraction becomes: segment into atomic statements, classify each one
(instruction / project / statement / question / fragment), score the
statements, merge near-duplicates instead of appending, and keep preferences
down to 0.4 importance.

Injection becomes: section-budgeted context assembly with a fixed order
(rules, identity, current focus, ranked facts, past conversations, recent
turns) instead of a flat top-8 list.

## Change log

| date | change | measured effect |
| --- | --- | --- |
| 13 Dec | harness built, baseline recorded | 12% fact coverage, 0/9 probes |
| 13 Dec | atomic statement segmentation, instruction/project/stressor/like kinds, per-message cap 3 -> 40 | coverage 12% -> 100% (tuning), 72% on first holdout run |
| 13 Dec | question and hypothetical guard, embedded-assertion capture, name/age handling | 1 forbidden hypothetical -> 0 |
| 13 Dec | near-duplicate merge on write (Mem0 update phase) | 8 emotion repeats -> 1 row |
| 13 Dec | sectioned prompt assembly with reserved budgets, intent boosts, relevance weight 2.0 | probes 0/9 -> 9/9, holdout 5/8 -> 8/8 |
| 13 Dec | LLM extractor: cap 3 -> `IMPORTANCE_MAX_FACTS_PER_MESSAGE`, instruction/project categories, 400 -> up to 2,400 output tokens | not measurable offline; unit test pins >3 facts |
| 13 Dec | heuristic correction markers ("actually ... moved to", "correction: ... not ...") + durable supersession behind `MEMORY_SUPERSESSION_ENABLED` | stale values in fact sections 2 -> 0; audit row + restore verified in tests |
| 13 Dec | read-path correction ordering | measured no change (recency ordering already covers it); left OFF |
| 13 Dec | semantic fact ranking from the source message vector (migration 017, no extra embedding request) + subject diversity | probes at 50-200 facts 6/9 -> 8/9 |
| 13 Dec | people block: immediate family and pets, matched by content | probes at 200 facts 8/9 -> 9/9 |
| 13 Dec | work_career patterns for "applying / interviewing / looking for", "I build" | 500 facts 8/9 -> 9/9 (the fact had never been stored; only the raw message was answering it) |
| 13 Dec | people block ordered by lexical overlap with the question | attribution 2/3 -> 3/3 (sister no longer listed before the cousin) |
| 13 Dec | Hinglish extraction: markers, categories, rules, Hindi question words | Hinglish facts captured 14% -> 100%, probes 3/6 -> 6/6; English unchanged |
| 13 Dec | a deleted fact is not re-created by an identical restatement (manual add still works) | deletion scenario probes 1/2 -> 2/2 |

Every number and the intermediate steps are in `EVAL_LOG.md`.
