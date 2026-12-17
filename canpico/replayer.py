"""The replayer: a program on the CANPico that transmits the frames the laptop hands it, and the
laptop side that hands them over at their recorded timing (#7, #10, #11, ADR 0002). BENCH ONLY:
it transmits every frame.

replay() runs a whole replay and reports through events (Progress once a second). It returns a
Result.
"""
from __future__ import annotations

import struct
import time
from dataclasses import dataclass

import serial

from . import boundary, ecu
from .board import KEEPALIVE, PROFILES, QUIET_MS, Board, try_write
from .safety import ECU_SEEN
from .stopping import Stop

# Runs on the CANPico (#10, #11). Lines in:  B <hex of 19-byte CANFrame.from_bytes records>,
# K (keep-alive), END.  Lines out:  READY, S queued sent skipped bad status (every 0.5 s, with
# canpico/boundary.py's H and X lines when there are new ones), OFFLINE end|quiet|ecu.  'sent' counts transmit events: frames that went out and were acknowledged.
# The FIFO queue keeps the recorded order. With no line for QUIET_MS, it goes offline by itself.
# With guard (the app's car guard, #24), it also reads what it receives and goes offline at once
# on any of the ECU's own frames: the broadcast 0x0CBB0001 or the replies 0x0CBE0111 (29-bit),
# or 0x32E (either format), and sorts everything else it hears (canpico/boundary.py, #34). Its
# own frames never come back to it. recv gives at most 13 records
# (247 bytes) a call: up to four calls a pass while they come back full.
CODE = r"""
from rp2 import CAN, CANFrame
import sys, utime, ubinascii, uselect
""" + boundary.HEARD + r"""
c = CAN(profile=CAN.{profile}, mode=CAN.NORMAL)
w = sys.stdout.write
rd = sys.stdin.readline
pl = uselect.poll()
pl.register(sys.stdin, uselect.POLLIN)
queued = sent = skipped = bad = 0
why = 'end'
guard = {guard}
last = st = utime.ticks_ms()
w('READY\n')
try:
    while True:
        if guard:
            for k in range(4):
                b = c.recv(as_bytes=True)
                i = 0
                while i + 19 <= len(b):
                    if b[i] & 0x7F == 1:
                        wd = b[i + 7] << 24 | b[i + 8] << 16 | b[i + 9] << 8 | b[i + 10]
                        if wd >> 29 & 1:
                            n = wd & 0x1FFFFFFF
                            if n == 0x0CBB0001 or n == 0x0CBE0111 or n == 0x32E:
                                why = 'ecu'
                            else:
                                heard(n, True, b[i + 11:i + 11 + min(b[i + 5], 8)])
                        elif wd >> 18 & 0x7FF == 0x32E:
                            why = 'ecu'
                        else:
                            heard(wd >> 18 & 0x7FF, False, b[i + 11:i + 11 + min(b[i + 5], 8)])
                    i += 19
                if len(b) < 247:
                    break
            if why == 'ecu':
                break
        if pl.poll(20):
            line = rd()
            last = utime.ticks_ms()
            if line[:1] == 'B':
                try:
                    fs = CANFrame.from_bytes(ubinascii.unhexlify(line[2:].strip()))
                except (ValueError, TypeError):
                    bad += 1
                    fs = []
                room = c.get_send_space(fifo=True)
                if len(fs) > room:
                    skipped += len(fs) - room
                    fs = fs[:room]
                if fs:
                    c.send_frames(fs, fifo=True)
                    queued += len(fs)
            elif not line or line[:3] == 'END':
                break
        sent += len(c.recv_tx_events())
        now = utime.ticks_ms()
        if utime.ticks_diff(now, last) >= {quiet_ms}:
            why = 'quiet'
            break
        if utime.ticks_diff(now, st) >= 500:
            st = now
            w('S %d %d %d %d %s\n' % (queued, sent, skipped, bad, c) + htext())
    utime.sleep_ms(20)
    sent += len(c.recv_tx_events())
    w('S %d %d %d %d %s\n' % (queued, sent, skipped, bad, c) + htext())
finally:
    c = CAN(mode=CAN.OFFLINE)
    w('OFFLINE %s\n' % why)
"""

WARNING = "*** BENCH ONLY: replay TRANSMITS every frame on the bus. Never connect the CANPico to a car for this. ***"
BACKLOG = 3840       # bytes still on their way before the link counts as busy: more than three of the
                     # USB serial driver's write buffers (it counts each in use as 1280 bytes)
