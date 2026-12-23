// Dibs: whose turn it is on the shared machines and devices.
// One mod, two faces: props {part: "row"} is the small row in the sidebar; without it, the window.
// Everything shown comes from `dibs status --json`; every button runs a `dibs` command.

import { View, div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { checking, closeOverlay, exec, notify, openOverlay, props, setShared, shared, theme, window } from "herdr";

const EVERY = { row: 15000, window: 5000 };
const KEY = "herdr-dibs:status";

const clock = (secs) => {
  const s = Math.max(0, Math.floor(secs));
  if (s >= 3600) return `${Math.floor(s / 3600)}h${String(Math.floor((s % 3600) / 60)).padStart(2, "0")}m`;
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
};
const at = (time) => {
  const d = new Date(time * 1000);
  const two = (n) => String(n).padStart(2, "0");
  return `${two(d.getHours())}:${two(d.getMinutes())}`;
};

export default class Dibs extends View {
  init(_props, cx) {
    this.row = props()?.part === "row";
    this.sure = null; // the job whose End was pressed once
    this.busy = false;
    if (checking()) return;
    this.advice = null;
    if (this.row) this.refresh(cx);
    else {
      this.dibs(cx, "seen"); // looking at the window is what clears the red
      cx.spawn(async (cx) => {
        const r = await exec("dibs", ["advice", "--json"], { timeout: 25000 }).catch(() => null);
        if (r?.code !== 0) return;
        this.advice = JSON.parse(r.stdout);
        cx.notify();
      });
    }
    cx.timer.every(this.row ? EVERY.row : EVERY.window, (cx) => {
      if (window()?.visible !== false) this.refresh(cx);
    });
  }

  // The row only reads what the home knows; the window also lets old measurements be renewed.
  refresh(cx) {
    if (this.busy) return;
    this.busy = true;
    cx.spawn(async (cx) => {
      let next;
      try {
        const r = await exec("dibs", ["status", "--json", ...(this.row ? ["--no-look"] : [])], { timeout: 25000 });
        next = r.code === 0 ? JSON.parse(r.stdout) : { error: r.stderr.trim().replace(/^dibs: /, "") || "dibs failed" };
      } catch (err) {
        next = { error: `dibs could not be started: ${err}` };
      }
      this.busy = false;
      setShared(KEY, next);
      cx.notify();
    });
  }

  dibs(cx, ...args) {
    cx.spawn(async (cx) => {
      const r = await exec("dibs", args).catch((err) => ({ code: 1, stderr: String(err) }));
      if (r.code !== 0) notify({ title: "Dibs", body: r.stderr.trim(), level: "error" });
      this.refresh(cx);
    });
  }

  open() {
    openOverlay({ mod: "herdr-dibs", kind: "window", key: "herdr-dibs", width: 760, height: 740 });
  }

  color(t, m) {
    if (m.off || m.up === null || m.up === undefined) return t.unknown;
    if (!m.up) return t.blocked;
    return m.booked > 0 ? t.working : t.idle;
  }

  dot(color, size = 7) {
    return div().flex_none().size(size).rounded_full().bg(color);
  }

  // The small row: a dot per machine, how many jobs run and wait.
  renderRow(t, s) {
    const bad = Boolean(s?.error) || s?.new_failures > 0;
    const words = !s ? "" : s.error ? "home not reached" : `${s.running.filter((j) => j.status === "running").length} running${s.waiting.length ? `, ${s.waiting.length} waiting` : ""}`;
    const tip = s?.error ?? (s?.new_failures ? `${s.new_failures} went wrong since you last looked` : "Who runs what on the shared machines");
    return h_flex().id("dibs-row").size_full().px(16).gap(9).items_center().border_t(1).border_color(t.border)
      .text_size(12).text_color(bad ? t.blocked : t.muted).cursor_pointer().hover((e) => e.bg(t.hover)).tooltip(tip)
      .on_click(() => this.open())
      .child(h_flex().gap(5).items_center().children((s?.machines ?? []).map((m) => this.dot(this.color(t, m)))))
      .child(div().flex_1().min_w(0).truncate().child(words))
      .when(s?.new_failures > 0, (e) => e.child(div().flex_none().font_semibold().child(`${s.new_failures} went wrong`)));
  }

  button(t, id, label, action, strong = false) {
    return h_flex().id(id).flex_none().h(22).px(8).items_center().rounded(6).border(1).border_color(strong ? t.blocked : t.border)
      .text_size(11.5).text_color(strong ? t.blocked : t.muted).cursor_pointer().hover((e) => e.bg(t.hover).text_color(t.foreground))
      .on_mouse_down("left", (_e, cx) => cx.stop_propagation()).on_click(action).child(label);
  }

  heading(t, text, side = "") {
    return h_flex().pt(14).pb(5).justify_between().text_size(11.5).font_medium().text_color(t.dim).child(text).child(side);
  }

  job(t, j, buttons) {
    return h_flex().id(`job-${j.id}`).min_h(28).gap(10).items_center().text_size(12.5)
      .child(div().flex_none().text_color(t.foreground).child(j.project))
      .child(div().flex_1().min_w(0).truncate().text_color(t.muted).child([j.label, j.kind, j.agent ? `by ${j.agent}` : `from ${j.from}`].filter(Boolean).join(" · ")))
      .when(Boolean(j.urgent), (e) => e.child(div().flex_none().max_w(260).truncate().text_color(t.working).child(`urgent: ${j.urgent}`)))
      .when(j.front, (e) => e.child(div().flex_none().text_color(t.working).child("moved to the front")))
      .when(j.lost, (e) => e.child(div().flex_none().text_color(t.blocked).child("connection lost")))
      .when(j.overdue, (e) => e.child(div().flex_none().text_color(t.blocked).child("overdue")))
      .child(div().flex_none().text_color(t.muted).child(j.until ? `held until ${at(j.until)}` : j.wait ? `waited ${clock(j.secs)} of at most ${clock(j.wait)}` : clock(j.secs)))
      .children(buttons);
  }

  end(t, j) {
    const sure = this.sure === j.id;
    return this.button(t, `end-${j.id}`, sure ? "Really end it?" : j.status === "held" ? "Release" : "End", (_e, cx) => {
      if (!sure) {
        this.sure = j.id;
        cx.notify();
        return;
      }
      this.sure = null;
      this.dibs(cx, "end", j.id);
    }, sure);
  }

  about(m) {
    if (m.off) return "paused: gets no new jobs";
    if (m.up === null || m.up === undefined) return "not measured yet";
    if (!m.up) return "does not answer";
    const parts = [`${m.booked} of ${m.cores - m.keep} cores given`];
    if (m.other >= 0.5) parts.push(`${m.other} busy with other work`);
    parts.push(`${Math.round(m.mem_free)} GB free`);
    if (m.card) parts.push(`card ${Math.round(m.card.busy)}%, ${m.card.free} GB free`);
    if (m.disk_total && m.disk_free < m.disk_total / 10) parts.push(`disk nearly full: ${Math.round(m.disk_free)} GB left`);
    if (m.age > 120) parts.push(`measured ${clock(m.age)} ago`);
    return parts.join(" · ");
  }

  place(t, name, color, about, off, jobs) {
    return v_flex().px(12).py(7).rounded(8).bg(t.raised)
      .child(h_flex().h(26).gap(9).items_center()
        .child(this.dot(color, 8))
        .child(div().flex_none().text_size(13).font_semibold().text_color(t.foreground).child(name))
        .child(div().flex_1().min_w(0).truncate().text_size(12).text_color(t.dim).child(about))
        .child(this.button(t, `use-${name}`, off ? "Resume" : "Pause", (_e, cx) => this.dibs(cx, off ? "on" : "off", name))))
      .children(jobs.map((j) => this.job(t, j, [this.end(t, j)]).pl(17)));
  }

  renderWindow(t, s) {
    const root = v_flex().size_full().bg(t.popover).text_color(t.foreground);
    const bar = h_flex().flex_none().h(42).pl(16).pr(10).justify_between().items_center().border_b(1).border_color(t.border)
      .child(div().text_size(13.5).font_semibold().child("Machines and devices"))
      .child(this.button(t, "close", "Close", () => closeOverlay(props().overlay)));
    if (!s || s.error) {
      return root.child(bar).child(div().p(16).text_size(13).text_color(s ? t.blocked : t.muted).child(s?.error ?? "Asking the home…"));
    }
    const on = (name) => s.running.filter((j) => j.machine === name);
    const trouble = s.failures.filter((e) => e.trouble !== false);
    const own = s.failures.filter((e) => e.trouble === false);
    const ended = (e, n) => this.ended(t, e, n);
    const using = (name) => s.running.filter((j) => j.devices.includes(name) && !j.machine);
    const body = v_flex().id("body").flex_1().min_h(0).px(16).pb(16).overflow_y_scrollbar()
      .child(v_flex().pt(12).gap(6)
        .children(s.machines.map((m) => this.place(t, m.name, this.color(t, m), this.about(m), m.off, on(m.name))))
        .children(s.devices.map((d) => {
          const users = s.running.filter((j) => j.devices.includes(d.name));
          const about = d.off ? "paused: gets no new jobs" : users.length ? "in use" : "free";
          return this.place(t, d.name, d.off ? t.unknown : users.length ? t.working : t.idle, about, d.off, using(d.name));
        })))
      .child(this.heading(t, `Waiting: ${s.waiting.length || "nobody"}`))
      .children(s.waiting.map((j, n) => v_flex().pb(4)
        .child(this.job(t, j, [
          ...(n > 0 ? [this.button(t, `front-${j.id}`, "To the front", (_e, cx) => this.dibs(cx, "front", j.id))] : []),
          this.end(t, j),
        ]))
        .child(div().text_size(11.5).text_color(t.dim).truncate().child(j.why))))
      .when(this.advice?.jobs > 0, (e) => e
        .child(this.heading(t, "Where work runs best", `${this.advice.jobs} jobs measured`))
        .children((this.advice.suggestions.length ? this.advice.suggestions : ["No suggestions yet: too little of the same work was done twice."])
          .map((text) => div().pb(4).text_size(12).text_color(t.muted).child(text))))
      .child(this.heading(t, `Went wrong lately: ${trouble.length || "nothing"}`)).children(trouble.map(ended))
      .when(own.length > 0, (e) => e.child(this.heading(t, `Ended with an error of their own: ${own.length}`)).children(own.map(ended)));
    return root.child(bar).child(body);
  }

  ended(t, e, n) {
    return h_flex().id(`bad-${e.id}-${n}`).h(22).gap(10).text_size(12)
      .child(div().flex_none().text_color(t.dim).child(at(e.at)))
      .child(div().flex_none().child(e.project))
      .child(div().flex_1().min_w(0).truncate().text_color(t.muted)
        .child([e.label, e.kind, e.machine || e.devices.join(", ")].filter(Boolean).join(" · ")))
      .child(div().flex_none().text_color(e.trouble === false ? t.muted : t.blocked).child(e.code === null || e.code === undefined ? e.what : `${e.what}, exit ${e.code}`));
  }

  render() {
    const t = theme();
    const s = shared(KEY);
    return this.row ? this.renderRow(t, s) : this.renderWindow(t, s);
  }
}
