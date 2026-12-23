"""The side of whoever asks: hold a connection to the home, run the job, clean up after it."""

from __future__ import annotations

import json
import os
import queue
import random
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import PROTOCOL
from .model import EXIT_NO_HOME, EXIT_UNREACHABLE, GRACE, DibsError
from .remote import JOB_DIR, PROBE, clean_env, parse_probe, probe, script, ssh_command, sweep, tidy
from .settings import home_name, remember_devices

HOME_PROGRAM = "~/.local/share/herdr-dibs/dibs.pyz"
OFFLINE = "offline"


REFUSED = re.compile("reset by|closed by|kex_exchange|Permission denied|Broken pipe")


class NoHome(Exception):
    pass


def say(text: str) -> None:
    print(f"dibs: {text}", file=sys.stderr, flush=True)


def own_program() -> list[str]:
    return [sys.executable, os.path.realpath(sys.argv[0])]


class Home:
    """One connection to the home. Events arrive in `inbox` as ("home", event), ("lost", self) at the end."""

    def __init__(self, inbox: queue.Queue | None = None):
        self.inbox = inbox if inbox is not None else queue.Queue()
        host = home_name()
        command = ssh_command(host, f"exec python3 {HOME_PROGRAM} _home") if host else [*own_program(), "_home"]
        try:
            self.process = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env=clean_env(), start_new_session=True, bufsize=0,
            )  # fmt: skip
        except OSError as err:
            raise NoHome(str(err)) from err
        self.lock = threading.Lock()
        hello: queue.Queue = queue.Queue()
        threading.Thread(target=self._read, args=(hello,), daemon=True).start()
        try:
            first = hello.get(timeout=12)
        except queue.Empty:
            first = None
        if not first:
            self.process.kill()
            error = (self.process.stderr.read() or b"").decode(errors="replace").strip().splitlines()
            raise NoHome(error[-1] if error else "it does not answer")
        if first.get("protocol") != PROTOCOL:
            self.close()
            raise NoHome("it has another version of dibs; run: dibs install-home")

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


def connect(inbox: queue.Queue | None = None, patience: float = 30.0) -> Home:
    """A home that is there but refuses us gets another try: sshd shuts a computer out for a while after a failed login,
    and drops connections when many start at once. A home that is really away is not waited for."""
    until, pause, told = time.monotonic() + patience, 1.0, False
    while True:
        try:
            return Home(inbox)
        except NoHome as err:
            pause = min(pause * 2, 8.0) * random.uniform(0.7, 1.3)  # many of us may be waiting; do not come back together
            if not REFUSED.search(str(err)) or time.monotonic() + pause > until:
                raise
            if not told and patience > 10:
                say(f"the home refuses the connection for now ({err}); trying again for {patience:.0f} s")
            told = True
            time.sleep(pause)


def ask(**message: object) -> dict:
    """One question to the home. Raises NoHome or DibsError."""
    home = connect(patience=10)
    try:
        home.send(**{"from": socket.gethostname()}, **message)
        kind, event = home.inbox.get(timeout=20)
        if kind != "home":
            raise NoHome("it stopped answering")
        if event["ev"] == "error":
            raise DibsError(event["text"], event["code"])
        return event
    except queue.Empty as err:
        raise NoHome("it does not answer") from err
    finally:
        home.close()


def status(look: bool) -> dict:
    """What runs and waits. `look` also measures machines whose figures are old."""
    state = ask(op="status", look=look)
    if state["probe"]:
        state = ask(op="probed", results=probe(state["probe"]))
    return state


def gently(command: list[str]) -> list[str]:
    """The same command, but the programs of the person at this computer always go first.

    Where systemd puts each program in a group of its own, "nice" hardly counts between groups; an idle group does."""
    if not shutil.which(command[0]):
        return command  # it fails in the usual way
    group = ["systemd-run", "--user", "--scope", "--quiet", "--expand-environment=no", "--property=CPUWeight=idle", "--"]
    try:
        if subprocess.run([*group, "true"], capture_output=True, stdin=subprocess.DEVNULL, timeout=5).returncode == 0:
            return [*group, *command]
    except (OSError, subprocess.TimeoutExpired):
        pass
    return ["nice", "-n", "19", *command]


