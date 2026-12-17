"""A small line graph of one value over the last minute, with a hover read-out."""
from __future__ import annotations

from gi.repository import Adw, Gtk

WINDOW_S = 60.0


def nice(x):
    if x == 0 or abs(x) >= 100:
        return f"{x:.0f}"
    return f"{x:.3g}"


class Graph(Gtk.DrawingArea):
    def __init__(self):
        super().__init__(content_height=150, hexpand=True)
        self.points, self.now, self.units = [], 0.0, ""
        self.hover = None
        self.set_draw_func(self._draw)
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", lambda _c, x, y: self._hover(x))
        motion.connect("leave", lambda _c: self._hover(None))
        self.add_controller(motion)
        self.update_property([Gtk.AccessibleProperty.LABEL], ["Graph of the chosen value"])

    def show(self, points, now, units=""):
        self.points, self.now, self.units = [p for p in points if p[0] >= now - WINDOW_S], now, units
        self.queue_draw()

    def _hover(self, x):
        self.hover = x
        self.queue_draw()

    def _draw(self, _area, cr, w, h):
        fg = self.get_color()
        accent = Adw.StyleManager.get_default().get_accent_color_rgba()
        left, right, top, bottom = 56, 12, 10, 22
        pw, ph = max(1, w - left - right), max(1, h - top - bottom)
        cr.set_font_size(11)

        def ink(alpha):
            cr.set_source_rgba(fg.red, fg.green, fg.blue, fg.alpha * alpha)

        ink(0.15)
        cr.set_line_width(1)
        for frac in (0.0, 0.5, 1.0):
            y = top + ph * frac + 0.5
            cr.move_to(left, y)
            cr.line_to(left + pw, y)
        cr.stroke()
        ink(0.6)
        for text, x in ((f"−{WINDOW_S:.0f} s", left), ("now", left + pw - 22)):
            cr.move_to(x, h - 6)
            cr.show_text(text)
        if not self.points:
            ink(0.5)
            cr.move_to(left + pw / 2 - 24, top + ph / 2)
            cr.show_text("No data")
            return
        vals = [v for _, v in self.points]
        lo, hi = min(vals), max(vals)
        if hi - lo < 1e-9:
            lo, hi = lo - 1, hi + 1
        for frac, v in ((0.0, hi), (0.5, (lo + hi) / 2), (1.0, lo)):
            cr.move_to(4, top + ph * frac + 4)
            cr.show_text(nice(v))

        def xy(t, v):
            return left + pw * (1 - (self.now - t) / WINDOW_S), top + ph * (hi - v) / (hi - lo)

        cr.set_source_rgba(accent.red, accent.green, accent.blue, 1)
        cr.set_line_width(2)
        cr.set_line_join(1)
        for i, (t, v) in enumerate(self.points):
            x, y = xy(t, v)
            if i == 0:
                cr.move_to(x, y)
            else:
                cr.line_to(x, y)
        cr.stroke()
        if self.hover is not None and left <= self.hover <= left + pw:
            t_at = self.now - WINDOW_S * (1 - (self.hover - left) / pw)
            t, v = min(self.points, key=lambda p: abs(p[0] - t_at))
            x, y = xy(t, v)
            ink(0.4)
            cr.set_line_width(1)
            cr.move_to(x + 0.5, top)
            cr.line_to(x + 0.5, top + ph)
            cr.stroke()
            cr.set_source_rgba(accent.red, accent.green, accent.blue, 1)
            cr.arc(x, y, 4, 0, 6.2832)
            cr.fill()
            ink(1)
            label = f"{nice(v)}{' ' + self.units if self.units else ''}   {self.now - t:.1f} s ago"
            cr.move_to(min(x + 8, left + pw - 150), top + 12)
            cr.show_text(label)
