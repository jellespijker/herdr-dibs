"""The side of whoever asks: hold a connection to the home, run the job, clean up after it."""

from __future__ import annotations

import fcntl
import json
import math
import os
import queue
import random
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import PROTOCOL, TROUBLE
from .advice import AGAIN, CUT_OFF, ROOM
from .model import EXIT_FULL, EXIT_NO_HOME, EXIT_UNREACHABLE, GRACE, DibsError, clock
from .remote import JOB_DIR, aside, clean_env, measure, patiently, probe, ssh_command, sweep, tidy
from .settings import home_name, remember_devices, state_dir

HOME_PROGRAM = "~/.local/share/herdr-dibs/dibs.pyz"
OFFLINE = "offline"
PATIENCE = float(os.environ.get("DIBS_PATIENCE", 120))  # seconds a new job waits for a home that was there a moment ago
SEEN_LATELY = 900.0
OFFLINE_JOBS = 2  # so many at once from this computer without a place
UNREACHED = 255  # what ssh says when it loses its machine
SHORT = 900.0  # seconds; a longer limit around `dibs` is for a whole row of tests, and nothing to complain about
INSIDE = 'timeout "${DIBS_LIMIT:-1500}"'


REFUSED = re.compile("reset by|closed by|kex_exchange|Permission denied|Broken pipe")


class NoHome(Exception):
    pass


def say(text: str) -> None:
    """Never stops a job: when a log file cannot grow because the disk is full, the message is lost and the job goes on."""
    line = f"dibs: {text}\n"
    if sys.stderr is not sys.__stderr__:  # the panel keeps what is said off the screen
        sys.stderr.write(line)
        return
    try:
        os.write(2, line.encode(errors="replace"))  # Python itself would complain about the same text again when it ends
    except OSError:
        pass


def own_program() -> list[str]:
    return [sys.executable, os.path.realpath(sys.argv[0])]


def limit_of(words: list[str]) -> float:
    """The seconds that a `timeout` command gives, or 0."""
    rest = iter(words)
    for word in rest:
        if word in ("-k", "-s", "--kill-after", "--signal"):
            next(rest, None)
        elif not word.startswith("-"):
            found = re.fullmatch(r"(\d+(?:\.\d+)?)([smhd]?)", word)
            return float(found[1]) * {"m": 60, "h": 3600, "d": 86400}.get(found[2], 1) if found else 0.0
    return 0.0


def limit_around(pid: int) -> tuple[float, float]:
    """A `timeout` that stands before `dibs run`, or before the script it is in: its seconds, and when it ends us. (0, 0): none
    found; only Linux tells."""
    try:
        for _ in range(8):
            words = Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace").split("\0")
            stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
            if os.path.basename(words[0]) == "timeout" and (limit := limit_of(words[1:])):
                ran = float(Path("/proc/uptime").read_text().split()[0]) - int(stat[19]) / os.sysconf("SC_CLK_TCK")
                return limit, time.time() + limit - ran
            pid = int(stat[1])
            if pid <= 1:
                break
    except (OSError, ValueError, IndexError):
        pass
    return 0.0, 0.0


def too_tight(command: list[str], usual: float) -> str:
    """What to say about a fixed limit in the command itself, by how long the same work takes at most."""
    limits = [limit_of(m[1].split()) for m in re.finditer(r"\btimeout\s+((?:-\S+\s+)*\d\S*)", " ".join(command))]
    most = max(limits, default=0.0)
    if not usual or not 0 < most < 2 * usual:
        return ""
    return f"the `timeout` of {clock(most)} in this job is tight: the same work took up to {clock(usual)}. {INSIDE} fits by itself"


