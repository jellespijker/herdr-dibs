"""Whose turn it is. Pure: gets everything it needs and changes nothing outside its result."""

from __future__ import annotations

import math
import os

from .model import DEFAULTS, KINDS, median
from .settings import Settings

FRESH = 120.0  # a measurement older than this is not trusted
LARGE_AFTER = 300.0  # after this wait a job gets a machine kept free for it
LATE_AFTER = 1800.0  # after this wait nothing goes before it on that machine any more: without this a job can wait for ever
DISK_STALLS = 30.0  # % of the last minute that a machine stood still waiting for its disk: it gets no new jobs
MEM_STALLS = 10.0  # the same for memory: it is moving memory to disk and back
SLOW_ANSWER = 6.0  # seconds; measuring takes one or two, so the network or the machine is in trouble: others are chosen first
SLOW_COSTS = 0.5
KNOWN = 3  # so many times the same work must have run before its duration counts
TRIES = 2  # how often a job tries a machine that its script cannot reach
AGAIN_AFTER = float(os.environ.get("DIBS_AGAIN_AFTER", 45))  # seconds between those; tests shorten it
ALIKE, ALIKE_LEAST = 20, 5  # new work is judged by so many other labels of its project and kind, and not by fewer
NEW_COUNTS = 1.5  # times what those used
LONE_PEAK = 2.0  # times the next highest: a single run this far above the others does not count
CARD_COUNTS = 1.2  # times the most graphics memory seen: a look every half minute misses the very top
STICKY_FOR = 60.0  # how long a build waits for the machine with its earlier build


class Turn:
    """grants: job, machine, devices. line: waiting jobs in order. why: what a waiting job waits for. kept: machine -> the job
    it is kept free for."""

    def __init__(self, grants: list[tuple[str, str, list[str]]] | None = None, line: list[str] | None = None,
                 why: dict[str, str] | None = None, kept: dict[str, str] | None = None):  # fmt: skip
        self.grants, self.line, self.why, self.kept = grants or [], line or [], why or {}, kept or {}


def requirements(job: dict, settings: Settings, machine: str = "") -> dict:
    """What the job needs, on this machine if one is given. The most specific word wins.

    `cores` is what it counts for; `told` is what the job hears that it may use; `size` is what a machine must have to take it.
    `uses`, `grows` and `fills` are the cores, the memory and the graphics memory that the same work was seen to use: what was
    measured goes before what was asked. More cores than asked never count, so that a job's own words stay the limit."""
    base, kind = job["base"], job["kind"]
    req = {**DEFAULTS, **KINDS.get(base, {}), **settings.kinds.get(base, {}), **job.get("file", {})}
    if kind != base:
        req |= settings.kinds.get(kind, {})
    if machine:
        own = settings.machines[machine]["kinds"]
        req |= own.get(base, {}) | (own.get(kind, {}) if kind != base else {})
    req |= job.get("asked", {})
    req["told"] = req["cores"]
    if req["cores"] != "all" and req["idle"]:
        req["cores"] = max(min(1, req["cores"]), req["cores"] - req["idle"])
    req["size"] = req["cores"]
    if req["cores"] != "all" and not req["alone"] and job.get("uses"):
        req["cores"] = min(req["cores"], job["uses"])
    req["mem"] = max(req["mem"], job.get("grows", 0.0))
    if req["vram"] and job.get("fills"):
        req["vram"] = max(job["fills"], job.get("asked", {}).get("vram", 0.0))
    return req


def uses(job: dict, busy: dict[str, list[float]]) -> float:
    """The cores to count for a job, by what is known of earlier work, or 0 when that is too little: the most that one of its
    last runs used. New work counts for half as much again as the most of the last other work of its project and kind.

    The most and not the middle one, and the half on top: without them machines were too full twice as often on a recorded day."""
    seen, more = busy.get(work(job)), 1.0
    if not seen:
        start = f"{job['project']}\t{job['kind']}\t"
        seen, more = [runs[-1] for key, runs in busy.items() if key.startswith(start) and runs][-ALIKE:], NEW_COUNTS
        if len(seen) < ALIKE_LEAST:
            return 0.0
    return max(0.1, math.ceil(round(max(seen) * more * 10, 3)) / 10)


