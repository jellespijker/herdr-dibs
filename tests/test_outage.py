"""The network fails, the home is busy or forgets: no job may be lost, and none may start in a crowd."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from conftest import DIBS, Farm
from herdr_dibs.home import Store
from test_jobs import alive, gone, names, pid_in

AWAY = {"DIBS_HOME": "me@home"}  # over the made-up ssh, with the same folder as the home that `farm.status()` asks


def cut(farm: Farm, *jobs: subprocess.Popen) -> None:
    """The network is gone: connections end, new ones fail."""
    (farm.tmp / "down-me@home").touch()
    for p in jobs:
        homes = subprocess.run(["pgrep", "-P", str(p.pid), "-f", " _home|me@home"], capture_output=True, text=True).stdout.split()
        for pid in homes:
            os.kill(int(pid), signal.SIGKILL)


def mend(farm: Farm) -> None:
    (farm.tmp / "down-me@home").unlink()


def forget(farm: Farm) -> None:
    for name in ("state.json", "turn.json"):
        (farm.tmp / "state" / name).unlink(missing_ok=True)


def fill(farm: Farm, go: str = "go") -> subprocess.Popen:
    wait = f"while [ ! -e {farm.tmp}/{go} ]; do sleep 0.1; done"
    p = farm.start("run", "--on", "small", "--label", "long", "--", "sh", "-c", wait, env=AWAY)
    farm.until(lambda s: names(s, "running") == ["long"])
    return p


def test_jobs_in_line_wait_through_an_outage_and_do_not_start_all_at_once(farm: Farm):
    long = fill(farm)
    jobs = [farm.start("run", "--on", "small", "--label", f"w{n}", "--", "sh", "-c", 'echo "[$DIBS_MACHINE]"', env=AWAY) for n in range(3)]
    farm.until(lambda s: len(s["waiting"]) == 3)
    before = {j["label"]: j["secs"] for j in farm.status()["waiting"]}
    cut(farm, long, *jobs)
    time.sleep(3)
    assert [p.poll() for p in [long, *jobs]] == [None] * 4
    mend(farm)
    state = farm.until(lambda s: len(s["waiting"]) == 3 and not any(j["lost"] for j in s["waiting"] + s["running"]), 30)
    assert all(j["secs"] >= before[j["label"]] + 3 for j in state["waiting"])
    (farm.tmp / "go").touch()
    assert [p.communicate(timeout=25)[0] for p in jobs] == ["[small]\n"] * 3
    assert long.wait(10) == 0 and farm.until(lambda s: not s["running"])["failures"] == []


def test_a_home_that_forgot_everything_hears_it_from_the_jobs(farm: Farm):
    long = fill(farm)
    waits = farm.start("run", "--on", "small", "--label", "next", "--wait", "5m", "--", "echo", "done", env=AWAY)
    farm.until(lambda s: names(s, "waiting") == ["next"])
    time.sleep(2)
    cut(farm, long, waits)
    forget(farm)
    mend(farm)
    state = farm.until(lambda s: names(s, "running") == ["long"] and names(s, "waiting") == ["next"], 30)
    assert state["running"][0]["machine"] == "small" and state["running"][0]["cores"] == 1
    assert state["running"][0]["secs"] >= 2 and state["waiting"][0]["secs"] >= 2 and 290 < state["waiting"][0]["wait"] <= 303
    (farm.tmp / "go").touch()
    assert waits.communicate(timeout=40)[0] == "done\n" and long.wait(10) == 0


def test_a_job_that_ends_while_the_home_is_away_gives_its_place_back_later(farm: Farm):
    long = fill(farm)
    cut(farm, long)
    (farm.tmp / "go").touch()
    assert long.wait(20) == 0  # the script does not wait for the network
    assert farm.status()["running"]
    mend(farm)
    state = farm.until(lambda s: not s["running"], 30)
    assert state["failures"] == []


def test_a_wait_ends_in_time_also_without_the_home(farm: Farm):
    fill(farm)
    p = farm.start("run", "--on", "small", "--wait", "11s", "--", "echo", "never", env=AWAY)
    farm.until(lambda s: len(s["waiting"]) == 1)
    cut(farm, p)
    out, err = p.communicate(timeout=25)
    assert (p.returncode, out) == (76, "") and "the home could not be reached" in err


def test_a_place_given_just_as_the_connection_broke_is_told_again(farm: Farm):
    long = fill(farm)
    p = farm.start("run", "--on", "small", "--label", "next", "--", "echo", "mine", env=AWAY)
    farm.until(lambda s: names(s, "waiting") == ["next"])
    cut(farm, p, long)
    path = farm.tmp / "state" / "state.json"
    state = json.loads(path.read_text())
    job = next(j for j in state["jobs"].values() if j["label"] == "next")
    job |= {"status": "running", "started": time.time(), "machine": "big", "cores": 1, "mem": 1, "vram": 0, "alone": False, "overdue": 60}
    path.write_text(json.dumps(state))
    mend(farm)
    assert p.communicate(timeout=25)[0] == "mine\n"


def test_without_a_home_only_a_few_start_at_once(farm: Farm):
    (farm.tmp / "down-me@home").touch()
    log = farm.tmp / "log"
    script = f"echo + >> {log}; sleep 1; echo - >> {log}"
    jobs = [farm.start("run", "--", "sh", "-c", script, env=AWAY) for _ in range(5)]
    assert [p.wait(30) for p in jobs] == [0] * 5
    now = most = 0
    for sign in log.read_text().split():
        now += 1 if sign == "+" else -1
        most = max(most, now)
    assert most == 2


def test_a_new_job_waits_a_moment_for_a_home_that_was_just_there(farm: Farm):
    env = AWAY | {"DIBS_PATIENCE": "30"}
    assert farm.dibs("run", "--", "true", env=env).returncode == 0
    (farm.tmp / "down-me@home").touch()
    p = farm.start("run", "--", "sh", "-c", 'echo "[$DIBS_MACHINE]"', env=env)
    time.sleep(2)
    mend(farm)
    out, err = p.communicate(timeout=25)
    assert out in ("[big]\n", "[small]\n") and "does not answer for now" in err


def test_what_runs_on_when_ssh_lost_its_machine_is_ended(farm: Farm):
    pid = farm.tmp / "pid"
    script = f"setsid sleep 60 > /dev/null 2>&1 & echo $! > {pid}"
    r = farm.dibs("run", "--on", "small", "--", "sh", "-c", f"{script}; exit 255")
    assert r.returncode == 255 and gone(pid_in(pid), 3)
    r = farm.dibs("run", "--on", "small", "--", "sh", "-c", f"{script}; touch {farm.tmp}/down-me@small; exit 255")
    left = pid_in(pid)
    assert r.returncode == 255
    if alive(left):  # that machine could not be reached; the next job there does it
        (farm.tmp / "down-me@small").unlink()
        assert farm.dibs("run", "--on", "small", "--", "true").returncode == 0 and gone(left, 3)


def test_many_connections_that_break_together_come_back(farm: Farm):
    long = fill(farm)
    jobs = [farm.start("run", "--on", "small", "--label", f"w{n}", "--project", f"p{n % 3}", "--", "echo", str(n), env=AWAY)
            for n in range(12)]  # fmt: skip
    farm.until(lambda s: len(s["waiting"]) == 12, 30)
    for _ in range(3):  # a network that comes and goes
        cut(farm, long, *jobs)
        time.sleep(1)
        mend(farm)
        time.sleep(2)
    (farm.tmp / "go").touch()
    assert sorted(int(p.communicate(timeout=60)[0]) for p in jobs) == list(range(12))
    state = farm.until(lambda s: not s["running"] and not s["waiting"])
    assert state["failures"] == []


def test_a_long_line_is_judged_once_not_by_everybody(farm: Farm):
    fill(farm)
    for n in range(10):
        farm.start("run", "--on", "small", "--label", f"w{n}", "--", "true", env=AWAY)
    farm.until(lambda s: len(s["waiting"]) == 10, 30)
    path, seen, end = farm.tmp / "state" / "turn.json", set(), time.time() + 5
    while time.time() < end:
        try:
            seen.add(json.loads(path.read_text())["at"])
        except (OSError, ValueError):
            pass
        time.sleep(0.02)
    assert 3 <= len(seen) <= 20  # about once a second; it was ten times that


def test_the_time_that_nobody_reached_the_home_does_not_count(farm: Farm):
    long = fill(farm)
    cut(farm, long)
    farm.until(lambda s: s["running"][0]["lost"])
    turn, path = farm.tmp / "state" / "turn.json", farm.tmp / "state" / "state.json"
    state, judged = json.loads(path.read_text()), json.loads(turn.read_text())
    next(iter(state["jobs"].values()))["lost"] -= 8 * 3600  # a whole night without a network
    path.write_text(json.dumps(state))
    turn.write_text(json.dumps(judged | {"at": judged["at"] - 8 * 3600}))
    assert farm.status()["running"][0]["lost"]  # its place is kept, and no other job ends its work
    mend(farm)
    farm.until(lambda s: not s["running"][0]["lost"], 30)
    (farm.tmp / "go").touch()
    assert long.wait(10) == 0


def test_a_job_seen_at_work_keeps_its_place_without_us(farm: Farm):
    long = fill(farm)
    cut(farm, long)
    farm.until(lambda s: s["running"][0]["lost"])
    path = farm.tmp / "state" / "state.json"

    def change(**what: float) -> None:
        state = json.loads(path.read_text())
        next(iter(state["jobs"].values())).update(what)
        path.write_text(json.dumps(state))

    change(lost=time.time() - 3000, at_work=time.time() - 60)
    assert farm.status()["running"]
    change(lost=time.time() - 3000, at_work=time.time() - 900)
    assert not farm.status()["running"]
    mend(farm)


def test_the_state_is_only_read_again_when_it_changed(tmp_path: Path):
    store = Store(tmp_path / "state")
    with store.open() as state:
        state["off"] = ["big"]
    first = store.look(store.stamp())
    assert first["off"] == ["big"] and store.look(store.stamp()) is first
    with Store(tmp_path / "state").open() as state:
        state["off"] = []
    assert store.look(store.stamp())["off"] == []


def test_nothing_is_written_when_nothing_changed_and_the_lock_can_be_seen(tmp_path: Path):
    store = Store(tmp_path / "state")
    with store.open() as state:
        state["used"] = {"b": 1.25, "a": 1 / 3}
        assert Store(tmp_path / "state").in_use()
    assert not store.in_use()
    before = store.stamp()
    with store.open() as state:
        assert state["used"] == {"b": 1.25, "a": 1 / 3}
    assert store.stamp() == before
    with store.open() as state:
        state["used"]["a"] = 2
    assert store.stamp() != before


def test_a_long_line_goes_on_when_somebody_keeps_the_lock_for_a_moment(farm: Farm):
    farm.start("run", "--on", "big", "--cores", "all", "--label", "long", "--", "sleep", "3")
    farm.until(lambda s: names(s, "running") == ["long"])
    jobs = [farm.start("run", "--on", "big", "--label", f"w{n}", "--", "true") for n in range(12)]
    assert [p.wait(40) for p in jobs] == [0] * 12
    assert farm.status()["waiting"] == farm.status()["running"] == []


def test_a_home_that_cannot_write_says_why_and_the_job_goes_on_when_it_can_again(farm: Farm):
    lock = farm.tmp / "state/lock"
    farm.status()
    lock.unlink()
    lock.mkdir()  # as with a full disk: the program starts, but cannot do its work
    r = farm.dibs("status", "--no-look")
    assert r.returncode == 69 and str(lock) in r.stderr
    p = farm.start("run", "--on", "small", "--", "echo", "ran")
    time.sleep(4)
    assert p.poll() is None
    lock.rmdir()
    out, err = p.communicate(timeout=40)
    assert (p.returncode, out) == (0, "ran\n") and err.count("the home cannot do its work") == 1


def test_a_trouble_that_is_over_is_not_blamed_for_a_later_outage(farm: Farm):
    long, lock = fill(farm), farm.tmp / "state/lock"
    p = farm.start("run", "--on", "small", "--label", "w", "--wait", "22s", "--", "true", env=AWAY)
    farm.until(lambda s: names(s, "waiting") == ["w"])
    lock.unlink()
    lock.mkdir()
    time.sleep(4)
    lock.rmdir()
    farm.until(lambda s: len(s["waiting"]) == 1 and not s["waiting"][0]["lost"], 15)
    cut(farm, long, p)
    err = p.communicate(timeout=40)[1]
    assert "the home cannot do its work" in err and "the home could not be reached" in err.splitlines()[-1], err
    mend(farm)
    (farm.tmp / "go").touch()
    assert long.wait(30) == 0


def test_a_job_goes_on_when_its_messages_cannot_be_written(farm: Farm):
    """A full disk under a log file: jobs in line stopped at the next message, and their work never ran."""
    long, ran = fill(farm), farm.tmp / "ran"
    with open("/dev/full", "w") as full:
        p = subprocess.Popen([*DIBS, "run", "--on", "small", "--label", "w", "--", "touch", str(ran)], env=farm.env | AWAY, stderr=full)
        farm.until(lambda s: names(s, "waiting") == ["w"])
        time.sleep(3)
        assert p.poll() is None
        (farm.tmp / "go").touch()
        assert p.wait(25) == 0 and ran.exists() and long.wait(10) == 0


FULL = """
import subprocess, sys, threading
root = sys.argv.pop(1)
sys.path.insert(0, root + "/src")
sys.argv[0] = root + "/bin/dibs"  # what it starts of itself is the real one
left = {"thread": 4, "process": 4}
def full(what, begin, error, first):
    count = [0]
    def start(*args, **more):
        count[0] += 1
        if count[0] > first and left[what]:
            left[what] -= 1
            raise error
        return begin(*args, **more)
    return start
