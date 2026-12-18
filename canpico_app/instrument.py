"""The instrument's parts (CAP-23, ADR 0004): dark display screens for live data, readouts with
their units, lamps that back up a word, the line of what a run is doing, and the interlock line
that says why a control is unavailable. Every part keeps its size whatever it shows."""
from __future__ import annotations

from gi.repository import Gtk, Pango

from canpico import ecu

LAMP_STATES = ("off", "good", "warn", "bad")

# The ECU's own IDs: their identity colours on a screen, validated as a set against the screen
# (colour-blind pairs included). Text stays in the screen's ink; a mark beside it carries this.
BROADCAST, REQUESTS, REPLIES = "#d28e05", "#338ced", "#e24d8b"
SCREEN = (0x0F / 255, 0x1A / 255, 0x1F / 255)


def identity(cid, ext):
    """The identity colour of one of the ECU's own IDs, or None for any other ID."""
    if any(p.is_broadcast(cid, ext) for p in ecu.PROFILES.values()):
        return BROADCAST
    if ext and cid == ecu.REQUEST_ID:
        return REQUESTS
    if ext and cid == ecu.REPLY_ID:
        return REPLIES
    return None

UNITS = {"a second": "/s", "%": "%", "ms": "ms", "µs": "µs", "rpm": "rpm", "°C": "°C", "V": "V", "°": "°",
         "ppm": "ppm", "s": "s", "MB": "MB", "bit/s": "bit/s"}


def split_unit(name):
    """'Longest gap, µs' -> ('Longest gap', 'µs'); a name with no unit after its comma stays whole."""
    head, sep, tail = name.rpartition(", ")
    if sep and tail in UNITS:
        return head, UNITS[tail]
    return name, ""


