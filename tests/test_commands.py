"""Part A fixes A1-A5: how the spoken command limits what may run. No API calls, no input."""
import pytest

from cua import text
from cua.protocol import ModelAction
from cua.safety import check_policy

NAMES = ["Save", "Cancel", "Submit", "Red", "Blue"]


def act(action="click", **kw) -> ModelAction:
    base = {"action": action, "target": "Save", "conf": 0.9}
    if action in ("click", "double_click", "move", "scroll"):
        base.update(x=500, y=500)
    base.update(kw)
    return ModelAction(**base)


# ---- A1: stop/cancel is a stop only when it is not the target of a click ----

@pytest.mark.parametrize("s", ["click the cancel button", "Click Cancel.", "press cancel"])
def test_a1_cancel_as_click_target_is_not_a_stop(s):
    assert not text.is_spoken_stop(s)
    assert text.parse_command(s).kind == "click"


def test_a1_cancel_button_is_clicked():
    assert check_policy(act(target="Cancel"), "click the cancel button", NAMES).ok


def test_a1_clicked_cancel_is_not_a_correction():
    assert not text.has_correction("click the cancel button")
    assert text.has_correction("click save, cancel")


@pytest.mark.parametrize("s", ["Click Submit Actually Stop.", "click submit, actually stop", "stop", "Cancel.",
                               "click save, cancel", "type hello world, actually stop"])
def test_a1_spoken_stop_still_cancels(s):
    assert text.is_spoken_stop(s)


# ---- A2: correction words inside dictated text are content ----

@pytest.mark.parametrize("s,payload", [
    ("type no problem", "no problem"),
    ("Type cat, sorry, type dog.", "dog"),
    ("Type Hello World.", "hello world"),               # lower-case unless "capital" is said
    ("type capital hello world", "Hello world"),
    ("type wait for me", "wait for me"),
    ("type please stop the music", "please stop the music"),
    ("type test at scogo dot ai", "test@scogo.ai"),
])
def test_a2_typed_payload(s, payload):
    assert text.typed_payload(s) == payload


def test_a2_policy_types_dictated_correction_words():
    assert check_policy(act("type", text="no problem", target="Name"), "type no problem").ok
    assert check_policy(act("type", text="dog", target="Name"), "type cat, sorry, type dog").ok
    assert not check_policy(act("type", text="cat", target="Name"), "type cat, sorry, type dog").ok


# ---- A3: only the last named visible control may be clicked ----

@pytest.mark.parametrize("s", ["Click the red Know the Blue button.", "click the red, no, the blue button",
                               "click red then blue"])
def test_a3_only_last_named_control(s):
    assert check_policy(act(target="Blue"), s, NAMES).ok
    assert check_policy(act(target="Red"), s, NAMES).code == "TARGET_MISMATCH"


def test_a3_i_know_click_save_still_works():
    assert check_policy(act(target="Save"), "I know, click save", NAMES).ok
    assert text.last_named("I know, click save", NAMES) == "Save"


def test_a3_target_not_visible_is_refused():
    assert check_policy(act(target="Delete"), "click the save button", NAMES).code == "TARGET_MISMATCH"


# ---- A4: the action must match the spoken request ----

def test_a4_click_allows_only_click():
    s = "click save"
    assert check_policy(act(target="Save"), s, NAMES).ok
    assert check_policy(act("key", keys=["enter"], target=""), s, NAMES).code == "ACTION_MISMATCH"
    assert check_policy(act("type", text="save", target="Name"), s, NAMES).code == "ACTION_MISMATCH"
    assert check_policy(act("scroll", scroll=3, target="list"), s, NAMES).code == "ACTION_MISMATCH"
    assert check_policy(act("double_click", target="Save"), s, NAMES).code == "ACTION_MISMATCH"


def test_a4_press_enter_allows_only_enter():
    s = "press enter"
    assert check_policy(act("key", keys=["enter"], target=""), s).ok
    assert check_policy(act("key", keys=["tab"], target=""), s).code == "ACTION_MISMATCH"
    assert check_policy(act(target="Save"), s).code == "ACTION_MISMATCH"


def test_a4_scroll_direction_must_match():
    assert check_policy(act("scroll", scroll=5, target="list"), "Scroll down.").ok
    assert check_policy(act("scroll", scroll=-5, target="list"), "Scroll down.").code == "ACTION_MISMATCH"
    assert check_policy(act("scroll", scroll=-5, target="list"), "scroll up").ok


def test_a4_no_command_allows_nothing_but_noop():
    assert check_policy(act(target="Save"), "hello there", NAMES).code == "ACTION_MISMATCH"
    assert check_policy(act("noop", target=""), "hello there", NAMES).ok


# ---- A5: confirmation only for destructive targets, and only as a separate utterance ----

def test_a5_destructive_words_in_dictation_need_no_confirm():
    assert check_policy(act("type", text="delete this line", target="Name"), "type delete this line").ok


def test_a5_destructive_button_needs_separate_confirm():
    names = NAMES + ["Delete"]
    assert check_policy(act(target="Delete"), "click delete", names).code == "NEEDS_CONFIRM"
    assert check_policy(act(target="Delete"), "click delete, confirm", names).code == "NEEDS_CONFIRM"
    assert check_policy(act(target="Delete"), "click delete", names, confirmed=True).ok


@pytest.mark.parametrize("s,yes", [("confirm", True), ("Confirm.", True), ("yes, confirm", True),
                                   ("click delete confirm", False), ("confirm delete", False)])
def test_a5_confirm_is_its_own_utterance(s, yes):
    assert text.is_confirm(s) is yes


# ---- optional fast-path mode (--fast-path), off by default ----

def _c(name, enabled=True):
    return {"name": name, "enabled": enabled, "rect": (0, 0, 10, 10)}


def test_fast_path_only_for_a_simple_click_on_one_enabled_control():
    from cua.pipeline import fast_path_target
    ctrls = [_c("Save"), _c("Cancel"), _c("Submit"), _c("Red"), _c("Blue")]
    assert fast_path_target("Click the Save button.", ctrls)["name"] == "Save"
    assert fast_path_target("click the cancel button", ctrls)["name"] == "Cancel"
    assert fast_path_target("click the red, no, the blue button", ctrls) is None      # correction
    assert fast_path_target("Click the red know the blue button", ctrls) is None      # two names
    assert fast_path_target("click save quickly", ctrls) is None                      # more than the name
    assert fast_path_target("type save", ctrls) is None                               # not a click
    assert fast_path_target("click save", [_c("Save"), _c("Save")]) is None           # not unique
    assert fast_path_target("click save", [_c("Save", enabled=False)]) is None        # disabled
    assert fast_path_target("click delete", [_c("Delete")]) is None                   # destructive
