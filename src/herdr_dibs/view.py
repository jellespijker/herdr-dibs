"""The state of everything as text, for any terminal."""

from __future__ import annotations

import time

from .model import DibsError, clock


def sender(j: dict) -> str:
    return f'"{j["agent"]}" on {j["from"]}' if j["agent"] else f"an unknown sender on {j['from']}"


def whom_to_ask(state: dict, job_id: str) -> str:
    """The agents whose jobs an urgent job would pass."""
    line = state["waiting"]
    mine = [n for n, j in enumerate(line) if j["id"].startswith(job_id)]
    if len(mine) != 1:
        raise DibsError(f"{'no' if not mine else 'more than one'} such waiting job: {job_id}")
    job = line[mine[0]]
    out = [f"{job['id'][:4]} is number {mine[0] + 1} of {len(line)}. Ordinary jobs of others before it:"]
    passed: dict[str, list[dict]] = {}
    for j in line[: mine[0]]:
        if not (j["front"] or j["urgent"] or (j["agent"] == job["agent"] and j["agent"])):
            passed.setdefault(sender(j), []).append(j)
    for who, jobs in passed.items():
        longest = max(jobs, key=lambda j: j["secs"])
        out.append(f"  {who}: {len(jobs)}, the longest has waited {clock(longest['secs'])} ({longest['label'] or longest['kind']})")
    if not passed:
        out.append("  none, so there is nobody to ask")
    out += [f"Goes first already: {job_text(j)}" for j in line if j["id"] != job["id"] and (j["front"] or j["urgent"])]
    out.append(f'Nothing has changed. Ask these agents, then: dibs urgent {job["id"][:4]} "the reason; agreed with ..."')
    return "\n".join(out)


def jobs_text(n: int) -> str:
    return f"{n} job{'s' * (n != 1)}"


def cores_text(j: dict) -> str:
    """For how many cores it counts, which may differ from machine to machine; "" from a home that does not say it."""
    known = set((j.get("counts") or {}).values()) or ({j["cores"]} if j.get("cores") and j["status"] == "running" else set())
    if not known:
        return ""
    if known == {"all"}:
        return ", a whole machine"
    numbers = sorted(n for n in known if n != "all")
    most = "all" if "all" in known else f"{numbers[-1]:g}"
    text = f"{numbers[0]:g}" if len(known) == 1 else f"{numbers[0]:g} to {most}"
    return f", {text} core{'s' * (text != '1')}"


def job_text(j: dict) -> str:
    label = f" ({j['label']})" if j["label"] else ""
    kind = f" {j['kind']}" if j["kind"] else ""
    marks = "".join([" OVERDUE" * j["overdue"], " connection lost" * j["lost"],
                     f" DOES NOTHING for {clock(j['still'])}" * bool(j.get("still")), " moved to the front" * j["front"]])
    marks += " only when nobody else waits" if j.get("spare") and j["status"] == "waiting" else ""
    marks += f" URGENT: {j['urgent']}" if j["urgent"] else ""
    took = f"waited {clock(j['secs'])} of at most {clock(j['wait'])}" if j["wait"] else clock(j["secs"])
    return f"{j['id'][:4]}  {j['project']}{label}{kind}{cores_text(j)}, {took}, by {sender(j)}{marks}"


def machine_text(m: dict) -> str:
    if m["off"]:
        return "out of use"
    if m["up"] is None or m["age"] is None:
        return "not measured yet"
    if not m["up"]:
        return "does not answer"
    parts = [f"{m['booked']:g} of {m['cores'] - m['keep']:g} cores given"]
    if m["other"]:
        parts.append(f"{m['other']:g} busy with other work")
    parts.append(f"{m['mem_free']:g} GB memory free")
    if m.get("disk_total") and m["disk_free"] < m["disk_total"] / 10:
        parts.append(f"disk nearly full: {m['disk_free']:g} GB left")
    if m["card"]:
        parts.append(f"graphics card {m['card']['busy']:.0f}% busy, {m['card']['free']:g} GB free")
    stall = m.get("stall") or {}
    for what, words in (("disk", "disk"), ("mem", "memory")):
        if stall.get(what, 0) >= 5:
            parts.append(f"stood still {stall[what]:.0f}% of the time waiting for its {words}")
    if max(m.get("net") or [0]) >= 5:
        parts.append(f"network {m['net'][0]:g} MB/s in, {m['net'][1]:g} out")
    if (m.get("took") or 0) >= 6:
        parts.append(f"answers slowly ({m['took']:.0f} s)")
    if m["age"] > 120:
        parts.append(f"measured {clock(m['age'])} ago")
    if m["kept"]:
        parts.append(f"kept free for {m['kept'][:4]}")
    return ", ".join(parts)


