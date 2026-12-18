"""Faults (CAP-18, #32): what only the CAN controller can make, injected into the simulated ECU
(canpico/simulator.py) on the bench. BENCH ONLY, as the simulator is.

Each fault lasts a set time, from a set time into the simulation, and names the device behaviour it
tests. The laptop sends the board one F line when a fault starts, and the board ends it itself, so
its length doesn't depend on USB:

    F silent|noack|zeros|ones|order|missing <ms>
    F bitrate <ms> <the board's profile name>
    F unknown <ms> <id hex> <1|0> <hex of the data>
    F short|late|cut <ms> <length|delay ms|bytes>

Written by people as '<kind> [<value>] [at <time>] for <time>', e.g. 'silent at 5 s for 3 s',
'late 300 ms for 10 s', 'bitrate 250k at 2 s for 2 s', 'unknown 18FF0003 for 5 s'.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from . import create, ecu
from .board import PROFILES

MAX_SECONDS = 600.0          # a fault longer than ten minutes is a mistake
UNKNOWN_DATA = bytes([0x21]) + bytes(7)     # byte 0 isn't a row number, so a device can't lock onto it
ECU_IDS = {(ecu.BROADCAST_ID, True), (ecu.REPLY_ID, True), (ecu.REQUEST_ID, True), (0x32E, False), (0x32E, True)}


class Invalid(ValueError):
    """A fault that can't be made, with a sentence for people."""


@dataclass(frozen=True)
class Kind:
    title: str
    value: str | None        # what the value is, for people; None when it takes none
    does: str                # what the CANPico does
    tests: str               # what it tests on the device
    rows: bool = False       # a fault in the broadcast's rows
    answers: bool = False    # a fault in the answers to read requests


KINDS = {
    "silent": Kind("Silent", None, "No rows and no answers, still acknowledging",
                   "Staleness: values marked stale, then fresh again", rows=True, answers=True),
    "noack": Kind("Acknowledging stops", None, "Nothing sent and nothing acknowledged",
                  "A device that transmits with nothing acknowledging: its retries and error counters",
                  rows=True, answers=True),
    "bitrate": Kind("Wrong bitrate", "bit/s", "The rows at another bitrate", "Bitrate finding and error handling",
                    rows=True),
    "unknown": Kind("Unknown IDs", "ID", "A frame on another ID in each of the gap's four slots",
                    "Unknown IDs ignored, the lock kept", rows=True),
    "short": Kind("Short rows", "bytes", "The rows with fewer bytes", "The decoder's length check", rows=True),
    "zeros": Kind("Rows of 0x00", None, "Every byte after the row number 0x00", "The lowest values", rows=True),
    "ones": Kind("Rows of 0xFF", None, "Every byte after the row number 0xFF", "The highest values", rows=True),
    "order": Kind("Rows out of order", None, "Rows 4, 3, 2, 1", "Rows read by their number, not their place",
                  rows=True),
    "late": Kind("Late answers", "ms", "Answers after a delay", "The poll's timeout", answers=True),
    "missing": Kind("Missing answers", None, "No answers", "The poll's retries and timeout", answers=True),
    "cut": Kind("Short answers", "bytes cut", "Answers with their last bytes cut", "The poll's length check",
                answers=True),
}
USE = ("<kind> [<value>] [at <time>] for <time>; kinds: silent, noack, bitrate <bit/s>, unknown <ID>, "
       "short <0-7 bytes>, zeros, ones, order, late <time>, missing, cut <1-7 bytes>")


def seconds_text(s):
    return f"{s:g} s" if s >= 1 or s == 0 else f"{s * 1000:g} ms"


def bitrate_text(b):
    return f"{b // 1000000:g} Mbit/s" if b >= 1000000 else f"{b // 1000:g} kbit/s"


def id_text(cid, ext):
    return f"{cid:08X}" if ext else f"{cid:03X}"


