"""The simulated ECU (CAP-15, #26; moved here from caterham-can-node's tools/ecu_sim.py, ADR 0003):
a CANPico that sends a car's broadcast and answers read requests as the ECU does. BENCH ONLY: it
transmits on the ECU's own IDs.

The board keeps the broadcast's timing itself (rows 1 to 4 in 10 ms slots of an 80 ms cycle) from
rows the laptop updates, and answers requests on 0x0CBE1101 on 0x0CBE0111 from a memory map the
laptop updates, ISO-TP with no flow control, after a settable delay, leaving a settable share
unanswered. It goes offline at once if another ECU's traffic appears (the car guard, as in the
replayer), and by itself 2 s after the laptop goes quiet.

simulate() runs one; update(t) gives the rows and memory at t seconds (Drive.update gives a
made-up drive's).
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass

import serial

from . import boundary, ecu
from .board import KEEPALIVE, PROFILES, QUIET_MS, Board
from .safety import ECU_SEEN
from .stopping import Stop

WARNING = "*** BENCH ONLY: the simulated ECU TRANSMITS on the ECU's IDs. Never connect the CANPico to a car for this. ***"

# The variables the node polls (caterham-can-node's firmware/esp32/main/mbe_poll.c, MBE_9A4_VARS):
# name, page, LSB address, bytes, scale min, max. tests/test_simulator.py keeps it to the node's
# table when the node's clone is beside this one.
VARS = [
    ("RT_ENGINESPEED", 0xF8, 0x7C, 2, 0, 65535),
    ("RT_COOLANTTEMP1(LIM)", 0xF8, 0x44, 2, -30, 130),
    ("RT_AIRTEMP1(LIM)", 0xF8, 0x36, 2, -30, 130),
    ("RT_BATTERYVOLTAGE(LIM)", 0xF8, 0x9E, 2, 0, 20),
    ("RT_THROTTLEANGLE1(LIM)", 0xF8, 0x60, 2, 0, 5),
    ("RT_THROTTLESITE1", 0xF8, 0x64, 1, 0, 16),
    ("RT_CURRENTLAMBDAA", 0xF8, 0xA4, 1, 0, 2.55),
    ("RT_IGNITIONADVANCEBANK1", 0x12, 0x66, 2, 80, -40),
    ("RT_INJECTIONTIMEA", 0xFA, 0x64, 2, 0, 105),
    ("RT_DUTYCYCLEA", 0xFA, 0x6C, 1, 0, 100),
    ("RT_GEARNAME", 0xF9, 0x8F, 1, 0, 255),        # a code, not scaled
    ("RT_GEARVOLTAGE", 0xF9, 0x8E, 1, 0, 5),
    ("RT_FUELPRESS(PSI)", 0x11, 0xB2, 2, 0, 963),   # the 620R's fuel pressure
    ("RT_FUELPRESS(VOLTS)", 0x19, 0x52, 2, 0, 5),
    ("RT_FUELPRESSWARNLIGHT", 0xFD, 0x4C, 1, 0, 255),  # a byte: bit 6 clear, the light on
    ("RT_THROTTLEANGLE1(RAW)", 0xF8, 0x30, 2, 0, 5),
    ("RT_THROTTLEANGLEINCREASING", 0xF8, 0x50, 2, 0, 5),
    ("RT_TPSFUEL+TRIMBANK1", 0xF8, 0x5A, 2, 0, 105),
    ("RT_TPSVSSPEEDIGN+TRIM1", 0xF8, 0x5C, 2, 80, -40),
    ("RT_TARGET_IDLESPEED", 0xF9, 0x98, 2, 0, 65535),
    ("RT_STEPPER_POSITION", 0xF9, 0xA3, 1, 0, 255),
    ("RT_DECELFUELCOMP", 0xF9, 0xC0, 1, 0, -100),
    ("RT_ACCELFUELCOMP", 0xFA, 0x6A, 1, 0, 300),
]
RAW_VARS = {"RT_GEARNAME", "RT_GEARVOLTAGE", "RT_FUELPRESSWARNLIGHT"}   # given as the byte itself

# Runs on the CANPico and, unchanged, in the host tests: plain Python that MicroPython runs too.
SHARED = r"""
def isotp_feed(st, d):
    # One request frame into st = [buf, want, next_sn, active]. Returns the whole message, or None.
    if not d:
        return None
    k = d[0] >> 4
    if k == 0:
        n = d[0] & 15
        st[3] = False
        return bytes(d[1:1 + n]) if 1 <= n <= 7 else None
    if k == 1 and len(d) >= 2:
        st[0] = bytearray(d[2:8])
        st[1] = ((d[0] & 15) << 8) | d[1]
        st[2] = 1
        st[3] = True
        return None
    if k == 2 and st[3]:
        if (d[0] & 15) != st[2]:
            st[3] = False
            return None
        st[0].extend(d[1:1 + min(7, st[1] - len(st[0]))])
        st[2] = (st[2] + 1) & 15
        if len(st[0]) >= st[1]:
            st[3] = False
            return bytes(st[0])
    return None

