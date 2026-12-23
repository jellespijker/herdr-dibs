"""Put the command, the skill, the panel and the home's program in place. Nothing here runs by itself."""

from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import time
import zipapp
from pathlib import Path

from .model import EXIT_NO_HOME, DibsError
from .remote import ssh_command
from .settings import home_name

ROOT = Path(__file__).resolve().parents[2]
SKILL = ROOT / "skills" / "herdr-dibs"
MOD = ROOT / "mods" / "herdr-dibs"
PROGRAM = ".local/share/herdr-dibs/dibs.pyz"
SKILL_HOMES = {"claude": ".claude/skills", "agents": ".agents/skills", "agy": ".gemini/config/skills"}
ROW = {"id": "dibs-row", "type": "block", "size": {"px": 30}, "content": {"mod": "herdr-dibs", "props": {"part": "row"}}}


def add_commands(sub: argparse._SubParsersAction) -> None:
    sub.add_parser("install-skill", help="link the command and teach your agents").add_argument("--uninstall", action="store_true")
    mod = sub.add_parser("install-app-mod", help="put the panel into the Herdr app")
    mod.add_argument("--row", action="store_true", help="also add the small row above the sidebar footer of your main layout")
    mod.add_argument("--uninstall", action="store_true")
    sub.add_parser("install-home", help="put the program on the computer that is your home")
    on = sub.add_parser("install-on", help="put the command and the skill on another computer that starts jobs")
    on.add_argument("ssh")


def program() -> bytes:
    """The whole command as one file."""
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "src"
        shutil.copytree(ROOT / "src" / "herdr_dibs", src / "herdr_dibs", ignore=shutil.ignore_patterns("__pycache__"))
        (src / "__main__.py").write_text("import sys\nfrom herdr_dibs.cli import main\nsys.exit(main())\n")
        out = Path(tmp) / "dibs.pyz"
        zipapp.create_archive(src, out, interpreter="/usr/bin/env python3")
        return out.read_bytes()


def push(host: str, files: dict[str, tuple[bytes, int]], then: str = "true") -> None:
    """Writes files under the home folder of another computer."""
    pack = io.BytesIO()
    with tarfile.open(fileobj=pack, mode="w") as tar:
        for name, (data, mode) in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.mtime = len(data), mode, int(time.time())
            tar.addfile(info, io.BytesIO(data))
    r = subprocess.run(ssh_command(host, f'cd "$HOME" && tar xf - && {then}'), input=pack.getvalue(), capture_output=True, timeout=60)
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
    push(host, {PROGRAM: (program(), 0o755)}, then=f"python3 {PROGRAM} --version")
    print(f"installed {host}:~/{PROGRAM}")
    return 0


def install_on(args: argparse.Namespace) -> int:
    need_checkout()
    host = home_name()
    if not host:
        raise DibsError("first give your home a name that other computers can reach: home = ... in settings.toml")
    files = {".local/bin/dibs": (program(), 0o755), ".config/herdr-dibs/settings.toml": (f'home = "{host}"\n'.encode(), 0o600)}
    for folder in SKILL_HOMES.values():
        files[f"{folder}/herdr-dibs/SKILL.md"] = ((SKILL / "SKILL.md").read_bytes(), 0o644)
    push(args.ssh, files, then=".local/bin/dibs status --no-look >/dev/null")
    print(f"installed dibs and its skill on {args.ssh}, with {host} as its home")
    return 0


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
    print(link(Path.home() / ".local/bin/dibs", ROOT / "bin" / "dibs", args.uninstall))
    for folder in SKILL_HOMES.values():
        if (Path.home() / folder).parent.is_dir():
            print(link(Path.home() / folder / "herdr-dibs", SKILL, args.uninstall))
    return 0


def app_home() -> Path:
    return Path(os.environ.get("HERDR_APP_HOME") or Path.home() / ".config/herdr-app")


def change_row(add: bool) -> str:
    """Adds or removes our one block in the main layout; everything else stays as it is."""
    path = app_home() / "layouts" / "main.json"
    layout = json.loads(path.read_text())

    def visit(node: dict) -> bool:
        children = node.get("children", [])
        ours = [n for n, c in enumerate(children) if c.get("id") == ROW["id"]]
        if ours and not add:
            del children[ours[0]]
            return True
        if add and not ours:
            for n, child in enumerate(children):
                if child.get("id") == "sidebar-footer":
                    children.insert(n, ROW)
                    return True
        return any(visit(c) for c in children)

    if not visit(layout):
        return f"unchanged {path}"
    backup = path.with_name(f"main.json.before-dibs-{int(time.time())}")
    shutil.copy2(path, backup)
    tmp = path.with_name(".main.json.dibs")
    tmp.write_text(json.dumps(layout, indent=2) + "\n")
    os.replace(tmp, path)
    return f"changed   {path} (the old one is {backup.name})"


def install_app_mod(args: argparse.Namespace) -> int:
    need_checkout()
    dest = app_home() / "mods" / "herdr-dibs"
    if args.uninstall:
        print(change_row(False))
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
        print(change_row(True))
    return 0


def checks() -> list[tuple[str, bool, str]]:
    command = shutil.which("dibs")
    mod = app_home() / "mods" / "herdr-dibs"
    out = [("command", bool(command), command or "not in PATH; run dibs install-skill")]
    if app_home().is_dir():
        out.append(("panel", mod.is_dir(), str(mod) if mod.is_dir() else "not installed; run dibs install-app-mod"))
    return out


COMMANDS = {
    "install-skill": install_skill, "install-app-mod": install_app_mod, "install-home": install_home, "install-on": install_on,
}  # fmt: skip
