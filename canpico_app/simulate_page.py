"""Simulate (CAP-15): a simulated ECU on the CANPico, the car's broadcast and answers to read
requests; the car, the values, the broadcast ID, the answers' delay and the share left
unanswered (both changeable while it runs); Simulate, greyed out until bench mode is armed; its
counts and the values it is sending. Faults (CAP-18): one at a time, injected while it runs, each
saying what it tests."""
from __future__ import annotations

from gi.repository import Adw, Gtk

from canpico import connection, create, ecu, faults, safety, simulator

from .columns import Columns
from .replay_page import end_text, id_text

CARS = ("420R", "620R")
COUNTS = ("Broadcast sent", "Skipped", "Answered", "Unanswered", "Dropped", "Longest gap, µs", "Held by faults",
          "Other frames heard", "Fault")
KINDS = list(faults.KINDS)
VALUES = {"bitrate": ("Bitrate, bit/s", "250000"), "unknown": ("ID, hex", "18FF0003"), "short": ("Bytes", "4"),
          "late": ("Delay, ms", "300"), "cut": ("Bytes cut", "1")}
SHOWN = (("Engine speed", "rpm", 0), ("Coolant temperature", "°C", 1), ("Air temperature", "°C", 1),
         ("Supply voltage", "V", 1), ("Throttle sensor", "V", 2), ("Throttle site", "", 1),
         ("Ignition advance", "°", 1), ("Injection time", "ms", 2), ("Lambda", "", 2))


class Rows:
    """Rows of a name and a number on the right, fixed in place: – when there's nothing."""

    def __init__(self, group, names):
        self.labels = {}
        for name in names:
            row = Adw.ActionRow(title=name)
            label = Gtk.Label(label="–", xalign=1, width_chars=10)
            label.add_css_class("numeric")
            row.add_suffix(label)
            group.add(row)
            self.labels[name] = label

    def show(self, values):
        for name, label in self.labels.items():
            v = values.get(name)
            label.set_label("–" if v is None else v if isinstance(v, str) else f"{v:,}")


