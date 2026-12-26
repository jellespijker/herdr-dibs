"""Small shell scripts for another machine (or this one): measure it, and end what a job left behind."""

from __future__ import annotations

import os
import random
import subprocess
import threading
import time
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")

SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3"]

PROBE = r"""
cpu() { awk '/^cpu /{i=$5+$6; t=0; for(n=2;n<=9;n++) t+=$n; print i, t}' /proc/stat; }
a=$(cpu); sleep 0.3; b=$(cpu)
echo "hostname $(uname -n)"
echo "cores $(nproc)"
echo "cpu $a $b"
awk '/^MemTotal/{print "mem_total", $2} /^MemAvailable/{print "mem_free", $2}' /proc/meminfo
echo "disk_free $(df -Pk "$HOME" | awk 'NR==2{print $4, $2}')"
sed 's/:/ /' /proc/net/dev | awk 'NR > 2 && $1 !~ /^(lo|docker|veth|br-|virbr|tailscale|tun|wg)/ {r += $2; t += $10}
  END {printf "net %.0f %.0f\n", r, t}'
# The milliseconds that the real disks have worked since the start.
for d in /sys/block/*; do
  [ -e "$d/device" ] && cat "$d/stat"
done 2>/dev/null | awk '{ms += $10} END {if (NR) printf "disk_work %.0f\n", ms}'
# The share of the last minute in which everything stood still, waiting for the disk or for memory.
for r in io memory; do
  sed -n "s/^full avg10=[0-9.]* avg60=\([0-9.]*\).*/stall_$r \1/p" "/proc/pressure/$r" 2>/dev/null
done
# nvidia-smi can be there while its driver is not, on a computer with two cards for example.
card=$(timeout 5 nvidia-smi --query-gpu=utilization.gpu,memory.free,memory.total --format=csv,noheader,nounits 2>/dev/null |
  head -1 | sed 's/,//g' | grep -E '^[0-9]+ [0-9]+ [0-9]+ *$')
if [ -n "$card" ]; then
  echo "card $card"
else
  for d in /sys/class/drm/card*/device; do
    [ -r "$d/gpu_busy_percent" ] && [ -r "$d/mem_info_vram_total" ] || continue
    # A menu makes short bursts, so take the middle of seven. A game started by Steam means that somebody plays.
    busy=$(for _ in 1 2 3 4 5 6 7; do cat "$d/gpu_busy_percent"; sleep 0.1; done | sort -n | sed -n 4p)
    pgrep -f '[r]eaper SteamLaunch' >/dev/null 2>&1 && busy=100
    # A chip inside the processor (it has no mem_busy_percent) borrows memory of the computer when its own small part is full.
    more="0 0"; [ -e "$d/mem_busy_percent" ] || more=$(cat "$d/mem_info_gtt_total" "$d/mem_info_gtt_used" 2>/dev/null | tr '\n' ' ')
    echo "$busy $(cat "$d/mem_info_vram_total") $(cat "$d/mem_info_vram_used") $more" |
      awk '{print "card", $1, ($2-$3+$4-$5)/1048576, ($2+$4)/1048576}'
    card=yes
    break
  done
  # An Intel card tells how long it slept, and shares the memory of the computer: count half of that.
  for d in /sys/class/drm/card*; do
    [ -z "$card" ] && [ "$(cat "$d/device/vendor" 2>/dev/null)" = 0x8086 ] && [ -r "$d/power/rc6_residency_ms" ] || continue
    s=$(cat "$d/power/rc6_residency_ms"); sleep 0.5; e=$(cat "$d/power/rc6_residency_ms")
    awk -v slept=$((e - s)) '/^MemTotal/{t=$2} /^MemAvailable/{f=$2}
      END {b = 100 - slept / 5; print "card", (b < 0 ? 0 : b > 100 ? 100 : b), f / 2048, t / 2048}' /proc/meminfo
    card=yes
  done
fi
# What each job there uses: its processor seconds so far, its memory now, and on an nvidia card its graphics memory now.
# A browser wipes the environment of its helpers, so a process without a job of its own counts with its parent.
# Without its driver nvidia-smi says so where its table should be: take nothing but a table.
each=$([ -z "$card" ] || timeout 5 nvidia-smi pmon -s m -c 1 2>/dev/null | sed -n '/^#/,$p')
{
  for e in $(grep -slzE '^DIBS_JOB=[0-9a-f]{12}$' /proc/[0-9]*/environ 2>/dev/null); do
    p=${e%/environ}
    echo "J ${p#/proc/} $(tr '\0' '\n' < "$e" | sed -n 's/^DIBS_JOB=//p')"
  done 2>/dev/null
  echo "$each" | awk '$1 ~ /^[0-9]+$/ && $2 ~ /^[0-9]+$/ {print "V", $2, $4 + 0}'
  cat /proc/[0-9]*/stat 2>/dev/null
} | awk -v tick="$(getconf CLK_TCK)" -v each="${each:+yes}" '
  $1 == "J" && NF == 3 { job[$2] = $3; some = 1; next }
  $1 == "V" && NF == 3 { card[$2] += $3; next }
  !some { exit }
  { pid = $1; if (!sub(/^.*\) /, "")) next; up[pid] = $2; cpu[pid] = $12 + $13 + $14 + $15 }
  END {
    for (pid in up) {
      at = pid
      for (n = 0; n < 40 && at > 1 && !(at in job); n++) at = up[at]
      if (!(at in job)) continue
      id = job[at]; time[id] += cpu[pid]; vram[id] += card[pid]
      file = "/proc/" pid "/smaps_rollup"
      while ((getline line < file) > 0) if (line ~ /^Pss:/) { split(line, w); mem[id] += w[2] }
      close(file)
    }
    for (id in time) print "job", id, time[id] / tick, mem[id] + 0 (each ? " " vram[id] + 0 : "")
  }' 2>/dev/null
"""

