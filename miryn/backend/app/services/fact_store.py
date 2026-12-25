"""Encrypted SQL storage for durable life facts."""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text

from app.config import settings
from app.core.database import get_db, get_sql_session, has_sql
from app.core.encryption import decrypt_text, encrypt_text, encryption_available
from app.services.importance import ScoredFact, clean_fact_text, fact_key

logger = logging.getLogger(__name__)
_missing_encryption_logged = False


_CORRECTION_STOPWORDS = {
    "the", "a", "an", "of", "to", "at", "on", "in", "for", "my", "their",
    "is", "am", "are", "was", "were", "i", "im",
    # Question words and contractions. "What's the capital of Australia"
    # matched the word "what" inside a stored fact and looked like a lexical
    # hit, which let a general question pass the relevance gate. Apostrophes
    # are stripped before this check, so the keys are the stripped forms.
    "what", "whats", "when", "whens", "where", "wheres", "which", "who", "whos",
    "why", "whys", "how", "hows", "that", "thats", "there", "theres", "this",
    "these", "those", "it", "its", "do", "does", "did", "dont", "doesnt",
    "didnt", "cant", "wont", "isnt", "arent", "wasnt", "werent", "havent",
    "hasnt", "hadnt", "ive", "id", "ill", "you", "youre", "youve", "your",
    "they", "them", "theyre", "weve", "he", "she", "his", "her", "him",
    "would", "could", "should", "will", "just", "about", "any", "some",
}


def _correction_tokens(value: str) -> list[str]:
    # Digits are kept even when short: "2" vs "1.5" is exactly the kind of
    # value change a correction is about.
    # Apostrophes are removed rather than kept: "what's" and "what" must not
    # look like a stem match to each other.
    cleaned = re.sub(r"['\u2019]", "", value.lower())
    return [
        token
        for token in re.findall(r"[a-z0-9]+", cleaned)
        if token not in _CORRECTION_STOPWORDS and (len(token) >= 2 or token.isdigit())
    ]


def _tokens_match(needles: list[str], haystack: list[str]) -> bool:
    def _one(needle: str, hay: str) -> bool:
        if hay == needle:
            return True
        # Morphological tolerance only (hate/hates, coriander/coriander's):
        # prefix match where the shared stem is at least 4 characters, so
        # short words cannot collide (entity "Goa" must not match "goal").
        shorter, longer = (needle, hay) if len(needle) <= len(hay) else (hay, needle)
        return len(shorter) >= 4 and longer.startswith(shorter)

    return all(any(_one(needle, hay) for hay in haystack) for needle in needles)


