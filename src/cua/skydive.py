"""Skydive mode, pure rules (no Windows calls): which spoken commands run locally from a fixed
allowlist, and which model actions may run inside an allowed real app window.

Never builds a shell command from speech or model text. A spoken search only becomes the query
part of a fixed https URL, URL-encoded.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from difflib import SequenceMatcher, get_close_matches
from typing import Literal, Optional
from urllib.parse import quote_plus

from pydantic import BaseModel, ConfigDict, Field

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
            if text.has_correction(q):  # 'jazz, no, lo-fi music' -> 'lo-fi music'
                q = text.after_last_correction(q).strip(" ,.")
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
    if re.search(r"\bplay\b", _norm(goal)):  # 'Kaya bought high buy' is a misheard song name, not a purchase
        return None
    hit = _has(goal, REFUSED)
    return f"I don't do '{hit}' tasks (passwords, sign-ins, payments, deleting, settings)" if hit else None


def check_step(action: ModelAction, goal: str, control_name: str = "", confirmed: bool = False,
               full: bool = False) -> Verdict:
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
    if a == "key" and tuple(sorted(k.lower() for k in action.keys or [])) not in (KEYS | FULL_KEYS if full else KEYS):
        return Verdict(False, "POLICY_DENY", f"keys {action.keys} not allowlisted")
    if a == "type" and not text.text_allowed(action.text or "", goal):
        return Verdict(False, "POLICY_DENY", "typed text does not come from the spoken instruction")
    if not confirmed and a in ("click", "double_click", "key"):
        hit = _has(f"{action.target} {control_name}", NEEDS_CONFIRM)
        if hit:
            return Verdict(False, "NEEDS_CONFIRM", f"'{hit}' needs a spoken 'confirm'")
    return Verdict(True)


# ---- what may start a task (noise filter), corrections, early start, local controls ----

VERBS = {"open", "search", "play", "pause", "resume", "unpause", "click", "tap", "press", "hit", "scroll",
         "type", "select", "choose", "watch", "mute", "unmute", "go", "show", "skip", "full", "fullscreen",
         "enter", "find", "double"}
LEAD = {"please", "can", "could", "you", "now", "ok", "okay", "hey", "so", "um", "uh", "just", "then"}
MAX_WORDS = 12   # longer utterances are chatter, lyrics or video audio, not a command
MAX_EARLY = 2    # early (speculative) model calls per command


def is_command(s: str) -> bool:
    """Only a short utterance that starts with a command verb (after 'please', 'ok', ...), or a
    stop or confirm, may start a task. Anything else is ignored and sends nothing."""
    w = text.words(s)
    if not w or len(w) > MAX_WORDS:
        return False
    if text.is_spoken_stop(s) or text.is_confirm(s):
        return True
    i = 0
    while i < len(w) and w[i] in LEAD:
        i += 1
    return i < len(w) and w[i] in VERBS


def resolve_correction(s: str) -> str:
    """'open YouTube, no, open Google' -> 'open Google'. If what follows the last correction is not
    a whole command, keep everything: the query or the model applies the correction."""
    if text.has_correction(s):
        tail = text.after_last_correction(s).strip(" ,.")
        if is_command(tail):
            return tail
    return s


_NOT_FUSED = {"now", "not", "note", "notes", "notepad", "nothing", "none", "noon", "normal", "north", "nobody",
              "nope", "notice", "novel", "sorrow"}


def split_correction_start(s: str) -> str:
    """The speech recogniser sometimes glues a correction word to the next word ('No, lo-fi' ->
    'NoloFi'). Split it back: 'NoloFi Music' -> 'No, loFi Music'. Real words are left alone."""
    m = re.match(r"\s*(no|sorry|actually)([a-z][\w-]*)(.*)$", s, re.IGNORECASE | re.DOTALL)
    if not m or (m.group(1) + m.group(2)).lower() in _NOT_FUSED or len(m.group(2)) < 2:
        return s
    return f"{m.group(1)}, {m.group(2)}{m.group(3)}"


def decide_final(prev_text: Optional[str], prev_final_ns: int, prev_executed: bool,
                 new_text: str, new_start_ns: int, strict: bool = False) -> tuple[str, Optional[str]]:
    """The main engine's continuation rule for a final transcript: stop | join | new | ignore.
    A correction that starts within CONT_WINDOW_S of the previous final joins it, but only if
    nothing of the previous command was executed yet."""
    if is_stop(new_text):
        return "stop", new_text
    new_text = split_correction_start(new_text)
    soon = bool(prev_text) and new_start_ns - prev_final_ns <= text.CONT_WINDOW_S * 1e9
    if prev_text and redo_tail(new_text) and (prev_executed or not soon):
        return "redo", redo_text(prev_text, new_text)  # 'No, I said 125' after it acted: do it again, corrected
    starts_and = text.words(new_text)[:1] in (["and"], ["then"], ["also"])
    if soon and (text.is_continuation(new_text) or starts_and or not worth_asking(new_text)):
        # a correction, or the rest of a command split by a pause ('Calculate 5.' + 'multiplied by 6.')
        if not prev_executed:
            return "join", text.join_continuation(prev_text, new_text)
        if strict:
            return "ignore", None
    if strict:  # a video is playing: its own audio must not start tasks
        return ("new", new_text) if worth_asking(new_text) else ("ignore", None)
    # otherwise any speech of 2+ words goes to the planner, which hears the audio and decides
    return ("new", new_text) if len(text.words(new_text)) >= 2 or worth_asking(new_text) else ("ignore", None)


_DROP = {"please", "now", "the", "it", "video", "a", "bit", "little", "again", "this", "song", "music"}


def local_control(goal: str, youtube: bool) -> Optional[tuple[str, object]]:
    """Fast controls without the model: scroll in any allowed window; YouTube player keys."""
    if youtube and re.fullmatch(r"(?:pause|post|pose|paws|pass|pours)(?: (?:the|a|this))? (?:song|music|video)",
                                " ".join(text.words(goal))):
        return "key", "k"  # 'Pause the song' with an Indian accent was heard 'Post a song'
    p = " ".join(t for t in text.words(goal) if t not in _DROP)
    if p == "scroll down":
        return "scroll", 5
    if p == "scroll up":
        return "scroll", -5
    if not youtube:
        return None
    if p in ("pause", "play", "resume", "unpause"):
        return "key", "k"
    if p in ("mute", "unmute"):
        return "key", "m"
    if p in ("full screen", "fullscreen", "go full screen", "exit full screen"):
        return "key", "f"
    return None


def can_start_early(partial: str, n_started: int, have_window: bool) -> bool:
    """Start the screenshot and model call while the user is still speaking? Only for a clear,
    single model command (not local, not a correction, stop, confirm or multi-step)."""
    if n_started >= MAX_EARLY or not have_window or not is_command(partial):
        return False
    if text.is_spoken_stop(partial) or text.is_confirm(partial) or text.has_correction(partial):
        return False
    steps, goal = split_local(partial)
    if steps or not goal or is_multi_step(goal) or local_control(goal, youtube=True):
        return False
    return len(text.words(goal)) >= 2


def is_stale(area_diff: float, max_diff: float, name_then: str, name_now: str) -> bool:
    """Right before a click: the target area changed, or a different control is under the point."""
    return area_diff > max_diff or bool(name_then and name_now != name_then)


# ---------- round 3: natural speech -> a plan of fixed steps (the planner never sees the screen) ----------

OPS = ("open_app", "open_site", "search", "play_youtube", "calculate", "write", "click", "scroll", "key",
       "close_window", "set_volume", "create_folder", "switch_to", "screenshot", "minimise_all", "open_settings",
       "close_tabs", "open_folder", "close_tab", "media", "open_link", "open_file")


class PlanStep(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal[OPS]
    app: Optional[str] = Field(default=None, max_length=60)
    site: Optional[str] = Field(default=None, max_length=60)
    query: Optional[str] = Field(default=None, max_length=120)
    expression: Optional[str] = Field(default=None, max_length=60)
    text: Optional[str] = Field(default=None, max_length=200)
    target: Optional[str] = Field(default=None, max_length=80)
    direction: Optional[Literal["up", "down"]] = None
    key: Optional[str] = Field(default=None, max_length=20)
    level: Optional[int] = Field(default=None, ge=0, le=100)
    name: Optional[str] = Field(default=None, max_length=60)
    nth: Optional[int] = Field(default=None, ge=1, le=20)


class Intent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    heard: str = Field(default="", max_length=200, description="the exact words in the audio, written first")
    kind: Literal["plan", "not_a_command", "needs_login"]
    say: str = Field(max_length=160, description="one short plain sentence for the user")
    steps: list[PlanStep] = Field(default_factory=list, max_length=MAX_ACTIONS)


INTENT_SYSTEM = (
    "You turn one spoken command into a short plan for a Windows computer agent. The user speaks English "
    "with an Indian accent. You get the audio (when available) and a speech-recognition TRANSCRIPT that may "
    "be wrong: 'north bed' or 'note bad' means Notepad, 'you tube' means YouTube. Trust the audio when they "
    "disagree. You never see the screen. Return JSON with: kind = 'plan'; or 'not_a_command' for chatter, "
    "song lyrics, a video's own audio (e.g. 'subscribe to our channel'), anything not addressed to the "
    "computer, or a command that is clearly unfinished; or 'needs_login' for email (Gmail, Outlook), "
    "banking, payments, social media or anything that needs the user's login. say = one short plain "
    "sentence telling the user what you understood, or why you will not act. steps = 1 to 6 steps in order "
    "(empty unless kind is 'plan'). Step ops and their fields: open_app(app: a Start menu app name such as "
    "'Calculator', 'Notepad', 'Paint'); open_site(site: a site name such as 'YouTube' or 'Wikipedia'); "
    "search(site, query); play_youtube(query: what to play; if no song, artist or genre is named, "
    "'popular music'; site: 'YouTube Music' if the user asked for YouTube Music); calculate(expression: only digits, + - * / ( ) and ., e.g. '5*6'); write(text: the "
    "exact words the user asked to write); click(target: the visible label to click in the open window); "
    "scroll(direction: 'up' or 'down'); key(key: e.g. 'enter', 'space', 'k'); set_volume(level: 0-100); "
    "create_folder(name: a folder on the Desktop); switch_to(app); screenshot; minimise_all; open_settings "
    "(opens Windows Settings only); close_window(app: "
    "'Calculator', 'Notepad', 'Paint' or 'browser'). play_youtube opens YouTube, searches and starts the "
    "first video by itself: never put open_site or search before it. calculate opens Calculator and write "
    "opens a new Notepad file by themselves. Never invent words to write or search for: keep the user's "
    "words, fixing only words that were clearly misheard. Hindi words in song names are normal (e.g. "
    "'kya baat hai'). More ops: close_tabs(query: words in the titles of the browser tabs to close; only "
    "those tabs, never the whole window, e.g. 'Close the YouTube tabs'); open_folder(name: 'Desktop', "
    "'Documents', 'Downloads' or 'Pictures'; also for 'go to pictures' in File Explorer); screenshot(app: "
    "only that window, if the user names one); open_app('Edge') opens Microsoft Edge, not Chrome. 'notebook' "
    "means Notepad; 'drive to' or 'right' before text usually means 'write'; 'I said ...' or 'please ...' "
    "at the start is normal. Never type passwords or codes. "
    "First write heard = the exact words the user says in the audio (numbers as digits), before anything "
    "else; then plan from heard. The TRANSCRIPT is only a hint and is often wrong, above all for numbers, "
    "names and song titles: when heard and the transcript differ, use heard. Examples of transcript "
    "mistakes: '105' when the user said '125'; 'iNews' when the user said 'AI news'; 'bought high' when "
    "the user said 'Baat Hai' (as in 'Kya Baat Hai'). Without audio, heard = the transcript. If the "
    "transcript has 'Correction:' after a command that already ran, plan that whole command again with "
    "the correction applied."
)

OPEN_SITES = {  # about 20 well-known sites that need no login
    "youtube": "https://www.youtube.com/", "google": "https://www.google.com/",
    "youtube music": "https://music.youtube.com/", "wikipedia": "https://en.wikipedia.org/", "github": "https://github.com/",
    "stack overflow": "https://stackoverflow.com/", "stackoverflow": "https://stackoverflow.com/",
    "reddit": "https://www.reddit.com/", "amazon": "https://www.amazon.in/", "flipkart": "https://www.flipkart.com/",
    "bing": "https://www.bing.com/", "duckduckgo": "https://duckduckgo.com/",
    "google maps": "https://www.google.com/maps", "maps": "https://www.google.com/maps",
    "google translate": "https://translate.google.com/", "translate": "https://translate.google.com/",
    "google news": "https://news.google.com/", "news": "https://news.google.com/",
    "bbc": "https://www.bbc.com/news", "bbc news": "https://www.bbc.com/news", "cnn": "https://edition.cnn.com/",
    "imdb": "https://www.imdb.com/", "weather": "https://weather.com/", "cricbuzz": "https://www.cricbuzz.com/",
    "w3schools": "https://www.w3schools.com/", "python": "https://www.python.org/",
}
SITE_SEARCH = {
    "youtube": SEARCH["youtube"], "google": SEARCH["google"],
    "wikipedia": "https://en.wikipedia.org/w/index.php?search={q}", "amazon": "https://www.amazon.in/s?k={q}",
    "flipkart": "https://www.flipkart.com/search?q={q}", "github": "https://github.com/search?q={q}",
    "reddit": "https://www.reddit.com/search/?q={q}", "bing": "https://www.bing.com/search?q={q}",
    "duckduckgo": "https://duckduckgo.com/?q={q}", "maps": "https://www.google.com/maps/search/{q}",
    "google maps": "https://www.google.com/maps/search/{q}", "imdb": "https://www.imdb.com/find/?q={q}",
}
LOGIN = ("gmail", "mail", "email", "e-mail", "inbox", "outlook", "hotmail", "bank", "banking", "netbanking",
         "paytm", "phonepe", "gpay", "google pay", "paypal", "upi", "whatsapp", "facebook", "instagram",
         "twitter", "linkedin", "netflix", "prime video", "hotstar", "spotify", "google drive", "drive",
         "onedrive", "icloud", "my account", "chatgpt", "telegram", "snapchat")
LOGIN_MSG = "this needs your login, so I don't open it"
APP_DENY = re.compile(r"terminal|powershell|command prompt|\bcmd\b|\bwsl\b|ubuntu|debian|bash|settings|"
                      r"control panel|registry|regedit|uninstall|windows tools|task manager|group policy|"
                      r"services|event viewer|disk management|computer management|recovery|msconfig|"
                      r"system configuration|windows security|defender|credential|bitlocker", re.I)
OWN_APPS = {"calculator": "calculator", "calc": "calculator", "notepad": "notepad", "paint": "paint",
            "mspaint": "paint", "ms paint": "paint", "browser": "browser", "edge": "edge",
            "microsoft edge": "edge", "the browser": "browser", "web browser": "browser",
            "youtube": "browser", "google": "browser", "chrome": "browser", "google chrome": "browser"}
INTENT_WORDS = VERBS | {"create", "make", "set", "switch", "take", "minimise", "minimize", "navigate", "turn", "change",
                        "calculate", "compute", "write", "close", "launch", "start", "quit", "exit",
                        "multiply", "add", "subtract", "divide", "put", "note", "jot", "listen", "need", "want"}
INTENT_NAMES = {"youtube", "google", "calculator", "notepad", "paint", "browser", "edge", "gmail",
                "wikipedia", "website"}
MIN_EARLY_WORDS = 4  # shorter partials ("Open the door." for "Open the...") were often wrong
DANGLING = {"type", "folder", "end", "the", "a", "an", "to", "for", "and", "or", "of", "on", "in", "with", "some", "first", "second",
            "play", "open", "search", "write", "type", "calculate", "by", "multiplied", "divided", "plus",
            "minus", "times", "into", "my", "me", "please", "then", "is", "at", "from", "about", "close"}


def _key(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", (s or "").lower().replace(".com", "")).strip()


def needs_login(name: str) -> bool:
    return bool(_has(name or "", LOGIN))


def site_url(site: str) -> str:
    """A fixed URL for a well-known site; anything else becomes a Google search for its name."""
    k = _key(site).removeprefix("the ").strip()
    return OPEN_SITES.get(k) or SEARCH["google"].format(q=quote_plus(site.strip()))


def search_url(site: Optional[str], query: str) -> str:
    k = _key(site or "google").removeprefix("the ").strip() or "google"
    if k in SITE_SEARCH:
        return SITE_SEARCH[k].format(q=quote_plus(query.strip()))
    return SEARCH["google"].format(q=quote_plus(f"{site} {query}".strip()))


def match_start_app(name: str, apps: list[tuple[str, str]]) -> Optional[tuple[str, str]]:
    """The Start menu entry (name, AppID) for a spoken app name, never a denied one."""
    ok = [(n, i) for n, i in apps if not APP_DENY.search(n) and not APP_DENY.search(i)]
    by = {_key(n): (n, i) for n, i in ok}
    k = _key(name)
    if not k or APP_DENY.search(name):
        return None
    if k in by:
        return by[k]
    starts = [v for kk, v in by.items() if kk.startswith(k + " ") or kk.startswith(k)]
    if starts:
        return min(starts, key=lambda v: len(v[0]))
    close = get_close_matches(k, list(by), n=1, cutoff=0.75)
    return by[close[0]] if close else None


_CALC = re.compile(r"^[0-9+\-*/(). ]{1,40}$")


def calc_ok(expression: str) -> bool:
    e = (expression or "").strip()
    return bool(_CALC.match(e)) and any(c.isdigit() for c in e)


def write_ok(text_to_type: str, transcript: str) -> bool:
    """Typed text must come from what the user said: every word close to a spoken word."""
    said = text.words(transcript)
    w = text.words(text_to_type)
    if not w or not said or len(w) > 40:
        return False
    return all(any(SequenceMatcher(None, x, y).ratio() >= 0.6 for y in said) for x in w)


def worth_asking(s: str) -> bool:
    """Send the planner only what could be a command: no request at all for chatter or video audio."""
    w = text.words(s)
    if not w or len(w) > 16:
        return False
    if is_command(s) or quick(s) is not None or local_control(s, youtube=True):
        return True
    i = 0
    while i < len(w) and w[i] in LEAD | {"i", "to", "would", "like", "lets", "let", "me", "and", "also"}:
        i += 1
    return i < len(w) and (w[i] in INTENT_WORDS or bool(INTENT_NAMES & set(w[:4])))


def sounds_complete(partial: str) -> bool:
    """May an early planner call start on this partial? Not when it ends mid-phrase ('play the first')."""
    w = text.words(partial)
    return len(w) >= MIN_EARLY_WORDS and w[-1] not in DANGLING and worth_asking(partial) and not text.has_correction(partial)


def vet(step: PlanStep, transcript: str, full: bool = False, mine: bool = False) -> tuple[bool, str]:
    """Is this planned step allowed? (ok, plain-words reason when not). full = --full-access:
    any app or site (login sites open; the user logs in), normal shortcuts, the four user folders."""
    op = step.op
    if op == "open_app":
        if not (step.app or "").strip() or APP_DENY.search(step.app):
            return False, f"I don't open {step.app or 'that'} (terminals, Settings, registry tools, uninstallers)"
        if needs_login(step.app) and not full:
            return False, LOGIN_MSG
    elif op in ("open_site", "search"):
        name = step.site or ("google" if op == "search" else "")
        if not name.strip():
            return False, "no site named"
        if mine and not (my_browser_site_ok(name) and my_browser_site_ok(step.query or "")):
            return False, "I never open banking or payment pages in your browser"
        if not (full or mine) and (needs_login(name) or (op == "search" and needs_login(step.query or "") and not step.site)):
            return False, LOGIN_MSG
        if op == "search" and not (step.query or "").strip():
            return False, "nothing to search for"
    elif op == "calculate" and not calc_ok(step.expression or ""):
        return False, f"I can only type digits and + - * / into Calculator, not {step.expression!r}"
    elif op == "write" and not write_ok(step.text or "", transcript):
        return False, "I only type words you said"
    elif op == "click":
        if not (step.target or "").strip():
            return False, "no target to click"
        hit = _has(step.target, REFUSED)
        if hit:
            return False, f"I don't click '{hit}'"
    elif op == "scroll" and step.direction not in ("up", "down"):
        return False, "scroll up or down?"
    elif op == "key" and key_combo(step.key) not in (KEYS | FULL_KEYS if full else KEYS):
        return False, f"the key {step.key!r} is not allowed" + ("" if full else " (more shortcuts with --full-access)")
    elif op == "key" and not key_was_said(step.key, transcript):
        return False, f"I never guess with keys: you did not say {step.key!r}"
    elif op == "open_folder" and not (full and folder_target(step.name)):
        return False, ("I open known folders, drives (e.g. 'D:') and full folder paths, for viewing"
                       if full else "opening folders needs --full-access")
    elif op == "open_file" and not (step.query or "").strip():
        return False, "open which file?"
    elif op == "open_link" and not (step.nth or (step.name or "").strip()):
        return False, "which link?"
    elif op == "close_tabs" and not (step.query or "").strip():
        return False, "close which tabs?"
    elif op == "close_window" and not (step.app or "").strip():
        return False, "close which window?"
    elif op == "create_folder" and not folder_ok(step.name or ""):
        return False, "a folder name may only have letters, numbers, spaces, - and _"
    elif op == "set_volume" and step.level is None and step.direction is None:
        return False, "volume to what level?"
    elif op == "switch_to" and not (step.app or "").strip():
        return False, "switch to which app?"
    if op == "search" and _has(step.query or "", REFUSED):
        return False, "that search has words I don't act on"
    return True, ""


def complete_steps(buf: str) -> list[dict]:
    """Every complete step object in a partly streamed plan JSON (so step 1 can run early)."""
    m = re.search(r'"steps"\s*:\s*\[', buf)
    out: list[dict] = []
    if not m:
        return out
    i, depth, start, in_str, esc = m.end(), 0, None, False, False
    while i < len(buf):
        c = buf[i]
        if in_str:
            esc, in_str = (False, True) if esc else (c == "\\", c != '"')
        elif c == '"':
            in_str = True
        elif c == "{":
            depth += 1
            start = i if depth == 1 else start
        elif c == "}":
            depth -= 1
            if depth == 0 and start is not None:
                try:
                    out.append(json.loads(buf[start:i + 1]))
                except ValueError:
                    pass
                start = None
        elif c == "]" and depth == 0:
            break
        i += 1
    return out


def instant(s: str) -> Optional[tuple[str, object]]:
    """Commands answered locally with no model: open/search allowlist (nothing left over) or
    'close the calculator'. Returns ('open', steps) | ('close', app) | None."""
    steps, goal = split_local(s)
    if steps and not goal:
        return "open", steps
    m = re.fullmatch(r"(?:please\s+)?close\s+(?:the\s+|my\s+)?(calculator|calc|notepad|paint|browser|edge|youtube|google)"
                     r"(?:\s+(?:window|app))?", _norm(s))
    if m:
        return "close", OWN_APPS[m.group(1)]
    return None


def notepad_is_new(tabs: list[str]) -> bool:
    """Only a Notepad with one new, unmodified tab may be typed into (never the user's text)."""
    return len(tabs) == 1 and tabs[0].strip().lower().endswith("unmodified.")


# ---------- round 4: the demo checklist; clear single commands run instantly, no model ----------

CHECKLIST = ("Open Google Chrome", "Open YouTube Music and play Kya Baat Hai by Harrdy Sandhu", "Pause the song",
             "Set volume to 40%", "Open Notepad and type Hello Sky Dive", "Create a folder named SkyDive on Desktop",
             "Open Calculator and calculate 125 x 48", "Search Google for the latest AI news",
             "Open GitHub and navigate to my repositories", "Open VS Code", "Switch to Chrome",
             "Take a screenshot and save it to Desktop", "Minimise all windows", "Open Windows Settings",
             "Stop all ongoing agent actions")
GITHUB_REPOS = "github:repositories"   # placeholder site: the runtime fills in --github-user
_FOLDER = re.compile(r"^[A-Za-z0-9 _-]{1,60}$")
_OPS_WORDS = [(r"\s*(?:x|×|\*|times|into|multiplied by|multiply by)\s*", "*"), (r"\s*(?:\+|plus)\s*", "+"),
              (r"\s*(?:minus|-)\s*", "-"), (r"\s*(?:/|÷|divided by|over)\s*", "/")]
_BROWSER = r"(?:google chrome|chrome|the browser|browser)"


def is_stop(s: str) -> bool:
    """'stop', 'stop everything', 'Stop all ongoing agent actions': stop at once."""
    w = text.words(s)
    return text.is_spoken_stop(s) or (bool(w) and w[0] == "stop" and len(w) <= 6)


def github_repos_url(user: Optional[str]) -> Optional[str]:
    if user and re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})", user):
        return f"https://github.com/{user}?tab=repositories"
    return None


