"""Skydive mode pure rules: local allowlist commands and the real-app action policy."""
from cua.protocol import ModelAction
from cua.skydive import check_step, is_multi_step, refused_goal, split_local


def act(a="click", **k):
    k.setdefault("target", "x")
    if a in ("click", "double_click", "scroll", "move"):
        k.setdefault("x", 1)
        k.setdefault("y", 1)
    return ModelAction(action=a, conf=1, **k)


def test_open_commands_run_locally_with_no_goal_left():
    for say, app, url in [("Open YouTube.", "browser", "https://www.youtube.com/"),
                          ("open Google", "browser", "https://www.google.com/"),
                          ("open the browser", "browser", "about:blank"),
                          ("Open Calculator.", "calculator", None), ("open notepad", "notepad", None)]:
        steps, rest = split_local(say)
        assert [(s.app, s.url) for s in steps] == [(app, url)] and rest == "", say


def test_searches_become_a_fixed_https_url_with_an_encoded_query():
    steps, rest = split_local("Search YouTube for lo-fi music.")
    assert steps[0].url == "https://www.youtube.com/results?search_query=lo-fi+music" and rest == ""
    steps, _ = split_local("search google for cats & dogs --incognito")
    assert steps[0].url == "https://www.google.com/search?q=cats+%26+dogs+--incognito"  # never a flag


def test_multi_step_splits_local_part_from_the_model_goal():
    steps, rest = split_local("Open YouTube, search for lo-fi music and play the first video.")
    assert [s.label for s in steps] == ["search YouTube for lo-fi music"] and rest == "play the first video"
    assert not is_multi_step(rest)
    assert is_multi_step("click the search box, type cats and press enter")


def test_other_commands_go_to_the_model_unchanged():
    assert split_local("Scroll down.") == ([], "scroll down")
    assert split_local("open the downloads folder") == ([], "open the downloads folder")
    assert split_local("search for cats") == ([], "search for cats")  # no site known: not local


def test_refused_goals_and_untrusted_screen_text():
    assert refused_goal("sign in to my account") and refused_goal("type my password") and not refused_goal("pause")
    assert check_step(act(target="Sign in"), "click the button").code == "REFUSED"
    assert check_step(act(target="first video"), "play the first video", control_name="Buy now").code == "REFUSED"
    assert check_step(act(target="first video"), "play the first video", control_name="Lofi beats").ok


def test_send_and_post_need_confirm_and_typing_must_come_from_speech():
    assert check_step(act(target="Post"), "post it").code == "NEEDS_CONFIRM"
    assert check_step(act(target="Post"), "post it", confirmed=True).ok
    assert check_step(act("type", text="lo-fi music"), "type lo-fi music").ok
    assert check_step(act("type", text="rm -rf"), "type lo-fi music").code == "POLICY_DENY"


def test_keys_allowlist_keeps_youtube_keys_and_never_escape_or_win():
    assert check_step(act("key", keys=["k"]), "pause").ok
    assert check_step(act("key", keys=["escape"]), "pause").code == "POLICY_DENY"
    assert check_step(act("key", keys=["win", "r"]), "pause").code == "POLICY_DENY"
    assert check_step(act("move"), "move").code == "POLICY_DENY"


def test_watch_ignores_the_agents_own_mouse_moves_but_stops_on_the_users(monkeypatch):
    import time
    from types import SimpleNamespace
    from cua import skydive_run
    from cua.safety import EStop
    pos, keys, stops = {"p": (500, 500)}, {"esc": 0}, []
    monkeypatch.setattr(skydive_run.winapi, "cursor_pos", lambda: pos["p"])
    monkeypatch.setattr(skydive_run.user32, "GetAsyncKeyState", lambda vk: keys["esc"] if vk == 0x1B else 0)
    estop = EStop(lambda: (500, 500), lambda: (0, 0))
    w = skydive_run.Watch(SimpleNamespace(estop=estop), stops.append)
    w.start()
    w.arm()
    w.agent_input((900, 300))       # the agent clicks at (900, 300): the cursor jumps there
    pos["p"] = (900, 300)
    time.sleep(0.5)                 # past the quiet window: still where the agent left it
    assert stops == []
    pos["p"] = (960, 340)           # the user moves it
    time.sleep(0.1)
    assert stops == ["you moved the mouse"] and not w.active
    w.arm()
    keys["esc"] = 0x8000
    time.sleep(0.1)
    assert stops[-1] == "Escape pressed"
    keys["esc"] = 0
    w.arm()
    estop.trigger("hotkey Ctrl+Alt+X")
    time.sleep(0.1)
    assert stops[-1].startswith("emergency stop")


def test_a_click_without_a_target_label_is_refused():
    assert check_step(act(target=""), "click equals").code == "UNCLEAR_TARGET"
    assert check_step(act("double_click", target=" "), "open it").code == "UNCLEAR_TARGET"
    assert check_step(act("scroll", target="", scroll=3), "scroll down").ok  # scrolling needs no label
