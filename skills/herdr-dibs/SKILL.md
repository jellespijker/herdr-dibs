---
name: herdr-dibs
description: Take turns on shared computers and devices with `dibs`. Use BEFORE starting anything heavy or shared - a build, a test suite, a headless browser, a simulation, a frame-rate measurement, a ComfyUI or Ollama batch, or anything that uses a printer or other device - on this computer or over ssh, whenever `dibs` is installed. Also use it to see which machines are busy, who is waiting, why a job waits, or which machine is fastest for a job.
---

# dibs: whose turn is it?

Several agents, scripts and timers share this person's computers and devices. `dibs` keeps one line for all of them.
Put it in front of a heavy command:

```sh
dibs run --kind build --on here --label "app" -- sh -c 'make -j"$DIBS_CORES"'
```

It waits for a place, runs the command, and gives the place back, also when the job is killed. Output and exit code stay
as they are. Use single quotes: `$DIBS_CORES` and the other variables exist only inside the job. If a script already takes
its own place (it contains `dibs run`), just run the script.

**Start it in the background** (in Claude Code: `run_in_background`) when it can take more than a minute or so, waiting included.
A command in the foreground that takes too long is moved to the background by Claude Code: it runs on, and you hear when it is
over. Other tools may end it. In both cases a `timeout` of your own around it does harm and helps nothing.

**Time limits**, in this order:

1. Never `timeout 115 dibs run ...`, nor `timeout 595 test/remote.sh ...` around a script that uses `dibs`. It counts the waiting
   too, and ends a test half-way: its minutes on the machine are lost.
2. Inside the job, let `dibs` choose: `timeout "${DIBS_LIMIT:-1500}" node test.mjs`. Not a number of your own, such as `timeout 280`.
3. Exit code 124 is **no result**: do not repair the test or the program because of it, and do not run it again in the same way. Read
   what `dibs` says about it: it hung (look at its last output), or it needs more time (split it, a `--label` for each part).

## Which kind

| Kind | For | Takes |
|---|---|---|
| `node` | rules, bots, simulations, unit tests | 1 core; **say how many processes it starts**: `--cores 4`, or `--cores all` |
| `build` | compiling | 6 cores; goes back to the machine with the earlier build |
| `browser` | headless browsers, screenshots | 3 cores (or what the person set) and a graphics card |
| `ai` | a ComfyUI or Ollama batch | the graphics card, one batch at a time |
| `time` | measuring frame rates or speed | a whole quiet machine with a graphics card |
| `play` | a play test or frame rates on a handheld, as a player has it | the whole handheld, while nobody plays on it; finds it by itself |

Light work (reading files, git, a test of a second or two) needs no place.

**Frame rates**: when the game is meant for a handheld, measure there with `play`; it is the real thing and leaves the large
machines to others. Otherwise use `time`. A number from a `browser` job says little: others work on that machine at the same time.
Compare only numbers of the same machine. Put all measurements of one round in
**one job**: every `time` job needs a whole empty machine, and while that is being emptied hardly anything new starts there.

## Where it runs

`dibs` picks a machine and tells the command which. It does not start your work elsewhere; the script does
that, and `dibs copy` brings the files. `dibs` itself logs in there only to measure, to end a killed job and to remove its folder.

| Variable | Is |
|---|---|
| `$DIBS_HOST` | the ssh name; **empty when it is this computer**: then run without ssh |
| `$DIBS_MACHINE` | the machine's name, for `--on` or a message |
| `$DIBS_CORES` | how much may run at the same time: `make -j`, workers, browser pages |
| `$DIBS_LIMIT` | a time limit in seconds that fits this work on this machine; empty while `dibs` does not know the work |
| `$DIBS_DIR` | a folder of this job alone, relative to the home folder there |
| `$DIBS_JOB` | the job; pass it on in the ssh command, or `dibs` cannot end the job there or measure it |
| `$DIBS_DEVICE`, `$DIBS_DEVICE_ADDRESS` | the device you got |

- A plain command such as `make` runs on this computer: say `--on here`. It waits its turn there like anywhere else.
- `--here-too` says that this computer will do as well as the others. Use it for light tests, a build or one browser, and only
  when your script can run with an empty `$DIBS_HOST`. Without it, a person's own computer is never chosen.
  There your job runs at the lowest priority, and all jobs together get no more cores than the person gives away: it can be slow,
  and is no place to measure speed. Send heavy work to the other machines.
- Otherwise let `dibs` choose. `--on NAME` is only for before-and-after measurements, which need the same machine, and for work
  that only one machine can do. A job that names a machine waits for it while others stand free.

