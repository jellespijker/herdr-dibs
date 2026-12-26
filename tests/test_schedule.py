from __future__ import annotations

import tomllib

import pytest

from conftest import SETTINGS
from herdr_dibs.schedule import counts, fills, grows, impossible, running_part, schedule, uses
from herdr_dibs.settings import Settings
from herdr_dibs.view import cores_text

NOW = 1_000_000.0


def settings(text: str = SETTINGS) -> Settings:
    return Settings(tomllib.loads(text))


def seen(cores: int = 16, **more: object) -> dict:
    card = {"busy": 5, "free": 6, "total": 8}
    return {"at": NOW, "up": True, "cores": cores, "other": 0, "mem_total": 64, "mem_free": 60, "disk_free": 100, "card": card, **more}


def job(name: str, kind: str = "node", project: str = "p", since: float = 0, **more: object) -> dict:
    return {
        "id": name, "kind": kind, "base": kind or "node", "project": project, "label": "", "on": [], "on_devices": [], "file": {},
        "asked": {}, "status": "waiting", "since": NOW - 1000 + since, "machine": "", "devices": [], "started": None,
        "checkout": "", **more,
    }  # fmt: skip


def turn(jobs: list[dict], s: Settings | None = None, measured: dict | None = None, used: dict | None = None, **more: object):
    s = s or settings()
    measured = measured or {"big": seen(), "small": seen(4, card=None)}
    rest = (more.get("sticky", {}), more.get("off", []), NOW, more.get("times"))
    return schedule(s, {j["id"]: j for j in jobs}, measured, used or {}, *rest)


def running(j: dict, machine: str, s: Settings | None = None) -> dict:
    return {**j, **running_part(j, machine, [], s or settings(), seen(), NOW - 60)}


def test_a_job_gets_the_emptiest_machine():
    assert turn([job("a")]).grants == [("a", "big", [])]


def test_graphics_memory_is_not_promised_twice():
    film = {"asked": {"vram": 3.0}, "on": ["big"]}
    first, second = (running(job(n, **film), "big") for n in ("a", "b"))
    assert turn([first, job("c", **film)]).grants == [("c", "big", [])]
    # They began a minute ago and have hardly filled the card: 6 of 8 GB still look free.
    t = turn([first, second, job("c", **film), job("d", on=["big"])])
    assert t.grants == [("d", "big", [])] and "too little free graphics memory" in t.why["c"]



def test_a_browser_counts_for_the_graphics_memory_it_took_before():
    s = settings("[machines.one]\nssh = 'a'\n[kinds.browser]\nvram = 0.8")
    room = {"one": seen(card={"busy": 5, "free": 2.0, "total": 2.0})}
    small, new = job("n", "browser", fills=0.3), job("n", "browser")
    there = [running(job(n, "browser"), "one", s) for n in "ab"]
    assert "graphics memory" in turn([*there, new], s, room).why["n"] and not turn([*there, small], s, room).why.get("x")
    assert turn([running(job("a", "browser", fills=0.3), "one", s), there[1], small], s, room).grants == [("n", "one", [])]
    large = job("n", "browser", fills=1.4)
    assert "graphics memory" in turn([there[0], large], s, room).why["n"]  # it also counts for more than its kind
    own = running(job("n", "browser", fills=0.3, asked={"vram": 1.0}), "one", s)
    assert own["vram"] == 1.0 and running(job("n", fills=0.3), "one", s)["vram"] == 0  # its own words stay; other kinds do not count


def test_the_graphics_memory_to_count_needs_three_runs_and_a_large_card():
    s, have = settings("[machines.one]\nssh = 'a'"), {"one": seen(card={"busy": 5, "free": 2, "total": 2.0})}
    assert fills(job("n"), [0.2, 0.5], s, have, []) == 0
    assert fills(job("n"), [0.2, 0.5, 0.3], s, have, []) == 0.6
    assert fills(job("n"), [0.2, 1.5, 1.4], s, have, []) == 0  # else it might wait for ever
    assert fills(job("n"), [0.3, 0.9, 0.4, 0.3], s, have, []) == 0.5  # one peak stands alone
    assert fills(job("n"), [0.3, 0.8, 0.8, 0.3], s, have, []) == 1.0  # and twice is no accident
    assert fills(job("n"), [0.2, 0.5, 0.3], s, {"one": seen(card=None)}, []) == 0

