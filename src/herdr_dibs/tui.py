"""The panel for a terminal: the same as the window in the Herdr app, with keys and the mouse."""

from __future__ import annotations

import contextlib
import io
import os
import re
import select
import shutil
import signal
import sys
import termios
import threading
import time
import tty
import unicodedata
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

from . import client
from .model import DibsError, clock
from .view import cores_text, machine_text

EVERY = 5.0
SURE_FOR = 5.0  # a second press on End counts only this long
BOLD, DIM, RED, GREEN, YELLOW, REVERSE = "1", "2", "31", "32", "33", "7"
KEYS = {
    b"\x1b[A": "up", b"\x1bOA": "up", b"k": "up", b"\x1b[B": "down", b"\x1bOB": "down", b"j": "down",
    b"\x1b[5~": "pageup", b"\x1b[6~": "pagedown", b"\x1b[H": "home", b"g": "home", b"\x1b[F": "end", b"G": "end",
}  # fmt: skip
SEQUENCE = re.compile(rb"\x1b\[<(\d+);(\d+);(\d+)([Mm])|\x1b(?:\[[0-9;?]*[A-Za-z~]|O[A-Z])|[^\x1b]|\x1b", re.DOTALL)
HELP = "↑↓ choose   p pause or resume   f to the front   e end   r look again   q close"


@dataclass
class Row:
    """One line on the screen: pieces of text with a colour. With `about` it can be chosen."""

    pieces: list[tuple[str, str]]
    about: tuple[str, str] | None = None  # ("place", name) or ("job", id)


def wide(ch: str) -> int:
    return 0 if unicodedata.combining(ch) else 2 if unicodedata.east_asian_width(ch) in "WF" else 1


def plain(text: str) -> str:
    """Labels and names come from other programs: they must not steer the terminal."""
    return "".join(ch if ch.isprintable() else " " for ch in text)


def paint(row: Row, width: int, chosen: bool = False) -> str:
    out, left = [], width
    for text, color in row.pieces:
        kept = ""
        for ch in plain(text):
            if left < wide(ch):
                left = 0
                break
            kept += ch
            left -= wide(ch)
        if not kept:
            continue
        codes = ";".join(c for c in (color, REVERSE if chosen else "") if c)
        out.append(f"\x1b[{codes}m{kept}\x1b[0m" if codes else kept)
        if not left:
            break
    return "".join(out) + (f"\x1b[{REVERSE}m{' ' * left}\x1b[0m" if chosen else "")


def job_row(j: dict, before: str = "   ") -> Row:
    words = " · ".join(w for w in (j["label"], j["kind"], f"by {j['agent']}" if j["agent"] else f"from {j['from']}") if w)
    took = f"waited {clock(j['secs'])} of {clock(j['wait'])}" if j["wait"] else clock(j["secs"])
    if j["until"]:
        took = f"held until {time.strftime('%H:%M', time.localtime(j['until']))}"
    marks = [(f"  urgent: {j['urgent']}", YELLOW)] if j["urgent"] else []
    marks += [(f"  {text}", color) for on, text, color in (
        (j["front"], "moved to the front", YELLOW), (j["lost"], "connection lost", RED), (j["overdue"], "overdue", RED),
        (j.get("still"), f"does nothing for {clock(j.get('still') or 0)}", RED),
        (j.get("spare") and j["status"] == "waiting", "only when nobody else waits", DIM)) if on]  # fmt: skip
    return Row([(before, DIM), (f"{took}  ", DIM), (j["project"], ""), (f"  {words}{cores_text(j)}", DIM), *marks], ("job", j["id"]))


