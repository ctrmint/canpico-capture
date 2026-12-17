#!/usr/bin/env python3
"""Record a CAN bus to a pcap file with a Canis Labs CANPico.

The CANPico (RP2040 + CAN controller, Canis Labs' MicroPython) receives the frames and
streams them over USB; this script writes them to a pcap (LINKTYPE_CAN_SOCKETCAN, the
format of SocketCAN captures), which Wireshark opens and the caterham ECU skills'
mbetool reads (can-summary, decode-can, easimap-trace). Optionally also a candump-style
text log.

    python3 canpico_capture.py                      # listen-only, 500 kbit/s, until Ctrl-C
    python3 canpico_capture.py -o idle.pcap --seconds 60 --log
    python3 canpico_capture.py --mode ack           # acknowledge received frames
    python3 canpico_capture.py --bench-beacon       # BENCH ONLY: also sends frames

Modes:
  listen  (default) the controller never drives the bus: no frames, no acknowledgement,
          no error flags. Safe on the car: the same as the dash's stage 1 (ADR 0009).
  ack     acknowledges frames it receives (normal mode, nothing queued). Only needed
          when nothing else on the bus acknowledges.
  --bench-beacon  sends a broadcast-like frame on 0x0CBB0001 every 10 ms (normal mode),
          so a dash on the bench has traffic to find the bitrate from. NEVER on the car.

Frames the CANPico couldn't keep are counted, shown while recording and at the end, and
marked where they happened: an RX-overflow error frame in the pcap, a comment in the log.

Stopping: Ctrl-C, SIGTERM or SIGHUP, also when started in the background. If this side
dies some other way, the CANPico goes offline by itself 2 s later.

A capture of your car is private vehicle data (it includes the ECU's ID string in
Easimap's identify reply): keep it off GitHub and out of the repositories.

Needs Python 3.8+ and pyserial.
"""
import argparse
import errno
import glob
import os
import signal
import struct
import sys
import time

import serial

PROFILES = {125000: "BITRATE_125K_75", 250000: "BITRATE_250K_75", 500000: "BITRATE_500K_75",
            1000000: "BITRATE_1M_75"}
QUIET_MS = 2000      # the CANPico goes offline by itself after this long with no line from here
KEEPALIVE = 0.5      # so this side writes K at least this often
END_WAIT = 3.0       # how long to wait for OFFLINE after END, and again after Ctrl-C
RECORD = 19          # bytes in one record of the CANPico's recv(as_bytes=True)
CALLS = 10           # recv(as_bytes=True) gives at most 13 records a call: up to 130 records a line

# Runs on the CANPico. Lines out:
#   READY hz | B <number of its first record> <records, hex> | S <records so far> <status> | OFFLINE why
# Lines in: K (keep-alive), END. Output goes through sys.stdout.buffer: the text stream sends
# each character in its own USB packet, about 12 KB/s against about 110 KB/s (#9).
PICO_CODE = r"""
from rp2 import CAN, CANFrame, CANID
import sys, utime, ubinascii, uselect
c = CAN(profile=CAN.{profile}, mode=CAN.{mode}, recv_errors=True)
beacon = {beacon}
bf = [CANFrame(CANID(0x0CBB0001, extended=True), data=bytes([r, 0x50, 0, 0, 0x39, 0, 0x90, 0x47]))
      for r in (0xFF, 0xFF, 4, 3, 2, 1)] if beacon else []
o = sys.stdout.buffer.write
hexl = ubinascii.hexlify
p = uselect.poll()
p.register(sys.stdin, uselect.POLLIN)
n = 0
bi = 0
why = 'error'
st_text = '%s' % c
nxt = st = last = utime.ticks_ms()
o('READY %d\n' % c.get_time_hz())
try:
    while True:
        b = c.recv(as_bytes=True)
        if b:
            blk = [b]
            while len(blk) < {calls}:
                b = c.recv(as_bytes=True)
                if not b:
                    break
                blk.append(b)
            b = b''.join(blk)
            o(b'B %d ' % n + hexl(b) + b'\n')
            n += len(b) // 19
        now = utime.ticks_ms()
        if beacon and utime.ticks_diff(now, nxt) >= 0:
            if c.get_send_space() > 0:
                c.send_frame(bf[bi % 6])
                bi += 1
            nxt = utime.ticks_add(nxt, 10)
        if p.poll(0):
            last = now
            if sys.stdin.readline()[:3] == 'END':
                why = 'end'
                break
        elif utime.ticks_diff(now, last) >= {quiet_ms}:
            why = 'quiet'
            break
        if utime.ticks_diff(now, st) >= 1000:
            st = now
            st_text = '%s' % c
            o('S %d %s\n' % (n, st_text))
except KeyboardInterrupt:
    why = 'stopped'
finally:
    c = CAN(mode=CAN.OFFLINE)
    o('S %d %s\n' % (n, st_text))
    o('OFFLINE %s\n' % why)
"""