def folder_ok(name: str) -> bool:
    n = name or ""
    return bool(_FOLDER.match(n)) and n.strip(" .") == n


def spoken_expression(s: str) -> Optional[str]:
    """'125 × 48', '125 times 48', '5 multiplied by 6' -> '125*48' (digits only, else None)."""
    e = s.lower().replace(",", "")
    for pat, op in _OPS_WORDS:
        e = re.sub(pat, op, e)
    e = e.replace(" ", "")
    return e if re.fullmatch(r"\d+(?:\.\d+)?(?:[*+/-]\d+(?:\.\d+)?)+", e) else None


def calc_value(expression: str) -> Optional[str]:
    """Our own result for an allowed expression (to check what Calculator shows), or None."""
    import ast
    import operator as o
    ops = {ast.Add: o.add, ast.Sub: o.sub, ast.Mult: o.mul, ast.Div: o.truediv, ast.USub: o.neg}

    def ev(n):
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in ops:
            return ops[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp) and type(n.op) in ops:
            return ops[type(n.op)](ev(n.operand))
        raise ValueError("not allowed")
    if not calc_ok(expression):
        return None
    try:
        v = ev(ast.parse(expression.replace(" ", ""), mode="eval").body)
    except (ValueError, SyntaxError, ZeroDivisionError):
        return None
    return str(int(v)) if float(v).is_integer() else f"{v:.10g}"


