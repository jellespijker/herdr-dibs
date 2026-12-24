"""Words, amounts and the built-in kinds. Imports nothing from the other modules."""

from __future__ import annotations

import re
from collections.abc import Iterable

EXIT_USAGE = 64
EXIT_NO_HOME = 69  # a device is needed and the home cannot be reached
EXIT_UNWRITTEN = 74  # the work went well, but its output could not be written here
EXIT_UNREACHABLE = 75  # the script could not reach its machine: try another
EXIT_FULL = 76  # no place in time

GRACE = 600.0  # seconds a place is kept after its connection was lost; a network that fails takes everybody's connection at once
LABEL = re.compile(r"[a-z0-9][a-z0-9-]{0,39}\Z")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}\Z")

# cores: number or "all"; idle: so many of those it mostly leaves unused, so they are not counted.
# mem, vram and disk in GB; times in seconds.
DEFAULTS: dict = {
    "cores": 1, "idle": 0, "mem": 1.0, "vram": 0.0, "disk": 0.0, "card": False, "alone": False,
    "sticky": False, "needs": [], "wait": 900.0, "overdue": 1800.0,
}  # fmt: skip
KINDS: dict[str, dict] = {
    "node": {},
    "build": {"cores": 6, "mem": 12.0, "disk": 10.0, "sticky": True, "overdue": 3600.0},
    "browser": {"cores": 3, "mem": 2.0, "vram": 0.3, "card": True},
    "ai": {"cores": 2, "mem": 2.0, "card": True, "overdue": 7200.0},
    "time": {"cores": "all", "mem": 2.0, "card": True, "alone": True, "wait": 1800.0},
    "play": {"cores": "all", "mem": 2.0, "card": True, "alone": True, "wait": 1800.0, "needs": ["handheld"]},
}
AMOUNTS = tuple(DEFAULTS)

# Folders that say nothing about the project. Jobs of several projects would share one turn, or one project would get two.
NO_NAMES = {"bin", "build", "check", "checks", "scratch", "scratchpad", "script", "scripts", "src", "temp", "test", "tests", "tmp", "tools"}


class DibsError(Exception):
    """A mistake the person can fix; shown without a traceback."""

    def __init__(self, text: str, code: int = EXIT_USAGE):
        super().__init__(text)
        self.code = code


def seconds(value: object) -> float:
    if isinstance(value, bool):
        raise DibsError(f"not a time: {value}")
    if isinstance(value, (int, float)) and value >= 0:
        return float(value)
    parts = re.fullmatch(r"\s*(?:(\d+(?:\.\d+)?)h)?\s*(?:(\d+(?:\.\d+)?)m)?\s*(?:(\d+(?:\.\d+)?)s?)?\s*", str(value))
    if not parts or not any(parts.groups()):
        raise DibsError(f"not a time: {value!r} (write 90s, 15m or 1h30m)")
    h, m, s = (float(x or 0) for x in parts.groups())
    return h * 3600 + m * 60 + s


def gigabytes(value: object) -> float:
    if isinstance(value, bool):
        raise DibsError(f"not an amount: {value}")
    if isinstance(value, (int, float)) and value >= 0:
        return float(value)
    parts = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([MGT]?)i?B?\s*", str(value), re.I)
    if not parts:
        raise DibsError(f"not an amount: {value!r} (write 24G or 512M)")
    return float(parts[1]) * {"M": 1 / 1024, "": 1, "G": 1, "T": 1024}[parts[2].upper()]


def amounts(raw: dict, where: str) -> dict:
    """Checks a table of amounts and brings it to one form. Refuses anything else."""
    out: dict = {}
    for key, value in raw.items():
        if key in ("wait", "overdue"):
            out[key] = seconds(value)
        elif key in ("mem", "vram", "disk"):
            out[key] = gigabytes(value)
        elif key == "cores":
            if value != "all" and (isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0):
                raise DibsError(f'{where}: cores must be a number or "all", not {value!r}')
            out[key] = value
        elif key == "idle":
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                raise DibsError(f"{where}: idle must be a number of cores, not {value!r}")
            out[key] = value
        elif key in ("card", "alone", "sticky"):
            if not isinstance(value, bool):
                raise DibsError(f"{where}: {key} must be true or false")
            out[key] = value
        elif key == "needs":
            if not isinstance(value, list) or not all(isinstance(x, str) and LABEL.match(x) for x in value):
                raise DibsError(f'{where}: needs must be a list of general labels, such as ["nvidia"], not {value!r}')
            out[key] = list(value)
        else:
            raise DibsError(f"{where}: unknown key {key!r}")
    return out


def clock(secs: float) -> str:
    s = max(0, int(secs))
    if s >= 3600:
        return f"{s // 3600}h{s % 3600 // 60:02d}m"
    return f"{s // 60}:{s % 60:02d}"


def median(values: Iterable[float]) -> float:
    """As in `statistics`, which takes more memory than the rest of a waiting job together."""
    v = sorted(values)
    if not v:
        raise ValueError("no values")
    half = len(v) // 2
    return v[half] if len(v) % 2 else (v[half - 1] + v[half]) / 2
