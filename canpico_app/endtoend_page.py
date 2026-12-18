"""End to end (CAP-20, #38): the simulated ECU counting row 1's engine speed into a
caterham-can-node, and the node's stream received here, as ./endtoend does. Run, greyed out until
bench mode is armed; while it runs, what's sent and what the stream shows; at the end, the delay
from each count's CAN frame to the stream, the counts lost or out of order, and the datagrams."""
from __future__ import annotations

from gi.repository import Adw, GLib, Gtk

from canpico import connection, ecu, endtoend, safety

from .columns import Columns
from .replay_page import end_text
from .simulate_page import Rows

CARS = ("420R", "620R")
NOW = ("Sent", "Skipped", "Datagrams", "Engine speed")
RESULT = ("Counted", "Shown", "Before the first shown", "Lost", "Older after newer", "Sequence gaps", "Twice")
DELAY = ("Earliest", "Median", "95 %", "Latest", "Node's age, median")


class EndToEndPage(Columns):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.running = False
        self.receiver = None             # tests: a stand-in for endtoend.Receiver
        self.last_rpm = None

        run = Adw.PreferencesGroup(title="Run")
        self.car = Adw.ComboRow(title="Car", model=Gtk.StringList.new(["420R", "620R, inferred"]))
        self.seconds = Adw.SpinRow.new_with_range(5, 3600, 5)
        self.seconds.set_title("Seconds")
        self.seconds.set_value(30)
        self.port = Adw.SpinRow.new_with_range(1024, 65535, 1)
        self.port.set_title("UDP port")
        self.port.set_value(endtoend.PORT)
        self.group = Adw.EntryRow(title="Multicast group")
        self.group.set_text(endtoend.GROUP)
        self.group.connect("changed", lambda *_: self.update(self.win.conn))
        for r in (self.car, self.seconds, self.port, self.group):
            run.add(r)
        self.left.append(run)

        res = Adw.PreferencesGroup(title="Result")
        self.node_row = Adw.ActionRow(title="Node", subtitle="–")
        self.node_row.set_subtitle_lines(1)
        res.add(self.node_row)
        self.result = Rows(res, RESULT)
        self.left.append(res)

        self.button = Gtk.Button(label="Run", halign=Gtk.Align.CENTER, width_request=200,
                                 tooltip_text="Count on CAN and receive the node's stream")
        self.button.add_css_class("pill")
        self.button.add_css_class("suggested-action")
        self.button.connect("clicked", lambda _b: self.toggle())
        self.right.append(self.button)

        now = Adw.PreferencesGroup(title="Now")
        self.state_row = Adw.ActionRow(title="Idle", subtitle="–")
        self.state_row.set_subtitle_lines(1)
        now.add(self.state_row)
        self.now = Rows(now, NOW)
        bench = Adw.ActionRow(title="Bench only", subtitle="The node streams these rows to every display")
        bench.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic"))
        now.add(bench)
        self.right.append(now)

        delay = Adw.PreferencesGroup(title="Delay, ms")
        self.delay = Rows(delay, DELAY)
        self.right.append(delay)
        self.update(None)

    def group_text(self):
        """The group as typed, or None if it isn't an IPv4 multicast address."""
        text = self.group.get_text().strip()
        parts = text.split(".")
        if len(parts) == 4 and all(p.isdigit() and int(p) < 256 for p in parts) and 224 <= int(parts[0]) <= 239:
            return text
        return None

    def toggle(self):
        conn = self.win.conn
        if self.running:
            if conn is not None:
                conn.end_replay()
            return
        if conn is None or not conn.connected:
            self.win.refuse("Connect first")
            return
        group = self.group_text()
        if group is None:
            self.win.refuse("The multicast group: an address from 224.0.0.0 to 239.255.255.255")
            return
        job = connection.EndToEndJob(ecu.PROFILES[CARS[self.car.get_selected()]], seconds=self.seconds.get_value(),
                                     stream_port=int(self.port.get_value()), group=group, receiver=self.receiver)
        try:
            conn.end_to_end(job)
        except safety.Refused as e:
            self.win.refuse(e)

    def on_event(self, event):
        if isinstance(event, connection.EndToEndStarted):
            self.running = True
            self.state_row.set_title("Waiting for the stream")
            self.state_row.set_subtitle(f"UDP port {event.job.stream_port}")
            self.state_row.set_tooltip_text(None)
            self.last_rpm = None
            self.now.show({})
            self.result.show({})
            self.delay.show({})
            self.node_row.set_subtitle("–")
        elif isinstance(event, endtoend.Live) and self.running:
            p = event.progress
            self.last_rpm = event.last_rpm
            self.state_row.set_title("Counting")
            self.state_row.set_subtitle(f"{p.elapsed:.0f} of {self.seconds.get_value():.0f} s")
            self.now.show({"Sent": p.sent, "Skipped": p.skipped, "Datagrams": event.received,
                           "Engine speed": "–" if event.last_rpm is None else f"{event.last_rpm:.0f}"})
        elif isinstance(event, connection.EndToEndEnded):
            self.running = False
            run = event.run
            if run is None or run.sim is None:
                if event.no_stream:
                    self.state_row.set_title("No stream heard")
                    self.state_row.set_subtitle(f"UDP port {event.job.stream_port}")
                else:
                    self.state_row.set_title("Can't run" if event.why else "Stopped")
                    self.state_row.set_subtitle(GLib.markup_escape_text(event.why or "Before counting"))
                self.state_row.set_tooltip_text(event.why)
            else:
                self._result(run)
        self.update(self.win.conn)

    def _result(self, run):
        c, r = run.outcome, run.sim
        self.state_row.set_title(end_text(r) if r.why else "Every count arrived" if c.whole else "Counts missing")
        self.state_row.set_subtitle(f"{r.elapsed:.1f} s")
        self.node_row.set_subtitle(GLib.markup_escape_text(endtoend.node_text(c.node)))
        self.node_row.set_tooltip_text(endtoend.node_text(c.node))
        d, a = c.delay() or {}, c.age() or {}

        def ms(x):
            return None if x is None else f"{x:.1f}"
        self.now.show({"Sent": r.state.get("sent"), "Skipped": r.state.get("skipped"),
                       "Datagrams": c.values + c.statuses + c.frames,
                       "Engine speed": "–" if self.last_rpm is None else f"{self.last_rpm:.0f}"})
        self.result.show({"Counted": c.counted, "Shown": c.seen, "Before the first shown": c.before,
                          "Lost": len(c.lost), "Older after newer": c.backwards, "Sequence gaps": c.missing_seq,
                          "Twice": c.duplicates})
        self.delay.show({"Earliest": ms(d.get("min")), "Median": ms(d.get("median")), "95 %": ms(d.get("p95")),
                         "Latest": ms(d.get("max")), "Node's age, median": ms(a.get("median"))})

    def on_offline(self):
        if self.running:
            self.running = False
            self.state_row.set_title("Stopped")
        self.update(self.win.conn)

    def update(self, conn):
        on = conn is not None and conn.connected
        armed = on and conn.armed
        busy = on and (conn.beaconing or conn.job is not None
                       or (conn.session is not None and conn.session.recording is not None))
        self.button.set_label("Stop run" if self.running else "Run")
        for c in ("suggested-action", "destructive-action"):
            self.button.remove_css_class(c)
        self.button.add_css_class("destructive-action" if self.running else "suggested-action")
        can_start = armed and not busy and conn.state in ("listen", "ack") and self.group_text() is not None
        self.button.set_sensitive(self.running or bool(can_start))
        for w in (self.car, self.seconds, self.port, self.group):
            w.set_sensitive(not self.running)
