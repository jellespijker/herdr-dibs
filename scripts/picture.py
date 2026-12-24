"""Draws docs/panel.svg from made-up machines, so that no picture can show somebody's own: python3 scripts/picture.py"""

import re
import sys
import time
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from herdr_dibs.tui import Panel  # noqa: E402

COLS, LINES, WIDE, HIGH = 108, 27, 8.4, 19
COLORS = {"31": "#f7768e", "32": "#9ece6a", "33": "#e0af68", "2": "#7a83a8"}


def machine(name: str, cores: int, booked: int, mem: float, card: dict | None = None, **more: object) -> dict:
    return {"name": name, "off": False, "up": True, "age": 2, "cores": cores, "keep": 0, "booked": booked, "other": 0, "mem_free": mem,
            "disk_free": 400, "disk_total": 900, "card": card, "kept": "", **more}  # fmt: skip


def job(id: str, project: str, label: str, kind: str, agent: str, secs: int, machine: str = "", why: str = "", **more: object) -> dict:
    return {"id": id, "project": project, "label": label, "kind": kind, "agent": agent, "secs": secs, "machine": machine, "why": why,
            "status": "running" if machine or more.get("devices") else "waiting", "devices": [], "from": "laptop", "until": None,
            "lost": False, "front": False, "urgent": "", "overdue": False, "wait": None if machine or more.get("devices") else 900,
            **more}  # fmt: skip


STATE = {
    "machines": [
        machine("workshop", 16, 12, 41, {"busy": 38, "free": 5.1}, kept="b1"),
        machine("attic", 8, 8, 9.5, {"busy": 97, "free": 1.2}),
        machine("travel", 8, 0, 14, off=True),
    ],
    "devices": [{"name": "printer", "off": False}],
    "running": [
        job("a1", "sky-game", "level 3, touch", "browser", "Sky game tests", 74, "workshop"),
        job("a2", "sky-game", "rules", "node", "Sky game tests", 22, "workshop"),
        job("a3", "slicer", "unit tests", "build", "Slicer speed-up", 402, "workshop"),
        job("a4", "book", "chapter pictures", "ai", "Picture maker", 1130, "attic"),
        job("a5", "bench", "test part", "", "Printer bench", 9000, devices=["printer"],
            until=time.mktime((2026, 1, 5, 17, 30, 0, 0, 0, -1))),
    ],
    "waiting": [
        job("b1", "slicer", "release build", "build", "Slicer release", 312, why="workshop: in use; attic: in use; travel: out of use",
            urgent="release waits for it; agreed with Sky game tests"),
        job("b2", "sky-game", "frame rate", "time", "Sky game tests", 341, why="workshop: in use; attic: in use; travel: out of use"),
        job("b3", "book", "covers", "ai", "Picture maker", 65, spare=True,
            why="workshop: too little graphics memory; attic: has its 1 ai job"),
    ],
    "failures": [{"at": time.mktime((2026, 1, 5, 11, 42, 0, 0, 0, -1)), "what": "killed", "code": 137, "project": "slicer",
                  "label": "unit tests", "kind": "build", "machine": "attic", "devices": [], "trouble": True}],
}  # fmt: skip


def draw() -> str:
    panel = Panel(lambda *_args, **_more: None)
    panel.news(STATE)
    panel.key("down")
    out = []
    for n, line in enumerate(panel.screen(COLS, LINES)):
        x, y = 0, 26 + n * HIGH
        for codes, text in re.findall(r"(?:\x1b\[([0-9;]+)m)?([^\x1b]+)(?:\x1b\[0m)?", line):
            style = codes.split(";")
            if "7" in style:
                out.append(f'<rect x="{14 + x * WIDE:.1f}" y="{y - 14}" width="{len(text) * WIDE:.1f}" height="{HIGH}" fill="#2f3549"/>')
            if text.strip():
                color = next((COLORS[c] for c in style if c in COLORS), "#c0caf5")
                bold = ' font-weight="bold"' if "1" in style else ""
                place = f'x="{14 + x * WIDE:.1f}" y="{y}" textLength="{len(text) * WIDE:.1f}"'
                out.append(f'<text {place} fill="{color}"{bold}>{escape(text)}</text>')
            x += len(text)
    width, height = COLS * WIDE + 28, LINES * HIGH + 24
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width:.0f} {height}" font-family="monospace" '
            f'font-size="14" xml:space="preserve">'
            f'<rect width="100%" height="100%" rx="10" fill="#1a1b26"/>\n' + "\n".join(out) + "\n</svg>\n")  # fmt: skip


if __name__ == "__main__":
    (ROOT / "docs" / "panel.svg").write_text(draw())
