"""Real `dibs` processes on made-up machines."""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import DIBS, ROOT, SETTINGS, Farm
from herdr_dibs.agent import agent
from herdr_dibs.client import ceiling, gently


def names(state: dict, which: str) -> list[str]:
    return [j["label"] for j in state[which]]


def alive(pid: int) -> bool:
    try:
        return "Z" not in Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1][:3]
    except FileNotFoundError:
        return False


def pid_in(path: Path) -> int:
    end = time.time() + 15
    while time.time() < end:
        if path.exists() and path.read_text().strip():
            return int(path.read_text())
        time.sleep(0.05)
    raise AssertionError(f"{path} did not appear")


def gone(pid: int, seconds: float = 12) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        if not alive(pid):
            return True
        time.sleep(0.1)
    return False


def test_output_input_and_exit_code_stay_as_they_are(farm: Farm):
    p = subprocess.run([*DIBS, "run", "--kind", "node", "--", "sh", "-c", "cat; echo err >&2; exit 7"], env=farm.env,
                       input="in\n", capture_output=True, text=True, timeout=30)  # fmt: skip
    assert (p.returncode, p.stdout, p.stderr) == (7, "in\n", "err\n")


def test_the_job_knows_its_place(farm: Farm):
    r = farm.dibs("run", "--kind", "browser", "--", "sh", "-c", 'echo "$DIBS_MACHINE $DIBS_HOST $DIBS_CORES"')
    assert r.stdout == "big me@big 3\n"
    r = farm.dibs("run", "--needs", "printer", "--", "sh", "-c", 'echo "$DIBS_DEVICE $DIBS_DEVICE_ADDRESS [$DIBS_MACHINE]"')
    assert r.stdout == "printer-one 192.0.2.7 []\n"


def test_unknown_commands_and_signals(farm: Farm):
    assert farm.dibs("run", "--", "no-such-command").returncode == 127
    assert farm.dibs("run", "--", "sh", "-c", "kill -9 $$").returncode == 137


def test_a_third_browser_waits_until_one_is_done(farm: Farm):
    go = farm.tmp / "go"
    wait = f"while [ ! -e {go} ]; do sleep 0.1; done"
    for n in "ab":
        farm.start("run", "--kind", "browser", "--label", n, "--", "sh", "-c", wait)
    farm.until(lambda s: len(s["running"]) == 2)
    third = farm.start("run", "--kind", "browser", "--label", "c", "--", "echo", "third")
    state = farm.until(lambda s: names(s, "waiting") == ["c"])
    assert state["running"][0]["machine"] == "big"
    go.touch()
    out, err = third.communicate(timeout=20)
    assert out == "third\n" and third.returncode == 0
    assert farm.until(lambda s: not s["running"])["waiting"] == []


def test_waiting_says_who_holds_the_machines(farm: Farm):
    farm.start("run", "--kind", "time", "--label", "long", "--project", "game", "--", "sleep", "30")
    farm.until(lambda s: s["running"])
    r = farm.dibs("run", "--on", "big", "--wait", "1s", "--full-code", "9", "--", "true")
    assert r.returncode == 9
    assert "number 1 of 1 in line; big: a time job has it to itself. Now: big: game (long)" in r.stderr and "no place after" in r.stderr
    assert farm.status()["failures"][0]["what"] == "no place in time"


@pytest.mark.parametrize("sig", [signal.SIGKILL, signal.SIGTERM])
def test_a_killed_job_ends_with_all_it_started_and_gives_its_place_back(farm: Farm, sig: int):
    pid = farm.tmp / "pid"
    p = farm.start("run", "--on", "big", "--", "sh", "-c", f"setsid sleep 60 & echo $! > {pid}; wait")
    left = pid_in(pid)
    assert farm.status()["running"]
    os.kill(p.pid, sig)
    assert gone(left)
    state = farm.until(lambda s: not s["running"])
    assert state["failures"][0]["what"] == "killed"
    if sig == signal.SIGTERM:
        assert p.wait(10) == 143


def family(pid: int) -> list[int]:
    """The process and all that descend from it, as a program sees them that ends a whole tree."""
    rows = [line.split() for line in subprocess.run(["ps", "-eo", "pid=,ppid="], capture_output=True, text=True).stdout.splitlines()]
    found = [pid]
    for parent in found:
        found += [int(p) for p, pp in rows if int(pp) == parent]
    return found


@pytest.mark.parametrize("pause", [0, 0.1, 0.2, 0.3, 0.4, 0.6])
def test_a_place_is_free_at_once_when_the_whole_tree_is_killed(farm: Farm, pause: float):
    """Agents end a task so: first a request to every process in the tree, soon after that a kill, at whatever moment."""
    pid = farm.tmp / "pid"
    p = farm.start("run", "--on", "big", "--", "sh", "-c", f"setsid sleep 60 & echo $! > {pid}; wait")
    left = pid_in(pid)
    farm.until(lambda s: s["running"])
    tree = family(p.pid)
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for target in {*tree, *family(p.pid)}:
            with contextlib.suppress(ProcessLookupError):
                os.kill(target, sig)
        time.sleep(pause)
    assert gone(left)
    end = farm.until(lambda s: not s["running"])["failures"][0]
    # On a busy computer the request can end the work, and `dibs` report that, before the kill comes.
    assert end["what"] == "killed" or (end["what"], end["code"]) == ("failed", 143)


def test_inside_a_job_it_goes_straight_through(farm: Farm):
    r = farm.dibs("run", "--kind", "time", "--", *DIBS, "run", "--kind", "time", "--", "echo", "inner")
    assert (r.returncode, r.stdout) == (0, "inner\n")
    r = farm.dibs("run", "--kind", "node", "--", *DIBS, "run", "--needs", "printer", "--", "echo", "inner")
    assert r.returncode == 64 and "did not ask for a device" in r.stderr


