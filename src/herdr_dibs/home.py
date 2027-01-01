"""The home: keeps the line in one folder. A short-lived process per connection, no server (ADR 0001)."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import select
import signal
import sys
import time
from collections.abc import Iterator
from pathlib import Path

from . import PROTOCOL, TROUBLE, __version__
from .advice import advise, failed_again, in_a_row, room, tip
from .model import EXIT_FULL, EXIT_USAGE, GRACE, KINDS, NO_NAMES, DibsError, clock
from .schedule import (
    AGAIN_AFTER,
    TRIES,
    Turn,
    candidates,
    counts,
    fills,
    grows,
    impossible,
    rank,
    requirements,
    running_part,
    schedule,
    uses,
    wants_machine,
    work,
)
from .settings import Settings, config_dir, state_dir

KEEP_TIMES = 500  # kinds of work whose duration is remembered
KEEP_RUNS = 8  # of each
PROBE_EVERY = 30.0
SILENT = 60.0  # a client that says nothing this long is gone
KEEP_EVENTS = 200
LISTEN = 25.0  # seconds without new places after jobs came back that the home had forgotten: others may still run
BEHIND = 4.0  # seconds that a job leaves the giving of turns to another one that is busy with it
TURN_EVERY = 1.0  # seconds; time passes, so the line is judged again also when nothing changed
BACK_WITHIN = 600.0  # who comes back so soon after "no place in time" goes on with the time it has waited
KEEP_HISTORY = 8_000_000  # bytes; past this the oldest quarter goes, so that it is not rewritten for every job
WATCH_EVERY = 30.0  # seconds between two looks at what running jobs use
SEEN_WELL = 60.0  # a shorter job may have ended before a look at the card said much
SEEN_JUST = 120.0  # seconds; what a disk did since an older look says little about now
STILL_CORES = 0.01  # a job that uses less than this between two looks does nothing
STILL_AFTER = 600.0  # seconds without doing anything after which its agent hears of it
EMPTY: dict = {"jobs": {}, "machines": {}, "used": {}, "sticky": {}, "off": [], "events": [], "sweeps": [], "waited": []}
EMPTY |= {"seen": 0.0, "back": 0.0}  # the last look at the failures; the last return of forgotten jobs
EMPTY |= {"ended": []}  # jobs ended while their connection was lost; their `dibs` hears it if it comes back


class Store:
    """The state, changed only while the lock is held."""

    def __init__(self, folder: Path):
        self.folder = folder
        (folder / "alive").mkdir(parents=True, exist_ok=True, mode=0o700)
        folder.chmod(0o700)
        self.path = folder / "state.json"
        self.seen: tuple[str, dict] = ("", {})
        self.text = ""  # the file as it was read last
        self.turn: tuple[Turn, float] | None = None  # judged while the lock is held; written down when it is let go

    @contextlib.contextmanager
    def open(self) -> Iterator[dict]:
        with open(self.folder / "lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = self.read()
            before = self.text
            self.turn = None
            yield state
            if json.dumps(state) != before:  # the order of the keys stays the same from file to file
                self.write(self.path, state)
            if self.turn:
                turn, at = self.turn
                self.write(self.folder / "turn.json", {"stamp": self.stamp(), "at": at, "line": turn.line, "why": turn.why})

    def write(self, path: Path, what: dict) -> None:
        tmp = path.with_suffix(f".{os.getpid()}")
        try:
            tmp.write_text(json.dumps(what))
            os.replace(tmp, path)
        except OSError:  # a full disk: the old file is still whole
            tmp.unlink(missing_ok=True)
            raise

    def in_use(self) -> bool:
        """Somebody holds the lock at this moment."""
        with open(self.folder / "lock", "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
        return False

    def quiet_for(self, now: float) -> float:
        """Seconds in which nobody reached the home; 0 when that is not remarkable."""
        try:
            quiet = now - json.loads((self.folder / "turn.json").read_text())["at"]
        except (FileNotFoundError, ValueError):
            return 0.0
        return quiet if quiet > SILENT else 0.0

    def judged(self, stamp: str, now: float) -> Turn | None:
        """The turns that somebody gave a moment ago, if nothing changed since. Every waiting job has a process here: if each
        of them judged the whole line each second, a long line would keep this computer busy."""
        try:
            last = json.loads((self.folder / "turn.json").read_text())
        except (FileNotFoundError, ValueError):
            return None
        fresh = last["stamp"] == stamp and 0 <= now - last["at"] < TURN_EVERY
        return Turn(line=last["line"], why=last["why"]) if fresh else None

    def read(self) -> dict:
        self.text = ""
        try:
            self.text = self.path.read_text()
            state = json.loads(self.text)
        except FileNotFoundError:
            state = {}
        except ValueError:
            os.replace(self.path, self.path.with_suffix(".broken"))
            state = {}
        return {**json.loads(json.dumps(EMPTY)), **state}

    def look(self, stamp: str) -> dict:
        """The state, only to look at. Every job has a process here that looks each second, and most of the time nothing changed."""
        if self.seen[0] != stamp:
            self.seen = (stamp, self.read())  # when it changes in between, the next stamp differs and it is read again
        return self.seen[1]

    # The history: one line for each job that ran, for `dibs advice`. Never the command, only the label.

    @property
    def past(self) -> Path:
        return self.folder / "history.jsonl"

    def remember(self, row: dict) -> None:
        """Only while the lock is held."""
        with open(self.past, "a") as f:
            f.write(json.dumps(row) + "\n")
        size = self.past.stat().st_size
        if size > KEEP_HISTORY:
            tmp = self.past.with_suffix(".new")
            with open(self.past, "rb") as old, open(tmp, "wb") as new:
                old.seek(size - KEEP_HISTORY * 3 // 4)
                old.readline()  # the rest of a line that began before this point
                new.write(old.read())
            os.replace(tmp, self.past)

    def history(self, days: float) -> list[dict]:
        rows = []
        since = time.time() - days * 86400
        with contextlib.suppress(FileNotFoundError):
            for line in self.past.read_text().splitlines():
                with contextlib.suppress(ValueError):  # a line cut short by a full disk
                    row = json.loads(line)
                    if row["at"] >= since:
                        rows.append(row)
        return rows

    def stamp(self) -> str:
        try:
            s = self.path.stat()
        except FileNotFoundError:
            return "none"
        return f"{s.st_mtime_ns} {s.st_ino}"  # two changes can fall in one tick of the clock

    def take_alive(self, session: str) -> object:
        f = open(self.folder / "alive" / session, "w")  # noqa: SIM115 - held until this process ends
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f

    def times(self, state: dict) -> dict[str, list[float]]:
        """How long the same work took, the last five times."""
        if "times" not in state:
            state["times"] = {}
            for r in self.history(14):
                if r["what"] in ("ended", "failed") and work(r):
                    state["times"][work(r)] = [*state["times"].pop(work(r), []), r["secs"]][-5:]
        return state["times"]

    def sizes(self, state: dict) -> dict[str, list[float]]:
        """How much memory the same work used, the last three times that it was measured."""
        if "sizes" not in state:
            state["sizes"] = {}
            for r in self.history(14):
                if r.get("used") and work(r):
                    state["sizes"][work(r)] = [*state["sizes"].pop(work(r), []), r["used"]["mem"]][-3:]
        return state["sizes"]

    def tops(self, state: dict) -> dict[str, list[float]]:
        """The most graphics memory that the same work took, the last five times that it was seen on a card."""
        if "tops" not in state:
            state["tops"] = {}
            for r in self.history(14):
                if (r.get("used") or {}).get("vram") and work(r) and r["secs"] >= SEEN_WELL:
                    state["tops"][work(r)] = [*state["tops"].pop(work(r), []), r["used"]["vram"]][-5:]
        return state["tops"]

    def busy(self, state: dict) -> dict[str, list[float]]:
        """How many cores the same work used, the last five times, and under a key without a label the project's jobs of that kind."""
        if "busy" not in state:
            state["busy"] = {}
            for r in self.history(14):
                if r.get("used") and r["secs"] >= 20:
                    add_busy(state["busy"], r, r["used"]["cores"])
        return state["busy"]

    def runs(self, state: dict) -> dict[str, list[list]]:
        """Where and how long the same work ran, the last eight times that it came to its end or was cut off by a limit of its own."""
        if "runs" not in state:
            state["runs"] = {}
            for r in self.history(14):
                if r["what"] in ("ended", "failed") and r["machine"] and work(r):
                    add_run(state["runs"], r, r["secs"] - (r.get("prep") or 0), r["code"])
            state["runs"] = dict(list(state["runs"].items())[-KEEP_TIMES:])
        return state["runs"]

    def is_alive(self, session: str) -> bool:
        try:
            with open(self.folder / "alive" / session) as f:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except FileNotFoundError:
            return False
        except BlockingIOError:
            return True
        return False


