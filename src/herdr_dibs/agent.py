"""Which agent asks for a place, by the name under which the other agents can send it a message."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path


def agent() -> str:
    """"" for a script or timer that no agent started. A name is a help, so nothing here may stop a job."""
    try:
        found = os.environ.get("DIBS_AGENT") or claude_session() or terminal()
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        found = ""
    return " ".join(str(found).split())[:60]


def claude_session() -> str:
    session = os.environ.get("CLAUDE_CODE_SESSION_ID")
    pid = os.environ.get("CLAUDE_PID", "")
    if not session or not pid.isdigit():
        return ""
    folder = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    try:
        known = json.loads((folder / "sessions" / f"{pid}.json").read_text())
    except (OSError, ValueError):
        known = {}
    if known.get("sessionId") != session or not known.get("name"):
        return f"claude {session[:8]}"
    if not has_older_twin(folder / "sessions", known):
        return known["name"]
    return f"{known['name'][:40]} (started {time.strftime('%H:%M', time.localtime(known['startedAt'] / 1000))})"


def has_older_twin(folder: Path, mine: dict) -> bool:
    """Two sessions can get the same name. The older one keeps it, the newer one is shown with the time at which it started."""
    for file in folder.glob("*.json"):
        try:
            other = json.loads(file.read_text())
            if other["name"] == mine["name"] and other["startedAt"] < mine["startedAt"] and lives(int(file.stem)):
                return True
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return False


def lives(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def terminal() -> str:
    """An agent of another make, in a terminal of herdr."""
    address = os.environ.get("HC_TERMINAL_ID")
    if not address:
        return ""
    r = subprocess.run(["hc", "get", address, "--json"], capture_output=True, text=True, timeout=2)
    known = json.loads(r.stdout) if r.returncode == 0 else {}
    return f"{known.get('name') or known.get('title') or 'terminal'} ({address})"