def test_an_unreachable_machine_is_replaced_by_another_unless_named(farm: Farm):
    script = '[ "$DIBS_MACHINE" = small ] && echo ok || exit 75'
    r = farm.dibs("run", "--", "sh", "-c", script)
    assert (r.returncode, r.stdout) == (0, "ok\n") and "big could not be reached" in r.stderr
    assert farm.dibs("run", "--on", "small", "--", "sh", "-c", "exit 75").returncode == 75


def test_a_machine_that_never_takes_the_job_is_not_waited_for(farm: Farm):
    r = farm.dibs("run", "--kind", "build", "--", "sh", "-c", "exit 75")  # the small one never builds
    assert r.returncode == 75 and "could reach none of the machines" in r.stderr and "a folder beside the project" in r.stderr


def test_when_every_machine_is_unreachable_the_script_hears_75(farm: Farm):
    assert farm.dibs("run", "--", "sh", "-c", "exit 75").returncode == 75


def test_a_machine_that_failed_once_gets_another_try(farm: Farm):
    script = f'[ -e {farm.tmp}/once ] && echo "$DIBS_MACHINE" && exit; touch {farm.tmp}/once; exit 75'
    farm.settings(SETTINGS.replace("[devices", "[machines.off]\nssh = \"me@off\"\nnever = [\"browser\"]\n\n[devices", 1))
    r = farm.dibs("run", "--kind", "browser", "--", "sh", "-c", script)  # only "big" can do this
    assert (r.returncode, r.stdout) == (0, "big\n") and "big could not be reached" in r.stderr


def test_a_home_that_refuses_once_is_asked_again(farm: Farm):
    (farm.tmp / "refuse-me@home").touch()
    r = farm.dibs("run", "--", "sh", "-c", "echo $DIBS_MACHINE", env={"DIBS_HOME": "me@home"})
    assert r.stdout in ("big\n", "small\n") and "refuses the connection for now (Connection reset" in r.stderr


def test_a_silent_machine_is_skipped(farm: Farm):
    (farm.tmp / "down-me@big").touch()
    assert farm.dibs("run", "--", "sh", "-c", "echo $DIBS_MACHINE").stdout == "small\n"
    assert [m["up"] for m in farm.status()["machines"]] == [False, True]


def test_without_a_home_machines_run_and_devices_refuse(farm: Farm):
    away = {"DIBS_HOME": "me@home"}
    assert farm.dibs("run", "--", "sh", "-c", "echo $DIBS_MACHINE", env=away).stdout == "big\n"
    (farm.tmp / "down-me@home").touch()
    r = farm.dibs("run", "--kind", "node", "--needs", "nvidia", "--", "sh", "-c", 'echo "[$DIBS_MACHINE]"; exit 4', env=away)
    assert (r.returncode, r.stdout) == (4, "[]\n") and "running without a place" in r.stderr
    r = farm.dibs("run", "--needs", "printer", "--", "echo", "flash", env=away)
    assert (r.returncode, r.stdout) == (69, "") and "Not started" in r.stderr
    r = farm.dibs("run", "--needs", "printer", "--even-if-offline", "--", "echo", "flash", env=away)
    assert (r.returncode, r.stdout) == (0, "flash\n")
    assert farm.dibs("status", env=away).returncode == 69


def test_a_computer_that_never_heard_from_its_home_treats_every_label_as_a_device(farm: Farm):
    (farm.tmp / "down-me@home").touch()
    assert farm.dibs("run", "--needs", "printer", "--", "true", env={"DIBS_HOME": "me@home"}).returncode == 69


def test_a_lost_connection_is_made_again_and_the_place_is_kept(farm: Farm):
    p = farm.start("run", "--kind", "node", "--label", "long", "--", "sleep", "4")
    farm.until(lambda s: s["running"])
    children = Path(f"/proc/{p.pid}/task/{p.pid}/children").read_text().split()
    home = [c for c in children if b"_home" in Path(f"/proc/{c}/cmdline").read_bytes()]
    assert len(home) == 1

    def session() -> str:
        return next(iter(json.loads((farm.tmp / "state" / "state.json").read_text())["jobs"].values()))["session"]

    before = session()
    os.kill(int(home[0]), signal.SIGKILL)
    end = time.time() + 5
    while session() == before and time.time() < end:
        time.sleep(0.1)
    assert session() != before and farm.status()["running"][0]["lost"] is False
    assert p.wait(15) == 0
    assert farm.status()["running"] == [] and farm.status()["failures"] == []


def test_a_hold_outlives_its_command(farm: Farm):
    r = farm.dibs("hold", "--needs", "printer", "--for", "1h", "--label", "print")
    hold = r.stdout.strip()
    assert r.returncode == 0 and len(hold) == 12
    assert farm.dibs("run", "--needs", "printer", "--wait", "1s", "--", "true").returncode == 76
    assert farm.dibs("run", "--needs", "printer", "--hold", hold[:6], "--", "echo", "mine").stdout == "mine\n"
    assert farm.dibs("release", "printer-one").returncode == 0
    assert farm.dibs("run", "--needs", "printer", "--wait", "1s", "--", "echo", "free").stdout == "free\n"
    farm.dibs("hold", "--needs", "printer", "--for", "1s")
    assert farm.dibs("run", "--needs", "printer", "--", "echo", "after").stdout == "after\n"
    assert farm.dibs("hold", "--on", "big", "--for", "1h").returncode == 64


