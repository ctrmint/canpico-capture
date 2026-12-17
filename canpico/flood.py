"""The flood: a program on the CANPico that makes frames itself and keeps its transmit queue fed,
at a set rate, in bursts, or as fast as the bus takes them; and the laptop side, which starts it,
steps a ramp of rates, and measures the rate reached from the board's own count of frames sent
and their transmit times (CAP-17, #30; ADR 0003, decision 4). BENCH ONLY: it transmits.

Flood.run() runs one flood or a ramp, and reports through events: Started, Progress once a
second, and StepEnded after each of a ramp's steps. It returns a Result.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import serial

from . import boundary, ecu
from .board import KEEPALIVE, PROFILES, QUIET_MS, Board
from .monitor import frame_bits
from .safety import ECU_SEEN
from .stopping import Stop

WARNING = "*** BENCH ONLY: the flood TRANSMITS as fast as it's set to. Never connect the CANPico to a car for this. ***"
QUEUE = 32                 # the CANPico's FIFO transmit queue, in frames (probed on the board, 2026-12-17)
BATCH = 16                 # frames the board makes at a time
MAX_RATE = 20000           # frames a second, set at most: more than the bus takes at 1 Mbit/s
MAX_EVERY = 60000          # ms between bursts, at most
NO_ACK = 6.0               # seconds with frames waiting and none sent: nothing acknowledges
PICKS = {"one": 0, "range": 1, "random": 2}
FILLS = {"fixed": 0, "counter": 1, "random": 2}

# Runs on the CANPico. Lines in: R <frames a second> (a new rate; 0 for as fast as the bus takes
# them), K (keep-alive), END. Lines out: READY <room in the transmit queue>, then
# S <ms> <made> <queued> <sent> <skipped> <last µs> <rate> <controller status> every 0.5 s and at
# each new rate, and OFFLINE end|quiet|ecu|refused.
#   'sent' counts transmit events (frames that went out and were acknowledged); 'last µs' is the
#   controller's transmit time of the latest (its clock at the start, before any), so the laptop
#   measures the rate on the wire.
#   'skipped' counts frames due with no room in the queue: the bus took fewer than asked.
# Frames are made BATCH at a time as 19-byte records for CANFrame.from_bytes (the replayer's
# layout), their ID and data patched in place by MicroPython's viper code, a few µs a frame
# (Python's own took up to 250 µs): one ID's frames are made once; a counter is its last bytes,
# up to 4, from 1 and round again after 2**30 (or its width); random IDs and bytes come from one
# uos.urandom a batch. On the ECU's request ID,
# 0x0CBE1101 (29-bit), nothing is ever sent: a range or random IDs skip it, and a flood on it alone
# is refused.
# With guard, it reads what it receives and goes offline at once on the ECU's frames, as the
# replayer does, and sorts everything else it hears (canpico/boundary.py, #34: H and X lines with
# the status). Status goes out through stdout.buffer: about 0.7 ms a line rather than 7.
CODE = r"""
from rp2 import CAN, CANFrame
import sys, utime, uselect, uos, micropython
""" + boundary.HEARD + r"""
c = CAN(profile=CAN.{profile}, mode=CAN.NORMAL)
wb = sys.stdout.buffer.write
rd = sys.stdin.readline
pl = uselect.poll()
pl.register(sys.stdin, uselect.POLLIN)
REQ = 0x0CBE1101
EXT = {ext}
LO = {lo}
HI = {hi}
PICK = {pick}
DLC = {dlc}
LEAD = {lead}
FILL = {fill}
BURST = {burst}
EVERY = {every}
N = {n}
rate = {rate}
guard = {guard}
why = 'end'
if EXT and LO == REQ and HI == REQ:
    why = 'refused'
