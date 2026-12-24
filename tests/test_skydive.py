"""Skydive mode pure rules: local allowlist commands and the real-app action policy."""
import asyncio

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


# ---- round 2: noise, corrections, early start, stale check, local controls, hedge ----

def test_1_only_real_commands_count_chatter_and_lyrics_do_nothing():
    from cua.skydive import is_command
    for s in ("Play the first video.", "please scroll down", "Search YouTube for jazz", "open notepad",
              "click the second video", "pause", "mute"):
        assert is_command(s), s
    for s in ("I really love this song.", "Yeah, okay.", "oh baby baby", "", "Thanks for watching.",
              "and then she said play it again and we all laughed about it for a really long time"):
        assert not is_command(s), s


def test_2_corrections_use_the_continuation_rule_and_keep_only_what_was_meant():
    from cua.skydive import decide_final, resolve_correction
    steps, rest = split_local(resolve_correction("Search YouTube for jazz, no, lo-fi music."))
    assert steps[0].url.endswith("search_query=lo-fi+music") and rest == ""
    assert resolve_correction("open YouTube, no, open Google") == "open Google"
    # split by speech recognition: the second part joins the first if nothing was executed yet
    assert decide_final("Search YouTube for jazz.", 0, False, "No, lo-fi music.", int(0.5e9)) == \
        ("join", "Search YouTube for jazz, No, lo-fi music.")
    # round 5: after it acted, or later, a correction redoes the last command with it (it was ignored before)
    assert decide_final("Search YouTube for jazz.", 0, True, "No, lo-fi music.", int(0.5e9)) == \
        ("redo", "Search YouTube for jazz. Correction: lo-fi music")
    assert decide_final("Search YouTube for jazz.", 0, False, "No, lo-fi music.", int(3e9))[0] == "redo"
    assert decide_final(None, 0, False, "I love this song", 0, strict=True)[0] == "ignore"  # round 6: only while a video plays
    assert decide_final(None, 0, False, "Scroll down.", 0) == ("new", "Scroll down.")
    assert decide_final("Play the first video.", 0, True, "Stop.", int(0.5e9)) == ("stop", "Stop.")


def test_3_early_start_only_for_a_clear_single_model_command():
    from cua.skydive import can_start_early
    assert can_start_early("Play the first video", n_started=0, have_window=True)
    assert not can_start_early("Play the first video", n_started=2, have_window=True)   # max 2
    assert not can_start_early("Play the first video", n_started=0, have_window=False)
    for s in ("Search YouTube for jazz", "pause", "scroll down", "click red, no", "I love this",
              "click the search box and type cats", "stop"):
        assert not can_start_early(s, n_started=0, have_window=True), s


def test_4_stale_target_area_or_control_means_ask_again():
    from cua.skydive import is_stale
    assert not is_stale(2.0, 12.0, "Lofi beats", "Lofi beats")
    assert is_stale(30.0, 12.0, "Lofi beats", "Lofi beats")       # the area changed
    assert is_stale(2.0, 12.0, "Lofi beats", "Jazz piano")       # a different control is there now
    assert not is_stale(2.0, 12.0, "", "")                       # no name known: the area check decides


def test_5_fast_local_youtube_controls_without_the_model():
    from cua.skydive import local_control
    assert local_control("Scroll down.", youtube=False) == ("scroll", 5)
    assert local_control("scroll up please", youtube=False) == ("scroll", -5)
    assert local_control("Pause.", youtube=True) == ("key", "k") == local_control("play", youtube=True)
    assert local_control("Mute.", youtube=True) == ("key", "m")
    assert local_control("full screen", youtube=True) == ("key", "f")
    assert local_control("pause", youtube=False) is None            # keys only on YouTube
    assert local_control("play the first video", youtube=True) is None


def test_6_hedge_uses_the_existing_hedged_call():
    import asyncio
    from cua.skydive_run import plan_call
    calls = []

    class P:
        async def plan(self, *a):
            calls.append("plan")

        async def plan_hedged(self, jpeg, instr, tr, after_ms):
            calls.append(("hedged", after_ms))
    asyncio.run(plan_call(P(), b"j", "i", {}, 0))
    asyncio.run(plan_call(P(), b"j", "i", {}, 1000))
    assert calls == ["plan", ("hedged", 1000)]


def test_2b_a_correction_word_fused_by_speech_recognition_still_counts():
    from cua.skydive import decide_final, split_correction_start
    assert split_correction_start("NoloFi Music") == "No, loFi Music"   # heard on 23 Dec (synthetic voice)
    assert split_correction_start("Notepad") == "Notepad" and split_correction_start("Nothing") == "Nothing"
    kind, joined = decide_final("Search YouTube for Jazz.", 0, False, "NoloFi Music", int(0.5e9))
    assert kind == "join"
    steps, _ = split_local(joined)
    assert steps[0].url.endswith("search_query=lofi+music")


def test_3b_early_start_waits_until_the_partial_text_is_stable():
    import asyncio
    from cua.skydive_run import Debounce
    fired = []

    async def main():
        d = Debounce(0.15, fired.append)
        d.feed("Play the game.")
        await asyncio.sleep(0.05)
        d.feed("Play the first")       # changed before 150 ms: the first one never starts
        await asyncio.sleep(0.05)
        d.feed("Play the first video")
        await asyncio.sleep(0.25)      # stable for 150 ms: starts once
        d.feed("Click save")
        d.cancel()                     # the final arrived: nothing pending starts
        await asyncio.sleep(0.25)
    asyncio.run(main())
    assert fired == ["Play the first video"]


