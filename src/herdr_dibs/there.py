"""`dibs there`: runs a script on the machine of the job, so that it goes on when the network fails; and `dibs fetch`.

A command under plain ssh dies with its connection, or writes into nothing. Here the script runs there on its own and writes
its output to files. This side only reads along, and when the connection breaks it reads on from the same byte later."""

from __future__ import annotations

import os
import queue
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from .client import PATIENCE, NoHome, connect, say
from .model import EXIT_UNREACHABLE, EXIT_UNWRITTEN, DibsError, clock
from .remote import clean_env, ssh_command

QUIET = 20.0  # seconds without a sign of life (one comes every 5) after which the connection counts as broken
START_FOR = min(60.0, PATIENCE)  # seconds to keep trying when nothing runs there yet: another machine may do
GIVE_UP = 600.0  # seconds to keep trying when the home is there, so that only this machine is away
AWAY = 12 * 3600.0  # seconds to keep trying when the home is away as well: then it is our own network
PASSED_ON = ("DIBS_JOB", "DIBS_MACHINE", "DIBS_CORES", "DIBS_LIMIT", "DIBS_DIR", "DIBS_DEVICE", "DIBS_DEVICE_ADDRESS")
NETWORK = {10, 12, 30, 35, 255}  # what rsync says when the connection fails

# $1: the folder of the job, $2: this run, $3: the size of the script, which arrives on stdin. Doing it twice starts it once.
START = r"""
trap '' HUP
cd "$HOME" && mkdir -p "$1/.there/$2" && cd "$1/.there/$2" || exit 1
cat > "in.$$"
[ "$(($(wc -c < "in.$$")))" = "$3" ] || { rm -f "in.$$"; exit 255; }
mkdir begun 2>/dev/null || { rm -f "in.$$"; exit 0; }
mv "in.$$" script; : > out; : > err
cat > run <<'X'
echo $$ > pid
at=$PWD; sh=sh; command -v bash > /dev/null && sh=bash
(cd ../.. && exec "$sh" "$at/script") > out 2> err < /dev/null
echo $? > code.new; mv code.new code
X
command -v setsid > /dev/null && away=setsid || away=
# Some systems, such as SteamOS, end everything that a connection started when it closes. There it runs beside the connection.
case "$(busctl get-property org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager KillUserProcesses 2>/dev/null)" in
  *true) away="systemd-run --user --scope --quiet $away" ;;
esac
nohup $away sh run < /dev/null > /dev/null 2>&1 &
for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do [ ! -s pid ] || break; sleep 0.2; done  # it is on its own now
exit 0
"""

# $3 and $4: how much of the output and of the errors has arrived. Sends pieces, each after a line with its size.
FOLLOW = r"""
cd "$HOME/$1/.there/$2" 2>/dev/null || { echo 'x gone'; exit 0; }
o=$3; e=$4; n=0
piece() {
  m=$(($(wc -c < "$2") - $3))
  [ "$m" -gt 0 ] || return 1
  [ "$m" -le 262144 ] || m=262144
  echo "$1 $m"; tail -c "+$(($3 + 1))" "$2" | head -c "$m"
}
while :; do
  over=
  if [ -e code ]; then over=$(cat code)
  elif [ -s pid ]; then kill -0 "$(cat pid)" 2>/dev/null || [ -e code ] || over=lost
  elif [ "$n" -gt 60 ]; then over=lost
  fi
  more=
  if piece o out "$o"; then o=$((o + m)); more=1; fi
  if piece e err "$e"; then e=$((e + m)); more=1; fi
  if [ -z "$more" ]; then
    [ -z "$over" ] || { echo "x $over"; exit 0; }
    n=$((n + 1)); [ $((n % 10)) != 0 ] || echo .
    sleep 0.5
  fi
done
"""

# The whole group of processes, in the order: asked, forced.
END = r"""
p=$(cat "$HOME/$1/.there/$2/pid" 2>/dev/null) || exit 0
kill -TERM "-$p" 2>/dev/null || kill -TERM "$p" 2>/dev/null
for _ in 1 2 3 4 5 6; do kill -0 "$p" 2>/dev/null || exit 0; sleep 0.5; done
kill -KILL "-$p" 2>/dev/null || kill -KILL "$p" 2>/dev/null
"""