def grows(job: dict, sizes: list[float], settings: Settings, measured: dict[str, dict], off: list[str]) -> float:
    """The memory to count for a job by its last runs, or 0. Only when some machine it may use has twice that: on a computer
    that is just large enough, the job would wait for memory that never comes free."""
    seen = max(sizes, default=0.0)
    have = [settings.machines[n].get("mem") or (measured.get(n) or {}).get("mem_total", 0.0) for n in candidates(job, settings, off)]
    return seen if seen and max(have, default=0.0) >= 2 * seen else 0.0


def fills(job: dict, tops: list[float], settings: Settings, measured: dict[str, dict], off: list[str]) -> float:
    """The graphics memory to count for a job by the most that its last runs took, or 0 when too little is known. One peak
    that stands alone is left out: it would hold up every job of that work, and the line behind them. As with memory, only
    when some machine it may use has a card twice that large."""
    if len(tops) < KNOWN:
        return 0.0
    most, second = sorted(tops)[:-3:-1]
    seen = math.ceil(round((second if most > LONE_PEAK * second else most) * CARD_COUNTS * 10, 3)) / 10
    have = [((measured.get(n) or {}).get("card") or {}).get("total", 0.0) for n in candidates(job, settings, off)]
    return seen if max(have, default=0.0) >= 2 * seen else 0.0


def still_grows(j: dict) -> float:
    """What a running job will still take, by its earlier runs: a browser fills its memory only after a while."""
    return max(0.0, j.get("grows", 0.0) - j.get("used", {}).get("mem", 0.0))


def split_needs(req: dict, settings: Settings) -> tuple[list[str], list[str]]:
    """Labels that a device has, and labels that the machine must have."""
    on_devices = {label for d in settings.devices.values() for label in d["labels"]}
    return [n for n in req["needs"] if n in on_devices], [n for n in req["needs"] if n not in on_devices]


def free_devices(job: dict, wanted: list[str], jobs: dict, settings: Settings, off: set[str]) -> list[str] | None:
    taken = {d for i, j in jobs.items() if j["status"] != "waiting"
             and not (job.get("using") and i.startswith(job["using"])) for d in j["devices"]}
    chosen = list(job["on_devices"])
    if taken.intersection(chosen) or off.intersection(chosen):
        return None
    for label in wanted:
        if any(label in settings.devices[name]["labels"] for name in chosen):
            continue
        for name, d in settings.devices.items():
            if label in d["labels"] and name not in taken and name not in off:
                chosen.append(name)
                break
        else:
            return None
    return chosen


def refuses(m: dict, job: dict) -> bool:
    kinds = {job["base"], job["kind"]}
    return bool(kinds.intersection(m["never"]) or (m["only"] and not kinds.intersection(m["only"])))