LATE = 0.05          # seconds behind its time before a frame is dropped as late rather than sent
PER_LINE = 16        # frames in one line at most
NO_ACK = 6.0         # seconds of queued frames with none sent: nothing acknowledges. A CAN node's
                     # bitrate search, before it acknowledges, takes up to about 4 s


def select(frames, ids=None, start=0.0, seconds=None):
    """The frames to play: in the window [start, start + seconds) from the first frame, with
    an ID in ids if given. Returns (data frames, remote frames left out)."""
    t0 = frames[0].t
    out, remote = [], 0
    for f in frames:
        rel = f.t - t0
        if rel < start or (seconds is not None and rel >= start + seconds):
            continue
        if ids and f.id not in ids:
            continue
        if f.rtr:
            remote += 1
            continue
        out.append(f)
    return out, remote


def record_for(f):
    """A frame as the 19-byte record CANFrame.from_bytes takes: flags (bit 0: remote), DLC,
    5 unused bytes, a big-endian ID word (bit 29: 29-bit ID; bits 28-18: an 11-bit ID, or a
    29-bit ID's top 11 bits; bits 17-0: the rest of a 29-bit ID), then 8 data bytes."""
    word = (1 << 29 | f.id) if f.ext else f.id << 18
    return struct.pack(">BB5xI", 0, len(f.data), word) + f.data.ljust(8, b"\0")


def lines_for(frames):
    """The replayer's B lines for these frames, PER_LINE at most to a line."""
    return b"".join(b"B " + b"".join(record_for(f) for f in frames[i:i + PER_LINE]).hex().encode() + b"\n"
                    for i in range(0, len(frames), PER_LINE))


class Stopped(Exception):
    """Ends a replay early. The message says why; failed marks a fault rather than a request."""

    def __init__(self, why, failed=False):
        super().__init__(why)
        self.failed = failed


def parse_status(text, state):
    """Keep the latest 'S queued sent skipped bad status' line; return True once OFFLINE is seen."""
    for line in text.splitlines():
        p = line.split(None, 5)
        if len(p) >= 5 and p[0] == "S" and all(x.isdigit() for x in p[1:5]):
            state["queued"], state["sent"], state["skipped"], state["bad"] = map(int, p[1:5])
            state["status"] = p[5] if len(p) > 5 else ""
        elif line.startswith("OFFLINE"):
            state["offline"] = line[7:].strip() or "end"
        else:
            boundary.parse_line(line, state)
    return "offline" in state


def check_ack(state, now, no_ack=None):
    """Raise Stopped when frames have waited no_ack seconds (NO_ACK by default) with none sent."""
    no_ack = NO_ACK if no_ack is None else no_ack
    sent, waiting = state.get("sent", 0), state.get("queued", 0) - state.get("sent", 0)
    if waiting <= 0 or sent != state.get("ack_sent"):
        state["ack_sent"], state["ack_since"] = sent, now
    elif now - state["ack_since"] >= no_ack:
        raise Stopped(f"Stopped: nothing on the bus acknowledged a frame for {no_ack:g} s", failed=True)


def check_offline(state):
    """Raise Stopped if the replayer on the CANPico has gone offline by itself (#20, #24)."""
    why = state.get("offline")
    if why is None:
        return
    if why == "ecu":
        raise Stopped(ECU_SEEN[:-1], failed=True)
    if why == "quiet":
        raise Stopped(f"Stopped: the CANPico went offline by itself: it heard nothing from the laptop for "
                      f"{QUIET_MS // 1000} s", failed=True)
    raise Stopped(f"Stopped: the replayer on the CANPico stopped ({why})", failed=True)


