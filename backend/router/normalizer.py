"""Deterministic STT transcript normalizer and compound-command detector."""

from __future__ import annotations

import re

_ONES: dict[str, int] = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
}

_TENS: dict[str, int] = {
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fourty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
}

_FILLER_WORDS = frozenset({
    "please",
    "kindly",
    "just",
    "points",
    "point",
    "percent",
    "percentage",
    "levels",
    "level",
})

_PREFIX_PATTERNS = (
    re.compile(r"^(?:ok|okay|alright|all right)\s+(?=\w)"),  # A bare "okay" is an answer, so it stays
    re.compile(r"^(?:hey\s+)?jarvis[\s,]+"),
    re.compile(r"^(?:could|can|would|will)\s+you\s+"),
    re.compile(r"^(?:please|kindly)\s+"),
)


def words_to_numbers(text: str) -> str:
    """Convert English number words (0..100) into integer digit strings."""
    tokens = text.split()
    out: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        # Handle "a hundred" / "one hundred"
        if tok in ("a", "one") and i + 1 < len(tokens) and tokens[i + 1] == "hundred":
            out.append("100")
            i += 2
            continue
        if tok == "hundred":
            out.append("100")
            i += 1
            continue
        if tok in _TENS:
            val = _TENS[tok]
            if i + 1 < len(tokens) and tokens[i + 1] in _ONES and _ONES[tokens[i + 1]] < 10:
                val += _ONES[tokens[i + 1]]
                i += 2
            else:
                i += 1
            out.append(str(val))
            continue
        if tok in _ONES:
            out.append(str(_ONES[tok]))
            i += 1
            continue
        out.append(tok)
        i += 1
    return " ".join(out)


def is_compound_command(raw_or_normalized: str) -> bool:
    """Return True if transcript contains compound/chaining conjunctions (`and`, `then`, `also`, `;`)."""
    lowered = raw_or_normalized.lower()
    if ";" in lowered:
        return True
    return bool(re.search(r"\b(?:and|then|also)\b", lowered))


def normalize_transcript(text: str) -> str:
    """Normalize STT output for deterministic full-utterance Fast-Path matching."""
    cleaned = text.lower().strip()
    cleaned = re.sub(r",\s*(?:hey\s+)?jarvis\s*[.!?]*$", "", cleaned)  # "Stop the timer, Jarvis?"
    cleaned = cleaned.replace("-", " ")
    cleaned = cleaned.replace("%", " percent ")
    cleaned = re.sub(r"[^\w\s;.]", "", cleaned)
    cleaned = re.sub(r"(?<!\d)\.|\.(?!\d)", "", cleaned)  # Keep the dot in "1.5 hours"
    cleaned = " ".join(cleaned.split())

    changed = True
    while changed and cleaned:
        changed = False
        for pat in _PREFIX_PATTERNS:
            updated = pat.sub("", cleaned).strip()
            if updated != cleaned:
                cleaned = updated
                changed = True

    tokens = [tok for tok in cleaned.split() if tok not in _FILLER_WORDS]
    return words_to_numbers(" ".join(tokens))
