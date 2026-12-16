#!/usr/bin/env python3
"""Replay a CAN recording through a Canis Labs CANPico, at its recorded timing. BENCH ONLY.

The CANPico transmits every frame, so this is for a bench: the CANPico wired straight to
a dash or a CAN node, never to a car. It refuses to run without --bench.

    python3 canpico_replay.py --bench recording.pcap
    python3 canpico_replay.py --bench --id 0x0CBB0001 --loop recording.pcap   # the broadcast, over and over
    python3 canpico_replay.py --bench --start 10 --seconds 30 --speed 2 recording.log

Reads pcap and pcapng (LINKTYPE_CAN_SOCKETCAN, as canpico_capture.py, candump and Wireshark
write them), candump -L text logs, and the CSV from mbetool's can-dump. Classical data
frames only: remote frames are counted and left out.

**Something on the bus must acknowledge the frames:** the dash with acknowledging on, or a
CAN node in an acknowledging mode. Otherwise the controller resends its first frame
endlessly; the replay stops after 6 s of that and says so.

**The CANPico is always left offline:** at the end, on Ctrl-C, SIGTERM or SIGHUP, on an
error, and if this side dies: the board goes offline by itself when it hears nothing from
the laptop for 2 s. It never waits: frames the controller has no room for are skipped,
and frames the CANPico can't take in time over USB are dropped as late, all counted.

Needs Python 3.8+ and pyserial.
"""
import argparse
import os
import signal
import struct
import sys
import time

import serial

from canpico_capture import PROFILES, find_port, stop

# Runs on the CANPico (#10, #11). Lines in:  B <hex of 19-byte CANFrame.from_bytes records>,
# K (keep-alive), END.  Lines out:  READY, S queued sent skipped bad status (every 0.5 s),
# OFFLINE end|quiet.  'sent' counts transmit events: frames that went out and were acknowledged.
# The FIFO queue keeps the recorded order. With no line for QUIET_MS, it goes offline by itself.
REPLAY_CODE = r"""
from rp2 import CAN, CANFrame
import sys, utime, ubinascii, uselect
c = CAN(profile=CAN.{profile}, mode=CAN.NORMAL)
w = sys.stdout.write
rd = sys.stdin.readline
pl = uselect.poll()
pl.register(sys.stdin, uselect.POLLIN)
queued = sent = skipped = bad = 0
why = 'end'
last = st = utime.ticks_ms()
w('READY\n')
try:
    while True:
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
            w('S %d %d %d %d %s\n' % (queued, sent, skipped, bad, c))
    utime.sleep_ms(20)
    sent += len(c.recv_tx_events())
    w('S %d %d %d %d %s\n' % (queued, sent, skipped, bad, c))
finally:
    c = CAN(mode=CAN.OFFLINE)
    w('OFFLINE %s\n' % why)
"""

CAN_EFF_FLAG = 0x80000000
CAN_RTR_FLAG = 0x40000000
CAN_ERR_FLAG = 0x20000000
LINKTYPE_CAN_SOCKETCAN = 227
WARNING = "*** BENCH ONLY: replay TRANSMITS every frame on the bus. Never connect the CANPico to a car for this. ***"
QUIET_MS = 2000      # the replayer goes offline after this long without a line from the laptop
KEEPALIVE = 0.5      # so the laptop writes at least this often
BACKLOG = 3840       # bytes still on their way before the link counts as busy: more than three of the
                     # USB serial driver's write buffers (it counts each in use as 1280 bytes)
LATE = 0.05          # seconds behind its time before a frame is dropped as late rather than sent
PER_LINE = 16        # frames in one line at most
END_WAIT = 3.0       # seconds to wait for OFFLINE after END, and again after Ctrl-C
NO_ACK = 6.0         # seconds of queued frames with none sent: nothing acknowledges. A CAN node's
                     # bitrate search, before it acknowledges, takes up to about 4 s


class Frame:
    __slots__ = ("t", "id", "ext", "rtr", "data")

    def __init__(self, t, cid, ext, rtr, data):
        self.t, self.id, self.ext, self.rtr, self.data = t, cid, ext, rtr, bytes(data)

    def __repr__(self):
        return f"Frame({self.t:.6f}, {self.id:#x}, ext={self.ext}, rtr={self.rtr}, {self.data.hex()})"


