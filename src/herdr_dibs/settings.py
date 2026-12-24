"""The two kinds of file: a person's own settings, and what a project commits."""

from __future__ import annotations

import os
import socket
import subprocess
import tomllib
from fnmatch import fnmatchcase
from pathlib import Path

from .model import KINDS, LABEL, NAME, DibsError, amounts

PROJECT_FILE = ".herdr-dibs.toml"
MACHINE_KEYS = {"ssh", "hostname", "cores", "keep", "mem", "vram", "labels", "max", "never", "only", "jobs", "avoid", "by_request",
                "quiet_card", "kinds"}  # fmt: skip


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(os.environ.get("DIBS_CONFIG") or Path(base) / "herdr-dibs")


def state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state"
    return Path(os.environ.get("DIBS_STATE") or Path(base) / "herdr-dibs")


def read_toml(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as err:
        raise DibsError(f"{path}: {err}") from err


def home_name() -> str:
    """The ssh name of the home, or "" when this computer is the home."""
    if "DIBS_HOME" in os.environ:
        return os.environ["DIBS_HOME"]
    return str(read_toml(config_dir() / "settings.toml").get("home", ""))


def remember_devices(words: list[str] | None) -> None:
    """Which names and labels are devices, so that this is also known when the home cannot be reached (ADR 0002)."""
    if words is None or known_devices() == words:
        return
    config_dir().mkdir(parents=True, exist_ok=True)
    quoted = ", ".join(f'"{w}"' for w in words)
    (config_dir() / "devices.toml").write_text(f"# Written by dibs, from the settings of the home.\nwords = [{quoted}]\n")


def known_devices() -> list[str] | None:
    return read_toml(config_dir() / "devices.toml").get("words")


def _labels(value: object, where: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(x, str) and LABEL.match(x) for x in value):
        raise DibsError(f"{where}: labels must be a list of short lower-case words")
    return value


class Settings:
    """The person's machines, devices, kinds and project groups, as the home knows them."""

    def __init__(self, raw: dict):
        unknown = set(raw) - {"home", "machines", "devices", "kinds", "projects"}
        if unknown:
            raise DibsError(f"settings: unknown key {sorted(unknown)[0]!r}")
        self.machines: dict[str, dict] = {}
        self.devices: dict[str, dict] = {}
        for name, m in raw.get("machines", {}).items():
            where = f"settings: machines.{name}"
            if not NAME.match(name):
                raise DibsError(f"{where}: use letters, digits, - and _ in a name")
            if set(m) - MACHINE_KEYS:
                raise DibsError(f"{where}: unknown key {sorted(set(m) - MACHINE_KEYS)[0]!r}")
            sizes = {k: v for k, v in amounts({k: m[k] for k in ("mem", "vram") if k in m}, where).items()}
            self.machines[name] = {
                "ssh": "", "hostname": "", "cores": 0, "keep": 0, "max": {}, "never": [], "only": [], "jobs": 0,
                "avoid": 0.0, "quiet_card": 25, "by_request": False, **m, **sizes, "labels": _labels(m.get("labels", []), where),
                "kinds": {k: amounts(v, f"{where}.kinds.{k}") for k, v in m.get("kinds", {}).items()},
            }  # fmt: skip
        for name, d in raw.get("devices", {}).items():
            where = f"settings: devices.{name}"
            if not NAME.match(name) or name in self.machines:
                raise DibsError(f"{where}: this name cannot be used")
            if set(d) - {"labels", "address"}:
                raise DibsError(f"{where}: unknown key {sorted(set(d) - {'labels', 'address'})[0]!r}")
            self.devices[name] = {"address": "", **d, "labels": _labels(d.get("labels", []), where)}
        self.kinds = {k: amounts(v, f"settings: kinds.{k}") for k, v in raw.get("kinds", {}).items()}
        self.groups = {folder: name for name, folders in raw.get("projects", {}).items() for folder in folders}
        if not self.machines and not raw.get("home"):
            host = socket.gethostname()
            here = host if NAME.match(host) else "here"
            self.machines[here] = {
                "ssh": "", "hostname": host, "cores": 0, "keep": 0, "max": {}, "never": [], "only": [], "jobs": 0,
                "avoid": 0.0, "quiet_card": 25, "by_request": False, "labels": [], "kinds": {},
            }  # fmt: skip

    @classmethod
    def load(cls) -> Settings:
        return cls(read_toml(config_dir() / "settings.toml"))

    def counts_as(self, project: str) -> str:
        """The project that this one takes its turns with: its own name in [projects] first, then the patterns, such as "game-*"."""
        return self.groups.get(project) or next((n for g, n in self.groups.items() if fnmatchcase(project, g)), project)


def git(cwd: Path, *args: str) -> str:
    try:
        r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def project_of(cwd: Path, command: str = "") -> tuple[str, Path | None]:
    """The project's name (its git repository; worktrees and clones on this computer count together) and the checkout's folder."""
    places = [cwd]
    if "/" in command:
        places.append((cwd / command).resolve().parent)
    for place in places:
        out = git(place, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir").splitlines()
        if len(out) == 2:
            common = Path(out[1])
            for _ in range(5):  # a clone of a clone; no more, so that two that name each other cannot keep it busy
                source = git(common, "config", "--get", "remote.origin.url").strip().removeprefix("file://")
                above = git(Path(source), "rev-parse", "--path-format=absolute", "--git-common-dir").strip() if source[:1] == "/" else ""
                if not above:
                    break
                common = Path(above)
            name = common.parent.name if common.name == ".git" else common.name.removesuffix(".git")
            return name.lstrip(".") or "home", Path(out[0])
    return places[-1].name or "home", None


def project_file(top: Path | None) -> dict:
    """What a project commits: kinds and amounts, never a machine (ADR 0003)."""
    if top is None:
        return {}
    path = top / PROJECT_FILE
    raw = read_toml(path)
    belongs = f"a machine, address or login belongs in {config_dir() / 'settings.toml'}, never in this file"
    for key in raw:
        if key not in ("project", "kinds", "copy"):
            raise DibsError(f"{path}: {key!r} is not allowed here; {belongs}")
    name = raw.get("project", "")
    if name and (not isinstance(name, str) or not NAME.match(name)):
        raise DibsError(f"{path}: project must be a plain name")
    kinds = {}
    for kind, table in raw.get("kinds", {}).items():
        if not LABEL.match(kind) or not isinstance(table, dict):
            raise DibsError(f"{path}: {kind!r} is not a usable name for a kind")
        table = dict(table)
        table.pop("about", None)
        base = table.pop("base", kind if kind in KINDS else "node")  # [kinds.browser] changes the built-in one
        try:
            kinds[kind] = {"base": base, **amounts(table, f"{path}: kinds.{kind}")}
        except DibsError as err:
            raise DibsError(f"{err}; {belongs}") from err
    copy = raw.get("copy", {})
    if not isinstance(copy, dict) or set(copy) - {"include", "exclude"}:
        raise DibsError(f"{path}: [copy] takes include and exclude")
    for key, names in copy.items():
        if not isinstance(names, list) or not all(isinstance(n, str) and n for n in names):
            raise DibsError(f"{path}: copy.{key} must be a list of file names or patterns")
    return {"project": name, "kinds": kinds, "copy": copy}