CAN_EFF_FLAG = 0x80000000
CAN_RTR_FLAG = 0x40000000
CAN_ERR_FLAG = 0x20000000
CAN_ERR_CRTL = 0x00000004            # SocketCAN: controller problems, in data[1]
CAN_ERR_CRTL_RX_OVERFLOW = 0x01
LINKTYPE_CAN_SOCKETCAN = 227
FRAME_RECORD, OVERFLOW_RECORD, ERROR_RECORD = 1, 2, 3
# The error record's details are the controller's BDIAG1 register: which bit means which error.
ERROR_BITS = (("ack", 18), ("bit0", 16), ("bit1", 17), ("crc", 21), ("form", 19), ("stuff", 20),
              ("bus-off", 23))


class Recorder:
    """Turns the CANPico's lines into pcap records and log lines, and keeps the counts.

    The records are 19 bytes, as the CANPico's recv(as_bytes=True) gives them (docs/architecture.md):
    byte 0 the type (1 frame, 2 overflow, 3 error; bit 7 marks a remote frame), bytes 1-4 the
    timestamp. A frame: byte 5 the DLC, bytes 7-10 the ID word, bytes 11-18 the data. An overflow:
    bytes 7-10 the frames lost, 11-14 the error events lost. An error: bytes 7-10 its details.
    """

    def __init__(self, pcap, log, hz, clock=time.time):
        self.pcap, self.log, self.hz, self.clock = pcap, log, hz, clock
        self.t_host0 = None
        self.pico0 = self.last_raw = self.wrap = 0
        self.last_t = None
        self.frames = self.errors = 0
        self.ids, self.err_kinds = {}, {}
        self.overflows = self.missed_frames = self.missed_errors = 0
        self.usb_lost = 0          # records the CANPico sent that never arrived whole
        self.damaged = 0           # lines that arrived damaged
        self.unknown = 0           # records of a type this script doesn't know
        self.next_rec = 0          # the number the next B line's first record should have
        self.board_records = None  # the CANPico's own count, from its S lines
        self.status = ""
        self.offline = None        # why the CANPico went offline, once it says so
        self.other = []            # other text from the board, e.g. a traceback

    @property
    def missed(self):
        """Frames, or records that may have been frames, that didn't make it into the recording."""
        return self.missed_frames + self.usb_lost

    def feed(self, buf):
        """Handle every complete line in buf; return the rest."""
        while b"\n" in buf:
            raw, _, buf = buf.partition(b"\n")
            self.line(raw)
        return buf

    def line(self, raw):
        p = raw.split()
        if not p:
            return
        if p[0] == b"B":
            self.block(p)
        elif p[0] == b"S" and len(p) > 1 and p[1].isdigit():
            self.board_records = int(p[1])
            self.status = b" ".join(p[2:]).decode("utf-8", "replace")
        elif p[0] == b"OFFLINE":
            self.offline = p[1].decode("utf-8", "replace") if len(p) > 1 else ""
        elif p[0] != b"READY":
            text = raw.decode("utf-8", "replace").strip("\x04\r >")
            if text:
                self.other = (self.other + [text])[-10:]

    def block(self, p):
        try:
            if len(p) != 3:
                raise ValueError("not B <number> <records>")
            first = int(p[1])
            data = bytes.fromhex(p[2].decode("ascii"))
            if not data or len(data) % RECORD:
                raise ValueError("not whole records")
        except ValueError:
            self.damaged += 1          # its records show up as a gap in the numbering
            return
        if first < self.next_rec:
            self.damaged += 1          # numbered before records already here: can't be placed
            return
        recs = [data[i:i + RECORD] for i in range(0, len(data), RECORD)]
        if first > self.next_rec:
            lost = first - self.next_rec
            self.usb_lost += lost
            self.mark(self.when(int.from_bytes(recs[0][1:5], "big")),
                      f"{lost} records, frames or error events, lost between the CANPico and the laptop")
        self.next_rec = first + len(recs)
        for r in recs:
            self.record(r)

    def when(self, ts):
        """The laptop time of a controller timestamp: unwrapped, anchored at the first record."""
        if self.t_host0 is None:
            self.t_host0, self.pico0, self.last_raw = self.clock(), ts, ts
        if ts < self.last_raw and self.last_raw - ts > 1 << 31:   # the 32-bit counter wrapped
            self.wrap += 1 << 32
        self.last_raw = ts
        self.last_t = self.t_host0 + (ts + self.wrap - self.pico0) / self.hz
        return self.last_t

    def record(self, r):
        kind, t = r[0] & 0x7F, self.when(int.from_bytes(r[1:5], "big"))
        if kind == FRAME_RECORD:
            word = int.from_bytes(r[7:11], "big")
            ext, rtr, dlc = bool(word & 1 << 29), bool(r[0] & 0x80), min(r[5], 8)
            cid = word & 0x1FFFFFFF if ext else word >> 18 & 0x7FF
            data = b"" if rtr else bytes(r[11:11 + dlc])
            self.write_pcap(t, cid | (CAN_EFF_FLAG if ext else 0) | (CAN_RTR_FLAG if rtr else 0), dlc, data)
            if self.log:
                idtxt = f"{cid:08X}" if ext else f"{cid:03X}"
                body = ("R" + (str(dlc) if dlc else "")) if rtr else data.hex().upper()
                self.log.write(f"({t:.6f}) can0 {idtxt}#{body}\n")
            self.frames += 1
            key = f"0x{cid:X}" + ("" if ext else " (11-bit)")
            self.ids[key] = self.ids.get(key, 0) + 1
        elif kind == ERROR_RECORD:
            self.errors += 1
            details = int.from_bytes(r[7:11], "big")
            for name, bit in ERROR_BITS:
                if details >> bit & 1:
                    self.err_kinds[name] = self.err_kinds.get(name, 0) + 1
        elif kind == OVERFLOW_RECORD:
            frames, errors = int.from_bytes(r[7:11], "big"), int.from_bytes(r[11:15], "big")
            self.overflows += 1
            self.missed_frames += frames
            self.missed_errors += errors
            if frames:                   # error events aren't in the recording: no gap to mark
                self.mark(t, f"{frames} frames and {errors} error events: the CANPico's receive queue was full")
        else:
            self.unknown += 1

    def write_pcap(self, t, word, dlc, data):
        rec = struct.pack(">IB3x", word, dlc) + data.ljust(8, b"\0")
        sec = int(t)
        self.pcap.write(struct.pack("<IIII", sec, int((t - sec) * 1e6), len(rec), len(rec)) + rec)

    def mark(self, t, what):
        """Mark a loss where it happened: a SocketCAN error frame (controller problem, RX
        overflow) in the pcap, which Wireshark shows and readers of frames skip, and a comment in
        the log, which candump-style readers skip."""
        self.write_pcap(t, CAN_ERR_FLAG | CAN_ERR_CRTL, 8, bytes([0, CAN_ERR_CRTL_RX_OVERFLOW, 0, 0, 0, 0, 0, 0]))
        if self.log:
            self.log.write(f"# ({t:.6f}) missed {what}\n")

    def close(self):
        """Records the CANPico says it sent after the last that arrived were lost too."""
        if self.board_records is not None and self.board_records > self.next_rec:
            lost = self.board_records - self.next_rec
            self.usb_lost += lost
            self.next_rec = self.board_records
            t = self.last_t if self.last_t is not None else self.clock()
            self.mark(t, f"{lost} records, frames or error events, lost between the CANPico and the laptop")