def test_projects_take_turns_and_the_one_that_waited_longest_for_a_turn_is_first():
    jobs = [job("a1", project="a"), job("a2", project="a", since=1), job("b1", project="b", since=2), job("c1", project="c", since=3)]
    t = turn(jobs, off=["big", "small"], used={"a": 50, "b": 10})
    assert t.line == ["c1", "b1", "a1", "a2"]


def test_moved_to_the_front_goes_first():
    t = turn([job("a"), job("b", since=5, front=NOW)], off=["big", "small"])
    assert t.line == ["b", "a"]


def test_limits_per_kind_and_per_machine():
    first = [running(job(f"r{n}", "browser"), "big") for n in range(2)]
    t = turn([*first, job("b", "browser", since=990), job("n", since=990)])
    assert t.grants == [("n", "small", [])] or t.grants == [("n", "big", [])]
    assert "has its 2 browser jobs" in t.why["b"] and "no graphics card" in t.why["b"]
    t = turn([running(job("r"), "small"), job("n", on=["small"], since=990)])
    assert "small: has its 1 job, the most it may have" in t.why["n"]


def test_cores_of_others_count_and_what_is_kept_for_the_person_is_used_up_first():
    s = settings("[machines.big]\ncores = 16\nkeep = 4\n")
    ask = {"cores": 12}
    assert turn([job("a", asked=ask)], s, {"big": seen(other=4)}).grants
    assert not turn([job("a", asked={"cores": 10}, since=990)], s, {"big": seen(other=7)}).grants
    assert impossible(job("a", asked={"cores": 13}), s) == "no machine can do this: big has 12 cores to give"


def test_a_job_that_waited_long_gets_a_machine_kept_free():
    old = job("old", "build", asked={"cores": 16})
    small = [job(f"s{n}", project="q", since=999) for n in range(3)]
    t = turn([running(job("r"), "big"), old, *small])
    assert t.kept == {"big": "old"}
    assert t.grants == [("s0", "small", [])]
    fresh = turn([running(job("r"), "big"), {**old, "since": NOW - 10}, *small])
    assert len(fresh.grants) == 3


def test_no_machine_is_kept_free_when_other_work_is_in_the_way():
    t = turn([running(job("r"), "big"), job("old", "build", asked={"cores": 16})], measured={"big": seen(other=9), "small": seen(4)})
    assert t.kept == {}


def test_time_needs_a_quiet_machine_to_itself():
    assert turn([job("t", "time")]).grants == [("t", "big", [])]
    assert "in use" in turn([running(job("r"), "big"), job("t", "time", since=990)]).why["t"]
    busy = {"big": seen(card={"busy": 100, "free": 2, "total": 16}), "small": seen(4, card=None)}
    assert "graphics card is busy" in turn([job("t", "time")], measured=busy).why["t"]
    t = turn([running(job("t", "time"), "big"), job("n", on=["big"])])
    assert not t.grants


def test_a_build_waits_a_moment_for_the_machine_with_its_earlier_build():
    s = settings("[machines.one]\ncores = 8\n[machines.two]\ncores = 8\n")
    measured = {"one": seen(8), "two": seen(8)}
    build = job("b", "build", checkout="here:/x", since=990)
    busy = running(job("r", asked={"cores": 6}), "one", s)
    assert "one has its earlier build" in turn([busy, build], s, measured, sticky={"here:/x": "one"}).why["b"]
    assert turn([busy, {**build, "since": NOW - 90}], s, measured, sticky={"here:/x": "one"}).grants == [("b", "two", [])]


def test_devices_are_for_one_job_at_a_time_and_take_no_machine():
    a, b = job("a", "", asked={"needs": ["printer"]}), job("b", "", since=1, asked={"needs": ["printer"]})
    t = turn([a, b])
    assert t.grants == [("a", "", ["printer-one"])] and t.why == {"b": "waits for printer"}
    held = {**a, "status": "held", "devices": ["printer-one"]}
    assert not turn([held, b]).grants
    assert turn([held, {**b, "using": "a"}]).grants == [("b", "", ["printer-one"])]
    assert turn([job("n", "", on_devices=["printer-one"])]).grants == [("n", "", ["printer-one"])]


@pytest.mark.parametrize(("measured", "why"), [
    (seen(at=NOW - 500), "not checked yet"), (seen(up=False), "does not answer"), (seen(mem_free=5), "too little free memory"),
    (seen(disk_free=3), "too little free disk"),
])  # fmt: skip
def test_reasons(measured: dict, why: str):
    assert why in turn([job("a", "build")], measured={"big": measured, "small": seen(4)}).why["a"]


