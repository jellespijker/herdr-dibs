from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from conftest import Farm


@pytest.fixture
def game(tmp_path: Path) -> Path:
    game = tmp_path / "game"
    (game / "src").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(game)], check=True)
    (game / ".gitignore").write_text("*.secret\n!open.secret\nbuild/\n")
    for name, text in (("a b.txt", "one"), ("src/new.js", "not committed"), ("x.secret", "no"), ("open.secret", "yes")):
        (game / name).write_text(text)
    (game / "big.bin").write_bytes(os.urandom(300000))
    (game / "build").mkdir()
    (game / "build/out").write_text("no")
    (game / "build/needed[1]").write_text("yes")
    return game


def run(farm: Farm, game: Path, script: str) -> subprocess.CompletedProcess:
    """The copy goes to a made-up machine whose home folder is another one than ours."""
    return farm.dibs("run", "--on", "big", "--", "sh", "-c", script, cwd=game, env={"HOME": str(farm.tmp / "home")})


def test_only_what_changed_is_sent_and_every_job_has_its_own(farm: Farm, game: Path):
    dibs = "python3 " + str(Path(__file__).parents[1] / "bin/dibs")
    (farm.tmp / "home").mkdir()
    look = f"{dibs} copy --to sources/game && cd ~/$DIBS_DIR/sources/game && find . -type f | LC_ALL=C sort | tr '\\n' ' '"
    first = run(farm, game, look)
    assert first.stdout == "./.gitignore ./a b.txt ./big.bin ./open.secret ./src/new.js ", first.stderr
    assert "sent 0.3 MB" in first.stderr
    kept = farm.tmp / "home/.cache/herdr-dibs/copies/game"
    assert (kept / "big.bin").is_file() and not list((farm.tmp / "home/.cache/herdr-dibs/jobs").iterdir())
    (game / "a b.txt").write_text("two")
    (game / "src/new.js").unlink()
    second = run(farm, game, f"{dibs} copy && cat ~/$DIBS_DIR/a*; ls ~/$DIBS_DIR/src; echo spoilt > ~/$DIBS_DIR/big.bin")
    assert second.stdout == "two" and "sent 0.0 MB" in second.stderr
    assert (kept / "big.bin").read_bytes() == (game / "big.bin").read_bytes()  # what a job does to its own copy stays there


def test_leaving_out_and_taking_along(farm: Farm, game: Path):
    dibs = "python3 " + str(Path(__file__).parents[1] / "bin/dibs")
    (farm.tmp / "home").mkdir()
    r = run(farm, game, f"{dibs} copy --exclude '*.bin' --all && cd ~/$DIBS_DIR && find . -type f | LC_ALL=C sort | tr '\\n' ' '")
    assert r.stdout == "./.gitignore ./a b.txt ./build/needed[1] ./build/out ./open.secret ./src/new.js ./x.secret ", r.stderr


def test_a_machine_that_is_gone_and_wrong_use(farm: Farm, game: Path):
    dibs = "python3 " + str(Path(__file__).parents[1] / "bin/dibs")
    r = run(farm, game, f"touch {farm.tmp}/down-me@big; {dibs} copy; echo $?; rm {farm.tmp}/down-me@big")
    assert r.stdout == "75\n" and "cannot be reached" in r.stderr
    assert "a folder inside" in run(farm, game, f"{dibs} copy --to ../x").stderr
    assert "works inside a job" in farm.dibs("copy", cwd=game).stderr


def test_what_git_ignores_never_stays_on_the_machine(farm: Farm, game: Path):
    dibs = "python3 " + str(Path(__file__).parents[1] / "bin/dibs")
    (farm.tmp / "home").mkdir()
    kept = farm.tmp / "home/.cache/herdr-dibs/copies/game"
    (game / ".env").write_text("TOKEN=not-ignored-yet")
    run(farm, game, f"{dibs} copy")
    assert (kept / ".env").is_file()
    with (game / ".gitignore").open("a") as f:
        f.write(".env\n.npmrc\n")
    (game / ".npmrc").write_text("token")
    r = run(farm, game, f"{dibs} copy; ls -A ~/$DIBS_DIR")
    assert ".npmrc" not in r.stdout and "git ignores them: .env, .npmrc, x.secret. If the job needs one: --include .env" in r.stderr
    assert not (kept / ".env").exists() and "not-ignored-yet" not in r.stderr
    (game / ".herdr-dibs.toml").write_text("[copy]\ninclude = [\".env\", \".npmrc\", \"build/\"]\nexclude = [\"*.bin\"]\n")
    r = run(farm, game, f"{dibs} copy; cd ~/$DIBS_DIR; cat .env .npmrc build/out; ls")
    assert r.stdout.startswith("TOKEN=not-ignored-yettokenno") and "big.bin" not in r.stdout, r.stderr
    assert "ignores them: x.secret." in r.stderr
    assert not any((kept / n).exists() for n in (".env", ".npmrc", "build", "x.secret"))
    assert (kept.parents[1].stat().st_mode & 0o777) == 0o700
    (game / ".herdr-dibs.toml").write_text("[copy]\ninclude = \".env\"\n")
    assert "must be a list" in run(farm, game, f"{dibs} copy").stderr