def test_off_on_front_and_end(farm: Farm):
    assert farm.dibs("off", "big", "small").returncode == 0
    for n in "ab":
        farm.start("run", "--label", n, "--", "sleep", "30")
        farm.until(lambda s, n=n: n in names(s, "waiting"))
    second = farm.status()["waiting"][1]
    assert farm.dibs("front", second["id"]).returncode == 0
    state = farm.status()
    assert names(state, "waiting") == ["b", "a"]
    assert farm.dibs("on", "small").returncode == 0
    farm.until(lambda s: names(s, "running") == ["b"])
    assert farm.dibs("end", second["id"][:5]).returncode == 0
    farm.until(lambda s: names(s, "running") == ["a"])
    assert farm.started[-1] and farm.dibs("end", "zzz").returncode == 64
    state = farm.status()
    assert state["new_failures"] == 1
    farm.dibs("seen")
    assert farm.status()["new_failures"] == 0


def test_agents_see_each_other_and_can_make_a_job_urgent(farm: Farm):
    farm.dibs("off", "big", "small")
    for n in "abc":
        extra = ["--urgent", "the release  waits"] if n == "b" else []
        farm.start("run", "--label", n, *extra, "--", "sleep", "30", env={"DIBS_AGENT": f"agent {n}"})
        farm.until(lambda s, n=n: n in names(s, "waiting"))
    state = farm.status()
    assert names(state, "waiting") == ["b", "a", "c"]
    b, a, c = state["waiting"]
    assert b["urgent"] == "the release waits" and not a["urgent"] and a["wait"] == 900 and a["agent"] == "agent a"
    text = farm.dibs("status", "--no-look").stdout
    assert 'of at most 15:00, by "agent a" on' in text and "URGENT: the release waits" in text
    ask = farm.dibs("urgent", c["id"][:5]).stdout
    assert '"agent a" on' in ask and '"agent c"' not in ask and "Goes first already: " + b["id"][:4] in ask
    assert names(farm.status(), "waiting") == ["b", "a", "c"]  # asking whom to ask changes nothing
    assert farm.dibs("urgent", c["id"], "me too; agreed with agent a").returncode == 0
    assert names(farm.status(), "waiting") == ["b", "c", "a"]
    assert farm.dibs("urgent", b["id"], "--off").returncode == 0
    assert names(farm.status(), "waiting") == ["c", "a", "b"]
    farm.dibs("on", "small")
    farm.until(lambda s: names(s, "running") == ["c"])
    assert farm.dibs("urgent", c["id"], "late").returncode == 64
    assert farm.dibs("urgent", c["id"]).returncode == 64


def test_the_name_of_the_agent(farm: Farm, tmp_path: Path):
    (tmp_path / "sessions").mkdir()
    (tmp_path / "sessions" / "41.json").write_text('{"sessionId": "s-1", "name": "The  fast game"}')
    env = {"DIBS_AGENT": "", "CLAUDE_CONFIG_DIR": str(tmp_path), "CLAUDE_PID": "41", "HC_TERMINAL_ID": ""}
    code = "import sys; sys.path.insert(0, 'src'); from herdr_dibs.agent import agent; print(agent())"
    for session, name in (("s-1", "The fast game"), ("another-one", "claude another-"), ("", "")):
        full = {**os.environ, **env, "CLAUDE_CODE_SESSION_ID": session}
        out = subprocess.run([sys.executable, "-c", code], env=full, cwd=ROOT, capture_output=True, text=True, check=True)
        assert out.stdout.strip() == name


def test_two_agents_with_the_same_name_can_be_told_apart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "sessions").mkdir()
    at = int(time.mktime((2026, 12, 25, 17, 16, 0, 0, 0, -1)))
    over = subprocess.Popen(["true"])
    over.wait()
    for pid, session, name, started in ((os.getpid(), "old", "A game", at - 9000), (os.getppid(), "new", "A game", at),
                                        (over.pid, "gone", "Slow", at - 9000), (1, "one", "Slow", at)):  # fmt: skip
        text = json.dumps({"sessionId": session, "name": name, "startedAt": started * 1000})
        (tmp_path / "sessions" / f"{pid}.json").write_text(text)
    (tmp_path / "sessions" / "2.json").write_text("half a fi")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("DIBS_AGENT", raising=False)
    for pid, session, name in ((os.getpid(), "old", "A game"), (os.getppid(), "new", "A game (started 17:16)"), (1, "one", "Slow")):
        monkeypatch.setenv("CLAUDE_PID", str(pid))
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", session)
        assert agent() == name


def test_a_project_brings_its_own_kinds(farm: Farm, tmp_path: Path):
    repo = tmp_path / "slicer"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    text = '[kinds.slicer]\nbase = "build"\ncores = 8\n[kinds.big-slicer]\nbase = "slicer"\ncores = 12\n'
    (repo / ".herdr-dibs.toml").write_text(text)
    r = farm.dibs("run", "--kind", "big-slicer", "--", "sh", "-c", "echo $DIBS_CORES", cwd=repo)
    assert r.stdout == "12\n"
    assert "unknown kind 'paint'" in farm.dibs("run", "--kind", "paint", "--", "true", cwd=repo).stderr
    (repo / ".herdr-dibs.toml").write_text('[kinds.slicer]\non = "big"\n')
    r = farm.dibs("run", "--kind", "slicer", "--", "echo", "no", cwd=repo)
    assert (r.returncode, r.stdout) == (64, "") and "never in this file" in r.stderr


def test_folders_can_share_one_turn(farm: Farm, tmp_path: Path):
    (tmp_path / "part-two").mkdir()
    farm.start("run", "--", "sleep", "20", cwd=tmp_path / "part-two")
    assert farm.until(lambda s: s["running"])["running"][0]["project"] == "grouped"