def find_port():
    ports = sorted(glob.glob("/dev/serial/by-id/*MicroPython*-if00"))
    if not ports:
        sys.exit("No CANPico found (looked for /dev/serial/by-id/*MicroPython*-if00). Use --port.")
    return ports[0]


def try_write(s, data):
    """Write what the port takes now, never waiting: the bytes written."""
    try:
        return os.write(s.fileno(), data)
    except BlockingIOError:
        return 0


def start(port, profile, mode, beacon):
    s = serial.Serial(port, 115200, timeout=0.05, write_timeout=3)
    s.write(b"\x03\x03")
    time.sleep(0.3)
    s.read(65536)
    s.write(b"\x01")                     # raw REPL
    time.sleep(0.3)
    s.read(65536)
    code = PICO_CODE.format(profile=profile, mode=mode, beacon="True" if beacon else "False",
                            calls=CALLS, quiet_ms=QUIET_MS)
    s.write(code.encode() + b"\x04")
    buf = b""
    end = time.time() + 5
    while b"READY" not in buf and time.time() < end:
        buf += s.read(256)
    if b"READY" not in buf:
        stop(s)
        sys.exit("The CANPico didn't start the recorder: " + buf.decode("utf-8", "replace")[-300:])
    rest = buf[buf.index(b"READY"):]
    line, _, rest = rest.partition(b"\n")
    hz = int(line.split()[1])
    return s, hz, rest