def select_supersede_candidate(
    candidates: list[dict[str, Any]],
    new_fact: dict[str, Any],
    corrects: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Pick the single fact an explicit correction supersedes, or None.

    Fail-closed: any missing field, identical old/new value, missing polarity
    flip on a preference correction, zero or multiple eligible candidates all
    return None, leaving every existing fact active and visible. Manual
    memories are never eligible targets.
    """
    if not isinstance(corrects, dict):
        return None
    entity = str(corrects.get("entity") or "").strip()
    attribute = str(corrects.get("attribute") or "").strip()
    old_value = str(corrects.get("old_value") or "").strip()
    new_value = str(corrects.get("new_value") or "").strip()
    if not (entity and attribute and old_value and new_value):
        return None
    if old_value.lower() == new_value.lower():
        return None
    category = new_fact.get("category")
    if category == "preference":
        # A stance correction is only meaningful with a polarity flip; without
        # both polarities there is no evidence the stance actually changed.
        polarity_old = str(corrects.get("polarity_old") or "").strip().lower()
        polarity_new = str(corrects.get("polarity_new") or "").strip().lower()
        if not (polarity_old and polarity_new) or polarity_old == polarity_new:
            return None
    entity_tokens = _correction_tokens(entity)
    value_tokens = _correction_tokens(old_value)
    if not entity_tokens or not value_tokens:
        return None
    new_created = new_fact.get("created_at")
    eligible: list[dict[str, Any]] = []
    for row in candidates:
        if row.get("extractor") == "manual":
            continue
        if row.get("category") != category:
            continue
        created = row.get("created_at")
        if new_created is not None and created is not None and not (created < new_created):
            continue
        text_tokens = _correction_tokens(str(row.get("text") or ""))
        if not text_tokens:
            continue
        if not _tokens_match(entity_tokens, text_tokens):
            continue
        if not _tokens_match(value_tokens, text_tokens):
            continue
        eligible.append(row)
    if len(eligible) != 1:
        return None
    return eligible[0]


def _enforce_correction_order(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order a validated explicit correction ahead of the fact it corrects.

    Read-path only: reuses select_supersede_candidate's fail-closed evidence
    bar. The marker comes solely from the LLM extractor (the heuristic scorer
    never emits one) and must carry entity, attribute, old_value and
    new_value, with old != new and a polarity flip for preferences, and match
    exactly one older active non-manual candidate; otherwise ordering is left
    unchanged. No stored importance, status, or supersession row is touched:
    durable supersession stays exclusively behind MEMORY_SUPERSESSION_ENABLED.

    Callers fetch every marker-bearing active fact before enforcing, so a
    correction outside the importance page still constrains ordering; the
    page limit applies afterwards.
    """
    if not any(isinstance(row.get("corrects"), dict) for row in rows):
        return rows
    candidates = [
        {
            "id": row.get("id"),
            "text": row.get("content"),
            "category": row.get("category"),
            "extractor": row.get("extractor"),
            "created_at": row.get("created_at"),
        }
        for row in rows
    ]
    # Collect every validated constraint first: correcting fact before the
    # fact it corrects. A correction is always newer than its target (the
    # candidate age check), so the constraint graph is acyclic.
    constraints: list[tuple[Any, Any]] = []
    for row in rows:
        marker = row.get("corrects")
        if not isinstance(marker, dict):
            continue
        pool = [candidate for candidate in candidates if candidate["id"] != row.get("id")]
        chosen = select_supersede_candidate(
            pool,
            {"text": row.get("content"), "category": row.get("category"), "created_at": row.get("created_at")},
            marker,
        )
        if chosen is not None:
            constraints.append((row.get("id"), chosen["id"]))
    ordered = list(rows)
    # Fixpoint pass: move each violated correcting fact ahead of its target.
    # Acyclic constraints guarantee convergence; the pass cap only guards
    # against inconsistent input, leaving a best-effort order rather than
    # looping or dropping rows.
    for _ in range(len(ordered) + 1):
        positions = {row.get("id"): i for i, row in enumerate(ordered)}
        moved = False
        for new_id, old_id in constraints:
            if positions[new_id] > positions[old_id]:
                ordered.insert(positions[old_id], ordered.pop(positions[new_id]))
                positions = {row.get("id"): i for i, row in enumerate(ordered)}
                moved = True
        if not moved:
            break
    return ordered


_INTERNAL_FACT_KEYS = ("category", "extractor", "corrects")


def _public_fact(row: dict[str, Any], include_markers: bool = False) -> dict[str, Any]:
    hidden = _INTERNAL_FACT_KEYS[:-1] if include_markers else _INTERNAL_FACT_KEYS
    return {key: value for key, value in row.items() if key not in hidden}


def bumped_importance(old: float, new: float) -> float:
    base = max(old, new)
    if base >= 1.0:
        return base
    return min(0.99, base + (1.0 - base) * 0.15)



# Intensity and filler words that do not change what a fact is about. Used
# only for near-duplicate detection, never for storage.
_MERGE_NOISE = {
    "again", "still", "really", "very", "so", "honestly", "tonight", "today",
    "now", "too", "much", "just", "kinda", "abit", "about", "the", "a", "an",
    "and", "is", "are", "was", "were", "i", "im", "my", "me", "of", "to", "in",
    "on", "at", "for", "it", "its", "that", "this", "feel", "feels", "feeling",
}


def _merge_tokens(value: str) -> set[str]:
    return {
        token for token in re.findall(r"[a-z0-9']+", value.lower())
        if token not in _MERGE_NOISE and len(token) >= 3
    }


def heuristic_correction(
    new_text: str,
    category: str,
    active: list[dict[str, Any]],
) -> tuple[dict[str, str], dict[str, Any]] | None:
    """Find the one older fact an explicit correction replaces.

    Fail-closed, like select_supersede_candidate: exactly one older active
    non-manual fact in the same category, sharing at least two content tokens
    with the new statement, with at least one token only in the old text (the
    old value) and one only in the new text (the new value). Zero or several
    candidates means no correction is inferred.

    Returns (marker, row) so the caller can store the marker and, when
    supersession is enabled, hide the older row without deleting it.
    """
    new_tokens = set(_correction_tokens(new_text))
    if len(new_tokens) < 2:
        return None
    candidates = []
    for row in active:
        if row.get("extractor") == "manual" or row.get("category") != category:
            continue
        old_tokens = set(_correction_tokens(str(row.get("content") or "")))
        shared = new_tokens & old_tokens
        only_old = old_tokens - new_tokens
        only_new = new_tokens - old_tokens
        if len(shared) < 2 or not only_old or not only_new:
            continue
        candidates.append((row, shared, only_old, only_new))
    if len(candidates) != 1:
        return None
    row, shared, only_old, only_new = candidates[0]
    marker = {
        "entity": " ".join(sorted(shared)),
        "attribute": "value",
        "old_value": " ".join(sorted(only_old)),
        "new_value": " ".join(sorted(only_new)),
        "source": "heuristic_cue",
    }
    return marker, row


def _distinctive_tokens(text: str) -> set[str]:
    """Capitalised words and numbers: the names, places and values in a fact."""
    found = set()
    for position, raw in enumerate(str(text).replace("'", "").split()):
        token = "".join(ch for ch in raw if ch.isalnum())
        if not token or len(token) < 3:
            continue
        if (token[0].isupper() and position > 0) or any(ch.isdigit() for ch in token):
            found.add(token.lower())
    return found


def _newest_first_within_subject(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Two statements about the same named person or thing: newest first.

    "Their sister Kavya lives in Bangalore" and "Their sister Kavya moved to
    Chennai" both match a question about the sister, and the older one can win
    on words alone because the question says "live". The user updated the
    fact, so the update belongs first. Ordering only: supersession, which
    hides the older row, is a separate switch.
    """
    ordered: list[dict[str, Any]] = []
    for row in rows:
        subject = _distinctive_tokens(row.get("content") or "")
        if subject:
            insert_at = None
            for index, kept in enumerate(ordered):
                if subject & _distinctive_tokens(kept.get("content") or "") and _row_time(row) > _row_time(kept):
                    insert_at = index
                    break
            if insert_at is not None:
                ordered.insert(insert_at, row)
                continue
        ordered.append(row)
    return ordered


def _row_time(row: dict[str, Any]) -> float:
    """Sortable timestamp for a fact row, newest last. 0.0 when unknown."""
    for key in ("last_seen_at", "created_at", "updated_at"):
        value = row.get(key)
        if value is None:
            continue
        if isinstance(value, datetime):
            moment = value
        else:
            try:
                moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            except ValueError:
                continue
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.timestamp()
    return 0.0


def is_near_duplicate(a: str, b: str) -> bool:
    """True when two facts say the same thing with different filler.

    "Feels anxious about the interview" and "Feels anxious again about the
    interview tonight" are one memory with two mentions, not two memories.
    Containment is required (one set inside the other), so a differing
    subject or object ("interview" vs "exam") stays separate.
    """
    ta, tb = _merge_tokens(a), _merge_tokens(b)
    if len(ta) < 2 or len(tb) < 2:
        return False
    if ta == tb:
        return True
    smaller, larger = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    return smaller.issubset(larger) and len(smaller) / len(larger) >= 0.5


# Does the message point at the user's own life? "What should I cook", "my
# brakes squeal", "I can't sleep" do. "What's the capital of Australia" does
# not, and neither does "how do I reverse a string in python" even though it
# contains an "I": the pronoun is the subject of a general question, not a
# reference to their life. Used to keep the ranked extras out of a prompt
# where nothing in the message asked for them.
_PERSONAL_QUERY = re.compile(
    r"\b(?:i'm|im|i've|i'd|i'll|me|my|mine|myself|we|us|our|ours|remember me|"
    r"do you remember|you know me|am i|should i|do i have|did i|have i|will i)\b",
    re.IGNORECASE,
)
# Close family and pets, by content rather than importance: repeated mentions
# inflate importance until acquaintances look like family.
_CLOSE_PERSON = re.compile(
    r"\b(?:mother|mom|mum|father|dad|sister|brother|wife|husband|partner|girlfriend|"
    r"boyfriend|fiance|fiancee|fiancé|son|daughter|kid|child|dog|cat|pet|beagle|puppy|kitten)\b",
    re.IGNORECASE,
)


class FactStore:
    def _unsupported(self) -> None:
        logger.warning("memory_facts: supabase backend not supported")

    def upsert_facts(self, user_id: str, facts: list[ScoredFact], source_message_id: str | None = None) -> None:
        candidates = [
            fact for fact in facts
            if fact.category != "chitchat"
            and fact.importance >= settings.IMPORTANCE_STORE_MIN
        ]
        if not candidates:
            return
        encrypted = [(fact, encrypt_text(fact.text)) for fact in candidates]
        saved = [(fact, cipher) for fact, cipher in encrypted if cipher]
        skipped = len(encrypted) - len(saved)
        if skipped:
            logger.error("skipping %d facts: encryption unavailable", skipped)
        if not saved:
            return
        if not has_sql():
            self._unsupported()
            return
        with get_sql_session() as session:
            # Mem0's update phase, at the granularity we can afford without a
            # second model call: compare each candidate with the active facts
            # it nearly duplicates and count a mention instead of appending.
            active_rows = session.execute(
                text(
                    """
                    SELECT id, fact, category, importance, mention_count
                    FROM memory_facts
                    WHERE user_id = :user_id AND status = 'active'
                    ORDER BY created_at DESC
                    LIMIT 500
                    """
                ),
                {"user_id": user_id},
            ).mappings().all()
            # Fact keys the user deleted from the Memory page. Re-extracting
            # the same thing later must not resurrect it; a manual add still
            # can, because that is the user asking for it back.
            deleted_keys = {
                str(row["fact_key"])
                for row in session.execute(
                    text(
                        """
                        SELECT fact_key FROM memory_facts
                        WHERE user_id = :user_id AND status = 'deleted'
                        """
                    ),
                    {"user_id": user_id},
                ).mappings().all()
            }
            active: list[dict[str, Any]] = []
            for row in active_rows:
                try:
                    content = decrypt_text(row["fact"]) or ""
                except Exception:
                    content = ""
                active.append(
                    {
                        "id": str(row["id"]),
                        "content": content,
                        "category": row["category"],
                        "importance": row["importance"],
                        "mention_count": row["mention_count"],
                    }
                )

            for fact, encrypted_fact in saved:
                correction = None
                if getattr(fact, "correction_cue", False) and not fact.corrects:
                    correction = heuristic_correction(fact.text, fact.category, active)
                    if correction is not None and not encryption_available():
                        correction = None
                        logger.error("correction marker dropped: encryption unavailable")

                merged = next(
                    (
                        row
                        for row in active
                        if row["category"] == fact.category
                        and is_near_duplicate(row["content"], fact.text)
                    ),
                    None,
                )
                if fact.extractor != "manual" and fact_key(fact.text) in deleted_keys:
                    logger.info("skipping re-created fact the user deleted")
                    continue

                # A correction is a new statement about the same thing, not a
                # repeat of it: it must not be merged into the row it replaces.
                if merged is not None and correction is None:
                    merged["mention_count"] = int(merged["mention_count"]) + 1
                    merged["importance"] = bumped_importance(merged["importance"], fact.importance)
                    session.execute(
                        text(
                            """
                            UPDATE memory_facts
                            SET mention_count = :mention_count,
                                importance = :importance,
                                emotional_weight = GREATEST(emotional_weight, :emotional_weight),
                                last_seen_at = NOW(),
                                updated_at = NOW()
                            WHERE id = :id
                            """
                        ),
                        {
                            "id": merged["id"],
                            "mention_count": merged["mention_count"],
                            "importance": merged["importance"],
                            "emotional_weight": fact.emotional_weight,
                        },
                    )
                    continue
                # A heuristic correction marker (built above) survives this
                # reset; the LLM marker path can still overwrite it.
                encrypted_corrects = correction and encrypt_text(json.dumps(correction[0])) or None
                if getattr(fact, "corrects", None):
                    # Ordering-only metadata, encrypted at rest like the
                    # supersession audit payload. If encryption is
                    # unavailable the fact is still stored; only the
                    # ordering hint is dropped (and logged).
                    encrypted_corrects = encrypt_text(json.dumps(fact.corrects))
                    if not encrypted_corrects:
                        logger.error("correction marker dropped: encryption unavailable")
                result = session.execute(
                    text(
                        """
                        INSERT INTO memory_facts (
                            user_id, fact, fact_key, category, importance, emotional_weight,
                            source_message_id, extractor, corrects
                        ) VALUES (
                            :user_id, :fact, :fact_key, :category, :importance, :emotional_weight,
                            :source_message_id, :extractor, :corrects
                        )
                        ON CONFLICT (user_id, fact_key) WHERE status = 'active'
                        DO UPDATE SET
                            mention_count = memory_facts.mention_count + 1,
                            importance = CASE
                                WHEN memory_facts.extractor = 'manual' OR EXCLUDED.extractor = 'manual'
                                    THEN GREATEST(memory_facts.importance, EXCLUDED.importance)
                                ELSE LEAST(0.99, GREATEST(memory_facts.importance, EXCLUDED.importance)
                                    + (1.0 - GREATEST(memory_facts.importance, EXCLUDED.importance)) * 0.15)
                            END,
                            emotional_weight = GREATEST(memory_facts.emotional_weight, EXCLUDED.emotional_weight),
                            -- Keep the first stored marker unless the new write
                            -- carries one (worker refinement can add it after a
                            -- heuristic insert of the same text).
                            corrects = COALESCE(EXCLUDED.corrects, memory_facts.corrects),
                            last_seen_at = NOW(),
                            updated_at = NOW()
                        RETURNING id
                        """
                    ),
                    {
                        "user_id": user_id,
                        "fact": encrypted_fact,
                        "fact_key": fact_key(fact.text),
                        "category": fact.category,
                        "importance": fact.importance,
                        "emotional_weight": fact.emotional_weight,
                        "source_message_id": source_message_id,
                        "extractor": fact.extractor,
                        "corrects": encrypted_corrects,
                    },
                ).first()
                new_id = str(result[0]) if result else None
                if new_id and getattr(settings, "MEMORY_FACT_EMBEDDINGS", False):
                    # One embedding per fact: the message vector cannot tell
                    # "my mother" from "quit caffeine" (they share a vector).
                    try:
                        from app.core.embeddings import embedding_service

                        vector = embedding_service.embed(fact.text)
                        # A savepoint keeps a failure here (older database
                        # without the column) from aborting the whole insert.
                        with session.begin_nested():
                            session.execute(
                                text(
                                    """
                                    UPDATE memory_facts
                                    SET embedding = CAST(:vector AS vector)
                                    WHERE id = :fact_id
                                    """
                                ),
                                {"vector": "[" + ",".join(f"{x:.6f}" for x in vector) + "]", "fact_id": new_id},
                            )
                    except Exception:
                        logger.debug("fact embedding failed", exc_info=True)
                elif new_id and source_message_id:
                    # Zero extra embedding cost: reuse the vector already
                    # computed for the source message. Wrapped because a
                    # database without migration 017 must keep working.
                    try:
                        with session.begin_nested():
                            session.execute(
                                text(
                                    """
                                    UPDATE memory_facts
                                    SET embedding = (
                                        SELECT embedding FROM messages
                                        WHERE id = :source_id AND user_id = :user_id
                                    )
                                    WHERE id = :fact_id AND embedding IS NULL
                                    """
                                ),
                                {"source_id": source_message_id, "user_id": user_id, "fact_id": new_id},
                            )
                    except Exception:
                        logger.debug("fact embedding copy skipped", exc_info=True)
                if correction is not None and new_id and settings.MEMORY_SUPERSESSION_ENABLED:
                    old_row = correction[1]
                    # Supersede, never delete: status flip plus an encrypted
                    # audit row, so the old value stays recoverable.
                    session.execute(
                        text(
                            """
                            UPDATE memory_facts
                            SET status = 'superseded', superseded_by = :new_id, updated_at = NOW()
                            WHERE id = :old_id AND user_id = :user_id AND status = 'active'
                            """
                        ),
                        {"new_id": new_id, "old_id": old_row["id"], "user_id": user_id},
                    )
                    session.execute(
                        text(
                            """
                            INSERT INTO memory_fact_supersessions
                                (user_id, old_fact_id, new_fact_id, source_message_id, corrects)
                            VALUES (:user_id, :old_id, :new_id, :source_message_id, :corrects)
                            """
                        ),
                        {
                            "user_id": user_id,
                            "old_id": old_row["id"],
                            "new_id": new_id,
                            "source_message_id": source_message_id,
                            "corrects": encrypted_corrects,
                        },
                    )
                    old_row["status"] = "superseded"
                    active.remove(old_row)

    def replace_heuristic_for_message(
        self,
        user_id: str,
        source_message_id: str | None,
        llm_facts: list[ScoredFact],
    ) -> None:
        if not source_message_id:
            return
        if not has_sql():
            self._unsupported()
            return
        with get_sql_session() as session:
            session.execute(
                text(
                    """
                    UPDATE memory_facts
                    SET status = 'replaced', updated_at = NOW()
                    WHERE user_id = :user_id
                      AND source_message_id = :source_message_id
                      AND extractor = 'heuristic'
                      AND mention_count = 1
                    """
                ),
                {"user_id": user_id, "source_message_id": source_message_id},
            )
        if llm_facts:
            self.upsert_facts(user_id, llm_facts, source_message_id)

    def _list(self, user_id: str, limit: int, minimum: float | None = None) -> list[dict[str, Any]]:
        global _missing_encryption_logged
        if not encryption_available():
            if not _missing_encryption_logged:
                logger.warning("memory facts unavailable: encryption key missing")
                _missing_encryption_logged = True
            return []
        if not has_sql():
            self._unsupported()
            return []
        where_importance = "AND importance >= :minimum" if minimum is not None else ""
        params: dict[str, Any] = {"user_id": user_id, "limit": limit}
        if minimum is not None:
            params["minimum"] = minimum
        with get_sql_session() as session:
            rows = session.execute(
                text(
                    f"""
                    SELECT id, fact, category, importance, created_at, last_seen_at, extractor, corrects
                    FROM memory_facts
                    WHERE user_id = :user_id AND status = 'active' {where_importance}
                    ORDER BY importance DESC, mention_count DESC, last_seen_at DESC
                    LIMIT :limit
                    """
                ),
                params,
            ).mappings().all()
            if settings.MEMORY_CORRECTION_ORDERING_ENABLED:
                # Containment for the page bound: marker-bearing facts are
                # rare, so fetch all of them even when they fall outside the
                # importance page, then enforce ordering and apply the limit
                # afterwards. A validated correction is a current-truth
                # claim, so it joins the list even below the tier minimum.
                extra = session.execute(
                    text(
                        # Tenant-scoped like the main query; bounded because a
                        # marker-carrying set is expected to be small.
                        """
                        SELECT id, fact, category, importance, created_at, last_seen_at, extractor, corrects
                        FROM memory_facts
                        WHERE user_id = :user_id AND status = 'active' AND corrects IS NOT NULL
                        ORDER BY created_at DESC
                        LIMIT 200
                        """
                    ),
                    {"user_id": user_id},
                ).mappings().all()
                seen = {str(row["id"]) for row in rows}
                rows = list(rows) + [row for row in extra if str(row["id"]) not in seen]
        result = []
        for row in rows:
            try:
                content = decrypt_text(row["fact"])
            except Exception:
                continue
            if content is None:
                continue
            corrects = None
            raw_corrects = row["corrects"]
            if raw_corrects is not None:
                try:
                    payload = decrypt_text(raw_corrects)
                    parsed = json.loads(payload) if payload else None
                    if isinstance(parsed, dict):
                        corrects = parsed
                except Exception:
                    corrects = None
            if row["extractor"] == "heuristic":
                content = clean_fact_text(content)
            result.append(
                {
                    "id": str(row["id"]),
                    "content": content,
                    "memory_tier": "core" if minimum is not None else "episodic",
                    "importance_score": row["importance"],
                    "created_at": row["created_at"],
                    "last_seen_at": row["last_seen_at"],
                    "category": row["category"],
                    "extractor": row["extractor"],
                    "corrects": corrects,
                }
            )
        if not settings.MEMORY_CORRECTION_ORDERING_ENABLED:
            return result[:limit]
        return _enforce_correction_order(result)[:limit]

    def list_core(self, user_id: str, limit: int = 50, include_markers: bool = False) -> list[dict[str, Any]]:
        return [
            _public_fact(row, include_markers)
            for row in self._list(user_id, limit, settings.IMPORTANCE_CORE_THRESHOLD)
        ]

    def list_top(self, user_id: str, n: int = 8, query: str | None = None, include_markers: bool = False) -> list[dict[str, Any]]:
        """Return the top facts for a user, optionally re-ranked against a query.

        Without a query this is importance-ordered exactly as before. With a query,
        a wider candidate set is scored as token-overlap relevance PLUS importance,
        so a fact that matches the current message ranks above an unrelated one of
        similar importance, while a highly important fact still beats a weakly
        relevant one. Relevance is lexical (with prefix-tolerant matching), not
        semantic: paraphrases and Hinglish-English mixes can miss a relevant fact,
        in which case ordering falls back to importance.
        """
        facts = self._list(user_id, n * 3 if query else n)
        if not query:
            return [_public_fact(row, include_markers) for row in facts]
        query_tokens = _correction_tokens(query)
        if not query_tokens:
            return [_public_fact(row, include_markers) for row in facts[:n]]

        def lexical(fact: dict[str, Any]) -> float:
            """Token overlap with the question.

            Used where facts share a vector (all facts from one message get the
            same embedding), so cosine cannot tell two people apart.
            """
            if not query_tokens:
                return 0.0
            fact_tokens = _correction_tokens(str(fact["content"]))
            hits = sum(1 for token in query_tokens if _tokens_match([token], fact_tokens))
            return hits / len(query_tokens)

        def relevance(fact: dict[str, Any]) -> float:
            fact_tokens = _correction_tokens(str(fact["content"]))
            hits = sum(1 for token in query_tokens if _tokens_match([token], fact_tokens))
            return hits / len(query_tokens)

        facts.sort(key=lambda f: relevance(f) + f["importance_score"], reverse=True)
        # The relevance re-sort can undo correction ordering, so enforce again.
        if settings.MEMORY_CORRECTION_ORDERING_ENABLED:
            facts = _enforce_correction_order(facts)
        return [_public_fact(row, include_markers) for row in facts[:n]]

    def _fact_embeddings(self, user_id: str) -> dict[str, list[float]]:
        """Fact vectors for in-process ranking. Bounded: a few hundred rows."""
        try:
            with get_sql_session() as session:
                result = session.execute(
                    text(
                        """
                        SELECT id, embedding::text AS embedding
                        FROM memory_facts
                        WHERE user_id = :user_id AND status = 'active' AND embedding IS NOT NULL
                        LIMIT 1000
                        """
                    ),
                    {"user_id": user_id},
                ).mappings().all()
        except Exception:
            logger.debug("fact embeddings unavailable", exc_info=True)
            return {}
        vectors: dict[str, list[float]] = {}
        for row in result:
            raw = str(row["embedding"] or "").strip("[]")
            if not raw:
                continue
            try:
                vectors[str(row["id"])] = [float(part) for part in raw.split(",")]
            except ValueError:
                continue
        return vectors

    # Section budgets for the reply prompt. These are the Letta "memory block"
    # idea applied to Miryn: rules and identity get a reserved slice of the
    # context, so retrieval can never crowd them out.
    PROMPT_BUDGET_CHARS = 2600
    PROMPT_SECTION_BUDGETS = {
        "instructions": 700,
        "identity": 500,
        "people": 600,
        "current": 600,
        "facts": 1100,
    }

    def list_for_prompt(
        self,
        user_id: str,
        query: str | None = None,
        query_embedding: list[float] | None = None,
    ) -> dict[str, list[dict[str, Any]]]:
        """Return facts grouped into the sections the reply prompt renders.

        Order matters: instructions first (they are behaviour), then identity,
        then what the user is working on now (recency-ordered, so "right now"
        questions have an answer), then everything else ranked against the
        current message.

        Unlike list_top, a section is not dropped just because another section
        scored higher: each has its own character budget.
        """
        rows = self._list(user_id, 400)
        embeddings: dict[str, list[float]] = {}
        if query_embedding:
            embeddings = self._fact_embeddings(user_id)
        if not rows:
            return {"instructions": [], "identity": [], "people": [], "current": [], "facts": []}

        query_tokens = _correction_tokens(query or "")

        def cosine(fact: dict[str, Any]) -> float:
            vector = embeddings.get(str(fact.get("id")))
            if not vector or not query_embedding:
                return 0.0
            dot = sum(a * b for a, b in zip(vector, query_embedding))
            na = sum(a * a for a in vector) ** 0.5
            nb = sum(b * b for b in query_embedding) ** 0.5
            return dot / (na * nb) if na and nb else 0.0

        def lexical(fact: dict[str, Any]) -> float:
            """Token overlap with the question.

            Used where facts share a vector (all facts from one message get the
            same embedding), so cosine cannot tell two people apart.
            """
            if not query_tokens:
                return 0.0
            fact_tokens = _correction_tokens(str(fact["content"]))
            hits = sum(1 for token in query_tokens if _tokens_match([token], fact_tokens))
            return hits / len(query_tokens)

        def relevance(fact: dict[str, Any]) -> float:
            # Semantic first (a question about "my dog" should find "a beagle
            # called Pippin"), lexical as the tie-break and the fallback.
            semantic = cosine(fact)
            if semantic:
                return semantic
            if not query_tokens:
                return 0.0
            fact_tokens = _correction_tokens(str(fact["content"]))
            hits = sum(1 for token in query_tokens if _tokens_match([token], fact_tokens))
            return hits / len(query_tokens)

        # Query intent nudges: "who's in my family" should surface the
        # relationship rows even when their importance is not the highest.
        intent_categories: set[str] = set()
        lowered_query = (query or "").lower()
        if re.search(r"\b(?:family|mother|father|sister|brother|dog|cat|pet|partner|wife|husband)\b", lowered_query):
            intent_categories.update({"relationship"})
        if re.search(r"\b(?:working on|right now|currently|building|shipping|project|product|focus)\b", lowered_query):
            intent_categories.update({"project", "goal", "work_career"})
        if re.search(r"\b(?:talk to me|speak to me|be with me|tone|style|voice|write as me)\b", lowered_query):
            intent_categories.add("instruction")
        if re.search(r"\b(?:job|jobs|search|interview|applications?|anxious|stressed|stress|worried|overwhelmed)\b", lowered_query):
            intent_categories.update({"stressor", "emotional_event"})
        # Everyday-life intents. "What should I cook tonight" is a question
        # about their own kitchen even though it names none of the facts that
        # answer it, so the topic is what tells us the message is about them.
        if re.search(r"\b(?:cook|cooking|dinner|lunch|breakfast|meal|eat|eating|food|recipe|recipes|restaurant|cafe|order in)\b", lowered_query):
            intent_categories.update({"preference", "health"})
        if re.search(r"\b(?:sleep|sleeping|slept|awake|tired|insomnia|rest|nap|bed)\b", lowered_query):
            intent_categories.update({"health", "habit_change"})
        if re.search(r"\b(?:car|bike|scooter|drive|driving|brakes?|service|tyres?|tires?)\b", lowered_query):
            intent_categories.add("possession")
        if re.search(r"\b(?:money|budget|save|saving|spend|spending|rent|salary|afford|cost)\b", lowered_query):
            intent_categories.update({"finance", "goal"})
        if re.search(r"\b(?:sick|ill|doctor|pain|hurts?|ache|medicine|medication|meds|tablets?|pills?|prescription|supplements?|vitamins?|hospital|appointment|health)\b", lowered_query):
            intent_categories.add("health")
        if re.search(r"\b(?:work|office|boss|team|deadline|meeting|shift|colleague|manager)\b", lowered_query):
            intent_categories.update({"work_career", "stressor", "project"})
        if re.search(r"\b(?:travel|trip|flight|vacation|holiday|visit|visiting|weekend away)\b", lowered_query):
            intent_categories.update({"life_event", "goal"})

        def intent_boost(fact: dict[str, Any]) -> float:
            return 1.0 if fact.get("category") in intent_categories else 0.0

        instructions = [r for r in rows if r.get("category") == "instruction"]
        identity = [r for r in rows if r.get("category") == "identity"]
        # People are a block, not a ranking problem: immediate family and pets
        # must be answerable at any memory size ("who's in my family" was the
        # first thing the profile test got wrong). Importance >= 0.9 is how the
        # extractor marks close family and pets; acquaintances score 0.85.
        # Everyone the user has told us about, with close family and pets
        # nudged ahead. Ordering is by relevance, so asking about a cousin puts
        # the cousin first; asking about family puts the family first.
        people = [r for r in rows if r.get("category") == "relationship"]
        close_ids = {
            id(r) for r in people if _CLOSE_PERSON.search(str(r.get("content") or ""))
        }
        current = [r for r in rows if r.get("category") in ("project", "goal", "work_career")]
        claimed = {id(r) for r in instructions + identity + people + current}
        rest = [r for r in rows if id(r) not in claimed]

        # Is this message about the user's own life? A general question ("the
        # capital of Australia", "reverse a string in python") still gets the
        # always-on blocks, but not the ranked extras: filling 1100 characters
        # with neighbours and cousins for a question that never mentioned them
        # is how a reply drifts off topic.
        points_at_user = bool(
            _PERSONAL_QUERY.search(lowered_query)
            or intent_categories
            or any(lexical(r) > 0 for r in rest)
            or any(lexical(r) > 0 for r in people)
        )

        instructions.sort(key=lambda r: r.get("created_at") or datetime.min, reverse=False)
        identity.sort(key=lambda r: (-float(r.get("importance_score") or 0), str(r.get("content"))))
        # Order people by relevance to the question, not just importance:
        # listing the sister before the cousin in every prompt is how a model
        # ends up attributing one person's city to another.
        people.sort(
            key=lambda r: (
                -(intent_boost(r) + 3.0 * lexical(r) + float(r.get("importance_score") or 0)
                  + (0.3 if id(r) in close_ids else 0.0)),
                # Same person, two statements ("Kavya lives in Bangalore", then
                # "Kavya moved to Chennai"): the newer one is what is true now.
                -_row_time(r),
                str(r.get("content")),
            )
        )
        current.sort(key=lambda r: str(r.get("last_seen_at") or r.get("created_at") or ""), reverse=True)
        rest.sort(
            # Relevance outweighs an importance difference: a 0.7 fact that
            # answers the question beats a 0.85 fact that does not. Recency
            # breaks the tie, so a fact the user updated last week is listed
            # before the one it replaced.
            key=lambda r: (
                -(intent_boost(r) + 2.0 * relevance(r) + float(r.get("importance_score") or 0)),
                -_row_time(r),
            )
        )

        def diversify(items: list[dict[str, Any]], budget: int, per_category: int = 2) -> list[dict[str, Any]]:
            """Fill a budget while guaranteeing every category a look-in.

            Without this, one prolific category (a chat full of "my friend X
            works at Y") fills the whole section and a single fact about the
            user's dog never reaches the prompt, however relevant it is.
            """
            first_pass: list[dict[str, Any]] = []
            counts: dict[str, int] = {}
            subjects: set[str] = set()
            rest: list[dict[str, Any]] = []
            for item in items:
                category = str(item.get("category") or "other")
                # Subject key: "their mother sunita" vs "their cousin meera".
                # One row per distinct subject first, so ten facts about ten
                # different cousins cannot crowd out the user's mother.
                subject = " ".join(str(item.get("content") or "").lower().split()[:3])
                if counts.get(category, 0) < per_category and subject not in subjects:
                    counts[category] = counts.get(category, 0) + 1
                    subjects.add(subject)
                    first_pass.append(item)
                else:
                    rest.append(item)
            return take(first_pass + rest, budget)

        def take(items: list[dict[str, Any]], budget: int) -> list[dict[str, Any]]:
            out, used = [], 0
            for item in items:
                cost = len(str(item.get("content") or "")) + 4
                if used + cost > budget and out:
                    continue
                out.append(item)
                used += cost
            return out

        sections = {
            "instructions": take(instructions, self.PROMPT_SECTION_BUDGETS["instructions"]),
            "identity": take(identity, self.PROMPT_SECTION_BUDGETS["identity"]),
            "people": take(
                _newest_first_within_subject(
                    people if points_at_user else [r for r in people if id(r) in close_ids]
                ),
                self.PROMPT_SECTION_BUDGETS["people"],
            ),
            "current": take(current, self.PROMPT_SECTION_BUDGETS["current"]),
            "facts": (
                _newest_first_within_subject(
                    diversify(rest, self.PROMPT_SECTION_BUDGETS["facts"])
                )
                if points_at_user
                else []
            ),
        }
        if settings.MEMORY_CORRECTION_ORDERING_ENABLED:
            for key, value in sections.items():
                sections[key] = _enforce_correction_order(value)
        return sections

    def create_manual(self, user_id: str, text_value: str) -> dict[str, Any] | None:
        if not has_sql():
            self._unsupported()
            return None
        manual = ScoredFact(text_value.strip(), "manual", 1.0, 0.0, "manual")
        self.upsert_facts(user_id, [manual])
        if not has_sql():
            return None
        with get_sql_session() as session:
            row = session.execute(
                text(
                    """
                    SELECT id, fact, importance, created_at
                    FROM memory_facts
                    WHERE user_id = :user_id AND fact_key = :fact_key AND status = 'active'
                    LIMIT 1
                    """
                ),
                {"user_id": user_id, "fact_key": fact_key(text_value)},
            ).mappings().first()
        if not row:
            return None
        return {
            "id": str(row["id"]),
            "content": text_value.strip(),
            "memory_tier": "core",
            "importance_score": row["importance"],
            "created_at": row["created_at"],
        }

    def soft_delete(self, user_id: str, fact_id: str) -> bool:
        if not has_sql():
            self._unsupported()
            return False
        with get_sql_session() as session:
            result = session.execute(
                text(
                    """
                    UPDATE memory_facts
                    SET status = 'deleted', updated_at = NOW()
                    WHERE id = :fact_id AND user_id = :user_id AND status = 'active'
                    """
                ),
                {"fact_id": fact_id, "user_id": user_id},
            )
            deleted = bool(result.rowcount)
        if deleted:
            # Do not silently retain correction payloads about a deleted fact:
            # audit rows referencing it are derived data and go with it.
            # Best effort and separate, so a pre-migration database (no audit
            # table) still deletes the fact itself.
            try:
                with get_sql_session() as session:
                    session.execute(
                        text(
                            """
                            DELETE FROM memory_fact_supersessions
                            WHERE user_id = :user_id
                              AND (old_fact_id = :fact_id OR new_fact_id = :fact_id)
                            """
                        ),
                        {"user_id": user_id, "fact_id": fact_id},
                    )
            except Exception:
                logger.warning("supersession audit cleanup failed for fact %s", fact_id)
            # A context cached before the delete would keep serving the deleted
            # fact for up to an hour. The delete is the later event, so it wins.
            try:
                from app.services.memory_layer import MemoryLayer

                MemoryLayer().invalidate_user_cache(user_id)
            except Exception:
                logger.debug("memory cache invalidation skipped after delete")
        return deleted

    def link_explicit_corrections(
        self,
        user_id: str,
        facts: list[ScoredFact],
        source_message_id: str | None = None,
    ) -> list[dict[str, str]]:
        """Supersede facts that a new explicit correction provably replaces.

        Only links made through select_supersede_candidate are applied, inside
        one transaction per message, and each link is recorded in
        memory_fact_supersessions for audit/rollback. Ambiguity (zero or
        multiple candidates) leaves every fact active.
        """
        if not settings.MEMORY_SUPERSESSION_ENABLED:
            return []
        correcting = [fact for fact in facts if getattr(fact, "corrects", None)]
        if not correcting:
            return []
        if not has_sql():
            self._unsupported()
            return []
        if not encryption_available():
            # No link without its audit row: the audit payload must be
            # Fernet-encrypted like memory_facts.fact, so a missing key
            # disables linking entirely instead of hiding a fact silently.
            logger.error("supersession linking skipped: encryption unavailable")
            return []
        links: list[dict[str, str]] = []
        with get_sql_session() as session:
            rows = session.execute(
                text(
                    """
                    SELECT id, fact, category, extractor, created_at
                    FROM memory_facts
                    WHERE user_id = :user_id AND status = 'active'
                    """
                ),
                {"user_id": user_id},
            ).mappings().all()
            candidates: list[dict[str, Any]] = []
            for row in rows:
                try:
                    content = decrypt_text(row["fact"])
                except Exception:
                    continue
                if content is None:
                    continue
                candidates.append(
                    {
                        "id": str(row["id"]),
                        "text": content,
                        "category": row["category"],
                        "extractor": row["extractor"],
                        "created_at": row["created_at"],
                    }
                )
            for fact in correcting:
                new_row = next(
                    (c for c in candidates if fact_key(c["text"]) == fact_key(fact.text)),
                    None,
                )
                if new_row is None:
                    continue
                pool = [c for c in candidates if c["id"] != new_row["id"]]
                chosen = select_supersede_candidate(pool, new_row, fact.corrects)
                if chosen is None:
                    continue
                updated = session.execute(
                    text(
                        """
                        UPDATE memory_facts
                        SET status = 'superseded', superseded_by = :new_id, updated_at = NOW()
                        WHERE id = :old_id AND user_id = :user_id AND status = 'active'
                        """
                    ),
                    {"new_id": new_row["id"], "old_id": chosen["id"], "user_id": user_id},
                )
                if not updated.rowcount:
                    continue
                # Encryption parity with memory_facts.fact: the audit payload
                # carries the user's own values, so it is encrypted at rest
                # rather than stored as plaintext JSONB.
                encrypted_corrects = encrypt_text(json.dumps(fact.corrects))
                if not encrypted_corrects:
                    # Fail the whole transaction rather than commit a status
                    # flip without its audit row.
                    raise RuntimeError("supersession audit encryption failed")
                session.execute(
                    text(
                        """
                        INSERT INTO memory_fact_supersessions (
                            user_id, old_fact_id, new_fact_id, source_message_id, corrects
                        ) VALUES (
                            :user_id, :old_id, :new_id, :source_message_id, :corrects
                        )
                        """
                    ),
                    {
                        "user_id": user_id,
                        "old_id": chosen["id"],
                        "new_id": new_row["id"],
                        "source_message_id": source_message_id,
                        "corrects": encrypted_corrects,
                    },
                )
                links.append({"old_fact_id": chosen["id"], "new_fact_id": new_row["id"]})
        return links

    def restore_superseded(self, user_id: str, fact_id: str) -> str:
        """Restore a superseded fact to active when that is safe.

        Returns "restored", "conflict" (an active row with the same fact_key
        already exists, so restoring would violate the partial unique index or
        silently recreate a contradiction), or "not_found". On conflict the
        row stays superseded and nothing changes.
        """
        if not has_sql():
            self._unsupported()
            return "not_found"
        with get_sql_session() as session:
            row = session.execute(
                text(
                    """
                    SELECT id, fact_key, status FROM memory_facts
                    WHERE id = :fact_id AND user_id = :user_id
                    """
                ),
                {"fact_id": fact_id, "user_id": user_id},
            ).mappings().first()
            if not row or row["status"] != "superseded":
                return "not_found"
            conflict = session.execute(
                text(
                    """
                    SELECT 1 FROM memory_facts
                    WHERE user_id = :user_id AND fact_key = :fact_key
                      AND status = 'active' AND id <> :fact_id
                    LIMIT 1
                    """
                ),
                {"user_id": user_id, "fact_key": row["fact_key"], "fact_id": fact_id},
            ).first()
            if conflict:
                return "conflict"
            session.execute(
                text(
                    """
                    UPDATE memory_facts
                    SET status = 'active', superseded_by = NULL, updated_at = NOW()
                    WHERE id = :fact_id AND user_id = :user_id AND status = 'superseded'
                    """
                ),
                {"fact_id": fact_id, "user_id": user_id},
            )
            session.execute(
                text(
                    """
                    UPDATE memory_fact_supersessions
                    SET restored_at = NOW()
                    WHERE old_fact_id = :fact_id AND user_id = :user_id AND restored_at IS NULL
                    """
                ),
                {"fact_id": fact_id, "user_id": user_id},
            )
            return "restored"

    def list_supersessions(self, user_id: str, limit: int = 50) -> list[dict[str, Any]]:
        """Decrypted supersession audit history for export/review."""
        if not has_sql():
            self._unsupported()
            return []
        try:
            with get_sql_session() as session:
                rows = session.execute(
                    text(
                        """
                        SELECT id, old_fact_id, new_fact_id, source_message_id,
                               corrects, created_at, restored_at
                        FROM memory_fact_supersessions
                        WHERE user_id = :user_id
                        ORDER BY created_at DESC
                        LIMIT :limit
                        """
                    ),
                    {"user_id": user_id, "limit": limit},
                ).mappings().all()
        except Exception:
            logger.warning("memory_fact_supersessions unavailable for user %s", user_id)
            return []
        history: list[dict[str, Any]] = []
        for row in rows:
            payload = None
            try:
                raw = decrypt_text(row["corrects"])
                payload = json.loads(raw) if raw else None
            except Exception:
                payload = None
            history.append(
                {
                    "id": str(row["id"]),
                    "old_fact_id": str(row["old_fact_id"]),
                    "new_fact_id": str(row["new_fact_id"]),
                    "source_message_id": str(row["source_message_id"]) if row["source_message_id"] else None,
                    "corrects": payload,
                    "created_at": row["created_at"],
                    "restored_at": row["restored_at"],
                }
            )
        return history
