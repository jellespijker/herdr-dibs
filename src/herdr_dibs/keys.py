"""One key that opens the panel: in herdr's terminal version and in the Herdr app. Touches only its own lines, and keeps a copy."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import tomllib
from pathlib import Path

from .model import DibsError

KEY, APP_KEY = "prefix+u", "ctrl-shift-u"
BEGIN, END = "# >>> herdr-dibs key (made by `dibs setup-keys`) >>>", "# <<< herdr-dibs key <<<"
BLOCK = re.compile(rf"\n*{re.escape(BEGIN)}.*?{re.escape(END)}\n?", re.DOTALL)
APP_ACTION = "mod.open:herdr-dibs"


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path = path.resolve()  # a link into somebody's dotfiles stays a link
    new = path.with_name(f".{path.name}.dibs")
    if path.is_file():
        shutil.copy2(path, path.with_name(f"{path.name}.before-dibs"))
        shutil.copy2(path, new)
    new.write_text(text)
    os.replace(new, path)


def terminal_key(path: Path, key: str, remove: bool) -> str:
    old = path.read_text() if path.is_file() else ""
    rest = BLOCK.sub("\n", old) if BEGIN in old else old
    if remove:
        if rest == old:
            return f"no key of ours in {path}"
        write(path, rest)
        return f"removed the key from {path}"
    try:
        keys = tomllib.loads(rest).get("keys", {})
    except tomllib.TOMLDecodeError as err:
        raise DibsError(f"{path}: {err}") from err
    commands = keys.get("command", [])
    taken = {str(c.get("key", "")).lower() for c in commands if isinstance(c, dict)} if isinstance(commands, list) else set()
    for value in keys.values():
        taken |= {str(k).lower() for k in (value if isinstance(value, list) else [value]) if isinstance(k, str)}
    if key in taken:
        raise DibsError(f"{key} is already used in {path}; choose another one with --key")
    block = (f'{BEGIN}\n[[keys.command]]\nkey = "{key}"\ntype = "plugin_action"\ncommand = "herdr-dibs.open-popup"\n'
             f'description = "Dibs: who runs what"\n{END}\n')  # fmt: skip
    new = (rest.rstrip("\n") + "\n\n" if rest.strip() else "") + block
    try:
        tomllib.loads(new)
    except tomllib.TOMLDecodeError as err:
        raise DibsError(f"{path} would become unreadable, so nothing was changed: {err}") from err
    if new != old:
        write(path, new)
    return f"{key} opens the panel ({path})"


def app_key(path: Path, key: str, remove: bool) -> str:
    try:
        data = json.loads(path.read_text()) if path.is_file() else {}
    except json.JSONDecodeError as err:
        raise DibsError(f"{path}: {err}") from err
    keys = data.get("global", {}) if isinstance(data, dict) else None
    if not isinstance(keys, dict):
        raise DibsError(f"{path} has a form that dibs does not know")
    if keys.get(key, APP_ACTION) != APP_ACTION and not remove:
        raise DibsError(f"{key} is already used in {path}; choose another one with --app-key")
    kept = {k: v for k, v in keys.items() if v != APP_ACTION}
    new = kept if remove else {**kept, key: APP_ACTION}
    if new != keys:
        write(path, json.dumps({**data, "global": new}, indent=2, ensure_ascii=False) + "\n")
    if remove:
        return f"removed the key from {path}" if new != keys else f"no key of ours in {path}"
    return f"{key} opens the panel ({path})"


def add_command(sub: argparse._SubParsersAction) -> None:
    keys = sub.add_parser("setup-keys", help="one key that opens the panel")
    keys.add_argument("--key", default=KEY, help=f"in herdr's terminal version ({KEY})")
    keys.add_argument("--app-key", default=APP_KEY, help=f"in the Herdr app ({APP_KEY})")
    keys.add_argument("--remove", action="store_true")


def setup_keys(args: argparse.Namespace) -> int:
    for key in (args.key, args.app_key):
        if not re.fullmatch(r"[a-z0-9]+([+-][a-z0-9]+)+", key):
            raise DibsError(f"not a key: {key!r} (write {KEY} or {APP_KEY})")
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    app = Path(os.environ.get("HERDR_APP_HOME") or base / "herdr-app")
    found = False
    if shutil.which(os.environ.get("HERDR_BIN_PATH") or "herdr") or (base / "herdr").is_dir():
        print(terminal_key(base / "herdr" / "config.toml", args.key, args.remove))
        found = True
    if app.is_dir():
        print(app_key(app / "keys.json", args.app_key, args.remove))
        found = True
    if not found:
        raise DibsError("Herdr was not found on this computer")
    return 0
