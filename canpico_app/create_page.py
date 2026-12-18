"""Create (CAP-14): a car's broadcast with values in engineering units, held or ramped; frames by
ID and bytes, alone or as a sequence, with their periods; written as a made-up recording, or sent
on the bench once armed."""
from __future__ import annotations

import os
import time

from gi.repository import Adw, Gio, GLib, Gtk

from canpico import connection, create, ecu, replayer, safety

from .columns import Columns
from .instrument import Screen, StateLine, action, run_button, why_not
from .record_page import default_folder, inside_repo
from .replay_page import Counts, end_text, id_text

CARS = ("None", "420R", "620R")
VALUES_HEIGHT = 300
FRAMES_HEIGHT = 180
DEFAULTS = {"Engine speed": 3000, "Coolant temperature": 85, "Air temperature": 25, "Supply voltage": 14.0,
            "Throttle sensor": 1.2, "Throttle site": 2}


def spin(lo, hi, step, digits, value):
    s = Gtk.SpinButton.new_with_range(lo, hi, step)
    s.set_digits(digits)
    s.set_value(value)
    s.set_width_chars(8)
    s.set_valign(Gtk.Align.CENTER)
    return s


class CreatePage(Columns):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.items = []                  # create.Periodic, in the order added
        self.value_spins = {}            # value name: (from, to)
        self.running = False
        self.left_out = None
        self.last_files = None

        car = Adw.PreferencesGroup(title="Broadcast")
        self.car = Adw.ComboRow(title="Car", model=Gtk.StringList.new(["None", "420R", "620R, inferred"]))
        self.car.connect("notify::selected", lambda *_: self._car_changed())
        car.add(self.car)
        self.values = Gtk.Grid(column_spacing=12, row_spacing=6, margin_top=6, margin_bottom=6, margin_start=12,
                               margin_end=12)
        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, min_content_height=VALUES_HEIGHT,
                                      max_content_height=VALUES_HEIGHT, margin_top=12)
        scroller.add_css_class("card")
        scroller.set_child(self.values)
        car.add(scroller)
        self.left.append(car)

        fr = Adw.PreferencesGroup(title="Frames")
        self.fid = Adw.EntryRow(title="ID, hex")
        self.fdata = Adw.EntryRow(title="Bytes, hex; a comma between steps")
        self.fperiod = Adw.SpinRow.new_with_range(0, 60000, 10)
        self.fperiod.set_title("Period, ms")
        self.fperiod.set_subtitle("0: each step once")
        self.fperiod.set_value(100)
        add = Gtk.Button(label="Add", halign=Gtk.Align.END, margin_top=6)
        add.connect("clicked", lambda _b: self.add_frames())
        for r in (self.fid, self.fdata, self.fperiod):
            fr.add(r)
        fr.add(add)
        self.frame_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.frame_list.add_css_class("boxed-list")
        self.frame_list.set_placeholder(Gtk.Label(label="No frames", margin_top=12, margin_bottom=12,
                                                  css_classes=["dim-label"]))
        fscroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, min_content_height=FRAMES_HEIGHT,
                                     max_content_height=FRAMES_HEIGHT, margin_top=12)
        fscroll.set_child(self.frame_list)
        fr.add(fscroll)
        self.left.append(fr)

        run = Adw.PreferencesGroup(title="Run")
        self.length = Adw.SpinRow.new_with_range(0.1, 3600, 1)
        self.length.set_title("Length, s")
        self.length.set_digits(1)
        self.length.set_value(10)
        self.length.connect("notify::value", lambda *_: self._changed())
        self.summary = Adw.ActionRow(title="Frames", subtitle="–")
        self.summary.set_subtitle_lines(2)
        self.loop = Adw.SwitchRow(title="Loop when sending")
        for r in (self.length, self.summary, self.loop):
            run.add(r)
        self.right.append(run)

        buttons = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER, valign=Gtk.Align.START)
        self.write_button = Gtk.Button(label="Write recording…", width_request=180, valign=Gtk.Align.START)
        self.write_button.add_css_class("run-button")
        self.write_button.connect("clicked", self._choose_file)
        self.send = run_button("Send", "Transmit the made-up frames")
        self.send.set_size_request(180, -1)
        self.send.connect("clicked", lambda _b: self.toggle())
        send_box, self.interlock = action(self.send)
        buttons.append(self.write_button)
        buttons.append(send_box)
        self.right.append(buttons)

        now = Screen("Sending", tag="Bench only", tag_tip="Transmits the made-up frames")
        self.state_row = StateLine("Idle", "–", lines=2)
        now.append(self.state_row)
        self.counts = Counts(now)
        self.right.append(now)

        done = Adw.PreferencesGroup(title="Last written")
        self.done_files = Adw.ActionRow(title="Files", subtitle="–")
        self.done_files.set_subtitle_selectable(True)
        done.add(self.done_files)
        self.right.append(done)
        self._car_changed()

    # The description.

    def profile(self):
        name = CARS[self.car.get_selected()]
        return ecu.PROFILES.get(name)

    def _car_changed(self):
        while (child := self.values.get_first_child()) is not None:
            self.values.remove(child)
        self.value_spins = {}
        p = self.profile()
        if p is not None:
            for col, text in ((1, "From"), (2, "To")):
                h = Gtk.Label(label=text, xalign=0)
                h.add_css_class("caption-heading")
                self.values.attach(h, col, 0, 1, 1)
            for i, v in enumerate(p.values, start=1):
                lo, hi, step, digits = self._range(v)
                name = Gtk.Label(label=f"{v.name}{', ' + v.units if v.units else ''}", xalign=0, hexpand=True,
                                 ellipsize=3)
                start = spin(lo, hi, step, digits, DEFAULTS.get(v.name, lo if lo > 0 else 0))
                end = spin(lo, hi, step, digits, DEFAULTS.get(v.name, lo if lo > 0 else 0))
                for s in (start, end):
                    s.update_property([Gtk.AccessibleProperty.LABEL], [v.name])
                    s.connect("value-changed", lambda *_: self._changed())
                self.values.attach(name, 0, i, 1, 1)
                self.values.attach(start, 1, i, 1, 1)
                self.values.attach(end, 2, i, 1, 1)
                self.value_spins[v.name] = (start, end)
        else:
            self.values.attach(Gtk.Label(label="No broadcast", hexpand=True, margin_top=24,
                                         css_classes=["dim-label"]), 0, 0, 3, 1)
        self._changed()

    @staticmethod
    def _range(v):
        """The range a value's slot can carry, a step, and the digits to show."""
        full = bytearray(8)
        for i in v.slots:
            full[i] = 0xFF
        ends = (v.decode(bytes(8)), v.decode(bytes(full)))
        lo, hi = min(ends), max(ends)
        span = hi - lo
        step = 1 if span > 200 else 0.1 if span > 5 else 0.01
        digits = 0 if step == 1 else 1 if step == 0.1 else 2
        return round(lo, digits), round(hi, digits), step, digits

    def add_frames(self):
        try:
            cid, ext = create.parse_id(self.fid.get_text())
            datas = [create.parse_data(part) for part in self.fdata.get_text().split(",")]
            item = create.Periodic(cid, ext, datas, period=self.fperiod.get_value() / 1000)
            item.check()
        except create.Invalid as e:
            self.win.refuse(e)
            return
        self.items.append(item)
        row = Adw.ActionRow(title=id_text(cid, ext),
                            subtitle=", ".join(d.hex(" ") or "(no bytes)" for d in datas)[:80])
        row.add_css_class("monospace-title")
        period = Gtk.Label(label=f"{item.period * 1000:g} ms" if item.period else "once", css_classes=["dim-label"])
        remove = Gtk.Button(icon_name="list-remove-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Remove")
        remove.add_css_class("flat")
        remove.connect("clicked", lambda _b, it=item, r=row: self._remove(it, r))
        row.add_suffix(period)
        row.add_suffix(remove)
        self.frame_list.append(row)
        self.fdata.set_text("")
        self._changed()

    def _remove(self, item, row):
        self.items.remove(item)
        self.frame_list.remove(row)
        self._changed()

    def description(self):
        """The items to build: the broadcast, if a car is chosen, then the frames."""
        items = []
        p = self.profile()
        if p is not None:
            items.append(create.Broadcast(p, {n: (a.get_value(), b.get_value())
                                              for n, (a, b) in self.value_spins.items()}))
        return items + list(self.items)

    def build(self, t0=None):
        return create.build(self.description(), self.length.get_value(), t0=time.time() if t0 is None else t0)

    def _changed(self):
        if not hasattr(self, "summary"):
            return
        try:
            frames = self.build(t0=0.0)
            ids = len({(f.id, f.ext) for f in frames})
            self.summary.set_subtitle(f"{len(frames):,} frames on {ids} ID{'s' if ids != 1 else ''}"
                                      if frames else "–")
        except create.Invalid as e:
            self.summary.set_subtitle(str(e))
        self.update(self.win.conn)

    # Writing.

    def _choose_file(self, _b):
        folder = default_folder()
        dialog = Gtk.FileDialog(title="Write the made-up recording", initial_name=time.strftime(
            "made-up-%Y%m%d-%H%M%S.pcap"), initial_folder=Gio.File.new_for_path(
            folder if os.path.isdir(folder) else os.path.expanduser("~")))

        def chosen(d, result):
            try:
                f = d.save_finish(result)
            except GLib.Error:
                return
            self.write_to(f.get_path())
        dialog.save(self.win, None, chosen)

    def write_to(self, path, log=True):
        """Write the made-up recording to path (.pcap), with a candump log beside it."""
        if inside_repo(os.path.dirname(os.path.abspath(path))):
            self.win.refuse("Choose a folder outside the repository")
            return None
        if not path.endswith(".pcap"):
            path += ".pcap"
        try:
            frames = self.build()
            if not frames:
                raise create.Invalid("Nothing to write")
            log_path = create.write(frames, path, log=log)
        except (create.Invalid, OSError) as e:
            self.win.refuse(e)
            return None
        self.last_files = [path] + ([log_path] if log_path else [])
        self.done_files.set_subtitle("\n".join(self.last_files))
        return self.last_files

    # Sending.

    def toggle(self):
        conn = self.win.conn
        if self.running:
            if conn is not None:
                conn.end_replay()
            return
        if conn is None or not conn.connected:
            self.win.refuse("Connect first")
            return
        try:
            frames = self.build()
            if not frames:
                raise create.Invalid("Nothing to send")
            conn.replay(connection.ReplayJob(frames, loop=self.loop.get_active(), what="Create"))
        except (create.Invalid, safety.Refused) as e:
            self.win.refuse(e)

    def on_event(self, event):
        job = getattr(event, "job", None)
        if isinstance(event, connection.ReplayStarted) and job.what == "Create":
            self.running = True
            self.state_row.set_title("Sending")
            self.state_row.set_subtitle(f"{len(job.frames):,} frames" + (", looping" if job.loop else ""))
            self.left_out = event.refused
            self.counts.show(0, 0, 0, 0, 0, event.refused)
        elif isinstance(event, replayer.Progress) and self.running:
            self.counts.show(event.handed, event.sent, event.skipped, event.late, event.rounds, self.left_out)
        elif isinstance(event, connection.ReplayEnded) and job.what == "Create":
            self.running = False
            st = event.result.state
            self.state_row.set_title(end_text(event.result))
            self.state_row.set_subtitle(f"{event.result.elapsed:.1f} s")
            self.counts.show(st.get("handed"), st.get("sent"), st.get("skipped"), st.get("late"),
                             st.get("rounds"), st.get("refused"))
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
        self.send.set_label("Stop sending" if self.running else "Send")
        for c in ("suggested-action", "destructive-action"):
            self.send.remove_css_class(c)
        self.send.add_css_class("destructive-action" if self.running else "suggested-action")
        can_start = armed and not busy and conn.state in ("listen", "ack")
        self.send.set_sensitive(self.running or bool(can_start))
        self.interlock.show(None if self.running or can_start else why_not(conn) or "Busy")
        for w in (self.car, self.values, self.fid, self.fdata, self.fperiod, self.frame_list, self.length,
                  self.loop):
            w.set_sensitive(not self.running)
