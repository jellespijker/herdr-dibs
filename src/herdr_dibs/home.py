"""The home: keeps the line in one folder. A short-lived process per connection, no server (ADR 0001)."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import secrets
import select
import signal
import sys
import time
from collections.abc import Iterator
from pathlib import Path

from . import PROTOCOL, __version__
from .advice import advise
from .model import EXIT_FULL, EXIT_USAGE, GRACE, KINDS, DibsError, clock
from .schedule import AGAIN_AFTER, TRIES, candidates, impossible, requirements, running_part, schedule, wants_machine, work
from .settings import Settings, state_dir

KEEP_TIMES = 500  # kinds of work whose duration is remembered
PROBE_EVERY = 30.0
SILENT = 60.0  # a client that says nothing this long is gone
KEEP_EVENTS = 200
BACK_WITHIN = 600.0  # who comes back so soon after "no place in time" goes on with the time it has waited
KEEP_DAYS = 90  # of the history
WATCH_EVERY = 30.0  # seconds between two looks at what running jobs use
EMPTY: dict = {"jobs": {}, "machines": {}, "used": {}, "sticky": {}, "off": [], "events": [], "sweeps": [], "waited": [], "seen": 0.0}


class Store:
    """The state, changed only while the lock is held."""

    def __init__(self, folder: Path):
        self.folder = folder
        (folder / "alive").mkdir(parents=True, exist_ok=True, mode=0o700)
        folder.chmod(0o700)
        self.path = folder / "state.json"

    @contextlib.contextmanager
    def open(self) -> Iterator[dict]:
        with open(self.folder / "lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = self.read()
            before = json.dumps(state, sort_keys=True)
            yield state
            if json.dumps(state, sort_keys=True) != before:
                tmp = self.path.with_suffix(f".{os.getpid()}")
                tmp.write_text(json.dumps(state))
                os.replace(tmp, self.path)

    def read(self) -> dict:
        try:
            state = json.loads(self.path.read_text())
        except FileNotFoundError:
            state = {}
        except ValueError:
            os.replace(self.path, self.path.with_suffix(".broken"))
            state = {}
        return {**json.loads(json.dumps(EMPTY)), **state}

    # The history: one line for each job that ran, for `dibs advice`. Never the command, only the label.

    @property
    def past(self) -> Path:
        return self.folder / "history.jsonl"

    def remember(self, row: dict) -> None:
        """Only while the lock is held."""
        with open(self.past, "a") as f:
            f.write(json.dumps(row) + "\n")
        if self.past.stat().st_size > 8_000_000:
            tmp = self.past.with_suffix(".new")
            tmp.write_text("".join(json.dumps(r) + "\n" for r in self.history(KEEP_DAYS)[-20000:]))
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

    def stamp(self) -> int:
        try:
            return self.path.stat().st_mtime_ns
        except FileNotFoundError:
            return 0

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

    def is_alive(self, session: str) -> bool:
        try:
            with open(self.folder / "alive" / session) as f:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except FileNotFoundError:
            return False
        except BlockingIOError:
            return True
        return False


def event(state: dict, job: dict, what: str, now: float, code: int | None = None) -> None:
    state["events"].append({
        "at": now, "what": what, "code": code, "secs": now - (job.get("started") or job["since"]),
        **{k: job[k] for k in ("id", "project", "label", "kind", "machine", "devices", "from")},
    })  # fmt: skip
    del state["events"][:-KEEP_EVENTS]


def same_job(job: dict) -> str:
    return f"{work(job)}\t{job.get('checkout', '')}" if work(job) else ""


def waited_before(state: dict, job: dict, now: float) -> float:
    """Many scripts try again after "no place in time". Without this they would start at the end of the line each time,
    and in a line longer than their wait never get a turn. Counts once, and not the time between."""
    state["waited"] = [w for w in state["waited"] if now - w["at"] <= BACK_WITHIN]
    mine = [w for w in state["waited"] if same_job(job) and w["job"] == same_job(job)]
    if not mine:
        return 0.0
    longest = max(mine, key=lambda w: w["secs"])
    state["waited"].remove(longest)
    return longest["secs"]


def leave(store: Store, state: dict, job: dict, what: str, now: float, code: int | None = None) -> None:
    event(state, job, what, now, code)
    if job["status"] == "running" and job["machine"]:
        if not store.past.exists():
            for e in state["events"][:-1]:
                if e["machine"]:
                    store.remember(e)
        used = job.get("used")
        store.remember(state["events"][-1] | {
            "waited": round(job["started"] - job["since"], 1), "pinned": len(job.get("on", [])) == 1, "cores": job["cores"],
            "prep": job.get("prep", 0), "urgent": bool(job.get("urgent")), "agent": job.get("agent", ""),
            "used": {"cores": round(used["cpu"] / used["secs"], 2), "mem": used["mem"]} if used else None,
        })  # fmt: skip
        if what in ("ended", "failed") and work(job):
            times = store.times(state)
            times[work(job)] = [*times.pop(work(job), []), round(now - job["started"], 1)][-5:]  # the latest at the end
            for key in list(times)[:-KEEP_TIMES]:
                del times[key]
    del state["jobs"][job["id"]]
    if job.get("session"):
        (store.folder / "alive" / job["session"]).unlink(missing_ok=True)


def reap(store: Store, state: dict, now: float) -> None:
    """Lets go of jobs whose connection is gone, and of holds whose time is over."""
    for job in list(state["jobs"].values()):
        if job["status"] == "held":
            if now >= job["until"]:
                leave(store, state, job, "hold ended", now)
        elif store.is_alive(job["session"]):
            job.pop("lost", None)
        elif now - job.setdefault("lost", now) >= GRACE:
            if job["status"] == "running" and job["machine"]:
                state["sweeps"].append({"id": job["id"], "machine": job["machine"], "at": now})
            leave(store, state, job, "connection lost", now)
    state["sweeps"] = [s for s in state["sweeps"] if now - s["at"] < 86400]


def give_turns(store: Store, state: dict, settings: Settings, now: float) -> object:
    reap(store, state, now)
    present = {i: j for i, j in state["jobs"].items() if not (j["status"] == "waiting" and "lost" in j)}
    turn = schedule(settings, present, state["machines"], state["used"], state["sticky"], state["off"], now, store.times(state))
    for n, (job_id, machine, devices) in enumerate(turn.grants):
        job = state["jobs"][job_id]
        job |= running_part(job, machine, devices, settings, state["machines"].get(machine), now)
        state["used"][job["project"]] = now + n / 1000
        if job.get("checkout") and machine and requirements(job, settings, machine)["sticky"]:
            state["sticky"][job["checkout"]] = machine
        if job.get("hold"):
            job |= {"status": "held", "until": now + job["hold"]}
    for name, job_id in turn.kept.items():
        state["jobs"][job_id]["kept"] = name
    return turn


def note_probe(state: dict, results: dict, settings: Settings, now: float) -> None:
    for name, seen in results.items():
        if name not in settings.machines:
            continue
        old = state["machines"].get(name, {})
        if seen is None:
            state["machines"][name] = {**old, "at": now, "up": False, "asked": 0}
            continue
        working = seen.pop("jobs", None)  # None: an older client, which does not look at jobs
        for job in state["jobs"].values() if working is not None else ():
            secs = now - (job["started"] or now)
            if job["status"] != "running" or job["machine"] != name or secs < 5:
                continue
            if job["id"] in working:
                cpu, mem = working[job["id"]]
                old_used = job.get("used", {"cpu": 0, "mem": 0})
                since = max(1.0, secs - job.get("prep", 0))
                job["used"] = {"cpu": max(cpu, old_used["cpu"]), "mem": max(mem, old_used["mem"]), "secs": since}
            elif "used" not in job:
                job["prep"] = round(secs, 1)  # nothing of it runs there yet: it copies its files
        ours = sum(j["cores"] for j in state["jobs"].values()
                   if j["status"] == "running" and j["machine"] == name and now - j["started"] > 5)  # fmt: skip
        state["machines"][name] = {**seen, "at": now, "up": True, "asked": 0, "other": round(max(0.0, seen["busy"] - ours), 1)}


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
    hosts = {n: ssh_name(settings, state, n, client) for n in names}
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
            self.good = Settings.load()
        except DibsError:
            if not self.good:
                raise
        return self.good

    # One job, from asking to done.

    def submit(self, message: dict) -> None:
        settings = self.settings()
        job = message["job"]
        now = time.time()
        names, here_too = job.pop("on"), job.pop("here_too", False)
        client = job["from"]
        with self.store.open() as state:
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
                "status": "waiting", "since": now, "machine": "", "devices": [], "session": secrets.token_hex(8),
                "project": settings.groups.get(job["project"], job["project"]), "started": None,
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
            wait = requirements(job, settings)["wait"]
            job["deadline"] = now + max(wait, 10.0)  # time to measure the machines at least once
            job["since"] = now - waited_before(state, job, now)
            alive = self.store.take_alive(job["session"])
            state["jobs"][job["id"]] = job
        words = {*settings.devices, *(x for d in settings.devices.values() for x in d["labels"])}
        self.send(ev="line", devices=sorted(words))
        self.stay(job["id"], job["session"], alive)

    def unknown_kind(self, job: dict, settings: Settings) -> bool:
        known = {**KINDS, **settings.kinds}
        if job["base"] in known:
            return False
        text = f"unknown kind {job['base']!r}; there are: {', '.join(sorted(known))}"
        self.send(ev="error", text=text, code=EXIT_USAGE)
        return True

    def attach(self, message: dict) -> None:
        session = secrets.token_hex(8)
        alive = self.store.take_alive(session)
        with self.store.open() as state:
            job = state["jobs"].get(message["id"])
            if not job:
                self.send(ev="gone")
                return
            (self.store.folder / "alive" / job["session"]).unlink(missing_ok=True)
            job["session"] = session
            job.pop("lost", None)
            told = job["started"]
        self.send(ev="line")
        self.stay(message["id"], session, alive, told)

    def stay(self, job_id: str, session: str, alive: object, told: float | None = None) -> None:
        """Until the job is done: give turns, pass on what concerns this job, listen.

        `told`: when the place began that the client knows of. A second place, after 75, begins at another time."""
        stamp, passed, spoken, began, settings = -1, 0.0, 0.0, time.time(), self.settings()
        while True:
            now = time.time()
            for message in self.receive(0 if stamp == -1 else 0.3):
                if self.heed(message, job_id, session):
                    return
                stamp = -1
            if self.closed or now - self.heard > SILENT:
                return  # the lock goes with this process; the place is kept for a while
            fresh = self.store.stamp()
            if fresh == stamp and now - passed < (10 if told else 1):
                continue
            passed = now
            with self.store.open() as state:
                turn = give_turns(self.store, state, settings, now)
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
                        if same_job(job):
                            state["waited"].append({"job": same_job(job), "secs": now - job["since"], "at": now})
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
                elif job["machine"] and now - job["started"] >= 8:  # soon a first time, so that short jobs are measured too
                    self.ask(state, settings, job, due(state, [job["machine"]], now, WATCH_EVERY if job.get("used") else 5))
            stamp = self.store.stamp()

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
        self.send(
            ev="place", machine=name, ssh=ssh_name(settings, state, name, job["from"]) if name else "",
            cores=job["cores"], sweeps=sweeps, devices=job["devices"], until=job.get("until"),
            gently=bool(name and settings.machines[name]["by_request"]),
            addresses=[settings.devices[d]["address"] for d in job["devices"]],
        )  # fmt: skip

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
        return text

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
                for what in ("used", "prep"):  # what it did there says nothing about the next machine
                    job.pop(what, None)
                job["deadline"] = max(job["deadline"], now + 2 * AGAIN_AFTER)
                if all(tried.get(n, [0])[0] >= TRIES for n in candidates(job, settings, state["off"])):
                    self.send(ev="full", text="none of the machines could be reached", code=EXIT_FULL)
                    leave(self.store, state, job, "no machine could be reached", now, EXIT_FULL)
                    return True
            elif op == "done":
                code = message["code"]
                leave(self.store, state, job, message.get("what") or ("ended" if code == 0 else "failed"), now, code)
                give_turns(self.store, state, settings, now)
                return True
        return False


# One question, one answer.


def answer(store: Store, message: dict) -> dict:
    op, now, settings = message["op"], time.time(), Settings.load()
    if op == "advice":
        return {"ev": "advice", **advise(store.history(message["days"]), message["days"])}
    with store.open() as state:
        jobs = state["jobs"]
        if op == "finish":
            job = jobs.get(message["id"])
            if job:
                leave(store, state, job, message["what"], now, message.get("code"))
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
                found[0]["end"] = True
        elif op == "seen":
            state["seen"] = now
        elif op != "status":
            raise DibsError(f"unknown question {op!r}")
        turn = give_turns(store, state, settings, now)
        ask = due(state, [n for n in settings.machines if n not in state["off"]], now) if message.get("look") else []
        hosts = reachable(settings, state, ask, message.get("from", ""))
        return {"ev": "status", **snapshot(state, settings, turn, now), "probe": hosts}


def snapshot(state: dict, settings: Settings, turn: object, now: float) -> dict:
    def public(j: dict) -> dict:
        keys = ("id", "project", "label", "kind", "status", "machine", "devices", "from", "cores", "until")
        out = {k: j.get(k) for k in keys}
        return out | {
            "secs": now - (j["started"] or j["since"]), "lost": "lost" in j, "front": bool(j.get("front")),
            "urgent": (j.get("urgent") or {}).get("why", ""), "agent": j.get("agent", ""),
            "wait": j["deadline"] - j["since"] if j["status"] == "waiting" else None,
            "overdue": j["status"] == "running" and now - j["started"] > j["overdue"], "why": turn.why.get(j["id"], ""),
        }  # fmt: skip

    machines = []
    for name, m in settings.machines.items():
        seen = state["machines"].get(name, {})
        there = [j for j in state["jobs"].values() if j["machine"] == name and j["status"] == "running"]
        machines.append({
            "name": name, "off": name in state["off"], "up": seen.get("up"), "age": now - seen["at"] if seen.get("at") else None,
            "cores": m["cores"] or seen.get("cores"), "keep": m["keep"], "booked": sum(j["cores"] for j in there),
            "other": seen.get("other"), "mem_free": seen.get("mem_free"), "mem_total": seen.get("mem_total"),
            "disk_free": seen.get("disk_free"),
            "disk_total": seen.get("disk_total"), "card": seen.get("card"), "kept": turn.kept.get(name),
        })  # fmt: skip
    # A job that ran and said no (a failing test) is an ordinary answer; 255 is ssh losing its machine.
    bad = [e for e in state["events"] if e["code"] not in (0, None) or e["what"] in ("connection lost", "killed")]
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
    return 0
