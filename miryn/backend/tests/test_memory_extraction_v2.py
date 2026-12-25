"""Regressions for the Dec 13 memory-quality round.

Context: a 3,800-character profile message produced 7 facts, none of the
user's products, none of their "how to be with me" rules, and duplicate
emotion rows. These tests pin the fixes so the behaviour cannot silently
regress.

Measured with evals/memory_harness: expected-fact coverage 12% -> 100% on the
tuning persona and 72% -> 100% on a holdout persona, probe-answerable context
0/9 -> 9/9 and 5/8 -> 8/8. See evals/memory_harness/DESIGN.md.
"""

import asyncio
import json
import uuid

import pytest
from sqlalchemy import text

from app.services.fact_store import is_near_duplicate
from app.services.importance import score_message_heuristic

PROFILE = """I'm Ravi Kumar, 31, based in Jaipur. I build small tools on the side.

What I'm building right now: Kettle is my main product, an AI note-taker that turns meeting recordings into decisions. Saltline is the design system I reuse.

Family: my mother Sunita is a school teacher in Kochi, my father Ramesh retired from the railways, and we have a beagle called Pippin who is 6.

Habits: I run Tue/Thu mornings, 5k, slowly. I quit caffeine in August.

How to be with me: don't open with "I understand". Ask one thing at a time, never three questions in a row. Keep replies under 120 words. No bullet points in chat.
"""


def _by_category(facts):
    out = {}
    for fact in facts:
        out.setdefault(fact.category, []).append(fact.text)
    return out


def test_long_profile_is_not_capped_at_three_facts():
    facts = score_message_heuristic(PROFILE)
    assert len(facts) > 3, [f.text for f in facts]


def test_profile_products_and_people_survive():
    texts = " ".join(f.text for f in score_message_heuristic(PROFILE)).lower()
    for needle in ("kettle", "saltline", "sunita", "ramesh", "pippin", "5k", "caffeine"):
        assert needle in texts, (needle, texts)


def test_instructions_are_their_own_category():
    facts = score_message_heuristic(PROFILE)
    instructions = _by_category(facts).get("instruction", [])
    joined = " ".join(instructions).lower()
    assert "i understand" in joined
    assert "one thing at a time" in joined
    assert "120 words" in joined
    assert all(f.importance >= 0.9 for f in facts if f.category == "instruction")


def test_products_are_project_facts():
    facts = score_message_heuristic(PROFILE)
    projects = " ".join(_by_category(facts).get("project", [])).lower()
    assert "kettle" in projects


def test_hypothetical_and_questions_are_not_facts():
    for message in (
        "If I moved to Bangalore next year would that be a mistake?",
        "Should I rewrite the onboarding?",
        "do you think I should quit?",
    ):
        assert score_message_heuristic(message) == [], message


def test_embedded_assertion_inside_question_is_kept():
    facts = score_message_heuristic(
        "Given that my dog Biscuit is allergic to chicken, what food should I buy?"
    )
    assert any("allergic to chicken" in f.text.lower() for f in facts)


def test_emotion_duplicates_are_near_duplicates():
    assert is_near_duplicate(
        "Feels anxious about the interview",
        "Feels anxious again about the interview tonight",
    )
    assert not is_near_duplicate(
        "Feels anxious about the interview",
        "Feels anxious about the exam",
    )
    assert not is_near_duplicate("Quit caffeine in August", "Quit sugar in July")


def test_llm_extractor_keeps_more_than_three_facts(monkeypatch):
    """The background LLM pass replaces heuristic rows; it must not shrink them to 3."""
    from app.services import importance as importance_module

    payload = {
        "facts": [
            {"fact": f"Fact number {i}", "category": "preference", "importance": 0.5}
            for i in range(1, 8)
        ]
    }

    class StubLLM:
        provider = "openai"
        client = object()

        async def generate(self, prompt, max_tokens=0):
            return json.dumps(payload)

        def parse_json_response(self, response):
            return json.loads(response)

    monkeypatch.setattr(importance_module.settings, "IMPORTANCE_USE_LLM", True)
    monkeypatch.setattr(importance_module.settings, "OPENAI_API_KEY", "sk-test-not-real")
    facts = asyncio.run(importance_module.score_message_llm(StubLLM(), PROFILE))
    assert len(facts) == 7


# --- database-backed: sectioned prompt assembly --------------------------------

pgserver = pytest.importorskip("pgserver")

