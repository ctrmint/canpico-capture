"""The app on the desktop (#40, ADR 0003): `make install-app` puts a .desktop file and the app's
icons in ~/.local/share (or $XDG_DATA_HOME), so GNOME lists it; the app still runs from this
clone. `make uninstall-app` takes them away. Needs only Python's standard library, not GTK.

    python3 -m canpico_app.desktop install
    python3 -m canpico_app.desktop uninstall

No icon cache is written: GNOME reads ~/.local/share/icons without one, and a cache left there
would hide the icons other programs add later."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

APP_ID = "io.github.ctrmint.CANPico"      # canpico_app.app.APP_ID: the window's ID, matched to the file's name
HERE = Path(__file__).resolve().parent
CLONE = HERE.parent
ICONS = HERE / "icons"                     # hicolor/<size>/apps/, as installed
ICON_FILES = (Path("hicolor/scalable/apps") / f"{APP_ID}.svg",
              Path("hicolor/symbolic/apps") / f"{APP_ID}-symbolic.svg")


class Refused(Exception):
    pass


def data_home():
    """$XDG_DATA_HOME, or ~/.local/share."""
    d = os.environ.get("XDG_DATA_HOME")
    return Path(d) if d and Path(d).is_absolute() else Path.home() / ".local" / "share"


def exec_quote(path):
    """A path as one argument of a desktop entry's Exec key (the Desktop Entry Specification):
    quoted when it needs it, with ", `, $ and \\ escaped, and % doubled."""
    s = str(path).replace("%", "%%")
    if not any(c in s for c in ' \t\n"\'\\><~|&;$*?#()`'):
        return s
    for c in '\\"`$':
        s = s.replace(c, "\\" + c)
    return '"' + s + '"'


def entry(launcher):
    """The .desktop file for the launcher in this clone. (The backslashes of a quoted Exec are
    escaped again, as the file's string values are.)"""
    return "\n".join([
        "[Desktop Entry]",
        "Type=Application",
        "Name=CANPico",
        "GenericName=CAN Bus Tool",
        "Comment=Watch, record, replay, simulate, flood and test a CAN bus",
        "Exec=" + exec_quote(launcher).replace("\\", "\\\\"),
        f"Icon={APP_ID}",
        "Terminal=false",
        "Categories=Development;Electronics;",
        "Keywords=CAN;bus;OBD;CANPico;pcap;",
        "StartupNotify=true",
        f"StartupWMClass={APP_ID}",
        "",
    ])


def targets(home=None):
    """Where install() writes: the .desktop file, then each icon."""
    home = home or data_home()
    return [home / "applications" / f"{APP_ID}.desktop"] + [home / "icons" / f for f in ICON_FILES]


def install(home=None, clone=CLONE):
    """Write the .desktop file and the icons; return the paths written."""
    launcher = Path(clone).resolve() / "canpico-app"
    if not (launcher.is_file() and os.access(launcher, os.X_OK)):
        raise Refused(f"{launcher} isn't there, or can't be run: install from a clone of canpico-capture")
    desktop, *icons = targets(home)
    desktop.parent.mkdir(parents=True, exist_ok=True)
    desktop.write_text(entry(launcher), encoding="utf-8")
    for src, dst in zip(ICON_FILES, icons):
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ICONS / src, dst)
    return [desktop, *icons]


def uninstall(home=None):
    """Remove what install() writes, and nothing else; return the paths removed."""
    gone = []
    for p in targets(home):
        if p.is_file():
            p.unlink()
            gone.append(p)
    return gone


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv not in (["install"], ["uninstall"]):
        print("usage: python3 -m canpico_app.desktop install|uninstall", file=sys.stderr)
        return 2
    if argv == ["install"]:
        try:
            paths = install(clone=CLONE)
        except Refused as e:
            print(e, file=sys.stderr)
            return 1
        for p in paths:
            print(f"wrote {p}")
        print("CANPico is in the app grid; it runs from " + str(CLONE.resolve()))
    else:
        paths = uninstall()
        for p in paths:
            print(f"removed {p}")
        if not paths:
            print("nothing to remove")
    return 0


if __name__ == "__main__":
    sys.exit(main())
