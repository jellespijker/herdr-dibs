"""Where the command begins. On the home one small program runs for each job in line: it loads only what it needs."""

import sys


def main() -> int:
    if sys.argv[1:] == ["_home"]:
        from .home import main as home

        return home()
    from .cli import main as cli

    return cli()
