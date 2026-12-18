"""The window: the board's state always in the header, Stop and the bench switch, the pages, and a
status line that keeps its place."""
from __future__ import annotations

from gi.repository import Adw, Gio, GLib, Gtk

from canpico import connection, endtoend, flood, recorder, replayer, safety, scenario, simulator

from . import desktop
from .instrument import Lamp
from .connect_page import ConnectPage
from .create_page import CreatePage
from .record_page import RecordPage
from .replay_page import ReplayPage
from .flood_page import FloodPage
from .compare_page import ComparePage
from .endtoend_page import EndToEndPage
from .scenarios_page import ScenariosPage
from .simulate_page import SimulatePage
from .watch_page import WatchPage

STATE_CLASSES = ("offline", "starting", "listen", "ack", "transmitting", "idle", "stopping")
STATE_LAMPS = {"offline": "off", "idle": "off", "starting": "warn", "stopping": "warn", "listen": "good",
               "ack": "warn", "transmitting": "bad"}
# The pages, grouped by what they do to the bus; those that transmit carry a TX tag.
GROUPS = (("Bus", ("connect", "watch", "record")),
          ("Bench", ("replay", "create", "simulate", "flood", "scenarios")),
          ("Checks", ("compare", "endtoend")))
TRANSMITS = ("replay", "create", "simulate", "flood", "scenarios", "endtoend")


def bus_lamp(state):
    """The bus's error state as a lamp: active is good, passive a warning, bus off bad."""
    s = (state or "").lower()
    return "bad" if "off" in s else "warn" if "passive" in s else "good" if "active" in s else "off"
CLOSE_LIMIT_S = 10          # the board goes offline by itself 2 s after the laptop goes quiet anyway


def post(fn, *args):
    """Run fn(*args) on the UI thread."""
    def once():
        fn(*args)
        return False
    GLib.idle_add(once)