def add_busy(busy: dict[str, list[float]], job: dict, cores: float) -> None:
    for key in {work(job), f"{job['project']}\t{job['kind']}"} - {""}:
        busy[key] = [*busy.pop(key, []), cores][-5:]


def add_run(runs: dict[str, list[list]], job: dict, secs: float, code: int) -> None:
    runs[work(job)] = [*runs.pop(work(job), []), [job["machine"], max(round(secs, 1), 0.1), code]][-KEEP_RUNS:]


def event(state: dict, job: dict, what: str, now: float, code: int | None = None) -> None:
    state["events"].append({
        "at": now, "what": what, "code": code, "secs": now - (job.get("started") or job["since"]),
        **{k: job[k] for k in ("id", "project", "label", "kind", "machine", "devices", "from")},
    })  # fmt: skip
    del state["events"][:-KEEP_EVENTS]


def same_job(job: dict) -> str:
    return f"{work(job)}\t{job.get('checkout', '')}" if work(job) else ""


def project_of_agent(rows: list[dict], job: dict) -> str:
    """For a job from a folder whose name says nothing: the project its agent works for, if that is clear."""
    if not job.get("agent"):
        return ""
    names = [r["project"] for r in rows if r.get("agent") == job["agent"] and r["from"] == job["from"]]
    names = [n for n in names if n.lower() not in NO_NAMES]
    most = max(names, key=names.count, default="")
    return most if names.count(most) >= 0.75 * len(names) else ""