class Home:
    """One connection to the home. Events arrive in `inbox` as ("home", event), ("lost", self) at the end."""

    def __init__(self, inbox: queue.Queue | None = None):
        self.inbox = inbox if inbox is not None else queue.Queue()
        host = home_name()
        command = ssh_command(host, f"exec python3 {HOME_PROGRAM} _home") if host else [*own_program(), "_home"]
        try:
            self.process = patiently(lambda: subprocess.Popen(  # a home that is away is something else: then jobs run without a place
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env=clean_env(), start_new_session=True, bufsize=0,
            ))  # fmt: skip
        except OSError as err:
            raise NoHome(str(err)) from err
        self.lock = threading.Lock()
        hello: queue.Queue = queue.Queue()
        try:
            aside(self._read, hello)
        except RuntimeError as err:
            self.process.kill()
            raise NoHome(str(err)) from err
        try:
            first = hello.get(timeout=25)  # a home that is very busy starts slowly; giving up and trying again makes it busier
        except queue.Empty:
            first = None
        if not first:
            self.process.kill()
            error = (self.process.stderr.read() or b"").decode(errors="replace").strip().splitlines()
            raise NoHome(error[-1] if error else "it does not answer")
        if first.get("protocol") != PROTOCOL:
            self.close()
            raise NoHome("it has another version of dibs; run: dibs install-home")
        note_contact()

    def _read(self, hello: queue.Queue) -> None:
        for n, line in enumerate(self.process.stdout):
            try:
                message = json.loads(line)
            except ValueError:
                break
            if n == 0:
                hello.put(message)
            else:
                self.inbox.put(("home", message))
        hello.put(None)
        self.inbox.put(("lost", self))

    def send(self, **message: object) -> None:
        with self.lock:
            try:
                self.process.stdin.write((json.dumps(message) + "\n").encode())
            except (BrokenPipeError, ValueError, OSError):
                pass

    def trouble(self) -> str:
        """After the connection was lost: what the home could not do, such as write to a full disk. "" when it did not say."""
        try:
            self.process.wait(1)
        except subprocess.TimeoutExpired:
            pass
        os.set_blocking(self.process.stderr.fileno(), False)  # something else may keep it open
        said = (self.process.stderr.read() or b"").decode(errors="replace").splitlines()
        return next((line.removeprefix(TROUBLE) for line in reversed(said) if line.startswith(TROUBLE)), "")

    def close(self) -> None:
        with self.lock:
            try:
                self.process.stdin.close()
            except OSError:
                pass
        try:
            self.process.wait(3)
        except subprocess.TimeoutExpired:
            self.process.kill()


def note_contact() -> None:
    try:
        state_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
        (state_dir() / "contact").touch()
    except OSError:
        pass


def seen_lately() -> bool:
    try:
        return time.time() - (state_dir() / "contact").stat().st_mtime < SEEN_LATELY
    except OSError:
        return False


def connect(inbox: queue.Queue | None = None, patience: float = 30.0, broken: float = 0.0) -> Home:
    """A home that is there but refuses us gets another try: sshd shuts a computer out for a while after a failed login,
    and drops connections when many start at once. A home that is really away is not waited for, unless it was there a
    moment ago: then the network has a fault, and `broken` seconds may go by."""
    began, pause, told = time.monotonic(), 1.0, False
    lately = broken and seen_lately()
    while True:
        try:
            return Home(inbox)
        except NoHome as err:
            pause = min(pause * 2, 8.0) * random.uniform(0.7, 1.3)  # many of us may be waiting; do not come back together
            refused = REFUSED.search(str(err))
            most = max(patience if refused else 0.0, broken if lately else 0.0)
            if time.monotonic() + pause > began + most:
                raise
            if not told and most > 10:
                say(f"the home {'refuses the connection' if refused else 'does not answer'} for now ({err}); trying again for {most:.0f} s")
            told = True
            time.sleep(pause)


def ask(**message: object) -> dict:
    """One question to the home. Raises NoHome or DibsError."""
    home = connect(patience=10)
    try:
        home.send(**{"from": socket.gethostname()}, **message)
        kind, event = home.inbox.get(timeout=20)
        if kind != "home":
            raise NoHome(home.trouble() or "it stopped answering")
        if event["ev"] == "error":
            raise DibsError(event["text"], event["code"])
        return event
    except queue.Empty as err:
        raise NoHome("it does not answer") from err
    finally:
        home.close()