def test_r3_1_a_503_retry_on_a_skydive_click_call_does_not_crash_the_log(tmp_path):
    """Live crash: EventLog.emit() got multiple values for keyword 'attempt' (503 retry log line)."""
    import asyncio
    from types import SimpleNamespace
    from google.genai import errors
    from cua.config import Settings
    from cua.events import EventLog
    from cua.llm import Planner
    from cua.skydive_run import model_trace

    async def go():
        p = Planner(Settings(), "not-a-real-key", EventLog(tmp_path / "l.jsonl", "t"))

        async def stream(**_):
            raise errors.APIError(503, {"error": {"code": 503, "status": "UNAVAILABLE", "message": "busy"}})
        p.client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content_stream=stream)))
        return p, await p.plan(b"jpeg", "click", model_trace(2))
    p, res = asyncio.run(go())
    assert res.error == "HTTP_503" and p.sent == 2


SENTENCES = ["Open the YouTube and play some music", "Play kya baat hai on YouTube", "Play romantic song on YouTube",
             "Open calculator", "calculate five multiplied by six", "Open Notepad and write hello world",
             "Close the calculator", "Close Notepad", "Open my Gmail"]


def test_r3_2_noise_sends_nothing_but_every_real_sentence_reaches_a_handler():
    from cua.skydive import decide_final, worth_asking
    assert not worth_asking("Please don't forget to subscribe to our channel")
    assert decide_final(None, 0, False, "Please don't forget to subscribe to our channel", 1, strict=True)[0] == "ignore"  # round 6: only while a video plays
    for s in SENTENCES:
        assert worth_asking(s) and decide_final(None, 0, False, s, 1)[0] == "new", s


def test_r3_3_instant_local_commands_and_the_rest_go_to_the_planner():
    from cua.skydive import instant
    assert instant("Open calculator")[0] == "open"
    assert instant("Close the calculator") == ("close", "calculator")
    assert instant("Close Notepad.") == ("close", "notepad")
    for s in ("Open the YouTube and play some music", "Play kya baat hai on YouTube", "calculate five multiplied by six",
              "Open Notepad and write hello world", "Open my Gmail"):
        assert instant(s) is None, s


def test_r3_4_plan_steps_are_vetted_login_apps_calculator_and_typed_text():
    from cua.skydive import LOGIN_MSG, PlanStep, vet
    P = PlanStep
    assert vet(P(op="open_site", site="Gmail"), "open my gmail") == (False, LOGIN_MSG)
    assert vet(P(op="open_app", app="Windows PowerShell"), "open powershell")[0] is False
    assert vet(P(op="open_app", app="Settings"), "open settings")[0] is False
    assert vet(P(op="calculate", expression="5*6"), "calculate five multiplied by six")[0]
    assert not vet(P(op="calculate", expression="5*6; del"), "x")[0]
    assert vet(P(op="write", text="hello world"), "open north bed and write hello world")[0]
    assert not vet(P(op="write", text="buy bitcoin now"), "open notepad and write hello world")[0]
    assert not vet(P(op="key", key="escape"), "press escape")[0] and vet(P(op="key", key="k"), "pause")[0]
    assert not vet(P(op="click", target="Delete account"), "click it")[0]


def test_r3_5_sites_and_start_menu_apps():
    from cua.skydive import match_start_app, search_url, site_url
    assert site_url("Wikipedia") == "https://en.wikipedia.org/"
    assert site_url("some odd site") == "https://www.google.com/search?q=some+odd+site"
    assert search_url("YouTube", "kya baat hai") == "https://www.youtube.com/results?search_query=kya+baat+hai"
    apps = [("Windows PowerShell", "{1AC14E77}\\WindowsPowerShell\\v1.0\\powershell.exe"), ("Terminal", "Microsoft.WindowsTerminal_8wekyb3d8bbwe!App"),
            ("Snipping Tool", "Microsoft.ScreenSketch_8wekyb3d8bbwe!App"), ("Settings", "windows.immersivecontrolpanel_cw5n1h2txyewy!microsoft.windows.immersivecontrolpanel"),
            ("Clock", "Microsoft.WindowsAlarms_8wekyb3d8bbwe!App")]
    assert match_start_app("snipping tool", apps)[0] == "Snipping Tool"
    assert match_start_app("clok", apps)[0] == "Clock"
    assert match_start_app("powershell", apps) is None and match_start_app("terminal", apps) is None
    assert match_start_app("settings", apps) is None


def test_r3_6_early_start_only_when_the_command_sounds_complete():
    from cua.skydive import sounds_complete
    assert not sounds_complete("play the first")
    assert not sounds_complete("open notepad and write")
    assert sounds_complete("Play kya baat hai on YouTube")
    assert not sounds_complete("Please don't forget to subscribe to our channel")


def test_r3_7_streamed_plan_steps_are_complete_one_by_one():
    from cua.skydive import complete_steps
    full = '{"kind":"plan","say":"Opening Notepad {x}","steps":[{"op":"open_app","app":"Notepad"},{"op":"write","text":"hello \\"}\\" world"}]}'
    cut = full.index('{"op":"write"') + 10
    assert complete_steps(full[:cut]) == [{"op": "open_app", "app": "Notepad"}]
    assert complete_steps(full)[1] == {"op": "write", "text": 'hello "}" world'}
    assert complete_steps('{"kind":"plan","say":"x","st') == []


