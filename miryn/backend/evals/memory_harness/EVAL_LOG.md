# Memory eval log

Every number here comes from `python evals/memory_harness/harness.py`. The
harness runs the production code paths against a throwaway PostgreSQL with
pgvector and a local 384-dim embedding model, so it costs nothing and needs no
provider key. Run it before and after any memory change and add a row.

Two personas:
- **tuning** (`persona_synthetic.md`): the persona the changes were developed
  against. 3,653 characters, 32 expected facts, 9 probes.
- **holdout** (`holdout_persona.md`): written once, before tuning, different
  domain and phrasing. 1,439 characters, 25 expected facts, 8 probes. Its
  first-run numbers are the honest generalisation check.

Metrics:
- **coverage** = expected facts that have a matching stored row / expected facts.
- **probes** = questions whose required fact or rule actually reaches the
  assembled reply prompt / probes. This is the necessary condition for the
  model to answer; it does not grade the prose.
- **dup rows**, **ungrounded rows**, **forbidden stored**: duplicate groups,
  stored rows with no grounding in the input, and hypotheticals/questions that
  should never have been stored.
- **emotion rows** = stored rows in stressor/emotional_event after the same
  emotion is expressed 8 times.

## Baseline, before any change (13 Dec 2026, `main` @ 78cf3c7)

| | tuning | holdout |
| --- | --- | --- |
| facts stored | 3 | n/a |
| coverage | 4/32 (12%) | n/a |
| probes answerable | 0/9 (0%) | n/a |
| forbidden stored | 1 (a hypothetical question) | n/a |
| duplicate groups | 0 | n/a |
| ungrounded rows | 0 | n/a |
| emotion rows after 8 repeats | 2 (1 cluster) | n/a |
| mean prompt context | 922 chars | n/a |

What the 3 stored facts were: one 160-character family sentence truncated
mid-way (so the dog was lost), "Speak Malayalam at home", and the hypothetical
"If I moved to Bangalore next year would that be a mistake".

## After each change

| step | coverage | probes | notes |
| --- | --- | --- | --- |
| 1. atomic statement segmentation + instruction/project kinds + per-message cap 3 -> 40 | 66% | 2/9 | 24 facts, 11 of them rules |
| 2. question/hypothetical guard + name/age/age-correct rewrite + media preferences | 84% | 2/9 | 34 facts |
| 3. section headers ("what I'm building", "what I'm anxious about", "things I like") + pet/routine patterns | 100% | 2/9 | extraction no longer the bottleneck |
| 4. near-duplicate merge on write (Mem0-style update) | 100% | 2/9 | 8 emotion repeats -> 1 row |
| 5. sectioned prompt assembly (`list_for_prompt` + `_format_context`) | 100% | 6/9 | rules and identity get reserved budgets |
| 6. budget tuning + query-intent boosts + relevance weight 2.0 | 100% | 9/9 | 3,345-char context |

## Final, 13 Dec 2026

| | tuning | holdout |
| --- | --- | --- |
| facts stored | 33 | 20 |
| coverage | 32/32 (100%) | 25/25 (100%) |
| probes answerable | 9/9 (100%) | 8/8 (100%) |
| forbidden stored | 0 | 0 (1 rule row legitimately quotes "as an AI") |
| duplicate groups | 0 | 0 |
| ungrounded rows | 0 | 0 |
| emotion rows after 8 repeats | 4 (all distinct topics) | 1 |
| mean prompt context | 3,345 chars | 2,247 chars |

Holdout first run, before any holdout-specific fixes: 18/25 (72%) coverage,
5/8 probes. The gaps it exposed were generic (no pattern for "I'm a nurse at",
PCOS/metformin, "I get migraines", "Things I like:" lists, "business called X"
being misfiled as a relationship). Those were fixed as generic rules; no
persona-specific string was added.

## What is NOT measured here

- **Reply prose.** Whether the model writes in the user's voice, asks a
  question back, or invents a detail is a model-behaviour question. The
  harness proves the prompt now carries the rules and facts it needs; it does
  not prove compliance. A live-model pass needs provider quota, so it is a
  separate, explicitly approved run.