def play(s, frames, speed, loop, clock=time.monotonic, sleep=time.sleep, state=None, send=None, stop=None,
         on_event=None, no_ack=None):
    """Hand each frame over when its time comes, never waiting: while earlier lines are still on
    their way to the CANPico, frames that fall due wait and share the next line, and any more
    than LATE behind their time are dropped as late. Fills and returns state (handed,
    late, rounds, the replayer's latest counts, and the outbox not yet written); raises Stopped
    if nothing acknowledges, or with its reason once stop is requested. send(data) writes what the
    port takes now and returns how much. on_event gets a Progress once a second."""
    send = send or (lambda data: try_write(s, data))
    state = {} if state is None else state
    for k in ("handed", "late", "rounds"):
        state.setdefault(k, 0)
    state.setdefault("pending", b"")
    state.setdefault("outbox", b"")
    t_first = frames[0].t
    shown = last_write = clock()
    while True:
        begin = clock()
        i = 0
        while i < len(frames):
            if stop is not None and stop.requested:
                raise Stopped(stop.reason)
            now = clock()
            due = (now - begin) * speed
            j = i
            while j < len(frames) and frames[j].t - t_first <= due:
                j += 1
            k = i                                # frames too far behind to be worth sending
            while k < j and frames[k].t - t_first < due - LATE * speed:
                k += 1
            state["late"] += k - i
            i = k
            if state["outbox"]:
                state["outbox"] = state["outbox"][send(state["outbox"]):]
            busy = bool(state["outbox"]) or s.out_waiting > BACKLOG
            if j > i and not busy:               # while busy, due frames wait and share the next line
                data = lines_for(frames[i:j])
                state["outbox"] = data[send(data):]
                state["handed"] += j - i
                i = j
                last_write = now
            elif not busy and now - last_write >= KEEPALIVE:
                state["outbox"] = b"K\n"[send(b"K\n"):]
                last_write = now
            state["pending"] += s.read(s.in_waiting or 0)
            if b"\n" in state["pending"]:
                done, _, state["pending"] = state["pending"].rpartition(b"\n")
                parse_status(done.decode("utf-8", "replace"), state)
                check_offline(state)
            check_ack(state, now, no_ack)
            if on_event and now - shown >= 1:
                shown = now
                on_event(Progress(state["handed"], state.get("sent", 0), state.get("skipped", 0), state["late"],
                                  state["rounds"], state.get("status", "")))
            sleep(0.002)                         # frames due meanwhile share the next line
        state["rounds"] += 1
        if not loop:
            return state


@dataclass
class Progress:
    """Once a second while replaying."""
    handed: int            # frames handed over to the CANPico
    sent: int              # frames it sent, acknowledged on the bus
    skipped: int           # frames its transmit queue had no room for
    late: int              # frames dropped on the laptop as late
    rounds: int = 0        # whole rounds played so far
    status: str = ""       # the controller's last status line (TEC, REC)


@dataclass
class Result:
    state: dict            # handed, late, rounds, and the replayer's last counts: queued, sent, skipped, bad, status
    elapsed: float
    why: str | None        # why it stopped early, for people
    failed: bool           # stopped by a fault, or the CANPico didn't confirm it's offline
    offline: bool          # the CANPico said it's offline


def code(profile, guard=False):
    """The replayer for the board: profile one of PROFILES' values; guard, the car guard on the
    board."""
    return CODE.format(profile=profile, quiet_ms=QUIET_MS, guard="True" if guard else "False")


def replay(port, frames, *, speed=1.0, loop=False, bitrate=500000, stop=None, on_event=None, guard=False,
           no_ack=None):
    """Replay frames (from select()) through the CANPico at port, at their timing scaled by speed,
    once or with loop until stop is requested. BENCH ONLY: it transmits. Frames on the ECU's
    request ID that aren't read requests are left out (ecu.only_read_requests; the result's
    state["refused"] counts them). guard=True stops it, on the board, as soon as any of the ECU's
    own traffic appears; no_ack is the seconds with nothing acknowledged before it stops (NO_ACK
    by default). Raises BoardError if the CANPico can't be opened or started."""
    if stop is None:
        stop = Stop()
    frames, refused = ecu.only_read_requests(frames)
    if not frames:
        return Result({"handed": 0, "late": 0, "rounds": 0, "refused": refused}, 0.0,
                      "Nothing to send: only read requests may go on the ECU's request ID", False, True)
    board = Board(port)
    _, rest = board.start(code(PROFILES[bitrate], guard), "replayer")
    state = {"pending": rest, "refused": refused}
    why, failed = None, False
    t_start = time.time()

    def feed(data):
        state["pending"] += data
        if b"\n" in state["pending"]:
            done, _, state["pending"] = state["pending"].rpartition(b"\n")
            parse_status(done.decode("utf-8", "replace"), state)

    try:
        play(board.s, frames, speed, loop, state=state, stop=stop, on_event=on_event, no_ack=no_ack)
    except Stopped as e:
        why, failed = str(e), e.failed
    except (serial.SerialException, OSError) as e:
        why, failed = f"Stopped: lost the CANPico ({e})", True
    finally:
        offline = board.finish(feed, lambda: "offline" in state, out=state.pop("outbox", b""))
        state.pop("pending", None)
    return Result(state, time.time() - t_start, why, failed or not offline, offline)