threading.Thread.start = full("thread", threading.Thread.start, RuntimeError("can't start new thread"), 0)
subprocess.Popen.__init__ = full("process", subprocess.Popen.__init__, BlockingIOError(11, "Resource temporarily unavailable"), 0)
from herdr_dibs.cli import main
code = main()
print("left", left["thread"], left["process"], file=sys.stderr)
sys.exit(code)
"""


def test_a_job_outlives_a_moment_in_which_this_computer_can_start_nothing(farm: Farm) -> None:
    """A script that starts itself without end takes every place for processes; a job in line must wait, not crash."""
    run = farm.tmp / "full.py"
    run.write_text(FULL)
    root = Path(__file__).parent.parent
    p = subprocess.run(
        [sys.executable, run, root, "run", "--on", "small", "--", "echo", "it ran"],
        env=farm.env, cwd=farm.tmp, capture_output=True, text=True, timeout=100,
    )  # fmt: skip
    assert (p.returncode, p.stdout) == (0, "it ran\n"), p.stderr
    assert "left 0 0" in p.stderr  # it did meet all of that
    assert "without a place" not in p.stderr
    assert all(m["up"] for m in farm.status()["machines"] if m["name"] == "small")  # nor was the other machine blamed


def vanish(farm: Farm, p: subprocess.Popen, job: str) -> None:
    """`dibs` and its guard are gone at once, as when their computer restarts."""
    guard = subprocess.run(["pgrep", "-f", f"dibs-guard .*{job}"], capture_output=True, text=True).stdout.split()
    for target in [*map(int, guard), p.pid]:
        os.kill(target, signal.SIGKILL)


def test_ending_a_job_whose_computer_is_gone_frees_its_place_and_ends_its_work_at_once(farm: Farm):
    pid = farm.tmp / "pid"
    p = farm.start("run", "--on", "small", "--", "sh", "-c", f"setsid sleep 60 & echo $! > {pid}; wait")
    left = pid_in(pid)
    job = farm.status()["running"][0]["id"]
    vanish(farm, p, job)
    farm.until(lambda s: s["running"] and s["running"][0]["lost"])
    assert alive(left)
    assert farm.dibs("end", job).returncode == 0
    state = farm.status()
    assert state["running"] == [] and state["failures"][0]["what"] == "killed"
    assert gone(left, 3)  # without a next job on that machine


def test_ending_a_lost_job_on_a_machine_that_is_away_leaves_its_work_to_the_next_job(farm: Farm):
    pid = farm.tmp / "pid"
    p = farm.start("run", "--on", "small", "--", "sh", "-c", f"setsid sleep 60 & echo $! > {pid}; wait")
    left = pid_in(pid)
    job = farm.status()["running"][0]["id"]
    vanish(farm, p, job)
    farm.until(lambda s: s["running"] and s["running"][0]["lost"])
    (farm.tmp / "down-me@small").touch()
    r = farm.dibs("end", job)
    assert r.returncode == 0 and "could not be reached" in r.stderr and farm.status()["running"] == []
    (farm.tmp / "down-me@small").unlink()
    assert alive(left)
    assert farm.dibs("run", "--on", "small", "--", "true").returncode == 0 and gone(left, 3)


def test_a_job_that_was_ended_during_an_outage_stops_when_the_network_is_back(farm: Farm):
    long = fill(farm)
    waits = farm.start("run", "--on", "small", "--label", "next", "--", "echo", "never", env=AWAY)
    farm.until(lambda s: names(s, "waiting") == ["next"])
    cut(farm, long, waits)
    state = farm.until(lambda s: all(j["lost"] for j in s["running"] + s["waiting"]))
    for job in state["waiting"] + state["running"]:
        assert farm.dibs("end", job["id"]).returncode == 0
    state = farm.status()
    assert state["running"] == state["waiting"] == []
    mend(farm)
    assert long.wait(30) == 143
    assert waits.communicate(timeout=30)[0] == "" and waits.returncode == 143
    state = farm.status()
    assert state["running"] == state["waiting"] == []
