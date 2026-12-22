"""Transcript text rules: normalising, correction words, speculation matching, typed text.

Pure functions, unit-tested in tests/test_text.py.
"""
from __future__ import annotations

import re

FILLERS = {"the", "a", "an", "please", "button"}
CORRECTIONS = {"no", "wait", "actually", "stop", "sorry", "cancel"}
STOP_WORDS = {"stop", "cancel"}
_EMAIL = re.compile(r"^[\w.+-]+@[\w-]+(\.[\w-]+)+$")


def words(s: str) -> list[str]:
    """Lower-case words with punctuation removed."""
    return re.sub(r"[^a-z0-9 ]", " ", s.lower()).split()


def has_correction(s: str) -> bool:
    return any(w in CORRECTIONS for w in words(s))


def is_spoken_stop(s: str) -> bool:
    """'stop' or 'cancel' anywhere cancels the instruction (e.g. 'click submit, actually stop')."""
    return any(w in STOP_WORDS for w in words(s))


def is_type_command(s: str) -> bool:
    w = words(s)
    return bool(w) and w[0] == "type"


def after_last_correction(s: str) -> str:
    """The part of an instruction after the last correction word: what the user finally meant.

    'click the red, no, the blue button' -> 'the blue button'
    """
    tokens = s.split()
    last = -1
    for i, t in enumerate(tokens):
        if words(t) and words(t)[0] in CORRECTIONS:
            last = i
    return " ".join(tokens[last + 1:]) if last >= 0 else s


def speculation_matches(spec_text: str, final_text: str) -> bool:
    """May an action computed from spec_text be executed for final_text?

    - Any correction word in either text blocks the match.
    - 'type' commands must match exactly after normalising case and punctuation.
    - Other commands match after removing filler words: 'click the save' == 'click the save button'.
    """
    if has_correction(spec_text) or has_correction(final_text):
        return False
    if is_type_command(spec_text) or is_type_command(final_text):
        return words(spec_text) == words(final_text)
    strip = lambda s: [w for w in words(s) if w not in FILLERS]  # noqa: E731
    return bool(strip(final_text)) and strip(spec_text) == strip(final_text)


def spoken_to_text(s: str) -> str:
    """Turn spoken forms into typed text where unambiguous: 'test at scogo dot ai' -> 'test@scogo.ai'."""
    candidate = re.sub(r"\s+dot\s+", ".", re.sub(r"\s+at\s+", "@", s.strip()))
    return candidate if _EMAIL.match(candidate) else s.strip()


def _tokens(s: str) -> list[str]:
    return [t.strip(".") for t in re.findall(r"[a-z0-9@._'+-]+", s.lower()) if t.strip(".")]


def typed_payload(instruction: str) -> str | None:
    """The text the user asked to type, taken from the instruction after the last correction."""
    m = re.search(r"\btype\b[\s,:]*(.*)$", after_last_correction(instruction), re.I)
    if not m or not m.group(1).strip():
        return None
    return spoken_to_text(m.group(1).strip().rstrip(".!?,"))


def text_allowed(action_text: str, instruction: str) -> bool:
    """Text to type must come from the spoken instruction, never from the screen."""
    payload = typed_payload(instruction)
    return payload is not None and _tokens(spoken_to_text(action_text)) == _tokens(payload)
