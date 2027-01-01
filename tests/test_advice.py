from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from conftest import DIBS, Farm
from herdr_dibs import home
from herdr_dibs.advice import advise, failed_again, in_a_row, room, tip
from herdr_dibs.client import INSIDE, cut_off, limit_of, too_tight
from herdr_dibs.home import does_nothing, note_probe
from herdr_dibs.remote import PROBE, parse_probe
from herdr_dibs.settings import Settings

THERE = " ".join(DIBS) + " there"  # no `dibs` needs to be installed where the tests run


def row(label: str, machine: str, secs: float, kind: str = "node", **more: object) -> dict:
    return {"project": "p", "label": label, "kind": kind, "machine": machine, "secs": secs, "code": 0, "cores": 3, "waited": 0, **more}


def test_machines_are_compared_on_the_same_work_only():
    # "slow" got the short jobs, so its average is lower; on the same work it needs twice the time.
    rows = [row(x, "fast", size) for x, size in (("a", 100), ("b", 300), ("c", 50))]
    rows += [row(x, "slow", size * 2) for x, size in (("a", 100), ("b", 300), ("c", 50))]
    rows += [row(f"only-{n}", "slow", 4) for n in range(20)] + [row("a", "slow", 1, code=1)]
    a = advise(rows, 30)
    machines = a["kinds"]["node"]["machines"]
    assert (machines["fast"]["times"], machines["slow"]["times"], machines["slow"]["pieces"]) == (1.0, 2.0, 3)
    assert any("fastest on fast" in s and "slow takes 2 times" in s for s in a["suggestions"])
    assert len(a["same"]) == 3


def test_too_little_is_not_a_speed():
    a = advise([row("a", "one", 10), row("a", "two", 30), row("b", "one", 10), row("b", "two", 30)], 30)
    assert a["suggestions"] == [] and a["kinds"]["node"]["machines"]["two"]["pieces"] == 2
    assert advise([], 30)["jobs"] == 0


def test_one_label_for_different_work_does_not_count():
    rows = [row(f"x{n}", m, 10) for n in range(3) for m in ("a", "b")] + [row("x0", "a", 200)]
    a = advise(rows, 30)
    assert a["kinds"]["node"]["machines"]["a"]["pieces"] == 2 and len(a["same"]) == 2


def test_through_a_third_machine():
    rows = [row(f"x{n}", m, 10 * f) for n in range(3) for m, f in (("a", 1), ("b", 2))]
    rows += [row(f"y{n}", m, 10 * f) for n in range(3) for m, f in (("b", 2), ("c", 3))]
    machines = advise(rows, 30)["kinds"]["node"]["machines"]
    assert [machines[m]["times"] for m in "abc"] == [1.0, 2.0, 3.0]


def test_cores_and_waiting():
    rows = [row("a", "one", 10, "browser", used={"cores": 0.9, "mem": 1.0}, pinned=True, waited=100) for _ in range(5)]
    tips = advise(rows, 30)["suggestions"]
    assert any("cores = 1 " in t for t in tips) and any("waited 8:20" in t for t in tips)
    rows = [row("a", "one", 10, "browser", used={"cores": 5.5, "mem": 1.0}) for _ in range(5)]
    assert any("give cores = 6" in t for t in advise(rows, 30)["suggestions"])


def test_a_probe_with_jobs():
    text = "hostname h\ncores 4\ncpu 0 0 50 100\nmem_total 1048576\nmem_free 1048576\ndisk_free 1048576 2097152\n"
    assert parse_probe(text + "job 0123456789ab 12.5 2097152\n")["jobs"] == {"0123456789ab": [12.5, 2.0]}
    assert parse_probe(text + "job 0123456789ab 12.5 2097152 512\n")["jobs"] == {"0123456789ab": [12.5, 2.0, 0.5]}


def test_every_job_is_measured_by_itself(farm: Farm):
    p = farm.start("run", "--on", "big", "--label", "work", "--", "sleep", "13")
    job = farm.until(lambda s: s["running"])["running"][0]["id"]
    with open(farm.tmp / "probe-me@big", "a") as f:
        f.write(f"job {job} 13.5 1048576\n")
    assert p.wait(20) == 0
    farm.dibs("run", "--", "true")
    text = farm.dibs("advice").stdout
    assert "From 2 jobs" in text and "1 measured" in text and "1 GB" in text
    row = [r for r in (farm.tmp / "state/history.jsonl").read_text().splitlines() if '"work"' in r]
    assert len(row) == 1 and '"used": {' in row[0] and "sleep" not in row[0]