- **Semantic embedding quality.** The harness uses bge-small (384-dim) rather
  than Gemini's embedding model, so absolute similarity numbers differ from
  production. Rankings and coverage are what the harness compares.
- **Long-horizon drift.** Facts accreting over months, supersession chains,
  and what happens when a fact is corrected twice are not in this harness yet.

## Correction scenario (added 13 Dec 2026)

`correction_expectations.json`: a person states a date and a savings goal, then
corrects both in a later message the way people do ("actually ... moved to",
"correction: ... not ..."). Probes ask for the current value and count the old
value as a violation if it still reaches the fact sections.

| mode | stale values in fact sections | stale values anywhere | new value ranked first |
| --- | --- | --- | --- |
| supersession off, ordering off | 2 / 2 | 2 | 2/2 |
| supersession off, ordering on | 2 / 2 | 2 | 2/2 |
| supersession on, ordering on | 0 / 2 | 1 | n/a (old value gone) |

What this says:

- Durable supersession works and is the only thing that removes the stale
  value from the prompt: the replaced row flips to `superseded`, an encrypted
  audit row is written, and `restore_superseded` can bring it back.
- Read-path correction *ordering* moved nothing, because the sectioned prompt
  already sorts the current-focus block by recency. It is implemented and left
  OFF with that measurement recorded, rather than shipped as dead weight.
- One stale value still reaches the prompt through "relevant past
  conversations": raw episodes are kept non-lossy on purpose, so the original
  profile message still contains "1.5 lakh". The prompt now tells the model
  the fact list is the current truth and that earlier conversation text can be
  outdated.

Getting there needed two fixes the scenario exposed: a correction must not be
merged into the row it replaces (near-duplicate merge ran first), and a
negated old value must not be stored inside the new fact ("Saving 2 lakh by
June, not 1.5 lakh" kept the stale number in every prompt that showed the
correction).

## Memory growth (added 13 Dec 2026)

`--growth-unique N` ingests N distinct fact-bearing messages after the
persona, to model a chat that has been running for weeks. `--growth N` cycles
a fixed list of realistic small messages.

| distinct facts | probes answered | prompt size |
| --- | --- | --- |
| 0 | 9 / 9 | 3,609 chars |
| 200 | 9 / 9 | 4,090 chars |
| 500 | 9 / 9 | 4,105 chars (after the work-pattern fix below) |

Plain chatter barely grows memory (200 filler messages added 2 facts), which
is the intended behaviour. Distinct facts do grow it, and until this pass the
prompt degraded: with 50 synthetic relationship facts the family and dog
probes failed, because one category filled the ranked section and lexical
relevance cannot connect "my dog" to "a beagle called Pippin".

Three changes, each measured:

1. **Semantic fact ranking** (migration 017 + `list_for_prompt(query_embedding=...)`).
   Facts get the source message's vector at write time, so ranking costs no
   extra embedding request. 6/9 -> 8/9 at 50 and 200 facts.
2. **Subject diversity in the ranked section**: one row per distinct subject
   before filling by score, so ten cousins cannot crowd out the mother. No
   change on its own (still 8/9).
3. **A people block** (immediate family and pets, matched by content, not
   importance): 8/9 -> 9/9 at 200 facts. Repeated mentions inflate importance
   until acquaintances score like family, so the block filters on words
   ("mother", "dog", "beagle"), not on the score.

Per-fact embeddings (`MEMORY_FACT_EMBEDDINGS`, one embedding request per fact)
were tried and moved nothing once the people block existed, so the flag stays
off.

The last failure at 500 facts was not ranking at all: "I am applying for
backend roles" was never stored, because no work_career pattern matched
"I'm applying / interviewing / looking for" or "I build". It used to be
answerable only because the raw profile message was still in recent-episode
retrieval, which is exactly the fragility this whole round is about. With the
pattern added, 500 facts score 9/9.