X = 1 if EXT else 0
L = len(LEAD)
W = DLC - L
NB = W if W < 4 else 4
MASK = (1 << (8 * W if W < 4 else 30)) - 1
ub = uos.urandom
buf = bytearray(19 * N)
w0 = (0x20000000 | LO) if EXT else LO << 18
for k in range(N):
    o = 19 * k
    buf[o + 1] = DLC
    buf[o + 7] = w0 >> 24
    buf[o + 8] = w0 >> 16 & 255
    buf[o + 9] = w0 >> 8 & 255
    buf[o + 10] = w0 & 255
    for j in range(L):
        buf[o + 11 + j] = LEAD[j]
nid = LO
cnt = 0


@micropython.viper
def ids_turn(b: ptr8, end: int, x: int, lo: int, hi: int, ext: int, req: int) -> int:
    o = 7
    while o < end:
        i = x
        x = lo if x >= hi else x + 1
        if ext and i == req:
            i = x
            x = lo if x >= hi else x + 1
        w = (0x20000000 | i) if ext else i << 18
        b[o] = w >> 24
        b[o + 1] = (w >> 16) & 255
        b[o + 2] = (w >> 8) & 255
        b[o + 3] = w & 255
        o += 19
    return x


@micropython.viper
def ids_random(b: ptr8, end: int, r: ptr8, lo: int, hi: int, ext: int, req: int):
    o = 7
    j = 0
    span = hi - lo + 1
    while o < end:
        i = lo + (r[j] | (r[j + 1] << 8) | (r[j + 2] << 16) | ((r[j + 3] & 31) << 24)) % span
        if ext and i == req:
            i = i + 1 if i < hi else lo
        w = (0x20000000 | i) if ext else i << 18
        b[o] = w >> 24
        b[o + 1] = (w >> 16) & 255
        b[o + 2] = (w >> 8) & 255
        b[o + 3] = w & 255
        o += 19
        j += 4


@micropython.viper
def counter(b: ptr8, o: int, end: int, v: int, m: int, nb: int) -> int:
    while o < end:
        v = (v + 1) & m
        x = v
        j = o + nb - 1
        while j >= o:
            b[j] = x & 255
            x = x >> 8
            j -= 1
        o += 19
    return v


@micropython.viper
def copy_in(b: ptr8, o: int, end: int, r: ptr8, w: int):
    j = 0
    while o < end:
        k = 0
        while k < w:
            b[o + k] = r[j]
            j += 1
            k += 1
        o += 19


def make(n):
    global nid, cnt
    end = 19 * n
    if PICK == 1:
        nid = ids_turn(buf, end, nid, LO, HI, X, REQ)
    elif PICK == 2:
        ids_random(buf, end, ub(4 * n), LO, HI, X, REQ)
    if FILL == 1:
        cnt = counter(buf, 11 + DLC - NB, end, cnt, MASK, NB)
    elif FILL == 2:
        copy_in(buf, 11 + L, end, ub(W * n), W)
    return CANFrame.from_bytes(bytes(buf[:end]))


fixed = make(N) if PICK == 0 and FILL == 0 else None
made = queued = sent = skipped = 0
lt = c.get_time()


def tx():
    global sent, lt
    b = c.recv_tx_events(as_bytes=True)
    if b:
        sent += len(b) // 9
        lt = b[-4] << 24 | b[-3] << 16 | b[-2] << 8 | b[-1]


def status(now):
    wb(('S %d %d %d %d %d %d %d %s\n' % (now, made, queued, sent, skipped, lt, rate, c) + htext()).encode())