def end(job: str) -> None:
    """Ends a job. Mostly its own `dibs` does the work; when that is gone, what still runs on the machine is ended from here."""
    left = ask(op="end", id=job).get("left")
    if left and not sweep(left["ssh"], left["id"]):
        say("its place is free, but its machine could not be reached; the next job there ends what is left of it")


def status(look: bool) -> dict:
    """What runs and waits. `look` also measures machines whose figures are old."""
    state = ask(op="status", look=look)
    if state["probe"]:
        state = ask(op="probed", results=probe(state["probe"]))
    return state


TOGETHER = "dibs.slice"  # all jobs on the person's own computer; a name with "-" would be a part of another group
MOST_TASKS = 1500  # processes and threads of one job on the person's own computer; a browser has about 300


def ceiling(asked: float) -> float:
    """The most memory in GB that one job may take on the person's own computer: half of it, or a quarter more than it asked for."""
    total = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 1024**3
    return round(max(total / 2, asked * 1.25), 1)


def together(cores: float) -> list[str]:
    """The group in which all jobs here share this many cores; none when that is the whole computer, or when it cannot be made."""
    if not 0 < cores < (os.cpu_count() or 1):
        return []
    share = ["systemctl", "--user", "set-property", "--runtime", TOGETHER, "CPUWeight=idle", f"CPUQuota={round(cores * 100)}%"]
    try:
        made = subprocess.run(share, capture_output=True, stdin=subprocess.DEVNULL, timeout=5).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        made = False
    return [f"--slice={TOGETHER}"] if made else []


def gently(command: list[str], most: float, cores: float = 0) -> tuple[list[str], float]:
    """The same command, but the programs of the person at this computer always go first. And the most memory it gets, 0 = no limit.

    Where systemd puts each program in a group of its own, "nice" hardly counts between groups; an idle group does.
    The limit is for a job that starts itself again without end: it must end alone, and not take the whole desktop along.
    `cores`: what all jobs here may use together, 0 = no limit. A job that asks for two can use every core otherwise."""
    if not shutil.which(command[0]):
        return command, 0  # it fails in the usual way
    group = ["systemd-run", "--user", "--scope", "--quiet", "--expand-environment=no", "--property=CPUWeight=idle"]
    limit = [f"--property=MemoryMax={int(most * 1024)}M", "--property=MemorySwapMax=0", "--property=OOMPolicy=kill",
             f"--property=TasksMax={MOST_TASKS}"]  # fmt: skip
    group += together(cores)
    for more, gets in ((limit, most), ([], 0)):  # an older systemd does not know all of these
        try:
            if subprocess.run([*group, *more, "--", "true"], capture_output=True, stdin=subprocess.DEVNULL, timeout=5).returncode == 0:
                return [*group, *more, "--", *command], gets
        except (OSError, subprocess.TimeoutExpired):
            break
    return ["nice", "-n", "19", *command], 0