def rows(state: dict) -> list[Row]:
    out = []
    for m in state["machines"]:
        color = DIM if m["off"] or m["up"] is None else RED if not m["up"] else YELLOW if m["booked"] else GREEN
        out.append(Row([("● ", color), (m["name"], BOLD), (f"  {machine_text(m)}", DIM)], ("place", m["name"])))
        out += [job_row(j) for j in state["running"] if j["machine"] == m["name"]]
    for d in state["devices"]:
        users = [j for j in state["running"] if d["name"] in j["devices"]]
        color, text = (DIM, "out of use") if d["off"] else (YELLOW, "in use") if users else (GREEN, "free")
        out.append(Row([("● ", color), (d["name"], BOLD), (f"  {text}", DIM)], ("place", d["name"])))
        out += [job_row(j) for j in users if not j["machine"]]
    out += [Row([]), Row([(f"Waiting: {len(state['waiting']) or 'nobody'}", BOLD)])]
    for n, j in enumerate(state["waiting"], 1):
        out += [job_row(j, f"{n:2} "), Row([(f"     {j['why']}", DIM)])]
    for title, trouble in (("Went wrong lately", True), ("Ended with an error of their own", False)):
        events = [e for e in state["failures"] if e.get("trouble", True) == trouble]
        if trouble or events:
            out += [Row([]), Row([(f"{title}: {len(events) or 'nothing'}", BOLD)])]
        for e in events:
            place = e["machine"] or ", ".join(e["devices"])
            words = " · ".join(w for w in (e["label"], e["kind"], place) if w)
            code = f", exit {e['code']}" if e["code"] is not None else ""
            at = time.strftime("%H:%M", time.localtime(e["at"]))
            out.append(Row([(f"   {at}  ", DIM), (e["project"], ""), (f"  {words}  ", DIM), (e["what"] + code, RED if trouble else DIM)]))
    return out