def test_the_most_graphics_memory_is_kept():
    settings = Settings({"machines": {"one": {"ssh": "x", "cores": 4}}})
    job = {"id": "0123456789ab", "status": "running", "machine": "one", "started": 1000.0, "cores": 1}
    state = {"jobs": {job["id"]: job}, "machines": {}}
    for at, card in ((1030, [0.2]), (1060, [1.3]), (1090, [0.1]), (1120, [])):  # the last look is by an older client
        note_probe(state, {"one": {"hostname": "h", "cores": 4, "busy": 0.0, "jobs": {job["id"]: [at, 0.5, *card]}}}, settings, at)
    assert job["used"]["vram"] == 1.3
    del job["used"]
    note_probe(state, {"one": {"hostname": "h", "cores": 4, "busy": 0.0, "jobs": {job["id"]: [5.0, 0.5]}}}, settings, 1150)
    assert "vram" not in job["used"]

def test_a_measurement_is_left_in_peace(farm: Farm):
    farm.start("run", "--kind", "time", "--on", "big", "--", "sleep", "30")
    farm.until(lambda s: s["running"])
    probes = farm.tmp / "probes"
    before = probes.read_text().count("me@big")
    state = farm.tmp / "state/state.json"
    state.write_text(state.read_text().replace('"at": ', '"at": 1, "was": ', 1))
    farm.dibs("status")
    time.sleep(1)
    assert probes.read_text().count("me@big") == before


@pytest.mark.parametrize("card", ["a card", "no driver", "no tool"])
def test_the_probe_sees_a_real_job(tmp_path: Path, card: str):
    from herdr_dibs.remote import PROBE

    env = {"DIBS_JOB": "0123456789ab", "PATH": "/usr/bin:/bin"}
    busy = subprocess.Popen(["sh", "-c", "env -i sh -c 'echo $$ > \"$0\"; while :; do :; done' \"$0\"; true", tmp_path / "pid"],
                            env=env, start_new_session=True)  # fmt: skip
    tool = tmp_path / "nvidia-smi"
    if card == "a card":
        tool.write_text(f"""#!/bin/sh
case "$*" in
*pmon*) printf '# gpu pid type fb command\\n# Idx # C/G MB name\\n 0 %s G 512 chrome\\n 0 1 G 99 other\\n' "$(cat {tmp_path}/pid)" ;;
*) echo "7, 1024, 2048" ;; esac
""")
    else:
        said = "echo 'NVIDIA-SMI has failed because of its driver.'; exit 9" if card == "no driver" else "exit 127"
        tool.write_text(f"#!/bin/sh\n{said}\n")
    tool.chmod(0o755)
    try:  # the work is done by a child that has lost its environment
        time.sleep(1)
        path = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}
        found = parse_probe(subprocess.run(["sh", "-s"], input=PROBE, capture_output=True, text=True, env=path).stdout)["jobs"]
    finally:
        os.killpg(busy.pid, 9)
        busy.wait()
    cpu, mem, *more = found["0123456789ab"]
    assert cpu > 0.3 and mem >= 0 and more == ([0.5] if card == "a card" else [])


def test_copying_is_told_apart_from_working():
    used = {"cores": 1.0, "mem": 1.0}
    rows = [row("a", "one", 100, prep=60, used=used) for _ in range(3)] + [row("b", "one", 90, prep=85, used=None) for _ in range(3)]
    tips = advise(rows, 30)["suggestions"]
    assert any("3 of 6 jobs of p hold a place for 1:00 of 1:40" in t for t in tips) and any("never seen at work" in t for t in tips)
    settings = Settings({"machines": {"one": {"ssh": "x", "cores": 4}}})
    job = {"id": "0123456789ab", "status": "running", "machine": "one", "started": 1000.0, "cores": 1}
    state = {"jobs": {job["id"]: job}, "machines": {}}
    seen = {"hostname": "h", "cores": 4, "busy": 0.0}
    note_probe(state, {"one": {**seen, "jobs": {}}}, settings, 1040.0)
    note_probe(state, {"one": {**seen}}, settings, 1050.0)  # an older client says nothing about jobs
    note_probe(state, {"one": {**seen, "jobs": {job["id"]: [20.0, 0.5]}}}, settings, 1060.0)
    assert job["prep"] == 40 and job["used"] == {"cpu": 20.0, "mem": 0.5, "secs": 20.0, "last": 20.0}