def test_measures_no_more_than_needed(farm: Farm):
    for _ in range(4):
        assert farm.dibs("run", "--", "true").returncode == 0
    assert sorted((farm.tmp / "probes").read_text().split()) == ["me@big", "me@small"]


def test_on_here(farm: Farm):
    farm.settings(SETTINGS + f'\n[machines.mine]\nssh = "me@mine"\nhostname = "{os.uname().nodename}"\ncores = 64\n')
    r = farm.dibs("run", "--on", "here", "--wait", "1s", "--mem", "0", "--", "sh", "-c", 'echo "$DIBS_MACHINE [$DIBS_HOST]"')
    assert r.stdout == "mine []\n" or "mine: busy" in r.stderr
    farm.settings(SETTINGS)
    r = farm.dibs("run", "--on", "here", "--", "echo", "just here")
    assert (r.returncode, r.stdout) == (0, "just here\n") and "not one of the shared machines" in r.stderr


MINE = '\n[machines.mine]\nssh = "me@mine"\nhostname = "{}"\ncores = 640\nby_request = true\n'
SHOW = ("--mem", "0", "--cores", "1", "--", "sh", "-c", 'echo "$DIBS_MACHINE [$DIBS_HOST]"')


def test_my_own_computer_measures_itself(farm: Farm):
    farm.settings(SETTINGS + MINE.format(os.uname().nodename))
    for name in ("big", "small"):
        (farm.tmp / f"down-me@{name}").touch()
    refused = farm.start("run", "--wait", "1s", *SHOW)
    assert farm.dibs("run", "--here-too", *SHOW).stdout == "mine []\n"
    refused.communicate()
    assert refused.returncode == 76


def test_nobody_logs_in_to_my_own_computer(farm: Farm):
    farm.settings(SETTINGS + MINE.format("another-computer"))
    assert farm.dibs("run", "--here-too", *SHOW).stdout in ("big [me@big]\n", "small [me@small]\n")
    farm.dibs("status")
    assert "me@mine" not in (farm.tmp / "probes").read_text()


def test_many_at_once_all_get_their_turn(farm: Farm):
    jobs = [farm.start("run", "--kind", "build", "--project", f"p{n % 3}", "--", "sh", "-c", f"echo {n}") for n in range(12)]
    assert sorted(int(j.communicate(timeout=60)[0]) for j in jobs) == list(range(12))
    assert farm.status()["running"] == farm.status()["waiting"] == []


def test_a_place_is_reclaimed_when_its_computer_is_gone(farm: Farm):
    """Both `dibs` and its guard vanish, as when a laptop is switched off: after a while the next job gets the place,
    and first ends what is left on the machine."""
    pid = farm.tmp / "pid"
    p = farm.start("run", "--on", "small", "--", "sh", "-c", f"setsid sleep 60 & echo $! > {pid}; wait")
    left = pid_in(pid)
    guard = subprocess.run(["pgrep", "-f", f"dibs-guard .*{farm.status()['running'][0]['id']}"], capture_output=True, text=True)
    for target in [*map(int, guard.stdout.split()), p.pid]:
        os.kill(target, signal.SIGKILL)
    farm.until(lambda s: s["running"] and s["running"][0]["lost"])
    path = farm.tmp / "state" / "state.json"
    state = json.loads(path.read_text())
    next(iter(state["jobs"].values()))["lost"] -= 700
    path.write_text(json.dumps(state))
    assert alive(left)
    assert farm.dibs("run", "--on", "small", "--", "echo", "next").stdout == "next\n"
    assert gone(left, 3)
    assert farm.status()["failures"][0]["what"] == "connection lost"


def test_a_waiting_job_that_was_killed_gets_no_place(farm: Farm):
    farm.dibs("off", "big", "small")
    p = farm.start("run", "--label", "dead", "--", "true")
    farm.until(lambda s: s["waiting"])
    p.kill()
    farm.until(lambda s: s["waiting"][0]["lost"])
    farm.dibs("on", "small")
    assert farm.dibs("run", "--on", "small", "--wait", "1s", "--", "echo", "alive").stdout == "alive\n"
    assert farm.status()["running"] == []


def test_a_failing_test_is_no_trouble(farm: Farm):
    assert farm.dibs("run", "--", "sh", "-c", "exit 3").returncode == 3
    state = farm.status()
    assert state["new_failures"] == 0 and [e["trouble"] for e in state["failures"]] == [False]
    farm.dibs("run", "--", "sh", "-c", "exit 255")
    assert farm.status()["new_failures"] == 1


def test_a_job_leaves_no_folder(farm: Farm, tmp_path: Path):
    env = {"HOME": str(tmp_path)}
    jobs = tmp_path / ".cache/herdr-dibs/jobs"
    r = farm.dibs("run", "--", "sh", "-c", 'mkdir -p ~/$DIBS_DIR && touch ~/$DIBS_DIR/x && ls -d ~/$DIBS_DIR', env=env)
    assert r.stdout.strip().startswith(str(jobs)) and list(jobs.iterdir()) == []
    p = farm.start("run", "--", "sh", "-c", "mkdir -p ~/$DIBS_DIR && sleep 60", env=env)
    farm.until(lambda s: list(jobs.iterdir()))
    p.kill()
    farm.until(lambda s: not list(jobs.iterdir()))


