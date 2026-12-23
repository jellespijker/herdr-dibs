"""Made-up machines: `DIBS_SSH` points to a script that answers measurements from a file and runs all else here."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DIBS = [sys.executable, str(ROOT / "bin" / "dibs")]

FAKE_SSH = """#!/bin/sh
if [ "$1" = -l ]; then host=$2@$3; shift 3; cd || exit 255; else host=$1; shift; fi  # rsync says: ssh -l me big
[ -e "{tmp}/down-$host" ] && exit 255
if [ -e "{tmp}/refuse-$host" ]; then rm "{tmp}/refuse-$host"; echo "Connection reset by 192.0.2.1 port 22" >&2; exit 255; fi
case "$*" in
  *_home*) exec {python} {dibs} _home ;;
esac
case "$*" in "sh -s"*) ;; *) exec sh -c "$*" ;; esac
text=$(cat)
case "$text" in
  *nvidia-smi*) echo "$host" >> "{tmp}/probes"; cat "{tmp}/probe-$host" ;;
  *) printf '%s' "$text" | "$@" ;;
esac
"""

SETTINGS = """
[machines.big]
ssh = "me@big"
cores = 16
labels = ["nvidia"]
max = { browser = 2 }

[machines.small]
ssh = "me@small"
cores = 4
jobs = 1
never = ["build"]

[devices.printer-one]
labels = ["printer"]
address = "192.0.2.7"

[projects]
grouped = ["part-one", "part-two"]
"""


def probe_text(host: str, cores: int, busy: float = 0, mem: int = 64, free: int = 60, card: tuple[int, int] | None = None) -> str:
    total = 1000 * cores
    lines = [
        f"hostname {host}", f"cores {cores}", f"cpu 0 0 {int(total - busy * 1000)} {total}",
        f"mem_total {mem * 1048576}", f"mem_free {free * 1048576}", f"disk_free {100 * 1048576}",
    ]  # fmt: skip
    if card:
        lines.append(f"card {card[0]} {card[1]} 8192")
    return "\n".join(lines) + "\n"


class Farm:
    def __init__(self, tmp: Path):
        self.tmp = tmp
        (tmp / "config").mkdir()
        self.settings(SETTINGS)
        ssh = tmp / "ssh"
        ssh.write_text(FAKE_SSH.format(tmp=tmp, python=sys.executable, dibs=ROOT / "bin" / "dibs"))
        ssh.chmod(0o755)
        self.machine("big", 16, card=(5, 6000))
        self.machine("small", 4)
        drop = {"DIBS_JOB", "DIBS_HOME", "DIBS_PROJECT"}
        self.env = {k: v for k, v in os.environ.items() if k not in drop} | {
            "DIBS_SSH": str(ssh), "DIBS_STATE": str(tmp / "state"), "DIBS_CONFIG": str(tmp / "config"),
            "DIBS_AGAIN_AFTER": "0.5", "DIBS_PATIENCE": "0.5",
        }  # fmt: skip
        self.started: list[subprocess.Popen] = []

    def settings(self, text: str) -> None:
        (self.tmp / "config" / "settings.toml").write_text(text)

    def machine(self, name: str, cores: int, **more: object) -> None:
        (self.tmp / f"probe-me@{name}").write_text(probe_text(name, cores, **more))

    def start(self, *args: str, env: dict | None = None, cwd: Path | None = None) -> subprocess.Popen:
        p = subprocess.Popen([*DIBS, *args], env=self.env | (env or {}), cwd=cwd or self.tmp, text=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)  # fmt: skip
        self.started.append(p)
        return p

    def dibs(self, *args: str, **more: object) -> subprocess.CompletedProcess:
        p = self.start(*args, **more)
        out, err = p.communicate(timeout=25)
        return subprocess.CompletedProcess(args, p.returncode, out, err)

    def status(self) -> dict:
        r = self.dibs("status", "--json", "--no-look")
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout)

    def until(self, test: object, seconds: float = 15) -> dict:
        end = time.time() + seconds
        while time.time() < end:
            state = self.status()
            if test(state):
                return state
            time.sleep(0.1)
        raise AssertionError(f"did not happen: {json.dumps(state, indent=1)}")


@pytest.fixture
def farm(tmp_path: Path):
    farm = Farm(tmp_path)
    yield farm
    for p in farm.started:
        if p.poll() is None:
            p.terminate()
            p.wait(15)
