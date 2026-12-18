"""Watch (CAP-13): the bus's health, a table per ID, the broadcast's values and timing, the polls,
a graph of one value, and the trace, each on its own screen (CAP-23)."""
from __future__ import annotations

import time

from gi.repository import GLib, Gtk

from canpico import ecu

from .graph import Graph
from .instrument import BROADCAST, Readout, Readouts, Screen, identity

TRACE_LINES = 2000
FPS = "fps"
BLANK = "  "                     # where an ID without an identity colour has no mark


def fmt_id(cid, ext):
    return f"{cid:08X}" if ext else f"     {cid:03X}"


def esc(s):
    return GLib.markup_escape_text(s)


def mark(cid, ext):
    """A square in the ID's identity colour before it, or two spaces: the ID itself stays in the ink."""
    colour = identity(cid, ext)
    return f'<span foreground="{colour}">■</span> ' if colour else BLANK


def data_markup(data, changed):
    if data is None:
        return "<i>masked</i>"
    parts = []
    for i, b in enumerate(data):
        h = f"{b:02X}"
        parts.append(f'<span weight="bold" foreground="#ffffff">{h}</span>' if changed >> i & 1 else h)
    return " ".join(parts)


def num(x, unit=""):
    if x is None:
        return "–"
    s = f"{x:.0f}" if abs(x) >= 100 else f"{x:.1f}" if abs(x) >= 10 else f"{x:.2f}"
    return f"{s} {unit}".rstrip()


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

        # The measurement bar.
        bar = Gtk.Box(spacing=28)
        bar.add_css_class("screen")
        bar.add_css_class("measure-bar")
        self.stats = {}
        for key, caption, unit, chars in (("fps", "Frames", "/s", 6), ("load", "Bus load", "%", 6),
                                          ("errors", "Error events", "", 6), ("cause", "Likely cause", "", 22),
                                          ("overflows", "Queue full", "", 5), ("missed", "Frames missed", "", 6),
                                          ("lost", "Lost on USB", "", 6)):
            r = Readout(caption, unit, chars, size="large" if key in ("fps", "load") else None)
            if key == "cause":
                r.set_hexpand(True)
            bar.append(r)
            self.stats[key] = r.value
        self.append(bar)

        vpaned = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL, vexpand=True, wide_handle=True,
                           shrink_start_child=False, shrink_end_child=False)
        hpaned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, wide_handle=True,
                           shrink_start_child=False, shrink_end_child=False, position=780)

        # The IDs and the graph.
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_start=12, margin_top=10,
                       margin_bottom=6, margin_end=4)
        ids = Screen("IDs", spacing=6)
        ids.set_vexpand(True)
        self.ids_head = mono()
        self.ids_head.remove_css_class("monospace")
        self.ids_head.add_css_class("id-head")
        self.ids_head.set_markup(esc(f"{BLANK}{'ID':>8}  {'Count':>8} {'Rate/s':>7} {'Period':>7} "
                                     f"{'Jitter':>6}  Data"))
        self.ids = mono(0)
        self.ids.add_css_class("id-table")
        scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True, child=self.ids)
        scroll.add_css_class("screen-scroll")
        ids.append(self.ids_head)
        ids.append(scroll)
        left.append(ids)

        graph = Screen("Graph", spacing=6)
        self.series = Gtk.StringList.new(["Frames a second"])
        self.series_keys = [FPS]
        self.choose = Gtk.DropDown(model=self.series, valign=Gtk.Align.CENTER)
        self.choose.add_css_class("flat")
        self.choose.connect("notify::selected", lambda *_: self._graph_now())
        graph.head.append(self.choose)
        self.graph = Graph()
        graph.append(self.graph)
        left.append(graph)
        errors = Screen("Error events", spacing=6)
        self.errors = mono(2)
        errors.append(self.errors)
        left.append(errors)
        hpaned.set_start_child(left)

        # The broadcast, its timing, the polls and the errors.
        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_start=4, margin_end=12,
                       margin_top=10, margin_bottom=6)
        values = Screen("Broadcast")
        self.values_head = values.title
        self.values = Gtk.Grid(column_spacing=18, row_spacing=10, column_homogeneous=True)
        self.value_labels = {}
        self.no_values = Gtk.Label(label="No broadcast", xalign=0)
        self.no_values.add_css_class("dim-label")
        self.values.attach(self.no_values, 0, 0, 3, 1)
        values.append(self.values)
        side.append(values)

        timing = Screen("Broadcast timing")
        self.timing = Gtk.Grid(column_spacing=18, row_spacing=10, column_homogeneous=True)
        self.row_periods = {}
        self.late = Readout("Late", "", 5, size="small")
        self.gaps = Readout("Gaps", "", 5, size="small")
        self.timing.attach(self.late, 0, 1, 1, 1)
        self.timing.attach(self.gaps, 1, 1, 1, 1)
        timing.append(self.timing)
        side.append(timing)

        polls = Screen("Polls")
        self.poll_counts = Readouts(("Requests", "Replies", "Unanswered", "Identify"), columns=4, chars=5)
        for r in self.poll_counts.readouts.values():
            r.add_css_class("small")
        self.polls = mono(4)
        polls.append(self.poll_counts)
        polls.append(self.polls)
        side.append(polls)

        hpaned.set_end_child(Gtk.ScrolledWindow(child=side, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                                width_request=400))
        vpaned.set_start_child(hpaned)

        # The trace.
        trace = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_start=12, margin_end=12,
                        margin_top=6, margin_bottom=10)
        tbar = Gtk.Box(spacing=8)
        title = Gtk.Label(label="Trace", xalign=0)
        title.add_css_class("heading")
        tbar.append(title)
        self.search = Gtk.SearchEntry(placeholder_text="ID or bytes", width_chars=24)
        self.search.add_css_class("mono")
        self.search.connect("search-changed", self._filtered)
        tbar.append(self.search)
        self.pause = Gtk.ToggleButton(label="Pause", tooltip_text="Pause the trace (Ctrl+P)")
        self.pause.connect("toggled", lambda b: setattr(self, "paused", b.get_active()))
        tbar.append(self.pause)
        clear = Gtk.Button(label="Clear")
        clear.connect("clicked", lambda _b: self.buffer.set_text(""))
        tbar.append(clear)
        trace.append(tbar)
        self.text = Gtk.TextView(editable=False, cursor_visible=False, monospace=True, left_margin=10,
                                 top_margin=6, bottom_margin=6)
        self.text.add_css_class("trace")
        self.buffer = self.text.get_buffer()
        self.trace_scroll = Gtk.ScrolledWindow(vexpand=True, child=self.text, min_content_height=120)
        self.trace_scroll.add_css_class("screen")
        self.trace_scroll.add_css_class("screen-scroll")
        trace.append(self.trace_scroll)
        vpaned.set_end_child(trace)
        vpaned.set_position(520)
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
        st["load"].set_label(f"{snap['load'] * 100:.1f}")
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
            rows.append(mark(r["id"], r["ext"]) + line + data_markup(r["data"], r["changed"]))
        self.ids.set_markup("\n".join(rows) if rows else '<span alpha="60%">No frames yet</span>')

    def _values(self, snap):
        seen = {}
        for (profile, name), (x, t) in snap["values"].items():
            seen.setdefault(profile, {})[name] = (x, t)
        self.no_values.set_visible(not seen)
        if not seen:
            self.values_head.set_label("Broadcast")
            for readout, _val in self.value_labels.values():
                readout.set_visible(False)
            return
        pname = max(seen, key=lambda p: len(seen[p]))
        p = ecu.PROFILES[pname]
        self.values_head.set_label(f"{p.name} broadcast" + (", inferred" if p.inferred else ""))
        for i, v in enumerate(p.values):
            key = (pname, v.name)
            if key not in self.value_labels:
                readout = Readout(v.name, v.units, 6)
                self.values.attach(readout, i % 3, 1 + i // 3, 1, 1)
                self.value_labels[key] = (readout, readout.value)
                if key not in self.series_keys:
                    self.series_keys.append(key)
                    self.series.append(f"{v.name} ({pname})")
            got = seen[pname].get(v.name)
            stale = got is None or snap["now"] - got[1] > 1.0
            self.value_labels[key][0].set(num(got[0]) if got else "–", stale)
        for key, (readout, _val) in self.value_labels.items():
            readout.set_visible(key[0] == pname)

    def _timing(self, snap):
        t = snap["timing"]
        new = [row for row in t["rows"] if row not in self.row_periods]
        if new:
            for r in self.row_periods.values():
                self.timing.remove(r)
            for row in new:
                self.row_periods[row] = Readout(f"Row {row}", "ms", 5, size="small")
            for n, row in enumerate(sorted(self.row_periods)):      # in row order, whatever came first
                self.timing.attach(self.row_periods[row], n % 4, 2 + n // 4, 1, 1)
        for row, r in self.row_periods.items():
            ms = t["rows"].get(row)
            r.set("–" if ms is None else f"{ms:.1f}")
        self.late.set(f"{t['late']}" if t["rows"] else "–")
        self.gaps.set(f"{t['gaps']}" if t["rows"] else "–")

    def _polls(self, snap):
        p = snap["polls"]
        self.poll_counts.show({"Requests": p["requests"], "Replies": p["replies"], "Unanswered": p["unanswered"],
                               "Identify": p["identify"]})
        lines = []
        for q in reversed(p["recent"][-4:]):
            page = "identify" if q["page"] == "identify" else f"{q['page']:02X}" if isinstance(q["page"], int) else "?"
            addrs = " ".join(f"{a:02X}" for a in q["addresses"][:8])
            reply = q["reply"]
            got = "masked" if reply == "masked" else "no reply" if reply is None else " ".join(f"{b:02X}" for b in reply[:8])
            delay = f"{q['delay_ms']:.1f} ms" if q["delay_ms"] is not None else ""
            lines.append(f"{page:>8} {addrs:<14} → {got:<14} {delay:>8}")
        self.polls.set_markup(esc("\n".join(lines)) if lines else '<span alpha="60%">No polls</span>')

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
        self.graph.show(snap["series"].get(key, []), snap["now"] if key == FPS else self._latest(snap, key), units,
                        None if key == FPS else BROADCAST)       # a broadcast value wears the broadcast's colour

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
            stamp = f"{time.strftime('%H:%M:%S', time.localtime(t))}.{int(t % 1 * 1000):03d}"
            lines.append(f'<span alpha="55%">{stamp}</span>  {mark(cid, ext)}{ident:>8}  '
                         f'<span alpha="55%">[{dlc}]</span>  {esc(data_s)}')
        if not lines:
            return
        end = self.buffer.get_end_iter()
        self.buffer.insert_markup(end, ("\n" if self.buffer.get_char_count() else "") + "\n".join(lines), -1)
        extra = self.buffer.get_line_count() - TRACE_LINES
        if extra > 0:
            self.buffer.delete(self.buffer.get_start_iter(), self.buffer.get_iter_at_line(extra)[1])
        adj = self.trace_scroll.get_vadjustment()
        GLib.idle_add(lambda: (adj.set_value(adj.get_upper()), False)[1])
