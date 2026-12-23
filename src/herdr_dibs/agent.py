"""Which agent asks for a place, by the name under which the other agents can send it a message."""

from __future__ import annotations

import json
import os
import subprocess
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
    return known.get("name") if known.get("sessionId") == session and known.get("name") else f"claude {session[:8]}"


def terminal() -> str:
    """An agent of another make, in a terminal of herdr."""
    address = os.environ.get("HC_TERMINAL_ID")
    if not address:
        return ""
    r = subprocess.run(["hc", "get", address, "--json"], capture_output=True, text=True, timeout=2)
    known = json.loads(r.stdout) if r.returncode == 0 else {}
    return f"{known.get('name') or known.get('title') or 'terminal'} ({address})"