def _fake_planner(tmp_path, chunks, fail_first=None):
    from types import SimpleNamespace
    from cua.config import Settings
    from cua.events import EventLog
    from cua.llm import Planner
    p = Planner(Settings(), "not-a-real-key", EventLog(tmp_path / "l.jsonl", "t"))
    seen = {"calls": [], "first_step_seen_before_chunk": None}

    async def stream(**kw):
        seen["calls"].append(kw)
        if fail_first and len(seen["calls"]) == 1:
            raise fail_first

        async def gen():
            for i, c in enumerate(chunks):
                seen["chunk"] = i
                await asyncio.sleep(0.01)
                yield SimpleNamespace(text=c)
        return gen()
    p.client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content_stream=stream)))
    return p, seen


PLAN = ['{"kind":"plan","say":"Opening Notepad and writing hello world","steps":[{"op":"open_app","app":"Notepad"}',
        ',{"op":"write","te', 'xt":"hello world"}]}']


def test_r3_8_the_first_planned_step_is_ready_while_the_rest_still_streams(tmp_path):
    from cua.events import EventLog
    from cua.skydive_run import IntentCall

    async def go():
        p, seen = _fake_planner(tmp_path, PLAN)
        call = IntentCall(p, "open north bed and write hello world", b"RIFFwav", "", EventLog(tmp_path / "e.jsonl", "t"))
        first = await call.q.get()
        at = seen["chunk"]
        rest = [await call.q.get(), await call.q.get()]
        return p, seen, call, first, at, rest
    p, seen, call, first, at, rest = asyncio.run(go())
    assert first.op == "open_app" and at < len(PLAN) - 1          # before the stream ended
    assert rest[0].op == "write" and rest[0].text == "hello world" and rest[1] is None
    assert call.kind == "plan" and call.say.startswith("Opening") and call.error is None and p.sent == 1
    contents = seen["calls"][0]["contents"]
    assert contents[0].inline_data.mime_type == "audio/wav" and "north bed" in contents[1]
    assert "screenshot" not in str(contents) and "image" not in str(contents)  # the planner never sees the screen


def test_r3_9_audio_refused_falls_back_to_the_transcript_only(tmp_path):
    from google.genai import errors
    from cua.events import EventLog
    from cua.skydive_run import IntentCall
    bad = errors.APIError(400, {"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": "audio not supported"}})

    async def go():
        p, seen = _fake_planner(tmp_path, ['{"kind":"not_a_command","say":"That sounds like video audio","steps":[]}'], bad)
        call = IntentCall(p, "please subscribe", b"RIFFwav", "", EventLog(tmp_path / "e.jsonl", "t"))
        assert await call.q.get() is None
        return p, seen, call
    p, seen, call = asyncio.run(go())
    assert call.kind == "not_a_command" and call.audio is None and p.sent == 2
    assert len(seen["calls"][1]["contents"]) == 1 and "transcript only" in seen["calls"][1]["contents"][0]


def test_r3_10_an_unknown_op_from_the_planner_is_never_run(tmp_path):
    from cua.events import EventLog
    from cua.skydive_run import IntentCall

    async def go():
        p, _ = _fake_planner(tmp_path, ['{"kind":"plan","say":"x","steps":[{"op":"run_shell","app":"cmd /c del"}]}'])
        call = IntentCall(p, "open cmd", None, "", EventLog(tmp_path / "e.jsonl", "t"))
        return await call.q.get(), call
    st, call = asyncio.run(go())
    assert st is None and call.error == "SCHEMA_INVALID"


def test_r3_11_a_pause_inside_a_command_joins_the_two_halves():
    """Live: 'Calculate 5.' + 'multiplied by 6.' and 'Open Notepad Android.' + 'Hello world.' were split."""
    from cua.skydive import decide_final
    k, s = decide_final("Calculate 5.", 0, False, "multiplied by 6.", int(0.4e9))
    assert k == "join" and "Calculate 5" in s and "multiplied by 6" in s
    assert decide_final("Open Notepad Android.", 0, False, "Hello world.", int(0.4e9))[0] == "join"
    assert decide_final("Calculate 5.", 0, True, "multiplied by 6.", int(0.4e9), strict=True)[0] == "ignore"  # round 6: only while a video plays   # already acted
    assert decide_final("Calculate 5.", 0, False, "multiplied by 6.", int(3e9), strict=True)[0] == "ignore"  # too late (round 6: while a video plays; else Gemini decides)
    assert decide_final("Open calculator.", 0, False, "Close Notepad.", int(0.4e9))[0] == "new"   # a command itself


def test_r3_12_no_early_start_on_short_partials():
    from cua.skydive import sounds_complete
    for p in ("Open the door.", "Open the YouTube.", "Open my Gmail", "Play romantic song."):
        assert not sounds_complete(p), p
    assert sounds_complete("Play romantic song on YouTube.")


def test_r3_13_notepad_must_be_one_new_unmodified_tab():
    """Live: Windows 11 Notepad reopened the text the agent typed last time as one 'Modified' tab."""
    from cua.skydive import notepad_is_new
    assert notepad_is_new(["Untitled. Unmodified."])
    assert not notepad_is_new(["Hello world. Modified."])
    assert not notepad_is_new(["Untitled. Unmodified.", "notes.txt. Unmodified."]) and not notepad_is_new([])


