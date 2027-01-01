"""What the finished jobs say about where work runs best. Pure: rows in, figures and suggestions out.

Machines are compared only on the same work: jobs with the same project, kind and label that ended well."""

from __future__ import annotations

import math
from collections import defaultdict

from .model import clock, median

ENOUGH = 3  # the same work on both machines, this many different pieces, before a speed is called known
SAMPLES = 5  # measured jobs before an amount is suggested
SLOWER = 1.25  # a smaller difference is not worth a suggestion
UNEVEN = 3.0  # the longest time over the shortest, of one label on one machine
SHORT = 3.0  # seconds; such jobs measure the copying, not the machine
ROOM = 4.0  # times the longest run: a full machine and a slower day fit in
ELSEWHERE = 2.0  # how much slower a machine may be where the work never ran yet
LEAST, MOST = 900.0, 3600.0  # seconds; above an hour a limit is never more than twice the longest run
CUT_OFF = 124  # the exit code of `timeout`
AGAIN = 3  # the same work failed this often in a row: then trying once more is probably not the way


def tip(told: float, same: list[float], alike: list[float], waits: bool = False) -> str:
    """One line for a job whose --cores is clearly wrong; else "". `same`: the cores that the same work used lately. `alike`:
    those of the project's jobs of that kind, for work with a new label: only that hears that it asks too much, since other work
    counts for what it used. A job that `waits` hears nothing else."""
    if not same and len(alike) >= SAMPLES and told >= 3 and max(alike) * 1.4 < told:
        text = f"asks for {told:g} cores, but this project's jobs of this kind used at most {max(alike):.1f} lately: "
        cores = f"--cores {math.ceil(max(alike))}"
        return f"{text}stop it and start it again with {cores}, it keeps the time waited" if waits else f"{text}{cores} starts sooner"
    if not waits and len(same) >= ENOUGH and median(same) > max(1.5 * told, told + 1):
        text = f"asks for {told:g} core{'s' * (told != 1)}, but it used {median(same):.1f} lately and slows others"
        return f"{text}: ask for --cores {math.ceil(median(same))}"
    return ""


def in_a_row(runs: list[tuple[str, float, int]]) -> int:
    """How often the same work failed since it last went well. A run that a time limit cut off says nothing about it, either way."""
    codes = [code for _, _, code in runs if code != CUT_OFF]
    return next((n for n, code in enumerate(reversed(codes)) if code == 0), len(codes))


def failed_again(times: int, most: int) -> str:
    """For the agent that is about to try once more; "" while the work failed only now and then. `most`: as many runs as are kept."""
    if times < AGAIN:
        return ""
    often = f"{'at least ' * (times >= most)}{times} times in a row"
    return f"this work has failed {often}: first find the cause in its output, and try a repair on one small run before you start more"


def room(runs: list[tuple[str, float, int]], machine: str) -> tuple[float, float]:
    """A time limit for a job there, and the longest that the same work took; 0 where nothing is known. `runs`: machine, seconds
    of work and exit code, the oldest first; only runs that came to their end, good or bad, or were cut off by a time limit of
    their own. Work that was cut off since then needs more than that limit: twice as much, but not for ever, it may hang."""
    good = [(m, secs) for m, secs, code in runs if code != CUT_OFF]
    since = max((n for n, r in enumerate(runs) if r[2] != CUT_OFF), default=-1)
    cut = max((secs for _, secs, _ in runs[since + 1:]), default=0.0)
    longest = max((s for _, s in good), default=0.0)
    usual = longest * (1.0 if any(m == machine for m, _ in good) else ELSEWHERE)
    if not usual:
        return (min(max(2 * cut, LEAST), MOST) if cut else 0.0), 0.0
    enough = min(max(ROOM * usual, LEAST), max(MOST, 2 * longest))
    return max(enough, min(2 * cut, 3 * enough, MOST)), usual


