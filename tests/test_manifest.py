"""The manifest, the version and the commands belong together."""

from __future__ import annotations

import tomllib

from conftest import ROOT
from herdr_dibs import __version__
from herdr_dibs.cli import parser


def test_versions_are_the_same():
    plugin = tomllib.loads((ROOT / "herdr-plugin.toml").read_text())
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert plugin["version"] == project["project"]["version"] == __version__


def test_every_command_in_the_manifest_exists():
    plugin = tomllib.loads((ROOT / "herdr-plugin.toml").read_text())
    for entry in [*plugin["actions"], *plugin["panes"]]:
        assert entry["command"][0] == "bin/dibs"
        parser().parse_args(entry["command"][1:])
    assert {p["id"] for p in plugin["panes"]} == {"popup", "tab", "split"}