def display_matches(display: str, expected: Optional[str]) -> bool:
    return expected is not None and re.sub(r"[,\s\u202f\u00a0]", "", display or "") == expected


def quick(s: str, github_user: Optional[str] = None) -> Optional[list[PlanStep]]:
    """A clear single command -> its steps, run at once with no model. None = unclear or combined:
    the planner decides. Only fixed step types; the text parts come from what was said."""
    s = re.sub(r",\s+", " ", s)  # the recogniser puts commas where the speaker paused
    n = re.sub(r"\s+", " ", re.sub(r"^(?:please|ok|okay|hey|now)\s+|\s+please$", "", _norm(s))).strip()
    n = n.rstrip(".!?, ")
    P = PlanStep
    if re.fullmatch(r"open (?:the |my )?(?:microsoft )?edge(?: browser)?", n):
        return [P(op="open_app", app="edge")]  # Edge itself, with its own agent profile
    if re.fullmatch(r"open (?:the )?" + _BROWSER, n):
        return [P(op="open_app", app="browser")]
    m = re.search(r"^close (?:all )?(?:the |my )?(?:all )?(.+?) tabs?[.!?]?$", s.strip(), re.I)
    if m and not re.search(r"\b(?:and|then)\b", m.group(1)) and m.group(1).lower() not in ("this", "current", "that", "the"):
        return [P(op="close_tabs", query=m.group(1).strip(" ,."))]
    m = re.search(r"^(?:please )?take a screenshot of (?:only |just )?(?:the )?(.+?)(?: window)?(?:,? and save it .*)?[.!?]?$",
                  s.strip(), re.I)
    if m:
        return [P(op="screenshot", app=m.group(1).strip(" ,.")[:60])]
    if re.fullmatch(r"open (?:the )?youtube music", n):
        return [P(op="open_site", site="YouTube Music")]
    m = re.fullmatch(r"(?:set|change|turn|increase|decrease|raise|lower|reduce|put|make)(?: up| down| on)? (?:the |my )?"
                     r"(?:system |computer )?volume(?: up| down)? (?:to |at |by )?(\d{1,3}) ?(?:%|percent)?", n) or \
        re.fullmatch(r"(?:turn on|set|put|make it) (\d{1,3}) ?(?:%|percent) (?:of )?(?:the |my )?volume", n)
    if m and int(m.group(1)) <= 100:
        return [P(op="set_volume", level=int(m.group(1)))]
    m = re.fullmatch(r"(?:(?:turn|put) (?:the |my )?volume (up|down)|turn (up|down) (?:the |my )?volume|volume (up|down)|"
                     r"(increase|raise|decrease|lower|reduce) (?:the |my )?volume|(louder|quieter|softer))", n)
    if m:
        w = next(g for g in m.groups() if g)
        return [P(op="set_volume", direction="up" if w in ("up", "increase", "raise", "louder") else "down")]
    if re.fullmatch(r"close (?:this|the|current|that|my) tab|close tab", n):
        return [P(op="close_tab")]
    if re.fullmatch(r"(?:open )?(?:a )?new tab", n):
        return [P(op="key", key="ctrl+t")]
    if re.fullmatch(r"(?:go )?back|go to the previous page", n):
        return [P(op="key", key="alt+left")]
    if re.fullmatch(r"(?:go )?forward", n):
        return [P(op="key", key="alt+right")]
    if re.fullmatch(r"(?:refresh|reload)(?: the| this)?(?: page| tab)?", n):
        return [P(op="key", key="f5")]
    m = re.fullmatch(r"(pause|post|pose|play|resume|unpause|continue)(?: the| this| a| my)?(?: video| song| music)?", n)
    if m:
        return [P(op="media", query="pause" if m.group(1) in ("pause", "post", "pose") else "play")]
    m = re.fullmatch(r"(?:open|click|click on|go to|play) (?:the )?(first|second|third|fourth|fifth|1st|2nd|3rd|4th|5th) "
                     r"(link|video|result)", n)
    if m:
        k = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5}.get(m.group(1)) or int(m.group(1)[0])
        return [P(op="open_link", nth=k, query="video" if m.group(2) == "video" else "link")]
    m = re.fullmatch(r"(?:open|go to|show)(?: the| my)? (?:local disk|disk|drive) ([a-z])|(?:open|go to|show)(?: the| my)? ([a-z]) drive", n)
    if m:
        return [P(op="open_folder", name=(m.group(1) or m.group(2)).upper() + ":")]
    m = re.fullmatch(r"(?:open notepad,? and )?(?:type|write) (.+?)(?: in notepad)?", n)
    if m and ("notepad" in n):
        said = re.search(r"(?:type|write) (.+?)(?: in notepad)?[.!?]?$", s.strip(), re.I)
        return [P(op="write", text=(said.group(1) if said else m.group(1)).strip(" ,."))]
    m = re.fullmatch(r"(?:create|make) (?:a )?(?:new )?folder (?:named |called )?(.+?)(?: on (?:the |my )?desktop)?", n)
    if m:
        said = re.search(r"folder (?:named |called )?(.+?)(?: on (?:the |my )?desktop)?[.!?]?$", s.strip(), re.I)
        return [P(op="create_folder", name=(said.group(1) if said else m.group(1)).strip(" ,.")[:60])]
    m = re.fullmatch(r"(?:open (?:the )?calculator,? and )?(?:calculate|compute|what is|what's) (.+)", n)
    if m and spoken_expression(m.group(1)):
        return [P(op="calculate", expression=spoken_expression(m.group(1)))]
    if re.fullmatch(r"open (?:the )?github,? and (?:navigate|go|take me) to my repositories|open my (?:github )?repositories"
                    r"|(?:go|navigate) to my (?:github )?repositories", n):
        return [P(op="open_site", site=GITHUB_REPOS)]
    m = re.fullmatch(r"switch (?:to|over to) (?:the )?(.+?)(?: window| app)?", n)
    if m:
        return [P(op="switch_to", app=m.group(1))]
    if re.fullmatch(r"take a screenshot(?:,? and save it (?:to|on) (?:the |my )?desktop)?|screenshot", n):
        return [P(op="screenshot")]
    if re.fullmatch(r"minimi[sz]e (?:all|everything)(?: (?:the )?windows)?|show (?:the |my )?desktop", n):
        return [P(op="minimise_all")]
    if re.fullmatch(r"open (?:the )?(?:windows )?settings(?: app)?", n):
        return [P(op="open_settings")]
    m = re.fullmatch(r"(?:open|go to|show|show me) (?:the |my )?(desktop|documents|downloads|pictures)(?: folder)?", n)
    if m:
        return [P(op="open_folder", name=m.group(1).title())]
    steps, goal = split_local(s)
    if steps and not goal:
        return [P(op="open_app", app=st.app) if st.url in (None, "about:blank") else P(op="open_site", site=st.url)
                for st in steps]
    m = re.fullmatch(r"close (?:the |my )?(calculator|calc|notepad|paint|browser|chrome|google chrome|edge|youtube|google)"
                     r"(?: window| app)?", n)
    if m:
        return [P(op="close_window", app={"chrome": "browser", "google chrome": "browser"}.get(m.group(1), m.group(1)))]
    m = re.fullmatch(r"open my ([a-z0-9][a-z0-9 ._-]{1,40}?)(?: file| document| doc)?", n)
    if m and not _is_app_or_site(m.group(1)):
        return [P(op="open_file", query=m.group(1))]
    if re.fullmatch(r"close (?:the|this|that|current|my) (?:window|app)", n):
        return [P(op="close_window", app="this")]
    m = re.fullmatch(r"close (?:the |my |this )?([a-z0-9][a-z0-9 .+-]{1,40}?)(?: window| app)?", n)
    if m and not re.search(r"\b(?:and|then|tabs?)\b", m.group(1)):
        return [P(op="close_window", app=m.group(1))]
    m = re.fullmatch(r"(?:open|launch|start) (?:the |my )?([a-z0-9][a-z0-9 .+-]{1,40})", n)
    if m and not re.search(r"\b(?:and|then|also)\b|,", m.group(1)) and not needs_login(m.group(1)):
        return [P(op="open_app", app=m.group(1))]
    return None