def test_a_machine_that_is_not_measured_because_of_a_measurement_is_called_that():
    alone = running(job("r", "time"), "big") | {"alone": True}
    old = {"big": seen(at=NOW - 500), "small": seen(4)}
    assert "a time job has it to itself" in turn([alone, job("a", on=["big"])], measured=old).why["a"]


def test_what_can_never_be_is_said_at_once():
    s = settings()
    assert "has the label 'windows'" in impossible(job("a", asked={"needs": ["windows"]}), s)
    assert "use --on printer-one" in impossible(job("a", asked={"needs": ["printer-one"]}), s)
    assert "no machine or device called 'huge'" in impossible(job("a", on=["huge"]), s)
    assert impossible(job("a", "build", on=["small"]), s) == "no machine can do this: small takes no build jobs"
    assert impossible(job("a", "build"), s) == ""


def test_kinds_can_differ_per_machine():
    s = settings("[machines.big]\ncores = 16\n[machines.big.kinds.build]\ncores = 10\nmem = '24G'\n")
    part = running_part(job("a", "build"), "big", [], s, seen(), NOW)
    assert (part["cores"], part["mem"]) == (10, 24)
    assert running_part(job("a", "build", asked={"cores": 2}), "big", [], s, seen(), NOW)["cores"] == 2


def test_somebodys_own_computer_takes_only_jobs_that_ask():
    s = settings(SETTINGS + '\n[machines.desk]\nssh = "desk"\ncores = 64\nby_request = true\n')
    measured = {"big": {**seen(), "up": False}, "small": {**seen(4), "up": False}, "desk": seen(64)}
    assert not turn([job("a")], s, measured).grants
    assert turn([job("a", also=["desk"])], s, measured).grants == [("a", "desk", [])]
    assert turn([job("a", on=["desk"])], s, measured).grants == [("a", "desk", [])]
    assert not turn([job("a", on=["big"])], s, measured).grants
    alone = settings('[machines.desk]\nssh = "desk"\nby_request = true\n')
    assert "no machine can do this" in impossible(job("a"), alone) and not impossible(job("a", also=["desk"]), alone)


def test_a_machine_stays_kept_through_a_busy_moment():
    s = settings('[machines.one]\nssh = "x"\ncores = 16\n')
    busy = running(job("r"), "one", s)
    late, small = job("t", "time", since=0, kept="one"), job("n", since=900)
    for moment in ({"other": 9}, {"card": {"busy": 90, "free": 0.1, "total": 8}}, {"mem_free": 1}):
        result = turn([busy, late, small], s, {"one": seen(**moment)})
        assert result.kept == {"one": "t"} and not result.grants, moment
    first = turn([busy, {**late, "kept": ""}, small], s, {"one": seen(other=9)})
    assert not first.kept  # a machine that somebody else uses is not taken out of the line for it


def test_a_short_job_slips_by_when_it_delays_nobody():
    s = settings('[machines.one]\nssh = "x"\ncores = 16\n')
    long = {**running(job("r", label="long"), "one", s), "started": NOW - 100}
    late = job("t", "time", since=0)
    short = job("n", since=990, label="short")
    times = {"p\tnode\tlong": [400, 400, 400], "p\tnode\tshort": [20, 30, 25]}
    assert turn([long, late, short], s, {"one": seen()}, times=times).grants == [("n", "one", [])]
    assert not turn([long, late, short], s, {"one": seen()}, times={**times, "p\tnode\tshort": [20, 300, 25]}).grants
    unknown = {"p\tnode\tshort": [20, 30, 25]}  # the long one ran 100 s so far: 25 more at a guess
    assert not turn([long, late, short], s, {"one": seen()}, times=unknown).grants
    assert not turn([long, late, {**short, "label": "new"}], s, {"one": seen()}, times=times).grants
    nearly, large = {**long, "id": "r2", "started": NOW - 390}, job("b", since=0, asked={"cores": 15})
    slower = {**times, "p\tnode\tshort": [150] * 3}
    assert not turn([nearly, long, large, short], s, {"one": seen()}, times=slower).grants  # the large one may fit sooner