A complete script for another machine:

```bash
#!/usr/bin/env bash
set -uo pipefail
# The test for DIBS_JOB is needed: without it the script starts itself for ever.
[ -n "${DIBS_JOB:-}" ] || exec dibs run --kind node --here-too --label "rules" -- "$0" "$@"
cd "$(dirname "$(readlink -f "$0")")/.." || exit 1
# A test that sends itself to another machine must look at DIBS_JOB too: here it runs in the same folder, and would start this script again.
if [ -z "${DIBS_HOST:-}" ]; then node test/rules.mjs; exit; fi   # here, without a copy
dibs copy || exit   # sends what changed; when the machine is not reached, dibs tries another one
dibs there 'node test/rules.mjs'; code=$?   # runs in $DIBS_DIR on that machine, and goes on when the network fails
dibs fetch out                              # brings the results back, also after a broken connection
exit $code
```

### The network will fail: use `dibs there`, not plain `ssh`

A command under plain `ssh` is lost when the connection breaks, also after an hour of work. **Do all work on another machine with
`dibs there`.** The script runs there on its own. When the network is back, `dibs` passes on the rest of the output and the exit
code, as if nothing had happened; you do nothing, and you do not start the job again.

- `dibs there 'cd app && make -j"$DIBS_CORES"'`: one text in single quotes, read by bash there. It starts in `$DIBS_DIR` and knows the
  `DIBS_...` variables. A longer script: `dibs there - <<'X'` ... `X`. It gets nothing on stdin.
- `dibs fetch FOLDER [TO]` brings a file or folder from `$DIBS_DIR` back here, and waits for the network if it must.
- Put a step that needs *this* computer in the middle (a copy, a check) before or after, not inside. Let the script on the other
  machine do as much as possible in one go, and write its results to files there, not only to the screen.
- A long job writes what is ready to a file as it goes (one result per seed or picture) and skips that when it starts again.
- "goes on when the network is back" on stderr is no error: wait. Your own shell tool may stop the command, so run it in the
  background.
- An old script with its own `ssh`: replace `ssh "$DIBS_HOST" "..."` by `dibs there '...'`, and the `rsync` back by `dibs fetch`. If you
  cannot, exit code 255 means that the connection broke. The job is ended there then, and must be started again.

`dibs copy [FOLDER] [--to FOLDER]` brings a folder (the current one) into `$DIBS_DIR` on the machine of the job, and sends only
what changed since the last time. The job holds its place while it copies, so use it instead of an `rsync` of everything.

- It takes your files as they are now, also what is not committed. `.git` stays out, and so does everything that git ignores.
- **An `rsync` of your own sends everything that you do not exclude**, drafts and films too, and once more for every test. Look now
  and then how much that is: `rsync -an --stats ... | grep "Total transferred"`. Ten tests that start together with 300 MB each keep
  a wireless network busy for minutes, and all that time their places do nothing.
- **Files that git ignores but the job needs**, such as `.env` or `.npmrc`: `dibs copy` names the ones it left out. Take them
  along with `--include .env`, or for the whole project in `.herdr-dibs.toml` (below). They go only into `$DIBS_DIR`, which is
  removed at the end. Take a file with a password along only if the job cannot do without it, and never print it.
- Do not take `node_modules` or `.venv` along: install there from the lock file (`npm ci --prefer-offline`).
- `--exclude design` leaves out large folders that the test does not read.

## A job that fails

- **Read its output and find the cause before you start it again.** After three failures in a row of the same work `dibs` says so. It stops
  nothing, but a fourth try without a repair is nearly always lost.
- **Several jobs of the same work** (sizes, languages, seeds): start one first, and the others when it has gone well. Otherwise one
  mistake fails in all of them, and each held a place.
- Mistakes in the script itself (a comma, a name that does not exist) show on this computer in a second: `node --check FILE`, or the
  check that the project has. Do that before you ask for a place.
- **A helper does not wait for a long job.** After more than about 5 minutes of waiting a helper often pays for its whole context once
  more. It starts the job in the background, reports what runs and how to read the result, and ends its turn; whoever started it
  waits, and wakes it only when there is something to repair.

## Leave nothing behind

A test copy that stays on a machine fills its disk. Put it in `$DIBS_DIR`: `dibs` removes that folder when the job ends, also
when it is killed, so copy the results back first. If one script does several runs in one job, give each its own subfolder.
Builds that must stay, for a faster next build, go in a folder with a fixed name; remove it together with its worktree.