def test_the_work_of_programs_that_ended_still_counts():
    settings = Settings({"machines": {"one": {"ssh": "x", "cores": 4}}})
    job = {"id": "0123456789ab", "status": "running", "machine": "one", "started": 1000.0, "cores": 1}
    state = {"jobs": {job["id"]: job}, "machines": {}}

    def look(at: float, cpu: float) -> float:
        note_probe(state, {"one": {"hostname": "h", "cores": 4, "busy": 0.0, "jobs": {job["id"]: [cpu, 0.5]}}}, settings, at)
        return job["used"]["cpu"]

    # One browser after another: the second begins at nothing.
    assert [look(1030, 25.0), look(1060, 50.0), look(1090, 4.0), look(1120, 34.0), look(1150, 60.0)] == [25, 50, 50, 80, 106]
    del job["used"]["last"]  # written by a program of before this was counted
    assert look(1180, 70.0) == 106 and look(1210, 90.0) == 126


def test_a_job_that_does_nothing_is_noticed():
    settings = Settings({"machines": {"one": {"ssh": "x", "cores": 4}}})
    job = {"id": "0123456789ab", "status": "running", "machine": "one", "started": 1000.0, "cores": 1,
           "base": "browser", "kind": "browser", "devices": []}  # fmt: skip
    state = {"jobs": {job["id"]: job}, "machines": {}}

    def look(at: float, cpu: float) -> float:
        note_probe(state, {"one": {"hostname": "h", "cores": 4, "busy": 0.0, "jobs": {job["id"]: [cpu, 0.5]}}}, settings, at)
        return does_nothing(job)

    # What waits for the job from outside uses a little now and then: 0.06 s in 30 s is still nothing.
    assert [look(1030.0 + 30 * n, 20 + 0.06 * n) for n in range(20)] == [0.0] * 20
    assert look(1630.0, 21.2) == 600 and look(1635.0, 21.5) == 600  # too soon after the last look to say anything
    assert look(1660.0, 21.7) == 0  # it works again
    assert [look(1660.0 + 30 * n, 21.7) for n in range(1, 21)][-2:] == [0.0, 600.0]
    for other in ({"kind": "ai", "base": "ai"}, {"devices": ["printer"]}, {"status": "waiting"}):
        assert does_nothing({**job, **other}) == 0  # it waits for something else, and that is usual
    assert look(2300.0, 5.0) == 0  # a part of it ended, so something happened


def test_a_line_behind_the_line_is_noticed():
    rows = [row("a", "one", 200, prep=0, used={"cores": 0.01, "mem": 0}) for _ in range(3)]
    assert any("3 jobs of p held a place but did almost nothing" in t for t in advise(rows, 30)["suggestions"])


def test_a_job_hears_when_its_cores_are_clearly_wrong():
    assert tip(10, [4.6, 5.2, 2.7], [1.0] * 5) == ""  # it counts for what it used: asking for less gains nothing
    assert "this project's jobs of this kind used at most 5.2" in tip(10, [], [4.6, 5.2, 2.7, 4.3, 5.0])
    assert "used 4.3 lately and slows others: ask for --cores 5" in tip(1, [4.3, 4.1, 4.4], [])
    text = tip(12, [], [1.5, 2.3, 1.65, 2.0, 1.9], waits=True)
    assert "used at most 2.3 lately: stop it and start it again with --cores 3, it keeps the time waited" in text
    assert tip(1, [4.3, 4.1, 4.4], [], waits=True) == ""  # of no use while it waits: it would only wait longer
    for told, same, alike in ((10, [], [8.0, 9.0, 9.5, 8.0, 9.0]), (10, [2.0], [3.0]), (2, [0.4, 0.5, 0.4], []), (1, [1.4, 1.3, 1.2], []),
                              (1, [], [4.0, 4.0, 4.0, 4.0, 4.0])):  # fmt: skip
        assert tip(told, same, alike) == ""