def socketcan_record(t, rec):
    """One LINKTYPE_CAN_SOCKETCAN record: a big-endian ID word with flags, the length, 3
    bytes of padding, then the data. Error frames are dropped (None)."""
    if len(rec) < 8:
        return None
    word, dlc = struct.unpack(">IB", rec[:5])
    if word & CAN_ERR_FLAG:
        return None
    ext = bool(word & CAN_EFF_FLAG)
    cid = word & (0x1FFFFFFF if ext else 0x7FF)
    return Frame(t, cid, ext, bool(word & CAN_RTR_FLAG), rec[8:8 + min(dlc, 8)])


def read_pcap(b):
    magic = b[:4]
    if magic in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1"):
        end, nano = "<", magic == b"\x4d\x3c\xb2\xa1"
    elif magic in (b"\xa1\xb2\xc3\xd4", b"\xa1\xb2\x3c\x4d"):
        end, nano = ">", magic == b"\xa1\xb2\x3c\x4d"
    else:
        raise ValueError("not a pcap file")
    linktype = struct.unpack(end + "I", b[20:24])[0] & 0x0FFFFFFF
    if linktype != LINKTYPE_CAN_SOCKETCAN:
        raise ValueError(f"pcap link type {linktype}, expected {LINKTYPE_CAN_SOCKETCAN} (SocketCAN)")
    frames, off, div = [], 24, 1e9 if nano else 1e6
    while off + 16 <= len(b):
        sec, frac, incl, _ = struct.unpack(end + "IIII", b[off:off + 16])
        off += 16
        f = socketcan_record(sec + frac / div, b[off:off + incl])
        off += incl
        if f:
            frames.append(f)
    return frames


def read_pcapng(b):
    frames, interfaces, end, off = [], [], "<", 0
    while off + 12 <= len(b):
        btype = struct.unpack(end + "I", b[off:off + 4])[0]
        if btype == 0x0A0D0D0A:                                   # section header: byte order
            end = "<" if b[off + 8:off + 12] == b"\x4d\x3c\x2b\x1a" else ">"
            interfaces = []
        blen = struct.unpack(end + "I", b[off + 4:off + 8])[0]
        if blen < 12 or off + blen > len(b):
            raise ValueError("damaged pcapng block")
        body = b[off + 8:off + blen - 4]
        if btype == 1:                                            # interface description
            linktype = struct.unpack(end + "H", body[:2])[0]
            res, o = 1e-6, 8
            while o + 4 <= len(body):
                code, olen = struct.unpack(end + "HH", body[o:o + 4])
                if code == 0:
                    break
                if code == 9 and olen >= 1:                       # if_tsresol
                    v = body[o + 4]
                    res = 2.0 ** -(v & 0x7F) if v & 0x80 else 10.0 ** -v
                o += 4 + olen + (-olen % 4)
            interfaces.append((linktype, res))
        elif btype == 6:                                          # enhanced packet
            iface, hi, lo, cap = struct.unpack(end + "IIII", body[:16])
            if iface < len(interfaces) and interfaces[iface][0] == LINKTYPE_CAN_SOCKETCAN:
                f = socketcan_record(((hi << 32) | lo) * interfaces[iface][1], body[20:20 + cap])
                if f:
                    frames.append(f)
        off += blen
    return frames


def read_candump(text):
    frames = []
    for line in text.splitlines():
        p = line.split()
        if len(p) < 3 or not p[0].startswith("(") or "#" not in p[2]:
            continue
        cid, _, data = p[2].partition("#")
        if data.startswith("#"):                                  # CAN FD: not classical CAN
            continue
        rtr = data.startswith("R")
        frames.append(Frame(float(p[0].strip("()")), int(cid, 16), len(cid) > 3, rtr,
                            b"" if rtr else bytes.fromhex(data)))
    return frames


def read_csv(text):
    import csv
    import io
    frames = []
    for r in csv.DictReader(io.StringIO(text)):
        data = bytes(int(r[f"b{i}"], 16) for i in range(8) if (r.get(f"b{i}") or "").strip())
        frames.append(Frame(float(r["timestamp"]), int(r["id"], 16), r.get("format", "") == "29-bit", False, data))
    return frames


def load_frames(path):
    with open(path, "rb") as fh:
        b = fh.read()
    if b[:4] == b"\x0a\x0d\x0d\x0a":
        frames = read_pcapng(b)
    elif b[:4] in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1", b"\xa1\xb2\xc3\xd4", b"\xa1\xb2\x3c\x4d"):
        frames = read_pcap(b)
    else:
        text = b.decode("utf-8", "replace")
        frames = read_csv(text) if text.lstrip().startswith("timestamp,") else read_candump(text)
    if not frames:
        raise ValueError(f"no CAN frames found in {path}")
    frames.sort(key=lambda f: f.t)
    return frames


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