from cryptography.fernet import Fernet  # noqa: E402

from app.config import settings  # noqa: E402
from app.core import database  # noqa: E402
from app.services.fact_store import FactStore  # noqa: E402
from app.services.importance import ScoredFact  # noqa: E402

USER = str(uuid.uuid4())
MIGRATIONS = [
    "migrations/011_memory_facts.sql",
    "migrations/013_fact_supersession.sql",
    "migrations/015_fact_corrects_marker.sql",
]


@pytest.fixture(scope="module")
def pg(tmp_path_factory):
    server = pgserver.get_server(tmp_path_factory.mktemp("pg-memory-v2"))
    yield server
    server.cleanup()


@pytest.fixture()
def store(pg, monkeypatch):
    monkeypatch.setattr(settings, "DATABASE_URL", pg.get_uri())
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(settings, "MEMORY_CORRECTION_ORDERING_ENABLED", False)
    database._db = database.Database()
    with database._db.engine.begin() as conn:
        conn.execute(text("CREATE TABLE IF NOT EXISTS users (id UUID PRIMARY KEY);"))
        conn.execute(text("INSERT INTO users (id) VALUES (:id)"), {"id": USER})
        for migration in MIGRATIONS:
            for statement in open(migration).read().split(";"):
                if statement.strip():
                    conn.execute(text(statement))
    yield FactStore()
    with database._db.engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS memory_fact_supersessions, memory_facts, users CASCADE"))
    database._db.engine = None
    database._db.SessionLocal = None


def _fact(text_value, category, importance=0.8):
    return ScoredFact(text_value, category, importance, 0.0, "heuristic")


def test_prompt_sections_reserve_room_for_rules(store):
    store.upsert_facts(
        USER,
        [
            _fact("Don't open with I understand", "instruction", 0.95),
            _fact("Keep replies under 120 words", "instruction", 0.95),
            _fact("Ravi Kumar, 31, based in Jaipur", "identity", 0.9),
            _fact("Kettle is their main product", "project", 0.85),
        ],
    )
    # Fill the ranked section with higher-importance facts that are irrelevant
    # to the question: they must not push the rules out.
    store.upsert_facts(
        USER,
        [_fact(f"Unrelated high importance fact {i}", "life_event", 0.9) for i in range(12)],
    )

    sections = store.list_for_prompt(USER, "how should you talk to me?")
    assert any("120 words" in f["content"] for f in sections["instructions"])
    assert sections["identity"]
    assert any("Kettle" in f["content"] for f in sections["current"])
    assert len(sections["facts"]) <= 12


def test_repeated_emotion_mentions_merge_into_one_row(store):
    for line in (
        "Feels anxious about the interview",
        "Feels anxious again about the interview",
        "Feels anxious about the interview tonight",
        "Feels anxious about the interview, can't focus",
    ):
        store.upsert_facts(USER, [_fact(line, "stressor", 0.7)])

    rows = [f for f in store._list(USER, 50) if f["category"] == "stressor"]
    assert len(rows) == 1, [r["content"] for r in rows]
    assert rows[0]["importance_score"] > 0.7


def test_preferences_are_stored(store):
    store.upsert_facts(USER, [_fact("Reads fiction before bed", "preference", 0.55)])
    rows = store._list(USER, 50)
    assert any(f["category"] == "preference" for f in rows)


# --- corrections ---------------------------------------------------------------

from app.services.fact_store import heuristic_correction  # noqa: E402


def test_correction_cue_is_narrow():
    assert score_message_heuristic("actually my interview moved to 11 January")[0].correction_cue
    assert score_message_heuristic("correction: I'm saving 2 lakh by June")[0].correction_cue
    # Agreeing "actually" is not a correction.
    assert not score_message_heuristic("actually I love the new laptop")[0].correction_cue


def test_correction_drops_the_negated_old_value():
    facts = score_message_heuristic("correction: I'm saving 2 lakh by June, not 1.5 lakh")
    assert facts and "1.5" not in facts[0].text
    assert "2 lakh" in facts[0].text


def test_heuristic_correction_needs_exactly_one_candidate():
    active = [
        {"id": "1", "content": "Has a final interview at a payments company on 14 December",
         "category": "life_event", "extractor": "heuristic"},
        {"id": "2", "content": "Their rent went up to 24,000 in September",
         "category": "finance", "extractor": "heuristic"},
    ]
    found = heuristic_correction(
        "Actually my final interview at the payments company moved to 11 January",
        "life_event",
        active,
    )
    assert found is not None
    marker, row = found
    assert row["id"] == "1"
    assert "december" in marker["old_value"] and "january" in marker["new_value"]
    # Two equally plausible candidates means no correction is inferred.
    assert heuristic_correction(
        "Actually my interview moved to 11 January",
        "life_event",
        active + [{**active[0], "id": "3"}],
    ) is None