def test_urgent_goes_before_ordinary_jobs_and_after_what_the_person_moved():
    urgent = {"why": "release", "at": NOW}
    t = turn([job("a"), job("u", since=5, urgent=urgent), job("f", since=9, front=NOW)], off=["big", "small"])
    assert t.line == ["f", "u", "a"]


@pytest.mark.parametrize("first", [{"urgent": {"why": "release", "at": NOW}}, {"front": NOW}])
def test_a_job_that_goes_first_does_not_wait_for_a_machine_kept_for_an_ordinary_job(first: dict):
    s = settings("[machines.big]\ncores = 16\n")
    there = running(job("r", asked={"cores": 4}), "big", s)
    large = job("large", asked={"cores": 16})
    assert turn([there, large, job("n", since=990)], s, {"big": seen()}).grants == []
    assert turn([there, large, job("n", since=990, **first)], s, {"big": seen()}).grants == [("n", "big", [])]


def test_a_large_urgent_job_gets_a_machine_kept_free_at_once():
    s = settings("[machines.big]\ncores = 16\n")
    there = running(job("r", asked={"cores": 4}), "big", s)
    t = turn([there, job("u", since=999, asked={"cores": 16}, urgent={"why": "x", "at": NOW}), job("n")], s, {"big": seen()})
    assert t.kept == {"big": "u"} and t.grants == [] and "goes first" in t.why["n"]


def test_urgent_jobs_take_turns_between_projects_too():
    urgent = {"why": "x", "at": NOW}
    jobs = [job(f"a{n}", project="a", since=n, urgent=urgent) for n in range(3)] + [job("b", project="b", since=9, urgent=urgent)]
    assert turn(jobs, off=["big", "small"]).line == ["a0", "b", "a1", "a2"]


ONE = "[machines.one]\nssh='one'\ncores=16\nmax={ ai=1, browser=2 }\n"


def test_an_emptied_machine_goes_to_the_job_it_was_emptied_for():
    s = settings(ONE)
    late, first = job("t", "time", project="b", since=0, kept="one"), job("n", project="a", since=900)
    t = turn([first, late], s, {"one": seen()}, used={"a": 1, "b": 9})
    assert t.line == ["n"] and t.grants == [("t", "one", [])]


def test_the_next_job_for_a_whole_machine_follows_at_once():
    """A machine that such a job just left is empty already; it had no time to keep it free before."""
    s = settings(ONE)
    t = turn([job("n", project="a", since=900), job("t", "time", project="b")], s, {"one": seen()}, used={"a": 1, "b": 9})
    assert t.grants == [("t", "one", [])]


def test_a_large_job_that_waits_for_a_device_keeps_no_empty_machine():
    s = settings(ONE + "[devices.left]\nlabels=['printer']\n")
    has = {**running(job("d"), "one", s), "devices": ["left"], "machine": "", "cores": 0}
    waits = job("t", "time", on_devices=["left"])
    assert turn([has, waits, job("n", since=900)], s, {"one": seen()}).grants == [("n", "one", [])]


@pytest.mark.parametrize(
    ("other", "passes"),
    [
        (job("n", since=900), True),  # room beside it
        (job("n", since=900, asked={"cores": 16}), False),  # takes the cores it needs
        (job("a2", "ai", since=900), False),  # takes the place it waits for
    ],
)
def test_a_kept_machine_is_closed_only_to_jobs_in_the_way(other: dict, passes: bool):
    s = settings(ONE)
    jobs = [running(job("a", "ai"), "one", s), job("k", "ai"), other]
    t = turn(jobs, s, {"one": seen()})
    assert t.kept == {"one": "k"} and bool(t.grants) == passes


def test_a_job_for_the_whole_machine_lets_nobody_pass():
    s = settings(ONE)
    t = turn([running(job("r"), "one", s), job("t", "time"), job("n", since=900)], s, {"one": seen()})
    assert t.kept == {"one": "t"} and t.grants == []