@dataclass
class Panel:
    """What is on the screen, and what a key does. Knows nothing of the terminal or the network."""

    act: Callable[..., None]
    state: dict | None = None
    error: str = ""
    note: str = ""
    chosen: tuple[str, str] | None = None
    top: int = 0
    sure: tuple[str, float] = ("", 0.0)
    height: int = 24
    shown: list[Row] = field(default_factory=list)

    def news(self, state: dict | None, error: str = "") -> None:
        """A failed look keeps the last known state on the screen, with the reason above it."""
        self.error = error
        if state is None:
            return
        self.state, self.shown = state, rows(state)
        places = [r.about for r in self.shown if r.about]
        if self.chosen not in places:
            self.chosen = places[0] if places else None

    def move(self, step: int) -> None:
        places = [r.about for r in self.shown if r.about]
        if places:
            at = places.index(self.chosen) if self.chosen in places else 0
            self.chosen = places[max(0, min(len(places) - 1, at + step))]
            self.follow()

    def follow(self) -> None:
        """Scrolls until the chosen row can be seen; the first and last one also show what stands beyond them."""
        at = next((n for n, r in enumerate(self.shown) if r.about == self.chosen), 0)
        abouts = [n for n, r in enumerate(self.shown) if r.about]
        if abouts and at == abouts[-1]:
            at = min(len(self.shown) - 1, at + self.room() // 2)
        self.top = max(at - self.room() + 1, min(self.top, at))

    def room(self) -> int:
        return max(1, self.height - 4)

    def scroll(self, step: int) -> None:
        self.top = max(0, min(len(self.shown) - self.room(), self.top + step))

    def click(self, line: int) -> None:
        at = self.top + line - 3
        if line >= 3 and line < 3 + self.room() and at < len(self.shown) and self.shown[at].about:
            self.chosen = self.shown[at].about

    def key(self, key: str) -> bool:
        """False when the panel must close."""
        self.note = ""
        if key in ("q", "esc", "ctrl+c"):
            return False
        moves = {"up": -1, "down": 1, "pageup": -self.room() // 2, "pagedown": self.room() // 2, "home": -(10**6), "end": 10**6}
        if key in moves:
            self.move(moves[key])
        elif key in ("p", "f", "e") and self.chosen and self.state:
            self.press(key, *self.chosen)
        return True

    def press(self, key: str, what: str, name: str) -> None:
        if what == "place":
            if key == "p":
                place = next(p for p in [*self.state["machines"], *self.state["devices"]] if p["name"] == name)
                self.act("on" if place["off"] else "off", names=[name])
            else:
                self.note = "Choose a job for that."
            return
        job = next(j for j in [*self.state["running"], *self.state["waiting"]] if j["id"] == name)
        if key == "f":
            if job["status"] == "waiting":
                self.act("front", id=name)
            else:
                self.note = "Only a waiting job can be moved to the front."
        elif key == "e":
            if self.sure[0] == name and time.monotonic() - self.sure[1] < SURE_FOR:
                self.sure = ("", 0.0)
                self.act("end", id=name)
            else:
                self.sure = (name, time.monotonic())
                self.note = f"Press e again to end {job['project']}{' (' + job['label'] + ')' if job['label'] else ''}."
        else:
            self.note = "Choose a machine or device for that."

    def screen(self, width: int, height: int) -> list[str]:
        self.height = height
        self.top = max(0, min(self.top, len(self.shown) - self.room()))
        if self.state:
            running = sum(j["status"] == "running" for j in self.state["running"])
            head = f"{running} running, {len(self.state['waiting']) or 'nobody'} waiting"
        else:
            head = "" if self.error else "Asking the home…"
        out = [Row([("Machines and devices  ", BOLD), (head, DIM)]), Row([(self.error, RED)])]
        body = self.shown[self.top : self.top + self.room()]
        out += body + [Row([])] * (self.room() - len(body))
        more = len(self.shown) - self.top - self.room()
        out += [Row([(f"{more} more lines below" if more > 0 else "", DIM)]), Row([(self.note or HELP, YELLOW if self.note else DIM)])]
        return [paint(r, width, r.about is not None and r.about == self.chosen) for r in out]


def events(data: bytes) -> Iterator[tuple[str, int]]:
    """Keys, and the mouse as ("click", line) or ("wheel", lines)."""
    for m in SEQUENCE.finditer(data):
        if m[1]:
            button = int(m[1])
            if button in (64, 65):
                yield "wheel", 3 if button == 65 else -3
            elif button == 0 and m[4] == b"M":
                yield "click", int(m[3])
        elif m[0] in KEYS:
            yield KEYS[m[0]], 0
        elif m[0] in (b"\x1b", b"\x03"):
            yield "esc" if m[0] == b"\x1b" else "ctrl+c", 0
        elif len(m[0]) == 1:
            yield m[0].decode("ascii", "ignore"), 0


@contextlib.contextmanager
def full_screen() -> Iterator[None]:
    old = termios.tcgetattr(0)
    os.write(1, b"\x1b[?1049h\x1b[?25l\x1b[?1000h\x1b[?1006h")
    try:
        tty.setraw(0)
        with contextlib.redirect_stderr(io.StringIO()):  # what the client says about its connection must not run through the lines
            yield
    finally:
        termios.tcsetattr(0, termios.TCSADRAIN, old)
        os.write(1, b"\x1b[?1006l\x1b[?1000l\x1b[?25h\x1b[?1049l")


def run() -> int:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise DibsError("the panel needs a terminal; for text use: dibs status")
    ring, bell = os.pipe()  # wakes the loop: there is news, or the window has another size
    os.set_blocking(bell, False)
    news: list[tuple[dict | None, str]] = []
    look = threading.Event()

    def wake(*_: object) -> None:
        with contextlib.suppress(OSError):
            os.write(bell, b".")

    def ask(**message: object) -> str:
        try:
            client.end(message["id"]) if message["op"] == "end" else client.ask(**message)
            return ""
        except (client.NoHome, DibsError) as err:
            return str(err)

    def act(op: str, **more: object) -> None:
        def work() -> None:
            if error := ask(op=op, **more):
                news.append((None, error))
                wake()
            look.set()

        threading.Thread(target=work, daemon=True).start()

    def watch() -> None:
        ask(op="seen")  # looking at the panel is what clears the red
        while True:
            look.clear()
            try:
                news.append((client.status(look=True), ""))
            except (client.NoHome, DibsError) as err:
                news.append((None, f"the home cannot be reached: {err}" if isinstance(err, client.NoHome) else str(err)))
            wake()
            look.wait(EVERY)

    panel = Panel(act)
    before = signal.signal(signal.SIGWINCH, wake)
    try:
        with full_screen():
            threading.Thread(target=watch, daemon=True).start()
            while True:
                while news:
                    panel.news(*news.pop(0))
                size = shutil.get_terminal_size()
                lines = panel.screen(size.columns, size.lines)
                os.write(1, ("\x1b[H" + "\x1b[K\r\n".join(lines) + "\x1b[K\x1b[J").encode())
                ready, _, _ = select.select([0, ring], [], [])
                if ring in ready:
                    os.read(ring, 1024)
                if 0 not in ready:
                    continue
                data = os.read(0, 1024)
                if not data:
                    return 0
                for what, lines_ in events(data):
                    if what == "wheel":
                        panel.scroll(lines_)
                    elif what == "click":
                        panel.click(lines_)
                    elif what == "r":
                        look.set()
                    elif not panel.key(what):
                        return 0
    finally:
        signal.signal(signal.SIGWINCH, before)