def job_place() -> tuple[str, str]:
    """The ssh name and the folder of the job."""
    if not os.environ.get("DIBS_DIR"):
        raise DibsError("this works inside a job: dibs run --kind node -- ./script, and the script says dibs there '...'")
    return os.environ.get("DIBS_HOST", ""), os.environ["DIBS_DIR"]


def home_answers() -> bool:
    try:
        connect(queue.Queue(), patience=0).close()
        return True
    except NoHome:
        return False


class Patience:
    """How long to go on when the machine is away."""

    def __init__(self, seconds: float):
        self.seconds, self.since, self.pause = seconds, 0.0, 1.0

    def fine(self) -> None:
        if self.since:
            say(f"{machine()} is back after {clock(time.monotonic() - self.since)}")
        self.since, self.pause = 0.0, 1.0

    def failed(self, going_on: str, why: str = "") -> None:
        """Waits a moment. Raises DibsError when it has lasted too long."""
        now = time.monotonic()
        if not self.since:
            self.since = now
            say(f"{machine()} cannot be reached{f' ({why})' if why else ''}; {going_on}")
        away = now - self.since
        if away > AWAY or away > self.seconds and home_answers():
            raise DibsError(f"{machine()} could not be reached for {clock(away)}", EXIT_UNREACHABLE)
        time.sleep(self.pause)
        self.pause = min(self.pause * 1.5, 10.0)


def machine() -> str:
    return os.environ.get("DIBS_MACHINE") or "the machine"


def last_line(text: str) -> str:
    return text.strip().rsplit("\n", 1)[-1]


def remote(host: str, text: str, *args: str) -> list[str]:
    return ssh_command(host, shlex.join(["sh", "-c", text, "sh", *args]))


class There:
    def __init__(self, script: str):
        self.host, self.folder = job_place()
        self.id = os.urandom(4).hex()
        values = {k: os.environ[k] for k in PASSED_ON if os.environ.get(k)}
        self.script = ("".join(f"export {k}={shlex.quote(v)}\n" for k, v in values.items()) + script + "\n").encode()
        self.got = {"o": 0, "e": 0}
        self.unwritten = ""
        self.reader: subprocess.Popen | None = None

    def start(self) -> None:
        patience = Patience(START_FOR)
        while True:
            command = remote(self.host, START, self.folder, self.id, str(len(self.script)))
            try:
                r = subprocess.run(command, input=self.script, capture_output=True, env=clean_env(), timeout=45)
                code, error = r.returncode, r.stderr.decode(errors="replace").strip()
            except subprocess.TimeoutExpired:
                code, error = 255, ""
            if code == 0:
                patience.fine()
                return
            if code != 255:
                raise DibsError(f"it could not be started on {machine()}: {error or code}", EXIT_UNREACHABLE)
            patience.failed("nothing runs there yet, trying again", last_line(error))

    def follow(self) -> int:
        patience = Patience(GIVE_UP)
        while True:
            code = self.read(patience)
            if code == "gone":
                raise DibsError(f"the folder of this job on {machine()} was removed while it could not be reached", EXIT_UNREACHABLE)
            if code == "lost":
                say(f"it was ended on {machine()} from outside: out of memory, a restart, or by the person")
                return 137
            if code:
                if self.unwritten:
                    say(f"a part of the output is missing here ({self.unwritten}); the work on {machine()} ended with {code}")
                return int(code) or (EXIT_UNWRITTEN if self.unwritten else 0)
            patience.failed("the work there goes on, and its output follows when the network is back")

    def read(self, patience: Patience) -> str:
        """Passes on what arrives. Returns how it ended, or "" when the connection broke."""
        command = remote(self.host, FOLLOW, self.folder, self.id, str(self.got["o"]), str(self.got["e"]))
        self.reader = p = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                           env=clean_env(), start_new_session=True, bufsize=0)  # fmt: skip
        heard = [time.monotonic()]
        over = threading.Event()

        def watch() -> None:
            while not over.wait(1):
                if time.monotonic() - heard[0] > QUIET:
                    p.kill()
                    return

        threading.Thread(target=watch, daemon=True).start()
        try:
            line = b""
            while byte := p.stdout.read(1):
                heard[0] = time.monotonic()
                if byte != b"\n":
                    line += byte
                    continue
                patience.fine()
                word, _, rest = line.decode(errors="replace").partition(" ")
                line = b""
                if word == "x":
                    return rest
                left = int(rest) if word in self.got else 0
                while left and (piece := p.stdout.read(min(left, 65536))):
                    heard[0] = time.monotonic()
                    self.pass_on(1 if word == "o" else 2, piece)
                    self.got[word] += len(piece)
                    left -= len(piece)
                    heard[0] = time.monotonic()  # who reads our output may be slow; that is not the network
            return ""
        finally:
            over.set()
            p.kill()
            p.wait()
            p.stdout.close()

    def pass_on(self, to: int, piece: bytes) -> None:
        """The work there does not end because the disk here is full, but it is not called a success either."""
        while piece:
            try:
                piece = piece[os.write(to, piece):]
            except BlockingIOError:  # a pipe that another program made so, and that is full
                time.sleep(0.02)
            except BrokenPipeError:
                raise
            except OSError as err:
                self.unwritten = err.strerror or str(err)
                return

    def end(self) -> None:
        try:
            subprocess.run(remote(self.host, END, self.folder, self.id), stdin=subprocess.DEVNULL, capture_output=True,
                           env=clean_env(), timeout=15)  # fmt: skip
        except (OSError, subprocess.TimeoutExpired):
            pass


