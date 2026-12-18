"""The recorder: a program on the CANPico that sends on everything it receives, and the laptop
side that turns its lines into a pcap and an optional candump log, counting what was lost (#1, #9,
#16). Listen-only unless asked; the bench beacon transmits, so it's bench only.

record() runs a whole recording and reports through events: Started once the board is recording
and the files are open, then Progress once a second. It returns a Result.
"""
from __future__ import annotations

import errno
import os
import time
from dataclasses import dataclass

import serial

from .board import KEEPALIVE, PROFILES, QUIET_MS, Board
from .files import (CAN_EFF_FLAG, CAN_ERR_CRTL, CAN_ERR_CRTL_RX_OVERFLOW, CAN_ERR_FLAG, CAN_RTR_FLAG,
                    PCAP_HEADER, candump_line, pcap_record)
from .stopping import Stop

RECORD = 19          # bytes in one record of the CANPico's recv(as_bytes=True)
CALLS = 10           # recv(as_bytes=True) gives at most 13 records a call: up to 130 records a line
MODES = {"listen": "LISTEN_ONLY", "ack": "ACK_ONLY"}   # the controller's modes; NORMAL with the beacon

# Runs on the CANPico. Lines out:
#   READY hz | B <number of its first record> <records, hex> | S <records so far> <status> | OFFLINE why
# Lines in: K (keep-alive), END. Output goes through sys.stdout.buffer: the text stream sends
# each character in its own USB packet, about 12 KB/s against about 110 KB/s (#9).
CODE = r"""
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

FRAME_RECORD, OVERFLOW_RECORD, ERROR_RECORD = 1, 2, 3
# The error record's details are the controller's BDIAG1 register: which bit means which error.
ERROR_BITS = (("ack", 18), ("bit0", 16), ("bit1", 17), ("crc", 21), ("form", 19), ("stuff", 20),
              ("bus-off", 23))


def code(profile, mode, beacon):
    """The recorder for the board: profile one of PROFILES' values, mode one of the controller's."""
    return CODE.format(profile=profile, mode=mode, beacon="True" if beacon else "False",
                       calls=CALLS, quiet_ms=QUIET_MS)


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
                self.log.write(candump_line(t, cid, ext, rtr, dlc, data))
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
        self.pcap.write(pcap_record(t, word, dlc, data))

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



@dataclass
class Started:
    """The recorder is running and the files are open."""
    bitrate: int
    mode: str              # the controller's: LISTEN_ONLY, ACK_ONLY, or NORMAL with the beacon
    pcap: str
    log: str | None


@dataclass
class Progress:
    """Once a second while recording."""
    elapsed: float         # seconds since the recording started
    frames: int
    rate: float            # frames a second since the last Progress
    errors: int            # error events
    missed: int            # frames, or records that may have been frames, not in the recording
    busiest: list          # the four busiest IDs: (ID as text, frames)


@dataclass
class Result:
    recorder: Recorder     # the counts
    elapsed: float
    reason: str | None     # why it stopped, for people; None when it ran its time
    failed: bool           # stopped by a fault, or the CANPico didn't confirm it's offline
    offline: bool          # the CANPico said it's offline
    pcap: str
    log: str | None


def record(port, pcap_path, *, bitrate=500000, mode="listen", beacon=False, log=False, seconds=None,
           stop=None, on_event=None):
    """Record from the CANPico at port into pcap_path, and with log=True a candump log beside it,
    until seconds have passed, stop is requested, or the board stops. mode is listen or ack;
    beacon=True also transmits the bench beacon (BENCH ONLY). Raises BoardError if the CANPico
    can't be opened or started, and OSError if a file can't be written (the board stopped first)."""
    if stop is None:
        stop = Stop()
    emit = on_event or (lambda event: None)
    ctl_mode = "NORMAL" if beacon else MODES[mode]
    board = Board(port)
    words, rest = board.start(code(PROFILES[bitrate], ctl_mode, beacon), "recorder")
    pcap = logf = None
    try:
        pcap = open(pcap_path, "wb")
        pcap.write(PCAP_HEADER)
        logf = open(os.path.splitext(pcap_path)[0] + ".log", "w") if log else None
    except OSError:
        if pcap:
            pcap.close()
        board.abort()
        raise
    log_path = logf.name if logf else None
    rec = Recorder(pcap, logf, int(words[0]))
    pending = [rest]

    def feed(data):
        pending[0] = rec.feed(pending[0] + data)

    emit(Started(bitrate, ctl_mode, pcap_path, log_path))
    reason, failed, went_offline = None, False, None
    t_start = t_show = last_k = time.time()
    shown = 0
    try:
        while not stop.requested and (seconds is None or time.time() - t_start < seconds):
            feed(board.read())
            if rec.offline is not None:
                went_offline, failed = rec.offline, True
                break
            now = time.time()
            if now - last_k >= KEEPALIVE:
                board.write_now(b"K\n")
                last_k = now
            if now - t_show >= 1:
                busiest = sorted(rec.ids.items(), key=lambda kv: -kv[1])[:4]
                emit(Progress(now - t_start, rec.frames, (rec.frames - shown) / (now - t_show), rec.errors,
                              rec.missed, busiest))
                t_show, shown = now, rec.frames
        if stop.requested:
            reason = stop.reason + "."
    except OSError as e:                  # serial.SerialException is one too
        lost = isinstance(e, serial.SerialException) or e.errno in (errno.EIO, errno.ENXIO, errno.ENODEV)
        reason, failed = (f"Stopped: lost the CANPico ({e})." if lost else f"Stopped: {e}."), True
    finally:
        try:
            offline = board.finish(feed, lambda: rec.offline is not None, linger=0.2)
        finally:
            try:
                rec.close()
            finally:
                pcap.close()
                if logf:
                    logf.close()
    if went_offline == "quiet":
        reason = (f"Stopped: the CANPico went offline by itself: it heard nothing from the laptop for "
                  f"{QUIET_MS // 1000} s.")
    elif went_offline is not None:
        reason = "Stopped: the recorder on the CANPico stopped" + (f" ({rec.other[-1]})." if rec.other else ".")
    return Result(rec, time.time() - t_start, reason, failed or not offline, offline, pcap_path, log_path)