class Run:
    """`dibs run`: wait for a place, run the command, give the place back."""

    def __init__(self, job: dict, command: list[str], full_code: int | None, offline_ok: bool, needs_device: bool, pinned: bool):
        self.job = {"id": os.urandom(6).hex(), "from": socket.gethostname(), **job}
        self.command, self.full_code, self.pinned = command, full_code, pinned
        self.offline_ok = offline_ok or not needs_device
        self.inbox: queue.Queue = queue.Queue()
        self.home: Home | None = None
        self.child: subprocess.Popen | None = None
        self.guard: subprocess.Popen | None = None
        self.place: dict = {}
        self.asked_to_stop = 0
        self.spoke = False
        self.gave_75 = False
        self.most = 0.0  # GB of memory this job may take; 0: no limit
        self.arrived = self.began = time.time()
        self.until = self.arrived + self.job.get("asked", {}).get("wait", 900.0)  # the home tells the real one
        self.over = self.entered = False
        self.trouble = ""
        self.around, self.ends = limit_around(os.getppid())
        if self.around:
            self.heed_limit()

    def heed_limit(self) -> None:
        """It counts the waiting too. Whoever is still in line just before it ends leaves by itself: then the waiting is not
        lost, and nobody takes it for a test that went wrong."""
        asked, left = self.job.setdefault("asked", {}), self.ends - self.arrived - 3
        if left < asked.get("wait", SHORT):
            asked["wait"] = max(10.0, left)
            self.until = self.arrived + asked["wait"]
        if self.around < SHORT:
            say(f"a `timeout` of {clock(self.around)} stands around `dibs`: it also counts the waiting, and ends a test half-way. "
                "Take it away and start this in the background; Claude Code also moves a long command there by itself, "
                "and does not end it. "
                f"A limit belongs inside the job: {INSIDE}")  # fmt: skip

    # Without a home.

    def offline(self, why: object) -> int | None:
        """The exit code of the job, or None when the home came back before it could start."""
        if not self.offline_ok:
            say(f"the home cannot be reached ({why}), and this job needs a device that someone else may be using. "
                "Not started; --even-if-offline starts it anyway")  # fmt: skip
            return EXIT_NO_HOME
        slot = self.offline_slot()
        if slot is None:
            return None if self.home else self.done(128 + self.asked_to_stop, "gave up") if self.asked_to_stop else self.no_place()
        say(f"the home cannot be reached ({why}); running without a place")
        self.start({"DIBS_JOB": OFFLINE})
        while True:
            kind, value = self.inbox.get()
            if kind == "exit":
                slot.close()
                return value
            if kind == "signal":
                self.child.send_signal(value)

    def offline_slot(self) -> object | None:
        """Nobody keeps the line now, so this computer starts only a few at once: all jobs of all agents together would
        bring the machines down. None: the home is back, or somebody stopped us, or the wait is over."""
        tried, told = time.time(), False
        while time.time() < self.until:
            for n in range(OFFLINE_JOBS):
                try:
                    state_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
                    lock = open(state_dir() / f"offline-{n}", "w")  # noqa: SIM115 - held until the job is done
                except OSError:
                    return open(os.devnull)  # noqa: SIM115 - nowhere to count: a fault of ours never stops the work
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return lock
                except BlockingIOError:
                    lock.close()
            if not told:
                told = True
                say(f"the home cannot be reached and {OFFLINE_JOBS} jobs without a place run from this computer; waiting for one of them")
            try:
                kind, value = self.inbox.get(timeout=random.uniform(0.5, 1.5))
                if kind == "signal":
                    self.asked_to_stop = value
                    return None
            except queue.Empty:
                pass
            if time.time() - tried > 20:
                try:
                    self.home = Home(self.inbox)
                    return None
                except NoHome:
                    tried = time.time()
        return None

    def no_place(self) -> int:
        why = f"do its work ({self.trouble})" if self.trouble else "be reached"
        say(f"no place after {clock(time.time() - self.arrived)}: the home could not {why}")
        return self.done(EXIT_FULL if self.full_code is None else self.full_code, "no place in time")

    # The job itself.

    def start(self, env: dict[str, str]) -> None:
        try:
            command = self.command
            if self.place.get("gently") and not self.place["ssh"]:
                cores, keep = self.place.get("share") or (0, 0)  # an older home does not tell
                command, self.most = gently(command, ceiling(self.place.get("mem", 0)), (cores or os.cpu_count() or 1) - keep)
            self.child = patiently(lambda: subprocess.Popen(command, env={**os.environ, **env}))
        except OSError as err:
            say(f"{self.command[0]}: {err.strerror}")
            self.inbox.put(("exit", 127 if isinstance(err, FileNotFoundError) else 126))
            return
        child = self.child

        def wait() -> None:
            code = child.wait()
            self.inbox.put(("exit", 128 - code if code < 0 else code))

        aside(wait)

    def set_guard(self) -> None:
        """A tiny shell that outlives us: if we are killed, it ends what is left of the job, here and there. The first shell
        leaves at once, so that the guard is no child of ours: who ends a whole tree of processes does not find it."""
        ends = 'exec 3<&0; { [ "$(head -c 2)" = ok ] || exec "$@"; } <&3 3<&- &'
        self.guard = patiently(lambda: subprocess.Popen(
            ["sh", "-c", ends, "dibs-guard", *own_program(), "_guard", self.job["id"], self.place["ssh"]],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=clean_env(), start_new_session=True, bufsize=0,
        ))  # fmt: skip
        self.guard.wait()

    def dismiss_guard(self) -> None:
        if self.guard:
            try:
                self.guard.stdin.write(b"ok")
                self.guard.stdin.close()
            except OSError:
                pass
            self.guard = None

    def begin(self, place: dict) -> None:
        self.place, self.began = place, time.time()
        for old in place["sweeps"]:
            sweep(place["ssh"], old)
        if self.spoke:
            say(f"starts on {' and '.join(x for x in [place['machine'], *place['devices']] if x)}")
        if place.get("tip"):
            say(place["tip"])
        if tight := too_tight(self.command, (place.get("limit") or [0, 0])[1]):
            say(tight)
        self.set_guard()
        self.start({
            "DIBS_JOB": self.job["id"], "DIBS_MACHINE": place["machine"], "DIBS_HOST": place["ssh"],
            "DIBS_CORES": str(place["cores"]), "DIBS_DEVICE": " ".join(place["devices"]),
            "DIBS_DEVICE_ADDRESS": " ".join(place["addresses"]), "DIBS_DIR": f"{JOB_DIR}/{self.job['id']}",
            "DIBS_LIMIT": str(math.ceil(limit)) if (limit := (place.get("limit") or [0])[0]) else "",
        })  # fmt: skip

    def stop(self) -> None:
        """Ends the job here and on its machine."""
        sweep("", self.job["id"])
        if self.child and self.child.poll() is None:
            self.child.kill()
        if self.place.get("ssh"):
            sweep(self.place["ssh"], self.job["id"])

    def measure(self, machines: dict[str, str]) -> None:
        def one(name: str, host: str) -> None:
            self.inbox.put(("probed", {name: measure(host)}))

        for name, host in machines.items():
            aside(one, name, host)

    # The whole story.

    def run(self) -> int:
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            if signal.getsignal(sig) != signal.SIG_IGN:  # nohup and background shells ignore some on purpose
                signal.signal(sig, lambda number, _frame: self.inbox.put(("signal", number)))
        try:
            self.home = connect(self.inbox, broken=PATIENCE)
        except NoHome as err:
            code = self.offline(err)
            if code is not None:
                return code
        self.home.send(op="submit", job=self.job)
        self.entered = True
        pinged = time.time()
        while True:
            try:
                kind, value = self.inbox.get(timeout=5)
            except queue.Empty:
                kind, value = "", None
            if time.time() - pinged > 15 and self.home:
                pinged = time.time()
                self.home.send(op="ping")
            if not self.home and not self.child and time.time() > self.until:
                return self.no_place()
            if kind == "lost" and value is self.home:
                self.home, trouble = None, value.trouble()
                if trouble and trouble != self.trouble:
                    say(f"the home cannot do its work ({trouble}); this job {'runs on' if self.child else 'keeps waiting'}")
                self.trouble = trouble  # "" when it is the network this time
                aside(self.reattach)
            elif kind == "back":
                self.home = value
            elif kind == "probed" and self.home:
                self.home.send(op="probed", results=value)
            elif kind == "signal":
                self.asked_to_stop = value
                if self.around and time.time() > self.ends - 2:
                    ran = time.time() - self.began if self.child else 0.0
                    say(f"the `timeout` of {clock(self.around)} around `dibs` ended this, after {clock(ran)} of work: it is no result")
                if not self.child:
                    return self.done(128 + value, "gave up")
                self.stop()
            elif kind == "exit":
                elsewhere = self.place.get("machine") and not self.pinned and self.home and not self.asked_to_stop
                if value == EXIT_UNREACHABLE and elsewhere:
                    self.dismiss_guard()
                    say(f"{self.place['machine']} could not be reached; trying another machine")
                    self.child, self.place, self.spoke = None, {}, True
                    self.home.send(op="again")
                    self.gave_75 = True
                    continue
                if self.asked_to_stop:
                    return self.done(128 + self.asked_to_stop, "killed")
                if value == 137 and self.most:
                    say(f"the job was killed. If nobody did that, it went over {self.most:.1f} GB of memory, the most for one job here")
                if value == CUT_OFF:
                    say(cut_off(time.time() - self.began, (self.place.get("limit") or [0, 0])[1]))
                elif value and value < 128 and self.place.get("failed", 0) + 1 == AGAIN:  # after that the tip at the start says it
                    say(f"this work has now failed {AGAIN} times in a row: find the cause in its output before you start it again")
                return self.done(value, "")
            elif kind == "home":
                code = self.heed(value)
                if code is not None:
                    return code

    def reattach(self) -> None:
        """As long as we are here. A job that waits never starts because of this: when the network fails, all jobs in line
        lose their connection at once, and together they would bring the machines down."""
        pause = 1.0
        while not self.over:
            time.sleep(random.uniform(0.2, 1.0) * pause)  # not all at the same moment
            pause = min(pause * 1.6, 15.0)
            try:
                home = Home(self.inbox)
            except NoHome:
                continue
            if self.over:
                home.close()
                return
            now = time.time()
            message = {"waited": max(0.0, (self.began if self.child else now) - self.arrived)}
            if self.child:
                message |= {"ran": now - self.began, "place": {k: self.place[k] for k in ("machine", "devices", "cores")}}
            home.send(op="attach", id=self.job["id"], job=self.job, **message)
            self.inbox.put(("back", home))
            return

    def heed(self, event: dict) -> int | None:
        ev = event["ev"]
        if ev == "line":
            if event.get("devices") is not None:
                remember_devices(event["devices"])
            self.until = time.time() + event.get("wait", self.until - time.time())
            if self.job.pop("unnamed", False):
                say(whose_turn(self.job["project"], event.get("project", self.job["project"])))
                self.job["project"] = event.get("project", self.job["project"])  # for when it must be sent again
        elif ev == "probe":
            self.measure(event["machines"])
        elif ev == "waiting":
            self.spoke = True
            say(event["text"])
        elif ev == "note":
            say(event["text"])
        elif ev == "place" and not self.child:
            self.begin(event)
        elif ev == "end" and self.child and not self.asked_to_stop:
            say("ended from the panel")
            self.asked_to_stop = signal.SIGTERM
            self.stop()
        elif ev == "end" and not self.child:
            say("taken out of the line from the panel")
            return self.done(128 + signal.SIGTERM, "killed")
        elif ev == "alone" and not self.child:
            say(f"{event['text']}; running without a place")
            self.home.close()
            self.home = None
            os.execvpe(self.command[0], self.command, {**os.environ, "DIBS_JOB": OFFLINE})
        elif ev == "error":
            if self.child:
                return None  # it goes on; reattach follows
            say(event["text"])
            return event["code"]
        elif ev == "full":
            say(event["text"])
            if self.around and time.time() > self.ends - 6:
                say("it stopped waiting because of the `timeout` around it; nothing ran. Start it again within 10 minutes with the "
                    "same --label, without that `timeout`, and it goes on with the time it has waited")  # fmt: skip
            if self.gave_75:
                return EXIT_UNREACHABLE
            return event["code"] if self.full_code is None else self.full_code
        return None

    def done(self, code: int, what: str) -> int:
        self.over = True
        left = False
        if self.child and self.place:
            tidy("", self.job["id"])
            if self.place["ssh"] and code in (UNREACHED, EXIT_UNREACHABLE):  # it may still run there, beside the next job
                left = not sweep(self.place["ssh"], self.job["id"])
            elif self.place["ssh"]:
                tidy(self.place["ssh"], self.job["id"])
        if self.home:
            self.home.send(op="done", code=code, what=what, left=left)
            self.home.close()
        if self.entered and (not self.home or self.home.process.poll() != 0):  # it may not have heard us: say it again
            news = {"id": self.job["id"], "what": what or ("ended" if code == 0 else "failed"), "code": code, "left": left}
            try:
                ask(op="finish", **news)
            except (NoHome, DibsError):  # the script goes on; somebody else keeps trying, and is no child of ours either
                subprocess.run(["sh", "-c", '"$@" &', "dibs-finish", *own_program(), "_finish", json.dumps(news)],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               env=clean_env(), start_new_session=True)  # fmt: skip
        self.dismiss_guard()  # only now: until the home knows it, we can still be killed
        return code