@dataclass(frozen=True)
class Fault:
    kind: str
    seconds: float
    at: float = 0.0          # seconds into the simulation; the app's faults start when injected
    value: object = None     # bitrate: bit/s; unknown: (id, extended); short: length; late: ms; cut: bytes

    @property
    def info(self):
        return KINDS[self.kind]

    def check(self, bitrate=500000, broadcast=None):
        """Raise Invalid unless this fault can be made on a simulation at bitrate whose broadcast
        is (id, extended)."""
        if self.kind not in KINDS:
            raise Invalid(f"No fault {self.kind}: {', '.join(KINDS)}")
        if not 0 < self.seconds <= MAX_SECONDS:
            raise Invalid(f"A fault lasts more than 0 s and at most {MAX_SECONDS:g} s")
        if self.at < 0:
            raise Invalid("A fault can't start before the simulation")
        v, k = self.value, self.kind
        if KINDS[k].value is None:
            if v is not None:
                raise Invalid(f"{KINDS[k].title} takes no value")
        elif v is None:
            raise Invalid(f"{KINDS[k].title} needs a value ({KINDS[k].value})")
        if k == "bitrate":
            if v not in PROFILES:
                raise Invalid("A bitrate the CANPico has: " + ", ".join(bitrate_text(b) for b in PROFILES))
            if v == bitrate:
                raise Invalid(f"{bitrate_text(v)} is the simulation's own bitrate")
        elif k == "unknown":
            cid, ext = v
            if (cid, ext) in ECU_IDS:
                raise Invalid(f"{id_text(cid, ext)} is one of the ECU's IDs")
            if broadcast is not None and (cid, ext) == tuple(broadcast):
                raise Invalid(f"{id_text(cid, ext)} is the broadcast's own ID")
        elif k == "short" and not 0 <= v <= 7:
            raise Invalid("Short rows have 0 to 7 bytes")
        elif k == "late" and not 1 <= v <= 2000:
            raise Invalid("Late answers come 1 to 2000 ms late")
        elif k == "cut" and not 1 <= v <= 7:
            raise Invalid("Short answers lose 1 to 7 bytes")
        return self

    def line(self):
        """The board's F line."""
        ms = max(1, round(self.seconds * 1000))
        k, v = self.kind, self.value
        if k == "bitrate":
            return b"F bitrate %d %s\n" % (ms, PROFILES[v].encode())
        if k == "unknown":
            return b"F unknown %d %x %d %s\n" % (ms, v[0], 1 if v[1] else 0, UNKNOWN_DATA.hex().encode())
        if KINDS[k].value is not None:
            return b"F %s %d %d\n" % (k.encode(), ms, v)
        return b"F %s %d\n" % (k.encode(), ms)

    def value_text(self):
        k, v = self.kind, self.value
        if v is None:
            return ""
        if k == "bitrate":
            return bitrate_text(v)
        if k == "unknown":
            return id_text(*v)
        if k == "late":
            return f"{v} ms"
        return f"{v} byte" + ("" if v == 1 else "s")

    def describe(self, when=True):
        """e.g. 'Late answers, 300 ms, for 10 s at 5 s'."""
        v = self.value_text()
        text = KINDS[self.kind].title + (f", {v}," if v else "") + f" for {seconds_text(self.seconds)}"
        return text + (f" at {seconds_text(self.at)}" if when and self.at else "")


def parse_time(words, what):
    """A time from the start of words: '5 s', '5s', '500 ms', '500ms'. Returns (seconds, rest)."""
    if not words:
        raise Invalid(f"{what}: a time is missing")
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(s|ms)?", words[0])
    if not m:
        raise Invalid(f"{what}: not a time: {words[0]}")
    unit, rest = m.group(2), words[1:]
    if unit is None:
        if not rest or rest[0] not in ("s", "ms"):
            raise Invalid(f"{what}: a time needs s or ms: {words[0]}")
        unit, rest = rest[0], rest[1:]
    return float(m.group(1)) / (1000 if unit == "ms" else 1), rest


def parse_bitrate(word):
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([kKmM]?)", word)
    if not m:
        raise Invalid(f"Not a bitrate: {word}")
    return round(float(m.group(1)) * {"": 1, "k": 1000, "m": 1000000}[m.group(2).lower()])


def parse_value(kind, words):
    """The value kind takes, from the start of words: (value, rest)."""
    if not words or words[0] in ("at", "for"):
        raise Invalid(f"{KINDS[kind].title} needs a value ({KINDS[kind].value})")
    w, rest = words[0], words[1:]
    if kind == "bitrate":
        return parse_bitrate(w), rest
    if kind == "unknown":
        try:
            return create.parse_id(w), rest
        except create.Invalid as e:
            raise Invalid(str(e)) from None
    if kind == "late":
        s, rest = parse_time(words, "Late answers")
        return round(s * 1000), rest
    if not w.isdigit():
        raise Invalid(f"{KINDS[kind].title}: not a number of bytes: {w}")
    return int(w), rest[1:] if rest[:1] in (["byte"], ["bytes"]) else rest


def parse(text, bitrate=500000, broadcast=None):
    """A fault as people write it (USE), checked."""
    words = text.split()
    if not words:
        raise Invalid("A fault: " + USE)
    kind = words[0].lower()
    if kind not in KINDS:
        raise Invalid(f"No fault {words[0]}: {', '.join(KINDS)}")
    value, rest = (None, words[1:]) if KINDS[kind].value is None else parse_value(kind, words[1:])
    at, seconds = 0.0, None
    while rest:
        w = rest.pop(0)
        if w == "at":
            at, rest = parse_time(rest, "at")
        elif w == "for":
            seconds, rest = parse_time(rest, "for")
        else:
            raise Invalid(f"Not understood: {w}. A fault: " + USE)
    if seconds is None:
        raise Invalid(f"How long? {kind} ... for <time>")
    return Fault(kind, seconds, at, value).check(bitrate, broadcast)


def overlapping(faults):
    """The first pair of faults (sorted by start) that would be under way at once, or None: the
    board makes one at a time."""
    s = sorted(faults, key=lambda f: f.at)
    for a, b in zip(s, s[1:]):
        if b.at < a.at + a.seconds:
            return a, b
    return None