def fit(job: dict, name: str, there: list[dict], measured: dict | None, settings: Settings, now: float) -> tuple[str, float]:
    """("", score) when the job fits on this machine now, else (reason, 0). `there`: the jobs that run on it."""
    m = settings.machines[name]
    req = requirements(job, settings, name)
    _, labels = split_needs(req, settings)
    if any(label not in m["labels"] for label in labels):
        return "it lacks a label", 0.0
    if refuses(m, job):
        return f"no {job['kind']} jobs there", 0.0
    if name in job.get("tried", ()):
        tried = job["tried"][name] if isinstance(job["tried"], dict) else [TRIES, now]  # a list: from an older home process
        if tried[0] >= TRIES:
            return "the script could not reach it", 0.0
        if now - tried[1] < AGAIN_AFTER:
            return "the script could not reach it; it gets one more try soon", 0.0
    if alone := [j for j in there if j["alone"]]:  # before the next line: nobody measures a machine that is not to be disturbed
        return f"a {alone[0]['kind']} job has it to itself", 0.0
    if not measured or now - measured["at"] > FRESH:
        return "not checked yet", 0.0
    if not measured["up"]:
        return "it does not answer", 0.0
    stall = measured.get("stall") or {"disk": 0.0, "mem": 0.0}
    if stall["mem"] >= MEM_STALLS:
        return "it is short of memory", 0.0
    if stall["disk"] >= (DISK_STALLS / 3 if req["alone"] else DISK_STALLS):  # a slow disk spoils a measurement sooner
        return "its disk cannot keep up", 0.0
    total = m["cores"] or measured["cores"]
    room = total - m["keep"]
    cores = room if req["cores"] == "all" else req["cores"]
    if req["size"] != "all" and req["size"] > room:
        return "too small", 0.0
    if req["card"] and not measured.get("card"):
        return "no graphics card", 0.0
    if req["mem"] > (m.get("mem") or measured["mem_total"]):
        return "too little memory", 0.0
    if req["alone"] and there:
        return "in use", 0.0
    if m["jobs"] and len(there) >= m["jobs"]:
        return f"has its {m['jobs']} job{'s' * (m['jobs'] != 1)}, the most it may have", 0.0
    for kind in {job["base"], job["kind"]}:
        most = m["max"].get(kind)
        if most is not None and sum(kind in (j["base"], j["kind"]) for j in there) >= most:
            return f"has its {most} {kind} job{'s' * (most != 1)}", 0.0
    booked = sum(j["cores"] for j in there)
    other = measured["other"]
    if req["alone"]:
        if other > max(1.0, total * 0.25):
            return "busy with other work", 0.0
        if measured.get("card") and measured["card"]["busy"] > m["quiet_card"]:
            return "its graphics card is busy with other work", 0.0
    elif cores > total - booked - max(m["keep"], other) and not (cores == room and not there and other <= max(1.0, total * 0.25)):
        # A job for the whole machine starts beside a little other work; it would wait for ever otherwise.
        return "in use" if there else "busy with other work", 0.0
    newer = [j for j in there if j["started"] > measured["at"]]
    if req["mem"] > measured["mem_free"] - sum(j["mem"] if j in newer else still_grows(j) for j in there):
        before = f" for the {req['mem']:g} GB it used before" if job.get("grows", 0.0) >= req["mem"] else ""
        return "too little free memory" + before, 0.0
    if req["disk"] > measured["disk_free"]:
        return "too little free disk", 0.0
    # What is free now, and what is not promised yet: a job that has just begun has hardly filled the card.
    card = measured.get("card") or {"free": 0.0, "total": 0.0}
    if req["vram"] and req["vram"] > min(card["free"] - sum(j["vram"] for j in newer), card["total"] - sum(j["vram"] for j in there)):
        return "too little free graphics memory", 0.0
    slow = SLOW_COSTS if measured.get("took", 0) >= SLOW_ANSWER else 0.0
    return "", (booked + other + cores) / total + m["avoid"] + slow


def rank(job: dict) -> int:
    """0: moved to the front by the person, 1: urgent, 2: any other, 3: only when nobody else waits."""
    return 0 if job.get("front") else 1 if job.get("urgent") else 3 if job.get("spare") else 2


def in_order(waiting: list[dict], used: dict[str, float]) -> list[dict]:
    """The line: moved to the front, then urgent, then the others, and last what can wait for a quiet moment."""
    order = sorted((j for j in waiting if rank(j) == 0), key=lambda j: j["front"])
    last = dict(used)
    for which in (1, 2, 3):
        order += by_turns([j for j in waiting if rank(j) == which], last)
    return order


def by_turns(jobs: list[dict], last: dict[str, float]) -> list[dict]:
    """The project that used least recently first. Notes in `last` who had a turn."""
    rest: dict[str, list[dict]] = {}
    for j in sorted(jobs, key=lambda j: j["since"]):
        rest.setdefault(j["project"], []).append(j)
    turn = max([0.0, *last.values()])
    order = []
    while rest:
        project = min(rest, key=lambda p: (last.get(p, 0.0), rest[p][0]["since"]))
        order.append(rest[project].pop(0))
        turn += 1
        last[project] = turn
        if not rest[project]:
            del rest[project]
    return order