class Stopped(Exception):
    pass


def there(script: str) -> int:
    host, _ = job_place()
    if not host:  # this computer: no network in between
        shell = "bash" if shutil.which("bash") else "sh"
        code = subprocess.run([shell, "-c", script]).returncode
        return 128 - code if code < 0 else code

    def stop(number: int, _frame: object) -> None:
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)  # once is enough; ending it there takes a moment
        raise Stopped(number)

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        if signal.getsignal(sig) != signal.SIG_IGN:
            signal.signal(sig, stop)
    run = There(script)
    try:
        run.start()
        return run.follow()
    except (Stopped, BrokenPipeError) as err:  # nobody waits for it any more
        run.end()
        if isinstance(err, Stopped):
            return 128 + err.args[0]
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())  # or Python complains when it ends
        return 128 + signal.SIGPIPE


def patiently(command: list[str], seconds: float, going_on: str, **more: object) -> subprocess.CompletedProcess:
    """An rsync that goes on after a broken connection. The caller looks at other faults."""
    patience = Patience(seconds)
    while True:
        r = subprocess.run(command, capture_output=True, env={**clean_env(), "LC_ALL": "C"}, **more)
        if r.returncode not in NETWORK:
            patience.fine()
            return r
        patience.failed(going_on, r.stderr.decode(errors="replace").strip().split("\n")[0])


def fetch(source: str, to: str) -> str:
    """Brings results from the job's folder to this computer."""
    host, folder = job_place()
    source = source.rstrip("/")
    if not source or source.startswith("/") or ".." in source.split("/"):
        raise DibsError(f"{source or '/'}: a file or folder inside the job's own")
    target = Path(to or source)
    if not host:
        here = Path(source)
        if not here.exists():
            raise DibsError(f"{source} does not exist")
        if here.resolve() != target.resolve():
            shutil.copytree(here, target, dirs_exist_ok=True) if here.is_dir() else shutil.copy2(here, target)
        return f"{target} is ready"
    target.parent.mkdir(parents=True, exist_ok=True)
    options = ["-a", "-z", "--partial", "--timeout=30", "-e", shlex.join(ssh_command("")[:-1])]
    going_on = "the results wait there, trying again"
    # A folder comes as its contents; a slash behind a file is an error to rsync, so ask first what it is.
    r = patiently(["rsync", *options, f"{host}:{folder}/{source}/", f"{target}/"], GIVE_UP, going_on)
    if r.returncode in (20, 23):
        if target.is_dir() and not any(target.iterdir()):
            target.rmdir()
        r = patiently(["rsync", *options, f"{host}:{folder}/{source}", str(target)], GIVE_UP, going_on)
    if r.returncode:
        lines = r.stderr.decode(errors="replace").strip().splitlines()
        raise DibsError(f"{source} could not be fetched from {machine()}: {lines[0] if lines else f'rsync ended with {r.returncode}'}")
    return f"fetched {source} from {machine()} to {target}"
