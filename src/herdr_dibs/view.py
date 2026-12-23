"""The state of everything as text, for any terminal."""

from __future__ import annotations

import time

from .model import clock


def job_text(j: dict) -> str:
    label = f" ({j['label']})" if j["label"] else ""
    kind = f" {j['kind']}" if j["kind"] else ""
    marks = "".join([" OVERDUE" * j["overdue"], " connection lost" * j["lost"], " moved to the front" * j["front"]])
    return f"{j['id'][:4]}  {j['project']}{label}{kind}, {clock(j['secs'])}, from {j['from']}{marks}"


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
