from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from conftest import DIBS, Farm


def test_the_command_works_as_one_file_on_another_computer(farm: Farm, tmp_path: Path):
    there = tmp_path / "there"
    there.mkdir()
    (farm.tmp / "config" / "settings.toml").write_text('home = "me@home"\n')
    env = {"HOME": str(there)}
    r = farm.dibs("install-home", env=env)
    assert r.returncode == 0, r.stderr
    r = farm.dibs("install-on", "me@other", env=env)
    assert r.returncode == 0, r.stderr
    assert (there / ".config/herdr-dibs/settings.toml").read_text() == 'home = "me@home"\n'
    assert (there / ".claude/skills/herdr-dibs/SKILL.md").is_file()
    clean = farm.env | env | {"DIBS_CONFIG": str(there / "no-settings")}  # alone, it shares just this computer
    command = [sys.executable, str(there / ".local/bin/dibs"), "run", "--wait", "1s", "--mem", "0", "--cores", "0.1", "--"]
    r = subprocess.run([*command, "echo", "hi"], env=clean, capture_output=True, text=True, timeout=30)  # fmt: skip
    assert r.stdout == "hi\n" or "busy" in r.stderr


FAKE_APP = """#!/bin/sh
case "$1 $2" in
  "status ") echo "{\\"layout\\": \\"$(cat "$HERDR_APP_HOME/shown")\\"}" ;;
  "do layout.clone") cd "$HERDR_APP_HOME"; cp layouts/main.json layouts/main-dibs.json; echo main-dibs > shown ;;
  *) exit 1 ;;
esac
"""


def test_the_row_goes_into_a_clone_and_out_again(farm: Farm, tmp_path: Path):
    app = tmp_path / "app"
    (app / "layouts").mkdir(parents=True)
    (app / "herdr-app").write_text(FAKE_APP)
    (app / "herdr-app").chmod(0o755)
    (app / "shown").write_text("main\n")
    layout = {"id": "root", "children": [{"id": "sidebar", "children": [{"id": "agents"}, {"id": "sidebar-footer"}]}, {"id": "work"}]}
    (app / "layouts" / "main.json").write_text(json.dumps(layout))
    env = {"HERDR_APP_HOME": str(app), "PATH": f"{app}:{os.environ['PATH']}"}

    def read(name: str) -> dict:
        return json.loads((app / "layouts" / f"{name}.json").read_text())

    for _ in range(2):
        r = farm.dibs("install-app-mod", "--row", env=env)
        assert r.returncode == 0, r.stderr
        assert [c["id"] for c in read("main-dibs")["children"][0]["children"]] == ["agents", "dibs-row", "sidebar-footer"]
    assert read("main") == layout and (app / "mods/herdr-dibs/main.js").is_file()
    farm.dibs("install-app-mod", "--uninstall", env=env)
    assert read("main-dibs") == layout and not (app / "mods/herdr-dibs").exists()


def test_the_skill_is_linked_and_nothing_of_others_is_touched(farm: Farm, tmp_path: Path):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".local/bin").mkdir(parents=True)
    (home / ".local/bin/dibs").write_text("someone else's")
    env = {"HOME": str(home)}
    out = farm.dibs("install-skill", env=env).stdout
    assert "something else is there" in out and (home / ".claude/skills/herdr-dibs/SKILL.md").is_file()
    farm.dibs("install-skill", "--uninstall", env=env)
    assert (home / ".local/bin/dibs").read_text() == "someone else's" and not os.path.lexists(home / ".claude/skills/herdr-dibs")


