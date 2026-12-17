"""Watch (CAP-13): the bus's health, a table per ID, the broadcast's values and timing, the polls,
a graph of one value, and the trace."""
from __future__ import annotations

import time

from gi.repository import GLib, Gtk, Pango

from canpico import ecu

from .graph import Graph

TRACE_LINES = 2000
FPS = "fps"


def fmt_id(cid, ext):
    return f"{cid:08X}" if ext else f"     {cid:03X}"


def esc(s):
    return GLib.markup_escape_text(s)


def data_markup(data, changed):
    if data is None:
        return "<i>masked</i>"
    parts = []
    for i, b in enumerate(data):
        h = f"{b:02X}"
        parts.append(f"<b>{h}</b>" if changed >> i & 1 else h)
    return " ".join(parts)


def num(x, unit=""):
    if x is None:
        return "–"
    s = f"{x:.0f}" if abs(x) >= 100 else f"{x:.1f}" if abs(x) >= 10 else f"{x:.2f}"
    return f"{s} {unit}".rstrip()


def stat(caption, chars=9):
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    value = Gtk.Label(label="–", xalign=0, width_chars=chars, max_width_chars=chars, ellipsize=Pango.EllipsizeMode.END)
    value.add_css_class("stat-value")
    cap = Gtk.Label(label=caption, xalign=0)
    cap.add_css_class("stat-caption")
    box.append(value)
    box.append(cap)
    return box, value


def card(title, child):
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    box.add_css_class("card")
    box.add_css_class("watch-card")
    head = Gtk.Label(label=title, xalign=0)
    head.add_css_class("heading")
    box.append(head)
    box.append(child)
    return box, head


def mono(lines=1):
    lab = Gtk.Label(xalign=0, yalign=0, use_markup=True, selectable=False, lines=lines)
    lab.add_css_class("monospace")
    return lab