def candidates(job: dict, settings: Settings, off: list[str]) -> list[str]:
    """Somebody's own computer (by_request) takes only jobs that ask for it."""
    asked = {*job["on"], *job.get("also", [])}
    return [n for n, m in settings.machines.items() if n not in off and (n in asked or (not job["on"] and not m["by_request"]))]


def counts(job: dict, settings: Settings, off: list[str]) -> dict[str, float | str]:
    """For how many cores a waiting job counts on each machine that it may use."""
    if not wants_machine(job, settings):
        return {}
    out = {}
    for name in candidates(job, settings, off):
        req, m = requirements(job, settings, name), settings.machines[name]
        if set(split_needs(req, settings)[1]) <= set(m["labels"]) and not refuses(m, job):
            out[name] = req["cores"]
    return out


def calm(measured: dict | None) -> dict | None:
    """The same machine without what else happens there. A job keeps the machine that is kept free for it through a busy
    moment: otherwise others slip in at every such moment, and a job for the whole machine never gets its turn."""
    if not measured or not measured["up"]:
        return measured
    card = measured.get("card")
    card = card and {**card, "busy": 0, "free": card["total"]}
    return {**measured, "other": 0.0, "stall": None, "mem_free": measured["mem_total"], "card": card}


def work(job: dict) -> str:
    """The same work has the same key; "" without a label."""
    return f"{job['project']}\t{job['kind']}\t{job['label']}" if job["label"] else ""


def opens(keeper: dict, name: str, there: list[dict], times: dict[str, list[float]], settings: Settings,
          measured: dict, now: float) -> float:  # fmt: skip
    """Seconds until the keeper can start on the machine that is kept free for it, by what is known of the jobs there."""

    def left(j: dict) -> float:
        ran, usual = now - j["started"], times.get(work(j), [])
        # Longer than usual, or never seen: what has run for long mostly goes on for a while.
        return max(median(usual) - ran if len(usual) >= KNOWN else 0.0, ran / 4)

    stay, at, empty = sorted(there, key=left), 0.0, calm({**measured, "at": now})
    while stay and fit(keeper, name, stay, empty, settings, now)[0]:
        at = left(stay.pop(0))
    return at


def slips_by(job: dict, keeper: dict, name: str, there: list[dict], times: dict[str, list[float]], settings: Settings,
             measured: dict, now: float) -> bool:  # fmt: skip
    """A job that is surely done before the keeper can start may use the machine meanwhile: it delays nobody.

    Only with a duration that is known. Guessing it from similar work was tried on a recorded evening, and made all wait longer."""
    mine = times.get(work(job), [])
    return bool(there) and len(mine) >= KNOWN and 1.25 * max(mine) <= opens(keeper, name, there, times, settings, measured, now)


def leaves_room(job: dict, keeper: dict, there: list[dict], name: str, settings: Settings, measured: dict) -> bool:
    """A job may use a machine that is kept free when the keeper still has its place beside it, whoever leaves first."""
    m, needs = settings.machines[name], requirements(keeper, settings, name)
    mine = running_part(job, name, [], settings, measured, 0.0)
    if needs["alone"] or mine["alone"] or (m["jobs"] and len(there) + 2 > m["jobs"]):
        return False
    freed = {"cores": 0.0, "mem": 0.0, "vram": 0.0}
    for kind in {keeper["base"], keeper["kind"]} & set(m["max"]):
        same = [j for j in there if kind in (j["base"], j["kind"])]
        if kind in (job["base"], job["kind"]) and len(same) + 2 > m["max"][kind]:
            return False
        must = max(0, len(same) + 1 - m["max"][kind])  # so many of this kind leave before the keeper can start
        for what in freed:
            freed[what] = max(freed[what], sum(sorted(j[what] for j in same)[:must]))
    total = m["cores"] or measured["cores"]
    wants = {**needs, "cores": total - m["keep"] if needs["cores"] == "all" else needs["cores"]}
    have = {"cores": total - max(m["keep"], measured["other"]), "mem": measured["mem_total"],
            "vram": (measured.get("card") or {"total": 0.0})["total"]}  # fmt: skip
    return all(wants[w] + mine[w] + sum(j[w] for j in there) - freed[w] <= have[w] for w in freed)