## Many jobs, and which machine is best

Every job is measured by itself: how long it took and waited, and which cores and memory it used.

```sh
dibs advice          # where work runs fastest, which kinds get too many or too few cores, who waits for one machine
dibs advice --json   # the same for a script
```

- Give the same work the same short `--label` every time, on every machine: "rules", "touch, level 3". Machines are compared
  on equal labels only. Put no dates, counters or random seeds in it, and give other work another label.
- An equal label also keeps a machine from running out of memory: a job counts for what the same work used in its last three
  runs. The first time `dibs` cannot know: say `--mem 10G` when a job needs more than 2 GB, such as several browser pages at once.
- An equal label also makes your job start sooner: `dibs` then knows how long it takes, and lets a short job use a machine that
  is being emptied for a large one. "other" or a cut-off command as a label does not help.
- Start a headless Chrome with `--use-angle=gl-egl --enable-gpu --ignore-gpu-blocklist`. **Not `--use-angle=gl`**: that needs a
  screen, so it works on the person's own computer and not over ssh. There Chrome then draws on the processor without a word: 6 to
  11 cores for a few pictures a second, and everybody on that machine gets slower. Let the test look once, and stop when the name
  says `SwiftShader` or `llvmpipe`: `gl.getParameter(gl.getExtension('WEBGL_debug_renderer_info').UNMASKED_RENDERER_WEBGL)`.
  Where a machine has two graphics chips, `gl-egl` may take the small one; for the NVIDIA card add
  `__EGL_VENDOR_LIBRARY_FILENAMES=/usr/share/glvnd/egl_vendor.d/10_nvidia.json`. Give each test a time limit of its own.
  This also counts for a script that you write for one occasion. A copying script that corrects the option in `test/*.mjs` misses
  the ones in a folder below it. A browser job that uses 3 cores or more in `dibs status` is probably drawing on the processor.
- Does the page play video? Add `--disable-accelerated-video-decode`. `--ignore-gpu-blocklist` also switches on the video decoder of
  the graphics chip, which Chrome leaves off for a visitor on Linux. On some chips it fails (`PIPELINE_ERROR_DECODE`), and the test
  then blames a page that is fine.
- That time limit goes **inside** the job, in single quotes or in your script: `timeout "${DIBS_LIMIT:-1500}" node test.mjs`.
  `--wait` says how long it may stand in line. A script with a limit of its own keeps it as the first choice:
  `timeout "${MY_LIMIT:-${DIBS_LIMIT:-1500}}"`.
- `$DIBS_LIMIT` is four times the longest of the last runs with that label, at least 15 minutes, and more after a run that was cut off. Your own
  number (here 1500) counts only while the work is new; make it fit the slowest machine, about three times the time on the fastest.
  `dibs` never ends the job itself. Exit code 124 is no result: it means "too little time" or "it hung", and `dibs` says which is
  more likely. Better than a long limit: split a long test into parts, each with its own label.
- Several browser tests at once: do not say `--on here` for them. A person's own computer often takes only one browser at a time,
  so they run one after the other there. With a script as above, `dibs` spreads them over the machines.
- Graphics memory: a new browser job counts for 0.3 GB, or what the person's settings say; after three runs with the same label it
  counts for what it took, so keep your labels equal. A 3D page takes 0.8 to 1.5 GB. For large
  pictures or films say `--vram 2G`, so that the job starts only where that much is free now. A browser that loses its WebGL context probably found the card full.
- ComfyUI keeps its models on the card after a batch. Let the script of an `ai` job release them at its end, also when it failed: if
  `/queue` has nothing running or waiting, `POST /free` with `{"unload_models": true, "free_memory": true}`. Never restart it.
- An equal label also decides how many cores your job counts for: the most that the same work used in its last five runs of 20
  seconds or longer, and never more than it asks. `DIBS_CORES` stays what you asked. New work counts for half as
  much again as other work of its project and kind used lately, or for all it asks while little is known; so it waits longer.
- So ask for what the job uses at its busiest: `--cores` is the limit, and a machine smaller than that is never chosen. `dibs` says
  so if it is clearly wrong ("asks for 10 cores, but this project's jobs of this kind used at most 5.2"): while new work waits, and
  when a job starts. Then stop the waiting job, change the script and start it again; it keeps the time waited.
- Start independent tests as separate jobs; they spread over the machines, and the line keeps it fair. Give each its own output
  folder. Put pieces of less than about 20 seconds together in one job of a fixed size ("rules, 10 seeds").
