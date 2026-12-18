"""Scenarios (CAP-19): the starter set and scenario files opened from disk, each with its title,
what it needs and its steps; Run, greyed out until connected and, for a scenario that transmits,
until bench mode is armed; each step's state and checks as they come; the result, and the report
in a folder outside the clone."""
from __future__ import annotations

import os

from gi.repository import Adw, Gio, GLib, Gtk

from canpico import boundary, connection, safety, scenario

from . import record_page
from .columns import Columns
from .instrument import Lamp, Screen, StateLine, action, run_button, why_not
from .record_page import inside_repo

WORD = {"passed": "Passed", "failed": "Failed", "stopped": "Stopped"}


def checks_text(step):
    """The step's own checks: the Mode's boundary is in the Device mode row."""
    own = [c for c in step.checks if not c.boundary]
    return "Expect " + ", ".join(c.text() for c in own) if own else "No checks"


def results_text(outcome, mode=None):
    if outcome.why and not outcome.checks:
        return outcome.why
    parts = [f"{c.text()}: got {'–' if g is None else g}" for c, w, g, p in outcome.checks if not c.boundary]
    out = [g or 0 for c, w, g, p in outcome.checks if c.boundary]
    if mode and out:
        n = sum(out)
        parts.append(f"{n:,} frame{'s' if n != 1 else ''} outside {mode}" if n else f"nothing outside {mode}")
    return ", ".join(parts) if parts else f"{outcome.elapsed:.1f} s"