def try_write(s, data):
    """Write what the port takes now, never waiting (#10): the bytes written. pyserial opens the
    port non-blocking, but its own write waits, or spins with a zero write_timeout."""
    try:
        return os.write(s.fileno(), data)
    except BlockingIOError:
        return 0


def start_replayer(port, profile):
    s = serial.Serial(port, 115200, timeout=0.05, write_timeout=3)
    s.write(b"\x03\x03")
    time.sleep(0.3)
    s.read(65536)
    s.write(b"\x01")                     # raw REPL
    time.sleep(0.3)
    s.read(65536)
    s.write(REPLAY_CODE.format(profile=profile, quiet_ms=QUIET_MS).encode() + b"\x04")
    buf = b""
    end = time.time() + 5
    while b"READY" not in buf and time.time() < end:
        buf += s.read(256)
    if b"READY" not in buf:
        stop(s)                          # whatever it was doing, its finally takes the CANPico offline
        sys.exit("The CANPico didn't start the replayer: " + buf.decode("utf-8", "replace")[-300:])
    return s, buf[buf.index(b"READY") + 6:]


def parse_status(text, state):
    """Keep the latest 'S queued sent skipped bad status' line; return True once OFFLINE is seen."""
    for line in text.splitlines():
        p = line.split(None, 5)
        if len(p) >= 5 and p[0] == "S" and all(x.isdigit() for x in p[1:5]):
            state["queued"], state["sent"], state["skipped"], state["bad"] = map(int, p[1:5])
            state["status"] = p[5] if len(p) > 5 else ""
        elif line.startswith("OFFLINE"):
            state["offline"] = line[7:].strip() or "end"
    return "offline" in state


def check_ack(state, now):
    """Raise Stopped when frames have waited NO_ACK seconds with none sent."""
    sent, waiting = state.get("sent", 0), state.get("queued", 0) - state.get("sent", 0)
    if waiting <= 0 or sent != state.get("ack_sent"):
        state["ack_sent"], state["ack_since"] = sent, now
    elif now - state["ack_since"] >= NO_ACK:
        raise Stopped(f"Stopped: nothing on the bus acknowledged a frame for {NO_ACK:g} s", failed=True)


def play(s, frames, speed, loop, clock=time.monotonic, sleep=time.sleep, show=True, state=None, send=None):
    """Hand each frame over when its time comes, never waiting: while earlier lines are still on
    their way to the CANPico, frames that fall due wait and share the next line, and any more
    than LATE behind their time are dropped as late. Fills and returns state (handed,
    late, rounds, the replayer's latest counts, and the outbox not yet written); raises Stopped
    if nothing acknowledges. send(data) writes what the port takes now and returns how much."""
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
            check_ack(state, now)
            if show and now - shown >= 1:
                shown = now
                print(f"\r{state['handed']} frames handed over · sent {state.get('sent', 0)} · "
                      f"skipped {state.get('skipped', 0)} · late {state['late']}   ", end="", flush=True)
            sleep(0.002)                         # frames due meanwhile share the next line
        state["rounds"] += 1
        if not loop:
            return state


def finish(s, state):
    """Ask the replayer to stop and wait for its last status and OFFLINE. If it doesn't answer,
    interrupt it (Ctrl-C): its finally takes the CANPico offline. Then leave the REPL. True once
    the CANPico said it's offline."""
    buf = state.pop("pending", b"")
    try:
        s.write(state.pop("outbox", b"") + b"\nEND\n")   # waits at most write_timeout
        for nudge in (b"", b"\x03"):
            s.write(nudge)
            end = time.time() + END_WAIT
            while time.time() < end and not parse_status(buf.decode("utf-8", "replace"), state):
                buf += s.read(1024)
            if "offline" in state:
                s.write(b"\x02")                # back to the normal REPL
                return True
        return False
    except (serial.SerialException, OSError):
        return "offline" in state
    finally:
        s.close()


