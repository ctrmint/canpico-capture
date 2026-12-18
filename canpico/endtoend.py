"""End to end over Wi-Fi (CAP-20, #38): a count on CAN against the node's stream, on one clock.

- **On CAN:** the simulated ECU counts row 1's engine speed on the board, 1, 2, 3, ..., one step
  for each row 1 it sends, and notes when it sent each (canpico/simulator.py, count=True).
- **The board's clock on the laptop's:** each status write starts with the board's µs (Q). Its
  arrival minus that time, at its least within WINDOW s, is the offset; the µs wrap at 2**30.
- **The stream:** caterham-can-node's C7NS (docs/stream-protocol.md in the node's repository), on
  UDP port 5010 by multicast to 239.10.10.10 or by unicast, read with the node's own c7ns.py from
  its clone (canpico/nodetools.py). Only VALUES, STATUS and FRAMES are read; nothing is sent to the
  node, and no secret is used: those carry only a CRC.
- **The result:** for each count, the delay from its CAN frame to the first VALUES that shows it,
  and the node's own age of the value there; counts never shown (lost), and VALUES showing an
  older count after a newer one; the datagrams' sequence numbers not received, and duplicates.

BENCH ONLY: the simulator transmits rows numbered 1 to 4, so the node locks onto them and streams
their values to every receiver, a display included. Nothing here prints or needs GTK.
"""
from __future__ import annotations

import socket
import statistics
import struct
import threading
import time
from collections import Counter
from dataclasses import dataclass, field

from . import ecu, nodetools, simulator
from .stopping import Stop

PORT = 5010
GROUP = "239.10.10.10"
WRAP = 1 << 30            # utime.ticks_us() wraps here
WINDOW = 10.0             # seconds of Q lines either side, for the offset at each
WAIT = 3.0                # seconds to hear the node's STATUS before simulating
TAIL = 0.5                # seconds of stream kept after the simulation ends
RPM = 1                   # the engine speed's channel
VALUES, STATUS, FRAMES = 1, 2, 3
MODES = {0: "LISTEN", 1: "POLL", 2: "LISTEN ACK"}
LOCKED, JOINED, UNICAST = 1 << 1, 1 << 10, 1 << 11
NO_STREAM = ("No stream from a node heard on UDP port {port} within {wait:g} s. Is this computer on the node's "
             "network, and does the node send to it: by multicast, or with this computer as one of its targets?")

Unavailable = nodetools.Unavailable


class NoStream(Unavailable):
    """No STATUS from a node within the wait: the CANPico was never started."""


# The board's clock.

def board_times(clock):
    """clock: (µs mod 2**30, arrival) for each Q line, in order. The laptop's time of each Q's
    board time: the µs unwrapped, plus the offset (arrival - board time) at its least within
    WINDOW s, so USB's and the laptop's delays drop out."""
    us, base, last = [], 0, None
    for q, _ in clock:
        if last is not None and q < last - WRAP // 2:
            base += WRAP
        last = q
        us.append(base + q)
    offs = [a - u / 1e6 for (_, a), u in zip(clock, us)]
    out, lo = [], 0
    for i, (_, a) in enumerate(clock):
        while clock[lo][1] < a - WINDOW:
            lo += 1
        hi = i
        while hi + 1 < len(clock) and clock[hi + 1][1] <= a + WINDOW:
            hi += 1
        out.append(us[i] / 1e6 + min(offs[lo:hi + 1]))
    return out