- Keep what a job brings back out of `/tmp`: on many computers `/tmp` is memory (`df /tmp` says `tmpfs`), and pictures and test
  output of a few agents fill it. Fetch to a folder on disk, such as `~/.cache/agent-scratch/PROJECT/TASK`, and remove it afterwards.
- Keep at most about 10 of your jobs in line and start the next when one ends: waiting commands use memory on this computer.
  Give a long row a longer `--wait`.
- **No line of your own behind this one.** Take old locks, slot files and "at most N runs" loops out of a script that runs under
  `dibs` (when `DIBS_JOB` is set). Otherwise your job holds a place while it stands still.
- Keep a `time` job under about 10 minutes, with a time limit of its own, and let it print after every round: everybody else waits
  for that whole machine. Cut a longer measurement into several jobs, or start it with `--when-quiet`.
- Before and after a change: run both with `--kind time` and the same `--on NAME`, or both in one job. Label them apart.
- "Speed not known yet (1 of 3 the same)" means that one piece of the same work ran on several machines, and three are needed.
  Do not guess from it, and do not run jobs only to fill the table.
- **Asking for cores only reserves them; it does not hold a program back.** Some take every core they find: `ffmpeg` gives each of
  its parts threads of its own. Tie such a command to its share, on Linux with
  `taskset -c "$(shuf -i 0-$(($(nproc) - 1)) -n "$DIBS_CORES" | paste -sd,)" COMMAND` (in single quotes behind `dibs there`).
- Try a script that starts copies of itself with a stand-in and a limit first: one mistake can fill the computer of all agents.
  With `xargs -I N` every N in the text is replaced, also the one in a variable's name.
- A job that lets a server on another machine do the work, such as ComfyUI, needs its place **there**: `--on` that machine, and
  `--vram` for what the server takes. Otherwise others are put beside it on a card that is full.
- `advice` covers all projects. If your kind uses other cores than it gets, first check that your script uses `$DIBS_CORES`; then
  set the amount in the project's `.herdr-dibs.toml`, or use `--cores` for one job. Asking 1 core and using 4 slows down
  everybody on that machine. Machines and their limits are the person's:
  tell them what `advice` says about those.
- A `time` or `play` job is not measured while it runs, so that nothing disturbs it. Only its duration is kept.

## Devices

```sh
dibs run --needs printer -- sh -c './flash.sh "$DIBS_DEVICE"'   # for as long as the command runs
dibs hold --needs printer --for 6h --label "bench part"       # a print that outlives its command; prints an id
dibs run --needs printer --hold ID -- ./start-print.sh        # use the device you hold
dibs release ID                                               # give it back early
```

Reading a device's status or logs needs no place.

## Waiting and exit codes

- `dibs` says on stderr every 30 seconds where the job is in line and who holds the machines. That is not a hang.
- "this job has done nothing on … for 10:00": it probably hangs. Nobody ends it for you, and others wait for its place: look at
  its output there, and stop it if so. A time limit of its own in the test does this without you.
- It gives up after 15 minutes in line (30 for `time` and `play`); `--wait 1h` changes that (at least 10 seconds), and limits only the waiting. Your
  shell tool may stop sooner, and a stopped `dibs run` loses its place. So run it in the background.

