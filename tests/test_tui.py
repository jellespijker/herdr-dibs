"""The panel in a terminal: what is shown, what a key does, and the real command in a terminal of its own."""

from __future__ import annotations

import fcntl
import os
import pty
import re
import select
import struct
import subprocess
import termios
import time

import pytest

from conftest import DIBS
from herdr_dibs import tui


def job(id: str, status: str = "running", machine: str = "big", **more: object) -> dict:
    return {
        "id": id, "project": "game", "label": "rules", "kind": "node", "status": status, "machine": machine, "devices": [], "from": "desk",
        "cores": 1, "until": None, "secs": 65, "lost": False, "front": False, "urgent": "", "spare": False, "agent": "Tester",
        "wait": 600 if status == "waiting" else None, "overdue": False, "why": "big: full",
    } | more  # fmt: skip


def machine(name: str, **more: object) -> dict:
    return {"name": name, "off": False, "up": True, "age": 1, "cores": 16, "keep": 0, "booked": 1, "other": 0, "mem_free": 60,
            "disk_free": 100, "disk_total": 200, "card": None, "kept": ""} | more  # fmt: skip


def state(**more: object) -> dict:
    return {
        "machines": [machine("big"), machine("small", off=True)],
        "devices": [{"name": "printer", "off": False, "labels": []}],
        "running": [job("aaaa")], "waiting": [job("bbbb", "waiting", ""), job("cccc", "waiting", "")], "failures": [],
    } | more  # fmt: skip


@pytest.fixture
def panel():
    done = []
    p = tui.Panel(lambda op, **more: done.append((op, more)))
    p.done = done
    p.news(state())
    return p


def text(panel: tui.Panel, width: int = 100, height: int = 30) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", "\n".join(panel.screen(width, height)))


def test_it_shows_machines_jobs_and_the_line(panel):
    shown = text(panel)
    for words in ("big  1 of 16 cores given", "1:05  game  rules · node · by Tester", "small  out of use", "printer  free",
                  "Waiting: 2", "waited 1:05 of 10:00", "big: full", "Went wrong lately: nothing"):  # fmt: skip
        assert words in shown


def test_pause_and_resume(panel):
    panel.key("p")
    panel.key("down")  # the job on it
    panel.key("down")
    panel.key("p")
    assert panel.done == [("off", {"names": ["big"]}), ("on", {"names": ["small"]})]


def test_a_job_ends_only_after_a_second_press(panel):
    panel.chosen = ("job", "aaaa")
    panel.key("e")
    assert not panel.done and "Press e again to end game (rules)" in text(panel)
    panel.chosen = ("job", "bbbb")
    panel.key("e")  # another job: asks again
    assert not panel.done
    panel.key("e")
    assert panel.done == [("end", {"id": "bbbb"})]


def test_the_second_press_must_come_soon(panel, monkeypatch):
    panel.chosen = ("job", "aaaa")
    panel.key("e")
    later = time.monotonic() + tui.SURE_FOR + 1
    monkeypatch.setattr(tui.time, "monotonic", lambda: later)
    panel.key("e")
    assert not panel.done


def test_only_a_waiting_job_goes_to_the_front(panel):
    panel.chosen = ("job", "aaaa")
    panel.key("f")
    assert not panel.done and "Only a waiting job" in text(panel)
    panel.chosen = ("job", "cccc")
    panel.key("f")
    assert panel.done == [("front", {"id": "cccc"})]


def test_a_failed_look_keeps_what_was_known(panel):
    panel.news(None, "the home cannot be reached: gone")
    assert "cannot be reached" in text(panel) and "Waiting: 2" in text(panel)


def test_the_choice_stays_when_the_line_changes(panel):
    panel.chosen = ("job", "cccc")
    panel.news(state(waiting=[job("cccc", "waiting", "")]))
    assert panel.chosen == ("job", "cccc")
    panel.news(state(waiting=[]))
    assert panel.chosen == ("place", "big")


def test_a_small_window_scrolls_to_the_choice_and_every_line_fits(panel):
    for _ in range(20):
        panel.key("down")
    lines = text(panel, 40, 10).split("\n")
    assert len(lines) == 10 and all(len(line) <= 40 for line in lines)
    assert panel.chosen == ("job", "cccc") and any("game" in line for line in lines[2:-2])
    panel.key("home")
    assert "big" in text(panel, 40, 10).split("\n")[2]


def test_a_click_chooses_that_line(panel):
    panel.screen(100, 30)
    panel.click(4)
    assert panel.chosen == ("job", "aaaa")
    panel.click(29)
    assert panel.chosen == ("job", "aaaa")


def test_names_cannot_steer_the_terminal(panel):
    panel.news(state(running=[job("aaaa", label="\x1b]0;hello\x07\x1b[2J")]))
    assert not re.search(r"\x1b(?!\[[0-9;]*m)", "\n".join(panel.screen(200, 30)))


def test_wide_letters_do_not_break_the_line():
    assert tui.paint(tui.Row([("猫猫猫", "")]), 5) == "猫猫"


def test_keys_and_mouse():
    got = list(tui.events(b"\x1b[Aj\x1b[<0;10;7M\x1b[<0;10;7m\x1b[<65;1;1Mq\x1b[99~\x1b"))
    assert got == [("up", 0), ("down", 0), ("click", 7), ("wheel", 3), ("q", 0), ("esc", 0)]


def test_the_command_in_a_real_terminal(farm):
    ours, theirs = pty.openpty()
    fcntl.ioctl(theirs, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
    before = termios.tcgetattr(theirs)
    p = subprocess.Popen([*DIBS, "tui"], env=farm.env, stdin=theirs, stdout=theirs, stderr=theirs, start_new_session=True)
    farm.started.append(p)
    seen = b""

    def until(words: bytes) -> None:
        nonlocal seen
        end = time.time() + 15
        while words not in seen:
            assert time.time() < end, seen
            if select.select([ours], [], [], 0.5)[0]:
                seen += os.read(ours, 65536)

    until(b"0 of 16 cores given")
    os.write(ours, b"p")
    farm.until(lambda s: next(m for m in s["machines"] if m["name"] == "big")["off"])
    seen = b""
    until(b"out of use")
    os.write(ours, b"q")
    until(b"\x1b[?1049l")
    assert p.wait(10) == 0
    assert termios.tcgetattr(theirs) == before
    os.close(ours)
    os.close(theirs)


def test_without_a_terminal_it_says_what_to_use(farm):
    r = farm.dibs("tui")
    assert r.returncode != 0 and "dibs status" in r.stderr
