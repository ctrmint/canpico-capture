"""A graph of one value over the last minute, drawn as on a scope's screen: a graticule of six
10-second divisions, the scale in the mono face, and a read-out under the pointer (CAP-23)."""
from __future__ import annotations

import cairo
from gi.repository import Gtk

WINDOW_S = 60.0
DIVISIONS_X, DIVISIONS_Y = 6, 4
FONT = "Adwaita Mono"
INK = (0.835, 0.886, 0.898)          # the screen's ink
DIM = (0.49, 0.588, 0.612)           # the screen's dim ink
GRID = (0.49, 0.588, 0.612)
SCREEN = (0.059, 0.102, 0.122)


def nice(x):
    if x == 0 or abs(x) >= 100:
        return f"{x:.0f}"
    return f"{x:.3g}"


def rgb(hex_colour):
    h = hex_colour.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


class Graph(Gtk.DrawingArea):
    def __init__(self):
        super().__init__(content_height=190, hexpand=True)
        self.points, self.now, self.units = [], 0.0, ""
        self.colour = INK
        self.hover = None
        self.set_draw_func(self._draw)
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", lambda _c, x, y: self._hover(x))
        motion.connect("leave", lambda _c: self._hover(None))
        self.add_controller(motion)
        self.update_property([Gtk.AccessibleProperty.LABEL], ["Graph of the chosen value"])

    def show(self, points, now, units="", colour=None):
        self.points, self.now, self.units = [p for p in points if p[0] >= now - WINDOW_S], now, units
        self.colour = rgb(colour) if colour else INK
        self.queue_draw()

    def _hover(self, x):
        self.hover = x
        self.queue_draw()

    def _draw(self, _area, cr, w, h):
        left, right, top, bottom = 52, 6, 4, 20
        pw, ph = max(1, w - left - right), max(1, h - top - bottom)
        cr.select_font_face(FONT, cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
        cr.set_font_size(10.5)

        def ink(c, alpha=1.0):
            cr.set_source_rgba(c[0], c[1], c[2], alpha)

        # The graticule: dotted divisions, a solid frame, and small ticks along the centre lines.
        cr.set_line_width(1)
        cr.set_dash([1, 3])
        ink(GRID, 0.35)
        for i in range(1, DIVISIONS_X):
            x = round(left + pw * i / DIVISIONS_X) + 0.5
            cr.move_to(x, top)
            cr.line_to(x, top + ph)
        for i in range(1, DIVISIONS_Y):
            y = round(top + ph * i / DIVISIONS_Y) + 0.5
            cr.move_to(left, y)
            cr.line_to(left + pw, y)
        cr.stroke()
        cr.set_dash([])
        ink(GRID, 0.5)
        cr.rectangle(left + 0.5, top + 0.5, pw - 1, ph - 1)
        cr.stroke()
        cx, cy = round(left + pw / 2) + 0.5, round(top + ph / 2) + 0.5
        for i in range(DIVISIONS_X * 5 + 1):
            x = round(left + pw * i / (DIVISIONS_X * 5)) + 0.5
            cr.move_to(x, cy - 2)
            cr.line_to(x, cy + 2)
        for i in range(DIVISIONS_Y * 5 + 1):
            y = round(top + ph * i / (DIVISIONS_Y * 5)) + 0.5
            cr.move_to(cx - 2, y)
            cr.line_to(cx + 2, y)
        cr.stroke()

        ink(DIM)
        for i in range(DIVISIONS_X + 1):
            secs = WINDOW_S * (1 - i / DIVISIONS_X)
            text = "now" if secs == 0 else f"−{secs:.0f} s"
            ext = cr.text_extents(text)
            x = left + pw * i / DIVISIONS_X - ext.x_advance / 2
            cr.move_to(min(max(x, left), left + pw - ext.x_advance), h - 5)
            cr.show_text(text)
        if not self.points:
            text = "No data"
            ext = cr.text_extents(text)
            cr.move_to(left + (pw - ext.x_advance) / 2, top + ph / 2 - 6)
            cr.show_text(text)
            return
        vals = [v for _, v in self.points]
        lo, hi = min(vals), max(vals)
        if hi - lo < 1e-9:
            lo, hi = lo - 1, hi + 1
        pad = (hi - lo) * 0.08
        lo, hi = lo - pad, hi + pad
        for i in range(DIVISIONS_Y + 1):
            v = hi - (hi - lo) * i / DIVISIONS_Y
            text = nice(v)
            ext = cr.text_extents(text)
            cr.move_to(left - 6 - ext.x_advance, top + ph * i / DIVISIONS_Y + 4)
            cr.show_text(text)

        def xy(t, v):
            return left + pw * (1 - (self.now - t) / WINDOW_S), top + ph * (hi - v) / (hi - lo)

        cr.save()
        cr.rectangle(left, top, pw, ph)
        cr.clip()
        ink(self.colour)
        cr.set_line_width(2)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        for i, (t, v) in enumerate(self.points):
            x, y = xy(t, v)
            if i == 0:
                cr.move_to(x, y)
            else:
                cr.line_to(x, y)
        cr.stroke()
        cr.restore()
        if self.hover is not None and left <= self.hover <= left + pw:
            t_at = self.now - WINDOW_S * (1 - (self.hover - left) / pw)
            t, v = min(self.points, key=lambda p: abs(p[0] - t_at))
            x, y = xy(t, v)
            ink(INK, 0.45)
            cr.set_line_width(1)
            cr.set_dash([3, 3])
            cr.move_to(round(x) + 0.5, top)
            cr.line_to(round(x) + 0.5, top + ph)
            cr.stroke()
            cr.set_dash([])
            ink(SCREEN)
            cr.arc(x, y, 6, 0, 6.2832)
            cr.fill()
            ink(self.colour)
            cr.arc(x, y, 4, 0, 6.2832)
            cr.fill()
            label = f"{nice(v)}{' ' + self.units if self.units else ''}   {self.now - t:.1f} s ago"
            ext = cr.text_extents(label)
            lx = min(x + 10, left + pw - ext.x_advance - 10)
            ink(SCREEN, 0.9)
            cr.rectangle(lx - 5, top + 5, ext.x_advance + 10, 18)
            cr.fill()
            ink(INK)
            cr.move_to(lx, top + 18)
            cr.show_text(label)