def stop(s):
    """Ctrl-C to the board, wait for OFFLINE, back to the normal REPL, and close. For a board whose
    recorder (or replayer) didn't start as expected."""
    try:
        s.write(b"\x03")
        end = time.time() + 3
        buf = b""
        while time.time() < end and b"OFFLINE" not in buf:
            buf += s.read(1024)
        s.write(b"\x02")                 # back to the normal REPL
    finally:
        s.close()


def finish(s, rec, buf):
    """Stop the recorder: END, then the lines still on their way, until OFFLINE. If that
    doesn't come, Ctrl-C to the board. True if the CANPico said it's offline."""
    for msg in (b"\nEND\n", b"\x03"):
        if rec.offline is not None:
            break
        try_write(s, msg)
        end = time.time() + END_WAIT
        while time.time() < end and rec.offline is None:
            buf = rec.feed(buf + s.read(s.in_waiting or 1))
    if rec.offline is None:
        return False
    end = time.time() + 0.2              # a traceback, if the recorder failed, follows OFFLINE
    while time.time() < end:
        buf = rec.feed(buf + s.read(s.in_waiting or 1))
    s.write(b"\x02")                     # back to the normal REPL
    return True


stop_request = []


def _on_signal(signum, frame):
    stop_request.append(f"Stopped by {signal.Signals(signum).name}.")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-o", "--out", help="pcap file (default canpico-YYYYMMDD-HHMMSS.pcap here)")
    ap.add_argument("--port", help="the CANPico's serial port (default: found automatically)")
    ap.add_argument("--bitrate", type=int, default=500000, choices=sorted(PROFILES))
    ap.add_argument("--mode", choices=("listen", "ack"), default="listen")
    ap.add_argument("--seconds", type=float, help="stop after this long (default: until Ctrl-C)")
    ap.add_argument("--log", action="store_true", help="also write a candump-style .log next to the pcap")
    ap.add_argument("--bench-beacon", action="store_true",
                    help="BENCH ONLY: send a frame on 0x0CBB0001 every 10 ms so a dash has traffic")
    a = ap.parse_args(argv)

    if a.bench_beacon:
        print("*** BENCH ONLY: --bench-beacon TRANSMITS on the bus. Never use it on the car. ***")
        mode = "NORMAL"
    else:
        mode = {"listen": "LISTEN_ONLY", "ack": "ACK_ONLY"}[a.mode]
    out = a.out or time.strftime("canpico-%Y%m%d-%H%M%S.pcap")
    port = a.port or find_port()

    # Ctrl-C, SIGTERM and SIGHUP all stop it cleanly; SIGINT too when a shell started this in
    # the background, where it arrives ignored. SIGHUP stays ignored under nohup.
    signals = [signal.SIGINT, signal.SIGTERM]
    if signal.getsignal(signal.SIGHUP) is not signal.SIG_IGN:
        signals.append(signal.SIGHUP)
    stop_request.clear()
    before = {sig: signal.signal(sig, _on_signal) for sig in signals}
    try:
        s, hz, buf = start(port, PROFILES[a.bitrate], mode, a.bench_beacon)
    except (serial.SerialException, OSError) as e:
        sys.exit(f"Couldn't open the CANPico at {port}: {e}")
    pcap = open(out, "wb")
    pcap.write(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, LINKTYPE_CAN_SOCKETCAN))
    log = open(os.path.splitext(out)[0] + ".log", "w") if a.log else None
    print(f"recording {a.bitrate // 1000} kbit/s, {mode.lower().replace('_', '-')}, to {out}"
          f"{' and ' + log.name if log else ''}. Ctrl-C to stop.")

    rec = Recorder(pcap, log, hz)
    reason, failed, offline, went_offline = None, False, False, None
    t_start = t_show = last_k = time.time()
    shown = 0
    try:
        while not stop_request and (a.seconds is None or time.time() - t_start < a.seconds):
            buf = rec.feed(buf + s.read(s.in_waiting or 1))
            if rec.offline is not None:
                went_offline, failed = rec.offline, True
                break
            now = time.time()
            if now - last_k >= KEEPALIVE:
                try_write(s, b"K\n")
                last_k = now
            if now - t_show >= 1:
                top = ", ".join(f"{k} {v}" for k, v in sorted(rec.ids.items(), key=lambda kv: -kv[1])[:4])
                print(f"\r{now - t_start:6.0f} s  {rec.frames} frames ({(rec.frames - shown) / (now - t_show):.0f}/s)"
                      f"  errors {rec.errors}  missed {rec.missed}  {top}   ", end="", flush=True)
                t_show, shown = now, rec.frames
        if stop_request:
            reason = stop_request[0]
    except OSError as e:                  # serial.SerialException is one too
        lost = isinstance(e, serial.SerialException) or e.errno in (errno.EIO, errno.ENXIO, errno.ENODEV)
        reason, failed = (f"Stopped: lost the CANPico ({e})." if lost else f"Stopped: {e}."), True
    finally:
        for sig in signals:
            signal.signal(sig, signal.SIG_IGN)       # a second Ctrl-C mustn't cut the stop short
        try:
            offline = finish(s, rec, buf)
        except (serial.SerialException, OSError):
            offline = False
        finally:
            s.close()
            rec.close()
            pcap.close()
            if log:
                log.close()
            for sig, h in before.items():
                signal.signal(sig, h)

    if went_offline == "quiet":
        reason = (f"Stopped: the CANPico went offline by itself: it heard nothing from the laptop for "
                  f"{QUIET_MS // 1000} s.")
    elif went_offline is not None:
        reason = "Stopped: the recorder on the CANPico stopped" + (f" ({rec.other[-1]})." if rec.other else ".")
    print(f"\n\n{rec.frames} frames in {time.time() - t_start:.1f} s written to {out}")
    for k, v in sorted(rec.ids.items(), key=lambda kv: -kv[1]):
        print(f"  {k:>18}  {v}")
    if rec.errors:
        print(f"  error events: {rec.errors} ({', '.join(f'{k} {v}' for k, v in rec.err_kinds.items())})")
    if rec.missed:
        print("  MISSED: this recording is incomplete. Each place is marked: an RX-overflow error frame "
              "in the pcap" + (", a comment in the log." if log else "."))
    if rec.overflows:
        times = "once" if rec.overflows == 1 else f"{rec.overflows} times"
        print(f"  the CANPico's receive queue was full {times}: {rec.missed_frames} frames "
              f"and {rec.missed_errors} error events lost")
    if rec.usb_lost or rec.damaged:
        print(f"  lost between the CANPico and the laptop: {rec.usb_lost} records (frames or error "
              f"events), {rec.damaged} damaged lines")
    if rec.unknown:
        print(f"  {rec.unknown} records of a kind this script doesn't know were left out")
    if rec.status:
        print(f"  CANPico at the end: {rec.status}")
    if reason:
        print(reason)
    if offline:
        print("The CANPico is offline.")
    else:
        failed = True
        print(f"The CANPico didn't confirm it's offline. It goes offline by itself {QUIET_MS // 1000} s after "
              "the laptop stops writing to it; to be sure, unplug its USB.")
    print("A capture of your car is private: keep it off GitHub and out of the repositories.")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