def test_a_handheld_takes_only_play(farm: Farm):
    handheld = '[machines.deck]\nssh = "me@deck"\ncores = 8\nlabels = ["handheld"]\nonly = ["play"]\n'
    farm.settings((farm.tmp / "config/settings.toml").read_text() + handheld)
    farm.machine("deck", 8, card=(3, 700))
    assert farm.dibs("run", "--kind", "play", "--", "sh", "-c", "echo $DIBS_MACHINE").stdout == "deck\n"
    r = farm.dibs("run", "--kind", "node", "--on", "deck", "--", "true")
    assert r.returncode == 64 and "takes no node jobs" in r.stderr
    farm.machine("deck", 8, card=(80, 700))  # somebody plays
    r = farm.dibs("run", "--kind", "play", "--wait", "1s", "--", "true")
    assert r.returncode in (0, 76)


def test_a_mistake_in_the_settings_ends_no_job(farm: Farm):
    path = farm.tmp / "config/settings.toml"
    good = path.read_text()
    farm.dibs("off", "small")
    running = farm.start("run", "--on", "big", "--cores", "all", "--", "sh", "-c", "sleep 4; echo done")
    farm.until(lambda s: s["running"])
    waiting = farm.start("run", "--on", "big", "--", "echo", "me too")
    farm.until(lambda s: s["waiting"])
    path.write_text(good + "\n[machines.new]\nword = 1\n")
    assert running.communicate(timeout=20)[0] == "done\n" and running.returncode == 0
    assert waiting.communicate(timeout=20)[0] == "me too\n" and waiting.returncode == 0


def test_a_project_changes_a_built_in_kind(farm: Farm, tmp_path: Path):
    repo = tmp_path / "game"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".herdr-dibs.toml").write_text("[kinds.browser]\ncores = 1\n[kinds.shots]\nbase = \"browser\"\nmem = 1\n")
    for kind in ("browser", "shots"):  # "small" has no graphics card, which a browser needs
        r = farm.dibs("run", "--kind", kind, "--", "sh", "-c", "echo $DIBS_MACHINE $DIBS_CORES", cwd=repo)
        assert r.stdout == "big 1\n", r.stderr


def test_durations_are_remembered(farm: Farm):
    for _ in range(2):
        farm.dibs("run", "--project", "p", "--label", "same", "--", "true")
    state = json.loads((farm.tmp / "state" / "state.json").read_text())
    assert len(state["times"]["p\t\tsame"]) == 2
    del state["times"]
    (farm.tmp / "state" / "state.json").write_text(json.dumps(state))
    farm.dibs("run", "--project", "p", "--label", "same", "--", "true")
    assert len(json.loads((farm.tmp / "state" / "state.json").read_text())["times"]["p\t\tsame"]) == 3


def test_who_got_no_place_in_time_goes_on_with_the_time_it_waited(farm: Farm):
    farm.start("run", "--on", "big", "--cores", "all", "--label", "long", "--", "sleep", "60")
    farm.until(lambda s: names(s, "running") == ["long"])
    again = ("run", "--on", "big", "--wait", "10s", "--label", "mine", "--", "true")
    first = farm.dibs(*again)
    assert first.returncode == 76 and "Start it again within 10 minutes" in first.stderr
    farm.start(*again)
    farm.start("run", "--on", "big", "--label", "other", "--", "true")
    farm.start(*again)  # a second one of the same work: the time counts only once
    state = farm.until(lambda s: len(s["waiting"]) == 3)
    waits = sorted((j["label"], j["secs"] >= 10) for j in state["waiting"])
    assert waits == [("mine", False), ("mine", True), ("other", False)]
    assert state["waiting"][0]["label"] == "mine" and 19 <= state["waiting"][0]["wait"] <= 22


def test_who_stops_a_waiting_job_and_starts_it_again_goes_on_with_its_time(farm: Farm):
    """To ask for fewer cores, or because its agent's computer ran out of memory."""
    farm.start("run", "--on", "big", "--cores", "all", "--label", "long", "--", "sleep", "60")
    farm.until(lambda s: names(s, "running") == ["long"])
    first = farm.start("run", "--on", "big", "--label", "mine", "--", "true")
    farm.until(lambda s: s["waiting"] and s["waiting"][0]["secs"] >= 4)
    farm.start("run", "--on", "big", "--label", "other", "--", "true")
    first.send_signal(signal.SIGTERM)
    assert first.wait(20) == 143
    farm.start("run", "--on", "big", "--cores", "2", "--label", "mine", "--", "true")
    state = farm.until(lambda s: len(s["waiting"]) == 2)
    assert next(j for j in state["waiting"] if j["label"] == "mine")["secs"] >= 4


def test_the_time_waited_counts_only_for_a_while_and_only_from_the_same_folder():
    from herdr_dibs.home import waited_before

    job = {"project": "p", "kind": "node", "label": "l", "checkout": "here:/a"}
    old = {"job": "p\tnode\tl\there:/a", "secs": 900.0, "at": 1000.0}
    assert waited_before({"waited": [old]}, job, 1500.0) == 900
    assert waited_before({"waited": [old]}, job, 1700.0) == 0
    assert waited_before({"waited": [old]}, {**job, "checkout": "here:/b"}, 1500.0) == 0
    assert waited_before({"waited": [{**old, "job": ""}]}, {**job, "label": ""}, 1500.0) == 0
    assert waited_before({"waited": [{**old, "spare": True}]}, job, 1500.0) == 0  # quiet work does not pass others this way
    assert waited_before({"waited": [{**old, "spare": True}]}, {**job, "spare": True}, 1500.0) == 900
    assert waited_before({"waited": [old]}, {**job, "spare": True}, 1500.0) == 900