def waited_before(state: dict, job: dict, now: float) -> float:
    """Many scripts try again after "no place in time", and agents start a waiting job again to change what it asks for.
    Without this they would start at the end of the line each time. Counts once, and not the time between. Time that was
    waited for a quiet moment only counts for that again."""
    state["waited"] = [w for w in state["waited"] if now - w["at"] <= BACK_WITHIN]
    mine = [w for w in state["waited"] if same_job(job) and w["job"] == same_job(job) and (job.get("spare") or not w.get("spare"))]
    if not mine:
        return 0.0
    longest = max(mine, key=lambda w: w["secs"])
    state["waited"].remove(longest)
    return longest["secs"]


def leave(store: Store, state: dict, job: dict, what: str, now: float, code: int | None = None, left: bool = False) -> None:
    """`left`: something of it may still run on its machine; the next job there ends that first."""
    event(state, job, what, now, code)
    if job["status"] == "waiting" and what in ("no place in time", "gave up") and same_job(job):
        state["waited"].append({"job": same_job(job), "secs": now - job["since"], "at": now, "spare": bool(job.get("spare"))})
    if left and job["machine"]:
        state["sweeps"].append({"id": job["id"], "machine": job["machine"], "at": now})
    if job["status"] == "running" and job["machine"]:
        if not store.past.exists():
            for e in state["events"][:-1]:
                if e["machine"]:
                    store.remember(e)
        used = job.get("used")
        store.remember(state["events"][-1] | {
            "waited": round(job["started"] - job["since"], 1), "pinned": len(job.get("on", [])) == 1,
            "cores": job.get("told", job["cores"]),
            "prep": job.get("prep", 0), "urgent": bool(job.get("urgent")), "agent": job.get("agent", ""),
            "used": {"cores": round(used["cpu"] / used["secs"], 2), "mem": used["mem"],
                     **({"vram": used["vram"]} if "vram" in used else {})} if used else None,
        })  # fmt: skip
        if what in ("ended", "failed") and work(job):
            times = store.times(state)
            times[work(job)] = [*times.pop(work(job), []), round(now - job["started"], 1)][-5:]  # the latest at the end
            for key in list(times)[:-KEEP_TIMES]:
                del times[key]
            runs = store.runs(state)
            add_run(runs, job, now - job["started"] - (job.get("prep") or 0), code)
            for key in list(runs)[:-KEEP_TIMES]:
                del runs[key]
            if used:
                sizes = store.sizes(state)
                sizes[work(job)] = [*sizes.pop(work(job), []), used["mem"]][-3:]
                for key in list(sizes)[:-KEEP_TIMES]:
                    del sizes[key]
            if used and used.get("vram") and now - job["started"] >= SEEN_WELL:
                tops = store.tops(state)
                tops[work(job)] = [*tops.pop(work(job), []), used["vram"]][-5:]
                for key in list(tops)[:-KEEP_TIMES]:
                    del tops[key]
        if used and now - job["started"] >= 20:
            busy = store.busy(state)
            add_busy(busy, job, round(used["cpu"] / used["secs"], 2))
            for key in list(busy)[:-KEEP_TIMES]:
                del busy[key]
    del state["jobs"][job["id"]]
    if job.get("session"):
        (store.folder / "alive" / job["session"]).unlink(missing_ok=True)


def reap(store: Store, state: dict, now: float) -> None:
    """Lets go of jobs whose connection is gone, and of holds whose time is over.

    Two things keep a place longer. While nobody at all reached the home, the network was away and that time does not count.
    And a job that was seen at work on its machine goes on there without us (`dibs there`). Neither counts for a job that
    somebody ended: nobody is there to pass that on, so it goes at once."""
    away = store.quiet_for(now)
    for job in state["jobs"].values():
        if away and "lost" in job:
            job["lost"] += away
    for job in list(state["jobs"].values()):
        if job["status"] == "held":
            if now >= job["until"]:
                leave(store, state, job, "hold ended", now)
        elif store.is_alive(job["session"]):
            job.pop("lost", None)
        elif job.get("end"):
            state["ended"].append({"id": job["id"], "at": now})
            leave(store, state, job, "killed", now, left=job["status"] == "running")
        elif min(now - job.setdefault("lost", now), now - job.get("at_work", 0)) >= GRACE:
            ran = job["status"] == "running"
            leave(store, state, job, "connection lost" if ran else "connection lost, never started", now, left=ran)
    for key in ("sweeps", "ended"):
        state[key] = [s for s in state[key] if now - s["at"] < 86400]


def give_turns(store: Store, state: dict, settings: Settings, now: float) -> object:
    reap(store, state, now)
    if 0 <= now - state["back"] < LISTEN:
        line = sorted((j for j in state["jobs"].values() if j["status"] == "waiting"), key=lambda j: j["since"])
        why = "the home lost its connections and first listens which jobs still run"
        turn = Turn(line=[j["id"] for j in line], why={j["id"]: why for j in line})
        store.turn = (turn, now)
        return turn
    present = {i: j for i, j in state["jobs"].items() if not (j["status"] == "waiting" and "lost" in j)}
    for job in present.values():
        if job["status"] == "waiting":  # the same work may have ended while this one stood in line
            job["uses"] = uses(job, store.busy(state))
            job["fills"] = fills(job, store.tops(state).get(work(job), []), settings, state["machines"], state["off"])
    turn = schedule(settings, present, state["machines"], state["used"], state["sticky"], state["off"], now, store.times(state))
    for n, (job_id, machine, devices) in enumerate(turn.grants):
        job = state["jobs"][job_id]
        job |= running_part(job, machine, devices, settings, state["machines"].get(machine), now)
        if rank(job) < 3:  # work in a quiet moment costs the project no turn
            state["used"][job["project"]] = now + n / 1000
        if job.get("checkout") and machine and requirements(job, settings, machine)["sticky"]:
            state["sticky"][job["checkout"]] = machine
        if job.get("hold"):
            job |= {"status": "held", "until": now + job["hold"]}
    for name, job_id in turn.kept.items():
        state["jobs"][job_id]["kept"] = name
    store.turn = (turn, now)
    return turn