def could_use(job: dict, name: str, settings: Settings, measured: dict, off: list[str], now: float) -> bool:
    """Whether this job could run on this machine if nothing else did."""
    return wants_machine(job, settings) and name in candidates(job, settings, off) \
        and not fit(job, name, [], calm({**measured, "at": now}), settings, now)[0]


def being_measured(measured: dict | None, now: float) -> bool:
    """Just asked, and nothing known: a moment's patience gives every machine a fair chance."""
    return bool(measured) and now - measured["at"] > FRESH and now - measured.get("asked", 0) < 1.2


def wants_machine(job: dict, settings: Settings) -> bool:
    """A job that only needs a device runs where it starts and takes no machine."""
    if job["kind"] or job["on"] or set(job.get("asked", {})) - {"needs", "wait", "overdue"}:
        return True
    devices, labels = split_needs(requirements(job, settings), settings)
    return bool(labels) or not (devices or job["on_devices"])


def schedule(settings: Settings, jobs: dict[str, dict], measured: dict[str, dict], used: dict[str, float],
             sticky: dict[str, str], off: list[str], now: float, times: dict[str, list[float]] | None = None) -> Turn:  # fmt: skip
    turn = Turn()
    jobs = {i: dict(j) for i, j in jobs.items()}
    order = in_order([j for j in jobs.values() if j["status"] == "waiting"], used)
    turn.line = [j["id"] for j in order]

    def there(name: str) -> list[dict]:
        return [j for j in jobs.values() if j["status"] == "running" and j["machine"] == name]

    # A job that has waited long, or goes first, gets one machine that only our own jobs keep from it.
    for job in sorted(order, key=lambda j: (rank(j), j["since"])):
        if rank(job) == 3 or (rank(job) == 2 and now - job["since"] < LARGE_AFTER) or not wants_machine(job, settings):
            continue
        req = requirements(job, settings)
        # Emptying a machine takes long. So a job that needs all of it keeps it also at the moment it is empty: otherwise
        # the first in line takes it in that same moment, and the emptying starts again.
        late = now - job["since"] >= LATE_AFTER
        whole = (late or req["alone"] or req["cores"] == "all") \
            and free_devices(job, split_needs(req, settings)[0], jobs, settings, set(off)) is not None
        busy = {n: bool(fit(job, n, there(n), measured.get(n), settings, now)[0]) for n in candidates(job, settings, off)}
        could = [n for n in busy if n not in turn.kept and (whole or busy[n])
                 and not fit(job, n, [], calm(measured.get(n)) if n == job.get("kept") or late and there(n) else measured.get(n),
                             settings, now)[0]]  # fmt: skip
        if could and (whole or all(busy[n] for n in busy if n not in turn.kept)):
            first = min(could, key=lambda n: (busy[n], n != job.get("kept"), len(there(n)), sum(j["cores"] for j in there(n))))
            turn.kept[first] = job["id"]

    for job in order:
        req = requirements(job, settings)
        wanted, _ = split_needs(req, settings)
        devices = free_devices(job, wanted, jobs, settings, set(off))
        if devices is None:
            turn.why[job["id"]] = f"waits for {' and '.join(job['on_devices'] or wanted)}"
            continue
        machine = ""
        if wants_machine(job, settings):
            if any(being_measured(measured.get(n), now) for n in candidates(job, settings, off)):
                turn.why[job["id"]] = "the machines are being measured"
                continue
            best: tuple[float, str] | None = None
            why = {}
            for name in candidates(job, settings, off):
                reason, score = fit(job, name, there(name), measured.get(name), settings, now)
                keeper = jobs[turn.kept.get(name, job["id"])]
                if not reason and keeper["id"] != job["id"] and keeper["status"] == "waiting" \
                        and (rank(keeper), keeper["since"]) < (rank(job), job["since"]) \
                        and not leaves_room(job, keeper, there(name), name, settings, measured[name]) \
                        and (now - keeper["since"] >= LATE_AFTER
                             or not slips_by(job, keeper, name, there(name), times or {}, settings, measured[name], now)):
                    reason = "kept free for a job that " + ("goes first" if rank(keeper) < 2 else "waited longer")
                before = [jobs[i] for i in turn.line if rank(jobs[i]) < 3 and jobs[i]["status"] == "waiting"] if rank(job) == 3 else []
                if not reason and any(could_use(j, name, settings, measured[name], off, now) for j in before):
                    reason = "others wait for it"
                if reason:
                    why[name] = reason
                elif best is None or score < best[0]:
                    best = (score, name)
            home = sticky.get(job.get("checkout", "")) if req["sticky"] else None
            if best and home in why and home != best[1] and now - job["since"] < STICKY_FOR \
                    and not fit(job, home, [], measured.get(home), settings, now)[0]:  # fmt: skip
                turn.why[job["id"]] = f"{home} has its earlier build and may be free soon"
                continue
            if not best:
                turn.why[job["id"]] = "; ".join(f"{n}: {r}" for n, r in why.items()) or "every machine for this is paused"
                continue
            machine = best[1]
        turn.grants.append((job["id"], machine, devices))
        jobs[job["id"]] |= running_part(job, machine, devices, settings, measured.get(machine), now)
    granted = {g[0] for g in turn.grants}
    turn.line = [i for i in turn.line if i not in granted]
    return turn


