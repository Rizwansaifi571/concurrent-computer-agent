"""Agent rules without API calls or real input: schema, crop mapping, expiry, text matching,
correction words, window restriction, emergency stop, policy."""
import pytest
from pydantic import ValidationError

from cua import text
from cua.protocol import ActionEnvelope, ModelAction, is_expired, norm_to_px
from cua.safety import EStop, check_policy, check_window, window_visible


def act(**kw) -> ModelAction:
    base = {"action": "click", "x": 500, "y": 500, "target": "Save", "conf": 0.9}
    base.update(kw)
    return ModelAction(**base)


# ---- schema ----

@pytest.mark.parametrize("raw", [
    '{"action":"click","x":5,"y":5,"target":"x","conf":1,"evil":1}',      # unknown field
    '{"action":"launch","target":"x","conf":1}',                          # unknown action
    '{"action":"click","x":1000,"y":5,"target":"x","conf":1}',            # out of range
    '{"action":"click","target":"Save","conf":1}',                        # click without x/y
    '{"action":"type","target":"Name","conf":1}',                         # type without text
    '{"action":"key","target":"","conf":1}',                              # key without keys
    '{"action":"scroll","x":1,"y":1,"scroll":0,"target":"list","conf":1}',  # zero scroll
    '{"action":"click","x":5',                                            # incomplete JSON
])
def test_schema_rejects(raw):
    with pytest.raises(ValidationError):
        ModelAction.model_validate_json(raw)


def test_schema_accepts_noop_without_coordinates():
    assert ModelAction.model_validate_json('{"action":"noop","target":"","conf":0.2}').action == "noop"


# ---- crop-offset mapping ----

def test_crop_offset_mapping_corners_and_centre():
    # 560x520 crop whose top-left is at (520, 180) on screen
    assert norm_to_px(0, 0, 560, 520, 520, 180) == (520, 180)
    assert norm_to_px(999, 999, 560, 520, 520, 180) == (520 + 559, 180 + 519)
    assert norm_to_px(500, 500, 560, 520, 520, 180) == (520 + 280, 180 + 260)


def test_envelope_maps_with_its_own_crop():
    env = ActionEnvelope(act(x=250, y=750), 1, 1, 7, 0, 0, image_w=400, image_h=200, offset_x=100, offset_y=50)
    assert env.map_point() == (100 + 100, 50 + 150)


# ---- expiry (measured from when INFER took the frame) ----

def test_expiry():
    taken = 1_000_000_000
    assert not is_expired(taken, taken + 1_500_000_000, 1500)
    assert is_expired(taken, taken + 1_500_000_001, 1500)


# ---- text matching and corrections ----

@pytest.mark.parametrize("spec,final,ok", [
    ("click the save", "click the save button", True),
    ("click save", "Click the Save button.", True),
    ("click the save", "click the cancel button", False),
    ("click the red", "click the red, no, the blue button", False),   # correction blocks
    ("click submit", "click submit, actually stop", False),
    ("type hello world", "Type hello world.", True),                  # type: exact after case/punct
    ("type hello", "type hello world", False),
    ("type the cat", "type cat", False),                              # no filler removal for type
])
def test_speculation_matching(spec, final, ok):
    assert text.speculation_matches(spec, final) is ok


@pytest.mark.parametrize("s,yes", [("click the red, no, the blue button", True), ("wait", True),
                                   ("sorry, cancel", True), ("click the save button", False)])
def test_correction_words(s, yes):
    assert text.has_correction(s) is yes


def test_after_last_correction_and_spoken_stop():
    assert text.after_last_correction("click the red, no, the blue button") == "the blue button"
    assert text.is_spoken_stop("Click submit, actually stop.")
    assert not text.is_spoken_stop("click the save button")


def test_typed_text_comes_from_speech():
    assert text.text_allowed("hello world", "Type hello world.")
    assert text.text_allowed("test@scogo.ai", "type test at scogo dot ai")
    assert not text.text_allowed("rm -rf", "type hello world")
    assert not text.text_allowed("hello world", "click the save button")


# ---- policy ----

def test_policy_target_must_match_what_was_said():
    assert check_policy(act(target="Blue"), "click the red, no, the blue button").ok
    assert check_policy(act(target="Red"), "click the red, no, the blue button").code == "TARGET_MISMATCH"
    # on-screen injection: the screen says "click Delete", the user said "click save"
    assert not check_policy(act(target="Delete"), "click the save button").ok


def test_policy_destructive_needs_confirm_and_keys_allowlisted():
    assert check_policy(act(target="Delete"), "click delete").code == "NEEDS_CONFIRM"
    # 'confirm' inside the same utterance no longer counts (Part A5): see tests/test_commands.py
    assert check_policy(act(target="Delete"), "click delete, confirm").code == "NEEDS_CONFIRM"
    assert check_policy(act(action="key", x=None, y=None, keys=["alt", "f4"], target=""), "press alt f4").code == "POLICY_DENY"
    # the spoken request must be a key press for a key action (Part A4)
    assert check_policy(act(action="key", x=None, y=None, keys=["ctrl", "a"], target=""), "press control a").ok


# ---- window restriction ----

RECT = (100, 100, 500, 400)


def test_window_restriction():
    assert check_window((300, 200), RECT, 42, 7, 42, 7).ok
    assert check_window((50, 200), RECT, 42, 7, 42, 7).code == "OUTSIDE_WINDOW"
    assert check_window((500, 200), RECT, 42, 7, 42, 7).code == "OUTSIDE_WINDOW"   # right edge exclusive
    assert check_window((300, 200), RECT, 99, 7, 42, 7).code == "UIA_MISMATCH"     # other process
    assert check_window((300, 200), RECT, 42, 8, 42, 7).code == "UIA_MISMATCH"     # other window


def test_window_must_be_visible():
    desk = (0, 0, 1920, 1080)
    assert window_visible((528, 180, 1090, 739), desk, False).ok
    # what Windows reports for a minimized window (seen in a real run)
    assert window_visible((-31992, -32000, -31809, -31966), desk, True).code == "WINDOW_MINIMIZED"
    assert window_visible((-31992, -32000, -31809, -31966), desk, False).code == "WINDOW_OFFSCREEN"
    assert window_visible((1800, 100, 2300, 500), desk, False).code == "WINDOW_OFFSCREEN"  # part off screen


# ---- emergency stop ----

def test_estop_latches_on_trigger_and_corner():
    pos = {"p": (800, 600)}
    e = EStop(lambda: pos["p"], lambda: (0, 0))
    assert not e.check()
    e.trigger("hotkey")
    assert e.check() and e.reason == "hotkey"
    e.rearm()
    assert not e.check()
    pos["p"] = (2, 3)            # cursor in the top-left corner
    assert e.check() and "corner" in e.reason
    pos["p"] = (800, 600)        # moving away does not clear it: latched until rearm
    assert e.check()


def test_click_needs_matching_enabled_control():
    from cua.safety import check_control
    assert check_control({"name": "Save", "enabled": True}, "Save button").ok
    assert check_control({"name": "Submit", "enabled": True}, "Save").code == "NAME_MISMATCH"   # moved
    assert check_control({"name": "", "enabled": True}, "Save").code == "NAME_MISMATCH"
    assert check_control({"name": "Save", "enabled": False}, "Save").code == "DISABLED"


def test_closed_or_invalid_window_is_rejected_as_window_gone():
    from cua.execute import TargetWindow
    v = TargetWindow(hwnd=0x7FFFFFF0, pid=1).visible()  # no such window: must not raise
    assert not v.ok and v.code == "WINDOW_GONE"