def note_probe(state: dict, results: dict, settings: Settings, now: float) -> None:
    for name, seen in results.items():
        if name not in settings.machines:
            continue
        old = state["machines"].get(name, {})
        if seen is None:
            state["machines"][name] = {**old, "at": now, "up": False, "asked": 0}
            continue
        if seen.get("moved") and old.get("moved") and now - old["at"] >= 1:  # MB a second, in and out
            rates = [(b - a) / 1e6 / (now - old["at"]) for a, b in zip(old["moved"], seen["moved"], strict=True)]
            seen["net"] = [round(max(0.0, r), 1) for r in rates]
        if seen.get("stall") and None not in (seen.get("disk_work"), old.get("disk_work")) and 1 <= now - old["at"] <= SEEN_JUST:
            # On a quiet machine one program that saves small bits all the time counts as a standstill, with a disk that can do more.
            worked = max(0.0, (seen["disk_work"] - old["disk_work"]) / 10 / (now - old["at"]))
            seen["stall"]["disk"] = round(min(seen["stall"]["disk"], worked), 2)
        working = seen.pop("jobs", None)  # None: an older client, which does not look at jobs
        for job in state["jobs"].values() if working is not None else ():
            secs = now - (job["started"] or now)
            if job["status"] != "running" or job["machine"] != name or secs < 5:
                continue
            if job["id"] in working:
                job["at_work"] = now
                cpu, mem, *card = working[job["id"]]  # an older client, or a machine without an nvidia card, says nothing of the card
                old_used = job.get("used", {"cpu": 0, "mem": 0})
                note_still(job, cpu, now)
                since = max(1.0, secs - job.get("prep", 0))
                # `cpu` is of the programs that live now. What a closed browser used is gone from it, so each rise is added up.
                more = max(0.0, cpu - old_used.get("last", old_used["cpu"]))
                job["used"] = {"cpu": round(old_used["cpu"] + more, 2), "mem": max(mem, old_used["mem"]), "secs": since, "last": cpu}
                if card or "vram" in old_used:
                    job["used"]["vram"] = max(*card, old_used.get("vram", 0.0), 0.0)
            elif "used" not in job:
                job["prep"] = round(secs, 1)  # nothing of it runs there yet: it copies its files
        ours = sum(j["cores"] for j in state["jobs"].values()
                   if j["status"] == "running" and j["machine"] == name and now - j["started"] > 5)  # fmt: skip
        state["machines"][name] = {**seen, "at": now, "up": True, "asked": 0, "other": round(max(0.0, seen["busy"] - ours), 1)}


def note_still(job: dict, cpu: float, now: float) -> None:
    """Since when the job does nothing. One look at which it did something is enough to begin again."""
    last = job.get("still")
    if not last:
        job["still"] = {"cpu": cpu, "at": now, "since": now}
    elif now - last["at"] >= 10:  # two looks close together say little
        # Less than before: some of its programs ended, so it does something.
        still = 0 <= cpu - last["cpu"] < STILL_CORES * (now - last["at"])
        job["still"] = {**last, "cpu": cpu, "at": now} if still else {"cpu": cpu, "at": now, "since": now}


def does_nothing(job: dict) -> float:
    """For how many seconds, as far as was seen; 0 when it is too short to say anything, or when that is usual for such work."""
    still = job.get("still")
    if not still or job["status"] != "running" or job["devices"] or {job["base"], job["kind"]} & {"ai", "play"}:
        return 0.0  # it may wait for a device, a person or a program that runs there anyway
    secs = still["at"] - still["since"]
    return secs if secs >= STILL_AFTER else 0.0


def due(state: dict, names: list[str], now: float, age: float = PROBE_EVERY) -> list[str]:
    """Machines to measure now; remembers who was asked, so that two clients do not both do it."""
    out = []
    quiet = {j["machine"] for j in state["jobs"].values() if j["status"] == "running" and j.get("alone")}
    for name in names:
        if name in quiet:
            continue  # a measurement runs there: do not disturb it
        m = state["machines"].setdefault(name, {"at": 0, "up": False, "asked": 0})
        if now - m["at"] >= age and now - m.get("asked", 0) >= 12:
            m["asked"] = now
            out.append(name)
    return out


def ssh_name(settings: Settings, state: dict, name: str, client: str) -> str:
    """How the client reaches this machine; "" when it is that machine itself."""
    m = settings.machines[name]
    host = m["hostname"] or state["machines"].get(name, {}).get("hostname", "")
    return "" if host == client else m["ssh"]


def reachable(settings: Settings, state: dict, names: list[str], client: str) -> dict[str, str]:
    """Whom this client measures. Somebody's own computer measures itself; others often cannot log in there."""
    hosts = {n: ssh_name(settings, state, n, client) for n in names if n in settings.machines}  # not: taken out while a job runs there
    for n in [n for n, ssh in hosts.items() if ssh and settings.machines[n]["by_request"]]:
        del hosts[n]
        state["machines"][n]["asked"] = 0
    return hosts