def test_a_stopped_job_leaves_the_line_also_when_its_connection_just_broke(farm: Farm):
    farm.start("run", "--on", "big", "--cores", "all", "--label", "long", "--", "sleep", "60")
    farm.until(lambda s: names(s, "running") == ["long"])
    jobs = [farm.start("run", "--on", "big", "--label", f"w{n}", "--", "true") for n in range(4)]
    farm.until(lambda s: len(s["waiting"]) == 4)
    for p in jobs:
        home = subprocess.run(["pgrep", "-P", str(p.pid), "-f", "_home"], capture_output=True, text=True).stdout.split()
        p.send_signal(signal.SIGTERM)  # it is told to stop before it can see that the connection is gone
        for pid in home:
            os.kill(int(pid), signal.SIGKILL)
    assert [p.wait(20) for p in jobs] == [143] * 4
    assert farm.status()["waiting"] == []


def test_what_a_job_used_on_an_unreachable_machine_is_forgotten(farm: Farm):
    from herdr_dibs.home import Connection, Store
    from herdr_dibs.settings import Settings

    store = Store(farm.tmp / "state")
    job = {
        "id": "j1", "session": "s", "project": "p", "label": "l", "kind": "node", "base": "node", "from": "here", "on": [],
        "on_devices": [], "file": {}, "asked": {}, "status": "running", "since": 1.0, "started": 2.0, "deadline": 3.0, "machine": "big",
        "devices": [], "cores": 1, "used": {"cpu": 400, "mem": 1, "secs": 100}, "prep": 5,
    }  # fmt: skip
    with store.open() as state:
        state["jobs"]["j1"] = job
    connection = Connection(store)
    connection.good = Settings({"machines": {"big": {"ssh": "big"}, "small": {"ssh": "small"}}})
    connection.settings = lambda: connection.good
    assert not connection.heed({"op": "again"}, "j1", "s")
    back = store.read()["jobs"]["j1"]
    assert back["status"] == "waiting" and "used" not in back and "prep" not in back


def test_an_agent_hears_once_that_its_job_does_nothing(farm: Farm):
    from herdr_dibs.home import Store

    job = farm.start("run", "--kind", "browser", "--label", "stuck", "--", "sleep", "9")
    farm.until(lambda state: "stuck" in names(state, "running"))
    store = Store(next(farm.tmp.rglob("state.json")).parent)
    with store.open() as state:
        now = time.time()
        next(iter(state["jobs"].values()))["still"] = {"cpu": 0.0, "at": now, "since": now - 720}
    assert "DOES NOTHING for 12:0" in farm.dibs("status", "--no-look").stdout
    _, said = job.communicate(timeout=30)
    assert job.returncode == 0 and said.count("this job has done nothing on big for 12:0") == 1 and "Does it hang?" in said


def test_a_job_on_my_own_computer_lets_my_programs_go_first(farm: Farm):
    farm.settings(SETTINGS + MINE.format(os.uname().nodename))
    idle = "$(cat /sys/fs/cgroup$(cut -d: -f3 /proc/self/cgroup)/cpu.idle 2>/dev/null)"
    look = f"""echo "$(ps -o ni= -p $$ | tr -d ' ') {idle}"; echo '$HOME' "$1"; exit 7"""
    few = ("--mem", "0", "--cores", "1")
    r = farm.dibs("run", "--on", "mine", *few, "--", "sh", "-c", look, "sh", "$HOME %n")
    priority, words = r.stdout.splitlines()
    assert r.returncode == 7 and words == "$HOME $HOME %n"  # the command arrives as it was
    mine = os.nice(0)  # the tests themselves may run at a low priority
    assert priority in ("19", f"{mine} 1", "19 0")
    r = farm.dibs("run", "--on", "big", *few, "--", "sh", "-c", look)
    assert r.stdout.split()[0] == str(mine)
    assert farm.dibs("run", "--on", "mine", *few, "--", "no-such-command").returncode == 127


def test_a_job_on_my_own_computer_ends_when_it_is_told_to(farm: Farm):
    farm.settings(SETTINGS + MINE.format(os.uname().nodename))
    p = farm.start("run", "--on", "mine", "--mem", "0", "--cores", "1", "--", "sh", "-c", f"echo $$ > {farm.tmp}/pid; sleep 60")
    pid = pid_in(farm.tmp / "pid")
    p.terminate()
    assert p.wait(15) == 143 and gone(pid)


def test_work_for_a_quiet_moment_goes_last(farm: Farm):
    go = farm.tmp / "go"
    first = farm.start("run", "--on", "small", "--", "sh", "-c", f"while [ ! -e {go} ]; do sleep 0.1; done")
    farm.until(lambda s: len(s["running"]) == 1)
    log = farm.tmp / "log"
    quiet = farm.start("run", "--on", "small", "--when-quiet", "--label", "quiet", "--", "sh", "-c", f"echo quiet >> {log}")
    farm.until(lambda s: names(s, "waiting") == ["quiet"])
    other = farm.start("run", "--on", "small", "--label", "other", "--", "sh", "-c", f"echo other >> {log}")
    state = farm.until(lambda s: names(s, "waiting") == ["other", "quiet"])
    assert [j["spare"] for j in state["waiting"]] == [False, True] and state["waiting"][1]["wait"] == 43200
    assert "only when nobody else waits" in farm.dibs("status", "--no-look").stdout
    go.touch()
    assert [p.wait(20) for p in (first, quiet, other)] == [0, 0, 0] and log.read_text() == "other\nquiet\n"


def test_a_job_hears_all_its_cores_when_fewer_are_counted(farm: Farm):
    farm.settings(SETTINGS.replace("[projects]", "[kinds.node]\ncores = 3\nidle = 1\n[projects]"))
    p = farm.start("run", "--on", "small", "--", "sh", "-c", 'echo "$DIBS_CORES"; sleep 2')
    state = farm.until(lambda s: len(s["running"]) == 1)
    assert next(m for m in state["machines"] if m["name"] == "small")["booked"] == 2
    assert p.communicate(timeout=20)[0] == "3\n"