now = t0 = st = last = nb = utime.ticks_ms()
due = 0
wb(('READY %d\n' % c.get_send_space(fifo=True)).encode())
try:
    status(now)
    while why == 'end':
        if guard:
            for k in range(4):
                b = c.recv(as_bytes=True)
                i = 0
                while i + 19 <= len(b):
                    if b[i] & 0x7F == 1:
                        wd = b[i + 7] << 24 | b[i + 8] << 16 | b[i + 9] << 8 | b[i + 10]
                        if wd >> 29 & 1:
                            x = wd & 0x1FFFFFFF
                            if x == 0x0CBB0001 or x == 0x0CBE0111 or x == 0x32E:
                                why = 'ecu'
                            else:
                                heard(x, True, b[i + 11:i + 11 + min(b[i + 5], 8)])
                        elif wd >> 18 & 0x7FF == 0x32E:
                            why = 'ecu'
                        else:
                            heard(wd >> 18 & 0x7FF, False, b[i + 11:i + 11 + min(b[i + 5], 8)])
                    i += 19
                if len(b) < 247:
                    break
            if why == 'ecu':
                break
        now = utime.ticks_ms()
        room = c.get_send_space(fifo=True)
        if BURST:
            n = 0
            if utime.ticks_diff(now, nb) >= 0:
                nb = utime.ticks_add(nb, EVERY)
                if utime.ticks_diff(now, nb) >= 0:
                    nb = utime.ticks_add(now, EVERY)
                n = BURST
        elif rate:
            n = utime.ticks_diff(now, t0) * rate // 1000 - due
        else:
            n = room
        if n > 0:
            if not BURST and rate:
                due += n
            made += n
            if n > room:
                skipped += n - room
                n = room
            while n > 0:
                k = n if n < N else N
                c.send_frames(fixed[:k] if fixed else make(k), fifo=True)
                queued += k
                n -= k
        tx()
        if pl.poll(0):
            line = rd()
            last = now
            if line[:1] == 'R':
                rate = int(line[2:])
                t0 = now
                due = 0
                status(now)
            elif not line or line[:3] == 'END':
                break
        if utime.ticks_diff(now, last) >= {quiet_ms}:
            why = 'quiet'
            break
        if utime.ticks_diff(now, st) >= 500:
            st = now
            status(now)
    utime.sleep_ms(20)
    tx()
    status(utime.ticks_ms())
finally:
    c = CAN(mode=CAN.OFFLINE)
    wb(('OFFLINE %s\n' % why).encode())
"""


class Invalid(ValueError):
    """Settings that can't make a flood: the message says why."""


@dataclass
class Plan:
    """What to send: the IDs, the data and the pace."""
    lo: int                    # the ID, or the range's first
    hi: int | None = None      # the range's last; None for one ID
    ext: bool = True
    pick: str = "one"          # one ID, a range in turn, or random IDs in the range
    lead: bytes = b""          # fixed leading data bytes
    dlc: int = 8
    fill: str = "fixed"        # after the lead: zeros (fixed), a counter, or random bytes
    rate: int = 0              # frames a second; 0: as fast as the bus takes them
    burst: int = 0             # frames back to back every `every` ms; 0: no bursts
    every: int = 0

    @property
    def last(self):
        return self.lo if self.hi is None else self.hi

    def check(self):
        top = 0x1FFFFFFF if self.ext else 0x7FF
        if self.pick not in PICKS:
            raise Invalid(f"IDs: {', '.join(PICKS)}")
        if self.fill not in FILLS:
            raise Invalid(f"Data: {', '.join(FILLS)}")
        if not 0 <= self.lo <= top or not 0 <= self.last <= top:
            raise Invalid(f"An ID of {'29' if self.ext else '11'} bits at most")
        if self.pick == "one" and self.last != self.lo:
            raise Invalid("One ID, not a range")
        if self.pick != "one" and not self.lo < self.last:
            raise Invalid("A range from a lower ID to a higher one")
        if self.ext and self.lo == self.last == ecu.REQUEST_ID:
            raise Invalid(f"No flood on 0x{ecu.REQUEST_ID:08X}: only read requests go there")
        if not 0 <= self.dlc <= 8:
            raise Invalid("0 to 8 bytes")
        if len(self.lead) > self.dlc:
            raise Invalid(f"More leading bytes than the frame's {self.dlc}")
        if self.fill != "fixed" and len(self.lead) == self.dlc:
            raise Invalid(f"No bytes left after the leading ones for the {self.fill} data")
        if not 0 <= self.rate <= MAX_RATE:
            raise Invalid(f"A rate of at most {MAX_RATE:,} frames a second")
        if self.burst:
            if not 1 <= self.burst <= QUEUE:
                raise Invalid(f"Bursts of 1 to {QUEUE} frames: the transmit queue holds {QUEUE}")
            if not 1 <= self.every <= MAX_EVERY:
                raise Invalid(f"Bursts every 1 to {MAX_EVERY:,} ms")
            if self.rate:
                raise Invalid("Bursts or a rate, not both")

    def ids_text(self):
        if self.pick == "one":
            return id_text(self.lo, self.ext)
        word = "in turn" if self.pick == "range" else "at random"
        skip = ", skipping 0CBE1101" if self.ext and self.lo <= ecu.REQUEST_ID <= self.last else ""
        return f"{id_text(self.lo, self.ext)} to {id_text(self.last, self.ext)} {word}{skip}"

    def data_text(self):
        lead = self.lead.hex(" ").upper()
        rest = {"fixed": "", "counter": "a counter", "random": "random bytes"}[self.fill]
        if not lead:
            return f"{self.dlc} bytes" + (f" of {rest}" if rest else " of zeros")
        return f"{self.dlc} bytes: {lead}" + (f", then {rest}" if rest else "")

    def pace_text(self):
        if self.burst:
            return f"bursts of {self.burst} every {self.every} ms"
        return f"{self.rate:,} a second" if self.rate else "as fast as the bus takes them"

    def describe(self):
        return f"{self.ids_text()}, {self.data_text()}, {self.pace_text()}"


