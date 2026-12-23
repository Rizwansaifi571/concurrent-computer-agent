"""Sequential baseline (Approach A): final transcript -> frame -> Gemini -> checks -> action -> verify.

Every stage waits for the previous one. It uses the same modules as the concurrent agent will
(capture, speech, Gemini adapter, executor, safety), so a benchmark compares orchestration only.

Safety at this stage: act only inside our own test window; send Gemini a crop of that window
(after checking nothing else covers it); emergency stop by hotkey Ctrl+Alt+X, cursor in the
top-left corner, or a spoken "stop"/"cancel".
"""
from __future__ import annotations

import asyncio
import threading
import uuid
from pathlib import Path
from typing import Optional

from . import text, winapi
from .asr import SpeechListener, TranscriptEvent
from .capture import FrameSource, crop_bgr, encode_jpeg
from .config import Settings, load_api_key
from .events import EventLog, now_ns
from .execute import Executor, TargetWindow
from .llm import Planner
from .pipeline import DONE, act, hold_for_words, ms, plan_final, resolve_instruction, take_shot
from .safety import EStop


class Agent:
    """Shared resources for one run: capture, speech, Gemini client, executor, emergency stop."""

    def __init__(self, settings: Settings, log: EventLog, strict_expiry: bool = False):
        self.s, self.log, self.strict_expiry = settings, log, strict_expiry
        self.estop = EStop(winapi.cursor_pos, lambda: winapi.virtual_rect()[:2])
        self._selftest = False
        self._estop_logged = threading.Event()
        self.estop.on_trigger = self._on_estop
        self.hotkey = winapi.HotkeyThread(lambda: self.estop.trigger("hotkey Ctrl+Alt+X"))
        self.capture = FrameSource()
        self.executor = Executor(self.estop)
        self.planner = Planner(settings, load_api_key(), log)
        self.listener = SpeechListener(self._on_event, settings.asr_arch, settings.asr_update_interval,
                                       dict(settings.asr_options))
        self._q: Optional[asyncio.Queue] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self.requests = 0
        self.revalidations = 0        # actions on a frame older than expiry_ms that passed the re-check
        self.pending_confirm: Optional[tuple[str, int]] = None  # (instruction, t_ns) awaiting 'confirm'
        self.names_fn = None          # () -> list of visible control names, or None if unknown
        self.executing = False        # True while input is being sent: nothing may cancel then

    def visible_names(self) -> Optional[list[str]]:
        return self.names_fn() if self.names_fn else None

    def _on_event(self, ev: TranscriptEvent) -> None:  # called on the speech thread
        if self._loop and self._q:
            self._loop.call_soon_threadsafe(self._q.put_nowait, ev)

    def _on_estop(self, reason: str) -> None:  # any thread; the stop is already latched
        self.log.emit("estop", reason=reason, selftest=self._selftest)
        self._estop_logged.set()

    async def start(self) -> None:
        self._loop, self._q = asyncio.get_running_loop(), asyncio.Queue()
        self.hotkey.start()
        self.hotkey.ready.wait(2)
        if not self.hotkey.registered:
            raise RuntimeError("could not register the emergency-stop hotkey Ctrl+Alt+X")
        # Self-test: a WM_HOTKEY delivered to the hotkey thread must latch the stop.
        self._selftest = True
        self._estop_logged.clear()
        self.hotkey.post_test_hotkey()
        for _ in range(50):
            if self.estop.check():
                break
            await asyncio.sleep(0.02)
        if not self.estop.check():
            raise RuntimeError("emergency stop self-test failed")
        await asyncio.to_thread(self._estop_logged.wait, 2)  # logged as the self-test before re-arming
        self.estop.rearm()
        self._selftest = False
        self.capture.start()
        self.log.emit("agent_ready", estop_selftest="passed", hotkey="Ctrl+Alt+X")

    async def close(self) -> None:
        self.listener.stop()
        self.capture.stop()
        self.hotkey.stop()
        self.executor.shutdown()
        await self.planner.aclose()

    async def warm(self, win: TargetWindow) -> None:
        """One real call so both architectures start with a warm connection (counts as a request)."""
        frame = self.capture.latest()
        bgr, _ = crop_bgr(frame, win.rect())
        self.requests += 1
        res = await self.planner.plan(encode_jpeg(bgr, self.s.jpeg_quality), "noop: warm-up, return noop", {})
        self.log.emit("warmup", total_ms=res.total_ms, error=res.error)

    def drain_newer(self, final: TranscriptEvent) -> list[TranscriptEvent]:
        return newer_events(self, final)


# ---- transcript events after the final we act on (sequential side of the shared rules) ----

def _seen(agent) -> list[TranscriptEvent]:
    s = getattr(agent, "_seen", None)
    if s is None:
        s = agent._seen = []
    return s


def _pull(agent) -> None:
    """Move queued transcript events into agent._seen, logging them."""
    seen, tr = _seen(agent), getattr(agent, "_tr", None)
    while not agent._q.empty():
        ev = agent._q.get_nowait()
        seen.append(ev)
        if tr is not None:
            agent.log.emit("asr_final" if ev.final else "asr_partial", utt=ev.utt_id, rev=ev.rev, text=ev.text,
                           t_event_ns=ev.t_ns, **tr)


