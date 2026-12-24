"""One key in the person's own files: only our lines change, and a copy stays."""

from __future__ import annotations

import json
import tomllib

import pytest

from herdr_dibs import keys
from herdr_dibs.model import DibsError

OWN = '# mine\n[ui]\ntheme = "dark"\n\n[[keys.command]]\nkey = "prefix+m"\ncommand = "other.open"\n'


def test_terminal_key_comes_and_goes(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(OWN)
    keys.terminal_key(path, "prefix+u", False)
    found = tomllib.loads(path.read_text())
    assert [c["key"] for c in found["keys"]["command"]] == ["prefix+m", "prefix+u"] and found["ui"] == {"theme": "dark"}
    keys.terminal_key(path, "prefix+y", False)  # another key replaces ours
    assert [c["key"] for c in tomllib.loads(path.read_text())["keys"]["command"]] == ["prefix+m", "prefix+y"]
    keys.terminal_key(path, "", True)
    assert path.read_text() == OWN


def test_a_used_key_is_refused_and_nothing_changes(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(OWN)
    with pytest.raises(DibsError, match="already used"):
        keys.terminal_key(path, "prefix+m", False)
    assert path.read_text() == OWN and len(list(tmp_path.iterdir())) == 1


def test_a_link_stays_a_link(tmp_path):
    real, path = tmp_path / "dotfiles.toml", tmp_path / "config.toml"
    real.write_text(OWN)
    path.symlink_to(real)
    keys.terminal_key(path, "prefix+u", False)
    assert path.is_symlink() and "prefix+u" in real.read_text()


def test_app_key_comes_and_goes(tmp_path):
    path = tmp_path / "keys.json"
    path.write_text(json.dumps({"global": {"alt-1": "tab.select:1"}, "terminal": {}}))
    keys.app_key(path, "ctrl-shift-u", False)
    keys.app_key(path, "ctrl-shift-y", False)
    assert json.loads(path.read_text())["global"] == {"alt-1": "tab.select:1", "ctrl-shift-y": keys.APP_ACTION}
    with pytest.raises(DibsError, match="already used"):
        keys.app_key(path, "alt-1", False)
    keys.app_key(path, "", True)
    assert json.loads(path.read_text()) == {"global": {"alt-1": "tab.select:1"}, "terminal": {}}
