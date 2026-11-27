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

A capture of your car is private vehicle data (it includes the ECU's ID string in
Easimap's identify reply): keep it off GitHub and out of the repositories.

Needs Python 3.8+ and pyserial.
"""
import argparse
import glob
import os
import struct
import sys
import time

import serial

PROFILES = {125000: "BITRATE_125K_75", 250000: "BITRATE_250K_75", 500000: "BITRATE_500K_75",
            1000000: "BITRATE_1M_75"}

# Runs on the CANPico. Lines out:  READY hz | F ts id ext rtr datahex | E ts flags | S n status | OFFLINE
PICO_CODE = r"""
from rp2 import CAN, CANFrame, CANID, CANError
import sys, utime, ubinascii
c = CAN(profile=CAN.{profile}, mode=CAN.{mode})
beacon = {beacon}
bf = [CANFrame(CANID(0x0CBB0001, extended=True), data=bytes([r, 0x50, 0, 0, 0x39, 0, 0x90, 0x47]))
      for r in (0xFF, 0xFF, 4, 3, 2, 1)] if beacon else []
w = sys.stdout.write
hexl = ubinascii.hexlify
n = 0
bi = 0
nxt = utime.ticks_ms()
st = nxt
w('READY %d\n' % c.get_time_hz())
try:
    while True:
        for f in c.recv():
            if isinstance(f, CANError):
                w('E %d %d%d%d%d%d%d%d\n' % (f.get_timestamp(), f.is_ack_error(), f.is_bit0_error(),
                  f.is_bit1_error(), f.is_crc_error(), f.is_form_error(), f.is_stuff_error(), f.is_bus_off()))
            else:
                w('F %d %x %d %d %s\n' % (f.get_timestamp(), f.get_arbitration_id(), 1 if f.is_extended() else 0,
                  1 if f.is_remote() else 0, hexl(f.get_data()).decode()))
                n += 1
        now = utime.ticks_ms()
        if beacon and utime.ticks_diff(now, nxt) >= 0:
            if c.get_send_space() > 0:
                c.send_frame(bf[bi % 6])
                bi += 1
            nxt = utime.ticks_add(nxt, 10)
        if utime.ticks_diff(now, st) >= 1000:
            st = now
            w('S %d %s\n' % (n, c))
finally:
    c = CAN(mode=CAN.OFFLINE)
    w('OFFLINE\n')
"""

CAN_EFF_FLAG = 0x80000000
CAN_RTR_FLAG = 0x40000000
LINKTYPE_CAN_SOCKETCAN = 227
ERROR_NAMES = ("ack", "bit0", "bit1", "crc", "form", "stuff", "bus-off")


def find_port():
    ports = sorted(glob.glob("/dev/serial/by-id/*MicroPython*-if00"))
    if not ports:
        sys.exit("No CANPico found (looked for /dev/serial/by-id/*MicroPython*-if00). Use --port.")
    return ports[0]


def start(port, profile, mode, beacon):
    s = serial.Serial(port, 115200, timeout=0.05, write_timeout=3)
    s.write(b"\x03\x03")
    time.sleep(0.3)
    s.read(65536)
    s.write(b"\x01")                     # raw REPL
    time.sleep(0.3)
    s.read(65536)
    code = PICO_CODE.format(profile=profile, mode=mode, beacon="True" if beacon else "False")
    s.write(code.encode() + b"\x04")
    buf = b""
    end = time.time() + 5
    while b"READY" not in buf and time.time() < end:
        buf += s.read(256)
    if b"READY" not in buf:
        s.close()
        sys.exit("The CANPico didn't start the recorder: " + buf.decode("utf-8", "replace")[-300:])
    rest = buf[buf.index(b"READY"):]
    line, _, rest = rest.partition(b"\n")
    hz = int(line.split()[1])
    return s, hz, rest


def stop(s):
    try:
        s.write(b"\x03")
        end = time.time() + 3
        buf = b""
        while time.time() < end and b"OFFLINE" not in buf:
            buf += s.read(1024)
        s.write(b"\x02")                 # back to the normal REPL
    finally:
        s.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-o", "--out", help="pcap file (default canpico-YYYYMMDD-HHMMSS.pcap here)")
    ap.add_argument("--port", help="the CANPico's serial port (default: found automatically)")
    ap.add_argument("--bitrate", type=int, default=500000, choices=sorted(PROFILES))
    ap.add_argument("--mode", choices=("listen", "ack"), default="listen")
    ap.add_argument("--seconds", type=float, help="stop after this long (default: until Ctrl-C)")
    ap.add_argument("--log", action="store_true", help="also write a candump-style .log next to the pcap")
    ap.add_argument("--bench-beacon", action="store_true",
                    help="BENCH ONLY: send a frame on 0x0CBB0001 every 10 ms so a dash has traffic")
    a = ap.parse_args()

    if a.bench_beacon:
        print("*** BENCH ONLY: --bench-beacon TRANSMITS on the bus. Never use it on the car. ***")
        mode = "NORMAL"
    else:
        mode = {"listen": "LISTEN_ONLY", "ack": "ACK_ONLY"}[a.mode]
    out = a.out or time.strftime("canpico-%Y%m%d-%H%M%S.pcap")
    port = a.port or find_port()

    s, hz, pending = start(port, PROFILES[a.bitrate], mode, a.bench_beacon)
    pcap = open(out, "wb")
    pcap.write(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, LINKTYPE_CAN_SOCKETCAN))
    log = open(os.path.splitext(out)[0] + ".log", "w") if a.log else None
    print(f"recording {a.bitrate // 1000} kbit/s, {mode.lower().replace('_', '-')}, to {out}"
          f"{' and ' + log.name if log else ''}. Ctrl-C to stop.")

    t_host0 = None
    pico0 = last_raw = 0
    wrap = 0
    frames = errors = 0
    ids = {}
    err_kinds = {}
    status = ""
    t_start = time.time()
    t_show = t_start
    shown = 0
    buf = pending
    try:
        while a.seconds is None or time.time() - t_start < a.seconds:
            buf += s.read(s.in_waiting or 1)
            while b"\n" in buf:
                raw, _, buf = buf.partition(b"\n")
                p = raw.decode("utf-8", "replace").split()
                if not p:
                    continue
                if p[0] in ("F", "E") and len(p) >= 3:
                    ts = int(p[1])
                    if t_host0 is None:
                        t_host0, pico0, last_raw = time.time(), ts, ts
                    if ts < last_raw and last_raw - ts > 1 << 31:   # the 32-bit microsecond counter wrapped
                        wrap += 1 << 32
                    last_raw = ts
                    t = t_host0 + (ts + wrap - pico0) / hz
                    if p[0] == "E":
                        errors += 1
                        for name, bit in zip(ERROR_NAMES, p[2]):
                            if bit == "1":
                                err_kinds[name] = err_kinds.get(name, 0) + 1
                        continue
                    if len(p) < 5:
                        continue
                    cid, ext, rtr = int(p[2], 16), p[3] == "1", p[4] == "1"
                    data = bytes.fromhex(p[5]) if len(p) > 5 else b""
                    word = cid | (CAN_EFF_FLAG if ext else 0) | (CAN_RTR_FLAG if rtr else 0)
                    rec = struct.pack(">IB3x", word, len(data)) + data.ljust(8, b"\0")
                    sec = int(t)
                    pcap.write(struct.pack("<IIII", sec, int((t - sec) * 1e6), len(rec), len(rec)) + rec)
                    if log:
                        idtxt = f"{cid:08X}" if ext else f"{cid:03X}"
                        log.write(f"({t:.6f}) can0 {idtxt}#{'R' if rtr else data.hex().upper()}\n")
                    frames += 1
                    key = f"0x{cid:X}" + ("" if ext else " (11-bit)")
                    ids[key] = ids.get(key, 0) + 1
                elif p[0] == "S":
                    status = " ".join(p[2:])
            now = time.time()
            if now - t_show >= 1:
                top = ", ".join(f"{k} {v}" for k, v in sorted(ids.items(), key=lambda kv: -kv[1])[:4])
                print(f"\r{now - t_start:6.0f} s  {frames} frames ({(frames - shown) / (now - t_show):.0f}/s)"
                      f"  errors {errors}  {top}   ", end="", flush=True)
                t_show, shown = now, frames
    except KeyboardInterrupt:
        pass
    finally:
        stop(s)
        pcap.close()
        if log:
            log.close()
    print(f"\n\n{frames} frames in {time.time() - t_start:.1f} s written to {out}")
    for k, v in sorted(ids.items(), key=lambda kv: -kv[1]):
        print(f"  {k:>18}  {v}")
    if errors:
        print(f"  error events: {errors} ({', '.join(f'{k} {v}' for k, v in err_kinds.items())})")
    if status:
        print(f"  CANPico at the end: {status}")
    print("A capture of your car is private: keep it off GitHub and out of the repositories.")


if __name__ == "__main__":
    main()