def id_text(n, ext):
    return f"{n:08X}" if ext else f"{n:03X}"


def bits(plan):
    """A frame's bits on the bus without stuff bits, the gap after it included."""
    return frame_bits(plan.ext, plan.dlc)


def max_rate(plan, bitrate=500000):
    """Frames a second the bus could take at most, without stuff bits: an upper bound."""
    return bitrate // bits(plan)


def rate_for_load(percent, plan, bitrate=500000):
    """Frames a second for a bus load in percent, without stuff bits."""
    return max(1, round(percent / 100 * bitrate / bits(plan)))


def load_for(rate, plan, bitrate=500000):
    """The bus load in percent at rate frames a second, without stuff bits (so a little low)."""
    return 100.0 * rate * bits(plan) / bitrate


def ramp_rates(start, stop, step):
    """The rates of a ramp: start, start + step, ... up to stop."""
    if not (1 <= start <= MAX_RATE and 1 <= stop <= MAX_RATE and step >= 1 and start <= stop):
        raise Invalid(f"A ramp from 1 to {MAX_RATE:,} frames a second, upwards, in steps of 1 or more")
    rates = list(range(start, stop + 1, step))
    if len(rates) > 100:
        raise Invalid("A ramp of 100 steps at most")
    return rates


def code(plan, profile="BITRATE_500K_75", guard=False):
    """The flood's program for the board."""
    plan.check()
    return CODE.format(profile=profile, ext=plan.ext, lo=plan.lo, hi=plan.last, pick=PICKS[plan.pick],
                       dlc=plan.dlc, lead=repr(bytes(plan.lead)), fill=FILLS[plan.fill], burst=plan.burst,
                       every=plan.every, n=BATCH, rate=plan.rate, guard=guard, quiet_ms=QUIET_MS)


def parse_status(text, state):
    """Keep the board's latest counts from its S lines, every sample in state['samples'] as
    (ms, sent, last µs, rate, skipped), and OFFLINE's reason."""
    for ln in text.splitlines():
        p = ln.split(" ", 8)
        if p[0] == "S" and len(p) >= 8:
            try:
                ms, made, queued, sent, skipped, lt, rate = map(int, p[1:8])
            except ValueError:
                continue
            state.update(ms=ms, made=made, queued=queued, sent=sent, skipped=skipped, last_us=lt, rate=rate,
                         status=p[8] if len(p) > 8 else "")
            state.setdefault("samples", []).append((ms, sent, lt, rate, skipped))
            state["lines"] = state.get("lines", 0) + 1
        elif p[0] == "OFFLINE":
            state["offline"] = p[1] if len(p) > 1 else ""
        else:
            boundary.parse_line(ln, state)


