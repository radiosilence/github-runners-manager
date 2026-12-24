// Runners: which GitHub Actions jobs hold or wait for a runner, across every
// repository you own. Opened as an overlay it lists them; as a layout block
// with props { bar: true } it shows the counts and opens the list on a click.

import { View, div } from "gpui-kit";
import { Button, ScrollHandle, h_flex, v_flex } from "gpui-base";
import { appHome, checking, closeOverlay, exec, openOverlay, props, setShared, shared, theme, window } from "herdr";
import { duration, groups, reason, short } from "./format.js";

const SNAPSHOT = "runners.snapshot";
const EVERY = 30;
// Shared state outlives the app, so an old snapshot is not shown as current.
const STALE = 600;
const now = () => Math.floor(Date.now() / 1000);

export default class Runners extends View {
  init(_props, cx) {
    const p = props() ?? {};
    this.bar = Boolean(p.bar);
    this.overlay = p.overlay;
    this.selected = null;
    this.error = null;
    this.busy = false;
    if (!this.bar) {
      this.scroll = ScrollHandle.new();
      this.handle = cx.focus_handle();
      this.handle.focus();
    }
    if (checking()) return;
    this.poll(cx);
    cx.timer.every(5000, (cx) => {
      if (window()?.visible) this.poll(cx);
    });
  }

  // The bar and the list share one snapshot, so whichever finds it old asks.
  poll(cx, force = false) {
    if (this.busy || (!force && now() - Math.max(shared(SNAPSHOT)?.at ?? 0, this.failedAt ?? 0) < EVERY)) return;
    this.busy = true;
    cx.notify();
    cx.spawn(async (cx) => {
      try {
        const r = await exec("python3", [`${appHome()}/mods/runners/collect.py`, "--json"], { timeout: 120000 });
        if (r.code !== 0) throw new Error(r.stderr.trim().split("\n").pop() || "The collector failed");
        const found = JSON.parse(r.stdout);
        if (found.error) throw new Error(found.error);
        setShared(SNAPSHOT, found);
        this.error = null;
        this.failedAt = 0;
      } catch (e) {
        this.error = String(e?.message ?? e);
        this.failedAt = now();
      }
      this.busy = false;
      cx.notify();
    });
  }

  snapshot() {
    const snap = shared(SNAPSHOT);
    return snap && now() - snap.at < STALE ? snap : null;
  }

  jobs() {
    return this.snapshot()?.jobs ?? [];
  }

  key(e, cx) {
    const jobs = this.jobs();
    const ctrl = e.modifiers.control;
    const at = jobs.findIndex((j) => j.id === this.selected);
    const go = (to) => {
      const job = jobs[Math.max(0, Math.min(jobs.length - 1, to))];
      if (!job) return;
      this.selected = job.id;
      this.scroll.scroll_to_item(this.places.get(job.id));
    };
    if (e.key === "down" || (ctrl && e.key === "n")) go(at + 1);
    else if (e.key === "up" || (ctrl && e.key === "p")) go(at - 1);
    else if (e.key === "enter") {
      if (at >= 0) cx.open_url(jobs[at].url);
    } else if (ctrl && e.key === "r") this.poll(cx, true);
    else if (e.key === "escape") return closeOverlay(this.overlay);
    else return;
    cx.stop_propagation();
    cx.notify();
  }

  counts(t, group) {
    return h_flex()
      .gap(8)
      .items_center()
      .flex_none()
      .when(group.running > 0, (el) => el.child(div().text_color(t.foreground).child(`${group.running} running`)))
      .when(group.queued > 0, (el) => el.child(div().text_color(t.working).child(`${group.queued} queued`)));
  }

  renderBar(t) {
    const snap = this.snapshot();
    const found = groups(this.jobs());
    const why = snap && reason(snap);
    const title = this.error ?? why ?? "GitHub runners in use";
    return h_flex()
      .id("runners-bar")
      .size_full()
      .items_center()
      .px(6)
      .bg(t.chrome)
      .border_t(1)
      .border_color(t.border)
      .text_size(11.5)
      .child(
        Button.new("runners-open")
          .h_flex()
          .h(24)
          .px(8)
          .gap(14)
          .items_center()
          .rounded(4)
          .cursor_pointer()
          .hover((s) => s.bg(t.raised))
          .accessibility_label(`GitHub runners. ${title}`)
          .tooltip(title)
          .on_click(() => openOverlay({ mod: "runners", kind: "dialog", width: 860, height: 0.7 }))
          .children(found.map((g) => h_flex().gap(7).items_center().child(div().text_color(t.muted).child(g.system)).child(this.counts(t, g))))
          .when(!found.length, (el) =>
            el.child(
              div()
                .text_color(t.dim)
                .child(snap ? "No active jobs" : "Runners"),
            ),
          )
          .when(Boolean(this.error), (el) => el.child(div().text_color(t.blocked).child(this.error))),
      );
  }

