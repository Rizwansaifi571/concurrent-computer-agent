"""Transcript text rules: one small command parser, correction and stop words, speculation
matching, typed text and confirmation.

Pure functions, unit-tested in tests/test_commands.py and tests/test_agent_rules.py.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Optional

FILLERS = {"the", "a", "an", "please", "button"}
CORRECTIONS = {"no", "wait", "actually", "stop", "sorry", "cancel"}
STOP_WORDS = {"stop", "cancel"}
CLICK_VERBS = {"click", "tap", "select", "hit", "choose"}
VERBS = CLICK_VERBS | {"press", "type", "scroll", "move", "hover", "double"}
KEY_NAMES = {"enter": "enter", "return": "enter", "tab": "tab", "escape": "escape", "esc": "escape",
             "backspace": "backspace", "delete": "delete", "space": "space", "up": "up", "down": "down",
             "left": "left", "right": "right", "home": "home", "end": "end"}
MODIFIERS = {"ctrl": "ctrl", "control": "ctrl", "shift": "shift"}
CONFIRM_EXTRA = {"yes", "i", "ok", "okay"}
_EMAIL = re.compile(r"^[\w.+-]+@[\w-]+(\.[\w-]+)+$")


def words(s: str) -> list[str]:
    """Lower-case words with punctuation removed (apostrophes inside words are kept)."""
    return [w.strip("'") for w in re.sub(r"[^a-z0-9' ]", " ", s.lower()).split() if w.strip("'")]


def _prev_content(w: list[str], i: int) -> int:
    """Index of the nearest non-filler word before i, or -1."""
    j = i - 1
    while j >= 0 and w[j] in FILLERS:
        j -= 1
    return j


def _command_start(w: list[str]) -> int:
    """Index of the verb that starts the last command, or -1.

    A verb does not start a new command when it is the object of the previous verb ('click the
    select button') or when it sits inside dictated text ('type I want to click'), unless a
    correction word comes right before it ('type cat, sorry, type dog').
    """
    start = -1
    for i, t in enumerate(w):
        if t not in VERBS:
            continue
        if t == "double" and (i + 1 >= len(w) or w[i + 1] not in CLICK_VERBS):
            continue
        if t in CLICK_VERBS and i > 0 and w[i - 1] == "double":
            continue  # second half of "double click"
        j = _prev_content(w, i)
        if j >= 0 and w[j] in VERBS:
            continue
        if start >= 0 and w[start] == "type" and (i == 0 or w[i - 1] not in CORRECTIONS):
            continue
        start = i
    return start


def _parse_keys(rest: list[str]) -> Optional[tuple[str, ...]]:
    """'enter' -> ('enter',); 'control a' -> ('a', 'ctrl'); anything else -> None."""
    toks = [t for t in rest if t not in ("the", "please", "key", "keys", "and", "plus")]  # keep "a": ctrl+a
    out, i = [], 0
    while i < len(toks):
        t = toks[i]
        if t == "page" and i + 1 < len(toks) and toks[i + 1] in ("up", "down"):
            out.append("page" + toks[i + 1])
            i += 2
            continue
        if t in MODIFIERS:
            out.append(MODIFIERS[t])
        elif t in KEY_NAMES:
            out.append(KEY_NAMES[t])
        elif len(t) == 1 and t.isalpha() and out and out[-1] in MODIFIERS.values():
            out.append(t)
        else:
            return None
        i += 1
    return tuple(sorted(out)) if out else None


def _is_click_object(w: list[str], i: int) -> bool:
    j = _prev_content(w, i)
    return j >= 0 and w[j] in CLICK_VERBS | {"press"}


@dataclass(frozen=True)
class Command:
    kind: str                            # click | double_click | key | type | scroll | move | none
    stop: bool = False                   # the utterance cancels the command
    rest: tuple[str, ...] = ()           # words after the verb
    keys: Optional[tuple[str, ...]] = None
    direction: int = 0                   # scroll: +1 down, -1 up, 0 not said
    text: Optional[str] = None           # type: the text to type


def parse_command(s: str) -> Command:
    w = words(s)
    st = _command_start(w)
    if st < 0:
        return Command("none", stop=any(t in STOP_WORDS for t in w), rest=tuple(w))
    v, rest = w[st], w[st + 1:]
    if v == "type":
        stop = len(rest) >= 2 and rest[-1] in STOP_WORDS and rest[-2] in CORRECTIONS
        return Command("type", stop=stop, rest=tuple(rest), text=None if stop else _payload(rest))
    # Outside dictation, stop/cancel after the command start is a stop unless it is what is clicked.
    stop = any(w[i] in STOP_WORDS and not _is_click_object(w, i) for i in range(st, len(w)))
    if v == "double":
        return Command("double_click", stop, tuple(w[st + 2:]))
    if v in CLICK_VERBS:
        return Command("click", stop, tuple(rest))
    if v == "press":
        keys = _parse_keys(rest)
        return Command("key", stop, tuple(rest), keys=keys) if keys else Command("click", stop, tuple(rest))
    if v == "scroll":
        d = 1 if "down" in rest else -1 if "up" in rest else 0
        return Command("scroll", stop, tuple(rest), direction=d)
    return Command("move", stop, tuple(rest))


def _payload(rest: list[str]) -> Optional[str]:
    """Dictated words -> text. Lower-case unless 'capital' comes before a word."""
    out, cap = [], False
    for t in rest:
        if t in ("capital", "capitalised", "capitalized"):
            cap = True
            continue
        out.append(t.capitalize() if cap else t)
        cap = False
    return spoken_to_text(" ".join(out)) if out else None


# Continuation rule (both architectures). Speech recognition splits a correction spoken after a
# pause into its own utterance ("Click cancel." + "Now the submit button."). A new utterance that
# starts within CONT_WINDOW_S of the previous final with one of these words is joined to it.
# 'now' and 'know' are included because 'no' is often heard that way (practice voice, B1).
CONTINUATION_STARTS = CORRECTIONS | {"now", "know"}
CONT_WINDOW_S = 2.0
HOLD_MAX_S = 1.0   # before executing: wait at most this long for the first words of new speech


def is_continuation(s: str) -> bool:
    w = words(s)
    return bool(w) and w[0] in CONTINUATION_STARTS


def join_continuation(first: str, cont: str) -> str:
    return f"{first.strip().rstrip('.')}, {cont.strip()}"


def supersedes(s: str) -> bool:
    """Shared stale rule (both architectures): a newer transcript event replaces a pending action
    only if it is a new command or a stop, never noise like 'Yeah.' or 'Okay.'."""
    cmd = parse_command(s)
    return cmd.kind != "none" or cmd.stop


def is_spoken_stop(s: str) -> bool:
    return parse_command(s).stop


def is_confirm(s: str) -> bool:
    """'confirm' on its own (optionally 'yes', 'ok'). It must be a separate utterance."""
    return [t for t in words(s) if t not in CONFIRM_EXTRA and t not in FILLERS] in (["confirm"], ["confirmed"])


def has_correction(s: str) -> bool:
    """A correction word, except stop/cancel when it is what is clicked ('click cancel')."""
    w = words(s)
    return any(t in CORRECTIONS and not (t in STOP_WORDS and _is_click_object(w, i)) for i, t in enumerate(w))


def is_type_command(s: str) -> bool:
    return parse_command(s).kind == "type"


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


def meant_words(cmd: Command) -> set[str]:
    """Content words of the command after its last correction (a clicked 'cancel' is not one).
    Fallback target rule when the visible control names are not known."""
    rest = list(cmd.rest)
    first = next((i for i, t in enumerate(rest) if t not in FILLERS), -1)  # the clicked object
    last = max((i for i, t in enumerate(rest) if t in CORRECTIONS and i != first), default=-1)
    return {t for t in rest[last + 1:] if t not in FILLERS}


def name_words(name: str) -> list[str]:
    return [t for t in words(name) if t not in FILLERS]


def last_named(s: str, names: Iterable[str]) -> Optional[str]:
    """Of the visible control names, the one mentioned last in the utterance (by where its last
    mention ends). Used so only the last named control may be clicked, which also covers a
    misheard correction word ('click the red Know the blue button' -> Blue)."""
    w = words(s)
    best, best_end = None, -1
    for name in names:
        nw = name_words(name)
        if not nw:
            continue
        for p in range(len(w) - len(nw) + 1):
            if w[p:p + len(nw)] == nw and p + len(nw) > best_end:
                best, best_end = name, p + len(nw)
    return best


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


def typed_payload(instruction: str) -> Optional[str]:
    """The text the user asked to type (lower-case unless 'capital' was said), or None."""
    c = parse_command(instruction)
    return c.text if c.kind == "type" else None


def text_allowed(action_text: str, instruction: str) -> bool:
    """Text to type must come from the spoken instruction, never from the screen."""
    payload = typed_payload(instruction)
    return payload is not None and words(spoken_to_text(action_text)) == words(payload)