def cut_off(ran: float, usual: float) -> str:
    """For a job that a time limit of its own ended. Its agent sees only a number, and mostly runs it again the same way."""
    text = f"exit code 124 after {clock(ran)}: a time limit in the job itself ended it, so this is no result"
    if usual and ran >= ROOM * usual:
        return f"{text}. The same work takes {clock(usual)} at most, so it probably hung: read its last output before you run it again"
    more = 'timeout "${DIBS_LIMIT:-1500}" in your script gives it more time when you run it again'
    return f"{text}. Split it into parts with a --label each, or: {more}"


def finish(news: dict) -> int:
    """Tells the home that a job is over, for as long as it keeps the place."""
    until, pause = time.time() + GRACE, 2.0
    while time.time() < until:
        try:
            ask(op="finish", **news)
            return 0
        except (NoHome, DibsError):
            time.sleep(random.uniform(0.5, 1.0) * pause)
            pause = min(pause * 1.6, 20.0)
    return 1


def guard(job: str, host: str) -> int:
    """Runs only when `dibs run` was killed: ends the job here and on its machine, then frees the place."""
    sweep("", job)
    left = bool(host) and not sweep(host, job)
    return finish({"id": job, "what": "killed", "code": 128 + signal.SIGKILL, "left": left})


def inside(command: list[str], needs_device: bool) -> int:
    """`dibs run` within a job goes straight through."""
    if needs_device and not os.environ.get("DIBS_DEVICE") and os.environ["DIBS_JOB"] != OFFLINE:
        raise DibsError("this runs inside a job that did not ask for a device; ask for it in the outer dibs run")
    try:
        os.execvp(command[0], command)
    except OSError as err:
        say(f"{command[0]}: {err.strerror}")
        return 127