  row(t, job, at) {
    const on = job.id === this.selected;
    const color = job.running ? t.foreground : t.muted;
    return h_flex()
      .id(`job-${job.id}`)
      .h(30)
      .px(10)
      .gap(12)
      .items_center()
      .flex_none()
      .rounded(5)
      .cursor_pointer()
      .bg(on ? t.selected : t.popover)
      .when(!on, (el) => el.hover((s) => s.bg(t.hover)))
      .on_click((_e, cx) => {
        this.selected = job.id;
        cx.open_url(job.url);
        cx.notify();
      })
      .child(
        div()
          .w(116)
          .flex_none()
          .text_color(job.running ? t.foreground : t.working)
          .child(`${job.running ? "running" : "queued"} ${duration(at - job.since)}`),
      )
      .child(div().w(150).flex_none().truncate().font_semibold().text_color(color).child(short(job.repo)))
      .child(div().flex_1().min_w(0).truncate().text_color(color).child(job.name))
      .child(div().w(210).flex_none().truncate().text_color(t.dim).child(`${job.workflow}, ${job.event} on ${job.branch}`))
      .child(div().w(110).flex_none().truncate().text_color(t.dim).child(job.label));
  }

  heading(t, group, why) {
    return v_flex()
      .flex_none()
      .px(10)
      .pt(14)
      .pb(6)
      .gap(3)
      .child(h_flex().gap(10).items_center().child(div().text_size(15).font_semibold().text_color(t.foreground).child(group.system)).child(this.counts(t, group)))
      .child(
        div()
          .text_color(t.muted)
          .truncate()
          .child(group.repos.map((r) => `${r.repo} ${r.count}`).join(", ")),
      )
      .when(Boolean(why), (el) => el.child(div().text_color(t.working).child(why)));
  }

  renderList(t) {
    const snap = this.snapshot();
    const at = now();
    const items = [];
    this.places = new Map();
    for (const group of groups(this.jobs())) {
      items.push(this.heading(t, group, group.system === "macOS" && group.queued ? reason(snap) : null));
      for (const job of group.jobs) {
        this.places.set(job.id, items.length);
        items.push(this.row(t, job, at));
      }
    }
    const status = this.busy ? "Checking…" : snap ? `${snap.repos} repositories, checked ${duration(at - snap.at)} ago` : "";
    const unread = snap?.unread?.length ? `Could not read ${snap.unread.map(short).join(", ")}` : null;
    const empty = snap ? "No active jobs." : (this.error ?? "Asking every repository. The first check takes about 20 seconds.");
    return v_flex()
      .id("runners")
      .size_full()
      .bg(t.popover)
      .text_size(12.5)
      .track_focus(this.handle)
      .on_key_down((e, cx) => this.key(e, cx))
      .child(
        v_flex()
          .id("runners-list")
          .flex_1()
          .min_h(0)
          .px(8)
          .pb(8)
          .overflow_y_scrollbar()
          .track_scroll(this.scroll)
          .children(items)
          .when(!items.length, (el) => el.child(div().p(24).text_color(t.muted).child(empty))),
      )
      .child(
        h_flex()
          .h(34)
          .flex_none()
          .px(18)
          .gap(16)
          .items_center()
          .border_t(1)
          .border_color(t.border)
          .text_size(11.5)
          .text_color(t.dim)
          .child(
            div()
              .flex_1()
              .min_w(0)
              .truncate()
              .text_color(this.error || unread ? t.blocked : t.dim)
              .child(this.error ?? unread ?? status),
          )
          .child("↑↓ select")
          .child("↵ open on GitHub")
          .child("⌃R refresh"),
      );
  }

  render() {
    const t = theme();
    return this.bar ? this.renderBar(t) : this.renderList(t);
  }
}