No time-based decay was added. The concern was that repeated mentions inflate
importance until trivia outranks real facts (bumped_importance converges on
0.99). Measured effect: the rules, identity and people blocks are matched by
category or content, not by importance, so inflation cannot push them out; the
ranked section is bounded by a character budget and now ranks semantically.
Nothing measured showed stale trivia displacing an answer, so adding decay
would be a change with no evidence behind it. If it becomes a problem, the
signal to add is `last_seen_at` age in the ranking, not deletion.

## Attribution (added 13 Dec 2026)

`attribution_expectations.json`: several people with the same kind of
attribute (where they live) plus a hedged plan ("I'm planning a move to Pune
next year, if the clinic transfer comes through") that must not be stored as
settled. This guards the live bug Sahil saw on 24 Nov: Miryn mixed one
person's moving plans with another's.

| metric | before | after |
| --- | --- | --- |
| probes answered | 4 / 4 | 4 / 4 |
| right person ranked first | 2 / 3 | 3 / 3 |
| hedged plan stored as fact | 0 | 0 |

The failure was ordering, not storage: the people block listed the sister
before the cousin in every prompt, because all facts from one message share
that message's embedding, so cosine cannot tell two people apart and the tie
broke on string order. The people block now orders by lexical overlap with
the question (plus a small bonus for close family and pets). This is also the
concrete limit of message-level embeddings: they group facts by the message
they came from, not by what each fact says. Per-fact embeddings would fix it
properly and cost one embedding request per fact; measured against the growth
scenario they moved nothing, so that stays off.

## Hinglish (added 13 Dec 2026)

Hinglish is how Sahil actually writes to Miryn; the 2:45am profile test was in
English. `hinglish_expectations.json` is a synthetic Roman-script Hinglish
profile with the same fact shapes: identity, a product, family, a pet, a
stressor, habits and how-to-talk rules.

| metric | before | after |
| --- | --- | --- |
| facts captured | 2 / 14 (14%) | 14 / 14 (100%) |
| probes answered | 3 / 6 | 6 / 6 |

Only one of seven test sentences produced a fact before this, and it did so
through the English word "anxiety". Added: Hinglish first-person markers
(mera/meri/mujhe/hoon...), category patterns for identity ("mera naam",
"N saal ka hoon", "X mein rehta hoon"), family and pets, "startup chalata
hoon" / "jiska naam", health ("anxiety hoti hai"), habits ("har Tuesday",
"chhod diya"), Hinglish rules ("mujhse Hindi mein baat karo", "jawab chhote
rakho"), Hindi question words (kya/kaise/kahan/kab/kaun/kitna) and
self-implying verb forms for sentences that drop the pronoun.

Hinglish facts are stored in the user's own words rather than rewritten into
English; the rewriter produced nonsense on them ("meri behen..." became a
half-translated fragment). The model reads Hinglish fine.

One regression caught and pinned by a test: bare "main" is English in "the
main exam results are out", so it is not treated as Hinglish "I". English
scenarios are unchanged: tuning 100%/9/9, holdout 100%/8/8, attribution 3/3,
growth 9/9 at 500 facts.

## Deletion (added 13 Dec 2026)

`deletion_expectations.json`: the user removes a memory from the Memory page
(the `soft_delete` path the API uses), then the same statement arrives again
in a later message.

| metric | before | after |
| --- | --- | --- |
| deleted fact back in the fact sections | yes | no |
| probes | 1 / 2 | 2 / 2 |

Cause: `soft_delete` only flips `status`, and the extractor re-created the
fact on the next mention because the unique index only covers active rows.
Now `upsert_facts` skips a fact whose key the user deleted; a manual add from
the Memory page still works, because that is the user asking for it back. The
LLM refinement pass also got its own status (`replaced`) so it no longer
looks like a user deletion.

Deliberately not changed: a genuinely new statement about the same thing
("Pippin hid under the bed again") is new memory and is stored. Only an
identical restatement is suppressed.

Residual risk, not tested here: the source message is still in `messages`, so
if retrieval surfaces that raw message the model can still see what was
deleted. Making deletion redact the source message is a product decision, not
a bug fix, and it is not destructive work to do without Sahil's OK.

## Cost of the extra work (13 Dec 2026)

Context assembly (retrieval + fact ranking + prompt build) measured on this
machine with the local embedder:

| facts stored | mean | max |
| --- | --- | --- |
| 0 | 26 ms | 41 ms |
| 200 | 33 ms | 50 ms |
| 500 | 34 ms | 50 ms |

So the semantic ranking and the extra sections cost single-digit
milliseconds at a size a real chat will not reach soon. In production add the
Gemini embedding round-trip for the query (one call, already made by
`retrieve_context` before this change); the streaming path allows 0.9 s.

`--all` runs every scenario in about 45 seconds and prints one scoreboard, so
a regression shows up in one command:

```
scenario      facts     probes    dupes   stale
tuning        32/32     9/9       0       0
holdout       25/25     8/8       0       0
hinglish      14/14     6/6       0       0
attribution   7/7       4/4       0       0
deletion      5/5       2/2       0       0
corrections   7/7       3/3       0       0
growth-200    32/32     9/9       0       0
growth-500    32/32     9/9       0       0
```

## Indirect recall, and what a general question should not carry (25 Dec 2026)

New scenario `indirect_expectations.json`, run at 200 extra facts so the
section budgets bind. Two failures showed up that the earlier scenarios could
not see, because every earlier probe named the thing it was asking about.

**1. The extractor dropped half of an ordinary life.** A profile written the way
people actually write it lost the diet, a food dislike, a supplement routine,
a deadline and a car:

| | before | after |
| --- | --- | --- |
| expected facts captured | 9/14 (64%) | 14/14 (100%) |
| oblique probes answered | 1/8 (12%) | 8/8 (100%) |

What was missing and why: `I've been vegetarian since I was 15` (rule only knew
`I'm vegetarian`), `I can't stand mushrooms` (rule only knew `I hate`), `I take
magnesium before bed` (rule needed "daily"/"every"), `I have to present to the
board on the 14th` (no deadline shape at all), `I drive a 2019 Swift` (no
possession shape at all). Added those, plus a `possession` category that ranks
with the ordinary facts instead of taking an always-on slot.

**2. A general question was answered with a dump of the user's life.** For
`what's the capital of Australia?` the prompt carried the user's cousins,
neighbours, diabetes and car, because the facts section filled its 1100
characters from whatever was left. Same for `how do I reverse a string in
python?`.

The gate is now: a message gets the ranked extras only if it points at the
user's own life, meaning it contains a self-reference ("my", "me", "I'm",
"should I", "am I"), a word that overlaps a stored fact, or a topic the
extras can answer (food, sleep, car, money, health, work, travel). Otherwise it
gets the always-on blocks only: who they are, their people, what they are
working on. The people block drops to close family and pets when the message
is not about anyone in particular.