def test_who_may_pass_never_delays_the_job_that_waits():
    """Whatever mix of jobs has left: if the keeper would fit without the job that passed, it also fits beside it."""
    from itertools import combinations, product

    from herdr_dibs.schedule import fit, leaves_room

    s, m, cases = settings(ONE), seen(card={"busy": 5, "free": 8, "total": 8}), 0
    m["mem_free"] = m["mem_total"]
    sizes = [("node", 1), ("node", 7), ("browser", 2), ("ai", 1), ("build", 10)]
    for a, b, c, k, p in product(sizes, repeat=5):
        there = [running(job(f"r{n}", x[0], asked={"cores": x[1]}), "one", s) for n, x in enumerate((a, b, c))]
        there = [{**j, "started": NOW - 60} for j in there]
        keeper, passer = job("k", k[0], asked={"cores": k[1]}), job("p", p[0], asked={"cores": p[1]})
        if not leaves_room(passer, keeper, there, "one", s, m):
            continue
        cases += 1
        beside = running(passer, "one", s)
        for size in range(4):
            for left in combinations(there, size):
                if not fit(keeper, "one", list(left), m, s, NOW)[0]:
                    assert not fit(keeper, "one", [*left, beside], m, s, NOW)[0], (a, b, c, k, p)
    assert cases > 100


def test_a_machine_kept_for_a_later_job_does_not_stop_an_older_one():
    s = settings(ONE)
    jobs = [running(job("r"), "one", s), job("t", "time", since=300), job("old", since=0), job("young", since=900)]
    t = turn(jobs, s, {"one": seen()})
    assert t.kept == {"one": "t"} and t.grants == [("old", "one", [])]


@pytest.mark.parametrize(("waited", "starts"), [(1000, "n"), (1900, "old")])
def test_a_job_that_waited_very_long_keeps_its_machine_until_it_starts(waited: int, starts: str):
    """Two projects could otherwise take turns before it for ever."""
    s = settings("[machines.one]\nssh='one'\ncores=4\n")
    old = job("old", project="a", since=1000 - waited, asked={"cores": 4})
    t = turn([job("n", project="b", since=900, asked={"cores": 4}), old], s, {"one": seen(4)}, used={"a": 9, "b": 1})
    assert [g[0] for g in t.grants] == [starts]


def test_nobody_slips_by_a_job_that_waited_very_long():
    s, times = settings(ONE), {"p\tnode\tquick": [5.0] * 3, "p\tnode\tlong": [5000.0] * 3}
    there = running(job("r", label="long"), "one", s)
    quick = job("q", since=900, label="quick")
    assert turn([there, job("t", "time", since=0), quick], s, {"one": seen()}, times=times).grants == [("q", "one", [])]
    assert turn([there, job("t", "time", since=-900), quick], s, {"one": seen()}, times=times).grants == []


def test_a_job_that_waited_very_long_gets_its_turn_on_a_machine_that_our_own_jobs_overload():
    s = settings(ONE)
    small = [running(job(f"r{n}"), "one", s) for n in range(3)]
    t = turn([*small, job("old", "build", since=-900)], s, {"one": seen(other=12)})
    assert t.kept == {"one": "old"}


def test_a_machine_that_cannot_keep_up_gets_no_new_jobs():
    s = settings(ONE)
    for stall, why in (({"disk": 40, "mem": 0}, "disk"), ({"disk": 0, "mem": 15}, "memory")):
        t = turn([job("a")], s, {"one": seen(stall=stall)})
        assert not t.grants and why in t.why["a"]
    assert turn([job("a")], s, {"one": seen(stall={"disk": 15, "mem": 0})}).grants
    assert not turn([job("a", "time")], s, {"one": seen(stall={"disk": 15, "mem": 0})}).grants  # it would spoil the measurement


def test_a_machine_that_answers_slowly_is_the_second_choice():
    s = settings("[machines.one]\ncores = 16\n[machines.two]\ncores = 8\n")
    assert turn([job("a")], s, {"one": seen(took=9), "two": seen(8)}).grants == [("a", "two", [])]
    assert turn([job("a")], s, {"one": seen(took=1.5), "two": seen(8)}).grants == [("a", "one", [])]


def test_a_short_job_may_use_the_machine_until_the_other_can_really_start():
    s = settings("[machines.one]\ncores = 8\n")
    first = running(job("x", label="first"), "one", s)
    second = running(job("y", label="second", asked={"cores": 5}), "one", s)
    keeper = job("keeper", since=-600, asked={"cores": 6})
    short = job("short", label="short", asked={"cores": 1})
    known = {"p\tnode\tfirst": [70] * 3, "p\tnode\tsecond": [300] * 3, "p\tnode\tshort": [100] * 3}
    room = {"one": seen(8)}
    assert turn([first, second, keeper, short], s, room, times=known).grants == [("short", "one", [])]  # the first to leave is not enough
    known["p\tnode\tsecond"] = [110] * 3
    assert not turn([first, second, keeper, short], s, room, times=known).grants


