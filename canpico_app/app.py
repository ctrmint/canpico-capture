"""The application: one window, the shortcuts, the style, the icon, and offline on SIGINT, SIGTERM or
SIGHUP."""
from __future__ import annotations

import signal
import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from canpico import scenario  # noqa: E402

from . import desktop  # noqa: E402
from .window import Window  # noqa: E402

APP_ID = desktop.APP_ID
ACCELS = {
    "win.stop": ["<Control>period"],
    "win.connect-toggle": ["<Control>Return"],
    "win.record": ["<Control>r"],
    "win.mark": ["<Control>m"],
    "win.pause": ["<Control>p"],
    "win.page-connect": ["<Alt>1"],
    "win.page-watch": ["<Alt>2"],
    "win.page-record": ["<Alt>3"],
    "win.page-replay": ["<Alt>4"],
    "win.page-create": ["<Alt>5"],
    "win.page-simulate": ["<Alt>6"],
    "win.page-flood": ["<Alt>7"],
    "win.page-scenarios": ["<Alt>8"],
    "win.page-compare": ["<Alt>9"],
    "win.page-endtoend": ["<Alt>0"],
    "window.close": ["<Control>w"],
    "app.quit": ["<Control>q"],
}


def version():
    """As the scenario reports give it: the clone's version and commit."""
    return scenario.version()


class App(Adw.Application):
    def __init__(self, signals=True, app_id=APP_ID):
        super().__init__(application_id=app_id, flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.version = version()
        self.signals = signals
        self.window = None
        self.connect("activate", self._activate)
        self.connect("startup", self._startup)

    def _startup(self, _app):
        css = Gtk.CssProvider()
        css.load_from_path(str(Path(__file__).with_name("style.css")))
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        # The panel follows GNOME's light and dark styles: this stylesheet's dark rules follow
        # libadwaita's choice, as its own stylesheets do (#46).
        style = Adw.StyleManager.get_default()

        def scheme(*_):
            css.set_property("prefers-color-scheme", Gtk.InterfaceColorScheme.DARK if style.get_dark()
                             else Gtk.InterfaceColorScheme.LIGHT)
        style.connect("notify::dark", scheme)
        scheme()
        self.css = css
        # The icon from the clone, installed or not (#40).
        Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(str(desktop.ICONS))
        Gtk.Window.set_default_icon_name(APP_ID)
        quit_ = Gio.SimpleAction(name="quit")
        quit_.connect("activate", lambda *_: self.quit_offline())
        self.add_action(quit_)
        for action, accels in ACCELS.items():
            self.set_accels_for_action(action, accels)
        if self.signals:
            try:
                gi.require_version("GLibUnix", "2.0")
                from gi.repository import GLibUnix
                add = GLibUnix.signal_add
            except (ImportError, ValueError):
                add = GLib.unix_signal_add
            for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                add(GLib.PRIORITY_HIGH, sig, self._signalled)

    def _activate(self, _app):
        if self.window is None:
            self.window = Window(self)
        self.window.present()

    def quit_offline(self):
        """Close the window, which takes the board offline first."""
        if self.window is not None:
            self.window.close()
        else:
            self.quit()

    def _signalled(self):
        self.quit_offline()
        return True


def main(argv=None):
    app = App()
    return app.run(sys.argv if argv is None else argv)