def reply_frames(mem, msg, cut=0):
    # A read request's answer as 8-byte frames, or [] if msg isn't a read request. cut: the last
    # bytes left out (a fault), never the 0x81.
    if len(msg) < 7 or msg[0] != 1 or msg[1] or msg[2] or msg[3] or msg[4]:
        return []
    page = msg[5]
    p = bytes([0x81]) + bytes([mem.get((page << 8) | a, 0) for a in msg[6:]])
    if cut:
        p = p[:max(1, len(p) - cut)]
    if len(p) <= 7:
        return [bytes([len(p)]) + p + bytes(7 - len(p))]
    out = [bytes([0x10 | (len(p) >> 8), len(p) & 255]) + p[:6]]
    i, sn = 6, 1
    while i < len(p):
        c = p[i:i + 7]
        out.append(bytes([0x20 | sn]) + c + bytes(7 - len(c)))
        i += 7
        sn = (sn + 1) & 15
    return out

def record(cid, ext, d):
    # A frame as the 19-byte record CANFrame.from_bytes takes (canpico/replayer.py).
    wd = (1 << 29 | cid) if ext else cid << 18
    return bytes([0, len(d), 0, 0, 0, 0, 0, wd >> 24 & 255, wd >> 16 & 255, wd >> 8 & 255, wd & 255]) + bytes(d) + bytes(8 - len(d))
"""
assert "{" not in SHARED and "}" not in SHARED          # CODE goes through str.format

# Runs on the CANPico. Reading a line or writing the status over USB can take the board over 10 ms,
# so it does both only while the next row is at least USB_MS away: in the 50 ms gap after row 4.
# Each row's frame is built when the row arrives, and the garbage is collected in the gap too, so
# neither pauses a cycle. Answers go out at once, whenever a request arrives. Lines in:  R <row> <hex of 8 bytes> (a broadcast row), M <hex of page,
# address, byte triples> (memory), C <delay ms> <unanswered %> (the replies), T <id hex> <1|0>
# <hex> (one frame now), F <fault> <ms> [<value>...] (a fault, canpico/faults.py, ended by the board
# itself), K (keep-alive), END.  Lines out:  READY, S <sent> <skipped> <answered> <unanswered>
# <dropped> <gap max us> <gap mean us> <held> <faults> <fault or -> <status> every 0.5 s, with
# canpico/boundary.py's H and X lines (what it heard from other nodes) when there are new ones,
# OFFLINE end|quiet|ecu. Held: frames a fault kept back (rows, answers, one-off frames).
# Counting (CAP-20, #38, for ./endtoend): row 1's engine speed (bytes 2 and 3) is 1, 2, 3, ... on
# the board, one step for each row 1 sent with no fault under way; each status write then starts
# with Q <the board's µs> and ends with V <count> <µs when it was sent> for each, through
# sys.stdout.buffer (about ten times faster than text: the V lines would otherwise cost the gap).
# The µs wrap at 2**30, as utime.ticks_us() does.
CODE = r"""
from rp2 import CAN, CANFrame
import gc, sys, utime, ubinascii, uselect
""" + SHARED + boundary.HEARD + r"""
PROF = CAN.{profile}
c = CAN(profile=PROF, mode=CAN.NORMAL)
REQ = 0x0CBE1101
RESP = 0x0CBE0111
BID = {bid}
BEXT = {bext}
rows = {{}}
raw = {{}}
mem = {{}}
st = [bytearray(), 0, 0, False]
delay = {delay}
share = {share}
acc = 0
pend = []
sent = skipped = answered = unanswered = dropped = held = faults = 0
fk = ''
fv = fend = 0
uf = None
gl = None
gmax = gsum = gn = 0
hz = c.get_time_hz()
pl = uselect.poll()
pl.register(sys.stdin, uselect.POLLIN)
w = sys.stdout.write
cq = {count}
cnt = 1
cl = []
rd = sys.stdin.readline
why = 'end'
slot = 0
last = t1 = ts = utime.ticks_ms()