| Exit code | Means | Do |
|---|---|---|
| 76 | no place in time; nothing ran | still needed? Start it again within 10 minutes, or with a longer `--wait`. Else drop it |
| 255 | your own `ssh` lost its connection; the work there was ended | start it again, with `dibs there` instead |
| 74 | the work went well, but its output or files could not be written here | make room, often in `/tmp`; start it again if you need the output |
| 75 | no machine could be reached, after two tries each | look at `dibs status`; tell the person |
| 69 | the home cannot be reached and the job needs a device; nothing ran | tell the person |
| 137, 143 | the job was killed: ended by the person, or out of memory (on the person's own computer one job gets half of it) | look at `dibs status` first; it is no test result |
| any other | the command's own | |

"The home does not answer" or "connection lost" on stderr: the network failed. `dibs` keeps your place in line and your running job, and
comes back by itself. Do not stop or restart it.

"Running without a place" means that the home stayed away. The job then knows no machine: `$DIBS_JOB` is `offline`, and
`$DIBS_MACHINE`, `$DIBS_HOST` and `$DIBS_DIR` are empty. Let a script for heavy work stop there, so that it does not land on this
computer: `[ "$DIBS_JOB" != offline ] || exit 75`.

`dibs status` shows everything: for each waiting job for how many cores it counts, how long it has waited, how long it waits
at most, and which agent sent it.
The label is visible to all, so no secrets in it. In a temporary copy of a project outside git,
add `--project NAME`, or it may count as another project. `dibs` says so when the name of the folder says nothing.

A machine that stands still waiting for its disk or its memory gets no new jobs until it is over, and one that answers slowly is
chosen last. `dibs status` shows that, and the network traffic of each machine.

### Why a job waits while a machine has room

Projects take turns; within a project the oldest job goes first. A job that has waited 5 minutes and fits nowhere (an urgent one:
at once) gets one machine **kept free** for it, or large jobs would never start. `dibs status` shows this as "kept free for ID",
and as "kept free for a job that waited longer" at the jobs that wait for it. It never stops a job that has waited longer itself.
On such a machine:

- Your job may still start if the other one has its place beside it. So a small `node` job passes a `browser` job that waits for a
  browser place, but another `browser` job does not.
- Your job may also start if it is known to be done before the other one can start. That takes three earlier runs with the same
  label: a new label for every run ("shot 17", "try b") keeps your short jobs out of these gaps.
- Once a machine is empty for a job that needs all of it (`time`, `--cores all`), it goes to that job, and to nobody else.
- After 30 minutes in line a job of any size keeps its machine until it starts, and only jobs with room beside it still pass.

So you start sooner with a small honest `--cores`, a steady label and no `--on`.

**A job that left the line**, by "no place in time" (exit 76) or because it was stopped, keeps the time it has waited when you start
it again within 10 minutes with the same label, kind and folder. So you can stop a waiting job to give it fewer cores. Time in the
line for quiet work only counts for quiet work. In a long line, ask for a long `--wait` instead of a loop of tries. And first ask whether you still need the job: when the code
has changed since, or a newer job tests the same, stop the old one, so that the line gets shorter for all.

## Work that can wait

`dibs run --when-quiet ...` gives a job the lowest priority: it starts only when nobody else waits for that machine, and it keeps
no machine free for itself. Use it for long rows that nobody waits for, such as pictures or large searches, **and for every speed
measurement (`time`) whose result is not needed now**: emptying a machine for one holds up everybody else. It waits up to 12 hours
(`--wait` changes that). Once started it is not stopped when others come, so cut the work into jobs of a few minutes. If it
becomes needed after all: `dibs urgent`, after you have asked the others.

## Urgent jobs

You may let a job of your own go before the ordinary ones. Every job that it passes waits longer, so talk to the others first.

```sh
dibs urgent ID                                                  # changes nothing; shows the agents whose jobs it would pass
dibs urgent ID "release blocked by this test; agreed with X"    # now it goes first; everybody sees the reason
dibs urgent ID --off                                            # no longer needed
dibs run --urgent "..." --kind node -- ./test.sh                # at once, when you have already agreed on it
```

1. Look up your job in `dibs status`, and ask with `dibs urgent ID` whom it would pass.
2. Send those agents one message (in Claude Code: `SendMessage` to the name shown): which job, why it cannot wait, how long it
   takes. Does the name end in `(started 17:16)`, then two sessions have that name: `ListAgents` shows which one began at that
   time, and the `[ref]` to write behind the name. A job without a known sender is from an older `dibs` or a timer; you cannot
   ask, so say that in the reason.
3. They agree, or nobody has answered after 5 minutes: make it urgent, and write in the reason who agreed or did not answer.
   Somebody objects: settle it together. If you cannot, leave the job as it is and let the person decide.

- Good reasons: the person waits for it, or others are blocked by it. "It has waited long" is none: everybody has.
- When another agent asks you, answer soon and look at the work of all, not only at yours. An agreement counts for that one job.
- Make only the job urgent that you need, not a row of them. It does not stop a running job.

## Do not

- Do not use `dibs front`, `end`, `on` or `off`, or `--even-if-offline`, unless the person asks for it. They are theirs. For your own
  waiting job there is `dibs urgent`.
- Do not go around the line because it is long.
- Do not write a machine's name, address or login in a committed file. `.herdr-dibs.toml` says what a job needs:

```toml
[kinds.browser]        # a built-in kind with other amounts in this project
cores = 1

[kinds.slicer-build]   # a kind of your own
about = "The slicer and its tests"
base = "build"
cores = 8
mem = "16G"
needs = ["nvidia"]     # a general label, never a name

[copy]                 # for dibs copy; names only, never what is in the files
include = [".env", ".npmrc"]
exclude = ["design"]
```
