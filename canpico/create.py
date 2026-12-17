"""Made-up frames (CAP-14, #24): frames by ID and bytes, a car's broadcast rows with values in
engineering units, held or ramped over the run, and sequences of frames with their periods.
build() turns them into frames at their times; write() writes them as a recording (pcap, and a
candump log beside it if asked), which ./replay or the app's Replay can send on a bench.

Nothing here transmits. On the ECU's request ID, only read requests can be made (ADR 0003): a
Periodic with anything else there is refused.
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass, field

from . import ecu
from .files import CAN_EFF_FLAG, PCAP_HEADER, Frame, candump_line, pcap_record

ROW_SLOT = 0.010          # the broadcast: one row every 10 ms...
CYCLE = 0.080             # ...rows 1 to 4, then a gap: each row every 80 ms (the 420R, measured;
                          # the 620R's timing is inferred to be the same)
MAX_FRAMES = 2_000_000    # a made-up recording this long is a mistake


class Invalid(ValueError):
    """A description that can't be built. The message is for people."""


def parse_id(text):
    """An ID typed by a person: hex, with or without 0x. Returns (id, extended): 29-bit when it
    needs more than 11 bits or is written with 8 digits."""
    t = text.strip().lower()
    t = t[2:] if t.startswith("0x") else t
    try:
        cid = int(t, 16)
    except ValueError:
        raise Invalid(f"Not an ID: {text.strip() or 'empty'}") from None
    if not 0 <= cid <= 0x1FFFFFFF:
        raise Invalid(f"Not an ID: {text.strip()}")
    return cid, cid > 0x7FF or len(t) == 8


def parse_data(text):
    """Data bytes typed by a person: hex, spaces allowed, 0 to 8 bytes."""
    t = "".join(text.split())
    try:
        data = bytes.fromhex(t)
    except ValueError:
        raise Invalid(f"Not hex bytes: {text.strip()}") from None
    if len(data) > 8:
        raise Invalid("At most 8 bytes")
    return data


@dataclass
class Periodic:
    """Frames on one ID: datas in turn, one every period seconds from start; with period 0, each
    data once, from start, 10 ms apart."""
    cid: int
    ext: bool
    datas: list
    period: float = 0.1
    start: float = 0.0

    def check(self):
        if not self.datas:
            raise Invalid("No data")
        if self.period < 0 or (0 < self.period < 0.001):
            raise Invalid("A period of 1 ms at least")
        if any(len(d) > 8 for d in self.datas):
            raise Invalid("At most 8 bytes")
        if self.ext and self.cid == ecu.REQUEST_ID:
            rule = ecu.RequestRule()
            if not all(rule.allows(self.cid, True, d) for d in self.datas):
                raise Invalid(f"Only read requests on 0x{ecu.REQUEST_ID:08X}")

    def times(self, seconds):
        if self.period == 0:
            return [(self.start + i * ROW_SLOT, d) for i, d in enumerate(self.datas)
                    if self.start + i * ROW_SLOT < seconds]
        n = max(0, math.ceil((seconds - self.start) / self.period - 1e-9))
        return [(self.start + i * self.period, self.datas[i % len(self.datas)]) for i in range(n)]


@dataclass
class Broadcast:
    """A car's broadcast (an ecu.Profile): its rows in 10 ms slots of an 80 ms cycle, from start,
    with values {name: (from, to)} held when from == to, else ramped evenly over the run. Values
    not given are 0 in their slots."""
    profile: ecu.Profile
    values: dict = field(default_factory=dict)
    start: float = 0.0

    def check(self):
        for name in self.values:
            if name not in self.profile.by_name:
                raise Invalid(f"The {self.profile.name} has no {name}")

    def value_at(self, name, frac):
        a, b = self.values[name]
        return a + (b - a) * frac

    def times(self, seconds):
        out = []
        span = max(seconds - self.start, 1e-9)
        cycles = max(0, math.ceil((seconds - self.start) / CYCLE - 1e-9))
        for c in range(cycles):
            for i, row in enumerate(sorted(self.profile.rows)):
                t = self.start + c * CYCLE + i * ROW_SLOT
                if t >= seconds:
                    break
                frac = min(1.0, (t - self.start) / span)
                vals = {n: self.value_at(n, frac) for n in self.values if self.profile.by_name[n].row == row}
                out.append((t, self.profile.row(row, vals)))
        return out


def build(items, seconds, t0=0.0):
    """The frames items make over seconds, at t0 + their times, in time order (items in the given
    order where times are equal). Raises Invalid for a description that can't be built."""
    if not 0 < seconds <= 24 * 3600:
        raise Invalid("A length above 0 s")
    out = []
    for n, item in enumerate(items):
        item.check()
        cid, ext = (item.profile.id, item.profile.ext) if isinstance(item, Broadcast) else (item.cid, item.ext)
        for t, data in item.times(seconds):
            out.append((t, n, Frame(t0 + t, cid, ext, False, data)))
            if len(out) > MAX_FRAMES:
                raise Invalid(f"More than {MAX_FRAMES:,} frames")
    out.sort(key=lambda x: (x[0], x[1]))
    return [f for _, _, f in out]


def write(frames, pcap_path, log=False):
    """Write frames as a pcap (LINKTYPE_CAN_SOCKETCAN), and with log=True a candump -L log beside
    it. Returns the log's path or None."""
    log_path = os.path.splitext(pcap_path)[0] + ".log" if log else None
    with open(pcap_path, "wb") as pcap:
        pcap.write(PCAP_HEADER)
        for f in frames:
            word = (CAN_EFF_FLAG | f.id) if f.ext else f.id
            pcap.write(pcap_record(f.t, word, len(f.data), f.data))
    if log_path:
        with open(log_path, "w") as lf:
            for f in frames:
                lf.write(candump_line(f.t, f.id, f.ext, False, len(f.data), f.data))
    return log_path