def checklist_item(st: PlanStep) -> Optional[int]:
    """Which demo checklist item (0-14) a step is, or None."""
    op = st.op
    if op == "open_app":
        k = _key(st.app).removeprefix("the ").strip()
        return 0 if OWN_APPS.get(k) == "browser" or "chrome" in k else 9 if k in ("vs code", "vscode", "visual studio code", "code") else None
    if op == "open_site" and st.site == GITHUB_REPOS:
        return 8
    if op == "open_site" and (st.site or "").startswith("https://www.google.com/search"):
        return 7
    return {"play_youtube": 1, "set_volume": 3, "write": 4, "create_folder": 5, "calculate": 6, "search": 7,
            "switch_to": 10, "screenshot": 11, "minimise_all": 12, "open_settings": 13}.get(op)


def needs_more(s: str) -> bool:
    """Does the sentence stop mid-way ('Open Calculator and', 'Create a folder.')? Then wait for the
    rest before acting: an Indian English speaker's pause often splits one command in two."""
    w = text.words(s)
    return bool(w) and (w[-1] in DANGLING or bool(re.fullmatch(r"(?:create|make) (?:a )?(?:new )?folder", " ".join(w))))


def player_button(names: list[str]) -> Optional[str]:
    """The main player's Play/Pause button among a page's buttons: YouTube's player says '(k)';
    otherwise a Pause button (only the playing player has one), else the first Play."""
    cands = [n for n in names if re.fullmatch(r"(Pause|Play)( \(k\)| keyboard shortcut k)?", n)]
    return next((n for n in cands if n.endswith("(k)") or n.endswith("shortcut k")), None) or next((n for n in cands if n == "Pause"), None) \
        or (cands[0] if cands else None)