def test_work_for_a_quiet_moment_starts_only_when_nobody_waits_for_that_machine():
    s = settings(ONE)
    quiet = job("quiet", since=-90000, spare=True)
    assert turn([quiet], s, {"one": seen()}).grants == [("quiet", "one", [])]
    t = turn([quiet, job("a")], s, {"one": seen()})
    assert t.grants[0] == ("a", "one", []) and t.line in ([], ["quiet"])
    large = job("large", since=990, asked={"cores": 16})
    t = turn([running(job("x"), "one", s), quiet, large], s, {"one": seen()})
    assert not t.grants and "others wait" in t.why["quiet"] and not t.kept  # it keeps no machine, however long it waits
    s = settings("[machines.one]\ncores = 16\n[machines.two]\ncores = 8\n")
    t = turn([running(job("x"), "one", s), quiet, large], s, {"one": seen(), "two": seen(8)})
    assert t.grants == [("quiet", "two", [])]  # the large one does not fit there
    urgent = {"why": "x", "at": NOW}
    assert turn([job("a"), quiet | {"urgent": urgent}], settings(ONE), {"one": seen()}).grants[0][0] == "quiet"


def test_cores_that_a_kind_leaves_unused_are_not_counted_but_the_job_hears_all_of_them():
    s = settings("[machines.one]\ncores = 4\n[machines.own]\ncores = 4\nkinds.browser = { idle = 0 }\n"
                 "[kinds.browser]\ncores = 2\nidle = 1\n")  # fmt: skip
    part = running_part(job("a", "browser"), "one", [], s, seen(4), NOW)
    assert (part["cores"], part["told"]) == (1, 2)
    assert len(turn([job(f"b{n}", "browser") for n in range(6)], s, {"one": seen(4)}).grants) == 4
    assert len(turn([job(f"b{n}", "browser") for n in range(6)], s, {"own": seen(4)}).grants) == 2  # one machine counts all
    three, one = job("c", "browser", asked={"cores": 3}), job("d", "browser", asked={"cores": 1})
    assert [running_part(j, "one", [], s, seen(4), NOW)["cores"] for j in (three, one, job("n", asked={"cores": 2}))] == [2, 1, 2]
    whole = running_part(job("e", "time"), "one", [], s, seen(4), NOW)
    assert whole["cores"] == whole["told"] == 4


def test_a_job_counts_for_the_cores_it_used_before_and_hears_what_it_asked():
    s = settings("[machines.one]\ncores = 8\n[kinds.browser]\ncores = 2\nidle = 1\n")
    six = {"cores": 6}
    assert len(turn([job(f"n{n}", asked=six) for n in range(4)], s, {"one": seen(8)}).grants) == 1  # new work: all it asks
    assert len(turn([job(f"n{n}", asked=six, uses=2.0) for n in range(5)], s, {"one": seen(8)}).grants) == 4
    part = running_part(job("n", asked=six, uses=2.0), "one", [], s, seen(8), NOW)
    assert (part["cores"], part["told"]) == (2.0, 6)
    assert running_part(job("n", asked=six, uses=7.5), "one", [], s, seen(8), NOW)["cores"] == 6  # never more than it asks
    assert running_part(job("b", "browser", uses=1.6), "one", [], s, seen(8), NOW)["cores"] == 1
    assert running_part(job("t", "time", uses=1.6), "one", [], s, seen(8), NOW)["cores"] == 8  # a whole machine stays whole
    assert counts(job("n", asked=six, uses=2.0), s, []) == {"one": 2.0}


def test_what_is_known_of_earlier_work():
    mine = job("n", label="rules")
    assert uses(mine, {}) == 0
    assert [uses(mine, {"p\tnode\trules": runs}) for runs in ([0.0], [1.02], [1.02, 3.0, 2.41])] == [0.1, 1.1, 3.0]
    other = {f"p\tnode\tw{n}": [9.0, 2.0] for n in range(4)} | {"p\tnode": [8.0], "q\tnode\tx": [8.0], "p\tnodes\tx": [8.0]}
    assert uses(mine, other) == 0  # four are too few, and the others are not of its project and kind
    other["p\tnode\tw4"] = [2.2]
    assert uses(mine, other) == uses(job("n"), other) == 3.3  # half as much again as the last run of each
    assert uses(mine, other | {"p\tnode\trules": [1.0]}) == 1.0  # its own past goes first
    assert uses(mine, {"p\tnode\told": [8.0]} | {f"p\tnode\tw{n}": [2.0] for n in range(20)}) == 3.0  # only the latest twenty