def count_times(state):
    """[(count, the laptop's time of its CAN frame)] from the simulator's state, in the order sent."""
    clock = [(q, a) for q, a in state.get("clock", []) if a is not None]
    if len(clock) != len(state.get("clock", [])):
        raise ValueError("Q lines without their arrival times")
    at = board_times(clock)
    out = []
    for k, t_us, qi in state.get("counted", []):
        d = (t_us - clock[qi][0] + WRAP // 2) % WRAP - WRAP // 2
        out.append((k, at[qi] + d / 1e6))
    return out


# The stream.

class Receiver:
    """The node's datagrams on UDP port, by multicast to group (joined on interface, an address of
    this computer) or by unicast: (arrival, c7ns.parse's dict) for VALUES, STATUS and FRAMES, in a
    thread of its own. Datagrams that aren't C7NS are counted by their reason."""

    def __init__(self, port=PORT, group=GROUP, interface="0.0.0.0", c7ns=None):
        self.c7ns = c7ns or nodetools.load("c7ns")
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            s.bind(("", port))
            if group:
                s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                             struct.pack("4s4s", socket.inet_aton(group), socket.inet_aton(interface)))
        except OSError as e:
            s.close()
            raise Unavailable(f"Can't receive the node's stream on UDP port {port}: {e.strerror or e}") from None
        s.settimeout(0.1)
        self.sock = s
        self.got = []
        self.bad = Counter()
        self.last_rpm = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="c7ns-receiver", daemon=True)

    def start(self):
        self._thread.start()
        return self

    def _run(self):
        while not self._stop.is_set():
            try:
                data = self.sock.recv(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            t = time.monotonic()
            try:
                d = self.c7ns.parse(data)
            except self.c7ns.ProtocolError as e:
                self.bad[e.kind] += 1
                continue
            if d["type"] not in (VALUES, STATUS, FRAMES):
                continue                     # a COMMAND or REPLY between other devices
            with self._lock:
                self.got.append((t, d))
                if d["type"] == VALUES:
                    rpm = next((e for e in d["entries"] if e["channel"] == RPM), None)
                    if rpm is not None and rpm["flags"] & 1:
                        self.last_rpm = rpm["value"]

    def received(self):
        with self._lock:
            return list(self.got)

    def status(self):
        """The node's last STATUS, or None."""
        with self._lock:
            return next((d for _, d in reversed(self.got) if d["type"] == STATUS), None)

    def close(self):
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(2)
        self.sock.close()


def node_text(st):
    """The node as its STATUS says: firmware, mode, whether locked, how it sends."""
    if st is None:
        return "no STATUS heard"
    f = st["flags"]
    return (f"{st['firmware'] or '?'}, {MODES.get(st['mode'], st['mode'])}, broadcast "
            f"{'locked' if f & LOCKED else 'not locked'}, by {'unicast' if f & UNICAST else 'multicast'} on a "
            f"{'joined' if f & JOINED else 'hosted'} network")


# The result.

def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))]


def spread(xs):
    """Earliest, 5th percentile, median, 95th percentile and latest, or None."""
    if not xs:
        return None
    return {"min": min(xs), "p5": pct(xs, 0.05), "median": statistics.median(xs), "p95": pct(xs, 0.95), "max": max(xs)}


@dataclass
class Outcome:
    counted: int                    # counts sent on CAN, with their times
    before: int                     # of those, sent before the first the stream showed (the node locking on)
    seen: int                       # counts the stream showed, from the first it showed
    lost: list                      # counts sent after the first shown that it never showed
    backwards: int                  # VALUES showing an older count after a newer one
    not_counted: int                # VALUES with a valid engine speed that wasn't counted
    delays_ms: list                 # each count shown: CAN frame to its first VALUES, ms
    ages_ms: list                   # the node's age of the value in that VALUES, ms
    values: int                     # VALUES received from the node's session
    statuses: int
    frames: int
    missing_seq: int                # sequence numbers not received (a REPLY to another device leaves one too)
    duplicates: int                 # datagrams received twice
    sessions: int                   # the node's sessions seen (more than one: it restarted)
    bad: dict = field(default_factory=dict)          # datagrams that weren't C7NS, by reason
    node: dict | None = None        # the node's last STATUS

    @property
    def whole(self):
        return self.seen > 0 and not self.lost and not self.backwards and not self.duplicates

    def delay(self):
        return spread(self.delays_ms)

    def age(self):
        return spread(self.ages_ms)

    def to_dict(self):
        def r(d):
            return {k: round(v, 3) for k, v in d.items()} if d else None
        n = self.node
        return {"counted": self.counted, "before_first_shown": self.before, "seen": self.seen,
                "lost": len(self.lost), "first_lost": self.lost[:20], "older_after_newer": self.backwards,
                "not_counted": self.not_counted, "delay_ms": r(self.delay()), "node_age_ms": r(self.age()),
                "datagrams": {"values": self.values, "status": self.statuses, "frames": self.frames,
                              "sequence_not_received": self.missing_seq, "twice": self.duplicates,
                              "sessions": self.sessions, "not_c7ns": dict(self.bad)},
                "node": None if n is None else {"firmware": n["firmware"], "mode": MODES.get(n["mode"], n["mode"]),
                                                "flags": n["flags"], "broadcast_id": n["broadcast_id"]}}