class SimulatePage(Columns):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.running = False
        self.job = None

        car = Adw.PreferencesGroup(title="ECU")
        self.car = Adw.ComboRow(title="Car", model=Gtk.StringList.new(["420R", "620R, inferred"]))
        self.car.connect("notify::selected", lambda *_: self._car_changed())
        self.values = Adw.ComboRow(title="Values", model=Gtk.StringList.new(["Made-up drive", "Held"]))
        self.bid = Adw.EntryRow(title="Broadcast ID, hex")
        self.bid.connect("changed", lambda *_: self._changed())
        for r in (self.car, self.values, self.bid):
            car.add(r)
        self.left.append(car)

        answers = Adw.PreferencesGroup(title="Answers")
        self.delay = Adw.SpinRow.new_with_range(0, 1000, 1)
        self.delay.set_title("Delay, ms")
        self.unanswered = Adw.SpinRow.new_with_range(0, 100, 1)
        self.unanswered.set_title("Unanswered, %")
        for w in (self.delay, self.unanswered):
            w.connect("notify::value", lambda *_: self._settings())
            answers.add(w)
        self.left.append(answers)

        fault = Adw.PreferencesGroup(title="Faults")
        self.inject_button = Gtk.Button(label="Inject", valign=Gtk.Align.CENTER,
                                        tooltip_text="Start this fault now, while simulating")
        self.inject_button.connect("clicked", lambda _b: self.inject())
        fault.set_header_suffix(self.inject_button)
        self.fault_kind = Adw.ComboRow(title="Fault",
                                       model=Gtk.StringList.new([faults.KINDS[k].title for k in KINDS]))
        self.fault_kind.set_subtitle_lines(2)
        self.fault_kind.connect("notify::selected", lambda *_: self._kind_changed())
        self.fault_value = Adw.EntryRow(title="Value")
        self.fault_value.connect("changed", lambda *_: self._fault_changed())
        self.fault_seconds = Adw.SpinRow.new_with_range(0.1, faults.MAX_SECONDS, 0.1)
        self.fault_seconds.set_digits(1)
        self.fault_seconds.set_title("For, s")
        self.fault_seconds.set_value(3)
        for r in (self.fault_kind, self.fault_value, self.fault_seconds):
            fault.add(r)
        self.left.append(fault)

        self.button = Gtk.Button(label="Simulate", halign=Gtk.Align.CENTER, width_request=200,
                                 tooltip_text="Send the broadcast and answer read requests")
        self.button.add_css_class("pill")
        self.button.add_css_class("suggested-action")
        self.button.connect("clicked", lambda _b: self.toggle())
        self.right.append(self.button)

        now = Adw.PreferencesGroup(title="Simulator")
        self.state_row = Adw.ActionRow(title="Idle", subtitle="–")
        self.state_row.set_subtitle_lines(2)
        now.add(self.state_row)
        self.counts = Rows(now, COUNTS)
        bench = Adw.ActionRow(title="Bench only", subtitle="Transmits on the ECU's IDs")
        bench.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic"))
        now.add(bench)
        self.right.append(now)

        sending = Adw.PreferencesGroup(title="Sending")
        self.shown = Rows(sending, [f"{n}, {u}" if u else n for n, u, _ in SHOWN])
        self.right.append(sending)
        self._kind_changed()
        self._car_changed()

    # Settings.

    def profile(self):
        return ecu.PROFILES[CARS[self.car.get_selected()]]

    def _car_changed(self):
        p = self.profile()
        self.bid.set_text(id_text(p.id, p.ext))
        self._changed()

    def broadcast_id(self):
        """(id, extended) typed, or None if it isn't an ID."""
        try:
            return create.parse_id(self.bid.get_text())
        except create.Invalid:
            return None

    def _changed(self):
        ok = self.broadcast_id() is not None
        if ok:
            self.bid.remove_css_class("error")
        else:
            self.bid.add_css_class("error")
        self.update(self.win.conn)

    def _kind_changed(self):
        k = KINDS[self.fault_kind.get_selected()]
        self.fault_kind.set_subtitle(faults.KINDS[k].tests)
        title, default = VALUES.get(k, ("Value", ""))
        self.fault_value.set_title(title)
        self.fault_value.set_text(default)
        self.fault_value.set_sensitive(k in VALUES)
        self._fault_changed()

    def fault(self):
        """The fault set, checked against the simulation running (or to be run). Raises faults.Invalid."""
        k = KINDS[self.fault_kind.get_selected()]
        v = self.fault_value.get_text().strip() if k in VALUES else ""
        if k == "late" and v.isdigit():
            v += " ms"
        job = self.job if self.running else None
        p = job.profile if job else self.profile()
        bid = (job.broadcast_id if job else self.broadcast_id()) or (p.id, p.ext)
        bitrate = self.win.conn.bitrate if self.win.conn is not None else 500000
        return faults.parse(f"{k} {v} for {self.fault_seconds.get_value():g} s", bitrate, bid)

    def _fault_changed(self):
        try:
            self.fault()
            self.fault_value.remove_css_class("error")
        except faults.Invalid:
            if KINDS[self.fault_kind.get_selected()] in VALUES:
                self.fault_value.add_css_class("error")
        self.update(self.win.conn)

    def inject(self):
        conn = self.win.conn
        try:
            f = self.fault()
            if conn is None:
                raise safety.Refused("Not simulating")
            conn.inject_fault(f)
        except (safety.Refused, faults.Invalid) as e:
            self.win.refuse(e)

    def _settings(self):
        conn = self.win.conn
        if self.running and conn is not None:
            conn.sim_settings(self.delay.get_value(), self.unanswered.get_value())

    # Simulating.

    def toggle(self):
        conn = self.win.conn
        if self.running:
            if conn is not None:
                conn.end_replay()
            return
        if conn is None or not conn.connected:
            self.win.refuse("Connect first")
            return
        bid = self.broadcast_id()
        if bid is None:
            self.win.refuse("Not an ID")
            return
        p = self.profile()
        job = connection.SimJob(p, held=self.values.get_selected() == 1, delay_ms=int(self.delay.get_value()),
                                unanswered=int(self.unanswered.get_value()),
                                broadcast_id=None if bid == (p.id, p.ext) else bid)
        try:
            conn.simulate(job)
        except safety.Refused as e:
            self.win.refuse(e)

    def on_event(self, event):
        if isinstance(event, connection.SimStarted):
            self.running, self.job = True, event.job
            job = event.job
            cid, ext = job.broadcast_id or (job.profile.id, job.profile.ext)
            self.state_row.set_title("Simulating")
            self.state_row.set_subtitle(f"The {job.profile.name}, broadcast on {id_text(cid, ext)}")
            self.counts.show({**dict.fromkeys(COUNTS, 0), "Fault": "None"})
            self._show_values(0.0)
        elif isinstance(event, simulator.Injected) and self.running:
            self.counts.labels["Fault"].set_label(event.fault.info.title)
        elif isinstance(event, simulator.Progress) and self.running:
            self.counts.show(dict(zip(COUNTS, (event.sent, event.skipped, event.answered, event.unanswered,
                                               event.dropped, event.gap_max_us, event.held, event.others,
                                               faults.KINDS[event.fault].title if event.fault else "None"))))
            self._show_values(event.elapsed)
        elif isinstance(event, connection.SimEnded):
            self.running = False
            st = event.result.state
            self.state_row.set_title(end_text(event.result))
            self.state_row.set_subtitle(f"{event.result.elapsed:.1f} s")
            self.counts.show(dict(zip(COUNTS, (st.get("sent"), st.get("skipped"), st.get("answered"),
                                               st.get("unanswered"), st.get("dropped"), st.get("gap_max_us"),
                                               st.get("held"), st.get("others", 0), "None"))))
        self.update(self.win.conn)

    def _show_values(self, t):
        vals = self.job.values(t)
        self.shown.show({(f"{n}, {u}" if u else n): f"{vals[n]:,.{d}f}" for n, u, d in SHOWN if n in vals})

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
        self.button.set_label("Stop simulating" if self.running else "Simulate")
        for c in ("suggested-action", "destructive-action"):
            self.button.remove_css_class(c)
        self.button.add_css_class("destructive-action" if self.running else "suggested-action")
        can_start = armed and not busy and conn.state in ("listen", "ack") and self.broadcast_id() is not None
        self.button.set_sensitive(self.running or bool(can_start))
        for w in (self.car, self.values, self.bid):
            w.set_sensitive(not self.running)
        try:
            ok = self.fault() is not None
        except faults.Invalid:
            ok = False
        self.inject_button.set_sensitive(self.running and ok)