def test_a_changed_setting_counts_for_jobs_that_wait_already(farm: Farm):
    one = "[machines.big]\nssh = 'me@big'\ncores = 16\njobs = 1\n"
    farm.settings(one)
    first = farm.start("run", "--", "sleep", "15")
    farm.until(lambda s: s["running"])
    second = farm.start("run", "--", "true")
    farm.until(lambda s: s["waiting"] and "has its 1 job" in s["waiting"][0]["why"])
    farm.settings("[machines.big\n")  # a mistake changes nothing
    time.sleep(1.5)
    assert first.poll() is None and second.poll() is None
    farm.settings(one.replace("jobs = 1", "jobs = 2"))
    assert second.wait(10) == 0 and first.poll() is None
    assert first.wait(30) == 0


def test_a_machine_taken_out_of_the_settings_does_not_end_the_job_that_runs_there(farm: Farm):
    p = farm.start("run", "--on", "small", "--", "sh", "-c", "sleep 11; echo done")
    farm.until(lambda s: s["running"])
    farm.settings("[machines.big]\nssh = 'me@big'\ncores = 16\n")
    out, err = p.communicate(timeout=40)
    assert (p.returncode, out) == (0, "done\n") and "Traceback" not in err


def test_the_cores_of_earlier_runs_count(farm: Farm):
    farm.settings("[machines.big]\nssh = 'me@big'\ncores = 8\n")
    farm.machine("big", 8)
    (farm.tmp / "state").mkdir(exist_ok=True)
    row = {"at": time.time() - 60, "what": "ended", "code": 0, "secs": 30, "id": "0" * 12, "project": "game", "label": "rules",
           "kind": "node", "machine": "big", "devices": [], "from": "x", "used": {"cores": 1.44, "mem": 0.1}}  # fmt: skip
    (farm.tmp / "state/history.jsonl").write_text(json.dumps(row) + "\n")
    start = ("run", "--kind", "node", "--project", "game", "--cores", "6", "--mem", "0")
    jobs = [farm.start(*start, "--label", "rules", "--", "sh", "-c", 'echo "$DIBS_CORES"; sleep 4') for _ in range(3)]
    state = farm.until(lambda s: len(s["running"]) == 3)
    assert round(state["machines"][0]["booked"], 1) == 4.5
    new = farm.start(*start, "--label", "new", "--", "true")  # new work counts for all six
    waiting = farm.until(lambda s: s["waiting"] and "in use" in s["waiting"][0]["why"])["waiting"][0]
    assert waiting["counts"] == {"big": 6}
    assert new.wait(30) == 0
    assert [p.communicate(timeout=20)[0] for p in jobs] == ["6\n"] * 3


def test_the_memory_of_earlier_runs_counts(farm: Farm):
    farm.settings("[machines.big]\nssh = 'me@big'\ncores = 16\n")
    farm.machine("big", 16, mem=64, free=20)
    (farm.tmp / "state").mkdir(exist_ok=True)
    row = {"at": time.time() - 60, "what": "ended", "code": 0, "secs": 30, "id": "0" * 12, "project": "game", "label": "pages",
           "kind": "node", "machine": "big", "devices": [], "from": "x", "used": {"cores": 1, "mem": 30.0}}  # fmt: skip
    (farm.tmp / "state/history.jsonl").write_text(json.dumps(row) + "\n")
    farm.dibs("status")  # measures the machine
    r = farm.dibs("run", "--kind", "node", "--project", "game", "--label", "pages", "--wait", "10s", "--", "true")
    assert r.returncode == 76 and "too little free memory for the 30 GB it used before" in r.stderr
    assert farm.dibs("run", "--kind", "node", "--project", "game", "--label", "other", "--", "true").returncode == 0


def test_a_job_whose_program_vanished_from_the_line_is_said_never_to_have_started(farm: Farm):
    long = farm.start("run", "--on", "small", "--", "sleep", "30")
    farm.until(lambda s: s["running"])
    p = farm.start("run", "--on", "small", "--label", "w", "--", "true")
    farm.until(lambda s: s["waiting"])
    p.kill()
    farm.until(lambda s: s["waiting"] and s["waiting"][0]["lost"])
    path = farm.tmp / "state" / "state.json"
    state = json.loads(path.read_text())
    next(j for j in state["jobs"].values() if j["label"] == "w")["lost"] -= 700
    path.write_text(json.dumps(state))
    state = farm.until(lambda s: not s["waiting"])
    assert state["failures"][0]["what"] == "connection lost, never started"
    long.terminate()
    long.wait(15)


def test_a_folder_name_that_says_nothing_is_no_project(farm: Farm):
    (farm.tmp / "copy" / "test").mkdir(parents=True)
    script = farm.tmp / "copy" / "test" / "remote.sh"
    script.write_text("#!/bin/sh\necho ran\n")
    script.chmod(0o755)
    few = ("--mem", "0", "--cores", "0.1")
    r = farm.dibs("run", *few, "--", str(script))
    assert r.stdout == "ran\n" and "counts as a project called 'test'" in r.stderr and "--project NAME" in r.stderr
    r = farm.dibs("run", *few, "--project", "thing", "--", str(script))
    assert r.stdout == "ran\n" and "counts as" not in r.stderr


