"""Put the command, the skill, the panel and the home's program in place. Nothing here runs by itself."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shlex
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

from .model import EXIT_NO_HOME, DibsError
from .remote import ssh_command
from .settings import home_name

ROOT = Path(__file__).resolve().parents[2]
SKILL = ROOT / "skills" / "herdr-dibs"
MOD = ROOT / "mods" / "herdr-dibs"
PROGRAM = ".local/share/herdr-dibs/dibs.pyz"  # on the home; other computers call it by this name
COMMAND = ".local/bin/dibs"
VERSIONS = ".local/lib/herdr-dibs"
STARTER = """#!/usr/bin/env python3
# Starts herdr_dibs/. Every version is a file of its own: an update must not touch one that is just being read.
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), {path!r}))
from herdr_dibs.start import main

sys.exit(main())
"""
SKILL_HOMES = {"claude": ".claude/skills", "agents": ".agents/skills", "agy": ".gemini/config/skills"}
SHIPPED = ("main", "terminals", "win98")
ROW = {"id": "dibs-row", "type": "block", "size": {"px": 30}, "content": {"mod": "herdr-dibs", "props": {"part": "row"}}}


def add_commands(sub: argparse._SubParsersAction) -> None:
    sub.add_parser("install-skill", help="install the command and teach your agents").add_argument("--uninstall", action="store_true")
    mod = sub.add_parser("install-app-mod", help="put the panel into the Herdr app")
    mod.add_argument("--row", action="store_true", help="also add the small row above the sidebar footer of the shown layout")
    mod.add_argument("--uninstall", action="store_true")
    sub.add_parser("install-home", help="put the program on the computer that is your home")
    on = sub.add_parser("install-on", help="put the command and the skill on another computer that starts jobs")
    on.add_argument("ssh")


def version_name() -> str:
    parts = [p.name.encode() + p.read_bytes() for p in sorted((ROOT / "src" / "herdr_dibs").glob("*.py"))]
    return f"dibs-{hashlib.sha256(b''.join(parts)).hexdigest()[:12]}.pyz"


def files_for(place: str) -> dict[str, tuple[bytes, int]]:
    """The program and what starts it, under the home folder. The names end in .new: `swap` puts them in place."""
    path = os.path.relpath(f"{VERSIONS}/{version_name()}", os.path.dirname(place))
    return {f"{VERSIONS}/{version_name()}.new": (program(), 0o644), f"{place}.new": (STARTER.format(path=path).encode(), 0o755)}


def swap(place: str) -> str:
    """Shell commands: first the program, then its starter when it works, then versions that nothing can be reading any more.
    The versions in use until now, by the command and by the home, count as new: jobs still run with them."""
    new = f"{VERSIONS}/{version_name()}"
    used = f"$(cat {COMMAND} {PROGRAM} 2>/dev/null | grep -ao 'dibs-[0-9a-f]*[.]pyz')"
    return (f"for v in {used}; do touch -c {VERSIONS}/$v; done && "
            f"mv -f {new}.new {new} && python3 {place}.new --version >/dev/null && mv -f {place}.new {place} && "
            f"find {VERSIONS} -name 'dibs-*.pyz' ! -name {version_name()} -mtime +2 -exec rm -f {{}} +")  # fmt: skip


def program() -> bytes:
    """The whole command as one file."""
    import tempfile  # here, because every waiting job loads this file
    import zipapp

    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "src"
        shutil.copytree(ROOT / "src" / "herdr_dibs", src / "herdr_dibs", ignore=shutil.ignore_patterns("__pycache__"))
        (src / "__main__.py").write_text("import sys\nfrom herdr_dibs.start import main\nsys.exit(main())\n")
        out = Path(tmp) / "dibs.pyz"
        zipapp.create_archive(src, out, interpreter="/usr/bin/env python3")
        return out.read_bytes()


def push(host: str, files: dict[str, tuple[bytes, int]], then: str = "true") -> None:
    """Writes files under the home folder of another computer."""
    import tarfile

    pack = io.BytesIO()
    with tarfile.open(fileobj=pack, mode="w") as tar:
        for name, (data, mode) in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.mtime = len(data), mode, int(time.time())
            tar.addfile(info, io.BytesIO(data))
    command = shlex.join(["sh", "-c", f'cd "$HOME" && tar xf - && {then}'])  # the login shell there may be another one, such as fish
    r = subprocess.run(ssh_command(host, command), input=pack.getvalue(), capture_output=True, timeout=60)
    if r.returncode != 0:
        raise DibsError(f"{host}: {r.stderr.decode(errors='replace').strip() or 'failed'}", EXIT_NO_HOME)


def need_checkout() -> None:
    if not SKILL.is_dir():
        raise DibsError("run this from a checkout of herdr-dibs")


def install_home(_args: argparse.Namespace) -> int:
    need_checkout()
    host = home_name()
    if not host:
        print("This computer is the home: nothing to install.")
        return 0
    push(host, files_for(PROGRAM), then=swap(PROGRAM))
    print(f"installed {host}:~/{PROGRAM}")
    return 0


def install_on(args: argparse.Namespace) -> int:
    need_checkout()
    host = home_name()
    if not host:
        raise DibsError("first give your home a name that other computers can reach: home = ... in settings.toml")
    files = files_for(COMMAND) | {".config/herdr-dibs/settings.toml": (f'home = "{host}"\n'.encode(), 0o600)}
    for folder in SKILL_HOMES.values():
        files[f"{folder}/herdr-dibs/SKILL.md"] = ((SKILL / "SKILL.md").read_bytes(), 0o644)
    push(args.ssh, files, then=f"{swap(COMMAND)} && {COMMAND} status --no-look >/dev/null")
    print(f"installed dibs and its skill on {args.ssh}, with {host} as its home")
    return 0


def copy_command(remove: bool) -> str:
    """The command is a copy: a change in the checkout must not reach running agents before it is installed."""
    dest = Path.home() / COMMAND
    ours = dest.is_file() and (dest.resolve() == ROOT / "bin" / "dibs" or b"herdr_dibs/" in dest.read_bytes())
    if (dest.exists() or dest.is_symlink()) and not ours:
        return f"skipped   {dest} (something else is there)"
    if remove:
        dest.unlink(missing_ok=True)
        if not (Path.home() / PROGRAM).exists():  # the home on this computer starts from the same folder
            shutil.rmtree(Path.home() / VERSIONS, ignore_errors=True)
        return f"removed   {dest}"
    for name, (data, mode) in files_for(COMMAND).items():
        path = Path.home() / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(mode)
    r = subprocess.run(["sh", "-c", swap(COMMAND)], cwd=Path.home(), capture_output=True, text=True)
    if r.returncode != 0:
        raise DibsError(f"{dest}: {r.stderr.strip()}")
    return f"installed {dest}"


def link(dest: Path, source: Path, remove: bool) -> str:
    if dest.is_symlink() and dest.resolve() == source.resolve():
        if remove:
            dest.unlink()
            return f"removed   {dest}"
        return f"present   {dest}"
    if remove:
        return f"skipped   {dest} (not ours)"
    if dest.exists() or dest.is_symlink():
        return f"skipped   {dest} (something else is there)"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.symlink_to(source)
    return f"installed {dest}"


def install_skill(args: argparse.Namespace) -> int:
    need_checkout()
    print(copy_command(args.uninstall))
    folders = [Path.home() / folder for folder in SKILL_HOMES.values()]
    known = [folder for folder in folders if folder.parent.is_dir()]
    for folder in known:
        print(link(folder / "herdr-dibs", SKILL, args.uninstall))
    if not known and not args.uninstall:
        looked = ", ".join(f"~/{folder.parent.relative_to(Path.home())}" for folder in folders)
        print(f"no agent was found to teach (looked for {looked}); start one once, then run this again")
    return 0


def app_home() -> Path:
    return Path(os.environ.get("HERDR_APP_HOME") or Path.home() / ".config/herdr-app")


def app(*args: str) -> str:
    try:
        r = subprocess.run(["herdr-app", *args], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as err:
        raise DibsError(f"herdr-app: {err}") from err
    if r.returncode != 0:
        raise DibsError(f"the row needs an open Herdr window: {(r.stderr or r.stdout).strip()}")
    return r.stdout


def edit_layout(path: Path, change: Callable[[list], bool]) -> bool:
    """Applies `change` to the first list of children that takes it. Keeps a copy of the file as it was."""
    layout = json.loads(path.read_text())

    def visit(node: dict) -> bool:
        children = node.get("children", [])
        return change(children) or any(visit(c) for c in children)

    if not visit(layout):
        return False
    shutil.copy2(path, path.with_name(f"{path.name}.before-dibs-{int(time.time())}"))
    tmp = path.with_name(f".{path.name}.dibs")
    tmp.write_text(json.dumps(layout, indent=2) + "\n")
    os.replace(tmp, path)
    return True


def add_row() -> str:
    """Puts our one block in the shown layout. Herdr restores its own layouts at every start, so those are cloned first."""
    name = json.loads(app("status"))["layout"]
    path = app_home() / "layouts" / f"{name}.json"
    if f'"{ROW["id"]}"' in path.read_text():
        return f"present   the row, in the layout {name}"
    if '"sidebar-footer"' not in path.read_text():
        return f"skipped   the row: the layout {name} has no sidebar footer; add the block yourself: {json.dumps(ROW)}"
    if name in SHIPPED:
        clone = f"{name}-dibs"
        path = app_home() / "layouts" / f"{clone}.json"
        if path.exists():
            app("do", "layout.switch", json.dumps({"name": clone}))
        else:
            app("do", "layout.clone", json.dumps({"name": name, "as": clone}))
            for _ in range(50):
                if path.exists():
                    break
                time.sleep(0.1)
        name = clone

    def change(children: list) -> bool:
        at = next((n for n, c in enumerate(children) if c.get("id") == "sidebar-footer"), None)
        if at is None or any(c.get("id") == ROW["id"] for c in children):
            return False
        children.insert(at, ROW)
        return True

    edit_layout(path, change)
    return f"installed the row, in the layout {name}"


def remove_rows() -> list[str]:
    def change(children: list) -> bool:
        at = next((n for n, c in enumerate(children) if c.get("id") == ROW["id"]), None)
        if at is not None:
            del children[at]
        return at is not None

    paths = sorted((app_home() / "layouts").glob("*.json"))
    return [f"removed   the row from the layout {p.stem}" for p in paths if edit_layout(p, change)]


def install_app_mod(args: argparse.Namespace) -> int:
    need_checkout()
    dest = app_home() / "mods" / "herdr-dibs"
    if args.uninstall:
        print("\n".join(remove_rows()) or "no layout has the row")
        if dest.is_dir() and (dest / "mod.json").is_file():
            shutil.rmtree(dest)
            print(f"removed   {dest}")
        return 0
    dest.mkdir(parents=True, exist_ok=True)
    for source in MOD.iterdir():
        if source.is_file() and not source.name.endswith(".d.ts") and source.name != "jsconfig.json":
            tmp = dest / f".{source.name}.tmp"
            shutil.copyfile(source, tmp)
            os.replace(tmp, dest / source.name)
    print(f"installed {dest}")
    if args.row:
        print(add_row())
    return 0


def checks() -> list[tuple[str, bool, str]]:
    command = shutil.which("dibs")
    mod = app_home() / "mods" / "herdr-dibs"
    out = [("command", bool(command), command or "not in PATH; run dibs install-skill")]
    if app_home().is_dir():
        out.append(("panel", mod.is_dir(), str(mod) if mod.is_dir() else "not installed; run dibs install-app-mod"))
    import tempfile

    room = 100
    try:
        with tempfile.TemporaryFile() as f:
            os.posix_fallocate(f.fileno(), 0, room * 1024 * 1024)  # `df` does not know of a limit for each user
        out.append(("scratch", True, f"{tempfile.gettempdir()} has room for {room} MB more"))
    except OSError as err:
        why = f"no room for {room} MB more ({err.strerror}), so logs and results get cut off"
        out.append(("scratch", False, f"{tempfile.gettempdir()} has {why}"))
    return out


COMMANDS = {
    "install-skill": install_skill, "install-app-mod": install_app_mod, "install-home": install_home, "install-on": install_on,
}  # fmt: skip