DEMO = ["Open Google Chrome", "Open YouTube Music and play Kya Baat Hai by Harrdy Sandhu", "Pause the song",
        "Set volume to 40%", "Open Notepad and type Hello Sky Dive", "Create a folder named SkyDive on Desktop",
        "Open Calculator and calculate 125 × 48", "Search Google for the latest AI news",
        "Open GitHub and navigate to my repositories", "Open VS Code", "Switch to Chrome",
        "Take a screenshot and save it to Desktop", "Minimise all windows", "Open Windows Settings"]


def test_r4_1_every_clear_demo_command_runs_instantly_and_maps_to_its_checklist_item():
    from cua.skydive import GITHUB_REPOS, checklist_item, quick
    got = {}
    for i, s in enumerate(DEMO):
        if i == 2:
            continue  # 'Pause the song' is a local player control (test below)
        if i == 1:  # combined, and song names are often misheard: the planner hears the audio
            assert quick(s) is None
            continue
        steps = quick(s)
        assert steps and len(steps) == 1, s
        got[i] = steps[0]
        assert checklist_item(steps[0]) == i, s
    assert got[3].level == 40 and got[4].text == "Hello Sky Dive" and got[5].name == "SkyDive"
    assert got[6].expression == "125*48" and got[8].site == GITHUB_REPOS and got[10].app == "chrome"
    assert got[7].op == "search" or got[7].op == "open_site"


def test_r4_2_pause_stop_and_unclear_or_combined_sentences():
    from cua.skydive import is_stop, local_control, quick
    assert local_control("Pause the song.", youtube=True) == ("key", "k")
    for s in ("stop", "Stop everything.", "Stop all ongoing agent actions."):
        assert is_stop(s), s
    assert not is_stop("Open the stopwatch")
    for s in ("Open the YouTube and play some music", "Open Notepad and Calculator", "play the first one",
              "Open my Gmail", "type hello"):
        assert quick(s) is None, s


def test_r4_3_calculator_expression_and_its_checked_value():
    from cua.skydive import calc_value, display_matches, spoken_expression
    assert spoken_expression("125 × 48") == spoken_expression("125 times 48") == "125*48"
    assert spoken_expression("5, multiplied by 6") == "5*6" and spoken_expression("delete all") is None
    assert calc_value("125*48") == "6000" and display_matches("6,000", "6000") and not display_matches("600", "6000")
    assert calc_value("__import__('os')") is None


def test_r4_4_folder_names_and_github_url():
    from cua.skydive import PlanStep, folder_ok, github_repos_url, vet
    assert folder_ok("SkyDive") and folder_ok("My Notes-2_b")
    for bad in ("..", "a/b", "C:\\x", "con?", "x" * 61, " lead"):
        assert not folder_ok(bad), bad
    assert not vet(PlanStep(op="create_folder", name="../etc"), "x")[0]
    assert github_repos_url("octo-cat") == "https://github.com/octo-cat?tab=repositories"
    assert github_repos_url(None) is None and github_repos_url("a/b") is None and github_repos_url("____") is None