def test_a_machine_smaller_than_a_job_asks_is_never_chosen_however_little_it_used():
    s = settings("[machines.one]\ncores = 4\n")
    big = job("n", asked={"cores": 6}, uses=1.0)
    assert turn([big], s, {"one": seen(4)}).why["n"] == "one: too small" and "one has 4 cores to give" in impossible(big, s)


def test_kept_cores_stay_free_by_the_count_and_a_job_that_uses_more_stops_new_ones():
    s = settings("[machines.one]\ncores = 8\nkeep = 4\n")
    jobs = [job(f"n{n}", asked={"cores": 4}, uses=2.0) for n in range(4)]
    assert len(turn(jobs, s, {"one": seen(8)}).grants) == 2
    there = running(jobs[0], "one", s)
    assert turn([there, jobs[1]], s, {"one": seen(8, other=4.0)}).grants  # what it uses more is still within the kept cores
    assert not turn([there, jobs[1]], s, {"one": seen(8, other=4.5)}).grants


def test_a_job_counts_for_the_memory_it_used_before():
    small = settings("[machines.one]\nssh = 'a'\n[machines.two]\nssh = 'b'\navoid = 5")
    room = {"one": seen(mem_total=16, mem_free=8), "two": seen(mem_total=64, mem_free=40)}
    assert turn([job("n")], small, room).grants == [("n", "one", [])]
    t = turn([job("n", grows=9.2)], small, room)
    assert t.grants == [("n", "two", [])]
    room["two"]["mem_free"] = 5
    assert "one: too little free memory for the 9.2 GB it used before" in turn([job("n", grows=9.2)], small, room).why["n"]


def test_memory_that_a_running_job_will_still_take_is_kept_for_it():
    s = settings("[machines.one]\nssh = 'a'")
    room = {"one": seen(mem_total=16, mem_free=9)}
    young = running(job("r", grows=9.0, used={"cpu": 1, "mem": 1.5, "secs": 60}), "one", s)
    assert not turn([young, job("n", asked={"mem": 2.0})], s, room).grants
    grown = {**young, "used": {"cpu": 1, "mem": 9.0, "secs": 60}}
    assert turn([grown, job("n", asked={"mem": 2.0})], s, room).grants == [("n", "one", [])]


def test_memory_used_before_counts_only_where_there_is_ample():
    s = settings("[machines.one]\nssh = 'a'\n[machines.two]\nssh = 'b'")
    have = {"one": seen(mem_total=16), "two": seen(mem_total=64)}
    assert grows(job("n"), [4.0, 9.2, 7.0], s, have, []) == 9.2
    assert grows(job("n", on=["one"]), [9.2], s, have, []) == 0  # else it would wait for ever
    assert grows(job("n"), [], s, have, []) == 0


def test_what_a_waiting_job_counts_for_on_each_machine():
    s = settings("""
        [machines.big]
        kinds.build = { cores = 10 }
        [machines.small]
        kinds.build = { cores = 4 }
        labels = ["compiler"]
    """)
    assert counts(job("a", "build"), s, []) == {"big": 10, "small": 4}
    assert counts(job("a", "build"), s, ["big"]) == {"small": 4}
    assert counts(job("a", "build", asked={"cores": 5}, on=["big"]), s, []) == {"big": 5}
    assert counts(job("a", "build", asked={"needs": ["compiler"]}), s, []) == {"small": 4}
    s.machines["big"]["never"] = ["build"]
    assert counts(job("a", "build"), s, []) == {"small": 4}


@pytest.mark.parametrize(("known", "text"), [
    ({"big": 5}, ", 5 cores"), ({"big": 1, "small": 1}, ", 1 core"), ({"big": 10, "small": 4}, ", 4 to 10 cores"),
    ({"big": "all"}, ", a whole machine"), ({"big": "all", "small": 2}, ", 2 to all cores"), ({}, ""),
])  # fmt: skip
def test_the_line_says_for_how_many_cores_a_job_counts(known: dict, text: str):
    assert cores_text({"status": "waiting", "cores": None, "counts": known}) == text
    assert cores_text({"status": "waiting", "cores": None}) == ""  # a home of an earlier version
    assert cores_text({"status": "running", "cores": 5, "counts": {}}) == ", 5 cores"