class Run:
    """`dibs run`: wait for a place, run the command, give the place back."""

    def __init__(self, job: dict, command: list[str], full_code: int | None, offline_ok: bool, needs_device: bool, pinned: bool):
        self.job = {"id": secrets.token_hex(6), "from": socket.gethostname(), **job}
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

    # Without a home.

    def offline(self, why: object) -> int:
        if not self.offline_ok:
            say(f"the home cannot be reached ({why}), and this job needs a device that someone else may be using. "
                "Not started; --even-if-offline starts it anyway")  # fmt: skip
            return EXIT_NO_HOME
        say(f"the home cannot be reached ({why}); running without a place")
        self.start({"DIBS_JOB": OFFLINE})
        while True:
            kind, value = self.inbox.get()
            if kind == "exit":
                return value
            if kind == "signal":
                self.child.send_signal(value)

    # The job itself.

    def start(self, env: dict[str, str]) -> None:
        try:
            command = gently(self.command) if self.place.get("gently") and not self.place["ssh"] else self.command
            self.child = subprocess.Popen(command, env={**os.environ, **env})
        except OSError as err:
            say(f"{self.command[0]}: {err.strerror}")
            self.inbox.put(("exit", 127 if isinstance(err, FileNotFoundError) else 126))
            return
        child = self.child

        def wait() -> None:
            code = child.wait()
            self.inbox.put(("exit", 128 - code if code < 0 else code))

        threading.Thread(target=wait, daemon=True).start()

    def set_guard(self) -> None:
        """A tiny shell that outlives us: if we are killed, it ends what is left of the job, here and there."""
        ends = '[ "$(head -c 2)" = ok ] || exec "$@"'
        self.guard = subprocess.Popen(
            ["sh", "-c", ends, "dibs-guard", *own_program(), "_guard", self.job["id"], self.place["ssh"]],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=clean_env(), start_new_session=True, bufsize=0,
        )  # fmt: skip

    def dismiss_guard(self) -> None:
        if self.guard:
            try:
                self.guard.stdin.write(b"ok")
                self.guard.stdin.close()
            except OSError:
                pass
            self.guard.wait()
            self.guard = None

    def begin(self, place: dict) -> None:
        self.place = place
        for old in place["sweeps"]:
            sweep(place["ssh"], old)
        if self.spoke:
            say(f"starts on {' and '.join(x for x in [place['machine'], *place['devices']] if x)}")
        self.set_guard()
        self.start({
            "DIBS_JOB": self.job["id"], "DIBS_MACHINE": place["machine"], "DIBS_HOST": place["ssh"],
            "DIBS_CORES": str(place["cores"]), "DIBS_DEVICE": " ".join(place["devices"]),
            "DIBS_DEVICE_ADDRESS": " ".join(place["addresses"]), "DIBS_DIR": f"{JOB_DIR}/{self.job['id']}",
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
            result = parse_probe(script(host, PROBE))
            self.inbox.put(("probed", {name: result}))

        for name, host in machines.items():
            threading.Thread(target=one, args=(name, host), daemon=True).start()

    # The whole story.

    def run(self) -> int:
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            if signal.getsignal(sig) != signal.SIG_IGN:  # nohup and background shells ignore some on purpose
                signal.signal(sig, lambda number, _frame: self.inbox.put(("signal", number)))
        try:
            self.home = connect(self.inbox)
        except NoHome as err:
            return self.offline(err)
        self.home.send(op="submit", job=self.job)
        lost_at = 0.0
        pinged = time.time()
        while True:
            try:
                kind, value = self.inbox.get(timeout=5)
            except queue.Empty:
                kind, value = "", None
            if time.time() - pinged > 15 and self.home:
                pinged = time.time()
                self.home.send(op="ping")
            if kind == "lost" and value is self.home:
                self.home = None
                lost_at = time.time()
                threading.Thread(target=self.reattach, args=(lost_at + GRACE,), daemon=True).start()
            elif kind == "back":
                self.home, lost_at = value, 0.0
                if not value:
                    if not self.child:
                        return self.offline("the connection was lost")
                    say("the home stayed away; the job goes on without a place")
            elif kind == "probed" and self.home:
                self.home.send(op="probed", results=value)
            elif kind == "signal":
                self.asked_to_stop = value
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
                return self.done(value, "")
            elif kind == "home":
                code = self.heed(value)
                if code is not None:
                    return code

    def reattach(self, until: float) -> None:
        while time.time() < until:
            try:
                home = Home(self.inbox)
            except NoHome:
                time.sleep(3)
                continue
            home.send(op="attach", id=self.job["id"])
            self.inbox.put(("back", home))
            return
        self.inbox.put(("back", None))

    def heed(self, event: dict) -> int | None:
        ev = event["ev"]
        if ev == "line":
            remember_devices(event.get("devices"))
        elif ev == "probe":
            self.measure(event["machines"])
        elif ev == "waiting":
            self.spoke = True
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
        elif ev == "alone":
            say(f"{event['text']}; running without a place")
            self.home.close()
            self.home = None
            os.execvpe(self.command[0], self.command, {**os.environ, "DIBS_JOB": OFFLINE})
        elif ev == "gone" and not self.child:
            return self.offline("it forgot this job")
        elif ev == "error":
            say(event["text"])
            return None if self.child else event["code"]  # a running job goes on; reattach follows
        elif ev == "full":
            say(event["text"])
            if self.gave_75:
                return EXIT_UNREACHABLE
            return event["code"] if self.full_code is None else self.full_code
        return None

    def done(self, code: int, what: str) -> int:
        if self.child and self.place:
            for host in {"", self.place["ssh"]}:
                tidy(host, self.job["id"])
        self.dismiss_guard()
        if self.home:
            self.home.send(op="done", code=code, what=what)
            self.home.close()
        if not self.home or self.home.process.poll() != 0:  # it may not have heard us; say it again over a new connection
            try:
                ask(op="finish", id=self.job["id"], what=what or ("ended" if code == 0 else "failed"), code=code)
            except (NoHome, DibsError):
                pass
        return code


def guard(job: str, host: str) -> int:
    """Runs only when `dibs run` was killed: ends the job here and on its machine, then frees the place."""
    sweep("", job)
    if host:
        sweep(host, job)
    for _ in range(3):
        try:
            ask(op="finish", id=job, what="killed", code=128 + signal.SIGKILL)
            break
        except (NoHome, DibsError):
            time.sleep(5)
    return 0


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


class Hold:
    """`dibs hold`: wait for a device, then leave; the home keeps it until its time is over."""

    def __init__(self, job: dict):
        self.job = {"id": secrets.token_hex(6), "from": socket.gethostname(), **job}

    def run(self) -> int:
        home = Home()
        home.send(op="submit", job=self.job)
        while True:
            try:
                kind, event = home.inbox.get(timeout=15)
            except queue.Empty:
                home.send(op="ping")
                continue
            if kind == "lost":
                raise NoHome("the connection was lost")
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