# ---------- round 5: better hearing ----------

# Speech recognition is biased to these (bench/skydive_asr_compare.py: medium + these keyterms made
# 15 wrong words on the 15 checklist sentences in 2 voices, against 35 for small without them).
SPEECH_KEYTERMS = ["Chrome", "YouTube Music", "Kya Baat Hai", "Harrdy Sandhu", "Notepad", "Sky Dive", "Calculator",
                   "GitHub", "repositories", "VS Code", "screenshot", "Desktop", "Minimise", "Windows Settings",
                   "AI news"]
EAR_OPS = {"calculate", "search", "play_youtube", "write", "create_folder"}
KNOWN_APPS = set(OWN_APPS) | {"vs code", "vscode", "visual studio code", "code", "file explorer", "explorer", "word",
                              "excel", "powerpoint", "snipping tool", "camera", "photos", "clock", "calendar"}
_HEARD = re.compile(r'"heard"\s*:\s*"((?:[^"\\]|\\.)*)"')


def needs_ears(steps: Optional[list[PlanStep]]) -> bool:
    """Steps whose words matter (numbers, queries, typed text, names, unknown apps): Gemini must
    hear the audio itself, the transcript is not enough."""
    for st in steps or []:
        if st.op in EAR_OPS:
            return True
        if st.op == "open_app" and _key(st.app).removeprefix("the ").strip() not in KNOWN_APPS:
            return True
        if st.op == "open_site" and any((st.site or "").startswith(u.split("{")[0]) for u in SITE_SEARCH.values()):
            return True
    return False