def wire_rate(a, b):
    """Frames a second between two samples (ms, sent, last µs, ...), by the controller's transmit
    times; None when nothing was sent between them."""
    n = b[1] - a[1]
    us = (b[2] - a[2]) & 0xFFFFFFFF
    if n <= 0 or not a[2] or us == 0:
        return None
    return n * 1_000_000 / us


def last_rate(samples):
    """The samples since the last rate was set: from the board's S line for it on."""
    i = len(samples) - 1
    while i > 0 and samples[i - 1][3] == samples[-1][3]:
        i -= 1
    return samples[max(i, 0):]


def reached(samples):
    """The rate on the wire over samples: from the first with a frame sent to the last."""
    sent = [s for s in samples if s[2]]
    if len(sent) < 2:
        return None
    return wire_rate(sent[0], sent[-1])


@dataclass
class Started:
    plan: Plan
    queue: int                 # the transmit queue's room at the start


@dataclass
class Progress:
    """Once a second while flooding."""
    elapsed: float
    rate: int                  # set: frames a second, 0 for as fast as the bus takes them
    reached: float | None      # on the wire over the last second, frames a second
    load: float | None         # the bus load that is, in percent, without stuff bits
    sent: int
    skipped: int
    status: str                # the controller's status (TEC, REC)


@dataclass
class StepEnded:
    """A ramp's step: the rate set and the rate reached."""
    index: int
    rate: int
    reached: float | None
    sent: int
    skipped: int


@dataclass
class Result:
    state: dict                # the board's last counts: made, queued, sent, skipped, status
    elapsed: float
    why: str | None
    failed: bool
    offline: bool
    reached: float | None = None               # frames a second on the wire, at the last rate set
    steps: list = field(default_factory=list)  # a ramp's StepEnded