def test_a_copy_outside_git_counts_for_the_project_of_its_agent(farm: Farm):
    (farm.tmp / "copy" / "test").mkdir(parents=True)
    script = farm.tmp / "copy" / "test" / "remote.sh"
    script.write_text("#!/bin/sh\necho ran\n")
    script.chmod(0o755)
    few, one = ("--mem", "0", "--cores", "0.1"), {"DIBS_AGENT": "one"}
    copy = lambda agent: farm.dibs("run", *few, "--", str(script), env={"DIBS_AGENT": agent}).stderr  # noqa: E731
    assert "project called 'test'" in copy("one")  # nothing is known about this agent yet
    farm.dibs("run", *few, "--project", "thing", "--", "true", env=one)
    assert "counts for thing" in copy("one") and "project called 'test'" in copy("two")
    farm.dibs("run", *few, "--project", "thing", "--", "true", env=one)
    farm.dibs("run", *few, "--project", "other", "--", "true", env=one)
    assert "counts for thing" in copy("one")  # three of four: one job for something else does not change what it works for
    for _ in range(2):
        farm.dibs("run", *few, "--project", "other", "--", "true", env=one)
    assert "project called 'test'" in copy("one")  # it could be either


def test_a_folder_that_is_gone_is_said_plainly(farm: Farm):
    gone = farm.tmp / "gone"
    gone.mkdir()
    r = subprocess.run(["sh", "-c", 'rmdir "$PWD" && exec "$@"', "sh", *DIBS, "run", "--", "true"], cwd=gone, env=farm.env,
                       capture_output=True, text=True, timeout=25)  # fmt: skip
    assert r.returncode == 64 and "no longer exists" in r.stderr and "Traceback" not in r.stderr


def test_a_job_on_my_own_computer_cannot_take_all_of_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    if gently(["true"], 1)[1] == 0:
        pytest.skip("no systemd that sets limits here")
    look, most = gently(["sh", "-c", "cd /sys/fs/cgroup$(cut -d: -f3 /proc/self/cgroup) && cat memory.max memory.swap.max"], 0.1)
    r = subprocess.run(look, capture_output=True, text=True, timeout=20)
    assert most == 0.1 and r.stdout.split() == [str(102 * 1024 * 1024), "0"]
    if os.environ.get("DIBS_TEST_KILL"):  # only when asked for: a desktop tells its person about every such end
        r = subprocess.run(gently([sys.executable, "-c", "x = b'1' * 400_000_000; print('had it')"], 0.1)[0],
                           capture_output=True, text=True, timeout=20)  # fmt: skip
        assert r.returncode in (137, -signal.SIGKILL) and "had it" not in r.stdout

    monkeypatch.setattr("herdr_dibs.client.MOST_TASKS", 30)
    again = tmp_path / "again.py"  # starts itself again, for ever if it may; the 200 is only there in case the limit fails
    again.write_text("import subprocess, sys\nn = int(sys.argv[1])\nprint('x', flush=True)\n"
                     "sys.exit(n < 200 and subprocess.run([sys.executable, __file__, str(n + 1)]).returncode)\n")  # fmt: skip
    r = subprocess.run(gently([sys.executable, str(again), "0"], 0.5)[0], capture_output=True, text=True, timeout=20)
    assert r.returncode != 0 and 5 < r.stdout.count("x") <= 30


def test_jobs_on_my_own_computer_share_the_cores_that_i_do_not_keep(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    if gently(["true"], 1)[1] == 0 or (os.cpu_count() or 1) < 2:
        pytest.skip("no systemd that sets limits here")
    group = f"dibstest{os.getpid()}.slice"  # not the group of the real jobs on this computer
    monkeypatch.setattr("herdr_dibs.client.TOGETHER", group)
    look = "cd /sys/fs/cgroup$(cut -d: -f3 /proc/self/cgroup)/.. && pwd && cat cpu.max cpu.idle"
    try:
        said = [subprocess.run(gently(["sh", "-c", look], 0.5, 1.5)[0], capture_output=True, text=True, timeout=20).stdout for _ in "ab"]
        assert said[0] == said[1] and said[0].split()[1:] == ["150000", "100000", "1"] and group in said[0]
        free = subprocess.run(gently(["sh", "-c", look], 0.5, os.cpu_count())[0], capture_output=True, text=True, timeout=20).stdout
        assert group not in free  # all cores are for jobs: nothing to limit
    finally:
        subprocess.run(["systemctl", "--user", "revert", group], capture_output=True)
        subprocess.run(["systemctl", "--user", "stop", group], capture_output=True)


@pytest.mark.parametrize(("cores", "keep", "may"), [(640, 636, 4), (0, 0, os.cpu_count())])
def test_the_home_says_how_many_cores_jobs_may_use_on_my_own_computer(farm: Farm, cores: int, keep: int, may: int):
    farm.settings(SETTINGS + MINE.format(os.uname().nodename).replace("cores = 640", f"cores = {cores}\nkeep = {keep}"))
    program = farm.tmp / "dibs-look.py"
    program.write_text("import sys; from herdr_dibs import cli, client\n"
                       "client.gently = lambda command, most, cores: (print('may use', round(cores), flush=True), (command, 0))[1]\n"
                       "sys.exit(cli.main(sys.argv[1:]))\n")  # fmt: skip
    env = {**farm.env, "PYTHONPATH": str(Path(__file__).parent.parent / "src")}
    r = subprocess.run([sys.executable, str(program), "run", "--here-too", "--on", "mine", "--", "true"], env=env,
                       capture_output=True, text=True, timeout=25)  # fmt: skip
    assert r.stdout == f"may use {may}\n", r.stderr


def test_a_large_job_may_have_what_it_asked_for():
    half = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 1024**3 / 2
    assert ceiling(1) == round(half, 1) and ceiling(half * 2) == round(half * 2.5, 1)