# A job is recognised by DIBS_JOB=<id> in the environment of its processes, never by name.
SWEEP = r"""
id=$1; n=0
case "$id" in ''|*[!0-9a-f]*) exit 1 ;; esac
[ "$2" = tidy ] || for sig in TERM KILL; do
  found=$(grep -lzx "DIBS_JOB=$id" /proc/[0-9]*/environ 2>/dev/null | cut -d/ -f3)
  [ -n "$found" ] || break
  for p in $found; do kill -s "$sig" "$p" 2>/dev/null && n=$((n+1)); done
  [ "$sig" = KILL ] && break
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    sleep 0.3; grep -qzx "DIBS_JOB=$id" /proc/[0-9]*/environ 2>/dev/null || break
  done
done
rm -rf -- "$HOME/.cache/herdr-dibs/jobs/$id"
find "$HOME/.cache/herdr-dibs/jobs" -mindepth 1 -maxdepth 1 -type d -mtime +2 2>/dev/null | while read -r old; do
  grep -qzx "DIBS_JOB=${old##*/}" /proc/[0-9]*/environ 2>/dev/null || rm -rf -- "$old"
done
find "$HOME/.cache/herdr-dibs/copies" -maxdepth 1 -name '*.lock' -mtime +14 2>/dev/null | while read -r old; do
  rm -rf -- "${old%.lock}" "$old"
done
echo "$n"
"""
COPIES = ".cache/herdr-dibs/copies"  # one kept copy per project, for `dibs copy`; SWEEP removes what nobody used for 14 days
JOB_DIR = ".cache/herdr-dibs/jobs"  # in the home folder there; SWEEP removes the job's own folder in it


def ssh_command(host: str, *command: str) -> list[str]:
    """How to run a command there. DIBS_SSH replaces ssh in tests."""
    base = [os.environ["DIBS_SSH"]] if os.environ.get("DIBS_SSH") else SSH
    return [*base, host, *command]


def clean_env() -> dict[str, str]:
    """Our own helpers must not look like part of a job."""
    return {k: v for k, v in os.environ.items() if k != "DIBS_JOB"}


