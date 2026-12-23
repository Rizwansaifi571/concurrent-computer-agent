"""Concurrent agent (Approach B): OBSERVE, LISTEN, INFER and EXECUTE run at the same time.

It reuses the same capture, speech, Gemini, safety and executor modules and the shared steps in
pipeline.py; only the orchestration differs from baseline.py.

OBSERVE  Observer thread: newest frame only (FrameSource keeps one slot), a 64x36 grey thumbnail
         diff for last_change_ns, and the list of visible control names from UI Automation.
         No model calls.
LISTEN   SpeechListener thread -> TranscriptEvent(utt_id, rev, text, final) -> Orchestrator.feed.
INFER    A partial with an action and a known target starts a speculative call (at most 3 per
         utterance, one in flight). A change of meaning cancels it. Correction or stop words
         cancel it and wait for the final transcript. On the final transcript a matching
         speculation is used (or awaited); otherwise it is cancelled and a fresh call starts.
EXECUTE  Never before the final transcript. Checks revision, screen patch, control name, window,
         policy and the stop flag (pipeline.act); a moved target is re-inferred once on a fresh
         frame. A new instruction cancels anything not yet executed.
"""
from __future__ import annotations

import asyncio
import threading
import uuid
from dataclasses import dataclass, field
from typing import Callable, Optional

import cv2
import numpy as np

from . import text
from .events import now_ns
from .pipeline import (DONE, Shot, act, fast_path_target, hold_for_words, infer, plan_final, resolve_instruction,
                       take_shot)

MAX_SPEC = 3
# Input tokens of one crop request, measured in the synthetic runs (usage.in_tok 440-442). Used only
# to ESTIMATE what cancelled calls may cost; the API does not report usage for a cancelled stream.
EST_INPUT_TOKENS = 440


class Observer(threading.Thread):
    """OBSERVE loop: cheap change detection and a fresh control list, never a model call."""

    def __init__(self, capture, names_fn: Callable[[], list[str]], thread_init: Optional[Callable] = None,
                 period_s: float = 0.05, names_every_s: float = 0.25, change_px: int = 2, level: int = 16):
        super().__init__(daemon=True, name="observe")
        self.capture, self.names_fn, self.thread_init = capture, names_fn, thread_init
        self.period_s, self.names_every_s = period_s, names_every_s
        # Screen capture has no sensor noise, so a few thumbnail pixels moving by more than
        # `level` grey levels is a real change (a mean over the thumbnail misses small ones).
        self.change_px, self.level = change_px, level
        self.last_change_ns = 0
        self.changes = 0
        self.frames_seen = 0
        self._names: list[str] = []
        self._lock = threading.Lock()
        self._halt = threading.Event()  # not _stop: that name is used by threading.Thread

    @property
    def names(self) -> list[str]:
        with self._lock:
            return list(self._names)

    def run(self) -> None:
        keep = self.thread_init() if self.thread_init else None  # noqa: F841 (UIA COM init lives here)
        prev, last_seq, last_names = None, -1, 0.0
        while not self._halt.wait(self.period_s):
            f = self.capture.latest()
            if f is not None and f.seq != last_seq:
                last_seq = f.seq
                self.frames_seen += 1
                g = cv2.resize(cv2.cvtColor(f.bgra, cv2.COLOR_BGRA2GRAY), (64, 36), interpolation=cv2.INTER_AREA)
                thumb = g.astype(np.int16)
                if prev is not None and int((np.abs(thumb - prev) > self.level).sum()) >= self.change_px:
                    self.last_change_ns, self.changes = f.captured_ns, self.changes + 1
                prev = thumb
            t = now_ns() / 1e9
            if t - last_names >= self.names_every_s:
                last_names = t
                try:
                    names = self.names_fn()
                    with self._lock:
                        self._names = names
                except Exception:  # a window closing mid-walk; keep the last list
                    pass

    def stop(self) -> None:
        self._halt.set()


def signature(cmd: text.Command, said: str, names: list[str]) -> Optional[tuple]:
    """What a partial means, for speculation: (kind, target). None = nothing to speculate on.
    Typing is never speculated: the text is not known until the final transcript."""
    if cmd.stop:
        return None
    if cmd.kind in ("click", "double_click", "move"):
        name = text.last_named(said, names)
        return (cmd.kind, name) if name else None
    if cmd.kind == "scroll" and cmd.direction:
        return ("scroll", cmd.direction)
    if cmd.kind == "key" and cmd.keys:
        return ("key", cmd.keys)
    return None