def free():
    # ms until the next row is due: the next slot of rows 1 to 4, counted from the last slot's time
    n = slot if slot < 4 else 8
    return (n - slot + 1) * 10 - utime.ticks_diff(utime.ticks_ms(), ts)

def fault_end():
    # the controller back as it was, after a fault that changed its mode or bitrate
    global c, fk
    if fk == 'silent' or fk == 'noack' or fk == 'bitrate':
        c = CAN(profile=PROF, mode=CAN.NORMAL)
    fk = ''

def status():
    global cl
    s = ('S %d %d %d %d %d %d %d %d %d %s %s\n' % (sent, skipped, answered, unanswered, dropped, gmax, gsum // gn if gn else 0,
                                               held, faults, fk or '-', c) + htext())
    if cq:
        v = ''.join(['V %d %d\n' % x for x in cl])
        cl = []
        sys.stdout.buffer.write(('Q %d\n' % utime.ticks_us() + s + v).encode())
    else:
        w(s)

w('READY\n')
try:
    while True:
        now = utime.ticks_ms()
        if fk and utime.ticks_diff(now, fend) >= 0:
            fault_end()
        late = utime.ticks_diff(now, ts)
        if late >= 10:
            ts = utime.ticks_add(ts, 10)
            if late >= 40:
                ts = now
            if slot < 4:
                r = 4 - slot if fk == 'order' else slot + 1
                f = rows.get(r)
                if f and (fk == 'silent' or fk == 'noack'):
                    held += 1
                elif f:
                    if fk == 'short' or fk == 'zeros' or fk == 'ones':
                        d = raw[r]
                        d = d[:fv] if fk == 'short' else d[:1] + (b'\x00' if fk == 'zeros' else b'\xff') * (len(d) - 1)
                        f = CANFrame.from_bytes(record(BID, BEXT, d))
                    elif cq and r == 1 and not fk:
                        d = raw[1]
                        f = CANFrame.from_bytes(record(BID, BEXT, d[:2] + bytes([cnt & 255, cnt >> 8]) + d[4:]))
                    if c.get_send_space(fifo=True) > 0:
                        c.send_frames(f, fifo=True)
                        sent += 1
                        if cq and r == 1 and not fk:
                            cl.append((cnt, utime.ticks_us()))
                            cnt = cnt + 1 if cnt < 65535 else 1
                    else:
                        skipped += 1
                if slot == 3:
                    gc.collect()          # in the 50 ms gap, so it never pauses a cycle
            elif fk == 'unknown':         # the gap's four slots
                if c.get_send_space(fifo=True) > 0:
                    c.send_frames(uf, fifo=True)
                    sent += 1
                else:
                    skipped += 1
            slot = (slot + 1) & 7
        for k in range(4):
            b = c.recv(as_bytes=True)
            i = 0
            while i + 19 <= len(b):
                if b[i] & 0x7F == 1:
                    wd = b[i + 7] << 24 | b[i + 8] << 16 | b[i + 9] << 8 | b[i + 10]
                    if wd >> 29 & 1:
                        n = wd & 0x1FFFFFFF
                        if n == REQ:
                            d = b[i + 11:i + 11 + min(b[i + 5], 8)]
                            t = b[i + 1] << 24 | b[i + 2] << 16 | b[i + 3] << 8 | b[i + 4]
                            kd = d[0] >> 4 if d else 0
                            if kd == 2 and gl is not None:
                                g = ((t - gl) & 0xFFFFFFFF) * 1000000 // hz
                                gmax = max(gmax, g)
                                gsum += g
                                gn += 1
                            gl = t if kd in (1, 2) else None
                            msg = isotp_feed(st, d)
                            fr = reply_frames(mem, msg, fv if fk == 'cut' else 0) if msg is not None else []
                            if fr and (fk == 'silent' or fk == 'noack' or fk == 'missing'):
                                held += 1
                            elif fr:
                                acc += share
                                if acc >= 100:
                                    acc -= 100
                                    unanswered += 1
                                else:
                                    blk = b''.join([record(RESP, True, x) for x in fr])
                                    dl = fv if fk == 'late' else delay
                                    if dl:
                                        pend.append((utime.ticks_add(utime.ticks_ms(), dl), blk, len(fr)))
                                    elif c.get_send_space(fifo=True) >= len(fr):
                                        c.send_frames(CANFrame.from_bytes(blk), fifo=True)
                                        answered += 1
                                    else:
                                        dropped += 1
                            heard(n, True, d)     # after the answer: it costs the board about 0.4 ms
                        elif n == 0x0CBB0001 or n == 0x0CBE0111 or n == 0x32E:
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
        while pend and utime.ticks_diff(utime.ticks_ms(), pend[0][0]) >= 0:
            due, blk, nf = pend.pop(0)
            if fk == 'silent' or fk == 'noack':
                held += 1
            elif c.get_send_space(fifo=True) >= nf:
                c.send_frames(CANFrame.from_bytes(blk), fifo=True)
                answered += 1
            else:
                dropped += 1
        now = utime.ticks_ms()
        if utime.ticks_diff(now, t1) >= 500 and free() >= {usb_ms}:     # first, so lines can't starve it
            t1 = now
            status()
        k = 0
        if free() < {usb_ms}:
            utime.sleep_ms(1)
        while k < 4 and free() >= {usb_ms} and pl.poll(1 if k == 0 else 0):
            k += 1
            line = rd()
            last = utime.ticks_ms()
            p = line[:1]
            if p == 'R':
                q = line.split()
                raw[int(q[1])] = ubinascii.unhexlify(q[2])
                rows[int(q[1])] = CANFrame.from_bytes(record(BID, BEXT, raw[int(q[1])]))
            elif p == 'M':
                m = ubinascii.unhexlify(line[2:].strip())
                for j in range(0, len(m) - 2, 3):
                    mem[(m[j] << 8) | m[j + 1]] = m[j + 2]
            elif p == 'C':
                q = line.split()
                delay, share = int(q[1]), int(q[2])
            elif p == 'F':
                q = line.split()
                fault_end()
                fk = q[1]
                fend = utime.ticks_add(utime.ticks_ms(), int(q[2]))
                fv = int(q[3]) if fk == 'short' or fk == 'late' or fk == 'cut' else 0
                if fk == 'silent':
                    c = CAN(profile=PROF, mode=CAN.ACK_ONLY)
                elif fk == 'noack':
                    c = CAN(profile=PROF, mode=CAN.LISTEN_ONLY)
                elif fk == 'bitrate':
                    c = CAN(profile=getattr(CAN, q[3]), mode=CAN.NORMAL)
                elif fk == 'unknown':
                    uf = CANFrame.from_bytes(record(int(q[3], 16), q[4] == '1', ubinascii.unhexlify(q[5])))
                faults += 1
            elif p == 'T':
                q = line.split()
                if fk == 'silent' or fk == 'noack':
                    held += 1
                elif c.get_send_space(fifo=True) > 0:
                    c.send_frames(CANFrame.from_bytes(record(int(q[1], 16), q[2] == '1', ubinascii.unhexlify(q[3]))), fifo=True)
                    sent += 1
                else:
                    skipped += 1
            elif not line or line[:3] == 'END':
                raise KeyboardInterrupt
        now = utime.ticks_ms()
        if utime.ticks_diff(now, last) >= {quiet_ms}:
            why = 'quiet'
            break