def test_supersession_hides_the_replaced_fact_and_keeps_history(store, monkeypatch):
    monkeypatch.setattr(settings, "MEMORY_SUPERSESSION_ENABLED", True)
    store.upsert_facts(
        USER,
        [_fact("Has a final interview at a payments company on 14 December", "life_event", 0.85)],
    )
    corrected = score_message_heuristic(
        "actually my final interview at the payments company moved to 11 January"
    )
    store.upsert_facts(USER, corrected)

    active = store._list(USER, 50)
    texts = " ".join(f["content"] for f in active)
    assert "11 January" in texts
    assert "14 December" not in texts, texts

    # The old row still exists for audit and can be restored.
    with database.get_sql_session() as session:
        rows = session.execute(
            text("SELECT id, status FROM memory_facts WHERE user_id = :u"), {"u": USER}
        ).mappings().all()
        audit = session.execute(
            text("SELECT count(*) AS n FROM memory_fact_supersessions WHERE user_id = :u"),
            {"u": USER},
        ).mappings().first()
    assert any(r["status"] == "superseded" for r in rows)
    assert audit["n"] >= 1


# --- Hinglish ------------------------------------------------------------------

HINGLISH = (
    "mera naam Rahul Deshmukh hai, 28 saal ka hoon, Pune mein rehta hoon. "
    "main ek startup chalata hoon jiska naam Kettle hai. "
    "meri behen Nandita Bangalore mein rehti hai. "
    "mujhse Hindi mein baat karo, English mein nahi."
)


def test_hinglish_profile_is_stored():
    texts = " ".join(f.text.lower() for f in score_message_heuristic(HINGLISH))
    for needle in ("rahul", "kettle", "nandita", "hindi"):
        assert needle in texts, (needle, texts)


def test_hinglish_facts_keep_the_users_words():
    facts = score_message_heuristic("meri behen Nandita Bangalore mein rehti hai")
    assert facts
    assert "behen" in facts[0].text.lower(), facts[0].text


def test_hinglish_rule_is_an_instruction():
    facts = score_message_heuristic("mujhse Hindi mein baat karo, English mein nahi")
    assert any(f.category == "instruction" for f in facts), [f.category for f in facts]


def test_english_main_is_not_a_first_person_marker():
    # "main" is English here; storing this headline as a life event was a real
    # regression when Hinglish pronouns were added.
    assert score_message_heuristic("The main exam results are out on the portal") == []


# --- deletion ------------------------------------------------------------------

def test_a_deleted_fact_is_not_resurrected(store):
    store.upsert_facts(USER, [_fact("Their dog Pippin is 6", "relationship", 0.9)])
    rows = [f for f in store._list(USER, 50) if "Pippin" in f["content"]]
    assert rows
    assert store.soft_delete(USER, rows[0]["id"])

    # The same statement arriving again must not bring it back.
    store.upsert_facts(USER, [_fact("Their dog Pippin is 6", "relationship", 0.9)])
    assert not [f for f in store._list(USER, 50) if "Pippin" in f["content"]]

    # A manual add is the user asking for it back, so that still works.
    store.create_manual(USER, "Their dog Pippin is 6")
    assert [f for f in store._list(USER, 50) if "Pippin" in f["content"]]


# --- Dec 25: everyday facts, and the relevance gate ------------------------
#
# A profile written the way people write it lost the diet, a food dislike, a
# supplement routine, a deadline and a car, because the rules only knew
# "I'm vegetarian" and "I hate". The indirect scenario in the harness measures
# the whole path (9/14 facts and 1/8 probes before, 14/14 and 8/8 after).

EVERYDAY = (
    "I've been vegetarian since I was 15, and I can't stand mushrooms. "
    "I take magnesium before bed. "
    "I have to present the redesign to the hospital board on the 14th. "
    "I drive a 2019 Swift and the brakes squeal."
)


def test_everyday_facts_are_stored():
    facts = score_message_heuristic(EVERYDAY)
    joined = " ".join(f.text.lower() for f in facts)
    assert "vegetarian" in joined
    assert "mushroom" in joined
    assert "magnesium" in joined
    assert "board" in joined
    assert "swift" in joined