class Flood:
    """The flood on the CANPico at port as a session. set_rate() changes the rate while it runs,
    from any thread."""

    def __init__(self, port, plan, *, bitrate=500000, stop=None, on_event=None, guard=False, no_ack=None):
        plan.check()
        self.port, self.plan, self.bitrate, self.guard = port, plan, bitrate, guard
        self.no_ack = NO_ACK if no_ack is None else no_ack
        self.stop = Stop() if stop is None else stop
        self.emit = on_event or (lambda event: None)
        self._rate = None

    def set_rate(self, rate):
        """A new rate in frames a second (not for bursts)."""
        rate = int(rate)
        if not 1 <= rate <= MAX_RATE:
            raise Invalid(f"A rate of 1 to {MAX_RATE:,} frames a second")
        self._rate = rate

    def run(self, seconds=None, ramp=None, step_seconds=None):
        """Flood until seconds have passed, stop is requested, or the board stops; or, with ramp
        (a list of rates), each rate for step_seconds in turn. Raises BoardError if the CANPico
        can't be opened or started."""
        plan = self.plan
        if ramp:
            plan = Plan(**{**plan.__dict__, "rate": ramp[0], "burst": 0, "every": 0})
            seconds = len(ramp) * step_seconds
        board = Board(self.port)
        words, rest = board.start(code(plan, PROFILES[self.bitrate], self.guard), "flood")
        queue = int(words[0]) if words and words[0].isdigit() else QUEUE
        state = {"pending": rest}
        self.emit(Started(plan, queue))
        outbox = b""
        why, failed = None, False
        t_start = time.monotonic()
        last_write = shown = t_start
        step, steps = 0, []
        stuck = {"sent": -1, "since": None}

        def feed(data):
            state["pending"] += data
            if b"\n" in state["pending"]:
                done, _, state["pending"] = state["pending"].rpartition(b"\n")
                parse_status(done.decode("utf-8", "replace"), state)

        def end_steps(n):
            """A ramp's first n steps, each from the board's sample at its start (its S line for the
            new rate) to the next step's."""
            samples = state.get("samples", [])
            starts = [i for i, x in enumerate(samples) if i == 0 or x[3] != samples[i - 1][3]]
            for k in range(n):
                if k >= len(starts):
                    e = StepEnded(k, ramp[k], None, 0, 0)
                else:
                    seg = samples[starts[k]:(starts[k + 1] + 1) if k + 1 < len(starts) else None]
                    e = StepEnded(k, ramp[k], reached(seg), seg[-1][1] - seg[0][1], seg[-1][4] - seg[0][4])
                steps.append(e)
                self.emit(e)

        try:
            while not self.stop.requested:
                now = time.monotonic()
                t = now - t_start
                if seconds is not None and t >= seconds:
                    break
                if ramp and t >= (step + 1) * step_seconds and step + 1 < len(ramp):
                    step += 1
                    self._rate = ramp[step]
                if self._rate is not None and not outbox:
                    outbox, self._rate = b"R %d\n" % self._rate, None
                if not outbox and now - last_write >= KEEPALIVE:
                    outbox = b"K\n"
                if outbox:
                    n = board.write_now(outbox)
                    outbox = outbox[n:]
                    if n:
                        last_write = now
                feed(board.read())
                why_off = state.get("offline")
                if why_off is not None:
                    failed = True
                    why = {"ecu": ECU_SEEN[:-1], "refused": f"Stopped: no flood on 0x{ecu.REQUEST_ID:08X}",
                           "quiet": f"Stopped: the CANPico went offline by itself: it heard nothing from the "
                                    f"laptop for {QUIET_MS // 1000} s"}.get(why_off, f"Stopped: the flood stopped "
                                                                               f"({why_off})")
                    break
                sent, waiting = state.get("sent", 0), state.get("queued", 0) - state.get("sent", 0)
                if waiting > 0 and sent == stuck["sent"]:          # frames waiting, and none sent since
                    if stuck["since"] is None:
                        stuck["since"] = now
                    elif now - stuck["since"] >= self.no_ack:
                        why, failed = f"Stopped: nothing on the bus acknowledged a frame for {self.no_ack:g} s", True
                        break
                else:
                    stuck.update(sent=sent, since=None)
                if now - shown >= 1:
                    shown = now
                    samples = state.get("samples", [])
                    recent = [s for s in samples if s[0] >= samples[-1][0] - 1000] if samples else []
                    r = reached(recent)
                    self.emit(Progress(t, state.get("rate", plan.rate), r,
                                       None if r is None else load_for(r, plan, self.bitrate), sent,
                                       state.get("skipped", 0), state.get("status", "")))
            if self.stop.requested:
                why = self.stop.reason
        except (serial.SerialException, OSError) as e:
            why, failed = f"Stopped: lost the CANPico ({e})", True
        finally:
            offline = board.finish(feed, lambda: "offline" in state, out=outbox)
            state.pop("pending", None)
        if ramp:
            end_steps(step + 1)
        samples = state.pop("samples", [])
        return Result(state, time.monotonic() - t_start, why, failed or not offline, offline,
                      reached(last_rate(samples)), steps)


def flood(port, plan, *, seconds=None, ramp=None, step_seconds=None, bitrate=500000, stop=None, on_event=None,
          guard=False, no_ack=None):
    """Flood the bus from the CANPico at port (Flood.run). BENCH ONLY: it transmits."""
    return Flood(port, plan, bitrate=bitrate, stop=stop, on_event=on_event, guard=guard,
                 no_ack=no_ack).run(seconds=seconds, ramp=ramp, step_seconds=step_seconds)