@dataclass
class Spec:
    text: str
    sig: tuple
    task: asyncio.Task
    t_start_ns: int


@dataclass
class Utt:
    utt_id: int
    r: dict = field(default_factory=dict)
    spec: Optional[Spec] = None
    started: int = 0
    cancelled: int = 0
    wasted: int = 0
    spec_starts: list = field(default_factory=list)
    final_task: Optional[asyncio.Task] = None
    done: bool = False
    t_first_ns: int = 0
    final_t_ns: Optional[int] = None
    has_words: bool = False
    cont_of: Optional["Utt"] = None   # continuation rule: the earlier utterance this one corrects


class Orchestrator:
    """INFER and EXECUTE for one window. feed() must be called on the event loop."""

    def __init__(self, ctx, win, names: Callable[[], list[str]], case: str = ""):
        self.ctx, self.win, self.names, self.case = ctx, win, names, case
        self.utts: dict[int, Utt] = {}
        self.cur: Optional[Utt] = None
        self.results: list[dict] = []
        self.result_event = asyncio.Event()
        self.last_final: Optional[Utt] = None

    # ---- LISTEN -> INFER ----

    def feed(self, ev) -> None:
        log = self.ctx.log
        if ev.utt_id not in self.utts:
            self.utts[ev.utt_id] = Utt(ev.utt_id, t_first_ns=ev.t_ns)
        u = self.cur = self.utts[ev.utt_id]
        u.has_words = u.has_words or bool(text.words(ev.text))
        cmd = text.parse_command(ev.text)
        prev = self.last_final
        if (prev is not None and prev is not u and u.cont_of is None and not prev.done
                and not prev.r.get("exec_started") and prev.final_t_ns is not None
                and u.t_first_ns - prev.final_t_ns <= text.CONT_WINDOW_S * 1e9 and text.is_continuation(ev.text)):
            u.cont_of = prev  # continuation rule: join, cancel what the earlier part started
            log.emit("continuation", text=ev.text, joins=prev.r.get("transcript"), **self._tr(u))
            self._cancel_command(prev, "CONTINUED")
        elif text.supersedes(ev.text):  # shared stale rule: a new command or stop cancels older, unexecuted ones
            for old in list(self.utts.values()):
                if old is not u and old is not u.cont_of and not old.done:
                    self._cancel_command(old, "NEW_INSTRUCTION")
        if ev.final:
            u.final_t_ns = ev.t_ns
            self.last_final = u
            if u.final_task is None:
                u.final_task = asyncio.create_task(self._on_final(u, ev))
            return
        if cmd.stop or text.has_correction(ev.text):
            self._cancel_spec(u, "stop" if cmd.stop else "correction")
            return
        names = self.names()
        sig = signature(cmd, ev.text, names)
        if sig is None:
            return
        if self.ctx.s.fast_path and fast_path_target(ev.text, [{"name": n, "enabled": True} for n in names]):
            return  # fast-path mode: this click will not need the model, so do not speculate
        if u.spec and u.spec.sig != sig:
            self._cancel_spec(u, "meaning_changed")
        if u.spec is None and u.started < MAX_SPEC and not self.ctx.estop.check():
            u.started += 1
            t = now_ns()
            u.spec_starts.append(t)
            tr = self._tr(u)
            task = asyncio.create_task(self._spec_job(ev.text, tr))
            u.spec = Spec(ev.text, sig, task, t)
            log.emit("spec_start", n=u.started, text=ev.text, sig=list(map(str, sig)), rev=ev.rev, **tr)

    async def _spec_job(self, said: str, tr: dict):
        shot, rejected = await take_shot(self.ctx, self.win)
        if rejected:
            return None, rejected
        return shot, await infer(self.ctx, shot, said, tr, "spec")

    def _cancel_spec(self, u: Utt, reason: str) -> None:
        if not u.spec:
            return
        sp, u.spec = u.spec, None
        running = not sp.task.done()
        if running:
            sp.task.cancel()
            u.cancelled += 1
        u.wasted += 1
        self.ctx.log.emit("spec_cancel" if running else "spec_wasted", reason=reason, text=sp.text,
                          est_input_tokens=EST_INPUT_TOKENS, est_note="estimated, not billed data", **self._tr(u))

    def _cancel_command(self, u: Utt, code: str) -> None:
        if u.r.get("exec_started"):
            return  # input may already be on its way: let it finish
        self._cancel_spec(u, "new_instruction")
        if u.final_task is None:
            u.done = True  # never reached a final transcript: nothing left to run
        elif not u.final_task.done():
            u.r.update(status="CANCELLED", code=code)
            u.final_task.cancel()

    def _undecided(self, u: Utt) -> bool:
        """New speech after u has started but has no words yet (continuation rule hold)."""
        return any(v.utt_id > u.utt_id and not v.has_words for v in self.utts.values())

    def _tr(self, u: Utt) -> dict:
        return {"case": self.case, "utt": u.utt_id, "arch": "concurrent"}

    # ---- final transcript -> EXECUTE ----

    async def _on_final(self, u: Utt, final) -> None:
        ctx, r, tr = self.ctx, u.r, {**self._tr(u), "cmd": uuid.uuid4().hex[:8]}
        said = final.text
        if u.cont_of is not None:
            first = u.cont_of.r.get("transcript") or ""
            said = text.join_continuation(first, final.text)
            r.update(continued=True, first_transcript=first)
        r.update(case=self.case, arch="concurrent", transcript=said, t_final_ns=final.t_ns, requests_before=ctx.requests)
        hold = lambda: hold_for_words(lambda: self._undecided(u))  # noqa: E731
        try:
            instruction, confirmed, stop = resolve_instruction(ctx, said)
            if stop:
                self._cancel_spec(u, "stop")
                r.update(status=stop[0], code=stop[1])
                return
            sig = signature(text.parse_command(instruction), instruction, self.names())
            if ctx.s.fast_path and fast_path_target(
                    instruction, await ctx.executor.call(ctx.executor.visible_controls, self.win)):
                self._cancel_spec(u, "fast_path")  # plan_final below takes the fast path
            sp = u.spec
            shot: Optional[Shot] = None
            res = None
            if sp and not confirmed and sig == sp.sig and text.speculation_matches(sp.text, said):
                ctx.log.emit("spec_match", text=sp.text, final=said, waiting=not sp.task.done(), **tr)
                r.update(spec_used=True, spec_waited=not sp.task.done(), t_call_used_ns=sp.t_start_ns)
                u.spec = None
                shot, res = await sp.task
            else:
                self._cancel_spec(u, "final_mismatch")
            if shot is None:  # no usable speculation: fresh call on the final transcript
                shot, rejected = await take_shot(ctx, self.win)
                if rejected:
                    r.update(status="REJECTED", code=rejected.code, reason=rejected.reason)
                    return
                r["t_call_used_ns"] = now_ns()
                res = await plan_final(ctx, self.win, shot, instruction, tr, "final")
            for attempt in (1, 2):
                if await act(ctx, self.win, shot, res, u.utt_id, final.rev, instruction, confirmed, tr, r,
                             attempt, stale=lambda: [], on_exec=lambda: r.update(exec_started=True), hold=hold) == DONE:
                    break
                if attempt == 2:
                    break
                shot, rejected = await take_shot(ctx, self.win)  # target moved: one re-infer, fresh frame
                if rejected:
                    r.update(status="REJECTED", code=rejected.code, reason=rejected.reason)
                    break
                r["reinferred"] = True
                res = await plan_final(ctx, self.win, shot, instruction, tr, "reinfer")
        except asyncio.CancelledError:
            r.setdefault("status", "CANCELLED")
        except Exception as e:  # never lose a command silently: report it as a failure
            r.update(status="FAILED", code="INTERNAL_ERROR", detail=repr(e)[:300])
        finally:
            u.done = True
            parts = [u] + ([u.cont_of] if u.cont_of is not None else [])
            starts = sorted(t for p in parts for t in p.spec_starts)
            r.update(spec_started=sum(p.started for p in parts), spec_cancelled=sum(p.cancelled for p in parts),
                     spec_wasted=sum(p.wasted for p in parts), t_spec_first_ns=starts[0] if starts else None,
                     requests=ctx.requests - r.pop("requests_before", ctx.requests),
                     est_wasted_input_tokens=sum(p.wasted for p in parts) * EST_INPUT_TOKENS)
            if r.get("code") == "CONTINUED":  # joined into a later utterance: that one reports the result
                ctx.log.emit("cmd_continued", **{k: v for k, v in r.items() if k not in tr}, **tr)
            else:
                ctx.log.emit("cmd_result", **{k: v for k, v in r.items() if k not in tr}, **tr)
                self.results.append(r)
                self.result_event.set()
