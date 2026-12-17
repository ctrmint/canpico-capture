"""Replay (CAP-16): a recording, the IDs, start, length, speed and loop; Replay, greyed out until
bench mode is armed; progress; and why it ended."""
from __future__ import annotations

import os
import threading
from collections import Counter

from gi.repository import Adw, Gio, GLib, Gtk

from canpico import connection, ecu, replayer, safety
from canpico.files import load_frames

from .columns import Columns
from .record_page import default_folder

LIST_HEIGHT = 240


def id_text(cid, ext):
    return f"{cid:08X}" if ext else f"{cid:03X}"


def end_text(result):
    """Why a replay ended, in a word or a sentence."""
    if result.why is None:
        return "Done"
    if not result.failed:
        return "Stopped"
    return result.why


class Counts:
    """Handed, sent, skipped, late, rounds and left out, in fixed rows."""
    NAMES = ("Handed over", "Sent", "Skipped", "Late", "Rounds", "Left out")

    def __init__(self, group):
        self.rows = {}
        for name in self.NAMES:
            row = Adw.ActionRow(title=name)
            label = Gtk.Label(label="–", xalign=1, width_chars=10)
            label.add_css_class("numeric")
            row.add_suffix(label)
            group.add(row)
            self.rows[name] = label

    def show(self, handed=None, sent=None, skipped=None, late=None, rounds=None, left=None):
        for name, v in zip(self.NAMES, (handed, sent, skipped, late, rounds, left)):
            self.rows[name].set_label("–" if v is None else f"{v:,}")