def folder_key(top: Path | None) -> str:
    return f"{socket.gethostname()}:{top}" if top else ""


def whose_turn(folder: str, project: str) -> str:
    if project != folder:
        return f"this job counts for {project}, like your other jobs, because its folder is not in git. Another project: --project NAME"
    return (f"this job counts as a project called {folder!r}, because its folder is not in git. Projects take turns, so "
            "say whose turn it is: --project NAME")  # fmt: skip


class Hold:
    """`dibs hold`: wait for a device, then leave; the home keeps it until its time is over."""

    def __init__(self, job: dict):
        self.job = {"id": os.urandom(6).hex(), "from": socket.gethostname(), **job}

    def run(self) -> int:
        home = connect(broken=PATIENCE)
        home.send(op="submit", job=self.job)
        while True:
            try:
                kind, event = home.inbox.get(timeout=15)
            except queue.Empty:
                home.send(op="ping")
                continue
            if kind == "lost":
                raise NoHome(home.trouble() or "the connection was lost")
            if event["ev"] == "waiting":
                say(event["text"])
            elif event["ev"] in ("full", "error"):
                say(event["text"])
                return event["code"]
            elif event["ev"] == "place":
                home.close()
                until = time.strftime("%a %H:%M", time.localtime(event["until"]))
                say(f"{' and '.join(event['devices'])} held until {until}; give it back with: dibs release {self.job['id']}")
                print(self.job["id"])
                return 0
