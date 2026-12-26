"""Work on another machine goes on when the network fails, and its output and exit code arrive afterwards."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

from conftest import DIBS, Farm
from test_jobs import alive, gone, pid_in

THERE = " ".join(DIBS) + " there"
FETCH = " ".join(DIBS) + " fetch"


@pytest.fixture
def small(farm: Farm):
    farm.env["HOME"] = str(farm.tmp / "there")  # the made-up machine has a home folder of its own
    (farm.tmp / "there").mkdir()
    return farm


def job(farm: Farm, script: str, **more: object) -> subprocess.Popen:
    return farm.start("run", "--on", "small", "--", "bash", "-c", script, **more)


def result(p: subprocess.Popen, seconds: float = 25) -> tuple[int, str, str]:
    out, err = p.communicate(timeout=seconds)
    return p.returncode, out, err


def wait_for(path: Path, seconds: float = 15) -> None:
    end = time.time() + seconds
    while not path.exists():
        assert time.time() < end, f"{path} did not appear"
        time.sleep(0.05)


def readers(p: subprocess.Popen) -> list[int]:
    """The connections of `dibs there`: below the job's script. Without -ww some systems cut each line off at 80 characters."""
    tree = subprocess.run(["ps", "-ww", "-eo", "pid=,ppid=,args="], capture_output=True, text=True).stdout.splitlines()
    rows = [(int(a), int(b), c) for a, b, c in (line.split(None, 2) for line in tree)]
    below, grew = {p.pid}, True
    while grew:
        new = {a for a, b, _ in rows if b in below} - below
        below, grew = below | new, bool(new)
    return [a for a, _, c in rows if a in below and "piece()" in c]


def cut(farm: Farm, p: subprocess.Popen) -> None:
    (farm.tmp / "down-me@small").touch()
    for pid in readers(p):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def test_output_errors_and_code_come_through(small: Farm):
    code, out, err = result(job(small, f"""{THERE} 'echo "$DIBS_MACHINE $PWD"; printf "no newline"; echo oops >&2; exit 7'"""))
    assert code == 7 and "oops\n" in err
    assert out.startswith("small " + str(small.tmp / "there")) and out.endswith("/jobs/" + out.split("/")[-1]) and "no newline" in out


def test_it_goes_on_while_the_network_is_away(small: Farm):
    log = small.tmp / "log"
    script = f"for n in $(seq 1 8); do echo line $n; echo $n >> {log}; sleep 0.5; done; exit 3"
    p = job(small, f"{THERE} '{script}'")
    wait_for(log)
    time.sleep(0.7)
    assert readers(p)  # or nothing is cut, and the rest proves nothing
    cut(small, p)
    time.sleep(5)
    assert log.read_text().split() == [str(n) for n in range(1, 9)]  # it did not wait for us
    assert p.poll() is None
    (small.tmp / "down-me@small").unlink()
    code, out, err = result(p)
    assert (code, out) == (3, "".join(f"line {n}\n" for n in range(1, 9)))  # each line once
    assert "goes on" in err and "is back after" in err


def test_large_output_arrives_whole_over_many_breaks(small: Farm):
    p = job(small, f"""{THERE} 'for n in $(seq 1 12); do seq $((n * 10000)) $((n * 10000 + 9999)); sleep 0.3; done' | md5sum""")
    for _ in range(3):
        time.sleep(1)
        cut(small, p)
        (small.tmp / "down-me@small").unlink(missing_ok=True)
    whole = "".join(f"{x}\n" for n in range(1, 13) for x in range(n * 10000, n * 10000 + 10000))
    expected = subprocess.run(["md5sum"], input=whole, capture_output=True, text=True).stdout
    assert result(p)[:2] == (0, expected)


def test_a_script_from_stdin_and_a_fetch_after_a_break(small: Farm):
    flag = small.tmp / "made"
    script = f"""{THERE} - <<'X'
mkdir -p out/deep; echo "it's here" > out/deep/a; echo one > single; touch {flag}
X
touch {small.tmp}/down-me@small; (sleep 2; rm {small.tmp}/down-me@small) &
{FETCH} out results && {FETCH} single && cat results/deep/a single"""
    code, out, err = result(job(small, script))
    assert (code, out) == (0, "it's here\none\n"), err
    assert "trying again" in err


def test_what_does_not_exist_is_not_fetched(small: Farm):
    code, _, err = result(job(small, f"{THERE} true; {FETCH} nothing"))
    assert code not in (0, 75) and "could not be fetched" in err and not (small.tmp / "nothing").exists()


def test_stopping_the_job_ends_the_work_there(small: Farm):
    pid = small.tmp / "pid"
    p = job(small, f"{THERE} 'echo $$ > {pid}; sleep 60'")
    work = pid_in(pid)
    assert alive(work)
    p.terminate()
    assert result(p)[0] == 143 and gone(work, 5)


def test_a_time_limit_around_it_ends_the_work_there(small: Farm):
    pid = small.tmp / "pid"
    code, _, _ = result(job(small, f"timeout 3 {THERE} 'echo $$ > {pid}; sleep 60'; echo; sleep 1; exit 4"))
    assert code == 4 and gone(pid_in(pid), 1)


def test_work_that_was_ended_from_outside_does_not_wait_for_ever(small: Farm):
    code, _, err = result(job(small, f"{THERE} 'kill -9 $PPID; kill -9 $$'"))
    assert code == 137 and "from outside" in err


def test_a_program_left_behind_does_not_hold_it_up(small: Farm):
    began = time.time()
    assert result(job(small, f"{THERE} 'sleep 20 & echo done'"))[:2] == (0, "done\n")
    assert time.time() - began < 12


def test_on_this_computer_it_just_runs(farm: Farm):
    r = farm.dibs("run", "--on", "small", "--", "bash", "-c", f"DIBS_HOST= {THERE} 'echo here; exit 5'")
    assert (r.returncode, r.stdout) == (5, "here\n")
    r = farm.dibs("there", "true")
    assert r.returncode == 64 and "inside a job" in r.stderr


def test_a_system_that_ends_what_a_connection_started(small: Farm):
    """SteamOS: only what the service manager started stays."""
    tools = small.tmp / "tools"
    tools.mkdir()
    (tools / "busctl").write_text("#!/bin/sh\necho 'b true'\n")
    skip = 'while [ "${1#-}" != "$1" ]; do shift; done; exec "$@"'
    (tools / "systemd-run").write_text(f'#!/bin/sh\necho "$@" > {small.tmp}/asked\n{skip}\n')
    for tool in tools.iterdir():
        tool.chmod(0o755)
    small.env["PATH"] = f"{tools}:{small.env['PATH']}"
    assert result(job(small, f"{THERE} 'echo stays; exit 6'"))[:2] == (6, "stays\n")
    assert (small.tmp / "asked").read_text().startswith("--user --scope")


def test_output_that_cannot_be_written_does_not_end_the_work_but_is_no_success(small: Farm):
    done = small.tmp / "done"
    p = job(small, f"{THERE} 'echo one; sleep 1; echo two; touch {done}' > /dev/full")
    code, _, err = result(p)
    assert code == 74 and done.exists() and "a part of the output is missing here (No space left on device)" in err
    assert result(job(small, f"{THERE} 'echo one; exit 3' > /dev/full"))[0] == 3