except KeyboardInterrupt:
    pass
finally:
    status()
    c = CAN(mode=CAN.OFFLINE)
    w('OFFLINE %s\n' % why)
"""

NO_ROOM_LIMIT = 6.0        # seconds of broadcast frames skipped with none sent: nothing acknowledges
USB_MS = 15                # lines and the status only when the next row is at least this far off (bench:
                           # reading a line took up to 11.4 ms, writing the status up to 12.8 ms)
M_PER_LINE = 20            # memory bytes a line: reading one costs the board about 0.7 ms + 16 µs a character


def code(profile, bitrate=500000, delay_ms=0, unanswered=0, broadcast_id=None, count=False):
    """The program for the board: profile an ecu.Profile (its broadcast ID and format), unless
    broadcast_id gives (id, extended) instead (a bench without the display: never the ECU's).
    count: row 1's engine speed counted on the board, with the time of each (./endtoend)."""
    bid, bext = broadcast_id if broadcast_id else (profile.id, profile.ext)
    return CODE.format(profile=PROFILES[bitrate], bid=f"0x{bid:X}", bext="True" if bext else "False",
                       delay=int(delay_ms), share=int(unanswered), quiet_ms=QUIET_MS, usb_ms=USB_MS,
                       count=1 if count else 0)


def scale_raw(value, nbytes, lo, hi):
    full = 2 ** (8 * nbytes) - 1
    raw = round((value - lo) * full / (hi - lo))
    return max(0, min(full, raw))


def memory_for(values):
    """The memory map {(page << 8) | address: byte} of values {VARS name: number}, little-endian;
    RAW_VARS are the byte itself. Names not given are left out."""
    mem = {}
    for name, page, lsb, nbytes, lo, hi in VARS:
        if name not in values:
            continue
        v = values[name]
        raw = max(0, min(255, int(round(v)))) if name in RAW_VARS else scale_raw(v, nbytes, lo, hi)
        for b in range(nbytes):
            mem[(page << 8) | (lsb + b)] = (raw >> (8 * b)) & 0xFF
    return mem


def rows_for(profile, values):
    """The broadcast rows {row: 8 bytes} of values {the profile's value names: number}."""
    return {r: profile.row(r, values) for r in profile.rows}


# The made-up drive, in engineering units: the broadcast's values by their names in ecu.py, and
# the polled ones by their RT_ names.
BROADCAST_TO_POLLED = {
    "Engine speed": ("RT_ENGINESPEED",), "Coolant temperature": ("RT_COOLANTTEMP1(LIM)",),
    "Air temperature": ("RT_AIRTEMP1(LIM)",), "Supply voltage": ("RT_BATTERYVOLTAGE(LIM)",),
    "Throttle sensor": ("RT_THROTTLEANGLE1(LIM)", "RT_THROTTLEANGLE1(RAW)", "RT_THROTTLEANGLEINCREASING"),
    "Throttle site": ("RT_THROTTLESITE1",), "Ignition advance": ("RT_IGNITIONADVANCEBANK1",),
    "Injection time": ("RT_INJECTIONTIMEA",),
}
HELD = {"Engine speed": 900.0, "Coolant temperature": 85.0, "Air temperature": 22.0, "Supply voltage": 14.0,
        "Throttle sensor": 0.6, "Throttle site": 0.0, "Ignition advance": 12.0, "Injection time": 2.4,
        "Lambda": 1.0}


def polled(values):
    """The polled variables {RT_ name: number} from engineering values (HELD's names)."""
    out = {}
    for name, rt in BROADCAST_TO_POLLED.items():
        if name in values:
            for r in rt:
                out[r] = values[name]
    if "Lambda" in values:
        out["RT_CURRENTLAMBDAA"] = values["Lambda"]
    if "Engine speed" in values and "Injection time" in values:
        out["RT_DUTYCYCLEA"] = min(100.0, values["Injection time"] * values["Engine speed"] / 1200)
    out.setdefault("RT_TARGET_IDLESPEED", 900)
    out.setdefault("RT_FUELPRESS(PSI)", 58)
    out.setdefault("RT_FUELPRESS(VOLTS)", 0.5 + 4 * 58 / 100)
    out.setdefault("RT_FUELPRESSWARNLIGHT", 0x40)
    return out


class Drive:
    """A made-up drive, round and round every 60 s: idle, a pull to 6,500 rpm, a lift, a cruise.
    The coolant warms from 60 °C to 88 °C over the first 2 minutes."""
    PERIOD = 60.0

    def values(self, t):
        p = t % self.PERIOD
        if p < 15:
            rpm, thr = 900 + 30 * math.sin(p * 3), 0.0
        elif p < 25:
            f = (p - 15) / 10
            rpm, thr = 1500 + 5000 * f, 1.0
        elif p < 30:
            f = (p - 25) / 5
            rpm, thr = 6500 - 3500 * f, 0.0
        else:
            rpm, thr = 3000 + 400 * math.sin((p - 30) / 3), 0.3
        tps = 0.6 + thr * (4.6 - 0.6)
        return {
            "Engine speed": rpm, "Coolant temperature": min(88.0, 60 + 28 * t / 120), "Air temperature": 22.0,
            "Supply voltage": 13.6 if rpm < 1000 else 14.1, "Throttle sensor": tps, "Throttle site": thr * 15,
            "Ignition advance": 12.0 if rpm < 1200 else 9 + 27 * min(rpm / 7000, 1) - 11 * thr,
            "Injection time": 2.4 if rpm < 1200 else 1.9 + 10.5 * thr * (0.65 + 0.35 * rpm / 7500),
            "Lambda": 0.86 if thr > 0.8 else 1.0,
        }


def scene(profile, values):
    """(rows, memory) of engineering values (HELD's names) for a profile."""
    return rows_for(profile, values), memory_for(polled(values))


def lines_for(rows, mem, sent_rows, sent_mem):
    """The R and M lines for what changed since sent_rows and sent_mem, which are updated."""
    out = []
    for r, d in sorted(rows.items()):
        if sent_rows.get(r) != d:
            out.append(b"R %d %s\n" % (r, d.hex().encode()))
            sent_rows[r] = d
    changed = sorted((a, v) for a, v in mem.items() if sent_mem.get(a) != v)
    for i in range(0, len(changed), M_PER_LINE):
        out.append(b"M " + "".join(f"{a >> 8:02x}{a & 0xFF:02x}{v:02x}" for a, v in changed[i:i + M_PER_LINE]).encode()
                   + b"\n")
    sent_mem.update(changed)
    return b"".join(out)


NUMBERS = ("sent", "skipped", "answered", "unanswered", "dropped", "gap_max_us", "gap_mean_us", "held", "faults")


def parse_status(text, state, now=None):
    """Keep the latest 'S sent skipped answered unanswered dropped gap_max gap_mean held faults
    fault status' line (fault: the kind under way, or -); return True once OFFLINE is seen.
    Counting: each Q line's board µs with now (when the text arrived) in state["clock"], and each V
    line's count and µs with the index of its write's Q in state["counted"]."""
    for line in text.splitlines():
        p = line.split(None, 11)
        if len(p) == 2 and p[0] == "Q" and p[1].isdigit():
            state.setdefault("clock", []).append((int(p[1]), now))
        elif len(p) == 3 and p[0] == "V" and p[1].isdigit() and p[2].isdigit() and state.get("clock"):
            state.setdefault("counted", []).append((int(p[1]), int(p[2]), len(state["clock"]) - 1))
        elif len(p) >= 11 and p[0] == "S" and all(x.isdigit() for x in p[1:10]):
            for k, v in zip(NUMBERS, p[1:10]):
                state[k] = int(v)
            state["fault"] = None if p[10] == "-" else p[10]
            state["status"] = p[11] if len(p) > 11 else ""
            state["lines"] = state.get("lines", 0) + 1
        elif line.startswith("OFFLINE"):
            state["offline"] = line[7:].strip() or "end"
        else:
            boundary.parse_line(line, state)
    return "offline" in state


@dataclass
class Started:
    profile: str
    broadcast_id: int
    extended: bool


@dataclass
class Progress:
    """Once a second while simulating."""
    elapsed: float
    sent: int              # broadcast frames (and one-off frames) sent
    skipped: int           # broadcast frames the transmit queue had no room for
    answered: int          # read requests answered
    unanswered: int        # read requests left unanswered on purpose (the share)
    dropped: int           # read requests whose answer found no room
    gap_max_us: int        # the longest gap within a request, between its frames
    gap_mean_us: int
    status: str            # the controller's status line (TEC, REC)
    held: int = 0          # frames a fault kept back: rows, answers, one-off frames
    fault: str | None = None   # the fault under way (a key of faults.KINDS), as the board last said
    requests: int = 0      # frames heard of read requests in Easimap's form (canpico/boundary.py)
    others: int = 0        # other frames heard from other nodes, not the ECU's


@dataclass
class Injected:
    """A fault sent to the board (canpico/faults.py); the board ends it itself."""
    fault: object
    elapsed: float


@dataclass
class Result:
    state: dict
    elapsed: float
    why: str | None
    failed: bool
    offline: bool


class Simulation:
    """The simulator on the CANPico at port as a session. set() changes the delay and the
    unanswered share while it runs, and inject() starts a fault now, from any thread. faults:
    faults.Fault, each started at its own time (at, seconds from the start)."""

    def __init__(self, port, profile=ecu.PROFILE_420R, *, bitrate=500000, delay_ms=0, unanswered=0, stop=None,
                 on_event=None, broadcast_id=None, no_ack=None, faults=(), count=False):
        self.port, self.profile, self.bitrate = port, profile, bitrate
        self.count = count
        self.no_ack = NO_ROOM_LIMIT if no_ack is None else no_ack
        self.delay_ms, self.unanswered = delay_ms, unanswered
        self.broadcast_id = broadcast_id
        self.stop = Stop() if stop is None else stop
        self.emit = on_event or (lambda event: None)
        self._setting = None
        self._faults = sorted(faults, key=lambda f: f.at)
        self._injected = []

    def set(self, delay_ms, unanswered):
        self._setting = (int(delay_ms), int(unanswered))

    def inject(self, fault):
        """Start fault now (its at is ignored), ending any under way."""
        self._injected.append(fault)

    def run(self, update, period=0.05, seconds=None, extra=None):
        """Simulate until seconds have passed, stop is requested, or the board stops. update(t)
        gives (rows, memory) at t seconds from the start; extra(t), if given, a list of one-off
        frames (id, extended, data) to send now. Raises BoardError if the CANPico can't be opened
        or started."""
        board = Board(self.port)
        _, rest = board.start(code(self.profile, self.bitrate, self.delay_ms, self.unanswered, self.broadcast_id,
                                   self.count), "simulator")
        state = {"pending": rest}
        bid, bext = self.broadcast_id or (self.profile.id, self.profile.ext)
        self.emit(Started(self.profile.name, bid, bext))
        sent_rows, sent_mem = {}, {}
        outbox = b""
        why, failed = None, False
        t_start = time.monotonic()
        last_write = shown = next_update = t_start
        no_room = {"line": 0, "sent": 0, "skipped": 0, "since": None}
        fault_until = 0.0          # no stop for nothing acknowledging until a fault is over, and 1 s more
        scheduled = list(self._faults)

        def feed(data):
            state["pending"] += data
            if b"\n" in state["pending"]:
                done, _, state["pending"] = state["pending"].rpartition(b"\n")
                parse_status(done.decode("utf-8", "replace"), state, time.monotonic())

        try:
            while not self.stop.requested:
                now = time.monotonic()
                t = now - t_start
                if seconds is not None and t >= seconds:
                    break
                if now >= next_update and not outbox:
                    next_update = now + period
                    rows, mem = update(t)
                    outbox += lines_for(rows, mem, sent_rows, sent_mem)
                    if self._setting is not None:
                        d, u = self._setting
                        self._setting = None
                        outbox += b"C %d %d\n" % (d, u)
                    for cid, ext, data in (extra(t) if extra else ()):
                        outbox += b"T %x %d %s\n" % (cid, 1 if ext else 0, bytes(data).hex().encode())
                    due = [f for f in scheduled if f.at <= t]
                    scheduled = scheduled[len(due):]
                    while self._injected:
                        due.append(self._injected.pop(0))
                    for f in due:
                        outbox += f.line()
                        fault_until = now + f.seconds + 1.0
                        self.emit(Injected(f, t))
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
                    why = ECU_SEEN[:-1] if why_off == "ecu" else (
                        f"Stopped: the CANPico went offline by itself: it heard nothing from the laptop for "
                        f"{QUIET_MS // 1000} s" if why_off == "quiet" else f"Stopped: the simulator stopped ({why_off})")
                    break
                sent, skipped = state.get("sent", 0), state.get("skipped", 0)
                if state.get("lines", 0) != no_room["line"]:          # a new status line
                    stuck = sent == no_room["sent"] and skipped > no_room["skipped"]
                    no_room.update(line=state.get("lines", 0), sent=sent, skipped=skipped,
                                   since=(no_room["since"] or now) if stuck else None)
                if now < fault_until:
                    no_room["since"] = None
                if no_room["since"] is not None and now - no_room["since"] >= self.no_ack:
                    why, failed = f"Stopped: nothing on the bus acknowledged a frame for {self.no_ack:g} s", True
                    break
                if now - shown >= 1:
                    shown = now
                    self.emit(Progress(t, sent, skipped, state.get("answered", 0), state.get("unanswered", 0),
                                       state.get("dropped", 0), state.get("gap_max_us", 0),
                                       state.get("gap_mean_us", 0), state.get("status", ""), state.get("held", 0),
                                       state.get("fault"), state.get("requests", 0), state.get("others", 0)))
            if self.stop.requested:
                why = self.stop.reason
        except (serial.SerialException, OSError) as e:
            why, failed = f"Stopped: lost the CANPico ({e})", True
        finally:
            offline = board.finish(feed, lambda: "offline" in state, out=outbox)
            state.pop("pending", None)
        return Result(state, time.monotonic() - t_start, why, failed or not offline, offline)


def simulate(port, update, *, profile=ecu.PROFILE_420R, bitrate=500000, delay_ms=0, unanswered=0, seconds=None,
             stop=None, on_event=None, broadcast_id=None, extra=None, faults=()):
    """Run the simulated ECU on the CANPico at port (Simulation.run). BENCH ONLY: it transmits."""
    return Simulation(port, profile, bitrate=bitrate, delay_ms=delay_ms, unanswered=unanswered, stop=stop,
                      on_event=on_event, broadcast_id=broadcast_id, faults=faults).run(update, seconds=seconds,
                                                                                       extra=extra)
