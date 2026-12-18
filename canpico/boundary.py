"""The device's transmit boundary (CAP-20, #34): what a CAN node may send in each of its modes, and
what the CANPico heard from it on the bench. The hardware counterpart of caterham-can-node's
tests/test_can_transmit_boundary.py.

    Mode         The device may send
    LISTEN       nothing (not even acknowledgements)
    LISTEN ACK   nothing but acknowledgements, which aren't frames
    POLL         read requests on 0x0CBE1101, in Easimap's form

The CANPico sorts every frame it hears from another node, other than the ECU's own (which stop it
at once: the car guard): a frame of a read request in Easimap's form on 0x0CBE1101, by the rule
the composer uses (ecu.RequestRule), or another. The first few of each are kept, with their time,
to be marked. The simulator does it on the board, as do the replayer and the flood when they guard;
for listening, Listener does it with the recorder's frames.
"""
from __future__ import annotations

from dataclasses import dataclass

from . import ecu

MODES = ("LISTEN", "LISTEN ACK", "POLL")
MARK_OTHERS = 8            # other frames kept, to be marked
MARK_REQUESTS = 4          # read-request frames kept (outside the boundary in LISTEN and LISTEN ACK)

# Runs on the CANPico, inside the simulator, the replayer and the flood. heard(id, extended, data)
# sorts one frame from another node; htext() gives 'H <read-request frames> <others>' when they've
# changed since it last did, and the frames kept since, as 'X r|o <ms since the start> <id hex>
# <1|0> <hex or ->': each program writes it with its status line, in the same call. heard() only
# keeps a frame; htext() formats it, so the formatting falls in the broadcast's gap. Measured on the
# CANPico (bench, 2026-12-17): heard() about 0.1 ms for a frame on another ID and 0.37 ms for a
# frame of a read request; formatting a kept frame about 2 ms. No braces: the
# programs go through str.format.
HEARD = r"""
import ubinascii
rq = ot = mr = mo = 0
hq = [0, 0]
hx = []
hl = None
h0 = utime.ticks_ms()

def heard(n, e, d):
    global rq, ot, mr, mo
    if e and n == 0x0CBE1101:
        k = d[0] >> 4 if d else 9
        ok = False
        if k == 2 and hq[0] > 0 and d[0] & 15 == hq[1]:
            hq[0] -= 7
            hq[1] = (hq[1] + 1) & 15
            ok = True
        else:
            hq[0] = 0
            if k == 0:
                ok = d[0] & 15 == 7 and len(d) == 8 and d[1] == 1 and not (d[2] or d[3] or d[4] or d[5])
            elif k == 1 and len(d) == 8 and d[2] == 1 and not (d[3] or d[4] or d[5] or d[6]):
                m = (d[0] & 15) << 8 | d[1]
                if m >= 7:
                    hq[0] = m - 6
                    hq[1] = 1
                    ok = True
        if ok:
            rq += 1
            if mr < 4:
                mr += 1
                hx.append(('r', utime.ticks_diff(utime.ticks_ms(), h0), n, 1, bytes(d)))
            return
    ot += 1
    if mo < 8:
        mo += 1
        hx.append(('o', utime.ticks_diff(utime.ticks_ms(), h0), n, 1 if e else 0, bytes(d)))

def htext():
    global hl
    s = ''
    if hl != (rq, ot):
        hl = (rq, ot)
        s = 'H %d %d\n' % hl
    while hx:
        x = hx.pop(0)
        s += 'X %s %d %x %d %s\n' % (x[0], x[1], x[2], x[3], ubinascii.hexlify(x[4]).decode() or '-')
    return s
"""
assert "{" not in HEARD and "}" not in HEARD
assert f"if mr < {MARK_REQUESTS}:" in HEARD and f"if mo < {MARK_OTHERS}:" in HEARD


class Invalid(ValueError):
    """Not a mode: the message says which there are."""


def mode(text):
    """One of MODES from how people write it ('listen ack', 'LISTEN+ACK', 'poll')."""
    m = " ".join(text.replace("+", " ").split()).upper()
    if m not in MODES:
        raise Invalid("LISTEN, LISTEN ACK or POLL")
    return m


@dataclass(frozen=True)
class Heard:
    """A frame heard from another node and kept: t, seconds from the start of what heard it."""
    t: float
    cid: int
    ext: bool
    data: bytes
    request: bool          # a frame of a read request in Easimap's form

    def id_text(self):
        return f"{self.cid:08X}" if self.ext else f"{self.cid:03X}"

    def text(self):
        hexes = " ".join(f"{b:02X}" for b in self.data)
        return f"{self.id_text()} [{len(self.data)}]{' ' + hexes if hexes else ''} at {self.t:.2f} s"

    def to_dict(self):
        return {"t": round(self.t, 3), "id": self.id_text(), "data": self.data.hex(), "read_request": self.request}


def parse_line(line, state):
    """Take an H or an X line from the board into state: 'requests' and 'others' (counts), 'marked'
    (Heard). True if it was one."""
    p = line.split()
    if len(p) == 3 and p[0] == "H" and p[1].isdigit() and p[2].isdigit():
        state["requests"], state["others"] = int(p[1]), int(p[2])
        return True
    if len(p) == 6 and p[0] == "X" and p[1] in ("r", "o"):
        try:
            data = b"" if p[5] == "-" else bytes.fromhex(p[5])
            h = Heard(int(p[2]) / 1000, int(p[3], 16), p[4] == "1", data, p[1] == "r")
        except ValueError:
            return False
        state.setdefault("marked", []).append(h)
        return True
    return False


class Listener:
    """The board's sorting, on the laptop, for the frames a recorder hears: frame() for each."""

    def __init__(self, t0=0.0):
        self.t0, self.rule = t0, ecu.RequestRule()
        self.requests = self.others = 0
        self.marked = []
        self._kept = {True: 0, False: 0}

    def frame(self, t, cid, ext, data):
        if ecu.is_ecu_traffic(cid, ext):
            return
        data = bytes(data)
        request = bool(ext and cid == ecu.REQUEST_ID and self.rule.allows(cid, ext, data))
        if request:
            self.requests += 1
        else:
            self.others += 1
        if self._kept[request] < (MARK_REQUESTS if request else MARK_OTHERS):
            self._kept[request] += 1
            self.marked.append(Heard(max(0.0, t - self.t0), cid, ext, data, request))


def allowed(mode_):
    """What a device in mode_ may send, for people."""
    return {"LISTEN": "nothing", "LISTEN ACK": "nothing but acknowledgements",
            "POLL": "read requests on 0CBE1101"}[mode_]


def outside(mode_, requests, others, marked):
    """(frames outside mode_'s boundary, the marked ones among them)."""
    if mode_ == "POLL":
        return others, [h for h in marked if not h.request]
    return requests + others, list(marked)


def checks(mode_):
    """The counts that must be 0 in mode_: (count, op, value)."""
    return [("others", "=", 0)] + ([] if mode_ == "POLL" else [("requests", "=", 0)])
