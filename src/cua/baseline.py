"""Sequential baseline (Approach A): final transcript -> frame -> Gemini -> checks -> action -> verify.

Every stage waits for the previous one. It uses the same modules as the concurrent agent will
(capture, speech, Gemini adapter, executor, safety), so a benchmark compares orchestration only.

Safety at this stage: act only inside our own test window; send Gemini a crop of that window
(after checking nothing else covers it); emergency stop by hotkey Ctrl+Alt+X, cursor in the
top-left corner, or a spoken "stop"/"cancel".
"""
from __future__ import annotations

import asyncio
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
from .pipeline import DONE, act, ms, plan_final, resolve_instruction, take_shot
from .safety import EStop


class Agent:
    """Shared resources for one run: capture, speech, Gemini client, executor, emergency stop."""

    def __init__(self, settings: Settings, log: EventLog, strict_expiry: bool = False):
        self.s, self.log, self.strict_expiry = settings, log, strict_expiry
        self.estop = EStop(winapi.cursor_pos, lambda: winapi.virtual_rect()[:2])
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

    async def start(self) -> None:
        self._loop, self._q = asyncio.get_running_loop(), asyncio.Queue()
        self.hotkey.start()
        self.hotkey.ready.wait(2)
        if not self.hotkey.registered:
            raise RuntimeError("could not register the emergency-stop hotkey Ctrl+Alt+X")
        # Self-test: a WM_HOTKEY delivered to the hotkey thread must latch the stop.
        self.hotkey.post_test_hotkey()
        for _ in range(50):
            if self.estop.check():
                break
            await asyncio.sleep(0.02)
        if not self.estop.check():
            raise RuntimeError("emergency stop self-test failed")
        self.estop.rearm()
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
        """Newer transcript events that make the pending action stale: by the shared rule
        (text.supersedes, also used by the concurrent agent) only a new command or a stop counts."""
        out = []
        assert self._q is not None
        while not self._q.empty():
            ev = self._q.get_nowait()
            if (ev.utt_id, ev.rev) != (final.utt_id, final.rev) and text.supersedes(ev.text):
                out.append(ev)
        return out


async def run_command(agent: Agent, wav: Path, win: TargetWindow, case: str) -> dict:
    s, log = agent.s, agent.log
    tr = {"case": case, "cmd": uuid.uuid4().hex[:8]}
    r: dict = {"case": case, "wav": wav.name, "status": None, "code": None, "requests": 0}
    log.emit("cmd_start", wav=str(wav), **tr)
    assert agent._q is not None
    while not agent._q.empty():
        agent._q.get_nowait()

    # 1. Speech: wait for the final transcript
    info = agent.listener.replay_wav(wav)
    final: Optional[TranscriptEvent] = None
    try:
        while final is None:
            ev = await asyncio.wait_for(agent._q.get(), timeout=20)
            log.emit("asr_final" if ev.final else "asr_partial", utt=ev.utt_id, rev=ev.rev, text=ev.text,
                     t_event_ns=ev.t_ns, **tr)
            if ev.final:
                final = ev
    except TimeoutError:
        r.update(status="FAILED", code="NO_FINAL_TRANSCRIPT")
    if final is None:
        return await _finish(agent, r, info, tr)
    r["transcript"], r["t_final_ns"] = final.text, final.t_ns

    # Stop / confirm rules; a destructive target is only clicked after a separate, later "confirm"
    # (within 10 s), and the original instruction is then re-planned on a fresh frame.
    instruction, confirmed, stop = resolve_instruction(agent, final.text)
    if stop:
        r.update(status=stop[0], code=stop[1])
        return await _finish(agent, r, info, tr)
    if confirmed:
        r["confirmed_instruction"] = instruction

    # Frame -> Gemini -> checks -> act -> verify; re-infer once on a fresh frame if the target moved
    for attempt in (1, 2):
        shot, rejected = await take_shot(agent, win)
        if rejected:
            r.update(status="REJECTED", code=rejected.code, reason=rejected.reason)
            break
        r["requests"] += 1
        r.setdefault("t_call_used_ns", now_ns())
        res = await plan_final(agent, win, shot, instruction, tr, "final")
        if await act(agent, win, shot, res, final.utt_id, final.rev, instruction, confirmed, tr, r, attempt,
                     stale=lambda: agent.drain_newer(final)) == DONE:
            break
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