class Bridge(connection.Listener):
    def __init__(self, win):
        self.win = win

    def state(self, state, reason):
        self.win.on_state(state, reason)

    def event(self, event):
        self.win.on_event(event)

    def armed(self, armed):
        self.win.on_armed(armed)


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="CANPico", default_width=1280, default_height=820)
        self.set_size_request(900, 600)
        self.conn = None
        self.closing = False
        self._close_deadline = None
        self.last_refusal = None
        self.arm_dialog = None

        self.toasts = Adw.ToastOverlay()
        view = Adw.ToolbarView()
        self.toasts.set_child(view)
        self.set_content(self.toasts)

        header = Adw.HeaderBar()
        view.add_top_bar(header)
        self.stack = Adw.ViewStack()

        state_box = Gtk.Box(spacing=10, valign=Gtk.Align.CENTER)
        state_box.add_css_class("strip")
        self.mode_lamp = Lamp()
        self.badge = Gtk.Label(label="Offline", width_chars=13, xalign=0)
        self.badge.add_css_class("badge")
        self.badge.add_css_class("offline")
        self.badge.update_property([Gtk.AccessibleProperty.LABEL], ["Board state: Offline"])
        self.mode_lamp.word.set_visible(False)
        self.mode_lamp.append(self.badge)
        rule = Gtk.Box()
        rule.add_css_class("strip-rule")
        self.bus = Lamp("–", mono=True)
        self.bus.word.set_width_chars(13)
        self.bus.update_property([Gtk.AccessibleProperty.LABEL], ["Bus state"])
        self.counters = Gtk.Label(label="TEC –  REC –", width_chars=17, xalign=0)
        self.counters.add_css_class("counters")
        for w in (self.mode_lamp, rule, self.bus, self.counters):
            state_box.append(w)
        header.pack_start(state_box)

        menu = Gio.Menu()
        menu.append("Keyboard Shortcuts", "win.shortcuts")
        menu.append("About CANPico", "win.about")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                       tooltip_text="Main menu", primary=True))
        self.stop_button = Gtk.Button(label="Stop", action_name="win.stop", tooltip_text="Stop (Ctrl+.)")
        self.stop_button.add_css_class("destructive-action")
        self.stop_button.add_css_class("stop-button")
        header.pack_end(self.stop_button)
        bench = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        bench.add_css_class("bench-box")
        self.bench_word = Gtk.Label(label="Bench", width_chars=6, xalign=0)
        bench.append(self.bench_word)
        self.bench = Gtk.Switch(valign=Gtk.Align.CENTER, tooltip_text="Arm bench mode for this connection")
        self.bench.update_property([Gtk.AccessibleProperty.LABEL], ["Bench mode"])
        self.bench.connect("state-set", self._bench_switched)
        bench.append(self.bench)
        self.bench_box = bench
        header.pack_end(bench)

        self.connect_page = ConnectPage(self)
        self.watch_page = WatchPage(self)
        self.record_page = RecordPage(self)
        self.replay_page = ReplayPage(self)
        self.create_page = CreatePage(self)
        self.simulate_page = SimulatePage(self)
        self.flood_page = FloodPage(self)
        self.scenarios_page = ScenariosPage(self)
        self.compare_page = ComparePage(self)
        self.endtoend_page = EndToEndPage(self)
        self.stack.add_titled_with_icon(self.connect_page, "connect", "Connect", "network-wired-symbolic")
        self.stack.add_titled_with_icon(self.watch_page, "watch", "Watch", "view-reveal-symbolic")      # #40: Adwaita 50 has no system-monitor icon
        self.stack.add_titled_with_icon(self.record_page, "record", "Record", "media-record-symbolic")
        self.stack.add_titled_with_icon(self.replay_page, "replay", "Replay", "media-playback-start-symbolic")
        self.stack.add_titled_with_icon(self.create_page, "create", "Create", "document-edit-symbolic")
        self.stack.add_titled_with_icon(self.simulate_page, "simulate", "Simulate", "system-run-symbolic")
        self.stack.add_titled_with_icon(self.flood_page, "flood", "Flood", "weather-storm-symbolic")
        self.stack.add_titled_with_icon(self.scenarios_page, "scenarios", "Scenarios", "view-list-bullet-symbolic")
        self.stack.add_titled_with_icon(self.compare_page, "compare", "Compare", "view-dual-symbolic")
        self.stack.add_titled_with_icon(self.endtoend_page, "endtoend", "End to end", "network-wireless-symbolic")
        split = Adw.OverlaySplitView(sidebar=self._sidebar(), content=self.stack, sidebar_width_fraction=0.12,
                                     min_sidebar_width=150, max_sidebar_width=200)
        view.set_content(split)

        bar = Gtk.Box(spacing=12)
        bar.add_css_class("statusline")
        self.status = Gtk.Label(label="", xalign=0, hexpand=True, ellipsize=3, single_line_mode=True)
        self.status.add_css_class("dim-label")
        bar.append(self.status)
        view.add_bottom_bar(bar)

        for name, fn in (("stop", self.stop), ("shortcuts", self._shortcuts), ("about", self._about),
                         ("connect-toggle", lambda: self.connect_page.toggle()),
                         ("record", lambda: self.record_page.toggle()),
                         ("mark", lambda: self.record_page.mark()),
                         ("pause", lambda: self.watch_page.toggle_pause()),
                         ("page-connect", lambda: self.stack.set_visible_child_name("connect")),
                         ("page-watch", lambda: self.stack.set_visible_child_name("watch")),
                         ("page-record", lambda: self.stack.set_visible_child_name("record")),
                         ("page-replay", lambda: self.stack.set_visible_child_name("replay")),
                         ("page-create", lambda: self.stack.set_visible_child_name("create")),
                         ("page-simulate", lambda: self.stack.set_visible_child_name("simulate")),
                         ("page-flood", lambda: self.stack.set_visible_child_name("flood")),
                         ("page-scenarios", lambda: self.stack.set_visible_child_name("scenarios")),
                         ("page-compare", lambda: self.stack.set_visible_child_name("compare")),
                         ("page-endtoend", lambda: self.stack.set_visible_child_name("endtoend"))):
            a = Gio.SimpleAction(name=name)
            a.connect("activate", lambda _a, _p, fn=fn: fn())
            self.add_action(a)
        self.connect("close-request", self._close_request)
        self._timer = GLib.timeout_add(250, self._tick)
        self._update_controls()

    # Connection.

    def connect_board(self, port, bitrate):
        if self.conn is not None and self.conn.connected:
            return
        self.status.set_label("")
        self.conn = connection.Connection(port, post=post, listener=Bridge(self), bitrate=bitrate)
        self.watch_page.attach(self.conn.monitor)
        self.conn.connect()
        self._update_controls()

    def stop(self):
        if self.conn is not None and self.conn.connected:
            self.conn.stop()
        self._update_controls()

    @property
    def connected(self):
        return self.conn is not None and self.conn.connected

    def refuse(self, e):
        self.last_refusal = str(e)
        self.toasts.add_toast(Adw.Toast(title=str(e), timeout=4))

    def on_state(self, state, reason):
        for c in STATE_CLASSES:
            self.badge.remove_css_class(c)
        self.badge.add_css_class(state)
        name = connection.STATE_NAMES[state]
        self.badge.set_label(name)
        self.mode_lamp.set_state(STATE_LAMPS.get(state, "off"))
        self.badge.update_property([Gtk.AccessibleProperty.LABEL], [f"Board state: {name}"])
        if reason:
            self.status.set_label(reason)
        if state == "offline":
            self.counters.set_label("TEC –  REC –")
            self.bus.set_state("off", "–")
            self.record_page.on_offline()
            self.replay_page.on_offline()
            self.create_page.on_offline()
            self.simulate_page.on_offline()
            self.flood_page.on_offline()
            self.scenarios_page.on_offline()
            self.endtoend_page.on_offline()
        self._update_controls()

    def on_event(self, event):
        self.record_page.on_event(event)
        self.replay_page.on_event(event)
        self.create_page.on_event(event)
        self.simulate_page.on_event(event)
        self.flood_page.on_event(event)
        self.scenarios_page.on_event(event)
        self.endtoend_page.on_event(event)
        if not isinstance(event, (recorder.Progress, replayer.Progress, simulator.Progress, flood.Progress,
                                  scenario.StepProgress, endtoend.Live)):
            self._update_controls()

    def on_armed(self, armed):
        self.bench.set_state(armed)
        self.bench.set_active(armed)
        self._show_armed()
        self._update_controls()

    def _show_armed(self):
        """Armed shows in the header and on every page that transmits."""
        armed = self.conn is not None and self.conn.connected and self.conn.armed
        self.bench_word.set_label("Armed" if armed else "Bench")
        for w in [self.bench_box] + list(self.tx_tags.values()):
            if armed:
                w.add_css_class("armed")
            else:
                w.remove_css_class("armed")

    def _update_controls(self):
        on = self.connected
        self.stop_button.set_sensitive(on)
        self.bench.set_sensitive(on and self.conn.state in ("listen", "ack", "transmitting", "idle"))
        self._show_armed()
        self.connect_page.update(self.conn)
        self.record_page.update(self.conn)
        self.replay_page.update(self.conn)
        self.create_page.update(self.conn)
        self.simulate_page.update(self.conn)
        self.flood_page.update(self.conn)
        self.scenarios_page.update(self.conn)
        self.endtoend_page.update(self.conn)

    def _tick(self):
        snap = None
        if self.conn is not None:
            snap = self.conn.monitor.snapshot(since=self.watch_page.seq, series=self.watch_page.wanted())
            st = snap["status"]
            if self.connected and st["tec"] is not None:
                self.counters.set_label(f"TEC {st['tec']}  REC {st['rec']}")
                self.bus.set_state(bus_lamp(st["state"]), (st["state"] or "–").capitalize())
        self.watch_page.refresh(snap)
        self.record_page.refresh()
        if self.closing and (not self.connected or GLib.get_monotonic_time() > self._close_deadline):
            self.closing = False
            self.destroy()
            return False
        return True

    # The pages, in a sidebar: a header has no room for them all (#26).

    def _sidebar(self):
        self.page_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.page_list.add_css_class("navigation-sidebar")
        self._page_names = []
        self.tx_tags = {}
        headings = {names[0]: title for title, names in GROUPS}
        pages = {p.get_name(): p for p in self.stack.get_pages()}
        for _title, names in GROUPS:
            for name in names:
                page = pages[name]
                row = Gtk.Box(spacing=12, margin_top=4, margin_bottom=4, margin_start=6, margin_end=4)
                row.append(Gtk.Image(icon_name=page.get_icon_name()))
                row.append(Gtk.Label(label=page.get_title(), xalign=0, hexpand=True))
                if name in TRANSMITS:
                    tag = Gtk.Label(label="TX", valign=Gtk.Align.CENTER, tooltip_text="Transmits: bench only")
                    tag.add_css_class("tx-tag")
                    row.append(tag)
                    self.tx_tags[name] = tag
                self.page_list.append(row)
                self._page_names.append(name)
        heads = {}

        def header(row, _before):
            name = self._page_names[row.get_index()]
            if name in headings and row.get_header() is None:
                head = heads.setdefault(name, Gtk.Label(label=headings[name], xalign=0))
                head.add_css_class("nav-heading")
                row.set_header(head)
        self.page_list.set_header_func(header)
        self.page_list.connect("row-selected", self._page_chosen)
        self.stack.connect("notify::visible-child-name", lambda *_: self._show_page())
        self._show_page()
        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, child=self.page_list)
        return scroller

    def _page_chosen(self, _list, row):
        if row is not None:
            self.stack.set_visible_child_name(self._page_names[row.get_index()])

    def _show_page(self):
        name = self.stack.get_visible_child_name()
        if name in self._page_names:
            row = self.page_list.get_row_at_index(self._page_names.index(name))
            if self.page_list.get_selected_row() is not row:
                self.page_list.select_row(row)

    # Bench mode.

    def _bench_switched(self, switch, on):
        if self.conn is None or not self.conn.connected:
            return True
        if not on:
            self.conn.disarm()
            return True
        if self.conn.armed:
            return True
        dialog = Adw.AlertDialog(heading="Arm bench mode?",
                                 body="This connection may then transmit: the bench beacon (0x0CBB0001 "
                                      "every 10 ms), replays, made-up frames, a simulated ECU, floods, "
                                      "scenarios and end-to-end runs. "
                                      "Never on a car.")
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("arm", "Arm")
        dialog.set_response_appearance("arm", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", self._bench_answer)
        dialog.present(self)
        self.arm_dialog = dialog
        return True                     # the switch moves once armed

    def _bench_answer(self, dialog, response):
        self.arm_dialog = None
        if response == "arm":
            try:
                self.conn.arm()
            except safety.Refused as e:
                self.refuse(e)
        self.bench.set_active(self.conn is not None and self.conn.armed)

    # Closing: always offline first.

    def _close_request(self, _win):
        if self.connected:
            self.closing = True
            self._close_deadline = GLib.get_monotonic_time() + CLOSE_LIMIT_S * 1_000_000
            self.conn.stop("Closed")
            self.set_sensitive(False)
            return True
        GLib.source_remove(self._timer)
        return False

    # Menu.

    def _shortcuts(self):
        dialog = Adw.ShortcutsDialog()
        section = Adw.ShortcutsSection(title="CANPico")
        for title, accel in (("Stop", "<Control>period"), ("Connect or disconnect", "<Control>Return"),
                             ("Record or stop recording", "<Control>r"), ("Add a marker", "<Control>m"),
                             ("Pause the trace", "<Control>p"), ("Connect page", "<Alt>1"),
                             ("Watch page", "<Alt>2"), ("Record page", "<Alt>3"), ("Replay page", "<Alt>4"),
                             ("Create page", "<Alt>5"), ("Simulate page", "<Alt>6"), ("Flood page", "<Alt>7"),
                             ("Scenarios page", "<Alt>8"), ("Compare page", "<Alt>9"),
                             ("End to end page", "<Alt>0"),
                             ("Quit", "<Control>q")):
            section.add(Adw.ShortcutsItem(title=title, accelerator=accel))
        dialog.add(section)
        dialog.present(self)

    def _about(self):
        Adw.AboutDialog(application_name="CANPico", application_icon=desktop.APP_ID,
                        version=self.get_application().version, comments="Watch, record, replay, simulate, flood and test a CAN bus",
                        website="https://github.com/ctrmint/canpico-capture").present(self)

