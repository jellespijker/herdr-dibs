# herdr-dibs

**One fair line for your computers and devices.** Several coding agents, scripts and timers want the same machines at the same
time: a test suite, a build, five headless browsers, a batch of AI pictures, a printer. Put `dibs run` in front of a command. It
waits for a place, runs on a machine that has room, and gives the place back, also when it is killed.

For [Herdr](https://herdr.dev), in the desktop app and in the terminal version. The command works without Herdr too.

![The panel: which machine does what, who waits and why](docs/panel.svg)

```sh
dibs run --kind build --on here --label "app" -- sh -c 'make -j"$DIBS_CORES"'
```

- **No server.** The line is kept by one of your own computers, the *home*, and the others reach it over ssh. With no settings
  at all, it is a line for the computer you are on.
- **Fair.** Projects take turns, however many jobs one of them sends. A large job that waits long gets a machine kept free, and
  short jobs fill that machine until the large one can start.
- **Made for agents.** A skill teaches Claude Code, Antigravity and others when to ask, how to wait, and to agree with each other
  before one of them goes first. You see which agent sent what.
- **Survives a bad network.** `dibs there` runs a script on the other machine on its own. When the connection comes back, you
  get the rest of the output and the exit code.
- **It measures.** Every job shows how long it took, and which cores and memory it used. `dibs advice` says where work runs
  fastest and which jobs ask for too much or too little. A job that asks for far too many cores hears it while it waits, and
  keeps the time it has waited when it is started again with fewer.
- **Private by design.** A project commits *what a job needs*, never the name of a machine. `dibs` refuses a committed file with
  an address or a login. Your machines are in a settings file of your own. It never stores a password or key: ssh logs in.

`dibs` is for one person with one or more computers. It does not protect a machine against others, and it cannot stop work that
does not ask; it shows such work as load, and starts less beside it.

## What it needs

Linux, Python 3.11 or later, and for more than one computer `ssh` with keys, `rsync` and `git`. No Python packages. The other
machines need only a shell, `ssh` and `rsync`. It reads the load of graphics cards from NVIDIA, AMD and Intel.
macOS does not work yet: `dibs` reads from `/proc` how busy a machine is and which processes belong to a job.

## Install

In Herdr's terminal version:

```sh
herdr plugin install jellespijker/herdr-dibs
```

Then choose from the action menu: *install the command and teach the agents*, and *add a key* (`prefix+u` opens the panel).

For the Herdr app, or without Herdr:

```sh
git clone https://github.com/jellespijker/herdr-dibs ~/.local/share/herdr-dibs
cd ~/.local/share/herdr-dibs
bin/dibs install-skill            # the command in ~/.local/bin, and the skill for your agents
bin/dibs install-app-mod --row    # the panel, and a small row above the sidebar footer
bin/dibs setup-keys               # ctrl-shift-u in the app
```

All of it can be undone: `install-skill --uninstall`, `install-app-mod --uninstall`, `setup-keys --remove`.

## More than one computer

1. On the computer that will be the home (one that is always on, or the one you work on), add the machines by their ssh name:

   ```sh
   dibs add me@workshop
   dibs add me@attic
   dibs doctor
   ```

2. Do jobs also start on other computers? Give the home a name that all of them can reach, and point them to it:

   ```sh
   # on your laptop, in ~/.config/herdr-dibs/settings.toml
   home = "me@workshop"
   ```

   ```sh
   dibs install-home            # puts the program on the home
   dibs install-on me@desk      # the command and the skill on another computer that starts jobs
   ```

   Use a name with one meaning. With Tailscale, a short name can also exist at your router, and then ssh now and then ends up
   at the other address and is refused: the full name (`workshop.your-net.ts.net`) prevents that.

The home's `~/.config/herdr-dibs/settings.toml` holds everything about your machines:

```toml
[machines.workshop]
ssh = "me@workshop"
cores = 16
keep = 4                                # never given away: for you
labels = ["nvidia"]
max = { browser = 5, build = 1, ai = 1 }

[machines.laptop]
ssh = "me@laptop"
by_request = true                       # only for jobs that say --here-too, at the lowest priority, with limits
never = ["ai", "time"]

[devices.printer-one]
labels = ["printer"]
address = "192.0.2.7"

[kinds.browser]
cores = 2                               # what a browser job is told it may use
idle = 1                                # what new work mostly leaves unused: not counted
vram = "0.8G"                           # graphics memory of a browser job that does not say --vram; 0.3G without this line

[projects]
sky-game = ["sky-game", "sky-game-*"]   # these folders take one turn together; * stands for anything
```

## In a script

```bash
#!/usr/bin/env bash
[ -n "${DIBS_JOB:-}" ] || exec dibs run --kind node --label "rules" -- "$0" "$@"
dibs copy || exit                      # sends what changed since the last time
dibs there 'node test/rules.mjs'       # runs on the machine that dibs chose, and goes on when the network fails
code=$?
dibs fetch out                         # brings the results back
exit $code
```

| Kind | For | Takes |
|---|---|---|
| `node` | unit tests, simulations | 1 core, or `--cores 4` |
| `build` | compiling | 6 cores; goes back to the machine with the earlier build |
| `browser` | headless browsers | 3 cores and a graphics card |
| `ai` | a ComfyUI or Ollama batch | the graphics card |
| `time` | measuring speed | a whole quiet machine |
| `play` | a play test on a handheld | the whole handheld, while nobody plays on it |

That is what the first jobs of a project count for. After its first run, a job with the same label counts for the cores and the
memory that it really used, and new work for somewhat more than similar work used; never for more cores than it asks. So more
jobs run at once, and a machine that is not used stays free for others.

On a computer with `by_request`, all jobs together use no more cores than `cores` minus `keep`, whatever they ask for, and each
job has a limit on memory and on processes. This needs systemd.

Graphics memory: new work counts for its `--vram`, or for the `vram` of its kind. On an nvidia card `dibs` sees what each job
takes. After three runs with the same label a job counts for the most it took in its last five, and a fifth more, but never for
less than its own `--vram`. A page with 3D pictures often takes 0.8 to 1.5 GB; when a card is full, pages lose their picture.

A project changes these or adds its own in a committed `.herdr-dibs.toml`. The [skill](skills/herdr-dibs/SKILL.md) explains
everything a script can use: the variables, the exit codes, devices, quiet and urgent work.

## Commands

| Command | Does |
|---|---|
| `dibs run [options] -- command` | waits for a place and runs it |
| `dibs copy`, `there`, `fetch` | inside a job: bring files, run there, bring results back |
| `dibs hold --needs printer --for 6h` | keeps a device after the command has ended; `dibs release` gives it back |
| `dibs status`, `dibs tui`, `dibs open` | who runs what: as text, as a panel in this terminal, in Herdr |
| `dibs urgent ID "why"` | lets a waiting job go first, with a reason that everybody sees |
| `dibs front ID`, `dibs end ID`, `dibs off NAME`, `dibs on NAME` | for you: move, end, pause and resume |
| `dibs advice` | where work runs best, from what was measured |
| `dibs doctor` | checks the home, the machines and this project |

## More

- [Glossary](GLOSSARY.md): the words used here.
- [Decisions](docs/adr): why there is no server, what happens when the home is away, why a project never names a machine.
- Development: `uv sync`, `uv run pytest`, `uv run ruff check .`

MIT licence.