class ReplayPage(Columns):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.frames = None               # the recording's frames
        self.path = None
        self.loading = False
        self.checks = {}                 # (id, ext): CheckButton
        self.running = False
        self.left_out = 0

        rec = Adw.PreferencesGroup(title="Recording")
        self.file_row = Adw.ActionRow(title="File", subtitle="–")
        self.file_row.set_subtitle_lines(1)
        pick = Gtk.Button(label="Open…", valign=Gtk.Align.CENTER)
        pick.connect("clicked", self._choose)
        self.file_row.add_suffix(pick)
        self.summary = Adw.ActionRow(title="Frames", subtitle="–")
        rec.add(self.file_row)
        rec.add(self.summary)
        self.left.append(rec)

        ids = Adw.PreferencesGroup(title="IDs")
        self.all_ids = Adw.SwitchRow(title="All IDs", active=True)
        self.all_ids.connect("notify::active", lambda *_: self._changed())
        ids.add(self.all_ids)
        self.id_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.id_list.add_css_class("boxed-list")
        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, min_content_height=LIST_HEIGHT,
                                      max_content_height=LIST_HEIGHT, margin_top=12)
        scroller.set_child(self.id_list)
        ids.add(scroller)
        self.left.append(ids)

        play = Adw.PreferencesGroup(title="Playing")
        self.start = Adw.SpinRow.new_with_range(0, 86400, 1)
        self.start.set_title("Start, s")
        self.start.set_digits(1)
        self.length = Adw.SpinRow.new_with_range(0, 86400, 1)
        self.length.set_title("Length, s")
        self.length.set_digits(1)
        self.length.set_subtitle("0: to the end")
        self.speed = Adw.SpinRow.new_with_range(0.1, 10, 0.1)
        self.speed.set_title("Speed")
        self.speed.set_digits(1)
        self.speed.set_value(1)
        self.loop = Adw.SwitchRow(title="Loop")
        for w in (self.start, self.length):
            w.connect("notify::value", lambda *_: self._changed())
        for r in (self.start, self.length, self.speed, self.loop):
            play.add(r)
        self.left.append(play)

        self.button = Gtk.Button(label="Replay", halign=Gtk.Align.CENTER, width_request=200,
                                 tooltip_text="Transmit the chosen frames")
        self.button.add_css_class("pill")
        self.button.add_css_class("suggested-action")
        self.button.connect("clicked", lambda _b: self.toggle())
        self.right.append(self.button)

        now = Adw.PreferencesGroup(title="Replay")
        self.state_row = Adw.ActionRow(title="Idle", subtitle="–")
        self.state_row.set_subtitle_lines(2)
        now.add(self.state_row)
        self.counts = Counts(now)
        bench = Adw.ActionRow(title="Bench only", subtitle="Transmits every frame")
        bench.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic"))
        now.add(bench)
        self.right.append(now)
        self.update(None)

    # The recording.

    def _choose(self, _b):
        folder = default_folder()
        dialog = Gtk.FileDialog(title="Recording to replay", initial_folder=Gio.File.new_for_path(
            folder if os.path.isdir(folder) else os.path.expanduser("~")))
        filters = Gio.ListStore.new(Gtk.FileFilter)
        f = Gtk.FileFilter(name="Recordings")
        for pattern in ("*.pcap", "*.pcapng", "*.log", "*.csv"):
            f.add_pattern(pattern)
        filters.append(f)
        dialog.set_filters(filters)

        def chosen(d, result):
            try:
                file = d.open_finish(result)
            except GLib.Error:
                return
            self.load(file.get_path())
        dialog.open(self.win, None, chosen)

    def load(self, path):
        """Read a recording in the background; the page shows it when it's read."""
        self.loading = True
        self.file_row.set_subtitle(os.path.basename(path))
        self.summary.set_subtitle("Reading…")
        self.update(self.win.conn)

        def work():
            try:
                frames, err = load_frames(path), None
            except (OSError, ValueError) as e:
                frames, err = None, str(e)
            GLib.idle_add(self._loaded, path, frames, err)
        threading.Thread(target=work, daemon=True).start()

    def _loaded(self, path, frames, err):
        self.loading = False
        if err or not frames:
            self.frames = self.path = None
            self.file_row.set_subtitle(os.path.basename(path))
            self.summary.set_subtitle(f"Can't read it: {err}" if err else "No frames")
            self._fill_ids(Counter())
        else:
            self.frames, self.path = frames, path
            span = frames[-1].t - frames[0].t
            self.file_row.set_subtitle(path)
            self.summary.set_subtitle(f"{len(frames):,} frames, {span:.1f} s")
            self._fill_ids(Counter((f.id, f.ext) for f in frames))
        self.update(self.win.conn)
        return False

    def _fill_ids(self, counts):
        while (row := self.id_list.get_row_at_index(0)) is not None:
            self.id_list.remove(row)
        self.checks = {}
        for (cid, ext), n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
            row = Adw.ActionRow(title=id_text(cid, ext), subtitle=f"{n:,} frames")
            row.add_css_class("monospace-title")
            check = Gtk.CheckButton(valign=Gtk.Align.CENTER)
            check.connect("toggled", lambda *_: self._changed())
            row.add_prefix(check)
            row.set_activatable_widget(check)
            if ext and cid == ecu.REQUEST_ID:
                row.set_subtitle(f"{n:,} frames, read requests only")
            self.id_list.append(row)
            self.checks[(cid, ext)] = check

    def chosen(self):
        """The frames to send: (frames, remote frames left out)."""
        if not self.frames:
            return [], 0
        ids = None
        if not self.all_ids.get_active():
            ids = {k for k, c in self.checks.items() if c.get_active()}
        start, length = self.start.get_value(), self.length.get_value()
        frames, remote = replayer.select(self.frames, None, start, length or None)
        if ids is not None:
            frames = [f for f in frames if (f.id, f.ext) in ids]
        return frames, remote

    def _changed(self):
        if not self.running:
            frames, _ = self.chosen() if self.frames else ([], 0)
            if self.frames:
                kept, refused = ecu.only_read_requests(frames)
                span = kept[-1].t - kept[0].t if kept else 0.0
                note = f", {refused:,} left out" if refused else ""
                self.state_row.set_title("Ready" if kept else "Nothing chosen")
                self.state_row.set_subtitle(f"{len(kept):,} frames, {span:.1f} s{note}")
        self.update(self.win.conn)

    # Replaying.

    def toggle(self):
        conn = self.win.conn
        if self.running:
            if conn is not None:
                conn.end_replay()
            return
        if conn is None or not conn.connected:
            self.win.refuse("Connect first")
            return
        frames, remote = self.chosen()
        if not frames:
            self.win.refuse("Nothing chosen")
            return
        try:
            conn.replay(connection.ReplayJob(frames, speed=self.speed.get_value(), loop=self.loop.get_active(),
                                             what="Replay"))
        except safety.Refused as e:
            self.win.refuse(e)
            return
        self.left_out = remote

    def on_event(self, event):
        job = getattr(event, "job", None)
        if isinstance(event, connection.ReplayStarted) and job.what == "Replay":
            self.running = True
            self.left_out += event.refused
            self.state_row.set_title("Replaying")
            span = job.frames[-1].t - job.frames[0].t
            self.state_row.set_subtitle(f"{len(job.frames):,} frames, {span:.1f} s, ×{job.speed:g}"
                                        + (", looping" if job.loop else ""))
            self.counts.show(0, 0, 0, 0, 0, self.left_out)
        elif isinstance(event, replayer.Progress) and self.running:
            self.counts.show(event.handed, event.sent, event.skipped, event.late, event.rounds, self.left_out)
        elif isinstance(event, connection.ReplayEnded) and job.what == "Replay":
            self.running = False
            st = event.result.state
            self.state_row.set_title(end_text(event.result))
            self.state_row.set_subtitle(f"{event.result.elapsed:.1f} s")
            self.counts.show(st.get("handed"), st.get("sent"), st.get("skipped"), st.get("late"),
                             st.get("rounds"), self.left_out)
        self.update(self.win.conn)

    def on_offline(self):
        if self.running:
            self.running = False
            self.state_row.set_title("Stopped")
        self.update(self.win.conn)

    def update(self, conn):
        on = conn is not None and conn.connected
        armed = on and conn.armed
        busy = on and (conn.beaconing or (conn.session is not None and conn.session.recording is not None))
        self.button.set_label("Stop replay" if self.running else "Replay")
        for c in ("suggested-action", "destructive-action"):
            self.button.remove_css_class(c)
        self.button.add_css_class("destructive-action" if self.running else "suggested-action")
        can_start = (armed and not busy and not (conn.replaying) and self.frames is not None
                     and conn.state in ("listen", "ack"))
        self.button.set_sensitive(self.running or bool(can_start))
        setting = not self.running and not self.loading
        for w in (self.file_row, self.all_ids, self.start, self.length, self.speed, self.loop):
            w.set_sensitive(setting)
        self.id_list.set_sensitive(setting and not self.all_ids.get_active() and bool(self.checks))
        if not on and not self.running and self.frames is None:
            self.state_row.set_title("Idle")