def partial_heard(buf: str) -> Optional[str]:
    """The 'heard' field of a partly streamed intent, once it is complete."""
    m = _HEARD.search(buf)
    return json.loads(f'"{m.group(1)}"') if m else None


# Fixed commands a misheard sentence may snap to. Nothing that closes or creates something
# (close_window, Notepad's new file, folders, screenshots) and nothing with words that matter.
FIXED = ("open google chrome", "open chrome", "open youtube music", "open youtube", "open google", "open calculator",
         "open vs code", "switch to chrome", "minimise all windows", "open windows settings",
         "open github and navigate to my repositories")
FUZZY_MIN, SOUND_MIN = 0.85, 0.9  # spelling, sound ("open github" must not become "open youtube")
_NO_GUESS = re.compile(r"^(?:please )?(?:close|quit|exit|create|make|take|write|type|save|delete|new)\b")


def sound_key(s: str) -> str:
    """A rough sound spelling: c/k/q -> k, ph -> f, z -> s, no h, no vowels after a word's first
    letter, no doubled letters. 'swich to krome' and 'switch to chrome' come out the same."""
    out = []
    for w in text.words(s):
        w = w.replace("ph", "f").replace("h", "").replace("q", "k").replace("c", "k").replace("z", "s")
        w = (w[:1] + re.sub(r"[aeiouy]", "", w[1:])) if w else w
        out.append(re.sub(r"(.)\1+", r"\1", w))
    return " ".join(out)