def test_car_is_a_ranked_fact_not_always_on_identity():
    facts = score_message_heuristic("I drive a 2019 Swift and the brakes squeal")
    assert facts, "the car must be stored"
    assert all(f.category != "identity" for f in facts), (
        "a car is not an always-on identity line"
    )


def test_general_question_is_not_about_the_user():
    from app.services.fact_store import _PERSONAL_QUERY

    for question in (
        "what should I cook tonight?",
        "what medication am I on?",
        "my brakes are squealing",
        "do you remember my sister?",
    ):
        assert _PERSONAL_QUERY.search(question.lower()), question
    for question in (
        "what's the capital of australia?",
        "how do I reverse a string in python?",
        "what is the boiling point of water?",
    ):
        assert not _PERSONAL_QUERY.search(question.lower()), question


def test_question_words_do_not_look_like_fact_words():
    from app.services.fact_store import _correction_tokens

    # "what's" used to prefix-match "what" inside a stored fact and made a
    # general question look like it was about the user.
    assert "what" not in _correction_tokens("what's the capital of australia?")
    assert _correction_tokens("what's the capital of australia?") == ["capital", "australia"]


def test_restated_memories_take_one_prompt_slot():
    from app.services.memory_layer import distinct_memories

    variants = [
        {"id": "1", "content": "feeling anxious about the interview tomorrow"},
        {"id": "2", "content": "honestly so anxious tonight about the interview"},
        {"id": "3", "content": "I'm anxious again about the interview"},
        {"id": "4", "content": "the interview is making me anxious"},
        {"id": "5", "content": "anxious about the interview, can't focus"},
        {"id": "6", "content": "my mother wants me to visit for Diwali"},
        {"id": "7", "content": "I planted two curry leaf plants on the balcony"},
        {"id": "8", "content": "my landlord raised the rent to 26,000 from January"},
        {"id": "9", "content": "I started swimming on Saturday mornings at the club"},
    ]
    kept = distinct_memories(variants, 5)
    contents = [m["content"] for m in kept]
    assert len(kept) == 5
    anxious = [c for c in contents if "anxious" in c or "interview" in c]
    assert len(anxious) == 1, contents
    assert "my mother wants me to visit for Diwali" in contents


def test_distinct_events_sharing_a_subject_are_both_kept():
    from app.services.memory_layer import distinct_memories

    items = [
        {"id": "1", "content": "my sister visited in March for a week"},
        {"id": "2", "content": "my sister visited in April for a wedding"},
    ]
    assert len(distinct_memories(items, 5)) == 2


# --- Dec 25: life drift, and the shapes people use to say it --------------

def test_job_change_shapes_are_stored():
    for message in (
        "I switched jobs, I'm at Zephyr now doing the same analyst work",
        "I joined Zephyr in June",
    ):
        facts = score_message_heuristic(message)
        assert any("zephyr" in f.text.lower() for f in facts), message


def test_newer_statement_about_the_same_person_is_listed_first():
    from app.services.fact_store import _newest_first_within_subject

    rows = [
        {
            "content": "Their sister Kavya lives in Bangalore and works in a hospital there",
            "last_seen_at": "2026-12-20T10:00:00+00:00",
        },
        {
            "content": "Their sister Kavya moved to Chennai in June for work",
            "last_seen_at": "2026-12-24T10:00:00+00:00",
        },
    ]
    ordered = _newest_first_within_subject(rows)
    assert "chennai" in ordered[0]["content"].lower()


def test_ordering_does_not_drop_the_older_statement():
    from app.services.fact_store import _newest_first_within_subject

    rows = [
        {"content": "Their sister Kavya lives in Bangalore", "last_seen_at": "2026-12-20T10:00:00+00:00"},
        {"content": "Their sister Kavya moved to Chennai", "last_seen_at": "2026-12-24T10:00:00+00:00"},
    ]
    assert len(_newest_first_within_subject(rows)) == 2


def test_course_or_qualification_is_stored():
    facts = score_message_heuristic("I'm also finishing a course in music production on the weekends")
    assert any("music production" in f.text.lower() for f in facts)


def test_appointments_are_stored():
    for message in (
        "I have a dentist appointment on Tuesday",
        "my visa interview is on the 14th at 9am",
        "I have a physio appointment every Friday",
        "I'm meeting the landlord on Saturday",
    ):
        facts = score_message_heuristic(message)
        assert facts, message


