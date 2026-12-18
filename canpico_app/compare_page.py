"""Compare (CAP-20, #36): a caterham-can-node log against a recording of the same run, frame by
frame, as ./compare does. It sends nothing and needs no CANPico."""
from __future__ import annotations

import os
import threading

from gi.repository import Adw, Gio, GLib, Gtk

from canpico import compare

from .columns import Columns
from .instrument import Screen, StateLine, action, run_button
from .record_page import default_folder
from .simulate_page import Rows

LIST_HEIGHT = 240
COUNTS = ("Node's log", "Recording", "Matched", "Late", "Missing from the node's log", "Missing from the recording",
          "Outside what both cover", "Drift, ppm", "Earliest, ms", "Median, ms", "95 %, ms", "Latest, ms")


class ComparePage(Columns):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.node_log = self.recording = None
        self.comparing = False
        self.result = None

        files = Adw.PreferencesGroup(title="Files")
        self.node_row = self._file_row(files, "Node's log", "The node's log", ("*.clog",), "Node logs")
        self.rec_row = self._file_row(files, "Recording", "The recording of the same run",
                                      ("*.pcap", "*.pcapng", "*.log", "*.csv"), "Recordings")
        self.left.append(files)

        how = Adw.PreferencesGroup(title="Matching")
        self.tolerance = Adw.SpinRow.new_with_range(0.1, 1000, 0.5)
        self.tolerance.set_title("Tolerance, ms")
        self.tolerance.set_digits(1)
        self.tolerance.set_value(compare.TOLERANCE * 1000)
        self.data = Adw.SwitchRow(title="Show bytes")
        self.data.connect("notify::active", lambda *_: self._list())
        how.add(self.tolerance)
        how.add(self.data)
        self.left.append(how)

        self.button = run_button("Compare", "Match the node's log against the recording")
        self.button.connect("clicked", lambda _b: self.run())
        box, self.interlock = action(self.button)
        self.right.append(box)

        res = Screen("Result")
        self.state_row = StateLine("Ready", "–", lines=2)
        res.append(self.state_row)
        self.counts = Rows(res, COUNTS, columns=2)
        self.right.append(res)

        missing = Adw.PreferencesGroup(title="Missing")
        self.missing = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.missing.add_css_class("boxed-list")
        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, min_content_height=LIST_HEIGHT,
                                      max_content_height=LIST_HEIGHT)
        scroller.set_child(self.missing)
        missing.add(scroller)
        self.left.append(missing)
        self.update()

    def _file_row(self, group, title, dialog_title, patterns, kind):
        row = Adw.ActionRow(title=title, subtitle="–")
        row.set_subtitle_lines(1)
        pick = Gtk.Button(label="Open…", valign=Gtk.Align.CENTER)
        pick.connect("clicked", lambda _b: self._choose(dialog_title, patterns, kind, title))
        row.add_suffix(pick)
        group.add(row)
        return row

    def _choose(self, title, patterns, kind, which):
        folder = default_folder()
        dialog = Gtk.FileDialog(title=title, initial_folder=Gio.File.new_for_path(
            folder if os.path.isdir(folder) else os.path.expanduser("~")))
        filters = Gio.ListStore.new(Gtk.FileFilter)
        f = Gtk.FileFilter(name=kind)
        for pattern in patterns:
            f.add_pattern(pattern)
        filters.append(f)
        dialog.set_filters(filters)

        def chosen(d, result):
            try:
                file = d.open_finish(result)
            except GLib.Error:
                return
            (self.set_node_log if which == "Node's log" else self.set_recording)(file.get_path())
        dialog.open(self.win, None, chosen)

    def set_node_log(self, path):
        self.node_log = path
        self.node_row.set_subtitle(GLib.markup_escape_text(os.path.basename(path)))
        self.update()

    def set_recording(self, path):
        self.recording = path
        self.rec_row.set_subtitle(GLib.markup_escape_text(os.path.basename(path)))
        self.update()

    def update(self, _conn=None):
        self.button.set_sensitive(bool(self.node_log and self.recording) and not self.comparing)
        self.interlock.show("Comparing" if self.comparing else None if self.node_log and self.recording else
                            "Open the node's log" if not self.node_log else "Open the recording")

    def run(self):
        """Compare in the background; the page shows the result when it's done."""
        if not (self.node_log and self.recording) or self.comparing:
            return
        self.comparing = True
        self.state_row.set_title("Comparing")
        self.state_row.set_subtitle("–")
        self.update()
        node_log, recording, tol = self.node_log, self.recording, self.tolerance.get_value() / 1000

        def work():
            try:
                result, err = compare.compare_files(node_log, recording, tol), None
            except compare.Unavailable as e:
                result, err = None, str(e)
            GLib.idle_add(self._done, result, err)
        threading.Thread(target=work, daemon=True).start()

    def _done(self, c, err):
        self.comparing = False
        self.result = c
        if err:
            self.state_row.set_title("Can't compare")
            self.state_row.set_subtitle(GLib.markup_escape_text(err))
            self.counts.show({})
        else:
            t = c.timing() or {}
            self.state_row.set_title("Nothing missing" if c.complete else "Frames missing")
            self.state_row.set_subtitle(f"Both cover {c.span[0]:.1f} to {c.span[1]:.1f} s of the recording")
            self.counts.show({"Node's log": c.node_frames, "Recording": c.rec_frames, "Matched": c.matched,
                              "Late": c.late,
                              "Missing from the node's log": c.missing_from_node,
                              "Missing from the recording": c.missing_from_recording,
                              "Outside what both cover": c.outside[0] + c.outside[1],
                              "Drift, ppm": f"{c.drift_ppm:+.1f}",
                              **({"Earliest, ms": f"{t['min']:+.3f}", "Median, ms": f"{t['median']:+.3f}",
                                  "95 %, ms": f"{t['p95']:+.3f}", "Latest, ms": f"{t['max']:+.3f}"} if t else {})})
        self._list()
        self.update()
        return False

    def _list(self):
        while (row := self.missing.get_row_at_index(0)) is not None:
            self.missing.remove(row)
        c = self.result
        if c is None:
            return
        for side, fs in (("Not in the node's log", c.first_missing_from_node),
                         ("Not in the recording", c.first_missing_from_recording)):
            for f in fs:
                row = Adw.ActionRow(title=GLib.markup_escape_text(compare.frame_text(f, self.data.get_active()).strip()),
                                    subtitle=side)
                row.add_css_class("monospace")
                self.missing.append(row)
