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
from .capture import FrameSource, crop_bgr, encode_jpeg, patch_mean_diff, region_mean_diff
from .config import Settings, load_api_key
from .events import EventLog, now_ns
from .execute import Executor, TargetWindow
from .llm import Planner
from .protocol import ActionEnvelope, is_expired
from .safety import EStop, Verdict, check_policy


def _ms(a: Optional[int], b: Optional[int]) -> Optional[float]:
    return round((b - a) / 1e6, 1) if a is not None and b is not None else None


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
        """Transcript events that arrived after the final we are acting on."""
        out = []
        assert self._q is not None
        while not self._q.empty():
            ev = self._q.get_nowait()
            if (ev.utt_id, ev.rev) != (final.utt_id, final.rev):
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

    if agent.estop.check():
        r.update(status="STOPPED", code="ESTOP")
        return await _finish(agent, r, info, tr)
    if text.is_spoken_stop(final.text):
        agent.pending_confirm = None
        r.update(status="CANCELLED", code="SPOKEN_STOP")
        return await _finish(agent, r, info, tr)

    # A destructive target is only clicked after a separate, later "confirm" (within 10 s); the
    # original instruction is re-planned on a fresh frame.
    instruction, confirmed = final.text, False
    if text.is_confirm(final.text):
        pend, agent.pending_confirm = agent.pending_confirm, None
        if not pend or now_ns() - pend[1] > 10e9:
            r.update(status="NOOP", code="NOTHING_TO_CONFIRM")
            return await _finish(agent, r, info, tr)
        instruction, confirmed = pend[0], True
        r["confirmed_instruction"] = instruction
    agent.pending_confirm = None

    # 2-4. Frame -> Gemini -> screen check; re-infer once on a fresh frame if the screen changed
    env = None
    for attempt in (1, 2):
        t_take = now_ns()
        frame = agent.capture.latest()
        vis = win.visible()
        if not vis.ok:
            r.update(status="REJECTED", code=vis.code, reason=vis.reason)
            return await _finish(agent, r, info, tr)
        if not await agent.executor.call(agent.executor.unobstructed, win):
            r.update(status="REJECTED", code="WINDOW_OBSTRUCTED")
            return await _finish(agent, r, info, tr)
        bgr, (ox, oy) = crop_bgr(frame, win.rect())
        jpeg = encode_jpeg(bgr, s.jpeg_quality)
        t_enc = now_ns()
        agent.requests += 1
        r["requests"] += 1
        res = await agent.planner.plan(jpeg, instruction, tr)
        t_plan = now_ns()
        log.emit("llm_done", attempt=attempt, total_ms=res.total_ms, ttft_ms=res.ttft_ms, tries=res.attempts,
                 error=res.error, detail=res.detail[:200], action=res.action.model_dump() if res.action else None,
                 usage=res.usage, crop=[bgr.shape[1], bgr.shape[0]], **tr)
        r.update(C_ms=_ms(t_take, t_enc), G_ms=res.total_ms, G_ttft_ms=res.ttft_ms, llm_tries=res.attempts,
                 action=res.action.model_dump(exclude_none=True) if res.action else None, usage=res.usage)
        if res.error or res.action is None:
            r.update(status="FAILED", code=res.error or "NO_ACTION", detail=res.detail[:200])
            return await _finish(agent, r, info, tr)
        env = ActionEnvelope(res.action, final.utt_id, final.rev, frame.seq, frame.captured_ns, t_take,
                             bgr.shape[1], bgr.shape[0], ox, oy, usage=res.usage)
        if res.action.action in ("noop", "wait"):
            r.update(status="NOOP", code="MODEL_NOOP", t_plan_ns=t_plan)
            return await _finish(agent, r, info, tr)
        t_v0 = now_ns()
        px = env.map_point()
        newer = agent.drain_newer(final)
        if newer:
            r.update(status="REJECTED", code="STALE_REV", newer=[e.text for e in newer])
            return await _finish(agent, r, info, tr)
        expired = is_expired(t_take, now_ns(), s.expiry_ms)
        if expired and agent.strict_expiry:
            r.update(status="REJECTED", code="EXPIRED")
            return await _finish(agent, r, info, tr)
        diff = patch_mean_diff(frame, agent.capture.latest(), *px, s.roi_px) if px else 0.0
        r.update(px=px, roi_diff=round(diff, 2), expired=expired, revalidated=expired)
        if expired:
            agent.revalidations += 1
            log.emit("expired_revalidated", age_ms=_ms(t_take, now_ns()), roi_diff=round(diff, 2), **tr)
        if diff <= s.roi_max_mean_diff:
            break
        log.emit("screen_changed", attempt=attempt, roi_diff=diff, **tr)
        if attempt == 2:
            r.update(status="REJECTED", code="ROI_CHANGED")
            return await _finish(agent, r, info, tr)
    assert env is not None

    # 5. Policy, then act on the executor thread (window check + SendInput)
    names = await agent.executor.call(agent.visible_names)
    policy: Verdict = check_policy(env.payload, instruction, names, confirmed)
    if policy.code == "NEEDS_CONFIRM":
        agent.pending_confirm = (instruction, now_ns())
    if policy.ok and env.payload.action == "type":
        # type the spoken words (lower-case unless "capital"), not the model's copy of them
        env.payload = env.payload.model_copy(update={"text": text.typed_payload(instruction)})
    before = agent.capture.latest()
    t_v1 = now_ns()
    er = await agent.executor.run(env, win, policy)
    t_done = now_ns()
    r.update(V_ms=round((_ms(t_v0, t_v1) or 0.0) + (er.precheck_ms or 0.0), 2), X_ms=er.sendinput_ms, control=er.control,
             status=er.status, code=er.code, reason=er.reason, t_exec_done_ns=t_done)
    log.emit("exec_done", status=er.status, code=er.code, reason=er.reason, px=env.px,
             precheck_ms=er.precheck_ms, sendinput_ms=er.sendinput_ms, **tr)

    # 6. Verify: the window region must change within verify_timeout (generic check; the
    #    benchmark adds an exact oracle from the test app)
    if er.status == "EXECUTED":
        changed = False
        rect = win.rect()
        while _ms(t_done, now_ns()) < s.verify_timeout_s * 1000:
            f = agent.capture.latest()
            if f.seq != before.seq and region_mean_diff(before, f, rect) > 0.05:
                changed = True
                break
            await asyncio.sleep(0.02)
        r.update(frame_changed=changed, verify_ms=_ms(t_done, now_ns()))
    return await _finish(agent, r, info, tr)


async def _finish(agent: Agent, r: dict, info, tr: dict) -> dict:
    # The replay must finish before the speech-end estimate is known; wait without blocking the loop.
    await asyncio.to_thread(info.done.wait, 30)
    se = info.speech_end_ns
    r["speech_end_est_ns"] = se
    r["F_est_ms"] = _ms(se, r.get("t_final_ns"))
    r["E2E_est_ms"] = _ms(se, r.get("t_exec_done_ns"))  # speech end (energy estimate) -> SendInput done
    agent.log.emit("cmd_done", **{k: v for k, v in r.items() if k not in ("case",)}, **tr)
    return r