def newer_events(agent, final: TranscriptEvent) -> list[TranscriptEvent]:
    """Newer events that make the pending action stale. Shared rule (text.supersedes, also used by the
    concurrent agent): a new command or a stop; plus the start of a continuation (text.is_continuation)."""
    _pull(agent)
    return [e for e in _seen(agent) if e.utt_id != final.utt_id and e.t_ns >= final.t_ns
            and (text.supersedes(e.text) or text.is_continuation(e.text))]


def _continuation(agent, final: TranscriptEvent) -> Optional[int]:
    """Utterance id of new speech that starts within CONT_WINDOW_S of `final` with a continuation word."""
    first: dict[int, int] = {}
    for e in _seen(agent):
        if e.utt_id != final.utt_id and e.t_ns >= final.t_ns:
            first.setdefault(e.utt_id, e.t_ns)
    for e in _seen(agent):
        if e.utt_id in first and first[e.utt_id] - final.t_ns <= text.CONT_WINDOW_S * 1e9 and text.is_continuation(e.text):
            return e.utt_id
    return None


def _undecided(agent, final: TranscriptEvent) -> bool:
    """New speech after `final` has started but has no words yet."""
    _pull(agent)
    has_words: dict[int, bool] = {}
    for e in _seen(agent):
        if e.utt_id != final.utt_id and e.t_ns >= final.t_ns:
            has_words[e.utt_id] = has_words.get(e.utt_id, False) or bool(text.words(e.text))
    return not all(has_words.values())


async def _final_of(agent, utt_id: Optional[int], timeout_s: float) -> Optional[TranscriptEvent]:
    """The final transcript of utterance utt_id (None = the first final), or None after timeout_s."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    while True:
        _pull(agent)
        for e in _seen(agent):
            if e.final and (utt_id is None or e.utt_id == utt_id):
                return e
        if loop.time() > deadline:
            return None
        await asyncio.sleep(0.02)


async def run_command(agent: Agent, wav: Path, win: TargetWindow, case: str) -> dict:
    s, log = agent.s, agent.log
    tr = {"case": case, "cmd": uuid.uuid4().hex[:8]}
    r: dict = {"case": case, "wav": getattr(wav, "name", str(wav)), "status": None, "code": None, "requests": 0}
    log.emit("cmd_start", wav=str(wav), **tr)
    assert agent._q is not None
    while not agent._q.empty():
        agent._q.get_nowait()
    agent._seen, agent._tr = [], tr

    # 1. Speech: wait for the final transcript
    info = agent.listener.replay_wav(wav)
    final = await _final_of(agent, None, 20)
    if final is None:
        r.update(status="FAILED", code="NO_FINAL_TRANSCRIPT")
        return await _finish(agent, r, info, tr)
    r["transcript"], r["t_final_ns"] = final.text, final.t_ns
    said, cur = final.text, final

    while True:
        # Stop / confirm rules; a destructive target is only clicked after a separate, later "confirm"
        # (within 10 s), and the original instruction is then re-planned on a fresh frame.
        instruction, confirmed, stop = resolve_instruction(agent, said)
        if stop:
            r.update(status=stop[0], code=stop[1])
            break
        if confirmed:
            r["confirmed_instruction"] = instruction

        # Frame -> Gemini -> checks -> act -> verify; re-infer once on a fresh frame if the target moved
        for attempt in (1, 2):
            shot, rejected = await take_shot(agent, win)
            if rejected:
                r.update(status="REJECTED", code=rejected.code, reason=rejected.reason)
                break
            r["requests"] += 1
            if attempt == 2:
                r["reinferred"] = True
            r.setdefault("t_call_used_ns", now_ns())
            res = await plan_final(agent, win, shot, instruction, tr, "final")
            if await act(agent, win, shot, res, cur.utt_id, cur.rev, instruction, confirmed, tr, r, attempt,
                         stale=lambda: newer_events(agent, cur),
                         hold=lambda: hold_for_words(lambda: _undecided(agent, cur))) == DONE:
                break

        # Continuation rule: the user went on with a correction or stop before anything was executed.
        cont = _continuation(agent, cur) if r.get("code") == "STALE_REV" and not r.get("continued") else None
        if cont is None:
            break
        nxt = await _final_of(agent, cont, 10)
        if nxt is None:
            break
        said = text.join_continuation(said, nxt.text)
        log.emit("continuation", text=nxt.text, joined=said, **tr)
        for k in ("status", "code", "reason", "newer", "t_call_used_ns", "t_frame_first_ns", "t_model_done_first_ns",
                  "t_exec_start_ns"):
            r.pop(k, None)
        r.update(continued=True, first_transcript=final.text, transcript=said, t_final_ns=nxt.t_ns)
        cur = nxt
    return await _finish(agent, r, info, tr)


async def _finish(agent: Agent, r: dict, info, tr: dict) -> dict:
    # The replay must finish before the speech-end estimate is known; wait without blocking the loop.
    await asyncio.to_thread(info.done.wait, 30)
    se = info.speech_end_ns
    r["speech_end_est_ns"] = se
    r["F_est_ms"] = ms(se, r.get("t_final_ns"))
    r["E2E_est_ms"] = ms(se, r.get("t_exec_done_ns"))  # speech end (energy estimate) -> SendInput done
    agent.log.emit("cmd_done", **{k: v for k, v in r.items() if k not in ("case",)}, **tr)
    return r