def test_short_statements_of_big_facts_are_stored():
    for message in ("I am divorced", "I am coeliac", "I am engaged"):
        facts = score_message_heuristic(message)
        assert facts, message


def test_chatter_stays_out():
    for message in ("I am tired", "I am sad", "ok", "thanks", "I am hungry"):
        assert score_message_heuristic(message) == [], message


def test_dietary_constraint_phrased_as_inability_is_stored():
    for message in ("I cannot eat gluten", "I can't have dairy"):
        facts = score_message_heuristic(message)
        assert facts, message


def test_family_composition_is_stored():
    facts = score_message_heuristic("I have two brothers, one older one younger")
    assert facts and "brothers" in facts[0].text.lower()


def test_rules_stated_as_orders_are_stored():
    for message in (
        "do not use bullet points with me",
        "write in lowercase",
        "be blunt with me, no sugar coating",
        "ask before giving advice",
        "do not bring up my ex",
        "stop asking me so many questions",
    ):
        facts = score_message_heuristic(message)
        assert facts and facts[0].category == "instruction", message


def test_orders_that_are_not_rules_are_not_stored():
    for message in ("do not worry about it", "stop the car", "never mind", "do not bother, I figured it out"):
        assert score_message_heuristic(message) == [], message


# --- Dec 25: deletion has to reach the message, not only the fact row ------
#
# Removing a memory marked the fact deleted, but the raw message that produced
# it stayed in episodic memory and came back the moment a question matched its
# words. Measured in the harness with deletion-source: the profile message was
# recalled into all three probes before (2 stale values anywhere) and into none
# after (0), with the sister fact still answerable from the facts section.

class _DummyCache:
    def get(self, key):
        return None

    def setex(self, *args, **kwargs):
        return None

    def sadd(self, *args, **kwargs):
        return None

    def expire(self, *args, **kwargs):
        return None

    def smembers(self, key):
        return set()

    def delete(self, *args):
        return 0


def _memory(memory_id, content):
    return {
        "id": memory_id,
        "content": content,
        "memory_tier": "core",
        "similarity": 0.9,
        "importance_score": 0.9,
        "created_at": "2026-12-25T00:00:00+00:00",
    }


def test_a_deleted_fact_keeps_its_source_message_out_of_recall(store, monkeypatch):
    from app.services.memory_layer import MemoryLayer

    message_id = str(uuid.uuid4())
    store.upsert_facts(USER, [_fact("Their dog Pippin is 6", "relationship", 0.9)], message_id)
    rows = [f for f in store._list(USER, 50) if "Pippin" in f["content"]]
    assert rows

    layer = MemoryLayer()
    layer.cache = _DummyCache()
    layer.embedder = type(
        "StubEmbedder", (), {"embed_with_source": staticmethod(lambda query: ([0.1] * 4, "test"))}
    )()
    kept = _memory(str(uuid.uuid4()), "works as a nurse")
    doomed = _memory(message_id, "Their dog Pippin is 6")
    monkeypatch.setattr(layer, "_transient_search", lambda *a, **k: [])
    monkeypatch.setattr(layer, "_semantic_search", lambda *a, **k: [kept, doomed])
    monkeypatch.setattr(layer, "_temporal_search", lambda *a, **k: [kept, doomed])
    monkeypatch.setattr(layer, "_importance_search", lambda *a, **k: [])

    before = asyncio.run(layer.retrieve_context(USER, "how old is my dog", limit=5))
    assert message_id in {m["id"] for m in before}

    assert store.soft_delete(USER, rows[0]["id"])

    after = asyncio.run(layer.retrieve_context(USER, "how old is my dog", limit=5))
    assert message_id not in {m["id"] for m in after}
    assert kept["id"] in {m["id"] for m in after}


def test_deleting_a_fact_purges_the_cached_context(store, monkeypatch):
    from app.services import memory_layer

    purged = []
    monkeypatch.setattr(
        memory_layer.MemoryLayer,
        "invalidate_user_cache",
        lambda self, user_id: purged.append(user_id),
    )
    store.upsert_facts(USER, [_fact("Their dog Pippin is 6", "relationship", 0.9)])
    rows = [f for f in store._list(USER, 50) if "Pippin" in f["content"]]
    assert rows

    assert store.soft_delete(USER, rows[0]["id"])
    assert purged == [USER], "a delete must drop contexts cached before it"
