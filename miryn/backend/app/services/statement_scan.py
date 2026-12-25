"""Split a message into atomic candidate statements and tag what each one is.

Why this exists: extraction used to score whole sentences with a hard cap of
three facts per message, so a long profile message collapsed into a handful of
facts. It also had no way to represent "don't open with I understand" (an
instruction, not an assertion) or "Kettle is my main product" (a project, not
chitchat).

This module only segments and classifies. Importance scoring stays in
importance.py so the existing heuristics and their tests keep working.

Statement kinds:
  instruction - how the user wants the companion to behave or write
  project     - something the user is building, shipping or shelving
  statement   - an ordinary first-person claim, left for the scorer to judge
  question    - a question, hypothetical or probe; never a fact
  fragment    - too short or unanchored to be a fact on its own
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Statement:
    text: str
    kind: str
    section: str | None = None
    # The sentence this statement came from: a clause inherits the sentence's
    # emotional weight ("I'm devastated, my grandfather passed away").
    sentence: str = ""


_BULLET = re.compile(r"^\s*(?:[-*\u2022]|\d+[.)])\s+")
# "How to be with me: ..." / "Writing style - ..." - a short label followed by
# content. Only used to set section context, never stored itself.
_SECTION = re.compile(r"^\s*([A-Za-z][A-Za-z0-9' ]{2,48})\s*[:\-\u2013]\s*(.+)$")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")
# Split a clause only where the next clause starts a new subject, so
# "I run Tue/Thu mornings, 5k, slowly" stays one statement.
# Commas and semicolons split a clause only when the next part starts a new
# subject. " and " is deliberately not a split: "I moved to Pune for college
# and I am nervous" is one readable memory, and clean_fact_text already
# rewrites the joined clauses.
_CLAUSE_SPLIT = re.compile(
    r"\s*[,;]\s*(?=(?:i|i'm|i've|i'd|i'll|my|we|we're|we've|our|he|she|they|his|her|their"
    r"|main|mai|mera|meri|mere|mujhe|hum|humara|humari)\b)",
    re.IGNORECASE,
)
_QUESTION_TAIL = re.compile(r"\?\s*$")
_AUX_INVERSION = re.compile(
    r"^(?:would|should|is|are|was|were|can|could|do|does|did|will|shall|have|has|am|may|might)\b",
    re.IGNORECASE,
)
_WH_LEAD = re.compile(
    r"^(?:what|who|when|where|why|how|which|whose|kya|kaise|kahan|kab|kaun|kitna|kitni|kyun|kyu)\b",
    re.IGNORECASE,
)
_HYPOTHETICAL = re.compile(
    r"^(?:what if|if i |if we |let'?s say|suppose|imagine|do you think|should i )", re.IGNORECASE
)
# Imperative recall requests ("Without scrolling, list: my race and its date").
# These are probes, and unlike questions they carry no assertion worth keeping.
_REQUEST_LEAD = re.compile(
    r"^(?:guess|tell me|remind me|list|show me|give me|recap|quick check|no hints|without scrolling)\b",
    re.IGNORECASE,
)
_DISCOURSE_PREFIX = re.compile(
    r"^(?:given that|since|because|as you know|considering that)\s+", re.IGNORECASE
)
# No bare "main": English "the main exam" is not first person.
_FIRST_PERSON = re.compile(
    r"\b(?:i|i'm|i've|i'd|my|me|we|our|us|mera|meri|mere|mujhe|hum|humara|humari|hoon|hun)\b",
    re.IGNORECASE,
)

# Section labels whose content is an instruction for the companion. Kept as a
# small explicit list: guessing here would turn ordinary statements into rules.
_RULE_SECTIONS = (
    "how to be with me",
    "how you should talk to me",
    "how to talk to me",
    "how i want you to talk",
    "rules for you",
    "rules",
    "how i write",
    "writing style",
    "my writing style",
    "things to avoid",
    "what i want from you",
    "preferences for how you talk",
)

# Imperative / directive patterns. A rule is a sentence about how the
# companion should behave, usually with a second-person reference.
_RULE_PATTERNS = (
    r"\bdon'?t (?:open|start|tell|say|ask|give|use|call|pretend|claim|repeat|mirror)\b",
    r"\bnever (?:open|start|say|tell|ask|use|pretend|claim|repeat)\b",
    r"\balways (?:answer|ask|tell|start|end|keep|use)\b",
    r"\bkeep (?:replies|answers|responses|it)\b",
    r"\bask (?:one|me one|me a)\b",
    r"\bno bullet\b",
    r"\bno exclamation\b",
    r"\bin first person\b",
    r"\bwrite in sentences\b",
    r"\bsay when you don'?t know\b",
    r"\bcall (?:me|out)\b",
    r"\bwhen i'?m (?:spiralling|spiraling|struggling|anxious|sad)\b",
    r"\b(?:reply|replies|answers?|responses?) (?:under|below|shorter|short)\b",
    r"\b(?:talk|speak) to me\b",
    r"\bbe with me\b",
    r"\baddress me\b",
    r"\bwrite as me\b",
    r"\b(?:one|single) (?:concrete )?(?:next )?step\b",
    # Hinglish
    r"\bmujhse [a-z]+ mein baat (?:karo|karna)\b",
    r"\b[a-z]+ mein (?:mat bolo|baat mat karo)\b",
    r"\bjawab (?:chhote|chota|short) rakho\b",
    r"\bteen line\b",
    r"\b(?:mat|nahi) bolo\b",
)
_RULE_SECOND_PERSON = re.compile(r"\b(?:you|your|yours)\b", re.IGNORECASE)

_PROJECT_PATTERNS = (
    r"\bi(?:'m| am) (?:building|shipping|working on|launching)\b",
    r"\bmy (?:main |side |current )?(?:product|app|startup|project|tool|company)\b",
    r"\bis my (?:main |side |current )?(?:product|app|startup|project|tool)\b",
    r"\bi (?:shelved|paused|dropped|killed|abandoned)\b",
    r"\bi (?:use|built|shipped) it (?:for|to)\b",
)

# Continuation sentences that refer back to the block's current subject
# ("It's live with about 60 weekly users"). Without this, every sentence after
# the first one about a product is dropped as having no first-person anchor.
_CONTINUATION = re.compile(r"^(?:it'?s|it is|its|that'?s|this is|they'?re)\b", re.IGNORECASE)
_LEADING_NAME = re.compile(r"^([A-Z][A-Za-z0-9'\-]{1,30})\b")


# Section labels whose content is about something the user is building.
_PROJECT_SECTIONS = (
    "what i'm building",
    "what i am building",
    "what i'm working on",
    "what i am working on",
    "what i'm shipping",
    "projects",
    "my projects",
    "products",
    "my products",
    "where it goes next",
    "what's next",
    "side stuff",
    "side projects",
)

# Section labels that are explicitly a list of likes.
_LIKE_SECTIONS = (
    "things i like",
    "what i like",
    "things i love",
    "favourite things",
    "favorite things",
    "i like",
)

# Section labels whose content the user has already framed as a worry. The
# label is the user's own framing, so the sentences under it are stressor
# facts even when they carry no first-person pronoun ("40 applications since
# September").
_STRESSOR_SECTIONS = (
    "what i'm anxious about",
    "what i am anxious about",
    "what's stressing me",
    "what is stressing me",
    "what's worrying me",
    "what i'm worried about",
    "worries",
)


def _section_kind(label: str) -> str | None:
    lowered = " ".join(label.lower().split())
    for rule_label in _RULE_SECTIONS:
        if lowered == rule_label or lowered.startswith(rule_label):
            return "instruction"
    for project_label in _PROJECT_SECTIONS:
        if lowered == project_label or lowered.startswith(project_label):
            return "project"
    for stress_label in _STRESSOR_SECTIONS:
        if lowered == stress_label or lowered.startswith(stress_label):
            return "stressor"
    for like_label in _LIKE_SECTIONS:
        if lowered == like_label or lowered.startswith(like_label):
            return "like"
    return None


# An order is not a question, even though it opens with the same auxiliary:
# "do not use bullet points with me" was read as a question and thrown away,
# which is how the rules block stayed empty for the way he wants to be talked
# to.
_NEGATED_IMPERATIVE = re.compile(
    r"^(?:please\s+)?(?:do not|don'?t|does not|doesn'?t|did not|didn'?t|never|stop|avoid|"
    r"keep|write|reply|respond|answer|ask|use|call me|talk to me|speak to me|be|no more than)\b",
    re.IGNORECASE,
)


def _is_question(text: str) -> bool:
    stripped = text.strip()
    if _NEGATED_IMPERATIVE.match(stripped) and not _QUESTION_TAIL.search(stripped):
        return False
    if _QUESTION_TAIL.search(stripped):
        return True
    if _HYPOTHETICAL.match(stripped):
        return True
    if _WH_LEAD.match(stripped):
        return True
    # Unpunctuated inversion ("would that be a mistake") is still a question.
    return bool(_AUX_INVERSION.match(stripped) and re.search(r"\b(?:i|me|my|we)\b", stripped, re.IGNORECASE))


def _is_probe_request(text: str) -> bool:
    return bool(_REQUEST_LEAD.match(text.strip()))


def _assertion_parts(question: str) -> list[str]:
    """Keep the durable assertions embedded inside a question.

    "Given that my dog Biscuit is allergic to chicken, what food should I buy?"
    states a fact worth remembering; the question itself is not a fact. Parts
    with no first-person anchor ("the meeting moved to Friday") are dropped,
    which is what keeps pure recall probes from storing anything.
    """
    parts = []
    for part in re.split(r"\s*[,;:]\s*", question):
        part = _clean(part)
        if not part:
            continue
        if _is_question(part) or _is_probe_request(part) or _HYPOTHETICAL.match(part):
            continue
        part = _DISCOURSE_PREFIX.sub("", part).strip()
        if not part or not _FIRST_PERSON.search(part):
            continue
        parts.append(part)
    return parts


def _is_rule(text: str) -> bool:
    lowered = text.lower()
    if any(re.search(pattern, lowered) for pattern in _RULE_PATTERNS):
        return True
    # Second person plus a directive verb ("you should keep it short"). A bare
    # "you should know this" is a recall probe, not a rule, so a directive
    # about the companion's own output is required.
    return bool(
        _RULE_SECOND_PERSON.search(lowered)
        and re.search(r"\b(?:should|must|need to|have to)\b", lowered)
        and re.search(r"\b(?:reply|replies|answer|answers|respond|response|talk|speak|write|tone|wording)\b", lowered)
    )


def _is_project(text: str) -> bool:
    lowered = text.lower()
    return any(re.search(pattern, lowered) for pattern in _PROJECT_PATTERNS)


def _clean(text: str) -> str:
    text = " ".join(text.split())
    return text.strip(" -;,\u2013")


def scan_statements(message: str) -> list[Statement]:
    """Return the message split into atomic, classified statements."""
    statements: list[Statement] = []
    section: str | None = None
    section_kind: str | None = None
    # The entity a paragraph is currently talking about, for "It's ..." sentences.
    current_subject: str | None = None

    for raw_line in message.splitlines():
        line = _BULLET.sub("", raw_line).strip()
        if not line:
            current_subject = None
            continue

        header = _SECTION.match(line)
        if header:
            # A new section header sets the context for its own line only;
            # plain paragraphs start fresh (otherwise one "How to be with me:"
            # turns the rest of the message into instructions).
            label, remainder = header.group(1), header.group(2).strip()
            kind = _section_kind(label)
            # Only treat it as a section when the label is short and not a
            # sentence of its own ("Family: my mother ..." is fine too: the
            # label just becomes context).
            section = label
            section_kind = kind
            line = remainder
            if not line:
                continue
        else:
            section = None
            section_kind = None

        for sentence in _SENTENCE_SPLIT.split(line):
            sentence = sentence.strip()
            if not sentence:
                continue
            for clause in _CLAUSE_SPLIT.split(sentence):
                clause = _clean(clause)
                if not clause:
                    continue
                if section_kind == "like":
                    statements.append(Statement(clause, "like", section, sentence))
                    continue
                if section_kind in ("instruction", "project", "stressor"):
                    if section_kind == "project" and current_subject and _CONTINUATION.match(clause):
                        clause = _clean(_CONTINUATION.sub(f"{current_subject} is", clause, count=1))
                    statements.append(Statement(clause, section_kind, section, sentence))
                    continue
                if _is_probe_request(clause):
                    statements.append(Statement(clause, "question", section, sentence))
                    continue
                if _is_question(clause):
                    statements.append(Statement(clause, "question", section, sentence))
                    for part in _assertion_parts(clause):
                        statements.append(Statement(part, "statement", section, sentence))
                    continue
                if _is_rule(clause):
                    statements.append(Statement(clause, "instruction", section, sentence))
                    continue
                if _is_project(clause):
                    name = _LEADING_NAME.match(clause)
                    if name and name.group(1).lower() not in {"i", "my", "we", "the", "it"}:
                        current_subject = name.group(1)
                    statements.append(Statement(clause, "project", section, sentence))
                    continue
                if current_subject and _CONTINUATION.match(clause):
                    # "It's live with 60 weekly users" -> "Kettle is live with ..."
                    rewritten = _CONTINUATION.sub(f"{current_subject} is", clause, count=1)
                    statements.append(Statement(_clean(rewritten), "project", section, sentence))
                    continue
                word_count = len(clause.split())
                kind = "statement" if word_count >= 3 else "fragment"
                statements.append(Statement(clause, kind, section, sentence))

    return statements
