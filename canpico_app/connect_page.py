"""Connect (CAP-21): the boards, their firmware, the bitrate and the mode, the bench beacon, and
the wiring card."""
from __future__ import annotations

import os
import threading

import cairo
from gi.repository import Adw, GLib, Gtk

from .columns import Columns
from .instrument import Screen, action, run_button

from canpico import board, safety

BITRATES = (125000, 250000, 500000, 1000000)
MODES = ("listen", "ack")
CAN_H, CAN_L = (0.96, 0.83, 0.18), (0.2, 0.82, 0.48)     # as in the app's icon: CAN-H yellow, CAN-L green
INK, DIM = (0.835, 0.886, 0.898), (0.49, 0.588, 0.612)
WIRING = (("CAN-H", "OBD pin 6"), ("CAN-L", "OBD pin 14"), ("Terminator", "JP1 on the CANPico"),
          ("Termination", "Pins 6 to 14, ignition off: about 60 Ω means both ends are terminated"))


class Plug(Gtk.DrawingArea):
    """The OBD-II plug seen from its pins, the wide row on top: pins 8 to 1, then 16 to 9, with
    CAN-H (6) and CAN-L (14) lit and named. The mirror image of the car's socket."""

    def __init__(self):
        super().__init__(content_height=176, hexpand=True)
        self.set_draw_func(self._draw)
        self.update_property([Gtk.AccessibleProperty.LABEL],
                             ["The plug seen from its pins: CAN-H on pin 6, 3rd from the left on the wide row; "
                              "CAN-L on pin 14, below it"])

    PITCH, R, TOP, DEPTH = 36, 11.5, 38, 94

    def body(self, w):
        """The plug's left edge and width at the wide row."""
        width = self.PITCH * 8 + 28
        return (w - width) / 2, width

    def centre(self, pin, w):
        """Where a pin is drawn: the wide row is 8 to 1 from the left, the other row 16 to 9."""
        x0, _ = self.body(w)
        row = 0 if pin <= 8 else 1
        i = (8 - pin) if row == 0 else (16 - pin)
        return x0 + 14 + self.PITCH / 2 + i * self.PITCH, self.TOP + (28 if row == 0 else 66)

    def _draw(self, _area, cr, w, h):
        r = self.R
        x0, width = self.body(w)
        y0, depth = self.TOP, self.DEPTH
        inset = self.PITCH * 0.6
        cr.set_line_width(1.5)
        cr.set_source_rgba(*DIM, 0.8)
        cr.move_to(x0 + 6, y0)
        cr.line_to(x0 + width - 6, y0)
        cr.line_to(x0 + width - inset, y0 + depth)
        cr.line_to(x0 + inset, y0 + depth)
        cr.close_path()
        cr.stroke()
        cr.select_font_face("Adwaita Mono", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(10.5)
        for pin in range(1, 17):
            x, y = self.centre(pin, w)
            lit = CAN_H if pin == 6 else CAN_L if pin == 14 else None
            cr.new_sub_path()
            cr.arc(x, y, r, 0, 6.2832)
            if lit:
                cr.set_source_rgb(*lit)
                cr.fill()
                cr.set_source_rgb(0.06, 0.1, 0.12)
            else:
                cr.set_source_rgba(*DIM, 0.7)
                cr.stroke()
                cr.set_source_rgba(*DIM, 1)
            text = str(pin)
            ext = cr.text_extents(text)
            cr.move_to(x - ext.x_advance / 2, y + 3.8)
            cr.show_text(text)
            cr.new_path()
        cr.set_font_size(11)
        for text, colour, pin, ly in (("CAN-H", CAN_H, 6, y0 - 14), ("CAN-L", CAN_L, 14, y0 + depth + 26)):
            x, y = self.centre(pin, w)
            y = y - r if pin == 6 else y + r
            cr.new_path()
            cr.set_source_rgb(*colour)
            cr.set_line_width(1)
            cr.move_to(round(x) + 0.5, y)
            cr.line_to(round(x) + 0.5, ly + (4 if ly < y else -14))
            cr.stroke()
            cr.set_source_rgb(*INK)
            cr.move_to(x + 6, ly)
            cr.show_text(text)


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

        self.button = run_button("Connect", "Connect listen-only (Ctrl+Return)")
        self.button.connect("clicked", self._clicked)
        box, self.interlock = action(self.button)
        self.left.append(box)

        wiring = Screen("Wiring", tag="Plug seen from its pins", spacing=10)
        wiring.tag.remove_css_class("screen-tag")
        wiring.tag.add_css_class("dim-label")
        wiring.append(Plug())
        facts = Gtk.Grid(column_spacing=16, row_spacing=6)
        for i, (title, sub) in enumerate(WIRING):
            name = Gtk.Label(label=title, xalign=0, yalign=0)
            name.add_css_class("readout-caption")
            fact = Gtk.Label(label=sub, xalign=0, wrap=True, hexpand=True)
            facts.attach(name, 0, i, 1, 1)
            facts.attach(fact, 1, i, 1, 1)
        wiring.append(facts)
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
            self.interlock.show(None if on or (self.port is not None and not self._probing) else
                                "No CANPico found" if self.port is None else "Reading the board")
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