def running_part(job: dict, machine: str, devices: list[str], settings: Settings, measured: dict | None, now: float) -> dict:
    """The fields a job gets with its place."""
    req = requirements(job, settings, machine)
    cores = req["cores"]
    if machine and cores == "all":
        m = settings.machines[machine]
        cores = (m["cores"] or (measured or {}).get("cores", 1)) - m["keep"]
    told = cores if req["told"] == "all" else req["told"]
    return {
        "status": "running", "machine": machine, "devices": devices, "started": now,
        "cores": cores if machine else 0, "told": told if machine else 0,
        "mem": req["mem"] if machine else 0.0, "vram": req["vram"] if machine else 0.0,
        "alone": bool(req["alone"] and machine), "overdue": req["overdue"],
    }  # fmt: skip


def impossible(job: dict, settings: Settings) -> str:
    """Why no machine or device of this person can ever do this job, or ""."""
    req = requirements(job, settings)
    known = {x for r in [*settings.machines.values(), *settings.devices.values()] for x in r["labels"]}
    for need in req["needs"]:
        if need not in known:
            named = need in settings.machines or need in settings.devices
            hint = f"; {need} is a name, so use --on {need}, and only on the command line" if named else ""
            return f"none of your machines or devices has the label {need!r}{hint}"
    for name in [*job["on"], *job["on_devices"]]:
        if name not in settings.machines and name not in settings.devices:
            return f"you have no machine or device called {name!r}"
    if not wants_machine(job, settings):
        return ""
    why = []
    for name in candidates(job, settings, []):
        m, r = settings.machines[name], requirements(job, settings, name)
        labels = split_needs(r, settings)[1]
        if any(x not in m["labels"] for x in labels):
            why.append(f"{name} lacks {', '.join(x for x in labels if x not in m['labels'])}")
        elif refuses(m, job):
            why.append(f"{name} takes no {job['kind']} jobs")
        elif m["cores"] and r["size"] != "all" and r["size"] > m["cores"] - m["keep"]:
            why.append(f"{name} has {m['cores'] - m['keep']} cores to give")
        else:
            return ""
    return "no machine can do this: " + ("; ".join(why) or "you have none in your settings")