def analyse(counted, got, bad=None):
    """counted: [(count, laptop time of its CAN frame)] in the order sent; got: [(arrival, parsed)]
    from the Receiver, in the order received."""
    index = {}
    for i, (k, _) in enumerate(counted):
        index[k] = i                        # a count is unique for 65,535 of them (87 minutes)
    first, backwards, not_counted, top = {}, 0, 0, -1
    seqs, statuses, frames, values = Counter(), 0, 0, 0
    sessions = []
    for t, d in got:
        seqs[(d["session"], d["sequence"])] += 1
        if d["session"] not in sessions:
            sessions.append(d["session"])
        if seqs[(d["session"], d["sequence"])] > 1:
            continue
        if d["type"] == STATUS:
            statuses += 1
            continue
        if d["type"] == FRAMES:
            frames += 1
            continue
        values += 1
        e = next((e for e in d["entries"] if e["channel"] == RPM), None)
        if e is None or not e["flags"] & 1:
            continue
        k = round(e["value"])
        if e["value"] != k or k not in index:
            not_counted += 1
            continue
        i = index[k]
        if i < top:
            backwards += 1
        elif i not in first:
            first[i] = (t, e["age"] * 10)
        top = max(top, i)
    start = min(first) if first else len(counted)
    lost = [counted[i][0] for i in range(start, len(counted)) if i not in first]
    missing = 0
    for s in sessions:
        got_s = [q for (ss, q) in seqs if ss == s]
        missing += max(got_s) - min(got_s) + 1 - len(got_s)
    node = next((d for _, d in reversed(got) if d["type"] == STATUS), None)
    return Outcome(len(counted), start, len(first), lost, backwards, not_counted,
                   [(first[i][0] - counted[i][1]) * 1000 for i in sorted(first)],
                   [first[i][1] for i in sorted(first)], values, statuses, frames, missing,
                   sum(n - 1 for n in seqs.values()), len(sessions), dict(bad or {}), node)


# A run.

@dataclass
class Live:
    """Once a second while it runs: the simulator's Progress, and the stream so far."""
    progress: object
    received: int                   # datagrams from the node so far
    last_rpm: float | None          # the engine speed the stream last showed


@dataclass
class Run:
    outcome: Outcome | None
    sim: object                     # simulator.Result
    node_before: dict | None        # the node's STATUS before simulating


def held_scene(profile):
    rows, mem = simulator.scene(profile, simulator.HELD)
    return lambda t: (rows, mem)


def run(port, seconds, *, profile=ecu.PROFILE_420R, bitrate=500000, broadcast_id=None, stream_port=PORT,
        group=GROUP, interface="0.0.0.0", stop=None, on_event=None, wait=WAIT, receiver=None):
    """Listen for the node's stream, then simulate with the count for seconds, then keep listening
    TAIL s. Raises Unavailable without the node's stream reader or with no STATUS within wait s;
    simulator errors (BoardError) as simulate() does. BENCH ONLY: it transmits."""
    stop = Stop() if stop is None else stop
    emit = on_event or (lambda e: None)
    rx = receiver or Receiver(stream_port, group, interface)
    rx.start()
    try:
        end = time.monotonic() + wait
        while rx.status() is None and time.monotonic() < end and not stop.requested:
            time.sleep(0.05)
        before = rx.status()
        if before is None and not stop.requested:
            raise NoStream(NO_STREAM.format(port=stream_port, wait=wait))
        if stop.requested:
            return Run(None, None, before)

        def relay(e):
            if isinstance(e, simulator.Progress):
                emit(Live(e, len(rx.received()), rx.last_rpm))
            else:
                emit(e)
        sim = simulator.Simulation(port, profile, bitrate=bitrate, stop=stop, on_event=relay,
                                   broadcast_id=broadcast_id, count=True)
        res = sim.run(held_scene(profile), seconds=seconds)
        end = time.monotonic() + TAIL
        while time.monotonic() < end:
            time.sleep(0.05)
    finally:
        rx.close()
    return Run(analyse(count_times(res.state), rx.received(), rx.bad), res, before)