def test_r4_5_folder_step_changes_nothing_when_it_exists_and_ticks_need_a_check(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from cua import skydive_run as sr
    from cua.skydive import CHECKLIST, PlanStep
    monkeypatch.setattr(sr, "desktop_dir", lambda: tmp_path)
    sky = sr.Skydive.__new__(sr.Skydive)
    sent = []
    sky.panel = SimpleNamespace(set=lambda **k: sent.append(k), state={"items": [""] * 15})
    sky.log = SimpleNamespace(emit=lambda *a, **k: None)
    sky.items, sky.checklist = [""] * len(CHECKLIST), True
    st = PlanStep(op="create_folder", name="SkyDive")
    assert asyncio.run(sky.create_folder(st))[0] == "ok" and (tmp_path / "SkyDive").is_dir()
    (tmp_path / "SkyDive" / "keep.txt").write_text("x", encoding="utf-8")
    status, how = asyncio.run(sky.create_folder(st))
    assert status == "ok" and "nothing changed" in how and (tmp_path / "SkyDive" / "keep.txt").exists()
    sky.tick(5, "ok", how)
    sky.tick(9, "unchecked")
    sky.tick(5, "failed")  # an item checked once stays ticked
    assert sky.items[5] == "ok" and sky.items[9] == "unchecked" and sent[-1]["items"][5] == "ok"
    assert len(CHECKLIST) == 15


def test_r4_6_live_run1_splits_and_mishearings():
    """Live run 1 (Indian voice): pauses split sentences, 'Pause' heard as 'Post', a song name
    with 'buy' in it, commas from pauses."""
    from cua.skydive import decide_final, local_control, needs_more, quick, refused_goal, vet, PlanStep, worth_asking
    assert local_control("Post a song", youtube=True) == ("key", "k") and worth_asking("Post a song")
    assert local_control("post", youtube=True) is None
    assert not refused_goal("Open YouTube Music and Play, Kaya bought high buy, Harry Sandu.")
    assert vet(PlanStep(op="play_youtube", query="kaya bought high buy"), "x")[0]
    assert quick("Open YouTube Music and play Kya Baat Hai by Harrdy Sandhu") is None   # combined: planner + audio
    assert quick("Set volume, to 40%.")[0].level == 40
    assert worth_asking("Create a folder.") and needs_more("Create a folder.") and needs_more("Open Notepad End Type")
    assert needs_more("Open Calculator and") and not needs_more("Open Calculator")
    assert decide_final("Open Calculator and", 0, False, "and calculate.", int(0.5e9))[0] == "join"
    assert decide_final("Create a folder.", 0, False, "named Skydive on desktop.", int(0.5e9))[0] == "join"
    assert quick("Create a folder, named Skydive on desktop.")[0].name == "Skydive"


def test_r4_7_notepad_text_is_typed_one_character_at_a_time(monkeypatch):
    """Live: one SendInput burst into Windows 11 Notepad turned 'Hello world' into 'Hello ddddd'."""
    from types import SimpleNamespace
    from cua import skydive_run as sr
    sky = sr.Skydive.__new__(sr.Skydive)
    typed = []

    async def call(fn, *a):
        if getattr(fn, "__func__", None) is sr.Skydive._input:
            typed.append(a[0].text)
            return None
        return True  # notepad_selected: our own tab is in front
    sky.agent = SimpleNamespace(executor=SimpleNamespace(call=call))
    sky.wins, sky.note, sky.win = {"notepad": SimpleNamespace(hwnd=1)}, SimpleNamespace(name="f.txt"), SimpleNamespace(hwnd=1)
    monkeypatch.setattr(sr.winapi, "is_window", lambda h: True)

    async def nothing(*a, **k):
        return None
    sky._ensure = sky.ready_window = nothing
    asyncio.run(sky.write("Hello, Sky Dive", {}))
    assert typed == list("Hello, Sky Dive")


def test_r4_8_the_browser_label_is_chrome_but_youtube_controls_still_work(monkeypatch):
    from types import SimpleNamespace
    from cua import skydive_run as sr
    sky = sr.Skydive.__new__(sr.Skydive)
    sky.win, sky.app = SimpleNamespace(hwnd=1), sr.LABEL["browser"]
    monkeypatch.setattr(sr.winapi, "is_window", lambda h: True)
    monkeypatch.setattr(sr, "window_title", lambda h: "Kya Baat Hai - YouTube Music - Google Chrome")
    assert sky._local("Post a song") == ("key", "k") and "YouTube" in sky._window_kind()


def test_r4_9_the_main_player_button_wins_over_other_play_buttons():
    from cua.skydive import player_button
    assert player_button(["Play", "Pause (k)", "Play"]) == "Pause (k)"   # YouTube: the player has '(k)'
    assert player_button(["Play", "Pause"]) == "Pause"                   # YouTube Music: a Pause means playing
    assert player_button(["Play"]) == "Play" and player_button(["Shuffle"]) is None


# ---------- round 5: better hearing ----------

def test_r5_1_gemini_returns_heard_first_and_is_told_the_transcript_is_only_a_hint():
    from cua.skydive import INTENT_SYSTEM, Intent
    assert list(Intent.model_json_schema()["properties"])[0] == "heard"
    p = INTENT_SYSTEM.lower()
    assert "only a hint" in p and "often wrong" in p
    for ex in ("105", "125", "inews", "ai news", "bought high", "baat hai"):
        assert ex in p, ex


def test_r5_2_important_words_always_go_to_gemini_with_the_audio_the_rest_stays_instant():
    from cua.skydive import needs_ears, quick
    for say in ("Open Calculator and calculate 125 x 48", "Search Google for the latest AI news",
                "Open Notepad and type Hello Sky Dive", "Create a folder named SkyDive on Desktop",
                "Open Foobar Studio"):
        assert needs_ears(quick(say)), say
    for say in ("Open Google Chrome", "Set volume to 40%", "Open VS Code", "Switch to Chrome", "Minimise all windows",
                "Open Windows Settings", "Open YouTube Music", "Open Calculator", "Open GitHub and navigate to my repositories"):
        assert not needs_ears(quick(say)), say


def test_r5_3_heard_is_read_from_the_stream_before_the_steps():
    from cua.skydive import partial_heard
    assert partial_heard('{"heard": "calculate 125 x \\"48\\"", "kind": "pl') == 'calculate 125 x "48"'
    assert partial_heard('{"heard": "calcul') is None


HEARD_PLAN = ['{"heard":"open notepad and type hello sky dive","kind":"plan","say":"Writing",',
              '"steps":[{"op":"write","text":"Hello Sky Dive"}]}']


def test_r5_4_the_typed_text_check_uses_heard_when_the_transcript_differs(tmp_path):
    from cua.events import EventLog
    from cua.skydive import vet
    from cua.skydive_run import IntentCall

    async def go():
        p, _ = _fake_planner(tmp_path, HEARD_PLAN)
        call = IntentCall(p, "open notepad and type halo scuba", b"RIFFwav", "", EventLog(tmp_path / "e.jsonl", "t"))
        st = await call.q.get()
        return call, st
    call, st = asyncio.run(go())
    assert call.heard == "open notepad and type hello sky dive"
    assert not vet(st, "open notepad and type halo scuba")[0] and vet(st, call.heard)[0]


def test_r5_5_close_to_exactly_one_fixed_command_runs_it_never_for_close_or_create():
    from cua.skydive import fuzzy_command
    assert fuzzy_command("Open Google Crome.") == "open google chrome"
    assert fuzzy_command("swich to krome") == "switch to chrome"
    assert fuzzy_command("minimize all window") == "minimise all windows"
    assert fuzzy_command("close the calculater") is None          # never guess a close
    assert fuzzy_command("take a screen shot") is None            # creates a file: never guessed
    assert fuzzy_command("create a folder named sky dive") is None
    assert fuzzy_command("open the door and dance") is None
    assert fuzzy_command("open crome", fixed=("open chrome", "open chromes")) is None   # two close: ask Gemini


def test_r5_6_a_spoken_correction_redoes_the_last_command_even_after_it_acted():
    from cua.skydive import decide_final, redo_text
    for new in ("No, I said 125.", "Wrong, I meant AI news.", "Not that, play lo-fi music."):
        kind, said = decide_final("Calculate 105 times 48.", 0, True, new, int(1e9))
        assert kind == "redo", new
        kind, said = decide_final("Calculate 105 times 48.", 0, True, new, int(60e9))  # long after, too
        assert kind == "redo", new
    assert redo_text("Calculate 105 times 48.", "No, I said 125.") == "Calculate 105 times 48. Correction: I said 125"
    assert redo_text("Search Google for the latest iNews.", "wrong, I meant AI news") \
        == "Search Google for the latest iNews. Correction: I meant AI news"
    assert redo_text("Play kya bought high", "not that, play lo-fi music") == "play lo-fi music"
    assert decide_final("Calculate 105 times 48.", 0, True, "No.", int(1e9))[0] == "ignore"  # nothing to redo with


def test_r5_7_checklist_ticks_compare_with_the_checklist_itself():
    from cua.skydive import PlanStep as P, checklist_mismatch
    assert checklist_mismatch(6, P(op="calculate", expression="125*48")) is None
    assert checklist_mismatch(6, P(op="calculate", expression="105*48"))
    assert checklist_mismatch(7, P(op="search", site="Google", query="latest AI news")) is None
    assert checklist_mismatch(7, P(op="search", site="Google", query="latest artificial intelligence news")) is None
    assert checklist_mismatch(7, P(op="search", site="Google", query="latest iNews"))
    assert checklist_mismatch(7, P(op="open_site", site="https://www.google.com/search?q=latest+iNews"))
    assert checklist_mismatch(4, P(op="write", text="hello, skydive!")) is None
    assert checklist_mismatch(4, P(op="write", text="Hello Sky Drive"))
    assert checklist_mismatch(0, P(op="open_app", app="browser")) is None


def test_r5_8_a_wrong_result_never_ticks_but_a_later_right_try_does(tmp_path):
    from cua.events import EventLog
    from cua.skydive_run import Skydive
    sky = Skydive.__new__(Skydive)
    sky.items, sky.checklist, sky.log = [""] * 15, False, EventLog(tmp_path / "e.jsonl", "t")
    sky.tick(6, "wrong", "Calculator shows 5040, checklist needs 6000")
    assert sky.items[6] == "wrong"
    sky.tick(6, "ok", "")
    assert sky.items[6] == "ok"


def test_r5_9_save_audio_writes_the_clip_and_what_was_heard(tmp_path):
    import json
    from cua.skydive_run import save_clip
    save_clip(tmp_path, b"RIFFwav", {"said": "calculate 105 x 48", "heard": "calculate 125 x 48", "status": "DONE"})
    wavs = list(tmp_path.glob("*.wav"))
    assert len(wavs) == 1 and wavs[0].read_bytes() == b"RIFFwav"
    row = json.loads((tmp_path / "heard.jsonl").read_text(encoding="utf-8"))
    assert row["file"] == wavs[0].name and row["heard"] == "calculate 125 x 48"
    save_clip(tmp_path, None, {"said": "typed"})          # no audio: nothing saved
    assert len(list(tmp_path.glob("*.wav"))) == 1


def test_r5_10_todays_limit_is_200():
    from cua.skydive_run import DAY_CAP
    assert DAY_CAP >= 200


def test_r5_11_skydive_hears_with_medium_and_the_command_keyterms_main_engine_unchanged():
    from cua.config import Settings
    from cua.skydive import SPEECH_KEYTERMS
    from cua.skydive_run import SPEECH_ARCH
    assert SPEECH_ARCH == "medium" and Settings().asr_arch == "small"   # bench/results/skydive_asr_compare.jsonl
    assert {"Notepad", "Kya Baat Hai", "AI news"} <= set(SPEECH_KEYTERMS)


# ---------- round 6: wider permissions (--full-access) and fixes from the voice test ----------

def test_r6_1_full_access_allows_more_but_never_the_dangerous_things():
    from cua.skydive import PlanStep as P, vet
    for st in (P(op="open_site", site="Spotify"), P(op="open_site", site="Gmail"), P(op="open_app", app="Spotify"),
               P(op="key", key="ctrl+t"), P(op="key", key="ctrl+shift+t"), P(op="key", key="ctrl+tab"),
               P(op="key", key="alt+left"), P(op="key", key="f5"), P(op="key", key="win"),
               P(op="open_folder", name="Pictures"), P(op="open_folder", name="Downloads")):
        assert vet(st, "x", full=True)[0], st
        assert not vet(st, "x")[0], st                                  # off by default
    for st in (P(op="open_app", app="PowerShell"), P(op="open_app", app="Registry Editor"),
               P(op="open_app", app="Windows Security"), P(op="key", key="shift+delete"),
               P(op="open_folder", name="..\\Windows"), P(op="search", site="Amazon", query="buy now pay")):
        assert not vet(st, "x", full=True)[0], st


def test_r6_2_login_sites_open_with_full_access_and_ask_the_user_to_log_in():
    from cua.skydive import PlanStep as P, login_note
    assert login_note(P(op="open_site", site="Gmail")) == "please log in yourself"
    assert login_note(P(op="open_site", site="Wikipedia")) is None


def test_r6_3_no_screenshot_of_password_managers_banking_email_or_chat():
    from cua.skydive import private_window
    for t in ("Inbox (3) - me@gmail.com - Gmail", "WhatsApp", "Bitwarden", "HDFC Bank NetBanking", "Outlook", "Slack | general"):
        assert private_window(t, "chrome.exe"), t
    assert private_window("anything", "1password.exe") and private_window("x", "telegram.exe")
    assert not private_window("YouTube - Google Chrome", "chrome.exe")


def test_r6_4_two_or_more_words_go_to_gemini_the_local_filter_only_while_a_video_plays():
    from cua.skydive import decide_final
    for s in ("I said pause the song", "Right hello world five times", "What is the song?", "Open on windows"):
        assert decide_final(None, 0, False, s, 0)[0] == "new", s
    assert decide_final(None, 0, False, "Okay", 0)[0] == "ignore"
    assert decide_final(None, 0, False, "I love this song", 0, strict=True)[0] == "ignore"   # a video is playing
    assert decide_final("Play the song", 0, True, "I said pause the song", int(1e9))[0] == "new"


def test_r6_5_spoken_fixes_notebook_drive_to_right_i_said():
    from cua.skydive import fix_words, quick
    assert fix_words("Open notebook, And drive to hello world 5 times") == "Open Notepad, And write hello world 5 times"
    assert fix_words("right hello world") == "write hello world"
    assert fix_words("turn right") == "turn right" and fix_words("I said pause the song") == "pause the song"
    assert quick(fix_words("Open notebook"))[0].app.lower() == "notepad"


def test_r6_6_new_ops_close_tabs_open_edge_folders_window_screenshot():
    from cua.skydive import quick
    assert [(s.op, s.query) for s in quick("Close the YouTube tabs")] == [("close_tabs", "YouTube")]
    assert [(s.op, s.app) for s in quick("Open Edge")] == [("open_app", "edge")]
    assert [(s.op, s.name) for s in quick("go to pictures")] == [("open_folder", "Pictures")]
    assert [(s.op, s.app) for s in quick("Take a screenshot of only Notepad")] == [("screenshot", "Notepad")]
    assert quick("show the desktop")[0].op == "minimise_all"


def test_r6_7_play_and_pause_say_what_they_want_and_skip_when_already_so():
    from cua.skydive import player_want
    assert player_want("play the song") == "Play" and player_want("Pause the song") == "Pause"
    assert player_want("post a song") == "Pause" and player_want("resume") == "Play"


def test_r6_8_close_a_window_the_agent_did_not_open_needs_confirm():
    from cua.skydive import PlanStep as P, needs_confirm
    assert needs_confirm(P(op="close_window", app="Spotify"), own=False)
    assert not needs_confirm(P(op="close_window", app="notepad"), own=True)


def test_r6_9_known_folders_only():
    from cua.skydive import FOLDERS
    assert set(FOLDERS) == {"desktop", "documents", "downloads", "pictures"}


def test_r6_10_every_op_has_a_panel_label():
    import inspect
    from cua.skydive import OPS
    from cua.skydive_run import Skydive
    src = inspect.getsource(Skydive.step)
    for op in OPS:
        assert f'"{op}":' in src, op


def test_r6_11_more_mishearings_from_the_live_run():
    from cua.skydive import fix_words
    assert fix_words("Said pause the song") == "pause the song"
    assert fix_words("Copen notebook") == "open Notepad" and fix_words("Copin calculator") == "open calculator"


# ---------- round 7: instant commands, my browser, fixes from the voice test ----------

def test_r7_1_openings_are_removed():
    from cua.skydive import fix_words
    assert fix_words("I want you to increase my volume 100%.") == "increase my volume 100%."
    assert fix_words("Okay now i want you to close this tab") == "close this tab"
    assert fix_words("Okay close the file explorer") == "close the file explorer"
    assert fix_words("Okay, can you open notepad") == "open notepad"


def test_r7_2_instant_commands_need_no_gemini():
    from cua.skydive import fix_words, needs_ears, quick

    def q(s):
        st = quick(fix_words(s))
        assert st and not needs_ears(st), s
        return [(x.op, next((v for v in (x.app, x.key, x.query if x.op != "open_link" else None, x.name, x.level,
                                         x.direction, x.nth) if v is not None), None)) for x in st]
    assert q("Close this tab") == [("close_tab", None)]
    assert q("new tab") == [("key", "ctrl+t")] and q("go back") == [("key", "alt+left")]
    assert q("Okay close the file explorer") == [("close_window", "file explorer")]
    assert q("Pause the video") == [("media", "pause")] and q("play") == [("media", "play")]
    assert q("I want you to increase my volume 100%.") == [("set_volume", 100)]
    assert q("I want you to decrease my volume to 0%.") == [("set_volume", 0)]
    assert q("Okay, I want you to turn on 50% of my volume.") == [("set_volume", 50)]
    assert q("volume up") == [("set_volume", "up")] and q("turn the volume down") == [("set_volume", "down")]
    assert q("Open the first link") == [("open_link", 1)] and q("open the second video") == [("open_link", 2)]
    assert q("Go to local disk b") == [("open_folder", "B:")] and q("open d drive") == [("open_folder", "D:")]
    assert q("Open my resume") == [("open_file", "resume")]
    assert q("Open my edge browser") == [("open_app", "edge")]
    assert q("open notepad") == [("open_app", "notepad")]


def test_r7_3_folders_any_drive_or_folder_for_viewing():
    from cua.skydive import PlanStep as P, vet
    for n in ("B:", "D:", "Pictures", "C:\\Users"):
        assert vet(P(op="open_folder", name=n), "x", full=True)[0], n
    assert not vet(P(op="open_folder", name="..\\x"), "x", full=True)[0]


def test_r7_4_keys_are_never_guessed():
    from cua.skydive import PlanStep as P, vet
    assert not vet(P(op="key", key="tab"), "open the first link", full=True)[0]
    assert not vet(P(op="key", key="enter"), "open the first link", full=True)[0]
    assert vet(P(op="key", key="enter"), "press enter", full=True)[0]
    assert vet(P(op="key", key="ctrl+t"), "open a new tab", full=True)[0]


def test_r7_5_closing_a_named_app():
    from cua.skydive import close_needs_confirm
    assert not close_needs_confirm(own=True, matches=1, unsaved=False)
    assert not close_needs_confirm(own=False, matches=1, unsaved=False)
    assert close_needs_confirm(own=False, matches=1, unsaved=True)
    assert close_needs_confirm(own=False, matches=2, unsaved=False)


def test_r7_6_open_my_file_finds_the_newest_match(tmp_path):
    import os
    from cua.skydive import find_file
    (tmp_path / "Documents" / "old").mkdir(parents=True)
    a, b = tmp_path / "Documents" / "old" / "My Resume 2023.pdf", tmp_path / "Documents" / "resume_final.docx"
    a.write_text("x"), b.write_text("x"), (tmp_path / "Documents" / "resume.exe").write_text("x")
    os.utime(a, (1, 1))
    assert find_file("resume", [tmp_path / "Documents"]) == b
    assert find_file("nothing here", [tmp_path / "Documents"]) is None


def test_r7_7_my_browser_never_banking_or_payments_and_knows_the_default_browser():
    from cua.skydive import my_browser_site_ok, progid_exe
    assert my_browser_site_ok("Gmail") and my_browser_site_ok("LinkedIn")
    assert not my_browser_site_ok("HDFC NetBanking") and not my_browser_site_ok("PayPal")
    assert progid_exe("ChromeHTML") == "chrome.exe" and progid_exe("MSEdgeHTM") == "msedge.exe"


def test_r7_8_limits():
    from cua.skydive_run import DAY_CAP
    assert DAY_CAP == 260


def test_r7_9_a_gemini_timeout_is_retried_once(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from cua import skydive_run
    from cua.events import EventLog
    monkeypatch.setattr(skydive_run, "INTENT_TIMEOUT_S", 0.2)
    p, _ = _fake_planner(tmp_path, ['{"heard":"open notepad","kind":"plan","say":"x","steps":[{"op":"open_app","app":"Notepad"}]}'])
    real, calls = p.client.aio.models.generate_content_stream, []

    async def stream(**kw):
        calls.append(1)
        if len(calls) == 1:
            await asyncio.sleep(1)  # the first call hangs
        return await real(**kw)
    p.client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content_stream=stream)))

    async def go():
        call = skydive_run.IntentCall(p, "open notepad", None, "", EventLog(tmp_path / "e.jsonl", "t"))
        return await call.q.get(), call
    st, call = asyncio.run(go())
    assert st.op == "open_app" and call.error is None and len(calls) == 2 and p.sent == 2


