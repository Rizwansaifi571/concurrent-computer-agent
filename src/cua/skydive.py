"""Skydive mode, pure rules (no Windows calls): which spoken commands run locally from a fixed
allowlist, and which model actions may run inside an allowed real app window.

Never builds a shell command from speech or model text. A spoken search only becomes the query
part of a fixed https URL, URL-encoded.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional
from urllib.parse import quote_plus

from . import text
from .protocol import ModelAction
from .safety import KEY_ALLOWLIST, Verdict

SITES = {"youtube": "https://www.youtube.com/", "google": "https://www.google.com/"}
SEARCH = {"youtube": "https://www.youtube.com/results?search_query={q}", "google": "https://www.google.com/search?q={q}"}
APPS = {"browser": "browser", "the browser": "browser", "edge": "browser", "calculator": "calculator",
        "calc": "calculator", "notepad": "notepad"}
MAX_ACTIONS = 6
# YouTube player keys (k pause/play, m mute, f full screen) on top of the engine's allowlist.
# Escape is left out: it is the user's stop key.
KEYS = (KEY_ALLOWLIST - {("escape",)}) | {("k",), ("m",), ("f",)}
REFUSED = ("password", "passcode", "sign in", "signin", "sign up", "signup", "log in", "login", "pay",
           "payment", "buy", "purchase", "checkout", "credit card", "card number", "delete", "remove",
           "uninstall", "settings", "account", "control panel", "registry", "format")
NEEDS_CONFIRM = ("send", "post", "publish", "comment", "reply", "share", "upload", "tweet", "submit")
_THEN = r"(?:\s*,\s*(?:and|then)\s+|\s*,\s*|\s+and\s+|\s+then\s+)"


@dataclass(frozen=True)
class LocalStep:
    app: str                 # browser | calculator | notepad
    url: Optional[str]       # browser only
    label: str               # what the panel shows


def _norm(s: str) -> str:
    s = s.strip().lower().rstrip(".!?")
    return re.sub(r"\s+", " ", s)


def _has(words_text: str, phrases) -> Optional[str]:
    w = " " + " ".join(text.words(words_text)) + " "
    return next((p for p in phrases if f" {p} " in w), None)


def split_local(instruction: str) -> tuple[list[LocalStep], str]:
    """Leading open/search commands -> local steps; the rest is the goal for the model.
    'open YouTube, search for lo-fi music and play the first video' ->
    [YouTube search 'lo-fi music'], 'play the first video'."""
    s, steps, site = _norm(instruction), [], None
    while s:
        m = re.match(r"(?:please\s+)?open\s+(?:up\s+)?(youtube|google|the browser|browser|edge|calculator|calc|notepad)\b", s)
        if m:
            name = m.group(1)
            if name in SITES:
                site = name
                steps.append(LocalStep("browser", SITES[name], "open " + ("YouTube" if name == "youtube" else "Google")))
            else:
                site = None
                steps.append(LocalStep(APPS[name], "about:blank" if APPS[name] == "browser" else None, f"open {APPS[name]}"))
        else:
            m = re.match(r"(?:please\s+)?search\s+(?:on\s+)?(youtube|google)?\s*for\s+(.+?)(?=" + _THEN
                         + r"(?:play|click|open|scroll|pause|select|choose|watch)\b|$)", s)
            where = (m.group(1) or site) if m else None
            if not m or where not in SEARCH:
                break
            q = m.group(2).strip(" ,")
            if steps and steps[-1].app == "browser" and steps[-1].url == SITES.get(where):
                steps.pop()  # 'open YouTube, search for X' = one navigation to the results page
            site = where
            steps.append(LocalStep("browser", SEARCH[where].format(q=quote_plus(q)),
                                   f"search {'YouTube' if where == 'youtube' else 'Google'} for {q}"))
        s = re.sub(r"^" + _THEN, "", s[m.end():]).strip(" ,")
    return steps, s


def is_multi_step(goal: str) -> bool:
    """A goal with several parts ('click search, type cats and press enter') may take up to
    MAX_ACTIONS model actions; a single command takes one."""
    return bool(re.search(_THEN, _norm(goal)))


def refused_goal(goal: str) -> Optional[str]:
    hit = _has(goal, REFUSED)
    return f"I don't do '{hit}' tasks (passwords, sign-ins, payments, deleting, settings)" if hit else None


def check_step(action: ModelAction, goal: str, control_name: str = "", confirmed: bool = False) -> Verdict:
    """May this model action run in the allowed app window? Screen text is untrusted: the model's
    target and the control's real name (UI Automation) are both checked against refused words."""
    a = action.action
    if a in ("noop", "wait"):
        return Verdict(True)
    if a not in ("click", "double_click", "scroll", "type", "key"):
        return Verdict(False, "POLICY_DENY", f"action {a} not allowed")
    if a in ("click", "double_click") and not (action.target or "").strip():
        return Verdict(False, "UNCLEAR_TARGET", "the model gave no label for what it would click")
    for where in (action.target or "", control_name or "", action.text or ""):
        hit = _has(where, REFUSED)
        if hit:
            return Verdict(False, "REFUSED", f"'{hit}' is not allowed (seen in {where[:40]!r})")
    if a == "key" and tuple(sorted(k.lower() for k in action.keys or [])) not in KEYS:
        return Verdict(False, "POLICY_DENY", f"keys {action.keys} not allowlisted")
    if a == "type" and not text.text_allowed(action.text or "", goal):
        return Verdict(False, "POLICY_DENY", "typed text does not come from the spoken instruction")
    if not confirmed and a in ("click", "double_click", "key"):
        hit = _has(f"{action.target} {control_name}", NEEDS_CONFIRM)
        if hit:
            return Verdict(False, "NEEDS_CONFIRM", f"'{hit}' needs a spoken 'confirm'")
    return Verdict(True)