class ScenariosPage(Columns):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.running = False
        self.mode = None           # the running scenario's device mode
        self.items = []            # (path, Scenario or the error it gave)
        self.opened = []           # paths opened from disk, kept across refreshes
        self.selected = None       # an index into items
        self.step_rows = []
        self.folder = os.path.join(record_page.default_folder(), "reports")
        self.last_paths = None

        group = Adw.PreferencesGroup(title="Scenarios")
        self.open_button = Gtk.Button(icon_name="document-open-symbolic", tooltip_text="Open a scenario file",
                                      valign=Gtk.Align.CENTER)
        self.open_button.add_css_class("flat")
        self.open_button.connect("clicked", self._open)
        group.set_header_suffix(self.open_button)
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.list.add_css_class("boxed-list")
        self.list.connect("row-selected", self._row_selected)
        group.add(self.list)
        self.left.append(group)

        reports = Adw.PreferencesGroup(title="Reports")
        self.folder_row = Adw.ActionRow(title="Folder", subtitle=self.folder)
        self.folder_row.set_subtitle_lines(2)
        choose = Gtk.Button(icon_name="folder-open-symbolic", tooltip_text="Choose the folder",
                            valign=Gtk.Align.CENTER)
        choose.add_css_class("flat")
        choose.connect("clicked", self._choose_folder)
        self.folder_row.add_suffix(choose)
        self.choose_button = choose
        reports.add(self.folder_row)
        self.report_row = Adw.ActionRow(title="Last report", subtitle="–")
        self.report_row.set_subtitle_lines(2)
        self.open_report = Gtk.Button(label="Open", valign=Gtk.Align.CENTER, tooltip_text="Open the report")
        self.open_report.connect("clicked", lambda _b: self._launch(self.last_paths[0] if self.last_paths else None))
        self.open_reports = Gtk.Button(label="Folder", valign=Gtk.Align.CENTER, tooltip_text="Open the folder")
        self.open_reports.connect("clicked", lambda _b: self._launch(
            os.path.dirname(self.last_paths[0]) if self.last_paths else None))
        self.report_row.add_suffix(self.open_report)
        self.report_row.add_suffix(self.open_reports)
        reports.add(self.report_row)
        self.left.append(reports)

        self.button = run_button("Run", "Run the scenario's steps")
        self.button.connect("clicked", lambda _b: self.toggle())
        box, self.interlock = action(self.button)
        self.right.append(box)

        screen = Screen("Scenario")
        self.state_row = StateLine("Ready", "–", lines=2)
        screen.append(self.state_row)
        self.right.append(screen)

        about = Adw.PreferencesGroup(title="Details")
        self.needs_row = Adw.ActionRow(title="Needs", subtitle="–")
        self.needs_row.set_subtitle_lines(3)
        self.mode_row = Adw.ActionRow(title="Device mode", subtitle="–")
        self.kind_row = Adw.ActionRow(title="Listens only", subtitle="–")
        self.kind_icon = Gtk.Image(icon_name="dialog-warning-symbolic")
        self.kind_row.add_prefix(self.kind_icon)
        for r in (self.needs_row, self.mode_row, self.kind_row):
            about.add(r)
        self.right.append(about)

        self.steps = Adw.PreferencesGroup(title="Steps")
        self.right.append(self.steps)
        self.refresh()

    # The list.

    def refresh(self):
        """The starter set, then the files opened from disk, read again."""
        keep = self.items[self.selected][0] if self.selected is not None and self.selected < len(self.items) else None
        self.items = scenario.listing(scenario.starter_folder())
        for p in self.opened:
            try:
                self.items.append((p, scenario.load(p)))
            except (scenario.Invalid, OSError, UnicodeDecodeError) as e:
                self.items.append((p, e))
        while (row := self.list.get_row_at_index(0)) is not None:
            self.list.remove(row)
        for p, sc in self.items:
            ok = isinstance(sc, scenario.Scenario)
            row = Adw.ActionRow(title=GLib.markup_escape_text(sc.title if ok else os.path.basename(p)),
                                subtitle=GLib.markup_escape_text(os.path.basename(p) if ok else str(sc)))
            row.set_subtitle_lines(2)
            if ok and sc.transmits:
                tag = Gtk.Label(label="TX", valign=Gtk.Align.CENTER, tooltip_text="Transmits: bench only")
                tag.add_css_class("tx-tag")
                row.add_suffix(tag)
            row.set_sensitive(ok)
            self.list.append(row)
        paths = [p for p, _ in self.items]
        index = paths.index(keep) if keep in paths else next(
            (i for i, (_, sc) in enumerate(self.items) if isinstance(sc, scenario.Scenario)), None)
        self.select(index)

    def select(self, index):
        self.selected = index
        row = self.list.get_row_at_index(index) if index is not None else None
        if row is not None and self.list.get_selected_row() is not row:
            self.list.select_row(row)
        self._show_scenario()

    def _row_selected(self, _list, row):
        if row is None or self.running or row.get_index() == self.selected:
            return
        self.selected = row.get_index()
        self._show_scenario()

    def current(self):
        if self.selected is None or self.selected >= len(self.items):
            return None
        sc = self.items[self.selected][1]
        return sc if isinstance(sc, scenario.Scenario) else None

    def _show_scenario(self):
        sc = self.current()
        for r in self.step_rows:
            self.steps.remove(r)
        self.step_rows = []
        self.needs_row.set_subtitle(GLib.markup_escape_text(sc.needs) if sc and sc.needs else "–")
        self.mode_row.set_subtitle(f"{sc.mode}: may send {boundary.allowed(sc.mode)}" if sc and sc.mode else "–")
        self.kind_row.set_title("Bench only" if sc and sc.transmits else "Listens only")
        self.kind_row.set_subtitle("Transmits" if sc and sc.transmits else "Sends nothing")
        self.kind_icon.set_opacity(1 if sc and sc.transmits else 0)
        self.state_row.set_title("Ready" if sc else "No scenario")
        n = len(sc.steps) if sc else 0
        self.state_row.set_subtitle(f"{n} step{'s' if n != 1 else ''}, about {sc.seconds:.0f} s" if sc else "–")
        for i, st in enumerate(sc.steps if sc else (), 1):
            row = Adw.ActionRow(title=GLib.markup_escape_text(f"{i}. {st.describe()}"),
                                subtitle=GLib.markup_escape_text(checks_text(st)))
            row.set_subtitle_lines(3)
            lamp = Lamp("–", mono=True)
            lamp.word.set_width_chars(9)
            row.add_suffix(lamp)
            row.lamp, row.result = lamp, lamp.word
            self.steps.add(row)
            self.step_rows.append(row)
        self.update(self.win.conn)

    def _step(self, i, word, subtitle=None, css=None):
        if i >= len(self.step_rows):
            return
        row = self.step_rows[i]
        row.result.set_label(word)
        for c in ("success", "error", "accent"):
            row.result.remove_css_class(c)
        if css:
            row.result.add_css_class(css)
        row.lamp.set_state({"success": "good", "error": "bad", "accent": "warn"}.get(css, "off"))
        if subtitle is not None:
            row.set_subtitle(GLib.markup_escape_text(subtitle))

    # Files.

    def _open(self, _b):
        dialog = Gtk.FileDialog(title="Scenario to run", initial_folder=Gio.File.new_for_path(
            scenario.starter_folder()))
        filters = Gio.ListStore.new(Gtk.FileFilter)
        f = Gtk.FileFilter(name="Scenarios")
        f.add_pattern("*" + scenario.SUFFIX)
        filters.append(f)
        dialog.set_filters(filters)

        def chosen(d, result):
            try:
                file = d.open_finish(result)
            except GLib.Error:
                return
            self.add_file(file.get_path())
        dialog.open(self.win, None, chosen)

    def add_file(self, path):
        """Show a scenario file from disk in the list, and select it."""
        path = os.path.abspath(path)
        if path not in self.opened and os.path.dirname(path) != scenario.starter_folder():
            self.opened.append(path)
        self.refresh()
        paths = [p for p, _ in self.items]
        if path in paths:
            self.select(paths.index(path))

    def _choose_folder(self, _b):
        dialog = Gtk.FileDialog(title="Folder for reports", initial_folder=Gio.File.new_for_path(
            self.folder if os.path.isdir(self.folder) else os.path.expanduser("~")))

        def chosen(d, result):
            try:
                f = d.select_folder_finish(result)
            except GLib.Error:
                return
            self.set_folder(f.get_path())
        dialog.select_folder(self.win, None, chosen)

    def set_folder(self, folder):
        if inside_repo(folder):
            self.win.refuse("Choose a folder outside the repository")
            return
        self.folder = folder
        self.folder_row.set_subtitle(folder)

    def _launch(self, path):
        if path:
            Gtk.FileLauncher(file=Gio.File.new_for_path(path)).launch(self.win, None, None)

    # Running.

    def toggle(self):
        conn = self.win.conn
        if self.running:
            if conn is not None:
                conn.end_replay()
            return
        if conn is None or not conn.connected:
            self.win.refuse("Connect first")
            return
        sc = self.current()
        if sc is None:
            self.win.refuse("Choose a scenario")
            return
        firmware = self.win.connect_page.firmware.get_subtitle() or ""
        job = connection.ScenarioJob(sc, self.folder, firmware if firmware.startswith("MicroPython") else None)
        try:
            conn.run_scenario(job)
        except safety.Refused as e:
            self.win.refuse(e)

    def on_event(self, event):
        if isinstance(event, connection.ScenarioStarted):
            self.running, self.mode = True, event.job.scenario.mode
            self.state_row.set_title("Running")
            self.state_row.set_subtitle("–")
            for i, st in enumerate(event.job.scenario.steps):
                self._step(i, "Waiting", checks_text(st))
        elif isinstance(event, scenario.Guarding):
            self.state_row.set_title(f"Step {event.index + 1}: listening first")
            self._step(event.index, "Listening")
        elif isinstance(event, scenario.StepStarted):
            self.state_row.set_title(f"Step {event.index + 1} of {len(self.step_rows)}")
            self._step(event.index, "Running", css="accent")
        elif isinstance(event, scenario.StepProgress):
            self.state_row.set_subtitle(", ".join(f"{scenario.WORDS[k]} {v:,}" for k, v in event.counts.items()))
        elif isinstance(event, scenario.StepEnded):
            o = event.outcome
            self._step(event.index, WORD[o.state], results_text(o, self.mode),
                       {"passed": "success", "failed": "error"}.get(o.state))
        elif isinstance(event, connection.ScenarioEnded):
            self.running = False
            r = event.report
            for i, o in enumerate(r.outcomes):
                if o is None:
                    self._step(i, "Not run")
            self.state_row.set_title(WORD[r.result])
            self.state_row.set_subtitle(r.why or f"{r.ended - r.started:.1f} s")
            if event.paths:
                self.last_paths = event.paths
                self.report_row.set_subtitle(os.path.basename(event.paths[0]))
            if event.error:
                self.win.refuse(event.error)
        else:
            return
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
        sc = self.current()
        self.button.set_label("Stop scenario" if self.running else "Run")
        for c in ("suggested-action", "destructive-action"):
            self.button.remove_css_class(c)
        self.button.add_css_class("destructive-action" if self.running else "suggested-action")
        can_start = (on and not busy and conn.state in ("listen", "ack") and sc is not None
                     and (armed or not sc.transmits))
        self.button.set_sensitive(self.running or bool(can_start))
        self.interlock.show(None if self.running or can_start else
                            "No scenario" if sc is None and on else
                            why_not(conn, transmits=sc is not None and sc.transmits) or "Busy")
        for w in (self.list, self.open_button, self.choose_button):
            w.set_sensitive(not self.running)
        self.open_report.set_sensitive(self.last_paths is not None)
        self.open_reports.set_sensitive(self.last_paths is not None)
