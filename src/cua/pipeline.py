"""Steps shared by both architectures: take a frame, ask the model, check, act, verify.

baseline.py and concurrent.py differ only in WHEN they call these (orchestration). The context
object `ctx` provides: s (Settings), log, capture (.latest()), executor (.call/.run/.unobstructed),
planner (.plan), estop, requests, revalidations, strict_expiry, pending_confirm, executing and
visible_names(). The real one is baseline.Agent; tests use fakes.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional

from . import text
from .capture import Frame, crop_bgr, encode_jpeg, patch_mean_diff, region_mean_diff
from .events import now_ns
from .llm import PlanResult
from .protocol import ActionEnvelope, ModelAction, is_expired
from .safety import Verdict, check_policy, is_destructive

RETRY = "retry"   # target moved: re-infer once on a fresh frame
DONE = "done"


def ms(a: Optional[int], b: Optional[int]) -> Optional[float]:
    return round((b - a) / 1e6, 1) if a is not None and b is not None else None


@dataclass
class Shot:
    frame: Frame
    jpeg: bytes
    w: int
    h: int
    ox: int
    oy: int
    t_take: int     # when INFER took the frame: expiry counts from here
    c_ms: float


async def take_shot(ctx, win) -> tuple[Optional[Shot], Optional[Verdict]]:
    """Newest frame, cropped to the test window. Refused if the window is hidden or covered,
    so nothing from other apps is sent to the model."""
    vis = win.visible()
    if not vis.ok:
        return None, vis
    t_take = now_ns()
    frame = ctx.capture.latest()
    if not await ctx.executor.call(ctx.executor.unobstructed, win):
        return None, Verdict(False, "WINDOW_OBSTRUCTED",
                             f"something covers the test window: {getattr(ctx.executor, 'last_obstruction', {})}")
    bgr, (ox, oy) = crop_bgr(frame, win.rect())
    jpeg = encode_jpeg(bgr, ctx.s.jpeg_quality)
    return Shot(frame, jpeg, bgr.shape[1], bgr.shape[0], ox, oy, t_take, ms(t_take, now_ns()) or 0.0), None


async def infer(ctx, shot: Shot, instruction: str, tr: dict, kind: str) -> PlanResult:
    ctx.requests += 1  # counted at the start: a cancelled request was still sent
    hedge = ctx.s.hedge_after_ms
    if hedge:
        res = await ctx.planner.plan_hedged(shot.jpeg, instruction, tr, hedge)
        ctx.requests += res.requests - 1
    else:
        res = await ctx.planner.plan(shot.jpeg, instruction, tr)
    ctx.log.emit("llm_done", kind=kind, instruction=instruction, total_ms=res.total_ms, ttft_ms=res.ttft_ms,
                 tries=res.attempts, error=res.error, detail=res.detail[:200], hedged=res.hedged,
                 action=res.action.model_dump() if res.action else None, usage=res.usage, **tr)
    return res


async def _no_hold() -> Optional[float]:
    return None


async def hold_for_words(undecided: Callable[[], bool], max_s: float = text.HOLD_MAX_S) -> Optional[float]:
    """Wait while new speech has started but has no words yet (at most max_s).
    Returns the time held in ms, or None if there was nothing to wait for."""
    t0 = now_ns()
    if not undecided():
        return None
    while undecided() and now_ns() - t0 < max_s * 1e9:
        await asyncio.sleep(0.02)
    return ms(t0, now_ns())


def fast_path_target(instruction: str, controls: list[dict]) -> Optional[dict]:
    """Optional mode (--fast-path, off by default): a simple spoken click whose target is exactly
    one enabled, visible control can be clicked without the model. None = use the model.
    Simple = a click command that names only the target, with no correction or stop word.
    Never for destructive targets."""
    cmd = text.parse_command(instruction)
    if cmd.kind != "click" or cmd.stop or text.has_correction(instruction):
        return None
    name = text.last_named(instruction, [c["name"] for c in controls])
    if not name or text.meant_words(cmd) != set(text.name_words(name)):
        return None
    if is_destructive(ModelAction(action="click", x=0, y=0, target=name, conf=1.0)):
        return None
    same = [c for c in controls if text.name_words(c["name"]) == text.name_words(name)]
    return same[0] if len(same) == 1 and same[0]["enabled"] else None


async def plan_final(ctx, win, shot: Shot, instruction: str, tr: dict, kind: str) -> PlanResult:
    """The model call on a final transcript, or the fast path when that mode is on and applies.
    Either way the answer then goes through every check in act()."""
    if ctx.s.fast_path:
        t0 = now_ns()
        c = fast_path_target(instruction, await ctx.executor.call(ctx.executor.visible_controls, win))
        if c:
            l, t, r_, b = c["rect"]
            nx = min(999, max(0, int(((l + r_) // 2 - shot.ox) * 1000 / shot.w)))
            ny = min(999, max(0, int(((t + b) // 2 - shot.oy) * 1000 / shot.h)))
            res = PlanResult(ModelAction(action="click", x=nx, y=ny, target=c["name"], conf=1.0),
                             attempts=0, total_ms=ms(t0, now_ns()) or 0.0, requests=0, detail="fast path, no model", t_done_ns=now_ns())
            ctx.log.emit("fast_path", target=c["name"], total_ms=res.total_ms, **tr)
            return res
    return await infer(ctx, shot, instruction, tr, kind)


def resolve_instruction(ctx, final_text: str) -> tuple[Optional[str], bool, Optional[tuple[str, str]]]:
    """Stop, confirm and pending-confirm rules on a final transcript.
    Returns (instruction, confirmed, None) or (None, False, (status, code)) when nothing should run."""
    if ctx.estop.check():
        return None, False, ("STOPPED", "ESTOP")
    if text.is_spoken_stop(final_text):
        ctx.pending_confirm = None
        return None, False, ("CANCELLED", "SPOKEN_STOP")
    if text.is_confirm(final_text):
        pend, ctx.pending_confirm = ctx.pending_confirm, None
        if not pend or now_ns() - pend[1] > 10e9:
            return None, False, ("NOOP", "NOTHING_TO_CONFIRM")
        return pend[0], True, None
    ctx.pending_confirm = None
    return final_text, False, None


async def act(ctx, win, shot: Shot, res: PlanResult, utt_id: int, rev: int, instruction: str, confirmed: bool,
              tr: dict, r: dict, attempt: int, stale: Callable[[], list] = lambda: [],
              on_exec: Callable[[], None] = lambda: None,
              hold: Callable[[], Awaitable[Optional[float]]] = _no_hold) -> str:
    """Check a model answer against the latest screen and the policy, then execute it.
    Fills r. Returns DONE, or RETRY when the target moved (caller re-infers once)."""
    s, log = ctx.s, ctx.log
    r.update(C_ms=shot.c_ms, G_ms=res.total_ms, G_ttft_ms=res.ttft_ms, llm_tries=res.attempts,
             action=res.action.model_dump(exclude_none=True) if res.action else None, usage=res.usage,
             t_plan_ns=now_ns(), t_model_done_ns=res.t_done_ns)
    r.setdefault("t_model_done_first_ns", res.t_done_ns)
    r.setdefault("t_frame_first_ns", shot.frame.captured_ns)  # what the first used answer was based on
    if res.error or res.action is None:
        r.update(status="FAILED", code=res.error or "NO_ACTION", detail=res.detail[:200])
        return DONE
    env = ActionEnvelope(res.action, utt_id, rev, shot.frame.seq, shot.frame.captured_ns, shot.t_take,
                         shot.w, shot.h, shot.ox, shot.oy, usage=res.usage)
    if res.action.action in ("noop", "wait"):
        r.update(status="NOOP", code="MODEL_NOOP")
        return DONE
    held = await hold()  # continuation rule: is the user still talking? (both architectures)
    if held is not None:
        r["held_ms"] = held
    t_v0 = now_ns()
    px = env.map_point()
    newer = stale()
    if newer:
        r.update(status="REJECTED", code="STALE_REV", newer=[getattr(e, "text", str(e)) for e in newer])
        return DONE
    expired = is_expired(shot.t_take, now_ns(), s.expiry_ms)
    if expired and ctx.strict_expiry:
        r.update(status="REJECTED", code="EXPIRED")
        return DONE
    latest = ctx.capture.latest()
    diff = patch_mean_diff(shot.frame, latest, *px, s.roi_px) if px else 0.0
    r.update(px=px, roi_diff=round(diff, 2), expired=expired, revalidated=expired,
             frame_seq=shot.frame.seq, check_frame_seq=latest.seq)
    if expired:
        ctx.revalidations += 1
        log.emit("expired_revalidated", age_ms=ms(shot.t_take, now_ns()), roi_diff=round(diff, 2), **tr)
    if diff > s.roi_max_mean_diff:
        log.emit("screen_changed", attempt=attempt, roi_diff=diff, **tr)
        r.update(status="REJECTED", code="ROI_CHANGED")
        return RETRY

    names = await ctx.executor.call(ctx.visible_names)
    policy: Verdict = check_policy(env.payload, instruction, names, confirmed)
    if policy.code == "NEEDS_CONFIRM":
        ctx.pending_confirm = (instruction, now_ns())
    if policy.ok and env.payload.action == "type":
        # type the spoken words (lower-case unless "capital"), not the model's copy of them
        env.payload = env.payload.model_copy(update={"text": text.typed_payload(instruction)})
    before = ctx.capture.latest()
    t_v1 = now_ns()
    r.setdefault("t_exec_start_ns", t_v1)
    on_exec()
    ctx.executing = True  # from here nothing may cancel this command: input may already be on its way
    try:
        er = await asyncio.shield(ctx.executor.run(env, win, policy))
    finally:
        ctx.executing = False
    t_done = now_ns()
    r.update(V_ms=round((ms(t_v0, t_v1) or 0.0) + (er.precheck_ms or 0.0), 2), X_ms=er.sendinput_ms,
             control=er.control, status=er.status, code=er.code, reason=er.reason, t_exec_done_ns=t_done)
    log.emit("exec_done", status=er.status, code=er.code, reason=er.reason, px=env.px,
             precheck_ms=er.precheck_ms, sendinput_ms=er.sendinput_ms, **tr)
    if er.code == "NAME_MISMATCH":  # the control under the point is not the target: it moved
        return RETRY

    if er.status == "EXECUTED":  # generic verify; the benchmark adds an exact oracle
        changed = False
        rect = win.rect()
        while (ms(t_done, now_ns()) or 0) < s.verify_timeout_s * 1000:
            f = ctx.capture.latest()
            if f.seq != before.seq and region_mean_diff(before, f, rect) > 0.05:
                changed = True
                break
            await asyncio.sleep(0.02)
        r.update(frame_changed=changed, verify_ms=ms(t_done, now_ns()))
    return DONE
