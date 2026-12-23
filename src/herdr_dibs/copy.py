"""`dibs copy`: brings a folder to the machine of the job, sending only what changed since the last time.

Each machine keeps one copy per project. It is renewed first, by one job at a time, and then the job's own folder is made:
rsync compares every file with the source again, but takes the unchanged ones from the kept copy, on the machine itself.
So a job never gets another version of a file, not even when somebody else renews the kept copy at the same moment.

What git ignores stays out of the kept copy, always: that is where passwords live. A job that needs such a file gets it in
its own folder, which goes away when the job ends."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import time
from fnmatch import fnmatch
from pathlib import Path

from .model import EXIT_UNREACHABLE, DibsError
from .remote import COPIES, ssh_command
from .settings import project_file, project_of
from .there import START_FOR, patiently

SETTINGS_FILE = re.compile(
    r"\.env.*|\.npmrc|\.yarnrc.*|\.pypirc|\.netrc|\.tool-versions|local\.properties|.+\.local(\.[a-z]+)?|.*(secret|credential).*"
)
VANISHED = 24  # rsync: a file disappeared while copying; the source is alive


def kept_name(folder: Path) -> str:
    project, top = project_of(folder)
    inside = folder.relative_to(top).parts if top and folder.is_relative_to(top) else ()
    return re.sub(r"[^A-Za-z0-9._-]", "_", "-".join([project if top else folder.name, *inside])).lstrip(".-") or "folder"


def ignored(folder: Path) -> list[str]:
    """What git ignores there, from that folder; a folder that is ignored as a whole ends in a slash."""
    r = subprocess.run(
        ["git", "-C", str(folder), "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory"],
        capture_output=True,
    )  # fmt: skip
    return [p for p in map(os.fsdecode, r.stdout.split(b"\0")) if p not in ("", "./")] if r.returncode == 0 else []


def exactly(path: str) -> str:
    """A pattern for rsync that means this path only."""
    return "/" + (re.sub(r"([\\*?\[])", r"\\\1", path) if re.search(r"[*?\[]", path) else path)


def missed(left_out: list[str], include: list[str]) -> list[str]:
    """Files among these that a build or test often needs: settings and passwords. Only their names are looked at."""
    files = [p for p in left_out if SETTINGS_FILE.fullmatch(p.rsplit("/", 1)[-1])]
    return [p for p in files if not any(fnmatch(p, i.lstrip("/")) or fnmatch(p.rsplit("/", 1)[-1], i) for i in include)]


def rsync(source: Path, target: str, rules: list[str], *options: str) -> int:
    """Returns the bytes sent. Raises DibsError when it failed."""
    # Without --modify-window=-1 a change within the same second that keeps the size is not seen.
    command = ["rsync", "-a", "--stats", "--modify-window=-1", *options, "--from0", "--filter=. -", f"{source}/", target]
    r = patiently(command, START_FOR, "trying again to copy", input=b"\0".join(map(os.fsencode, rules)))
    if r.returncode not in (0, VANISHED):
        lines = r.stderr.decode(errors="replace").strip().splitlines()
        raise DibsError(f"copying failed: {lines[0] if lines else f'rsync ended with {r.returncode}'}", EXIT_UNREACHABLE)
    sent = re.search(rb"Total bytes sent: ([\d,.]+)", r.stdout)
    return int(re.sub(rb"\D", b"", sent[1])) if sent else 0


def copy(folder: str, to: str, exclude: list[str], include: list[str], everything: bool) -> list[str]:
    """Returns lines that say what was done."""
    source = Path(folder).resolve()
    own = os.environ.get("DIBS_DIR", "")
    if not own:
        raise DibsError("dibs copy works inside a job: dibs run --kind node -- ./script, and the script says dibs copy")
    if not source.is_dir():
        raise DibsError(f"{folder} is not a folder")
    parts = [p for p in to.split("/") if p not in ("", ".")]
    if ".." in parts or not all(re.fullmatch(r"[A-Za-z0-9._-]+", p) for p in parts):
        raise DibsError(f"--to {to!r}: a folder inside the job's own, of plain letters")
    asked = project_file(project_of(source)[1]).get("copy", {})
    include, exclude = [*include, *asked.get("include", [])], [*exclude, *asked.get("exclude", [])]
    began = time.time()
    secret = ignored(source)
    out = ["- .git", *(f"- {p}" for p in exclude)]
    rules = [*(f"+ {p}" for p in include), *out, *([] if everything else (f"- {exactly(p)}" for p in secret))]
    target = "/".join([own, *parts])
    host = os.environ.get("DIBS_HOST", "")
    if not host:
        there = Path.home() / target
        there.mkdir(parents=True, exist_ok=True)
        sent = rsync(source, f"{there}/", rules)
    else:
        name = kept_name(source)
        kept = f"{COPIES}/{name}"
        private = f"chmod 700 {COPIES.rsplit('/', 1)[0]}"
        ssh = ["-z", "-e", shlex.join(ssh_command("")[:-1])]
        lock = f"mkdir -p {kept} && {private} && touch {kept}.lock && flock {kept}.lock rsync"
        # H, hide: not sent, and deleted there if an earlier version of .gitignore let it through.
        keep = [*(f"H {exactly(p)}" for p in secret), *(f"+ {p}" for p in include), *out]
        sent = rsync(source, f"{host}:{kept}/", keep, *ssh, "--delete", f"--rsync-path={lock}")
        up = "../" * (2 + len(parts))  # from the job's folder to the one that holds jobs/ and copies/
        sent += rsync(source, f"{host}:{target}/", rules, *ssh, f"--copy-dest={up}copies/{name}",
                      f"--rsync-path=mkdir -p {target} && flock -s {kept}.lock rsync")  # fmt: skip
    machine = os.environ.get("DIBS_MACHINE") or "this computer"
    lines = [f"copied {source.name} to {machine}: sent {sent / 1e6:.1f} MB in {time.time() - began:.0f} s"]
    names = [] if everything else missed(secret, include)
    if names:
        more = f" and {len(names) - 5} more" if len(names) > 5 else ""
        lines.append(f"not copied, because git ignores them: {', '.join(names[:5])}{more}. If the job needs one: --include {names[0]}")
    return lines