def text(state: dict) -> str:
    out = []
    for m in state["machines"]:
        out.append(f"{m['name']}: {machine_text(m)}")
        out += [f"  {job_text(j)}" for j in state["running"] if j["machine"] == m["name"]]
    for d in state["devices"]:
        users = [j for j in state["running"] if d["name"] in j["devices"]]
        out.append(f"{d['name']}: {'out of use' if d['off'] else 'in use' if users else 'free'}")
        for j in users:
            until = f", held until {time.strftime('%H:%M', time.localtime(j['until']))}" if j["until"] else ""
            out.append(f"  {job_text(j)}{until}")
    out.append(f"\nWaiting: {len(state['waiting']) or 'nobody'}")
    out += [f"  {n}. {job_text(j)}\n     {j['why']}" for n, j in enumerate(state["waiting"], 1)]
    for title, trouble in ((f"Went wrong lately ({state['new_failures']} new)", True), ("Ended with an error of their own", False)):
        events = [e for e in state["failures"] if e.get("trouble", True) == trouble]
        out += [f"\n{title}:"] if events else []
        for e in events[:8]:
            label = f" ({e['label']})" if e["label"] else ""
            code = f", exit {e['code']}" if e["code"] is not None else ""
            at = time.strftime("%a %H:%M", time.localtime(e["at"]))
            out.append(f"  {at}  {e['project']}{label}: {e['what']}{code}{' on ' + e['machine'] if e['machine'] else ''}")
    return "\n".join(out)


def advice(a: dict) -> str:
    if not a["jobs"]:
        return "Nothing measured yet. Every job that runs through dibs is measured by itself; look again later."
    since = f"since {time.strftime('%d %b %H:%M', time.localtime(a['since']))}, " if a.get("since") else ""
    out = [f"From {jobs_text(a['jobs'])}, {since}at most {a['days']:g} days back."]
    out += ["", "Suggestions:", *(f"  - {s}" for s in a["suggestions"])] if a["suggestions"] else ["", "No suggestions yet."]
    for kind, k in a["kinds"].items():
        used = k["used"]
        uses = f"; {used['jobs']} measured: up to {used['cores']:g} of {used['given']:g} cores, {used['mem']:g} GB" if used else ""
        out.append(f"\n{kind}, {jobs_text(k['jobs'])}{uses}")
        known = sum(m["pieces"] >= a["enough"] for m in k["machines"].values())
        for name, m in sorted(k["machines"].items(), key=lambda x: (x[1]["pieces"] < a["enough"], x[1]["times"] or 0)):
            if m["pieces"] >= a["enough"] and known > 1:
                speed = "fastest" if m["times"] == 1 else f"{m['times']:g} times as long"
                speed += f" ({m['pieces']} the same)"
            else:
                few = f" ({m['pieces']} of {a['enough']} the same)" if m["pieces"] < a["enough"] else ", nothing to compare it with"
                speed = f"speed not known yet{few}"
            wait = f", waited {clock(m['waited'])}" if m["waited"] is not None else ""
            out.append(f"  {name:<16} {speed}; {jobs_text(m['jobs'])}, {clock(m['hours'] * 3600)} in all{wait}")
    if a["same"]:
        out.append("\nThe same job on different machines:")
        for w in a["same"]:
            on = sorted(w["machines"].items(), key=lambda x: x[1]["secs"])
            out.append(f"  {w['project']} ({w['label']}): " + ", ".join(f"{n} {clock(m['secs'])}" for n, m in on))
    return "\n".join(out)