**3. A lexical false positive made the gate leak.** `what's` prefix-matched the
word `what` inside a stored fact and looked like a real overlap, so
`what's the capital of Australia?` counted as "about the user". Apostrophes are
now stripped before tokenising and question words are stopwords.

**4. The harness caught a regression the same hour.** The gate dropped
`what medication am I on?` (bare "I" is deliberately not a strong self-
reference, since "how do I reverse a string" has one too), so holdout went
8/8 to 7/8. Fixed by treating `am I` / `should I` / `do I have` as self-
references and adding medication words to the health topic.

All nine scenarios green after: tuning 32/32 and 9/9, holdout 25/25 and 8/8,
Hinglish 14/14 and 6/6, attribution 7/7 and 4/4, deletion 5/5 and 2/2,
corrections 7/7 and 3/3, indirect 14/14 and 8/8, growth 32/32 and 9/9 at 200
and 500 facts. 337 unit tests pass; the same 6 tests fail here as before this
change (they fail on main in this sandbox too).

## Restatements were eating the prompt's memory slots (25 Dec 2026)

Eight variations of "anxious about the interview" were reaching the prompt as
five near-identical memories. The prompt has a fixed number of memory slots,
so the rest of the user's life lost its place to one feeling.

Measured across the nine probes of the tuning scenario:

| | before | after |
| --- | --- | --- |
| restated memories in prompt | 9 | 0 |
| probes answered | 9/9 | 9/9 |

The rule now drops a memory that only restates one already kept, and spends the
freed slot on the next distinct memory. Two conditions, because either alone
gets a real case wrong:

- one memory's words are almost all inside the other's ("still anxious about
  the interview" inside "anxious about the interview"), or
- nothing specific separates them: every month, name, place or amount on
  either side is one they share. That is what keeps "sister visited in March"
  and "sister visited in April" as two memories, and merges "the interview is
  making me anxious" with "anxious about the interview tomorrow".

Note the fact table was already fine here: eight anxious messages produced one
fact row, and the four "emotion rows" the report counts are three genuinely
different stressors from the profile plus that one row.

## Life drift without a correction cue (25 Dec 2026)

New scenario `drift_expectations.json`. He moves city, changes employer, and his
sister moves, none of it phrased as a correction ("actually, not X, Y"). This
is the 24 Nov complaint class: old context winning over new.

| | before | after |
| --- | --- | --- |
| profile facts captured | 3/3 | 3/3 |
| probes answered | 2/4 | 4/4 |
| new value listed before old | 0/2 | 2/2 |
| stale values in fact sections | 2 | 0 |

Two fixes:

- **Job changes were not stored at all.** "I switched jobs, I'm at Zephyr now"
  and "I joined Zephyr in June" matched no rule, because the shapes people use
  for a new employer never contain the word "work". Added them.
- **The older statement could win on vocabulary.** "Where does my sister
  live?" matches "lives in Bangalore" on the word "live", so the row he had
  already replaced ranked above "moved to Chennai". Two statements about the
  same named person or thing are now listed newest first. Ordering only: the
  older row is still stored and still visible, because hiding it is the
  supersession switch, which is his call.

The probes measure ordering rather than absence for exactly that reason: with
supersession off, "the old value is gone" is the wrong bar; "the new value is
what you read first" is the right one.

## Two guards and one gap (25 Dec 2026)

Three more scenarios, and the honest result is that two of them already passed.
Recorded anyway, because "it works" is worth being able to prove later.

- `embedded` (3/3 facts, 3/3 probes, nothing forbidden): people state facts
  inside questions ("since I'm lactose intolerant, is paneer okay?"). The
  assertion is stored, the question is not.
- `followup` (4/4 facts, 2/2 probes): a vague follow-up ("so what should I do
  about it?") is answerable because the conversation itself is in the prompt.
  This measures the whole context, not retrieval on its own, and the note in
  the scenario says so.
- The gap it found: "I'm also finishing a course in music production on the
  weekends" was not stored, because a course is never phrased as "I study".
  Added that shape; followup facts went 3/4 to 4/4.

## Appointments were not stored at all (25 Dec 2026)

The one kind of fact a companion is expected to hold. None of the shapes
people use matched a rule.

| | before | after |
| --- | --- | --- |
| appointment facts captured | 1/5 (20%) | 5/5 (100%) |
| probes answered | 4/4 | 4/4 |

"I have a dentist appointment on Tuesday", "my visa interview is on the 14th
at 9am", "I have a physio appointment every Friday" and "I'm meeting the
landlord on Saturday" were all stored as nothing. Added those shapes, with a
date word required so "I have an appointment" chatter does not become a fact
on its own.

Worth noting why the probes did not move: they were already passing, because
the raw profile message sits in episodic memory and carries the same words.
The extraction stage is what caught this, which is the argument for scoring
both stages rather than only asking "can the prompt answer it".

## Known gap: the same fact in two languages (measured, not fixed)

A Hinglish restatement of an English fact is stored twice. "my sister Nandita
lives in Bangalore" and "meri behen Nandita Bangalore mein rehti hai" both
become rows, because the near-duplicate check compares words and the two
sentences share almost none.

This cannot be fixed or verified here: the test embedder in this sandbox is
English-only and scores the pair at 0.10 cosine, no better than two unrelated
sentences (0.17). The production embedder is multilingual, so the fix is to
let the near-duplicate check accept a high embedding similarity as well as
shared words, and it needs a real multilingual embedder to measure. Recorded
so it is not mistaken for solved.

## The biggest facts are said in the fewest words (25 Dec 2026)

New scenario `lifeevents_expectations.json`: divorce, two daughters, a baby on
the way, coeliac, a dairy intolerance.

| | before | after |
| --- | --- | --- |
| expected facts captured | 4/6 (67%) | 6/6 (100%) |
| probes answered | 4/4 | 4/4 |

Two gaps:

- **The minimum-length guard dropped short, large statements.** It exists to
  keep "I am tired" out of memory, and it was also keeping out "I am coeliac"
  and "I am divorced". A high-confidence category match now earns the short
  form; chatter still does not, and there is a test for both directions.
- **A dietary constraint phrased as an inability was invisible.** "I cannot eat
  gluten" and "I can't have dairy" matched no rule, because the rule only knew
  "I don't eat". That is the difference between suggesting bread to a coeliac
  and not.

## The rules block was half empty (25 Dec 2026)

New scenario `instructions_expectations.json`. The rules block is the part of
the prompt that shapes every reply, so a rule that never reaches it changes
nothing for the user.

| | before | after |
| --- | --- | --- |
| rules captured from plain prose | 4/8 (50%) | 8/8 (100%) |
| probes answered | 2/2 | 2/2 |

Inside a labelled "How to be with me" section the scanner already tagged rules
correctly, which is why the tuning persona never showed this. Stated as plain
prose, which is how they arrive in a real long message:

- **Orders with no first person failed the first-person guard**: "do not use
  bullet points with me", "be blunt with me", "write in lowercase", "ask before
  giving advice".
- **Two of them were read as questions**, because they open with the same
  auxiliary: "do not bring up my ex" and "do not use bullet points with me"
  matched the question test and were thrown away.

Both fixed. Chatter that opens the same way ("do not worry about it", "stop the
car", "never mind") is still rejected, with tests in both directions.

## Deleting a memory only reached the fact row (25 Dec 2026)

The Memory page's remove button marks the fact deleted, and the fact stops
coming back. The message that produced it does not: it stays in episodic
memory and returns as "an old conversation" the moment a question matches its
words. The existing `deletion` scenario missed it because it asks the question
in different words from the message.

New scenario `deletion-source`, which asks in nearly the words of the message
and has no later session message, so the only thing being measured is the old
message:

| | before | after |
| --- | --- | --- |
| probes answered | 3/3 | 3/3 |
| stale values anywhere in context | 2 | 0 |
| the profile message in probe context | yes, all 3 probes | no |
| sister fact still answerable (control) | yes | yes |

Why the probes passed before and after: the grader asks whether the fact is in
the answerable part of the prompt, and the deleted fact was already gone from
there. What changed is the raw message underneath it, which is what a model
reads and paraphrases. That is the difference between "the memory is deleted"
and "the companion has forgotten it".

Two changes, both in this commit:

- `memory_layer.retrieve_context` now drops any message that is the recorded
  source of a deleted fact. Raw history stays in the database on purpose (it is
  the user's own conversation); it just stops being recalled.
- `fact_store.soft_delete` now purges the user's cached contexts. Without it a
  context cached a minute before the delete kept serving the deleted fact until
  the entry expired, which is an hour.

Not measured: the cache purge. There is no Redis in the harness, so it is
pinned by a unit test that asserts the purge is called, not by a number.

Deliberate limit: a message the user sends *after* deleting a memory is their
own recent words and stays in the conversation. The scenario with a later
restatement was written, showed the deleted words in context, and was deleted
again rather than shipped as a failure: re-reading the user's own last message
back to them is not a leak.
