from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from herdr_dibs.model import DibsError, clock, gigabytes, seconds
from herdr_dibs.settings import PROJECT_FILE, Settings, project_file, project_of


def test_amounts():
    assert (seconds("1h30m"), seconds("90s"), seconds("15m"), seconds(20)) == (5400, 90, 900, 20)
    assert (gigabytes("24G"), gigabytes("512M"), gigabytes(3)) == (24, 0.5, 3)
    assert (clock(65), clock(3700)) == ("1:05", "1h01m")
    for bad in ("", "soon", "-3"):
        with pytest.raises(DibsError):
            seconds(bad)


@pytest.mark.parametrize("text", [
    'home = "me@big"', '[machines.big]\nssh = "me@big"', '[kinds.build]\non = "big"', '[kinds.build]\nssh = "me@big"',
    '[kinds.build]\nneeds = ["me@big"]', '[kinds.build]\nneeds = ["192.0.2.7"]', '[kinds.build]\npassword = "x"',
])  # fmt: skip
def test_a_committed_file_that_says_where_is_refused(tmp_path: Path, text: str):
    (tmp_path / PROJECT_FILE).write_text(text)
    with pytest.raises(DibsError, match="never in this file"):
        project_file(tmp_path)


def test_a_committed_file_says_what_is_needed(tmp_path: Path):
    text = '[kinds.slicer]\nabout = "The slicer"\nbase = "build"\ncores = 8\nmem = "16G"\nneeds = ["nvidia"]\n'
    (tmp_path / PROJECT_FILE).write_text(text)
    assert project_file(tmp_path)["kinds"] == {"slicer": {"base": "build", "cores": 8, "mem": 16, "needs": ["nvidia"]}}


def test_worktrees_belong_to_their_repository(tmp_path: Path):
    def git(*args: str) -> None:
        subprocess.run(["git", "-c", "user.name=a", "-c", "user.email=a@example.org", *args], check=True, capture_output=True)

    repo, tree = tmp_path / "thing", tmp_path / "elsewhere"
    git("init", str(repo))
    git("-C", str(repo), "commit", "--allow-empty", "-m", "x")
    git("-C", str(repo), "worktree", "add", str(tree))
    assert project_of(tree) == ("thing", tree)
    assert project_of(tmp_path, str(repo / "script.sh"))[0] == "thing"
    assert project_of(tmp_path) == (tmp_path.name, None)


def test_a_hidden_git_folder_gives_a_plain_name(tmp_path: Path):
    tree = tmp_path / "checkout"
    subprocess.run(["git", "init", "-q", f"--separate-git-dir={tmp_path / '.thing.git'}", str(tree)], check=True)
    assert project_of(tree) == ("thing", tree)


def test_wrong_settings_are_named():
    with pytest.raises(DibsError, match=r"machines\.big: unknown key 'colour'"):
        Settings({"machines": {"big": {"colour": "red"}}})
    assert list(Settings({}).machines)  # without settings, this computer is the only machine
