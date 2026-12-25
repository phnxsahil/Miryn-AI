"""Memory harness: a repeatable measurement of Miryn's memory, end to end.

It answers three questions with numbers instead of impressions:

  A. Extraction - given one long profile message, which facts survive into
     memory_facts, how many are duplicates, and did anything get invented?
  B. Injection - for a fixed probe question, does the assembled reply prompt
     contain the fact or rule needed to answer it, and where?
  C. (optional, --live-llm) Reply - what does the model actually say, graded
     against the same expectations.

Design rules:
  * Runs the production code paths (score_message_heuristic, FactStore,
    MemoryLayer, LLMService._build_system_prompt/_format_context). No
    reimplementation, so a change in app/ moves the score.
  * No network, no provider keys, no cost. A real PostgreSQL + pgvector comes
    from the `pgserver` pip package; embeddings come from a local 384-dim
    model (BAAI/bge-small-en-v1.5 via fastembed) so the semantic leg behaves
    like production without calling Gemini.
  * Every number is printed and written to a JSON report so runs can be
    diffed. Baselines live in docs/memory-eval-log.md.

Usage (from miryn/backend, venv with requirements + pgserver + fastembed):

    python evals/memory_harness/harness.py --out /tmp/miryn-baseline.json
    python evals/memory_harness/harness.py --profile /path/to/private.txt

The default persona is synthetic on purpose: this repo is public, so a real
user's profile must never be committed here.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import pathlib
import re
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone

HERE = pathlib.Path(__file__).resolve().parent
BACKEND = HERE.parent.parent

# Filler chatter for the growth simulation: realistic small messages that
# produce a few low-value facts each, the way a long-running chat does.
GROWTH_FILLER = [
    # Fact-bearing chatter, not small talk: a long-running companion chat is
    # full of these, and they are what actually grows memory.
    "my colleague Ravi is moving to the Pune office next month",
    "I bought a new monitor, 27 inch, my eyes are happier",
    "my landlord raised the rent to 26,000 from January",
    "my sister is visiting in March for a week",
    "I started swimming on Saturday mornings at the club",
    "the client at work is a payments company in Singapore",
    "I switched to a standing desk and my back feels better",
    "my friend Aditya got engaged last weekend",
    "I'm reading a book about the history of Chennai",
    "my manager is on leave until the 20th",
    "I planted two curry leaf plants on the balcony",
    "we adopted a second cat, a grey one called Pepper",
    "my phone screen cracked again, third time",
    "I'm learning to make filter coffee properly",
    "my father's knee surgery is scheduled for February",
    "I got a raise, 8 percent, effective this month",
    "I'm taking a short trip to Pondicherry in April",
    "my gym trainer quit and I'm looking for another",
    "I sold my old bike for 40,000",
    "my cousin Divya started a small bakery business",
    "I've been sleeping better since I cut evening coffee",
    "my team is hiring two backend engineers",
    "I bought noise cancelling headphones for the office",
    "my apartment lease renews in June",
    "I watched a Tamil thriller that everyone recommended",
    "my badminton partner moved to Bangalore",
    "I started writing a weekly journal on Sundays",
    "my laptop battery needs replacing, it lasts two hours",
    "I'm saving for a trip to Kerala in December",
    "my mother wants me to visit for Diwali",
]

_PLACES = ["Kochi", "Pune", "Jaipur", "Indore", "Surat", "Bhopal", "Nagpur", "Patna", "Ranchi", "Goa"]
_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October"]
_NAMES = ["Ravi", "Meera", "Arjun", "Divya", "Karthik", "Sneha", "Vikram", "Anita", "Rohit", "Priya"]
_COMPANIES = ["a logistics startup", "a bank", "a hospital", "a school", "a design studio", "a telecom company"]
_TOPICS = [
    "I visited {place} in {month} for a wedding",
    "my friend {name} works at {company} in {place}",
    "I spent {month} saving money and skipping dinners out",
    "my cousin {name} is studying in {place} until {month}",
    "I had a long call with {name} about {company}",
    "I bought a used bike in {month} for 30,000",
    "my neighbour {name} moved to {place} in {month}",
    "I helped {name} move house in {month}",
]


def _unique_fact(index: int) -> str:
    template = _TOPICS[index % len(_TOPICS)]
    return template.format(
        place=_PLACES[index % len(_PLACES)],
        month=_MONTHS[(index * 3) % len(_MONTHS)],
        name=_NAMES[(index * 7) % len(_NAMES)],
        company=_COMPANIES[(index * 5) % len(_COMPANIES)],
    )


STOPWORDS = set(
    """a an and are as at be been being but by for from had has have he her him his i if in into is it its
    me my of on or our she so than that the their them then there these they this to was we were what when
    where which who will with you your about after all also am any because before being between both could
    did do does doing don down during each few for further get got how if just more most much must now off
    once only other over own same should some such take than them very want way well were what while who
    would yes still really kinda thing things something""".split()
)


# --------------------------------------------------------------------------
# environment
# --------------------------------------------------------------------------

def configure_env() -> None:
    """Point the app at a throwaway database and guarantee no real provider call."""
    os.environ.setdefault("SECRET_KEY", "harness-secret-not-a-real-key")
    os.environ.setdefault("LLM_PROVIDER", "openai")
    os.environ.setdefault("OPENAI_API_KEY", "harness-not-real")
    os.environ.setdefault("OPENAI_BASE_URL", "http://127.0.0.1:9/v1")
    os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6399/0")
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY", "VERTEX_PROJECT_ID"):
        os.environ[name] = ""
    from cryptography.fernet import Fernet

    os.environ.setdefault("ENCRYPTION_KEY", Fernet.generate_key().decode())


def start_postgres():
    """A real PostgreSQL 16 with pgvector, from the pgserver package."""
    import pgserver

    data_dir = pathlib.Path(tempfile.mkdtemp(prefix="miryn-harness-pg-"))
    server = pgserver.get_server(data_dir)
    return server, server.get_uri()


def apply_migrations(uri: str) -> None:
    from sqlalchemy import create_engine, text

    engine = create_engine(uri)
    files = [f for f in sorted((BACKEND / "migrations").glob("*.sql")) if "sqlite" not in f.name]
    with engine.begin() as conn:
        for path in files:
            sql = path.read_text()
            # pgserver's PostgreSQL 16 ships pgvector but not pgcrypto;
            # gen_random_uuid() is core since PG13, so the extension is unused here.
            sql = sql.replace('CREATE EXTENSION IF NOT EXISTS "pgcrypto";', "")
            conn.execute(text(sql))
    engine.dispose()


class LocalEmbedder:
    """384-dim local embeddings, same shape as production, no provider call."""

    def __init__(self) -> None:
        from fastembed import TextEmbedding

        self._model = TextEmbedding(model_name="BAAI/bge-small-en-v1.5")

    def embed_with_source(self, text: str):
        vec = list(self._model.embed([text]))[0]
        return [float(x) for x in vec], "local_eval"

    def embed(self, text: str):
        return self.embed_with_source(text)[0]

    def embed_batch(self, texts):
        return [self.embed(t) for t in texts]


def install_local_embedder() -> None:
    from app.core import embeddings as embeddings_module

    local = LocalEmbedder()
    embeddings_module.embedding_service.embed_with_source = local.embed_with_source
    embeddings_module.embedding_service.embed = local.embed
    embeddings_module.embedding_service.embed_batch = local.embed_batch


# --------------------------------------------------------------------------
# text helpers
# --------------------------------------------------------------------------

def tokens(value: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9']+", value.lower()) if t not in STOPWORDS]


def stem(token: str) -> str:
    for suffix in ("ing", "ies", "es", "ed", "s"):
        if len(token) > 4 and token.endswith(suffix):
            return token[: -len(suffix)]
    return token


def _contains_token(haystack: str, needle: str) -> bool:
    hay = haystack.lower()
    needle = needle.lower()
    # Multi-word or punctuated needles ("first person", "note-taker", "1.5 lakh")
    # are substring checks; single words get prefix-tolerant matching so
    # "applications" matches "application".
    if any(ch in needle for ch in " -.,/:"):
        return needle in hay
    for token in re.findall(r"[a-z0-9']+", hay):
        if stem(token) == stem(needle):
            return True
        # Morphological tolerance, same rule the app uses: a shared prefix of
        # at least 4 characters (migraine / migraines, application / applications).
        shorter, longer = (token, needle) if len(token) <= len(needle) else (needle, token)
        if len(shorter) >= 4 and longer.startswith(shorter):
            return True
    return False


def has_all(haystack: str, needles: list[str]) -> bool:
    return all(_contains_token(haystack, n) for n in needles)


def count_near_duplicates(items: list[str], threshold: float = 0.8) -> int:
    """How many injected memories are a restatement of one already injected.

    The prompt has a fixed number of memory slots. Eight variations of "anxious
    about the interview" should use one of them, not five.
    """
    kept: list[str] = []
    dupes = 0
    for item in items:
        if any(containment(item, other) >= threshold for other in kept):
            dupes += 1
        else:
            kept.append(item)
    return dupes


def containment(a: str, b: str) -> float:
    """Share of the smaller item's words that also appear in the larger one.

    Jaccard is too blunt here: "anxious about the interview" and "still
    anxious about the interview" score 0.5, the same as two genuinely
    different memories that share a subject. Containment separates them.
    """
    ta, tb = {stem(t) for t in tokens(a)}, {stem(t) for t in tokens(b)}
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / min(len(ta), len(tb))


def jaccard(a: str, b: str) -> float:
    ta, tb = {stem(t) for t in tokens(a)}, {stem(t) for t in tokens(b)}
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def grounding_ratio(fact: str, profile_vocab: set[str]) -> float:
    fact_tokens = [stem(t) for t in tokens(fact)]
    if not fact_tokens:
        return 1.0
    return sum(1 for t in fact_tokens if t in profile_vocab) / len(fact_tokens)


# --------------------------------------------------------------------------
# harness
# --------------------------------------------------------------------------

class Harness:
    def __init__(
        self,
        expectations: dict,
        profile: str,
        supersession: bool | None = None,
        growth: int = 0,
        growth_unique: int = 0,
    ) -> None:
        self.exp = expectations
        self.profile = profile
        self.supersession = supersession
        # Number of filler messages ingested after the profile, to model a
        # long-running chat and see whether the prompt still answers the
        # same probes once memory has grown.
        self.growth = growth
        # Distinct synthetic facts, to stress the ranked section at a size a
        # real long-running chat would reach (hundreds of facts).
        self.growth_unique = growth_unique
        self.user_id = str(uuid.uuid4())
        self.conversation_id = str(uuid.uuid4())
        # Probes run in a fresh conversation, like a user opening a new chat:
        # no recent turns to lean on, only long-term memory.
        self.probe_conversation_id = str(uuid.uuid4())
        self.profile_vocab = {stem(t) for t in tokens(profile)}

    # -- setup ------------------------------------------------------------
    def bootstrap(self) -> None:
        from sqlalchemy import text

        from app.core import database

        database._db = database.Database()
        with database.get_sql_session() as session:
            session.execute(
                text("INSERT INTO users (id, email, password_hash) VALUES (:id, :email, :pw)"),
                {"id": self.user_id, "email": f"harness-{self.user_id[:8]}@example.test", "pw": "x"},
            )
            for conversation_id, title in (
                (self.conversation_id, "Harness"),
                (self.probe_conversation_id, "Probe"),
            ):
                session.execute(
                    text(
                        "INSERT INTO conversations (id, user_id, title) VALUES (:id, :user_id, :title)"
                    ),
                    {"id": conversation_id, "user_id": self.user_id, "title": title},
                )

    async def ingest_probe_turn(self, text: str, role: str = "user") -> None:
        """Store a turn in the probe conversation (no fact extraction)."""
        from app.services.memory_layer import MemoryLayer

        await MemoryLayer().store_conversation(
            user_id=self.user_id,
            role=role,
            content=text,
            conversation_id=self.probe_conversation_id,
            metadata={
                "logged_at": datetime.now(timezone.utc).isoformat(),
                "importance": 0.3,
                "memory_tier": "episodic",
            },
            message_id=str(uuid.uuid4()),
        )

    async def ingest(self, text: str, role: str = "user") -> None:
        """The write path chat.py uses: store the message, extract and store facts."""
        from app.services.fact_store import FactStore
        from app.services.importance import score_message_heuristic
        from app.services.memory_layer import chat_tier_for, MemoryLayer

        memory = MemoryLayer()
        facts = score_message_heuristic(text)
        importance = max((f.importance for f in facts), default=0.1)
        # The fact rows copy their embedding from this message, so both writes
        # must share the message id (as chat.py does with user_msg_id).
        message_id = str(uuid.uuid4())
        await memory.store_conversation(
            user_id=self.user_id,
            role=role,
            content=text,
            conversation_id=self.conversation_id,
            metadata={
                "logged_at": datetime.now(timezone.utc).isoformat(),
                "importance": importance,
                "memory_tier": chat_tier_for(importance),
            },
            message_id=message_id,
        )
        FactStore().upsert_facts(self.user_id, facts, message_id)

    def delete_fact(self, fragment: str) -> int:
        """Soft-delete active facts whose text contains `fragment`."""
        from app.services.fact_store import FactStore

        store = FactStore()
        deleted = 0
        for fact in store._list(self.user_id, 400):
            if fragment.lower() in str(fact["content"]).lower():
                if store.soft_delete(self.user_id, fact["id"]):
                    deleted += 1
        return deleted

    def stored_facts(self) -> list[dict]:
        from sqlalchemy import text

        from app.core.database import get_sql_session
        from app.core.encryption import decrypt_text

        with get_sql_session() as session:
            rows = session.execute(
                text(
                    """
                    SELECT id, fact, category, importance, emotional_weight, extractor,
                           mention_count, created_at, last_seen_at
                    FROM memory_facts
                    WHERE user_id = :user_id AND status = 'active'
                    ORDER BY created_at
                    """
                ),
                {"user_id": self.user_id},
            ).mappings().all()
        out = []
        for row in rows:
            try:
                content = decrypt_text(row["fact"]) or ""
            except Exception:
                content = ""
            out.append(
                {
                    "id": str(row["id"]),
                    "content": content,
                    "category": row["category"],
                    "importance": row["importance"],
                    "emotional_weight": row["emotional_weight"],
                    "extractor": row["extractor"],
                    "mention_count": row["mention_count"],
                }
            )
        return out

    # -- stage A ----------------------------------------------------------
    def score_extraction(self, facts: list[dict]) -> dict:
        texts = [f["content"] for f in facts]
        joined_rows = "\n".join(texts)

        captured, missing = [], []
        for expected in self.exp["expected_facts"]:
            hit_row = next((t for t in texts if has_all(t, expected["must"])), None)
            entry = {"id": expected["id"], "must": expected["must"], "row": hit_row}
            (captured if hit_row else missing).append(entry)

        leaked = []
        for forbidden in self.exp.get("must_not_store", []):
            row = next((t for t in texts if has_all(t, forbidden["must"])), None)
            if row:
                leaked.append({"id": forbidden["id"], "row": row, "why": forbidden.get("why")})

        duplicates = []
        seen = set()
        for i, a in enumerate(facts):
            if i in seen:
                continue
            group = [b for j, b in enumerate(facts) if j != i and j not in seen and jaccard(a["content"], b["content"]) >= 0.8]
            if group:
                group_ids = [facts.index(b) for b in group]
                seen.update([i, *group_ids])
                duplicates.append(
                    {
                        "category": a["category"],
                        "members": [a["content"], *[b["content"] for b in group]],
                    }
                )

        ungrounded = [
            f["content"]
            for f in facts
            if grounding_ratio(f["content"], self.profile_vocab) < 0.5
        ]

        by_category: dict[str, int] = {}
        for f in facts:
            by_category[f["category"]] = by_category.get(f["category"], 0) + 1

        total = len(self.exp["expected_facts"])
        return {
            "stored_fact_count": len(facts),
            "expected_fact_count": total,
            "captured": len(captured),
            "coverage": round(len(captured) / total, 3) if total else 0.0,
            "missing": missing,
            "captured_detail": captured,
            "duplicate_groups": duplicates,
            "duplicate_row_count": sum(len(g["members"]) for g in duplicates),
            "ungrounded_rows": ungrounded,
            "leaked_forbidden": leaked,
            "by_category": by_category,
            "profile_chars": len(self.profile),
            "growth_messages": self.growth,
        }

    # -- stage B ----------------------------------------------------------
    async def run_probe(self, probe: dict) -> dict:
        from app.services.fact_store import FactStore
        from app.services.llm_service import LLMService
        from app.services.memory_layer import MemoryLayer
        from app.services.recent_turns import fetch_recent_turns

        memory = MemoryLayer()
        question = probe["question"]
        started = time.perf_counter()
        memories = await memory.retrieve_context(
            user_id=self.user_id,
            query=question,
            limit=5,
            strategy="hybrid",
            conversation_id=self.probe_conversation_id,
        )
        # retrieve_context leaves the query vector behind, so fact ranking is
        # semantic without a second embedding request (same order as chat.py).
        known_facts = FactStore().list_for_prompt(
            self.user_id, question, query_embedding=memory.last_query_embedding
        )
        recent = await fetch_recent_turns(self.probe_conversation_id)
        context_ms = (time.perf_counter() - started) * 1000
        llm = LLMService()
        context_text = llm._format_context(
            {
                "identity": {},
                "memories": memories,
                "known_facts": known_facts,
                "recent_turns": recent,
            }
        )

        requirements = []
        for group in probe.get("require", []):
            requirements.append(
                {
                    "group": group,
                    "hit": has_all(context_text, group),
                }
            )
        # Stale-value checks run against the FACT sections only: raw episodic
        # messages are kept non-lossy on purpose, so an old value can still
        # appear in "relevant past conversations" even after supersession.
        if isinstance(known_facts, dict):
            facts_text = "\n".join(
                str(item.get("content") or "")
                for key in ("instructions", "identity", "people", "current", "facts")
                for item in (known_facts.get(key) or [])
            )
        else:
            facts_text = "\n".join(str(item.get("content") or "") for item in (known_facts or []))
        def first_position(group: list[str]) -> int:
            """Line index of the first fact line containing every token in group."""
            for index, line in enumerate(facts_text.splitlines()):
                if has_all(line, group):
                    return index
            return -1

        require_positions = [first_position(g) for g in probe.get("require", [])]
        exclude_positions = [first_position(g) for g in probe.get("exclude", [])]
        newest_required = min([p for p in require_positions if p >= 0], default=-1)
        oldest_excluded = min([p for p in exclude_positions if p >= 0], default=-1)
        new_before_old = (
            None
            if newest_required < 0 or oldest_excluded < 0
            else newest_required < oldest_excluded
        )

        # Attribution: the fact about the person asked about must outrank a
        # similar fact about someone else.
        ranking = []
        for rule in probe.get("must_rank_before", []):
            first = first_position(rule["group"])
            other = first_position(rule["before"])
            ranking.append(
                {
                    "group": rule["group"],
                    "before": rule["before"],
                    "ok": None if first < 0 or other < 0 else first < other,
                }
            )

        excluded = []
        for group in probe.get("exclude", []):
            excluded.append(
                {
                    "group": group,
                    "present": has_all(facts_text, group),
                    "present_in_any_context": has_all(context_text, group),
                }
            )
        return {
            "id": probe["id"],
            "kind": probe.get("kind"),
            "question": question,
            "hit": (
                all(r["hit"] for r in requirements) and not any(e["present"] for e in excluded)
            ) if (requirements or excluded) else None,
            "ranking_ok": all(r["ok"] for r in ranking if r["ok"] is not None) if ranking else None,
            "requirements": requirements,
            "excluded": excluded,
            "new_before_old": new_before_old,
            "ranking": ranking,
            "excluded_present": [e["group"] for e in excluded if e["present"]],
            "excluded_present_any_context": [e["group"] for e in excluded if e["present_in_any_context"]],
            "context_chars": len(context_text),
            "context_ms": round(context_ms, 1),
            "facts_injected": {
                key: [f.get("content") for f in (known_facts.get(key) or [])]
                for key in ("instructions", "identity", "people", "current", "facts")
            } if isinstance(known_facts, dict) else [f.get("content") for f in known_facts],
            "memories_injected": [m.get("content", "")[:200] for m in memories],
            "memory_dupes": count_near_duplicates([str(m.get("content") or "") for m in memories]),
            "context_text": context_text,
        }

    # -- run --------------------------------------------------------------
    async def run(self) -> dict:
        self.bootstrap()

        # 1. the 2:45am test shape: one long profile message
        await self.ingest(self.profile)
        after_profile = self.stored_facts()

        # 1b. deletions: what the Memory page's remove button does
        for fragment in self.exp.get("delete_facts", []):
            self.delete_fact(fragment)

        # 1b. optional later session: corrections, updates, new mentions
        for message in self.exp.get("session", []):
            await self.ingest(message)

        # 1c. growth simulation: filler chatter, cycling through a fixed list
        for index in range(self.growth):
            await self.ingest(GROWTH_FILLER[index % len(GROWTH_FILLER)])

        # 1d. distinct synthetic facts, to test ranking at scale
        for index in range(self.growth_unique):
            await self.ingest(_unique_fact(index))

        # 2. the "Felt anxiety x8" shape: repeated emotional messages
        anxiety_lines = [
            "feeling anxious about the interview tomorrow",
            "honestly so anxious tonight about the interview",
            "I'm anxious again about the interview",
            "the interview is making me anxious",
            "anxious about the interview loop",
            "still anxious about the interview",
            "I feel anxious about the interview",
            "anxious about the interview, can't focus",
        ]
        for line in anxiety_lines:
            await self.ingest(line)
        after_anxiety = self.stored_facts()

        # Turns that belong to the probe conversation itself, so a follow-up
        # question arrives with the conversation it is a follow-up to.
        for turn in self.exp.get("probe_turns", []):
            await self.ingest_probe_turn(str(turn.get("content") or ""), str(turn.get("role") or "user"))

        probes = []
        for probe in self.exp["probes"]:
            probes.append(await self.run_probe(probe))

        extraction = self.score_extraction(after_profile)
        emotion_rows = [f["content"] for f in after_anxiety if f["category"] in ("stressor", "emotional_event")]
        extraction["emotion_rows_after_8_repeats"] = len(emotion_rows)
        # Near-duplicate clusters: the "Felt anxiety x8" failure is one emotion
        # stored as many near-identical rows, which exact-key dedupe cannot stop.
        clusters = 0
        remaining = list(emotion_rows)
        while remaining:
            head = remaining.pop(0)
            cluster = [head]
            keep = []
            for other in remaining:
                (cluster if jaccard(head, other) >= 0.5 else keep).append(other)
            remaining = keep
            if len(cluster) > 1:
                clusters += 1
        extraction["emotion_duplicate_clusters"] = clusters
        extraction["emotion_rows"] = emotion_rows[:20]
        extraction["stored_after_anxiety"] = len(after_anxiety)

        hits = [p["hit"] for p in probes if p["hit"] is not None]
        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "git_head": os.popen("git -C %s rev-parse --short HEAD" % BACKEND.parent).read().strip(),
            "profile_chars": len(self.profile),
            "growth_messages": self.growth,
            "stage_a_extraction": extraction,
            "stage_b_injection": {
                "probe_count": len(probes),
                "probe_hits": sum(1 for h in hits if h),
                "probe_score": round(sum(1 for h in hits if h) / len(hits), 3) if hits else 0.0,
                "mean_context_chars": round(sum(p["context_chars"] for p in probes) / len(probes)) if probes else 0,
                "memory_dupes": sum(int(p.get("memory_dupes") or 0) for p in probes),
                "probes": probes,
            },
        }


# --------------------------------------------------------------------------
# entry point
# --------------------------------------------------------------------------

SCENARIOS = [
    ("tuning", "expectations.json", []),
    ("holdout", "holdout_expectations.json", []),
    ("hinglish", "hinglish_expectations.json", []),
    ("attribution", "attribution_expectations.json", []),
    ("deletion", "deletion_expectations.json", []),
    # Deletion has to reach the message, not only the fact row. The plain
    # deletion scenario asks its question in different words, so it passed while
    # the source message was still being recalled; this one asks in nearly the
    # words of the message.
    ("deletion-source", "deletion_source_expectations.json", []),
    ("corrections", "correction_expectations.json", ["--supersession", "on"]),
    # Oblique questions and negative controls, at a size where the section
    # budgets actually bind.
    ("indirect", "indirect_expectations.json", ["--growth-unique", "200"]),
    # Guard, not a fix: negated facts were already reaching the prompt for
    # positively worded questions when this was written.
    ("negation", "negation_expectations.json", []),
    # Life drift with no correction cue: he moved, changed job, his sister
    # moved. Supersession is off, so the old value is still stored; the new
    # one has to be listed first.
    ("drift", "drift_expectations.json", []),
    # Guards, not fixes: these already pass. Assertions inside questions were
    # being stored correctly, and a follow-up question is answerable because
    # the conversation itself is in the prompt.
    ("appointments", "appointments_expectations.json", []),
    ("lifeevents", "lifeevents_expectations.json", []),
    ("instructions", "instructions_expectations.json", []),
    ("embedded", "embedded_expectations.json", []),
    ("followup", "followup_expectations.json", []),
    ("growth-200", "expectations.json", ["--growth-unique", "200"]),
    ("growth-500", "expectations.json", ["--growth-unique", "500"]),
]


def run_all() -> int:
    """Run every scenario and print one scoreboard."""
    import subprocess

    rows = []
    for name, expectations, extra in SCENARIOS:
        out = pathlib.Path(tempfile.gettempdir()) / f"miryn-harness-{name}.json"
        cmd = [
            sys.executable,
            str(HERE / "harness.py"),
            "--expectations", str(HERE / expectations),
            "--quiet",
            "--out", str(out),
            *extra,
        ]
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            rows.append((name, "ERROR", "-", "-", "-"))
            continue
        report = json.loads(out.read_text())
        a = report["stage_a_extraction"]
        b = report["stage_b_injection"]
        rows.append(
            (
                name,
                f"{a['captured']}/{a['expected_fact_count']}",
                f"{b['probe_hits']}/{b['probe_count']}",
                str(len(a["duplicate_groups"])),
                str(b.get("exclude_violations", 0)),
            )
        )
    print(f"{'scenario':<14}{'facts':<10}{'probes':<10}{'dupes':<8}{'stale'}")
    for name, facts, probes, dupes, stale in rows:
        print(f"{name:<14}{facts:<10}{probes:<10}{dupes:<8}{stale}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the Miryn memory harness")
    parser.add_argument("--out", default=None, help="write the JSON report here")
    parser.add_argument("--profile", default=None, help="override the profile text file")
    parser.add_argument("--expectations", default=str(HERE / "expectations.json"))
    parser.add_argument("--quiet", action="store_true", help="only print the summary")
    parser.add_argument(
        "--growth",
        type=int,
        default=0,
        help="ingest N filler messages after the profile to model a long-running chat",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="run every scenario in this directory and print one scoreboard",
    )
    parser.add_argument(
        "--fact-embeddings",
        action="store_true",
        help="enable MEMORY_FACT_EMBEDDINGS (one embedding per fact at write time)",
    )
    parser.add_argument(
        "--growth-unique",
        type=int,
        default=0,
        help="ingest N distinct synthetic facts to stress ranking at scale",
    )
    parser.add_argument(
        "--supersession",
        choices=("default", "on", "off"),
        default="default",
        help="override MEMORY_SUPERSESSION_ENABLED (durable: hides the replaced fact)",
    )
    parser.add_argument(
        "--ordering",
        choices=("default", "on", "off"),
        default="default",
        help="override MEMORY_CORRECTION_ORDERING_ENABLED (read path only)",
    )
    args = parser.parse_args()

    if args.all:
        return run_all()

    configure_env()
    sys.path.insert(0, str(BACKEND))

    server, uri = start_postgres()
    os.environ["DATABASE_URL"] = uri
    apply_migrations(uri)

    from app.config import settings

    settings.DATABASE_URL = uri
    install_local_embedder()

    expectations = json.loads(pathlib.Path(args.expectations).read_text())
    profile_path = pathlib.Path(args.profile) if args.profile else HERE / expectations.get("persona", "persona_synthetic.md")
    profile = profile_path.read_text().strip()

    from app.config import settings as _settings

    supersession = None
    if args.supersession != "default":
        supersession = args.supersession == "on"
        _settings.MEMORY_SUPERSESSION_ENABLED = supersession
    if args.fact_embeddings:
        _settings.MEMORY_FACT_EMBEDDINGS = True
    if args.ordering != "default":
        _settings.MEMORY_CORRECTION_ORDERING_ENABLED = args.ordering == "on"

    harness = Harness(
        expectations,
        profile,
        supersession=supersession,
        growth=args.growth,
        growth_unique=args.growth_unique,
    )
    report = asyncio.run(harness.run())
    report["profile_source"] = profile_path.name
    report["supersession"] = _settings.MEMORY_SUPERSESSION_ENABLED
    report["ordering"] = _settings.MEMORY_CORRECTION_ORDERING_ENABLED

    if not args.quiet:
        for probe in report["stage_b_injection"]["probes"]:
            mark = "PASS" if probe["hit"] else "FAIL"
            print(f"[{mark}] {probe['id']}: {probe['question']}")
            for req in probe["requirements"]:
                print(f"        {'ok ' if req['hit'] else 'MISS'} {req['group']}")
        print()
        for miss in report["stage_a_extraction"]["missing"]:
            print(f"[MISSING FACT] {miss['id']} ({', '.join(miss['must'])})")

    a = report["stage_a_extraction"]
    b = report["stage_b_injection"]
    print()
    print("=== summary ===")
    print(f"profile chars                 : {a['profile_chars']}")
    print(f"facts stored                  : {a['stored_fact_count']}")
    print(f"expected facts captured       : {a['captured']}/{a['expected_fact_count']} ({a['coverage']:.0%})")
    print(f"duplicate row groups          : {len(a['duplicate_groups'])} ({a['duplicate_row_count']} rows)")
    print(f"ungrounded (invented) rows    : {len(a['ungrounded_rows'])}")
    print(f"forbidden facts stored        : {len(a['leaked_forbidden'])}")
    print(f"emotion rows after 8 repeats  : {a['emotion_rows_after_8_repeats']}")
    print(f"probes answered from context  : {b['probe_hits']}/{b['probe_count']} ({b['probe_score']:.0%})")
    print(f"stale values in fact sections : {sum(len(p['excluded_present']) for p in b['probes'])}")
    print(f"stale values anywhere         : {sum(len(p['excluded_present_any_context']) for p in b['probes'])}")
    rank_checks = [p["ranking_ok"] for p in b["probes"] if p.get("ranking_ok") is not None]
    if rank_checks:
        print(f"right person ranked first     : {sum(1 for ok in rank_checks if ok)}/{len(rank_checks)}")
    order_checks = [p["new_before_old"] for p in b["probes"] if p.get("new_before_old") is not None]
    if order_checks:
        print(f"new value ranked before old   : {sum(1 for ok in order_checks if ok)}/{len(order_checks)}")
    print(f"restated memories in prompt   : {b.get('memory_dupes', 0)}")
    print(f"mean injected context chars   : {b['mean_context_chars']}")
    times = [p["context_ms"] for p in b["probes"] if p.get("context_ms")]
    if times:
        print(f"context assembly time         : mean {sum(times)/len(times):.0f} ms, max {max(times):.0f} ms")
    if args.growth:
        print(f"growth messages ingested      : {args.growth}")
    if args.growth_unique:
        print(f"distinct synthetic facts      : {args.growth_unique}")

    if args.out:
        pathlib.Path(args.out).write_text(json.dumps(report, indent=2))
        print(f"\nreport: {args.out}")

    server.cleanup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