def _stop_on(signum, frame):
    raise Stopped(f"Stopped by {signal.Signals(signum).name}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("recording", help="pcap, pcapng, candump -L log, or mbetool can-dump CSV")
    ap.add_argument("--bench", action="store_true", help="confirm the CANPico is on a bench bus, not a car (required)")
    ap.add_argument("--port", help="the CANPico's serial port (default: found automatically)")
    ap.add_argument("--bitrate", type=int, default=500000, choices=sorted(PROFILES))
    ap.add_argument("--id", action="append", default=[], help="play only this CAN ID (hex, repeatable)")
    ap.add_argument("--start", type=float, default=0.0, help="start this many seconds into the recording")
    ap.add_argument("--seconds", type=float,
                    help="play this many seconds of the recording, from --start (default: to the end). "
                         "A stretch of the recording, not a run time: with --loop, it plays again and again")
    ap.add_argument("--speed", type=float, default=1.0, help="playback speed (default 1: as recorded)")
    ap.add_argument("--loop", action="store_true", help="play it again and again until Ctrl-C")
    a = ap.parse_args(argv)
    if not a.bench:
        sys.exit("Replay transmits every frame on the bus, so it only runs on a bench. Wire the CANPico "
                 "straight to the dash or node (never to a car) and run it again with --bench.")
    if a.speed <= 0:
        sys.exit("--speed must be above 0")
    try:
        frames = load_frames(a.recording)
        ids = {int(x, 16) for x in a.id}
    except (OSError, ValueError) as e:
        sys.exit(f"Can't read {a.recording}: {e}")
    chosen, remote = select(frames, ids, a.start, a.seconds)
    if not chosen:
        sys.exit("No frames to play with those options.")
    print(WARNING)
    span = chosen[-1].t - chosen[0].t
    print(f"replaying {len(chosen)} frames ({span:.1f} s recorded, x{a.speed:g}{', looping' if a.loop else ''}) "
          f"at {a.bitrate // 1000} kbit/s. Ctrl-C to stop.")
    if remote:
        print(f"  {remote} remote frames left out (classical data frames only)")
    # Stop cleanly on Ctrl-C, SIGTERM and a closed terminal, even when started in the background
    # (where SIGINT arrives ignored, #11). SIGHUP stays ignored under nohup.
    signals = [signal.SIGINT, signal.SIGTERM]
    if signal.getsignal(signal.SIGHUP) is not signal.SIG_IGN:
        signals.append(signal.SIGHUP)
    before = {sig: signal.signal(sig, _stop_on) for sig in signals}
    state, why, failed = {}, None, False
    try:
        try:
            s, rest = start_replayer(a.port or find_port(), PROFILES[a.bitrate])
        except Stopped as e:
            sys.exit(f"{e} while the replayer started. If it had started, the CANPico goes offline by itself "
                     f"within {QUIET_MS // 1000} s.")
        state["pending"] = rest
        t_start = time.time()
        try:
            play(s, chosen, a.speed, a.loop, state=state)
        except Stopped as e:
            why, failed = str(e), e.failed
        except (serial.SerialException, OSError) as e:
            why, failed = f"Stopped: lost the CANPico ({e})", True
        finally:
            for sig in signals:
                signal.signal(sig, signal.SIG_IGN)  # a second Ctrl-C mustn't cut the stop short
            offline = finish(s, state)
    finally:
        for sig, h in before.items():
            signal.signal(sig, h)
    rounds = f" ({state['rounds']} rounds)" if a.loop else ""
    print(f"\n\n{state['handed']} frames handed over in {time.time() - t_start:.1f} s{rounds}: "
          f"sent {state.get('sent', '?')}, skipped {state.get('skipped', '?')}, late {state['late']}")
    if state.get("status"):
        print(f"  CANPico at the end: {state['status']}")
    if why:
        print(f"  {why}.")
    if (why or "").startswith("Stopped: nothing") or state.get("skipped"):
        print("  Nothing acknowledged the frames, or not fast enough: turn acknowledging on in the dash or node "
              "(can ack on), or check the wiring and termination. Skipped frames found the transmit queue full.")
    if state["late"]:
        print("  Late frames: the CANPico couldn't take them over USB as fast as the recording needs. "
              "Try a lower --speed.")
    if state.get("bad"):
        print(f"  {state['bad']} lines reached the CANPico damaged and were dropped.")
    if offline:
        print("  The CANPico is offline.")
    else:
        failed = True
        print(f"  The CANPico didn't confirm it's offline. It goes offline by itself {QUIET_MS // 1000} s after "
              "the laptop stops talking to it; check before rewiring.")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
