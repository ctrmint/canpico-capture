"""Record (CAP-22): a pcap and an optional log in a folder outside the clone, split by size or
time, started at once or by a trigger; markers; and afterwards the count per ID, the privacy
reminder, and Wireshark."""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

from .columns import Columns
from .instrument import Readout, Screen, StateLine, action, run_button
from gi.repository import Adw, Gio, GLib, Gtk

from canpico import ecu, recorder, recording, safety

REPO = Path(__file__).resolve().parents[1]
SPLITS = ("Off", "By size", "By time")
TRIGGERS = ("None", "An ID", "A value")
VALUES = [(p.name, v.name) for p in ecu.PROFILES.values() for v in p.values]


def default_folder():
    docs = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOCUMENTS) or os.path.expanduser("~")
    return os.path.join(docs, "CANPico")


def default_name():
    return time.strftime("canpico-%Y%m%d-%H%M%S")


def inside_repo(folder):
    f = Path(folder).resolve()
    return f == REPO or REPO in f.parents


def size_text(n):
    return f"{n / 1e6:.1f} MB" if n >= 1e6 else f"{n / 1e3:.0f} kB"


class RecordPage(Columns):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.folder = default_folder()
        self.current = None              # the Recording being written, or waiting for its trigger
        self.last = None                 # the last one that finished

        files = Adw.PreferencesGroup(title="Files")
        self.folder_row = Adw.ActionRow(title="Folder", subtitle=self.folder)
        pick = Gtk.Button(label="Choose…", valign=Gtk.Align.CENTER)
        pick.connect("clicked", self._choose_folder)
        self.folder_row.add_suffix(pick)
        self.name = Adw.EntryRow(title="Name", text=default_name())
        self.log = Adw.SwitchRow(title="candump log")
        self.split = Adw.ComboRow(title="Split", model=Gtk.StringList.new(list(SPLITS)))
        self.split_mb = Adw.SpinRow.new_with_range(1, 4000, 1)
        self.split_mb.set_title("Size, MB")
        self.split_mb.set_value(100)
        self.split_min = Adw.SpinRow.new_with_range(1, 1440, 1)
        self.split_min.set_title("Time, minutes")
        self.split_min.set_value(10)
        self.split.connect("notify::selected", lambda *_: self.update(self.win.conn))
        for r in (self.folder_row, self.name, self.log, self.split, self.split_mb, self.split_min):
            files.add(r)
        self.left.append(files)

        trig = Adw.PreferencesGroup(title="Trigger")
        self.trigger = Adw.ComboRow(title="Start on", model=Gtk.StringList.new(list(TRIGGERS)))
        self.trigger.connect("notify::selected", lambda *_: self.update(self.win.conn))
        self.trig_id = Adw.EntryRow(title="ID, hex")
        self.trig_value = Adw.ComboRow(title="Value", model=Gtk.StringList.new([f"{n} ({p})" for p, n in VALUES]))
        self.trig_level = Adw.SpinRow.new_with_range(-1000, 100000, 0.1)
        self.trig_level.set_title("Level")
        self.trig_level.set_digits(1)
        self.trig_level.set_value(3000)
        self.trig_dir = Adw.ComboRow(title="Crossing", model=Gtk.StringList.new(["Rising above", "Falling below"]))
        self.before = Adw.SpinRow.new_with_range(0, 60, 1)
        self.before.set_title("Seconds kept before it")
        self.before.set_value(5)
        for r in (self.trigger, self.trig_id, self.trig_value, self.trig_level, self.trig_dir, self.before):
            trig.add(r)
        self.left.append(trig)

        self.button = run_button("Record", "Record or stop (Ctrl+R)")
        self.button.connect("clicked", lambda _b: self.toggle())
        box, self.interlock = action(self.button)
        self.right.append(box)
        screen = Screen("Recording")
        self.state_row = StateLine("Idle", "–", lines=1)
        screen.append(self.state_row)
        figures = Gtk.Grid(column_spacing=18, column_homogeneous=True)
        self.frames = Readout("Frames", "", 9)
        self.size = Readout("Size", "kB", 7)
        self.markers = Readout("Markers", "", 5)
        for i, r in enumerate((self.frames, self.size, self.markers)):
            figures.attach(r, i, 0, 1, 1)
        screen.append(figures)
        self.right.append(screen)
        marks = Adw.PreferencesGroup()
        self.note = Adw.EntryRow(title="Marker note", show_apply_button=True)
        self.note.connect("apply", lambda _e: self.mark())
        marks.add(self.note)
        self.right.append(marks)

        done = Adw.PreferencesGroup(title="Last recording")
        self.done_files = Adw.ActionRow(title="Files", subtitle="–")
        self.done_files.set_subtitle_selectable(True)
        self.done_counts = Gtk.Label(xalign=0, use_markup=False, lines=12)
        self.done_counts.add_css_class("monospace")
        counts = Adw.ActionRow(title="Frames per ID")
        counts.add_suffix(self.done_counts)
        privacy = Adw.ActionRow(title="Private vehicle data", subtitle="Keep recordings out of repositories")
        privacy.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic"))
        buttons = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER, margin_top=6)
        self.wireshark = Gtk.Button(label="Open in Wireshark")
        self.wireshark.connect("clicked", self._open_wireshark)
        self.open_folder = Gtk.Button(label="Open folder")
        self.open_folder.connect("clicked", self._open_folder)
        buttons.append(self.wireshark)
        buttons.append(self.open_folder)
        for w in (self.done_files, counts, privacy):
            done.add(w)
        done.add(buttons)
        self.done_group = done
        self.right.append(done)
        self.update(None)

    # Recording.

    def _make(self):
        folder, name = self.folder, self.name.get_text().strip()
        if not name or "/" in name:
            raise safety.Refused("Name the recording")
        if inside_repo(folder):
            raise safety.Refused("Choose a folder outside the repository")
        split = SPLITS[self.split.get_selected()]
        trig, kind = None, TRIGGERS[self.trigger.get_selected()]
        if kind == "An ID":
            try:
                text = self.trig_id.get_text().strip().lower().removeprefix("0x")
                cid = int(text, 16)
            except ValueError:
                raise safety.Refused("The trigger's ID isn't hex") from None
            trig = recording.Trigger(cid=cid, ext=cid > 0x7FF or None)
        elif kind == "A value":
            profile, value = VALUES[self.trig_value.get_selected()]
            trig = recording.Trigger(value=value, profile=profile, level=self.trig_level.get_value(),
                                     rising=self.trig_dir.get_selected() == 0)
        return recording.Recording(
            os.path.join(folder, name + ".pcap"), log=self.log.get_active(),
            split_bytes=int(self.split_mb.get_value() * 1e6) if split == "By size" else None,
            split_seconds=self.split_min.get_value() * 60 if split == "By time" else None,
            trigger=trig, before=self.before.get_value() if trig else 0.0)

    def toggle(self):
        conn = self.win.conn
        if self.current is not None:
            conn.stop_recording()
            return
        if conn is not None and conn.connected and conn.job_word:
            self.win.refuse(conn.job_word)
            return
        if conn is None or not conn.connected or conn.session is None:
            self.win.refuse("Connect first")
            return
        try:
            rec = self._make()
            if os.path.exists(rec.base + ".pcap") or os.path.exists(rec.base + "-001.pcap"):
                raise safety.Refused("A recording with that name is already there")
            conn.record_to(rec)
        except (safety.Refused, ValueError) as e:
            self.win.refuse(e)
            return
        self.current = rec
        self.win._update_controls()           # every page: no switching from now on, not from RecordingStarted

    def mark(self):
        if self.current is None:
            self.win.refuse("Not recording")
            return
        self.win.conn.mark(self.note.get_text() or "marker")
        self.note.set_text("")

    def on_event(self, event):
        if isinstance(event, recorder.RecordingStarted):
            self.current = event.recording
        elif isinstance(event, recorder.RecordingStopped):
            self._finished(event.recording)
        elif isinstance(event, recorder.RecordingFailed):
            self.current = None
            self.win.refuse(f"Can't record: {event.error}")
        self.update(self.win.conn)

    def on_offline(self):
        if self.current is not None and self.current.closed:
            self._finished(self.current)
        self.update(self.win.conn)

    def _finished(self, rec):
        self.current = None
        self.last = rec
        self.name.set_text(default_name())
        st = rec.stats()
        self.done_files.set_subtitle("\n".join(st["files"]) if st["files"] else "Nothing recorded: no trigger")
        rows = sorted(st["ids"].items(), key=lambda kv: -kv[1])
        text = "\n".join(f"{(f'{c:08X}' if e else f'{c:03X}'):>8}  {n:>9}" for (c, e), n in rows[:10])
        if len(rows) > 10:
            text += f"\n{len(rows) - 10} more IDs"
        self.done_counts.set_label(text or "–")

    def refresh(self):
        rec = self.current
        if rec is None:
            return
        st = rec.stats()
        if st["waiting"]:
            self.state_row.set_title("Waiting for the trigger")
            self.state_row.set_subtitle(rec.trigger.describe())
        else:
            self.state_row.set_title("Recording")
            self.state_row.set_subtitle(os.path.basename(st["files"][-1]) if st["files"] else "–")
            self.show_figures(st)

    def show_figures(self, st=None):
        if st is None:
            for r in (self.frames, self.size, self.markers):
                r.set("–")
            return
        self.frames.set(f"{st['frames']:,}")
        number, unit = size_text(st["bytes"]).split()
        self.size.set(number)
        self.size.set_unit(unit)
        self.markers.set(f"{st['markers']}")

    def update(self, conn):
        on = (conn is not None and conn.connected and conn.state in ("listen", "ack", "transmitting")
              and conn.job is None)
        recording_now = self.current is not None
        self.interlock.show(None if on or recording_now else
                            "Not connected" if conn is None or not conn.connected else
                            conn.job_word or {"starting": "Starting", "stopping": "Stopping"}.get(conn.state, "Busy"))
        self.button.set_label("Stop recording" if recording_now else "Record")
        for c in ("suggested-action", "destructive-action"):
            self.button.remove_css_class(c)
        self.button.add_css_class("destructive-action" if recording_now else "suggested-action")
        self.button.set_sensitive(on or recording_now)
        self.note.set_sensitive(recording_now)
        for w in (self.name, self.log, self.split, self.trigger, self.before, self.folder_row):
            w.set_sensitive(not recording_now)
        split = SPLITS[self.split.get_selected()]
        self.split_mb.set_sensitive(not recording_now and split == "By size")
        self.split_min.set_sensitive(not recording_now and split == "By time")
        kind = TRIGGERS[self.trigger.get_selected()]
        self.trig_id.set_sensitive(not recording_now and kind == "An ID")
        for w in (self.trig_value, self.trig_level, self.trig_dir):
            w.set_sensitive(not recording_now and kind == "A value")
        self.before.set_sensitive(not recording_now and kind != "None")
        if not recording_now:
            self.state_row.set_title("Idle")
            self.state_row.set_subtitle("–")
            self.show_figures()
        have = self.last is not None and bool(self.last.stats()["files"])
        self.done_group.set_sensitive(self.last is not None)
        self.wireshark.set_sensitive(have and shutil.which("wireshark") is not None)
        self.open_folder.set_sensitive(have)

    # Files.

    def _choose_folder(self, _b):
        dialog = Gtk.FileDialog(title="Folder for recordings", initial_folder=Gio.File.new_for_path(
            self.folder if os.path.isdir(self.folder) else os.path.expanduser("~")))

        def chosen(d, result):
            try:
                f = d.select_folder_finish(result)
            except GLib.Error:
                return
            if inside_repo(f.get_path()):
                self.win.refuse("Choose a folder outside the repository")
                return
            self.folder = f.get_path()
            self.folder_row.set_subtitle(self.folder)
        dialog.select_folder(self.win, None, chosen)

    def _open_wireshark(self, _b):
        files = self.last.stats()["files"] if self.last else []
        if files:
            subprocess.Popen(["wireshark", files[0]], start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _open_folder(self, _b):
        files = self.last.stats()["files"] if self.last else []
        if files:
            Gtk.FileLauncher(file=Gio.File.new_for_path(os.path.dirname(files[0]))).launch(self.win, None, None)
