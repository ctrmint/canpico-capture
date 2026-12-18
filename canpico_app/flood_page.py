"""Flood (CAP-17): frames made on the CANPico itself, as fast as the bus takes them, at a rate, a
bus load, in bursts or a ramp of rates; one ID, a range in turn or random IDs; the leading bytes,
then zeros, a counter or random bytes. Flood, greyed out until bench mode is armed; the rate set
and the rate reached, measured from the board's own transmit times, sent, skipped, TEC and REC;
a ramp's steps at its end. The rate and the load can be changed while it runs."""
from __future__ import annotations

from dataclasses import replace

from gi.repository import Adw, Gtk

from canpico import connection, create, flood, safety
from canpico.monitor import parse_status

from .columns import Columns
from .replay_page import end_text
from .simulate_page import Rows

PICKS = ("one", "range", "random")
FILLS = ("fixed", "counter", "random")
PACES = ("max", "rate", "load", "burst", "ramp")
COUNTS = ("Set, a second", "Reached, a second", "Bus load, %", "Sent", "Skipped", "TEC", "REC")


def spin_row(title, lo, hi, value, step=1):
    row = Adw.SpinRow.new_with_range(lo, hi, step)
    row.set_title(title)
    row.set_value(value)
    return row


class FloodPage(Columns):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.running = False
        self.job = None

        frames = Adw.PreferencesGroup(title="Frames")
        self.pick = Adw.ComboRow(title="IDs", model=Gtk.StringList.new(["One", "A range in turn",
                                                                          "Random in a range"]))
        self.first = Adw.EntryRow(title="ID, hex", text="18FF0001")
        self.last = Adw.EntryRow(title="Last ID, hex", text="18FF00FF")
        self.lead = Adw.EntryRow(title="Leading bytes, hex", text="21")
        self.fill = Adw.ComboRow(title="Then", model=Gtk.StringList.new(["Zeros", "A counter", "Random bytes"]))
        self.dlc = spin_row("Length, bytes", 0, 8, 8)
        for w in (self.pick, self.first, self.last, self.lead, self.fill, self.dlc):
            frames.add(w)
        self.left.append(frames)

        pace = Adw.PreferencesGroup(title="Pace")
        self.pace = Adw.ComboRow(title="Pace", model=Gtk.StringList.new(
            ["As fast as the bus takes them", "Frames a second", "Bus load", "Bursts", "A ramp of rates"]))
        self.rate = spin_row("Frames a second", 1, flood.MAX_RATE, 1000, 100)
        self.load = spin_row("Bus load, %", 1, 100, 50)
        self.seconds = spin_row("Seconds, 0 until stopped", 0, 3600, 10)
        self.limit = Adw.ActionRow(title="The bus takes at most, a second")
        self.limit_label = Gtk.Label(label="–", xalign=1, width_chars=10)
        self.limit_label.add_css_class("numeric")
        self.limit.add_suffix(self.limit_label)
        for w in (self.pace, self.rate, self.load, self.seconds, self.limit):
            pace.add(w)
        self.left.append(pace)

        bursts = Adw.PreferencesGroup(title="Bursts")
        self.burst = spin_row("Frames", 1, flood.QUEUE, 20)
        self.every = spin_row("Every, ms", 1, flood.MAX_EVERY, 50)
        for w in (self.burst, self.every):
            bursts.add(w)
        self.left.append(bursts)

        ramp = Adw.PreferencesGroup(title="Ramp")
        self.ramp_from = spin_row("From, a second", 1, flood.MAX_RATE, 500, 100)
        self.ramp_to = spin_row("To, a second", 1, flood.MAX_RATE, 3500, 100)
        self.ramp_step = spin_row("Step, a second", 1, flood.MAX_RATE, 500, 100)
        self.step_seconds = spin_row("Seconds a step", 1, 600, 5)
        for w in (self.ramp_from, self.ramp_to, self.ramp_step, self.step_seconds):
            ramp.add(w)
        self.left.append(ramp)

        for w in (self.pick, self.fill, self.pace):
            w.connect("notify::selected", lambda *_: self._changed())
        for w in (self.first, self.last, self.lead):
            w.connect("changed", lambda *_: self._changed())
        for w in (self.dlc, self.burst, self.every, self.ramp_from, self.ramp_to, self.ramp_step):
            w.connect("notify::value", lambda *_: self._changed())
        self.rate.connect("notify::value", lambda *_: self._rate_changed())
        self.load.connect("notify::value", lambda *_: self._rate_changed())

        self.button = Gtk.Button(label="Flood", halign=Gtk.Align.CENTER, width_request=200,
                                 tooltip_text="Send made-up frames as set")
        self.button.add_css_class("pill")
        self.button.add_css_class("suggested-action")
        self.button.connect("clicked", lambda _b: self.toggle())
        self.right.append(self.button)

        now = Adw.PreferencesGroup(title="Flood")
        self.state_row = Adw.ActionRow(title="Idle", subtitle="–")
        self.state_row.set_subtitle_lines(2)
        now.add(self.state_row)
        self.counts = Rows(now, COUNTS)
        bench = Adw.ActionRow(title="Bench only", subtitle="Transmits as fast as it's set to")
        bench.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic"))
        now.add(bench)
        self.right.append(now)

        self.ramp_group = Adw.PreferencesGroup(title="Ramp steps")
        self.ramp_rows = []
        self.no_steps = Adw.ActionRow(title="None", sensitive=False)
        self.ramp_group.add(self.no_steps)
        self.right.append(self.ramp_group)
        self._changed()

    # Settings.

    def bitrate(self):
        conn = self.win.conn
        return conn.bitrate if conn is not None else 500000

    def plan(self):
        """The Plan set, and the ramp's rates or None; raises flood.Invalid (or create.Invalid) with
        what's wrong."""
        pick = PICKS[self.pick.get_selected()]
        lo, ext = create.parse_id(self.first.get_text())
        hi = None
        if pick != "one":
            hi, hi_ext = create.parse_id(self.last.get_text())
            if hi_ext != ext:
                raise flood.Invalid("Both IDs 11-bit (up to 3 hex digits) or both 29-bit")
        p = flood.Plan(lo, hi, ext=ext, pick=pick, lead=create.parse_data(self.lead.get_text()),
                       dlc=int(self.dlc.get_value()), fill=FILLS[self.fill.get_selected()])
        pace, ramp = PACES[self.pace.get_selected()], None
        if pace == "rate":
            p.rate = int(self.rate.get_value())
        elif pace == "load":
            p.rate = flood.rate_for_load(self.load.get_value(), p, self.bitrate())
        elif pace == "burst":
            p.burst, p.every = int(self.burst.get_value()), int(self.every.get_value())
        elif pace == "ramp":
            ramp = flood.ramp_rates(int(self.ramp_from.get_value()), int(self.ramp_to.get_value()),
                                    int(self.ramp_step.get_value()))
            p.rate = ramp[0]
        p.check()
        return p, ramp

    def checked(self):
        """(plan, ramp, None), or (None, None, why)."""
        try:
            p, ramp = self.plan()
            return p, ramp, None
        except (flood.Invalid, create.Invalid) as e:
            return None, None, str(e)

    def _changed(self):
        p, _, why = self.checked()
        for w, parse, used in ((self.first, create.parse_id, True),
                               (self.last, create.parse_id, self.pick.get_selected() != 0),
                               (self.lead, create.parse_data, True)):
            try:
                parse(w.get_text())
                bad = False
            except create.Invalid:
                bad = used
            if bad:
                w.add_css_class("error")
            else:
                w.remove_css_class("error")
        if not self.running:
            self.state_row.set_subtitle(why or p.describe())
        if p is not None:
            self.limit_label.set_label(f"{flood.max_rate(p, self.bitrate()):,}")
        else:
            self.limit_label.set_label("–")
        self.update(self.win.conn)

    def _rate_changed(self):
        conn = self.win.conn
        pace = PACES[self.pace.get_selected()]
        if self.running and conn is not None and self.job is not None and pace in ("rate", "load"):
            if pace == "rate":
                rate = int(self.rate.get_value())
            else:
                rate = flood.rate_for_load(self.load.get_value(), self.job.plan, self.bitrate())
            try:
                conn.flood_rate(rate)
            except flood.Invalid as e:
                self.win.refuse(e)
                return
            self.state_row.set_subtitle(replace(self.job.plan, rate=rate).describe())
            return
        self._changed()

    # Flooding.

    def toggle(self):
        conn = self.win.conn
        if self.running:
            if conn is not None:
                conn.end_replay()
            return
        if conn is None or not conn.connected:
            self.win.refuse("Connect first")
            return
        p, ramp, why = self.checked()
        if p is None:
            self.win.refuse(why)
            return
        seconds = self.seconds.get_value() or None
        job = connection.FloodJob(p, seconds=None if ramp else seconds, ramp=ramp,
                                  step_seconds=self.step_seconds.get_value())
        try:
            conn.flood(job)
        except (safety.Refused, flood.Invalid) as e:
            self.win.refuse(e)

    def _show(self, rate, reached, load, sent, skipped, status):
        st = parse_status(status or "")
        self.counts.show(dict(zip(COUNTS, (
            "Max" if rate == 0 else rate, None if reached is None else round(reached),
            None if load is None else f"{load:.0f}", sent, skipped, st["tec"], st["rec"]))))

    def _clear_ramp(self):
        for row in self.ramp_rows:
            self.ramp_group.remove(row)
        self.ramp_rows = []
        self.no_steps.set_visible(True)

    def on_event(self, event):
        if isinstance(event, connection.FloodStarted):
            self.running, self.job = True, event.job
            job = event.job
            self.state_row.set_title("Flooding")
            if job.ramp:
                how = f"a ramp from {job.ramp[0]:,} to {job.ramp[-1]:,} a second"
                self.state_row.set_subtitle(f"{job.plan.ids_text()}, {job.plan.data_text()}, {how}")
            else:
                self.state_row.set_subtitle(job.plan.describe())
            self._clear_ramp()
            self._show(None if job.plan.burst else job.plan.rate, None, None, 0, 0, "")
        elif isinstance(event, flood.Progress) and self.running:
            self._show(None if self.job.plan.burst else event.rate, event.reached, event.load, event.sent,
                       event.skipped, event.status)
        elif isinstance(event, flood.StepEnded):
            got = "–" if event.reached is None else f"{event.reached:,.0f}"
            row = Adw.ActionRow(title=f"{event.rate:,} a second", subtitle=f"{event.sent:,} sent, "
                                                                            f"{event.skipped:,} skipped")
            label = Gtk.Label(label=got, xalign=1, width_chars=10)
            label.add_css_class("numeric")
            row.add_suffix(label)
            self.no_steps.set_visible(False)
            self.ramp_group.add(row)
            self.ramp_rows.append(row)
        elif isinstance(event, connection.FloodEnded):
            self.running = False
            r = event.result
            st = r.state
            self.state_row.set_title(end_text(r))
            self.state_row.set_subtitle(f"{r.elapsed:.1f} s")
            load = None if r.reached is None else flood.load_for(r.reached, event.job.plan, self.bitrate())
            self._show(None if event.job.plan.burst else st.get("rate"), r.reached, load, st.get("sent"),
                       st.get("skipped"), st.get("status"))
        self.update(self.win.conn)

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
        self.button.set_label("Stop flood" if self.running else "Flood")
        for c in ("suggested-action", "destructive-action"):
            self.button.remove_css_class(c)
        self.button.add_css_class("destructive-action" if self.running else "suggested-action")
        p, _, _ = self.checked()
        can_start = armed and not busy and conn.state in ("listen", "ack") and p is not None
        self.button.set_sensitive(self.running or bool(can_start))
        pace = PACES[self.pace.get_selected()]
        idle = not self.running
        for w in (self.pick, self.first, self.lead, self.fill, self.dlc, self.pace, self.seconds):
            w.set_sensitive(idle)
        self.last.set_sensitive(idle and self.pick.get_selected() != 0)
        self.rate.set_sensitive(pace == "rate")                 # changeable while it runs
        self.load.set_sensitive(pace == "load")
        self.seconds.set_sensitive(idle and pace != "ramp")
        for w in (self.burst, self.every):
            w.set_sensitive(idle and pace == "burst")
        for w in (self.ramp_from, self.ramp_to, self.ramp_step, self.step_seconds):
            w.set_sensitive(idle and pace == "ramp")
