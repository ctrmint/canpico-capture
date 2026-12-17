"""Connect (CAP-21): the boards, their firmware, the bitrate and the mode, the bench beacon, and
the wiring card."""
from __future__ import annotations

import os
import threading

from .columns import Columns
from gi.repository import Adw, GLib, Gtk

from canpico import board, safety

BITRATES = (125000, 250000, 500000, 1000000)
MODES = ("listen", "ack")


def row(title, subtitle=""):
    r = Adw.ActionRow(title=title, subtitle=subtitle)
    r.set_subtitle_selectable(True)
    return r


class ConnectPage(Columns):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.port = None
        self._probing = False
        self._updating = False

        boards = Adw.PreferencesGroup(title="Board")
        refresh = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Look again", valign=Gtk.Align.CENTER)
        refresh.add_css_class("flat")
        refresh.connect("clicked", lambda _b: self.scan())
        boards.set_header_suffix(refresh)
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.list.add_css_class("boxed-list")
        boards.add(self.list)
        self.firmware = row("Firmware", "–")
        self.access = row("Access", "–")
        info = Adw.PreferencesGroup()
        info.add(self.firmware)
        info.add(self.access)
        self.left.append(boards)
        self.left.append(info)

        bus = Adw.PreferencesGroup(title="Bus")
        self.bitrate = Adw.ComboRow(title="Bitrate",
                                    model=Gtk.StringList.new([f"{b // 1000} kbit/s" for b in BITRATES]))
        self.bitrate.set_selected(BITRATES.index(500000))
        self.mode = Adw.ComboRow(title="Mode", model=Gtk.StringList.new(["Listen only", "Acknowledge"]))
        self.mode.connect("notify::selected", self._mode_chosen)
        self.beacon = Adw.SwitchRow(title="Bench beacon", subtitle="0x0CBB0001 every 10 ms")
        self.beacon.connect("notify::active", self._beacon_switched)
        for r in (self.bitrate, self.mode, self.beacon):
            bus.add(r)
        self.left.append(bus)

        act = Adw.PreferencesGroup()
        self.button = Gtk.Button(label="Connect", halign=Gtk.Align.CENTER, width_request=180)
        self.button.add_css_class("pill")
        self.button.add_css_class("suggested-action")
        self.button.connect("clicked", self._clicked)
        act.add(self.button)
        self.left.append(act)

        wiring = Adw.PreferencesGroup(title="Wiring")
        for title, sub in (("CAN-H", "OBD pin 6"), ("CAN-L", "OBD pin 14"),
                           ("The plug", "Seen from its pins, wide row on top: pin 6 is 3rd from the left, "
                                        "pin 14 below it"),
                           ("Terminator", "JP1 on the CANPico"),
                           ("Termination", "Pins 6 to 14, ignition off: about 60 Ω means both ends "
                                               "are terminated")):
            wiring.add(row(title, sub))
        self.right.append(wiring)
        self.scan()

    # Boards.

    def scan(self):
        while (child := self.list.get_first_child()) is not None:
            self.list.remove(child)
        ports = board.list_boards()
        group = None
        if self.port not in ports:
            self.port = ports[0] if ports else None
        for p in ports:
            name = os.path.basename(p)
            r = Adw.ActionRow(title=name.replace("usb-MicroPython_Board_in_FS_mode_", "CANPico ").replace("-if00", ""),
                              subtitle=os.path.realpath(p))
            check = Gtk.CheckButton(active=p == self.port, valign=Gtk.Align.CENTER)
            if group is None:
                group = check
            else:
                check.set_group(group)
            check.connect("toggled", lambda c, p=p: c.get_active() and self._choose(p))
            r.add_prefix(check)
            r.set_activatable_widget(check)
            self.list.append(r)
        if not ports:
            r = Adw.ActionRow(title="No CANPico found", subtitle=board.BY_ID)
            r.set_sensitive(False)
            self.list.append(r)
        self._probe()
        self.update(self.win.conn)

    def _choose(self, port):
        self.port = port
        self._probe()

    def _probe(self):
        """The board's firmware banner and whether this user may open it, off the UI thread."""
        if self.port is None or self.win.connected or self._probing:
            if self.port is None:
                self.firmware.set_subtitle("–")
                self.access.set_subtitle("–")
            return
        self._probing = True
        self.firmware.set_subtitle("…")
        port = self.port
        self.update(self.win.conn)

        def work():
            try:
                banner, access = board.info(port) or "No answer", "Allowed"
            except board.BoardError as e:
                banner = "–"
                access = board.ACCESS_ADVICE if "dialout" in str(e) else str(e).split(": ", 1)[-1]
            GLib.idle_add(self._probed, port, banner, access)
        threading.Thread(target=work, daemon=True).start()

    def _probed(self, port, banner, access):
        self._probing = False
        if port == self.port:
            self.firmware.set_subtitle(banner)
            self.access.set_subtitle(access)
        self.update(self.win.conn)
        return False

    # Connecting.

    def _clicked(self, _b):
        self.toggle()

    def toggle(self):
        if self.win.connected:
            self.win.stop()
        elif self.port is not None and not self._probing:
            self.win.connect_board(self.port, BITRATES[self.bitrate.get_selected()])

    def _mode_chosen(self, *_):
        if self._updating or not self.win.connected:
            return
        try:
            self.win.conn.set_mode(MODES[self.mode.get_selected()])
        except safety.Refused as e:
            self.win.refuse(e)
            self.update(self.win.conn)

    def _beacon_switched(self, *_):
        if self._updating or not self.win.connected:
            return
        try:
            self.win.conn.beacon(self.beacon.get_active())
        except safety.Refused as e:
            self.win.refuse(e)
            self.update(self.win.conn)

    def update(self, conn):
        """Make the controls show conn: called after every change."""
        self._updating = True
        try:
            on = conn is not None and conn.connected
            stopping = on and conn.state == "stopping"
            self.button.set_label("Disconnect" if on else "Connect")
            for c in ("suggested-action", "destructive-action"):
                self.button.remove_css_class(c)
            self.button.add_css_class("destructive-action" if on else "suggested-action")
            self.button.set_sensitive(not stopping and (on or (self.port is not None and not self._probing)))
            self.bitrate.set_sensitive(not on)
            self.list.set_sensitive(not on)
            recording = on and conn.session is not None and conn.session.recording is not None
            replaying = on and conn.job is not None
            self.mode.set_sensitive(on and not stopping and not recording and not conn.beaconing and not replaying)
            self.mode.set_selected(MODES.index(conn.mode) if on else 0)
            self.beacon.set_sensitive(on and conn.armed and not recording and not stopping and not replaying)
            self.beacon.set_active(on and conn.beaconing)
        finally:
            self._updating = False
