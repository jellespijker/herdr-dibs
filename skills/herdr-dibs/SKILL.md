---
name: herdr-dibs
description: Take turns on shared computers and devices with `dibs`. Use BEFORE starting anything heavy or shared - a build, a test suite, a headless browser, a simulation, a frame-rate measurement, a ComfyUI or Ollama batch, or anything that uses a printer or other device - on this computer or over ssh, whenever `dibs` is installed. Also use it to see which machines are busy, who is waiting, why a job waits, or which machine is fastest for a job.
---

# dibs: whose turn is it?

Several agents, scripts and timers share this person's computers and devices. `dibs` keeps one line for all of them.
Put it in front of a heavy command:

```sh
dibs run --kind build -- make -j6
```

It waits for a place, runs the command, and gives the place back, also when the job is killed. Output and exit code stay
as they are. If the script already starts with `exec dibs run`, just run the script. A `dibs run` inside a job goes
straight through.

## Which kind

| Kind | For | Takes |
|---|---|---|
| `node` | rules, bots, simulations, unit tests | 1 core; say more with `--cores 8` or `--cores all` |
| `build` | compiling | 6 cores; goes back to the machine with the earlier build |
| `browser` | headless browsers, screenshots | 3 cores and a graphics card |
| `ai` | a ComfyUI or Ollama batch | the graphics card, one batch at a time |
| `time` | measuring frame rates or speed | a whole quiet machine |
| `play` | a play test on a handheld, as a player has it | the whole handheld, while nobody plays on it |

A project can have its own kinds in `.herdr-dibs.toml`. Light work (reading files, git, a test of a second or two) needs
no place.

## Where it runs

- `dibs` does not copy files or log in anywhere. It picks a machine and tells the command: `$DIBS_MACHINE` (name),
  `$DIBS_HOST` (ssh name; empty when it is this computer), `$DIBS_CORES`. The script does the copying and the ssh.
- A plain command such as `make` runs on this computer, so say `--on here`.
- Let `dibs` choose. `--on NAME` is only for before-and-after measurements that need the same machine, and for work that
  only one machine can do; a job that names a machine waits for it while others stand free. Use it on the command line only.
- In the ssh command, pass the job on: `ssh "$DIBS_HOST" "export DIBS_JOB=$DIBS_JOB; ..."`. Only then can `dibs` end it there
  and measure what it uses.
- Start no more parallel work than `$DIBS_CORES`: `make -j"$DIBS_CORES"`, as many browser pages or workers.
- A script that cannot reach its machine must exit 75; `dibs` then tries another one. Use 75 for nothing else.

## Which machine is best for it

Every job is measured by itself: how long it took and waited, and which cores and memory it used.

```sh
dibs advice          # where work runs fastest, which kinds get too many or too few cores, who waits for one machine
dibs advice --json   # the same for a script
```

- Give the same work the same short `--label` every time, on every machine: "rules", "touch, level 3". Machines are compared
  on equal labels only. Put no dates, counters or random seeds in it, and give other work another label.
- One job, one piece of work. Ten tests in one job cannot be compared or spread; ten jobs can run on several machines.
- "Speed not known yet" means too few comparisons. Do not guess from it, and do not run jobs only to fill the table.
- If `advice` says that a kind uses fewer or more cores than it gets, set `cores` for it in the project's `.herdr-dibs.toml`, or
  use `--cores` for one job. Tell the person when it concerns a machine's own settings; those are theirs.
- A `time` or `play` job is not measured while it runs, so that nothing disturbs it. Only its duration is kept.

## Leave nothing behind

A test copy that stays on a machine fills its disk. Put it in `$DIBS_DIR`, a folder of this job alone, relative to the
home folder there. `dibs` removes it when the job ends, also when it is killed, so copy the results back first:

```sh
ssh "$DIBS_HOST" "mkdir -p $DIBS_DIR" && rsync -a ./ "$DIBS_HOST:$DIBS_DIR/"
```

If one job starts several runs, give each its own subfolder of `$DIBS_DIR`.

Keep builds that must stay (for a faster next build) in a folder with a fixed name, and remove it with its worktree.

## Devices

```sh
dibs run --needs printer -- ./flash.sh "$DIBS_DEVICE"         # for as long as the command runs
dibs hold --needs printer --for 6h --label "bench part"       # a print that outlives its command; prints an id
dibs run --needs printer --hold ID -- ./start-print.sh        # use the device you hold
dibs release ID                                               # give it back early
```

Reading a device's status or logs needs no place.

## Waiting

- It says on stderr every 30 seconds where the job is in line and who holds the machines. That is not a hang.
- Waiting can take longer than your shell tool allows (15 minutes by default, 30 for `time`). Run it in the background, or
  use `--wait 5m`.
- Exit 76: no place in time; nothing ran. Try later or ask the person. Exit 69: the home cannot be reached and the job
  needs a device; nothing ran.
- `dibs status` shows everything. Add `--label "short name"` so that others know what your job is; no secrets in it.

## Do not

- Do not use `dibs front`, `end`, `on` or `off`, or `--even-if-offline`, unless the person asks for it. They are theirs.
- Do not go around the line because it is long.
- Do not write a machine's name, address or login in a committed file. `.herdr-dibs.toml` says what a job needs:

```toml
[kinds.slicer-build]
about = "The slicer and its tests"
base = "build"
cores = 8
mem = "16G"
needs = ["nvidia"]     # a general label, never a name
```