def describe(job: dict, now: float) -> str:
    text = f"{job['project']}{' (' + job['label'] + ')' if job['label'] else ''}"
    return f"{text} {clock(now - job['started'])}" if job["status"] != "waiting" else text


class Connection:
    def __init__(self, store: Store):
        self.store, self.buffer, self.closed = store, b"", False
        self.good: Settings | None = None
        self.good_from: object = None
        self.heard = time.time()

    def send(self, **message: object) -> None:
        try:
            sys.stdout.write(json.dumps(message) + "\n")
            sys.stdout.flush()
        except (BrokenPipeError, ValueError):
            self.closed = True

    def receive(self, wait: float) -> list[dict]:
        if b"\n" not in self.buffer and select.select([0], [], [], wait)[0]:
            data = os.read(0, 1 << 16)
            self.closed = self.closed or not data
            self.buffer += data
            self.heard = time.time()
        *lines, self.buffer = self.buffer.split(b"\n")
        return [json.loads(line) for line in lines if line.strip()]

    def settings(self) -> Settings:
        """The settings as they are now. A mistake made in them while jobs run must not end those jobs."""
        try:
            s = (config_dir() / "settings.toml").stat()
            stamp = (s.st_mtime_ns, s.st_ino, s.st_size)
        except OSError:
            stamp = None
        if self.good and stamp and stamp == self.good_from:
            return self.good
        try:
            self.good, self.good_from = Settings.load(), stamp
        except DibsError:
            if not self.good:
                raise
        return self.good

    # One job, from asking to done.

    def submit(self, message: dict) -> None:
        """A new job. Or one that the home forgot while its connection was lost: then `waited` and perhaps `place` and `ran`
        tell how far it was. Durations, because the clocks of two computers differ."""
        settings = self.settings()
        job = message["job"]
        now = time.time()
        names, here_too = job.pop("on"), job.pop("here_too", False)
        client = job["from"]
        unnamed = job.pop("unnamed", False)
        rows = self.store.history(1) if unnamed and job.get("agent") else []  # before the lock: it takes a moment
        with self.store.open() as state:
            if unnamed:
                job["project"] = project_of_agent([*rows, *state["jobs"].values()], job) or job["project"]
            mine = [n for n in settings.machines if ssh_name(settings, state, n, client) == ""]
            if "here" in names:
                if not mine:
                    self.send(ev="alone", text="this computer is not one of the shared machines")
                    return
                names = [n for n in names if n != "here"] + mine
            if self.unknown_kind(job, settings):
                return
            job |= {
                "also": mine if here_too else [],
                "on": [n for n in names if n not in settings.devices], "on_devices": [n for n in names if n in settings.devices],
                "status": "waiting", "since": now, "machine": "", "devices": [], "session": os.urandom(8).hex(),
                "project": settings.counts_as(job["project"]), "started": None,
            }  # fmt: skip
            reason = impossible(job, settings)
            if reason:
                self.send(ev="error", text=reason, code=EXIT_USAGE)
                return
            if job.get("hold") and wants_machine(job, settings):
                text = "only devices can be held; a machine is free again when its job ends"
                self.send(ev="error", text=text, code=EXIT_USAGE)
                return
            if job.setdefault("urgent", ""):
                job["urgent"] = {"why": job["urgent"][:100], "at": now}
            wait, waited, place = requirements(job, settings)["wait"], message.get("waited", 0.0), message.get("place")
            job["deadline"] = now + max(wait - waited, 10.0)  # time to measure the machines at least once
            job["since"] = now - (waited or waited_before(state, job, now))
            job["uses"] = uses(job, self.store.busy(state))
            job["grows"] = grows(job, self.store.sizes(state).get(work(job), []), settings, state["machines"], state["off"])
            job["fills"] = fills(job, self.store.tops(state).get(work(job), []), settings, state["machines"], state["off"])
            if place and (not place["machine"] or place["machine"] in settings.machines):
                seen = state["machines"].get(place["machine"])
                job |= running_part(job, place["machine"], place["devices"], settings, seen, now - message["ran"])
                job["since"] -= message["ran"]
                if place["cores"] != job["told"]:  # the settings changed since
                    job |= {"cores": place["cores"], "told": place["cores"]}
                state["sweeps"] = [s for s in state["sweeps"] if s["id"] != job["id"]]  # it is alive after all
            if message["op"] == "attach" and now - state["back"] > 10 * LISTEN:
                state["back"] = now
            told = job["started"]
            alive = self.store.take_alive(job["session"])
            state["jobs"][job["id"]] = job
        words = {*settings.devices, *(x for d in settings.devices.values() for x in d["labels"])}
        self.send(ev="line", devices=sorted(words), wait=job["deadline"] - now, **({"project": job["project"]} if unnamed else {}))
        self.stay(job["id"], job["session"], alive, told)

    def unknown_kind(self, job: dict, settings: Settings) -> bool:
        known = {**KINDS, **settings.kinds}
        if job["base"] in known:
            return False
        text = f"unknown kind {job['base']!r}; there are: {', '.join(sorted(known))}"
        self.send(ev="error", text=text, code=EXIT_USAGE)
        return True

    def attach(self, message: dict) -> None:
        session = os.urandom(8).hex()
        alive = self.store.take_alive(session)
        with self.store.open() as state:
            job = state["jobs"].get(message["id"])
            if not job and any(e["id"] == message["id"] for e in state["ended"]):
                self.send(ev="end")
                return
            if job:
                state["sweeps"] = [s for s in state["sweeps"] if s["id"] != job["id"]]
            elif not message.get("job"):  # an older client
                self.send(ev="gone")
                return
        if not job:
            self.submit(message)
            return
        with self.store.open() as state:
            job = state["jobs"].get(message["id"])
            if not job:
                self.send(ev="gone")
                return
            (self.store.folder / "alive" / job["session"]).unlink(missing_ok=True)
            job["session"] = session
            job.pop("lost", None)
            # A place that was given just as the connection broke: the client has not heard of it.
            told = job["started"] if message.get("place") or not message.get("job") else None
            left = job["deadline"] - time.time()
        self.send(ev="line", wait=left)
        self.stay(message["id"], session, alive, told)

    def stay(self, job_id: str, session: str, alive: object, told: float | None = None) -> None:
        """Until the job is done: give turns, pass on what concerns this job, listen.

        `told`: when the place began that the client knows of. A second place, after 75, begins at another time."""
        stamp, passed, behind, spoken, began = -1, 0.0, 0.0, 0.0, time.time()
        while True:
            now, settings = time.time(), self.settings()  # whoever gives the turns must know what the person changed since
            for message in self.receive(0 if stamp == -1 else 0.3):
                if self.heed(message, job_id, session):
                    return
                stamp = -1
            if self.closed or now - self.heard > SILENT:
                return  # the lock goes with this process; the place is kept for a while
            fresh = self.store.stamp()
            if fresh == stamp and now - passed < (10 if told else TURN_EVERY):
                continue
            turn = self.store.judged(fresh, now)
            if turn:  # another one has just given turns: only look whether anything concerns this job
                state = self.store.look(fresh)
                if self.nothing_new(state, settings, job_id, session, told, now):
                    stamp, passed = fresh, now
                    job = state["jobs"][job_id]
                    if job["status"] == "waiting" and now - spoken >= 30 and now - began > 1.5:
                        spoken = now
                        self.send(ev="waiting", text=self.waiting_text(state, turn, job, now))
                    continue
            elif stamp != -1 and now - (behind or now) < BEHIND and self.store.in_use():
                behind = behind or now
                continue  # after a change all jobs come here at once; one gives the turns, the others read them in a moment
            passed, behind = now, 0.0
            with self.store.open() as state:
                turn = self.store.judged(self.store.stamp(), now) or give_turns(self.store, state, settings, now)
                job = state["jobs"].get(job_id)
                if not job or job["session"] != session:
                    self.send(ev="gone")
                    return
                if job.get("end"):
                    self.send(ev="end")
                if job["status"] == "waiting":
                    if now >= job["deadline"]:
                        text = f"no place after {clock(now - job['since'])}: {turn.why.get(job_id, 'others were first')}"
                        if same_job(job):
                            text += f". Start it again within {BACK_WITHIN / 60:.0f} minutes and it keeps the time it has waited"
                        self.send(ev="full", text=text, code=EXIT_FULL)
                        leave(self.store, state, job, "no place in time", now, EXIT_FULL)
                        return
                    self.ask_probe(state, settings, job, now)
                    if now - spoken >= 30 and now - began > 1.5:
                        spoken = now
                        self.send(ev="waiting", text=self.waiting_text(state, turn, job, now))
                elif told != job["started"]:
                    told = job["started"]
                    self.grant(state, settings, job)
                    if job["status"] == "held":
                        return
                elif job["machine"]:
                    if does_nothing(job) and not job["still"].get("told"):
                        job["still"]["told"] = True
                        self.send(ev="note", text=f"this job has done nothing on {job['machine']} for {clock(does_nothing(job))}. "
                                  "Does it hang? It is not ended for that; look at it, and end it yourself if it does")  # fmt: skip
                    if now - job["started"] >= 8:  # soon a first time, so that short jobs are measured too
                        self.ask(state, settings, job, due(state, [job["machine"]], now, WATCH_EVERY if job.get("used") else 5))
            stamp = self.store.stamp()

    def nothing_new(self, state: dict, settings: Settings, job_id: str, session: str, told: float | None, now: float) -> bool:
        job = state["jobs"].get(job_id)
        if not job or job["session"] != session or job.get("end") or "lost" in job:
            return False
        if job["status"] == "waiting":
            names = candidates(job, settings, state["off"]) if wants_machine(job, settings) else []
            return now < job["deadline"] and not due(state, names, now)
        if told != job["started"] or (does_nothing(job) and not job["still"].get("told")):
            return False
        names = [job["machine"]] if job["machine"] and now - job["started"] >= 8 else []
        return not due(state, names, now, WATCH_EVERY if job.get("used") else 5)

    def ask_probe(self, state: dict, settings: Settings, job: dict, now: float) -> None:
        if not wants_machine(job, settings):
            return
        self.ask(state, settings, job, due(state, candidates(job, settings, state["off"]), now))

    def ask(self, state: dict, settings: Settings, job: dict, names: list[str]) -> None:
        hosts = reachable(settings, state, names, job["from"])
        if hosts:
            self.send(ev="probe", machines=hosts)

    def grant(self, state: dict, settings: Settings, job: dict) -> None:
        name = job["machine"]
        sweeps = [s["id"] for s in state["sweeps"] if s["machine"] == name]
        state["sweeps"] = [s for s in state["sweeps"] if s["machine"] != name]
        told = job.get("told", job["cores"])
        runs = self.store.runs(state).get(work(job), []) if name and work(job) else []
        cores = self.tip(state, job, told) if name and not job["alone"] else ""
        self.send(
            tip="; ".join(t for t in (failed_again(in_a_row(runs), KEEP_RUNS), cores) if t), failed=in_a_row(runs),
            ev="place", machine=name, ssh=ssh_name(settings, state, name, job["from"]) if name else "",
            limit=room(runs, name) if runs else (0, 0),
            cores=told, sweeps=sweeps, devices=job["devices"], until=job.get("until"),
            gently=bool(name and settings.machines[name]["by_request"]), mem=job.get("mem", 0),
            share=[settings.machines[name][k] for k in ("cores", "keep")] if name else None,
            addresses=[settings.devices[d]["address"] for d in job["devices"]],
        )  # fmt: skip

    def tip(self, state: dict, job: dict, told: float, waits: bool = False) -> str:
        busy = state.get("busy") or {}
        return tip(told, busy.get(work(job), []), busy.get(f"{job['project']}\t{job['kind']}", []), waits)

    def waiting_text(self, state: dict, turn: object, job: dict, now: float) -> str:
        at = turn.line.index(job["id"]) + 1 if job["id"] in turn.line else 1
        holders: dict[str, list[str]] = {}
        for j in state["jobs"].values():
            if j["status"] != "waiting":
                for name in [j["machine"], *j["devices"]]:
                    if name:
                        holders.setdefault(name, []).append(describe(j, now))
        text = f"waiting {clock(now - job['since'])} of {clock(job['deadline'] - job['since'])}, number {at} of {len(turn.line)} in line"
        text += f"; {turn.why.get(job['id'], 'others are first')}"
        if holders:
            text += ". Now: " + "; ".join(f"{n}: {', '.join(who)}" for n, who in sorted(holders.items()))
        settings = self.settings()
        least = [req["told"] for n in candidates(job, settings, state["off"]) if not (req := requirements(job, settings, n))["alone"]]
        advice = self.tip(state, job, min(least), waits=True) if least and "all" not in least and same_job(job) else ""
        return f"{text}. {advice}" if advice else text

    def heed(self, message: dict, job_id: str, session: str) -> bool:
        """Handles what the client says; True when the job has left."""
        now, op = time.time(), message["op"]
        if op == "ping":
            return False
        settings = self.settings()
        with self.store.open() as state:
            job = state["jobs"].get(job_id)
            if not job or job["session"] != session:
                return True
            if op == "probed":
                note_probe(state, message["results"], settings, now)
            elif op == "again":  # the script could not reach its machine: back in line, with its first arrival time
                name = job["machine"]
                if name in state["machines"]:
                    state["machines"][name] |= {"up": False, "at": now - PROBE_EVERY, "asked": 0}  # look again at once
                earlier = job["tried"] if isinstance(job.get("tried"), dict) else {}
                tried = {**earlier, name: [earlier.get(name, [0])[0] + 1, now]}
                job |= {"status": "waiting", "machine": "", "devices": [], "started": None, "tried": tried}
                if name:  # it may have started something there before the connection broke
                    state["sweeps"].append({"id": job["id"], "machine": name, "at": now})
                for what in ("used", "prep", "at_work", "still"):  # what it did there says nothing about the next machine
                    job.pop(what, None)
                job["deadline"] = max(job["deadline"], now + 2 * AGAIN_AFTER)
                # Only machines that take such a job: one that never does is never tried either.
                if all(tried.get(n, [0])[0] >= TRIES for n in counts(job, settings, state["off"])):
                    text = "its script could reach none of the machines. If other jobs do reach them, look for another fault that ends " \
                           "with exit code 75, such as a folder beside the project that is missing"
                    self.send(ev="full", text=text, code=EXIT_FULL)
                    leave(self.store, state, job, "no machine could be reached", now, EXIT_FULL)
                    return True
            elif op == "done":
                code = message["code"]
                what = message.get("what") or ("ended" if code == 0 else "failed")
                leave(self.store, state, job, what, now, code, message.get("left", False))
                give_turns(self.store, state, settings, now)
                return True
        return False