def fuzzy_command(s: str, fixed: tuple[str, ...] = FIXED) -> Optional[str]:
    """The one fixed command this text is very close to in spelling or sound, else None (none, or
    two or more close: the planner decides). Never a guess for closing or creating something."""
    n = " ".join(text.words(s))
    if not n or _NO_GUESS.match(n):
        return None
    k = sound_key(n)
    close = [f for f in fixed if SequenceMatcher(None, n, f).ratio() >= FUZZY_MIN
             or SequenceMatcher(None, k, sound_key(f)).ratio() >= SOUND_MIN]
    return close[0] if len(close) == 1 else None



_REDO = re.compile(r"^\s*(?:no|nope|wrong|not that|sorry|actually)\b[\s,.!:;-]*(.*)$", re.I | re.S)


def redo_tail(s: str) -> Optional[str]:
    """'No, I said 125' / 'wrong, I meant AI news' / 'not that, play ...' -> what follows, else None."""
    m = _REDO.match(s or "")
    tail = m.group(1).strip(" ,.!?") if m else ""
    return tail if 0 < len(text.words(tail)) <= MAX_WORDS else None  # long = lyrics or chatter


def redo_text(prev: str, new: str) -> str:
    """The last command again with the spoken correction: a whole new command as it is, otherwise
    the previous command plus 'Correction: ...' for the planner to apply."""
    tail = redo_tail(new) or ""
    if is_command(tail):
        return tail
    return f"{prev.strip().rstrip('.!?')}. Correction: {tail}"


def checklist_mismatch(item: int, st: PlanStep) -> Optional[str]:
    """Does this step do what the checklist item itself says? None = yes (or nothing to compare),
    else why not: item 5 types 'Hello Sky Dive', item 7 gives 6000, item 8 searches AI news."""
    if item == 4 and st.op == "write":
        if re.sub(r"[^a-z0-9]", "", (st.text or "").lower()) != "helloskydive":
            return f"typed {st.text!r}, the checklist says 'Hello Sky Dive'"
    elif item == 6 and st.op == "calculate":
        v = calc_value(st.expression or "")
        if v != "6000":
            return f"{st.expression} = {v}, the checklist needs 6000"
    elif item == 7:
        from urllib.parse import parse_qs, urlparse
        q = st.query if st.op == "search" else " ".join(parse_qs(urlparse(st.site or "").query).get("q", []))
        w = text.words(q or "")
        if "ai" not in w and "artificial intelligence" not in " ".join(w):
            return f"searched {q!r}, the checklist says AI news"
    return None



# ---------- round 6: --full-access (off by default) ----------

# Normal browser and Windows shortcuts: new / next / previous / reopened tab, close tab, back,
# forward, refresh, address bar, find, Start menu. Never Shift+Delete (permanent delete).
FULL_KEYS = {tuple(sorted(c.split("+"))) for c in (
    "ctrl+t", "ctrl+shift+t", "ctrl+tab", "ctrl+shift+tab", "ctrl+w", "alt+left", "alt+right", "f5", "ctrl+r",
    "ctrl+l", "ctrl+f", "win", "ctrl+a", "ctrl+c", "ctrl+v", "ctrl+x", "ctrl+z", "pageup", "pagedown")}
FOLDERS = {"desktop": "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}", "documents": "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}",
           "downloads": "{374DE290-123F-4565-9164-39C4925E467B}", "pictures": "{33E28130-4E1E-4676-835A-98395C3BC3BB}"}
LOGIN_NOTE = "please log in yourself"
# Never screenshot these for Gemini: password managers, banking, email and chat.
_PRIVATE = re.compile(r"1password|bitwarden|lastpass|keepass|dashlane|keeper|enpass|password|\bbank|netbanking|"
                      r"paypal|paytm|phonepe|gmail|outlook|inbox|\bmail\b|thunderbird|whatsapp|telegram|signal|"
                      r"slack|teams|discord|messenger|skype|wechat|instagram|facebook", re.I)