def patiently(begin: Callable[[], T], seconds: float = 120) -> T:
    """Starts a program or a thread, also when this computer can start nothing for a moment: a script that starts itself
    without end takes all places a person has for processes. A job in line must outlive that."""
    until = time.monotonic() + seconds
    while True:
        try:
            return begin()
        except (BlockingIOError, RuntimeError):  # what a new process and a new thread say then
            if time.monotonic() > until:
                raise
            time.sleep(random.uniform(0.5, 2.0))


def aside(work: Callable[..., None], *args: object) -> None:
    """Does this in a thread of its own."""
    patiently(lambda: threading.Thread(target=work, args=args, daemon=True).start())


def script(host: str, text: str, *args: str, timeout: float = 20) -> str | None:
    command = ssh_command(host, "sh", "-s", "--", *args) if host else ["sh", "-s", "--", *args]
    try:
        r = patiently(lambda: subprocess.run(command, input=text, capture_output=True, text=True, timeout=timeout,
                                             env=clean_env(), start_new_session=True))  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 or r.stdout else None


def measure(host: str) -> dict | None:
    """One machine, and how long it took to answer: a slow network or a computer that is too busy shows there first."""
    began = time.monotonic()
    seen = parse_probe(script(host, PROBE))
    if seen:
        seen["took"] = round(time.monotonic() - began, 1)
    return seen


def parse_probe(text: str | None) -> dict | None:
    rows = {line.split(" ", 1)[0]: line.split(" ")[1:] for line in (text or "").splitlines() if " " in line}
    try:
        idle, total, idle2, total2 = (float(x) for x in rows["cpu"])
        cores = int(rows["cores"][0])
        out = {
            "hostname": rows["hostname"][0], "cores": cores,
            "busy": round(cores * (1 - (idle2 - idle) / max(1.0, total2 - total)), 1),
            "mem_total": round(int(rows["mem_total"][0]) / 1048576, 1),
            "mem_free": round(int(rows["mem_free"][0]) / 1048576, 1),
            "disk_free": round(int(rows["disk_free"][0]) / 1048576, 1),
            "disk_total": round(int((rows["disk_free"] + ["0"])[1]) / 1048576, 1), "card": None,
        }  # fmt: skip
    except (KeyError, ValueError, IndexError):
        return None
    try:
        busy, free, whole = (float(x) for x in rows["card"])
        out["card"] = {"busy": busy, "free": round(free / 1024, 1), "total": round(whole / 1024, 1)}
    except (KeyError, ValueError):
        pass
    try:
        out["moved"] = [int(x) for x in rows["net"][:2]]  # bytes in and out since it was started
    except (KeyError, ValueError):
        pass
    try:
        out["disk_work"] = int(rows["disk_work"][0])
    except (KeyError, ValueError):
        pass
    try:
        out["stall"] = {"disk": float(rows["stall_io"][0]), "mem": float(rows["stall_memory"][0])}
    except (KeyError, ValueError):
        pass  # an older kernel does not tell
    out["jobs"] = {}
    for line in (text or "").splitlines():
        words = line.split()
        if len(words) in (4, 5) and words[0] == "job":
            out["jobs"][words[1]] = [float(words[2]), round(int(words[3]) / 1048576, 2), *(round(int(w) / 1024, 2) for w in words[4:])]
    return out


def probe(hosts: dict[str, str]) -> dict[str, dict | None]:
    """Measures several machines at the same time; None for one that does not answer."""
    if not hosts:
        return {}
    from concurrent.futures import ThreadPoolExecutor  # only here: a job that waits for hours should stay small

    with ThreadPoolExecutor(max_workers=len(hosts)) as pool:
        return dict(zip(hosts, pool.map(measure, hosts.values()), strict=True))


def tidy(host: str, job: str) -> None:
    """Removes the job's folder there, and folders that older jobs left. Ends nothing: a job may start something that stays."""
    script(host, SWEEP, job, "tidy", timeout=30)


def sweep(host: str, job: str) -> bool:
    """Ends every process of this job there and removes its folder. False when that machine could not be reached."""
    return script(host, SWEEP, job, "all", timeout=30) is not None