class Lamp(Gtk.Box):
    """A lamp and its word: the word carries the meaning, the lamp backs it up."""

    def __init__(self, word="", state="off", mono=False):
        super().__init__(spacing=7, valign=Gtk.Align.CENTER)
        self.add_css_class("lamp")
        self.dot = Gtk.Box(valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
        self.dot.add_css_class("lamp-dot")
        self.word = Gtk.Label(label=word, xalign=0)
        if mono:
            self.word.add_css_class("mono")
        self.append(self.dot)
        self.append(self.word)
        self.state = None
        self.set_state(state)

    def set_state(self, state, word=None):
        for s in LAMP_STATES:
            self.remove_css_class(s)
        self.add_css_class(state)
        self.state = state
        if word is not None:
            self.word.set_label(word)


class Readout(Gtk.Box):
    """A caption above a value in the mono face, its unit just after it. The slot keeps the width of
    chars digits and the unit, whatever the value, so nothing beside it moves."""

    def __init__(self, caption, unit="", chars=8, size=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        self.add_css_class("readout")
        if size:
            self.add_css_class(size)
        self.caption = Gtk.Label(label=caption, xalign=0, ellipsize=Pango.EllipsizeMode.END)
        self.caption.add_css_class("readout-caption")
        ghost = self._line("8" * chars, unit)[0]
        ghost.set_opacity(0)
        line, self.value, self.unit = self._line("–", unit)
        line.set_halign(Gtk.Align.START)
        self.value.set_ellipsize(Pango.EllipsizeMode.END)
        slot = Gtk.Overlay(child=ghost)
        slot.add_overlay(line)
        slot.set_clip_overlay(line, True)
        self.append(self.caption)
        self.append(slot)

    @staticmethod
    def _line(text, unit):
        line = Gtk.Box(spacing=5)
        value = Gtk.Label(label=text, xalign=0, valign=Gtk.Align.BASELINE_FILL)
        value.add_css_class("readout-value")
        u = Gtk.Label(label=unit, xalign=0, valign=Gtk.Align.BASELINE_FILL)
        u.add_css_class("readout-unit")
        line.append(value)
        line.append(u)
        return line, value, u

    def set(self, text, stale=False):
        self.value.set_label(text)
        if stale:
            self.add_css_class("stale")
        else:
            self.remove_css_class("stale")

    def set_unit(self, unit):
        self.unit.set_label(unit)


class Readouts(Gtk.Grid):
    """Readouts in a grid, fixed in place: – when there's nothing. Names keep their unit after a
    comma ('Longest gap, µs'); labels maps each name to its value's label."""

    def __init__(self, names, columns=3, chars=8, unit="", size=None):
        super().__init__(column_spacing=18, row_spacing=12, column_homogeneous=True)
        self.add_css_class("readouts")
        self.labels = {}
        self.readouts = {}
        for i, name in enumerate(names):
            caption, own = split_unit(name)
            r = Readout(caption, own or unit, chars, size)
            self.attach(r, i % columns, i // columns, 1, 1)
            self.labels[name] = r.value
            self.readouts[name] = r

    def show(self, values):
        for name, label in self.labels.items():
            v = values.get(name)
            label.set_label("–" if v is None else v if isinstance(v, str) else f"{v:,}")


class Screen(Gtk.Box):
    """A dark display screen set into the panel, with its legend and an optional tag on the right."""

    def __init__(self, title="", tag=None, tag_tip=None, spacing=12):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=spacing)
        self.add_css_class("screen")
        head = Gtk.Box(spacing=8)
        head.add_css_class("screen-head")
        self.title = Gtk.Label(label=title, xalign=0, hexpand=True)
        self.title.add_css_class("screen-title")
        head.append(self.title)
        self.tag = None
        if tag:
            self.tag = Gtk.Label(label=tag, tooltip_text=tag_tip)
            self.tag.add_css_class("screen-tag")
            head.append(self.tag)
        self.head = head
        self.append(head)


class StateLine(Gtk.Box):
    """What a run is doing, in a word, and a line or two below it that keep their room."""

    def __init__(self, title="Idle", subtitle="–", lines=1):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.add_css_class("state-line")
        # Markup, as in a libadwaita row's title and subtitle: callers escape what they show.
        self._title = Gtk.Label(label=title, xalign=0, ellipsize=Pango.EllipsizeMode.END, use_markup=True)
        self._title.add_css_class("state-title")
        self._sub = Gtk.Label(label=subtitle, xalign=0, yalign=0, wrap=True,
                              wrap_mode=Pango.WrapMode.WORD_CHAR, ellipsize=Pango.EllipsizeMode.END, use_markup=True)
        self._sub.add_css_class("state-sub")
        self.append(self._title)
        self.append(self._sub)
        self.set_subtitle_lines(lines)

    def get_title(self):
        return self._title.get_label()

    def set_title(self, text):
        self._title.set_label(text)

    def get_subtitle(self):
        return self._sub.get_label()

    def set_subtitle(self, text):
        self._sub.set_label(text)

    def set_subtitle_lines(self, n):
        self._sub.set_lines(n)
        for c in ("lines-1", "lines-2", "lines-3"):
            self._sub.remove_css_class(c)
        self._sub.add_css_class(f"lines-{min(max(n, 1), 3)}")


class Interlock(Gtk.Label):
    """Under a control that starts a run: why it's unavailable, or nothing. Its line is always
    kept, so nothing moves when the reason comes and goes."""

    def __init__(self):
        super().__init__(label="", xalign=0.5, ellipsize=Pango.EllipsizeMode.END)
        self.add_css_class("interlock")

    def show(self, reason):
        self.set_label(reason or "")


def run_button(label, tip=None):
    """The control that starts a run: square, in the run's own colour."""
    b = Gtk.Button(label=label, tooltip_text=tip, width_request=220, halign=Gtk.Align.CENTER)
    b.add_css_class("run-button")
    b.add_css_class("suggested-action")
    return b


def action(button):
    """The button and its interlock line, as one block: (box, interlock)."""
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, halign=Gtk.Align.CENTER)
    box.add_css_class("action")
    lock = Interlock()
    box.append(button)
    box.append(lock)
    return box, lock


def why_not(conn, transmits=True):
    """Why a run can't start on conn now, in a few words; None when nothing on the connection stops it."""
    if conn is None or not conn.connected:
        return "Not connected"
    if conn.state == "stopping":
        return "Stopping"
    if transmits and not conn.armed:
        return "Bench mode is off"
    if conn.session is not None and conn.session.recording is not None:
        return "Recording"
    if conn.beaconing:
        return "Bench beacon is on"
    word = conn.job_word
    if word:
        return word
    if conn.state not in ("listen", "ack"):
        return {"starting": "Starting", "transmitting": "Transmitting", "idle": "Idle"}.get(conn.state, "Busy")
    return None