def test_r7_10_my_browser_refuses_banking_and_never_screenshots(tmp_path):
    from cua.skydive import PlanStep as P, vet
    assert not vet(P(op="open_site", site="HDFC NetBanking"), "x", full=True, mine=True)[0]
    assert vet(P(op="open_site", site="Gmail"), "x", full=True, mine=True)[0]
    assert vet(P(op="open_site", site="Gmail"), "x", mine=True)[0]     # logged in: no login refusal


def test_r7_11_close_the_window_means_the_current_one():
    from cua.skydive import quick
    for s in ("Close the window", "close this window", "close the app"):
        assert [(x.op, x.app) for x in quick(s)] == [("close_window", "this")], s


def test_r7_12_every_runtime_helper_exists():
    import ast
    import inspect
    from cua import skydive_run
    tree = ast.parse(inspect.getsource(skydive_run))
    run_on_ui = {n.args[0].id for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "call"
                 and n.args and isinstance(n.args[0], ast.Name)}
    missing = [c for c in run_on_ui | {"default_browser_exe", "page_document", "known_folder", "save_clip"}
               if not callable(getattr(skydive_run, c, None))]
    assert len(run_on_ui) > 5 and not missing, missing


def test_r7_13_youtube_renames_the_player_button_after_a_press():
    from cua.skydive import player_button
    assert player_button(["Play", "Play keyboard shortcut k", "Pause"]) == "Play keyboard shortcut k"
    assert player_button(["Pause keyboard shortcut k"]).startswith("Pause")


def test_panel_hidden_from_capture_unless_record():
    import subprocess, sys
    from pathlib import Path
    from cua.skydive_run import panel_affinity
    assert panel_affinity(False) == 0x11  # WDA_EXCLUDEFROMCAPTURE (default)
    assert panel_affinity(True) == 0x0    # WDA_NONE: visible to screen recorders
    script = Path(__file__).resolve().parents[1] / "scripts" / "try_live.py"
    out = subprocess.run([sys.executable, str(script), "--help"], capture_output=True, text=True, timeout=120).stdout
    assert "--record" in out