def by_work(rows: list[dict]) -> dict[tuple, dict[str, list[float]]]:
    """Seconds per piece of the same work, per machine; only work that ran on several machines."""
    times: dict[tuple, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for r in rows:
        if r["label"] and r["secs"] >= SHORT:
            times[r["project"], r["kind"], r["label"]][r["machine"]].append(r["secs"])
    # One label for different work gives itself away: its times on one machine lie far apart.
    return {k: on for k, on in times.items() if len(on) > 1 and all(max(t) <= UNEVEN * min(t) for t in on.values())}


def speeds(rows: list[dict]) -> dict[str, dict]:
    """Per machine how long it takes for the same work, 1.0 being the fastest, and over how many pieces of work."""
    work = [{m: math.log(median(t)) for m, t in on.items()} for on in by_work(rows).values()]
    # Machines that share no work, not even through a third one, cannot be compared: keep the largest group.
    groups: list[set[str]] = []
    for w in work:
        joined = set(w).union(*(g for g in groups if g & set(w)))
        groups = [g for g in groups if not g & set(w)] + [joined]
    if not groups:
        return {}
    group = max(groups, key=lambda g: (sum(set(w) <= g for w in work), len(g)))
    work = [w for w in work if set(w) <= group]
    factor = dict.fromkeys(group, 0.0)
    for _ in range(50):  # time = the work's own size x the machine's factor; solved by turns
        sizes = [sum(t - factor[m] for m, t in w.items()) / len(w) for w in work]
        factor = {
            m: sum(w[m] - s for w, s in zip(work, sizes, strict=True) if m in w) / sum(m in w for w in work) for m in group
        }  # fmt: skip
    known = {m: sum(m in w for w in work) for m in group}
    best = min((factor[m] for m in group if known[m] >= ENOUGH), default=min(factor.values()))
    return {m: {"times": round(math.exp(factor[m] - best), 2), "pieces": known[m]} for m in group}


def high(values: list[float]) -> float:
    """What nine of ten jobs stay under."""
    return sorted(values)[math.ceil(0.9 * len(values)) - 1]


def usage(rows: list[dict]) -> dict | None:
    seen = [r for r in rows if r.get("used")]
    if not seen:
        return None
    return {
        "jobs": len(seen), "given": round(median(r["cores"] for r in seen), 1), "cores": round(high([r["used"]["cores"] for r in seen]), 1),
        "mem": round(high([r["used"]["mem"] for r in seen]), 1),
    }  # fmt: skip


def same_work(rows: list[dict]) -> list[dict]:
    """The same job on several machines, the most time-consuming first."""
    out = [
        {"project": p, "kind": k, "label": x, "machines": {m: {"secs": round(median(t), 1), "jobs": len(t)} for m, t in on.items()}}
        for (p, k, x), on in by_work(rows).items()
    ]  # fmt: skip
    return sorted(out, key=lambda w: -sum(m["secs"] * m["jobs"] for m in w["machines"].values()))[:12]


def suggestions(kind: str, about: dict) -> list[str]:
    out = []
    sure = {m: f for m, f in about["speeds"].items() if f["pieces"] >= ENOUGH}
    if len(sure) > 1:
        fast = min(sure, key=lambda m: sure[m]["times"])
        far = sorted((f["times"], m) for m, f in sure.items() if f["times"] >= SLOWER)
        slow = [f"{m} takes {times:g} times as long" for times, m in far]
        if slow:
            out.append(f"{kind} jobs run fastest on {fast}; {', '.join(slow)}")
    used = about["used"]
    if used and used["jobs"] >= SAMPLES and kind not in ("time", "play"):
        fit = max(1, math.ceil(used["cores"] - 0.2))
        if fit < used["given"]:
            out.append(f"{kind} jobs get {used['given']:g} cores and use {used['cores']:g}: cores = {fit} lets more run at once")
        elif used["cores"] > used["given"] * SLOWER:
            text = f"{kind} jobs get {used['given']:g} cores and use {used['cores']:g}"
            out.append(f"{text}: give cores = {fit}, or they slow each other down")
    pinned = [r for r in about["rows"] if r.get("pinned") and r.get("waited", 0) >= 60]
    if len(pinned) >= ENOUGH:
        total = clock(sum(r["waited"] for r in pinned))
        names = ", ".join(sorted({r["machine"] for r in pinned}))
        out.append(f"{len(pinned)} {kind} jobs asked for one machine by name ({names}) and waited {total} for it together")
    return out


def without_card(rows: list[dict]) -> list[str]:
    """Browser jobs that kept far more cores busy than they were given: nearly always the browser drew without the graphics card."""
    browsers = [r for r in rows if r["kind"] == "browser" and r.get("used") and r["secs"] >= 60]
    much = [r for r in browsers if r["used"]["cores"] >= max(4, 2.5 * r["cores"])]
    if not much:
        return []
    names = sorted({f"{r['label'] or 'no label'} on {r['machine']}" for r in much})
    where = ", ".join(names[:4]) + (f" and {len(names) - 4} more" if len(names) > 4 else "")
    least = min(r["used"]["cores"] for r in much)
    text = f"{len(much)} browser job{'s' * (len(much) != 1)} used {least:.0f} cores or more ({where})"
    option = "--use-angle=gl-egl --enable-gpu --ignore-gpu-blocklist"
    return [f"{text}: the browser probably draws without the graphics card; start it with {option}"]


def slow_starts(rows: list[dict]) -> list[str]:
    """Projects whose jobs hold a place for long before their work begins."""
    out = []
    for project in sorted({r["project"] for r in rows}):
        mine = [r for r in rows if r["project"] == project and r["secs"] >= 20 and "prep" in r]
        late = [r for r in mine if r.get("used") and r["prep"] >= 0.3 * r["secs"]]
        if len(late) >= ENOUGH and len(late) >= 0.3 * len(mine):
            prep, secs = clock(median(r["prep"] for r in late)), clock(median(r["secs"] for r in late))
            text = f"{len(late)} of {len(mine)} jobs of {project} hold a place for {prep} of {secs} before their work begins"
            out.append(f"{text}: copy fewer files")
        never = [r for r in mine if not r.get("used") and r["prep"] >= 20]
        if len(never) >= ENOUGH:
            out.append(f"{len(never)} jobs of {project} were never seen at work: they only copied files, or do not pass on DIBS_JOB")
        idle = [r for r in mine if r.get("used") and r["used"]["cores"] < 0.1 and r["secs"] >= 60]
        if len(idle) >= ENOUGH:
            out.append(f"{len(idle)} jobs of {project} held a place but did almost nothing: do their scripts have a line of their own?")
    return out


def advise(rows: list[dict], days: float) -> dict:
    ran = [r for r in rows if r["machine"]]
    well = [r for r in ran if r["code"] == 0]
    kinds, tips = {}, []
    for kind in sorted({r["kind"] or "node" for r in ran}, key=lambda k: -sum((r["kind"] or "node") == k for r in ran)):
        mine = [r for r in ran if (r["kind"] or "node") == kind]
        good = [r for r in well if (r["kind"] or "node") == kind]
        about = {"rows": mine, "speeds": speeds(good), "used": usage(mine)}
        tips += suggestions(kind, about)
        machines = {}
        for name in sorted({r["machine"] for r in mine}):
            there = [r for r in mine if r["machine"] == name]
            waits = [r["waited"] for r in there if "waited" in r]
            machines[name] = {
                "jobs": len(there), "hours": round(sum(r["secs"] for r in there) / 3600, 2),
                "waited": round(sum(waits) / len(waits)) if waits else None, **about["speeds"].get(name, {"times": None, "pieces": 0}),
            }  # fmt: skip
        kinds[kind] = {"jobs": len(mine), "used": about["used"], "machines": machines}
    tips += without_card(ran)
    tips += slow_starts(ran)
    since = min((r.get("at", 0) for r in ran), default=0)
    return {"days": days, "since": since, "jobs": len(ran), "kinds": kinds, "same": same_work(well), "suggestions": tips, "enough": ENOUGH}