def key_combo(key: Optional[str]) -> tuple:
    return tuple(sorted(k.strip() for k in (key or "").lower().split("+") if k.strip()))


def login_note(st: PlanStep) -> Optional[str]:
    """With --full-access a login site or app is opened; then the user logs in, never the agent."""
    name = st.site if st.op in ("open_site", "search") else st.app if st.op == "open_app" else None
    return LOGIN_NOTE if name and needs_login(name) else None


def private_window(title: str, exe: str) -> bool:
    return bool(_PRIVATE.search(title or "") or _PRIVATE.search(exe or ""))


def needs_confirm(st: PlanStep, own: bool) -> bool:
    """Closing a window the agent did not open needs a spoken 'confirm' (screen text never counts)."""
    return st.op == "close_window" and not own



_OPENING = re.compile(r"^\s*(?:(?:okay|ok|so|now|then|and|hey|alright|right now|please|just)\b[\s,]*)*"
                      r"(?:(?:i want you to|i would like you to|i'd like you to|i want to|can you|could you|would you|"
                      r"will you|you can|please|just)\b[\s,]*)*", re.I)
_I_SAID = re.compile(r"^\s*(?:(?:i )?said|i say|i told you)\b[\s,:]*", re.I)
_COPEN = re.compile(r"^\s*c[oa]p[ei]n\b", re.I)  # medium model: 'Copen Google Chrome' for 'Open ...'
_WRITE = re.compile(r"(^|\b(?:and|then)\s+|,\s*)(?:drive to|drive|right|rite)\s+(?!click)", re.I)


def fix_words(s: str) -> str:
    """Words the recogniser often gets wrong for this user, fixed before anything else:
    'notebook' = Notepad, 'drive to' / 'right' at the start of a command = write, a leading 'I said'."""
    s = _COPEN.sub("open", _I_SAID.sub("", s or ""))
    s = _OPENING.sub("", s)
    s = re.sub(r"\bnote ?book\b", "Notepad", s, flags=re.I)
    return _WRITE.sub(lambda m: m.group(1) + "write ", s)



def player_want(goal: str) -> Optional[str]:
    """'Play the song' -> 'Play', 'Pause the song' (also heard 'post a song') -> 'Pause', else None."""
    w = set(text.words(goal))
    if w & {"pause", "post", "pose", "paws", "pours", "hold"}:
        return "Pause"
    if w & {"play", "resume", "unpause", "continue", "start"}:
        return "Play"
    return None



# ---------- round 7: instant commands, files, closing named apps, my browser ----------

DOC_EXT = {".pdf", ".doc", ".docx", ".txt", ".rtf", ".odt", ".xls", ".xlsx", ".csv", ".ppt", ".pptx", ".md",
           ".png", ".jpg", ".jpeg"}  # opened with their normal app; never programs or scripts
_SAID_KEYS = {"enter": ("enter", "return"), "tab": ("tab",), "space": ("space",), "backspace": ("backspace",),
              "delete": ("delete",), "up": ("up",), "down": ("down",), "left": ("left",), "right": ("right",),
              "home": ("home",), "end": ("end",), "escape": ("escape", "esc")}
_BANKING = re.compile(r"bank|netbanking|pay\b|payment|paypal|paytm|phonepe|gpay|google pay|upi|credit card|wallet", re.I)
_PROGID = {"chrome": "chrome.exe", "msedge": "msedge.exe", "firefox": "firefox.exe", "brave": "brave.exe",
           "opera": "opera.exe", "vivaldi": "vivaldi.exe"}


def key_was_said(key: Optional[str], transcript: str) -> bool:
    """Plain keys (Tab, Enter, arrows...) only when the user named them: never a guess to reach a
    link. Shortcuts the user described ('new tab' = Ctrl+T) and player keys are fine."""
    combo = key_combo(key)
    if len(combo) != 1 or combo[0] not in _SAID_KEYS:
        return True
    return any(w in text.words(transcript) for w in _SAID_KEYS[combo[0]])


def folder_target(name: Optional[str]) -> Optional[str]:
    """A folder to view: a known user folder, a drive ('D:') or a full path. Never '..'."""
    n = (name or "").strip()
    if not n or ".." in n:
        return None
    if _key(n) in FOLDERS:
        return _key(n)
    if re.fullmatch(r"[A-Za-z]:\\?", n):
        return n[0].upper() + ":\\"
    if re.fullmatch(r"[A-Za-z]:\\[^<>\"|?*]{1,200}", n):
        return n
    return None


def _is_app_or_site(name: str) -> bool:
    k = _key(name).removeprefix("the ").strip()
    return (k in KNOWN_APPS or k in OPEN_SITES or k in FOLDERS or needs_login(k)
            or bool(re.search(r"\b(?:repositories|browser|app|website|site)\b", k)))


def close_needs_confirm(own: bool, matches: int, unsaved: bool) -> bool:
    """A window the agent opened: never. Another app the user named: only if several windows match
    or it shows unsaved work."""
    return not own and (matches != 1 or unsaved)


def find_file(query: str, roots: list, limit: int = 20000):
    """The newest document whose name has all the spoken words, in these folders (and below)."""
    import os
    want = [w for w in text.words(query) if w not in ("my", "the", "a", "file", "document")]
    if not want:
        return None
    best, n = None, 0
    for root in roots:
        for d, dirs, files in os.walk(root):
            dirs[:] = [x for x in dirs if not x.startswith(".") and x.lower() not in ("node_modules", "appdata")]
            for f in files:
                n += 1
                if n > limit:
                    return best
                low = f.lower()
                ext = os.path.splitext(low)[1]
                if ext in DOC_EXT and all(w in low for w in want):
                    pth = os.path.join(d, f)
                    t = os.path.getmtime(pth)
                    if best is None or t > best[0]:
                        best = (t, pth)
    from pathlib import Path
    return Path(best[1]) if best else None


def my_browser_site_ok(name: str) -> bool:
    """--my-browser: the user's logged-in browser, but never banking or payments."""
    return not _BANKING.search(name or "")


def progid_exe(progid: str) -> Optional[str]:
    k = (progid or "").lower()
    return next((exe for key, exe in _PROGID.items() if k.startswith(key)), None)
