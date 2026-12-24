"""The `dibs` command."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import socket
import subprocess
import sys
from pathlib import Path

from . import __version__, client, install, keys, view
from .agent import agent
from .model import EXIT_NO_HOME, KINDS, NAME, DibsError, amounts, seconds
from .remote import probe
from .settings import PROJECT_FILE, config_dir, home_name, known_devices, project_file, project_of, read_toml, remember_devices

# Folders that say nothing about the project. Jobs of several projects would share one turn, or one project would get two.
NO_NAMES = {"bin", "build", "check", "checks", "scratch", "scratchpad", "script", "scripts", "src", "temp", "test", "tests", "tmp", "tools"}


def cores(value: str) -> object:
    return "all" if value == "all" else float(value) if "." in value else int(value)


def add_needs(p: argparse.ArgumentParser) -> None:
    p.add_argument("--needs", action="append", default=[], metavar="LABEL", help="a general label a machine or device must have")
    p.add_argument("--on", action="append", default=[], metavar="NAME",
                   help='one of your machines or devices, or "here"; repeat for a choice of machines')
    p.add_argument("--wait", type=str, metavar="TIME", help="how long to wait for a place, such as 10m (at least 10 s)")
    p.add_argument("--label", default="", help="a short name for the panel")
    p.add_argument("--project", default=os.environ.get("DIBS_PROJECT", ""), help="whose turn it is; normally the git repository")


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="dibs", description="Share your computers and devices between all your scripts, agents and timers.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="op", required=True, metavar="COMMAND")

    run = sub.add_parser("run", help="wait for a place, run a command, give the place back", usage="dibs run [options] -- command ...")
    run.add_argument("--kind", default="", help=f"a preset: {', '.join(KINDS)}, or one from {PROJECT_FILE}")
    add_needs(run)
    run.add_argument("--when-quiet", action="store_true", help="lowest priority: start only when nobody else waits for that machine")
    run.add_argument("--urgent", default="", metavar="WHY", help="go before the ordinary jobs; first agree on it with the other agents")
    run.add_argument("--here-too", action="store_true", help="this computer will do as well, for a command that can run without ssh")
    run.add_argument("--cores", type=cores, help='a number, or "all"')
    run.add_argument("--mem", metavar="SIZE", help="memory, such as 24G")
    run.add_argument("--vram", metavar="SIZE", help="graphics memory")
    run.add_argument("--card", action="store_true", default=None, help="needs a graphics card")
    run.add_argument("--alone", action="store_true", default=None, help="needs the machine to itself")
    run.add_argument("--overdue", metavar="TIME", help="after this it is shown as overdue; it is never ended for it")
    run.add_argument("--hold", default="", metavar="ID", help="use a device that this hold keeps")
    run.add_argument("--full-code", type=int, metavar="CODE", help="exit code when there is no place in time (76)")
    run.add_argument("--even-if-offline", action="store_true", help="use a device although the home cannot be reached")
    run.add_argument("command", nargs=argparse.REMAINDER)

    copy = sub.add_parser("copy", help="inside a job: bring a folder to its machine, sending only what changed")
    copy.add_argument("folder", nargs="?", default=".")
    copy.add_argument("--to", default="", metavar="FOLDER", help="where in $DIBS_DIR (directly in it)")
    copy.add_argument("--exclude", action="append", default=[], metavar="PATTERN", help="also leave this out, as in rsync")
    copy.add_argument("--include", action="append", default=[], metavar="PATTERN", help="take this along although git ignores it")
    copy.add_argument("--all", action="store_true", help="take along everything that git ignores")
    there = sub.add_parser("there", help="inside a job: run a script on its machine, which goes on when the network fails")
    there.add_argument("script", nargs=argparse.REMAINDER, metavar="SCRIPT", help="one text, as for sh -c; - reads it from stdin")
    fetch = sub.add_parser("fetch", help="inside a job: bring results back from its machine, also after a broken connection")
    fetch.add_argument("source", metavar="FOLDER", help="a file or folder in $DIBS_DIR")
    fetch.add_argument("to", nargs="?", default="", help="where to put it here (the same name)")
    hold = sub.add_parser("hold", help="keep a device after the command has ended, such as for a print")
    add_needs(hold)
    hold.add_argument("--for", dest="time", required=True, metavar="TIME", help="how long, such as 6h")
    release = sub.add_parser("release", help="give a held device back early")
    release.add_argument("id", help="the hold or the device")

    st = sub.add_parser("status", help="what runs, who waits, what went wrong")
    st.add_argument("--json", action="store_true")
    st.add_argument("--no-look", action="store_true", help="do not measure the machines")
    sub.add_parser("tui", help="the same as a panel in this terminal, with keys and the mouse")
    show = sub.add_parser("open", help="open the panel in Herdr")
    show.add_argument("--as", dest="place", choices=("popup", "tab", "split"), default="popup")
    for name, text in (("on", "take machines or devices into use again"), ("off", "give them no new jobs")):
        sub.add_parser(name, help=text).add_argument("names", nargs="+")
    for name, text in (("front", "move a waiting job to the front (for people, not for agents)"), ("end", "end a job")):
        sub.add_parser(name, help=text).add_argument("id")
    urgent = sub.add_parser("urgent", help="let your waiting job go before the ordinary ones; without WHY: shows whom to ask")
    urgent.add_argument("id")
    urgent.add_argument("why", nargs="?", default="", help="the reason and who agreed; everybody sees it")
    urgent.add_argument("--off", action="store_true", help="make it an ordinary job again")
    sub.add_parser("seen", help="mark the failures as seen")

    tell = sub.add_parser("advice", help="what the finished jobs say about where work runs best")
    tell.add_argument("--json", action="store_true")
    tell.add_argument("--days", type=float, default=30.0, help="how far back to look (30)")

    add = sub.add_parser("add", help="add a machine to your settings (run this on the home)")
    add.add_argument("ssh", help="its ssh name")
    add.add_argument("--name", default="", help="what to call it")
    doctor = sub.add_parser("doctor", help="check the home, the settings and this project")
    doctor.add_argument("--notify", action="store_true", help=argparse.SUPPRESS)
    install.add_commands(sub)
    keys.add_command(sub)
    sub.add_parser("_home")
    guard = sub.add_parser("_guard")
    guard.add_argument("job")
    guard.add_argument("host")
    sub.add_parser("_finish").add_argument("news")
    return p


def make_job(args: argparse.Namespace, command: str) -> dict:
    cwd = Path.cwd()
    project, top = project_of(cwd, command)
    own = project_file(top)
    if top is None and not args.project and project.lower() in NO_NAMES:
        client.say(f"this job counts as a project called {project!r}, because its folder is not in git. Projects take turns, so "
                   "say whose turn it is: --project NAME")  # fmt: skip
    kind = getattr(args, "kind", "")
    chain, base = {}, kind
    kinds = own.get("kinds", {})
    seen = set()
    while base in kinds:
        if base in seen:
            raise DibsError(f"{PROJECT_FILE}: the kinds {', '.join(sorted(seen))} build on each other in a circle")
        seen.add(base)
        chain = {**{k: v for k, v in kinds[base].items() if k != "base"}, **chain}
        if base == kinds[base]["base"]:
            break  # a built-in kind with other amounts
        base = kinds[base]["base"]
    asked = {k: getattr(args, k, None) for k in ("cores", "mem", "vram", "card", "alone", "wait", "overdue")}
    asked = amounts({k: v for k, v in asked.items() if v is not None}, "command line")
    if getattr(args, "when_quiet", False):
        asked.setdefault("wait", 43200.0)  # a quiet moment may be hours away
    if args.needs:
        asked["needs"] = amounts({"needs": args.needs}, "command line")["needs"]
    return {
        "project": args.project or own.get("project") or project, "label": args.label[:60], "kind": kind,
        "base": base or "node", "file": chain, "asked": asked, "on": args.on, "checkout": client.folder_key(top),
        "urgent": " ".join(getattr(args, "urgent", "").split()), "agent": agent(),
        "using": getattr(args, "hold", ""), "here_too": getattr(args, "here_too", False),
        "spare": getattr(args, "when_quiet", False),
    }  # fmt: skip


def needs_device(job: dict) -> bool:
    """When this computer has never heard from the home, every label may be a device."""
    needs = {*job["file"].get("needs", []), *job["asked"].get("needs", [])}
    known = known_devices()
    return bool(needs) if known is None else bool((needs | set(job["on"])) & set(known))


def cmd_run(args: argparse.Namespace) -> int:
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        raise DibsError("what should it run? dibs run --kind node -- command ...")
    job = make_job(args, command[0])
    device = needs_device(job)
    if os.environ.get("DIBS_JOB"):
        return client.inside(command, device)
    return client.Run(job, command, args.full_code, args.even_if_offline, device, pinned=len(job["on"]) == 1).run()


def cmd_copy(args: argparse.Namespace) -> int:
    from .copy import copy

    for line in copy(args.folder, args.to, args.exclude, args.include, args.all):
        client.say(line)
    return 0


def cmd_there(args: argparse.Namespace) -> int:
    from .there import there

    words = args.script[1:] if args.script[:1] == ["--"] else args.script
    if not words:
        raise DibsError("what should run there? dibs there 'cd app && make'")
    return there(sys.stdin.read() if words == ["-"] else words[0] if len(words) == 1 else shlex.join(words))


def cmd_fetch(args: argparse.Namespace) -> int:
    from .there import fetch

    client.say(fetch(args.source, args.to))
    return 0


def cmd_hold(args: argparse.Namespace) -> int:
    job = {**make_job(args, ""), "hold": seconds(args.time)}
    if not args.on and not args.needs:
        raise DibsError("hold what? dibs hold --needs printer --for 6h")
    return client.Hold(job).run()


def cmd_status(args: argparse.Namespace) -> int:
    state = client.status(look=not args.no_look)
    print(json.dumps(state) if args.json else view.text(state))
    return 0


def cmd_tui(_args: argparse.Namespace) -> int:
    from . import tui

    return tui.run()


def cmd_open(args: argparse.Namespace) -> int:
    """The terminal version of Herdr when we run in it, else the window of the Herdr app."""
    herdr = os.environ.get("HERDR_BIN_PATH") or "herdr"
    tries = [[herdr, "plugin", "pane", "open", "--plugin", "herdr-dibs", "--entrypoint", args.place]]
    if not os.environ.get("HERDR_PLUGIN_ID") and not os.environ.get("HERDR_PANE_ID"):
        tries.insert(0, ["herdr-app", "do", "mod.open", json.dumps({"name": "herdr-dibs"})])
    for command in tries:
        try:
            if subprocess.run(command, capture_output=True, timeout=15).returncode == 0:
                return 0
        except (OSError, subprocess.TimeoutExpired):
            continue
    raise DibsError("no Herdr window could be reached; in any terminal: dibs tui")


def cmd_urgent(args: argparse.Namespace) -> int:
    why = " ".join(args.why.split())
    if why and args.off:
        raise DibsError("give a reason or --off, not both")
    if why or args.off:
        client.ask(op="urgent", id=args.id, why=why)
        return 0
    print(view.whom_to_ask(client.status(look=False), args.id))
    return 0


def cmd_advice(args: argparse.Namespace) -> int:
    found = client.ask(op="advice", days=args.days)
    print(json.dumps(found) if args.json else view.advice(found))
    return 0


def cmd_add(args: argparse.Namespace) -> int:
    if home_name():
        raise DibsError(f"your home is {home_name()}: its settings are kept there, so run dibs add on it")
    name = args.name or args.ssh.rsplit("@", 1)[-1].split(".")[0]
    path = config_dir() / "settings.toml"
    raw = read_toml(path)
    if not NAME.match(name) or name in raw.get("machines", {}):
        raise DibsError(f"{name!r} cannot be used as a name here; choose one with --name")
    if any(c in args.ssh for c in "\"\\\n") or args.ssh.startswith("-"):
        raise DibsError("that is not an ssh name")
    seen = probe({name: args.ssh})[name]
    if not seen:
        raise DibsError(f"{args.ssh} does not answer to: ssh -o BatchMode=yes {args.ssh}", EXIT_NO_HOME)
    lines = [f"\n[machines.{name}]", f'ssh = "{args.ssh}"', f'hostname = "{seen["hostname"]}"', f"cores = {seen['cores']}"]
    if seen["card"]:
        lines += ['labels = ["nvidia"]', "max = { browser = 3, ai = 1 }"]
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as f:
        f.write("\n".join(lines) + "\n")
    print(f"added {name}: {seen['cores']} cores, {seen['mem_total']:g} GB{', graphics card' if seen['card'] else ''}")
    print(f"Limits, labels and devices are in {path}")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    ok = True

    def line(good: bool, what: str, text: str) -> None:
        nonlocal ok
        ok = ok and good
        print(f"  [{'OK  ' if good else 'WARN'}] {what:<10} {text}")

    try:
        state = client.status(look=True)
        line(True, "home", f"{home_name() or 'this computer'}, dibs {state['version']}")
        for m in state["machines"]:
            line(bool(m["up"]) or m["off"], "machine", f"{m['name']}: {view.machine_text(m)}")
        names = {m["name"] for m in state["machines"]} | {d["name"] for d in state["devices"]}
        labels = {label for d in state["devices"] for label in d["labels"]}
        remember_devices(sorted(labels | {d["name"] for d in state["devices"]}))
    except (client.NoHome, DibsError) as err:
        line(False, "home", str(err))
        names = set()
    _, top = project_of(Path.cwd())
    try:
        project_file(top)
        line(True, "project", str(top or "not in a git repository"))
    except DibsError as err:
        line(False, "project", str(err))
    if top and names:
        found = committed_names(top, names - {socket.gethostname()} if len(names) == 1 else names)
        for path, name in found[:10]:
            line(False, "private", f"{path} contains the name {name!r} from your settings")
        if not found:
            line(True, "private", "no committed file contains a name from your settings")
    for what, good, text in install.checks():
        line(good, what, text)
    return 0 if ok else 1


def committed_names(top: Path, names: set[str]) -> list[tuple[str, str]]:
    found = []
    for name in sorted(names):
        r = subprocess.run(["git", "-C", str(top), "grep", "-lwIF", "-e", name], capture_output=True, text=True)
        found += [(path, name) for path in r.stdout.splitlines()]
    return found


def simple(args: argparse.Namespace) -> int:
    message = {"op": args.op}
    if args.op in ("on", "off"):
        message["names"] = args.names
    elif args.op != "seen":
        message["id"] = args.id
    client.ask(**message)
    return 0


def main(argv: list[str] | None = None) -> int:
    if not (sys.argv[1:] if argv is None else argv):
        parser().print_help()
        return 0
    args = parser().parse_args(argv)
    if args.op == "_home":
        from . import home

        return home.main()
    commands = {"run": cmd_run, "copy": cmd_copy, "there": cmd_there, "fetch": cmd_fetch, "hold": cmd_hold,
                "status": cmd_status, "tui": cmd_tui, "open": cmd_open,
                "setup-keys": keys.setup_keys, "urgent": cmd_urgent, "advice": cmd_advice, "add": cmd_add, "doctor": cmd_doctor}
    try:
        if args.op == "_finish":
            return client.finish(json.loads(args.news))
        if args.op == "_guard":
            return client.guard(args.job, args.host)
        if args.op in install.COMMANDS:
            return install.COMMANDS[args.op](args)
        return commands.get(args.op, simple)(args)
    except DibsError as err:
        client.say(str(err))
        return err.code
    except client.NoHome as err:
        client.say(f"the home cannot be reached: {err}")
        return EXIT_NO_HOME