class WatchPage(Gtk.Box):
    def __init__(self, win):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.win = win
        self.monitor = None
        self.seq = 0
        self.paused = False
        self.filter = ""

        health = Gtk.Box(spacing=24, margin_start=18, margin_end=18, margin_top=12, margin_bottom=12)
        self.stats = {}
        for key, caption, chars in (("fps", "Frames a second", 7), ("load", "Bus load", 7),
                                    ("errors", "Error events", 8), ("cause", "Likely cause", 22),
                                    ("overflows", "Queue full", 6), ("missed", "Frames missed", 7),
                                    ("lost", "Lost on USB", 7)):
            box, value = stat(caption, chars)
            health.append(box)
            self.stats[key] = value
        self.append(health)
        self.append(Gtk.Separator())

        vpaned = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL, vexpand=True, wide_handle=True,
                           shrink_start_child=False, shrink_end_child=False)
        hpaned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, wide_handle=True,
                           shrink_start_child=False, shrink_end_child=False, position=760)

        ids_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin_start=12, margin_top=8)
        self.ids_head = mono()
        self.ids_head.set_markup("<b>" + esc(f"{'ID':>8}  {'Count':>8} {'Rate/s':>7} {'Period':>7} "
                                              f"{'Jitter':>6}  Data") + "</b>")
        self.ids = mono(0)
        scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True, child=self.ids)
        ids_box.append(self.ids_head)
        ids_box.append(scroll)
        graph_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.series = Gtk.StringList.new(["Frames a second"])
        self.series_keys = [FPS]
        self.choose = Gtk.DropDown(model=self.series, halign=Gtk.Align.START)
        self.choose.connect("notify::selected", lambda *_: self._graph_now())
        self.graph = Graph()
        graph_box.append(self.choose)
        graph_box.append(self.graph)
        graph_card = card("Graph", graph_box)[0]
        graph_card.set_margin_bottom(8)
        graph_card.set_margin_end(4)
        ids_box.append(graph_card)
        hpaned.set_start_child(ids_box)

        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_start=12, margin_end=12,
                       margin_top=8, margin_bottom=8)
        self.values = Gtk.Grid(column_spacing=12, row_spacing=2)
        values_card, self.values_head = card("Broadcast", self.values)
        self.value_labels = {}
        self.no_values = Gtk.Label(label="No broadcast", xalign=0)
        self.no_values.add_css_class("dim-label")
        self.values.attach(self.no_values, 0, 0, 2, 1)
        side.append(values_card)
        self.timing = mono(2)
        side.append(card("Broadcast timing", self.timing)[0])
        self.polls = mono(8)
        side.append(card("Polls", self.polls)[0])
        self.errors = mono(2)
        side.append(card("Error events", self.errors)[0])
        hpaned.set_end_child(Gtk.ScrolledWindow(child=side, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                                width_request=380))
        vpaned.set_start_child(hpaned)

        trace = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_start=12, margin_end=12,
                        margin_top=6, margin_bottom=6)
        bar = Gtk.Box(spacing=8)
        title = Gtk.Label(label="Trace", xalign=0)
        title.add_css_class("heading")
        bar.append(title)
        self.search = Gtk.SearchEntry(placeholder_text="ID or bytes", width_chars=24)
        self.search.connect("search-changed", self._filtered)
        bar.append(self.search)
        self.pause = Gtk.ToggleButton(label="Pause", tooltip_text="Pause the trace (Ctrl+P)")
        self.pause.connect("toggled", lambda b: setattr(self, "paused", b.get_active()))
        bar.append(self.pause)
        clear = Gtk.Button(label="Clear")
        clear.connect("clicked", lambda _b: self.buffer.set_text(""))
        bar.append(clear)
        trace.append(bar)
        self.text = Gtk.TextView(editable=False, cursor_visible=False, monospace=True)
        self.buffer = self.text.get_buffer()
        self.trace_scroll = Gtk.ScrolledWindow(vexpand=True, child=self.text, min_content_height=120)
        trace.append(self.trace_scroll)
        vpaned.set_end_child(trace)
        vpaned.set_position(470)
        self.append(vpaned)
        self._last_snap = None

    def attach(self, monitor):
        self.monitor, self.seq = monitor, 0
        self.buffer.set_text("")

    def wanted(self):
        i = self.choose.get_selected()
        return (self.series_keys[i],) if 0 <= i < len(self.series_keys) else ()

    def toggle_pause(self):
        self.pause.set_active(not self.pause.get_active())

    def _filtered(self, entry):
        self.filter = entry.get_text().strip().upper().replace("0X", "")

    def _graph_now(self):
        if self.monitor is not None:
            self.refresh(self.monitor.snapshot(since=self.seq, series=self.wanted()))

    # Refreshing, four times a second.

    def refresh(self, snap):
        if snap is None:
            return
        self._last_snap = snap
        st = self.stats
        st["fps"].set_label(f"{snap['fps']}")
        st["load"].set_label(f"{snap['load'] * 100:.1f} %")
        st["errors"].set_label(f"{snap['error_total']}")
        st["cause"].set_label(snap["cause"] or "–")
        st["overflows"].set_label(f"{snap['overflows']}")
        st["missed"].set_label(f"{snap['missed_frames']}")
        st["lost"].set_label(f"{snap['usb_lost']}")
        self._ids(snap)
        self._values(snap)
        self._timing(snap)
        self._polls(snap)
        self._errors(snap)
        self._graph(snap)
        self._trace(snap)

    def _ids(self, snap):
        rows = []
        for r in snap["ids"]:
            per = num(r["period_ms"], "ms") if r["period_ms"] is not None else "–"
            jit = num(r["jitter_ms"]) if r["jitter_ms"] is not None else "–"
            line = esc(f"{fmt_id(r['id'], r['ext']):>8}  {r['count']:>8} {r['rate']:>7.1f} {per:>7} {jit:>6}  ")
            rows.append(line + data_markup(r["data"], r["changed"]))
        self.ids.set_markup("\n".join(rows) if rows else "<i>No frames yet</i>")

    def _values(self, snap):
        seen = {}
        for (profile, name), (x, t) in snap["values"].items():
            seen.setdefault(profile, {})[name] = (x, t)
        self.no_values.set_visible(not seen)
        if not seen:
            self.values_head.set_label("Broadcast")
            for name, val in self.value_labels.values():
                name.set_visible(False)
                val.set_visible(False)
            return
        pname = max(seen, key=lambda p: len(seen[p]))
        p = ecu.PROFILES[pname]
        self.values_head.set_label(f"{p.name} broadcast" + (", inferred" if p.inferred else ""))
        for i, v in enumerate(p.values):
            key = (pname, v.name)
            if key not in self.value_labels:
                name = Gtk.Label(label=v.name, xalign=0)
                val = Gtk.Label(label="–", xalign=1, width_chars=10)
                val.add_css_class("numeric")
                self.values.attach(name, 0, i + 1, 1, 1)
                self.values.attach(val, 1, i + 1, 1, 1)
                self.value_labels[key] = (name, val)
                if key not in self.series_keys:
                    self.series_keys.append(key)
                    self.series.append(f"{v.name} ({pname})")
            got = seen[pname].get(v.name)
            stale = got is None or snap["now"] - got[1] > 1.0
            self.value_labels[key][1].set_label(num(got[0], v.units) if got else "–")
            self.value_labels[key][1].set_opacity(0.5 if stale else 1.0)
        for key, (name, val) in self.value_labels.items():
            vis = key[0] == pname
            name.set_visible(vis)
            val.set_visible(vis)

    def _timing(self, snap):
        t = snap["timing"]
        if not t["rows"]:
            self.timing.set_markup("<i>No broadcast</i>")
            return
        rows = "  ".join(f"{r}: {ms:.1f}" for r, ms in t["rows"].items())
        self.timing.set_markup(esc(f"Row period, ms  {rows}\nLate {t['late']}   Gaps {t['gaps']}"))

    def _polls(self, snap):
        p = snap["polls"]
        lines = [f"Requests {p['requests']}  Replies {p['replies']}  Unanswered {p['unanswered']}  "
                 f"Identify {p['identify']}"]
        for q in reversed(p["recent"][-6:]):
            page = "identify" if q["page"] == "identify" else f"{q['page']:02X}" if isinstance(q["page"], int) else "?"
            addrs = " ".join(f"{a:02X}" for a in q["addresses"][:8])
            reply = q["reply"]
            got = "masked" if reply == "masked" else "no reply" if reply is None else " ".join(f"{b:02X}" for b in reply[:8])
            delay = f"{q['delay_ms']:.1f} ms" if q["delay_ms"] is not None else ""
            lines.append(f"{page:>8} {addrs:<23} → {got:<23} {delay}")
        self.polls.set_markup(esc("\n".join(lines)))

    def _errors(self, snap):
        e = snap["errors"]
        kinds = "  ".join(f"{k} {n}" for k, n in sorted(e.items())) or "None"
        self.errors.set_markup(esc(f"{kinds}\nOverflows {snap['overflows']}, missing frames {snap['missed_frames']}, "
                                   f"error events {snap['missed_errors']}"))

    def _graph(self, snap):
        keys = self.wanted()
        if not keys:
            return
        key = keys[0]
        units = "frames/s" if key == FPS else ecu.PROFILES[key[0]].by_name[key[1]].units
        self.graph.show(snap["series"].get(key, []), snap["now"] if key == FPS else self._latest(snap, key), units)

    def _latest(self, snap, key):
        got = snap["values"].get(key)
        return max(got[1], snap["now"]) if got else snap["now"]

    def _trace(self, snap):
        new = snap["trace"]
        if not new:
            return
        self.seq = new[-1][0]
        if self.paused:
            return
        lines = []
        f = self.filter
        for _, t, cid, ext, rtr, dlc, data in new:
            data_s = "masked" if data is None else "remote" if rtr else " ".join(f"{b:02X}" for b in data)
            ident = fmt_id(cid, ext).strip()
            if f and f not in ident and f not in data_s.replace(" ", "") and f not in data_s:
                continue
            lines.append(f"{time.strftime('%H:%M:%S', time.localtime(t))}.{int(t % 1 * 1000):03d}  "
                         f"{ident:>8}  [{dlc}]  {data_s}")
        if not lines:
            return
        end = self.buffer.get_end_iter()
        self.buffer.insert(end, ("\n" if self.buffer.get_char_count() else "") + "\n".join(lines))
        extra = self.buffer.get_line_count() - TRACE_LINES
        if extra > 0:
            self.buffer.delete(self.buffer.get_start_iter(), self.buffer.get_iter_at_line(extra)[1])
        adj = self.trace_scroll.get_vadjustment()
        GLib.idle_add(lambda: (adj.set_value(adj.get_upper()), False)[1])