# One question, one answer.


def answer(store: Store, message: dict) -> dict:
    op, now, settings = message["op"], time.time(), Settings.load()
    if op == "advice":
        return {"ev": "advice", **advise(store.history(message["days"]), message["days"])}
    with store.open() as state:
        jobs, ended = state["jobs"], None
        if op == "finish":
            job = jobs.get(message["id"])
            if job:
                leave(store, state, job, message["what"], now, message.get("code"), message.get("left", False))
        elif op == "probed":
            note_probe(state, message["results"], settings, now)
        elif op in ("on", "off"):
            for name in message["names"]:
                if name not in settings.machines and name not in settings.devices:
                    raise DibsError(f"you have no machine or device called {name!r}")
            rest = [n for n in state["off"] if n not in message["names"]]
            state["off"] = rest if op == "on" else sorted({*rest, *message["names"]})
        elif op in ("front", "urgent", "end", "release"):
            found = [j for j in jobs.values() if j["id"].startswith(message["id"])]
            if op == "release" and not found:
                found = [j for j in jobs.values() if message["id"] in j["devices"]]
            found = [j for j in found if op != "release" or j["status"] == "held"]
            if len(found) != 1:
                raise DibsError(f"{'no' if not found else 'more than one'} such {'hold' if op == 'release' else 'job'}: {message['id']}")
            if op == "front":
                found[0]["front"] = now
            elif op == "urgent":
                if found[0]["status"] != "waiting":
                    raise DibsError(f"{found[0]['id'][:4]} is not waiting any more")
                found[0]["urgent"] = {"why": message["why"][:100], "at": now} if message["why"] else ""
            elif found[0]["status"] == "held":
                leave(store, state, found[0], "released", now)
            else:
                found[0]["end"], ended = True, found[0]
        elif op == "seen":
            state["seen"] = now
        elif op != "status":
            raise DibsError(f"unknown question {op!r}")
        turn = give_turns(store, state, settings, now)
        ask = due(state, [n for n in settings.machines if n not in state["off"]], now) if message.get("look") else []
        hosts = reachable(settings, state, ask, message.get("from", ""))
        left = {}
        if ended and ended["id"] not in jobs and ended["machine"] in settings.machines:  # nobody else ends its work there
            left = {"id": ended["id"], "ssh": ssh_name(settings, state, ended["machine"], message.get("from", ""))}
        return {"ev": "status", **snapshot(state, settings, turn, now), "probe": hosts, "left": left}


