"""Two columns of preference groups that keep their places, scrolling as one."""
from gi.repository import Adw, Gtk


class Columns(Gtk.ScrolledWindow):
    def __init__(self):
        super().__init__(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        box = Gtk.Box(spacing=36, homogeneous=True, margin_top=24, margin_bottom=24, margin_start=24,
                      margin_end=24)
        self.left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24, valign=Gtk.Align.START)
        self.right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24, valign=Gtk.Align.START)
        box.append(self.left)
        box.append(self.right)
        self.set_child(Adw.Clamp(maximum_size=1200, tightening_threshold=900, child=box))