def test_add_and_doctor(farm: Farm, tmp_path: Path):
    farm.settings("")
    r = farm.dibs("add", "me@big")
    assert "added big: 16 cores, 64 GB, graphics card" in r.stdout, r.stderr
    assert 'max = { browser = 3, ai = 1 }' in (farm.tmp / "config/settings.toml").read_text()
    assert farm.dibs("add", "me@big").returncode == 64
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "run.sh").write_text("dibs run --on big -- make\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    r = farm.dibs("add", "me@small")
    r = farm.dibs("doctor", cwd=repo)
    assert r.returncode == 1 and "run.sh contains the name 'big' from your settings" in r.stdout


def test_help_names_every_command():
    r = subprocess.run([*DIBS, "--help"], capture_output=True, text=True, timeout=10)
    assert all(word in r.stdout for word in ("run", "hold", "status", "install-app-mod")) and "_home" not in r.stdout


def test_the_command_is_a_copy_and_replaces_an_older_one(farm: Farm, tmp_path: Path):
    home = tmp_path / "home"
    dest = home / ".local/bin/dibs"
    env = {"HOME": str(home)}
    for _ in range(2):
        assert f"installed {dest}" in farm.dibs("install-skill", env=env).stdout
    assert not dest.is_symlink() and subprocess.run([dest, "--version"], capture_output=True).returncode == 0
    assert len(list((home / ".local/lib/herdr-dibs").iterdir())) == 1
    farm.dibs("install-skill", "--uninstall", env=env)
    assert not dest.exists() and not (home / ".local/lib/herdr-dibs").exists()


def test_an_update_never_touches_a_version_that_is_being_read(farm: Farm, tmp_path: Path):
    """With one file that was replaced, a job that started at that moment failed: bad local file header."""
    home = tmp_path / "home"
    farm.dibs("install-skill", env={"HOME": str(home)})
    versions = home / ".local/lib/herdr-dibs"
    old, older = versions / "dibs-000000000000.pyz", versions / "dibs-111111111111.pyz"
    old.write_text("a version of a moment ago")
    older.write_text("a version of last week")
    os.utime(older, (1, 1))
    farm.dibs("install-skill", env={"HOME": str(home)})
    assert old.read_text() == "a version of a moment ago" and not older.exists()
    moved = {**os.environ, "HOME": str(tmp_path / "another")}  # a job may have another home folder
    assert subprocess.run([home / ".local/bin/dibs", "--version"], env=moved, capture_output=True).returncode == 0


def test_starting_while_updates_come_in(farm: Farm, tmp_path: Path):
    home = tmp_path / "home"
    farm.dibs("install-skill", env={"HOME": str(home)})
    update = farm.start("install-skill", env={"HOME": str(home)})
    codes = []
    while update.poll() is None or len(codes) < 5:
        codes.append(subprocess.run([home / ".local/bin/dibs", "--version"], capture_output=True).returncode)
    assert set(codes) == {0} and update.returncode == 0


def test_a_new_user_gets_help_and_hears_that_there_is_no_agent_yet(farm: Farm, tmp_path: Path):
    new = tmp_path / "new"
    new.mkdir()
    r = farm.dibs()
    assert r.returncode == 0 and "COMMAND" in r.stdout and "status" in r.stdout
    r = farm.dibs("install-skill", env={"HOME": str(new)})
    assert r.returncode == 0 and "no agent was found to teach" in r.stdout and "~/.claude" in r.stdout
    (new / ".claude").mkdir()
    r = farm.dibs("install-skill", env={"HOME": str(new)})
    assert "no agent" not in r.stdout and (new / ".claude/skills/herdr-dibs/SKILL.md").is_file()


def test_a_job_that_waits_loads_no_large_parts_of_python():
    """Some fifty of them can wait at once, each with a program here and one on the home."""
    heavy = {"inspect", "logging", "statistics", "dataclasses", "decimal", "zipfile", "tarfile", "tempfile", "asyncio"}
    for part in ("cli", "home"):
        code = f"import sys; sys.path.insert(0, 'src'); import herdr_dibs.{part}; print(*sys.modules)"
        r = subprocess.run([sys.executable, "-c", code], cwd=Path(DIBS[1]).parents[1], capture_output=True, text=True, timeout=20)
        assert r.returncode == 0 and not heavy.intersection(r.stdout.split()), heavy.intersection(r.stdout.split())


def test_an_update_keeps_the_version_that_was_in_use_and_that_of_the_other_program(farm: Farm, tmp_path: Path):
    """The age of a file says when it was installed, not when it was used last."""
    there = tmp_path / "there"
    versions, long_ago = there / ".local/lib/herdr-dibs", time.time() - 30 * 86400
    versions.mkdir(parents=True)
    used = {".local/bin/dibs": "dibs-000000000000.pyz", ".local/share/herdr-dibs/dibs.pyz": "dibs-111111111111.pyz"}
    for name in (*used.values(), "dibs-222222222222.pyz"):
        (versions / name).write_text("")
        os.utime(versions / name, (long_ago, long_ago))
    for place, name in used.items():
        (there / place).parent.mkdir(parents=True, exist_ok=True)
        (there / place).write_text(f"# herdr_dibs/\nsys.path.insert(0, '../lib/herdr-dibs/{name}')\n")
    r = farm.dibs("install-skill", env={"HOME": str(there)})
    assert r.returncode == 0, r.stderr
    left = {p.name for p in versions.iterdir()}
    assert set(used.values()) <= left and "dibs-222222222222.pyz" not in left and len(left) == 3
    farm.dibs("install-skill", "--uninstall", env={"HOME": str(there)})
    assert not (there / ".local/bin/dibs").exists() and (versions / used[".local/share/herdr-dibs/dibs.pyz"]).exists()