def test_the_tip_comes_when_the_job_starts(farm: Farm):
    (farm.tmp / "state").mkdir(exist_ok=True)
    row = {"at": time.time() - 60, "what": "ended", "code": 0, "secs": 100, "project": "game", "kind": "build", "machine": "big",
           "devices": [], "from": "x", "used": {"cores": 2.5, "mem": 1.0}}  # fmt: skip
    rows = [row | {"id": f"{n:012}", "label": f"models {n}"} for n in range(5)]
    (farm.tmp / "state/history.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    start = ("run", "--kind", "build", "--project", "game", "--on", "big")
    r = farm.dibs(*start, "--label", "models six", "--", "echo", "hi")
    assert r.stdout == "hi\n" and "asks for 6 cores" in r.stderr and "--cores 3 starts sooner" in r.stderr
    assert "asks for" not in farm.dibs(*start, "--cores", "3", "--", "true").stderr


def test_the_tip_comes_while_the_job_waits(farm: Farm):
    (farm.tmp / "state").mkdir(exist_ok=True)
    row = {"at": time.time() - 60, "what": "ended", "code": 0, "secs": 100, "project": "game", "kind": "node", "machine": "big",
           "label": "proof", "devices": [], "from": "x", "used": {"cores": 2.3, "mem": 1.0}}  # fmt: skip
    (farm.tmp / "state/history.jsonl").write_text("".join(json.dumps(row | {"id": f"{n:012}", "label": f"p{n}"}) + "\n" for n in range(5)))
    farm.start("run", "--on", "big", "--cores", "14", "--label", "first", "--", "sleep", "20")
    farm.until(lambda s: s["running"])
    start = ("run", "--project", "game", "--kind", "node", "--on", "big", "--wait", "6s", "--label", "proof")
    assert "stop it and start it again with --cores 3" in farm.dibs(*start, "--cores", "12", "--", "true").stderr


def test_a_browser_that_draws_without_the_graphics_card_is_named():
    row = {"at": time.time(), "what": "failed", "code": 124, "secs": 900, "project": "game", "kind": "browser", "machine": "big",
           "cores": 2, "label": "walk", "used": {"cores": 7.1, "mem": 1}}  # fmt: skip
    usual = row | {"code": 0, "label": "look", "used": {"cores": 0.6, "mem": 1}}
    said = [t for t in advise([row, usual], 1)["suggestions"] if "graphics card" in t]
    assert len(said) == 1 and "1 browser job used 7 cores or more (walk on big)" in said[0] and "look" not in said[0]
    assert not [t for t in advise([usual, row | {"kind": "node"}], 1)["suggestions"] if "graphics card" in t]


def test_the_history_is_cut_by_size_and_not_again_for_every_job(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(home, "KEEP_HISTORY", 8000)
    store, cuts, before = home.Store(tmp_path), 0, 0
    for n in range(400):
        store.remember({"id": n, "at": time.time(), "label": "x" * 60})
        size = store.past.stat().st_size
        assert size <= 8000
        cuts, before = cuts + (size < before), size
    ids = [r["id"] for r in store.history(1)]
    assert ids == list(range(ids[0], 400)) and len(ids) > 50  # the newest, whole and in order
    assert 5 < cuts < 30


def test_a_chip_inside_the_processor_borrows_memory(tmp_path: Path):
    chip = tmp_path / "drm" / "card1" / "device"
    chip.mkdir(parents=True)
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "nvidia-smi").write_text("#!/bin/sh\nexit 1\n")
    (tmp_path / "bin" / "nvidia-smi").chmod(0o755)
    for name, gb in {"vram_total": 2, "vram_used": 1.5, "gtt_total": 6, "gtt_used": 2}.items():
        (chip / f"mem_info_{name}").write_text(f"{int(gb * 1024**3)}\n")
    (chip / "gpu_busy_percent").write_text("0\n")
    script = PROBE.replace("/sys/class/drm", str(tmp_path / "drm"))
    env = {**os.environ, "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}"}
    free = lambda: parse_probe(subprocess.run(["sh", "-s"], input=script, capture_output=True, text=True, env=env).stdout)["card"]  # noqa: E731
    assert (free()["free"], free()["total"]) == (4.5, 8)
    (chip / "mem_busy_percent").write_text("0\n")  # a card of its own
    assert (free()["free"], free()["total"]) == (0.5, 2)
    (chip / "mem_busy_percent").unlink()
    (chip / "mem_info_gtt_total").unlink()
    (chip / "mem_info_gtt_used").unlink()
    assert (free()["free"], free()["total"]) == (0.5, 2)


def test_a_time_limit_follows_what_the_work_took():
    assert room([], "big") == (0.0, 0.0)  # new work: the script's own number counts
    assert room([("big", 20, 0)], "big") == (900, 20)
    assert room([("big", 400, 0), ("big", 300, 1)], "big") == (1600, 400)
    assert room([("big", 400, 0)], "small") == (3200, 800)  # never ran there, which may be slower
    assert room([("big", 400, 0), ("small", 700, 0)], "small") == (2800, 700)
    assert room([("big", 1200, 0)], "small")[0] == 3600 and room([("big", 2500, 0)], "small")[0] == 5000  # long work varies less


def test_work_that_was_cut_off_gets_more_time_but_not_for_ever():
    assert room([("big", 1500, 124)], "big") == (3000, 0)
    assert room([("big", 3000, 124)], "big") == (3600, 0)
    assert room([("big", 400, 0), ("big", 1500, 124)], "big") == (3000, 400)
    assert room([("big", 20, 0), ("big", 3000, 124)], "big") == (2700, 20)  # it takes a moment: probably it hangs
    assert room([("big", 1500, 124), ("big", 500, 0)], "big") == (2000, 500)  # over since it came to its end


def test_a_job_hears_its_time_limit_and_what_a_cut_off_means(farm: Farm):
    run = ("run", "--project", "game", "--kind", "node", "--on", "big", "--label", "rules", "--", "sh", "-c")
    assert farm.dibs(*run, 'echo "[$DIBS_LIMIT]"').stdout.strip() == "[]"
    assert farm.dibs(*run, 'echo "[$DIBS_LIMIT]"').stdout.strip() == "[900]"
    r = farm.dibs(*run, "exit 124")
    assert r.returncode == 124 and "this is no result" in r.stderr
    r = farm.dibs("run", "--project", "game", "--on", "big", "--label", "new", "--", "sh", "-c", "exit 124")
    assert r.returncode == 124 and "DIBS_LIMIT" in r.stderr and "hung" not in r.stderr
    assert "takes 1:40 at most, so it probably hung" in cut_off(1500, 100) and "hung" not in cut_off(1500, 700)



def test_work_that_keeps_failing_is_counted_until_it_goes_well():
    runs = lambda *codes: [("big", 10, code) for code in codes]  # noqa: E731
    assert [in_a_row(runs(*c)) for c in ((), (0,), (1, 0), (1, 1, 1), (1, 0, 1, 2), (1, 124, 1, 124))] == [0, 0, 0, 3, 2, 2]
    assert not failed_again(2, 8) and "failed 3 times in a row" in failed_again(3, 8) and "at least 8 times" in failed_again(8, 8)


def test_an_agent_hears_that_the_same_work_keeps_failing(farm: Farm):
    run = ("run", "--project", "game", "--kind", "node", "--on", "big", "--label", "otter", "--", "sh", "-c")
    said = [farm.dibs(*run, "exit 1") for _ in range(4)]
    assert [r.returncode for r in said] == [1] * 4 and not any("in a row" in r.stderr for r in said[:2])
    assert "now failed 3 times in a row" in said[2].stderr and "has failed 3 times in a row" in said[3].stderr
    assert "in a row" in farm.dibs(*run, "true").stderr and "in a row" not in farm.dibs(*run, "exit 1").stderr


def test_a_limit_is_read_from_the_command():
    assert [limit_of(w.split()) for w in ("115 x", "-k 5 2m x", "--signal=KILL -v 1.5h x", "0 x", "x", "")] == [115, 120, 5400, 0, 0, 0]
    assert "1:40 in this job is tight: the same work took up to 1:20" in too_tight(["sh", "-c", "cd a; timeout 100 node x"], 80)
    fine = (("timeout 200 node x", 80), ("timeout 100 node x", 0), ("timeout 9 a; timeout 200 b", 80), ("node timeout.mjs", 80))
    for command, usual in fine:
        assert not too_tight(["sh", "-c", command], usual)
    assert not too_tight(["sh", "-c", INSIDE + " node x"], 80)


def with_limit(farm: Farm, limit: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["timeout", limit, "sh", "-c", '"$@"; exit $?', "sh", *DIBS, "run", *args], env=farm.env, cwd=farm.tmp,
                          capture_output=True, text=True, stdin=subprocess.DEVNULL)  # fmt: skip


@pytest.mark.skipif(not Path("/proc/uptime").exists(), reason="only Linux tells what stands around us")
def test_a_limit_around_dibs_is_named_and_does_not_end_a_job_in_line(farm: Farm):
    r = with_limit(farm, "6", "--on", "big", "--", "sleep", "30")
    assert r.returncode == 124 and "`timeout` of 0:06 stands around" in r.stderr and "it is no result" in r.stderr
    farm.start("run", "--on", "small", "--", "sleep", "60")
    farm.until(lambda s: s["running"])
    r = with_limit(farm, "14", "--on", "small", "--label", "late", "--", "echo", "ran")
    assert (r.returncode, r.stdout) == (76, "") and "nothing ran" in r.stderr  # it left the line by itself, just before
    assert "stands around" not in with_limit(farm, "20m", "--on", "big", "--", "true").stderr


def test_the_time_limit_reaches_the_other_machine(farm: Farm):
    run = ("run", "--project", "game", "--on", "big", "--label", "far", "--", "sh", "-c")
    farm.dibs(*run, "true")
    assert "[900]" in farm.dibs(*run, f"{THERE} 'echo \"[$DIBS_LIMIT]\"'").stdout


def test_past_runs_are_read_from_the_history_once(tmp_path: Path):
    store = home.Store(tmp_path)
    past = {"at": time.time(), "project": "game", "kind": "node", "label": "rules", "machine": "big"}
    store.remember(past | {"what": "ended", "code": 0, "secs": 500, "prep": 100})
    store.remember(past | {"what": "killed", "code": 137, "secs": 900, "prep": 0})  # says nothing about the work
    state: dict = {}
    assert list(store.runs(state).values()) == [[["big", 400, 0]]] and "runs" in state


def test_a_waiting_job_hears_what_its_work_takes_by_now(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    store = home.Store(tmp_path)
    monkeypatch.setattr(store, "is_alive", lambda _: True)
    settings = Settings({"machines": {"one": {"ssh": "x", "cores": 4}}})
    past = {"at": time.time(), "project": "game", "kind": "browser", "label": "look", "machine": "one", "what": "ended", "code": 0}
    for gb in (1.0, 1.1, 4.4, 1.0):
        store.remember(past | {"secs": 100, "prep": 0, "used": {"vram": gb, "cores": 1, "mem": 1.0}})
    job = {"id": "n", "project": "game", "kind": "browser", "base": "browser", "label": "look", "status": "waiting", "since": 0.0,
           "fills": 5.4, "file": {}, "asked": {}, "on": [], "on_devices": [], "from": "x",
           "session": "s", "deadline": time.time() + 900}  # fmt: skip
    state = {"jobs": {"n": job}, "back": 0.0, "machines": {"one": {"card": {"busy": 0, "free": 15.0, "total": 15.0}, "at": 0.0}},
             "used": {}, "sticky": {}, "off": [], "events": [], "sweeps": [], "ended": [], "seen": {"s": time.time()}}  # fmt: skip
    home.give_turns(store, state, settings, time.time())
    assert job["fills"] == 1.4


def test_a_disk_that_hardly_works_does_not_hold_up_a_machine():
    settings = Settings({"machines": {"one": {"ssh": "x", "cores": 4}}})
    look = {"cores": 4, "busy": 0.1, "mem_total": 8, "mem_free": 7, "disk_free": 50, "card": None}
    for later, worked, counts in ((10, 1600, 16), (10, 10000, 40), (600, 1600, 40), (10, None, 40)):
        state = {"machines": {}, "jobs": {}}
        note_probe(state, {"one": {**look, "stall": {"disk": 40.0, "mem": 0.0}, "disk_work": 5000}}, settings, 100.0)
        assert state["machines"]["one"]["stall"]["disk"] == 40  # one look alone says nothing of the disk's work
        more = {} if worked is None else {"disk_work": 5000 + worked}
        note_probe(state, {"one": {**look, "stall": {"disk": 40.0, "mem": 0.0}, **more}}, settings, 100.0 + later)
        assert state["machines"]["one"]["stall"]["disk"] == counts


@pytest.mark.skipif(not list(Path("/sys/block").glob("*/device")), reason="no disk to look at")
def test_a_look_tells_how_long_the_disks_have_worked():
    text = subprocess.run(["sh", "-c", PROBE], capture_output=True, text=True).stdout
    assert parse_probe(text)["disk_work"] > 0