def snapshot(state: dict, settings: Settings, turn: object, now: float) -> dict:
    def public(j: dict) -> dict:
        keys = ("id", "project", "label", "kind", "status", "machine", "devices", "from", "cores", "until")
        out = {k: j.get(k) for k in keys}
        return out | {
            "secs": now - (j["started"] or j["since"]), "lost": "lost" in j, "front": bool(j.get("front")),
            "urgent": (j.get("urgent") or {}).get("why", ""), "spare": rank(j) == 3, "agent": j.get("agent", ""),
            "wait": j["deadline"] - j["since"] if j["status"] == "waiting" else None,
            "overdue": j["status"] == "running" and now - j["started"] > j["overdue"],
            "still": does_nothing(j), "why": turn.why.get(j["id"], ""),
            "counts": counts(j, settings, state["off"]) if j["status"] == "waiting" else {},
        }  # fmt: skip

    machines = []
    for name, m in settings.machines.items():
        seen = state["machines"].get(name, {})
        there = [j for j in state["jobs"].values() if j["machine"] == name and j["status"] == "running"]
        machines.append({
            "name": name, "off": name in state["off"], "up": seen.get("up"), "age": now - seen["at"] if seen.get("at") else None,
            "cores": m["cores"] or seen.get("cores"), "keep": m["keep"], "booked": sum(j["cores"] for j in there),
            "other": seen.get("other"), "stall": seen.get("stall"), "net": seen.get("net"), "took": seen.get("took"),
            "mem_free": seen.get("mem_free"), "mem_total": seen.get("mem_total"),
            "disk_free": seen.get("disk_free"),
            "disk_total": seen.get("disk_total"), "card": seen.get("card"), "kept": turn.kept.get(name),
        })  # fmt: skip
    # A job that ran and said no (a failing test) is an ordinary answer; 255 is ssh losing its machine.
    bad = [e for e in state["events"] if e["code"] not in (0, None) or e["what"].startswith(("connection lost", "killed"))]
    failures = [e | {"trouble": e["what"] != "failed" or e["code"] == 255} for e in bad]
    line = {i: n for n, i in enumerate(turn.line)}
    return {
        "version": __version__, "now": now, "machines": machines,
        "devices": [{"name": n, "labels": d["labels"], "off": n in state["off"]} for n, d in settings.devices.items()],
        "running": [public(j) for j in sorted(state["jobs"].values(), key=lambda j: j["started"] or 0) if j["status"] != "waiting"],
        "waiting": [public(j) for j in sorted((j for j in state["jobs"].values() if j["status"] == "waiting"),
                                              key=lambda j: line.get(j["id"], 999))],
        "failures": failures[-20:][::-1], "new_failures": sum(e["trouble"] and e["at"] > state["seen"] for e in failures),
    }  # fmt: skip


def main() -> int:
    signal.signal(signal.SIGPIPE, signal.SIG_IGN)
    connection = Connection(Store(state_dir()))
    connection.send(ev="hello", protocol=PROTOCOL, version=__version__)
    try:
        messages: list[dict] = []
        while not messages and not connection.closed and time.time() - connection.heard < SILENT:
            messages = connection.receive(5)
        if not messages:
            return 0
        # A client sends one message and waits, so nothing is lost by taking the first.
        first = messages[0]
        if first["op"] == "submit":
            connection.submit(first)
        elif first["op"] == "attach":
            connection.attach(first)
        else:
            connection.send(**answer(connection.store, first))
    except DibsError as err:
        connection.send(ev="error", text=str(err), code=err.code)
    except OSError as err:  # such as a full disk. Not an "error" for the client: that would end a job that can wait for better times
        print(f"{TROUBLE}{err}", file=sys.stderr)
        return 1
    return 0
