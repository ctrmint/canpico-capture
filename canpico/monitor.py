"""What's on the bus, for Watch and the car guard (CAP-13, CAP-12).

The recorder feeds a Monitor from the session's thread (frame, error, overflow, lost, status);
the app reads it through snapshot(), from its own thread, under a lock. Times are the
recorder's: the board's microsecond clock, anchored to the laptop's.
"""
from __future__ import annotations

import re
import threading
import time
from collections import deque

from . import ecu


def frame_bits(ext, dlc):
    """A data frame's bits on the bus without stuff bits, the 3-bit gap after it included."""
    return (67 if ext else 47) + 8 * dlc


class IdStats:
    __slots__ = ("cid", "ext", "count", "last_t", "dlc", "data", "changed", "masked", "times", "intervals")

    def __init__(self, cid, ext):
        self.cid, self.ext = cid, ext
        self.count, self.last_t, self.dlc, self.data, self.changed, self.masked = 0, None, 0, b"", 0, False
        self.times = deque()
        self.intervals = deque(maxlen=100)


class Timing:
    """The broadcast's cycle: each row's period (80 ms on the 420R), with late rows and gaps."""
    PERIOD = 0.080
    LATE = 0.008          # a row this far off its period is late
    GAP = 0.160           # a row missing for this long is a gap

    def __init__(self):
        self.last, self.periods, self.late, self.gaps, self.last_problem = {}, {}, 0, 0, None

    def frame(self, t, row):
        prev = self.last.get(row)
        self.last[row] = t
        if prev is None:
            return
        p = t - prev
        self.periods.setdefault(row, deque(maxlen=50)).append(p)
        if p >= self.GAP:
            self.gaps += 1
            self.last_problem = t
        elif abs(p - self.PERIOD) > self.LATE:
            self.late += 1
            self.last_problem = t

    def summary(self):
        return {"rows": {r: sum(ps) / len(ps) * 1000 for r, ps in sorted(self.periods.items()) if ps},
                "late": self.late, "gaps": self.gaps, "last_problem": self.last_problem}


def parse_status(text):
    """The controller's status as the board prints it, e.g. 'CAN(mode=CAN_MODE_NORMAL, time=1,
    TEC=0, REC=135, Error Passive)': mode, TEC, REC and the error state."""
    out = {"mode": None, "tec": None, "rec": None, "state": None, "text": text}
    m = re.search(r"\((.*)\)", text or "")
    if not m:
        return out
    for part in (p.strip() for p in m.group(1).split(",")):
        key, eq, value = part.partition("=")
        if not eq:
            out["state"] = part
        elif key == "mode":
            out["mode"] = value.replace("CAN_MODE_", "")
        elif key == "TEC" and value.isdigit():
            out["tec"] = int(value)
        elif key == "REC" and value.isdigit():
            out["rec"] = int(value)
    if out["state"] is None and out["tec"] is not None:
        tec, rec = out["tec"], out["rec"] or 0
        out["state"] = "Bus off" if tec > 255 else "Error passive" if tec > 127 or rec > 127 else "Error active"
    return out


def cause(errors):
    """The likely cause of the error events, in a few words, or None."""
    total = sum(errors.values())
    if not total:
        return None
    if errors.get("bus-off"):
        return "Bus off"
    if errors.get("ack", 0) * 2 >= total:
        return "Nothing acknowledging"
    if errors.get("bit0", 0) + errors.get("bit1", 0) >= max(errors.get("crc", 0), errors.get("form", 0),
                                                            errors.get("stuff", 0)):
        return "Bit errors: wiring or another transmitter"
    return "Wiring, termination or bitrate"


class Monitor:
    TRACE = 2000          # frames kept for the trace
    WINDOW = 2.0          # seconds of frames behind each ID's rate
    HISTORY = 300.0       # seconds of values kept for the graph

    def __init__(self, bitrate=500000, clock=time.time):
        self.lock = threading.Lock()
        self.clock = clock
        self.heard = None          # a boundary.Listener, given every frame too (a scenario's Mode, #34)
        self.reset(bitrate)

    def reset(self, bitrate=None):
        """Forget everything: a new connection."""
        with self.lock:
            if bitrate:
                self.bitrate = bitrate
            self.ids, self.trace, self.seq = {}, deque(maxlen=self.TRACE), 0
            self.total, self.recent = 0, deque()           # recent: (t, bits) for the last second
            self.errors, self.overflows, self.missed_frames, self.missed_errors, self.usb_lost = {}, 0, 0, 0, 0
            self.status = parse_status("")
            self.values, self.series = {}, {}
            self.polls, self.masker, self.timing = ecu.Polls(), ecu.Masker(), Timing()
            self.ecu_seen, self.ecu_frames = None, 0
            self.listening_since = None
            self.rate_series = deque()
            self._last_sample = None

    def listening(self, since=None):
        """A listening session has started: the car guard counts its 2 s from here."""
        with self.lock:
            self.listening_since = self.clock() if since is None else since

    def not_listening(self):
        """Nothing is being heard (a replay runs): the car guard's 2 s start again with the next
        listening session."""
        with self.lock:
            self.listening_since = None

    # Fed by the recorder, in the session's thread.

    def frame(self, t, cid, ext, rtr, dlc, data):
        with self.lock:
            if self.heard is not None:
                self.heard.frame(t, cid, ext, data)
            masked = False
            if ext and cid == ecu.REQUEST_ID:
                self.masker.request(data)
            elif ext and cid == ecu.REPLY_ID:
                masked = self.masker.reply(data)
            st = self.ids.get((cid, ext))
            if st is None:
                st = self.ids[(cid, ext)] = IdStats(cid, ext)
            if st.last_t is not None:
                st.intervals.append(t - st.last_t)
            shown = b"" if masked else data
            st.changed = 0 if st.count == 0 or masked or st.masked else sum(
                1 << i for i in range(min(len(shown), len(st.data))) if shown[i] != st.data[i])
            st.count, st.last_t, st.dlc, st.data, st.masked = st.count + 1, t, dlc, shown, masked
            st.times.append(t)
            while st.times and st.times[0] < t - self.WINDOW:
                st.times.popleft()
            self.total += 1
            self.recent.append((t, frame_bits(ext, dlc)))
            while self.recent and self.recent[0][0] <= t - 1.0:
                self.recent.popleft()
            self.seq += 1
            self.trace.append((self.seq, t, cid, ext, rtr, dlc, None if masked else data))
            if ecu.is_ecu_traffic(cid, ext):
                self.ecu_seen = t
                self.ecu_frames += 1
            profile = ecu.profile_for(cid, ext)
            if profile and not rtr:
                decoded = profile.decode(data)
                for v, x in decoded:
                    self.values[(profile.name, v.name)] = (x, t)
                    s = self.series.setdefault((profile.name, v.name), deque())
                    s.append((t, x))
                    while s and s[0][0] < t - self.HISTORY:
                        s.popleft()
                if len(data) >= 1 and data[0] in profile.rows:
                    self.timing.frame(t, data[0])
            if not rtr:
                self.polls.frame(t, cid, ext, data)

    def counts(self):
        """(the ECU's frames, acknowledge errors) so far: what a transmitting run watches."""
        with self.lock:
            return self.ecu_frames, self.errors.get("ack", 0)

    def error(self, t, kinds):
        with self.lock:
            for k in kinds:
                self.errors[k] = self.errors.get(k, 0) + 1
            self.errors["total"] = self.errors.get("total", 0) + 1

    def overflow(self, t, frames, errors):
        with self.lock:
            self.overflows += 1
            self.missed_frames += frames
            self.missed_errors += errors

    def lost(self, t, records):
        with self.lock:
            self.usb_lost += records

    def status_line(self, text):
        with self.lock:
            self.status = parse_status(text)

    # Read by the app.

    def snapshot(self, since=0, series=()):
        """A copy of what the app shows: trace entries after seq since, and the named series
        ((profile, value) or "fps") for the graph."""
        now = self.clock()
        with self.lock:
            fps = len(self.recent) if self.recent and self.recent[-1][0] >= now - 1.5 else 0
            if self._last_sample is None or now - self._last_sample >= 1.0:
                self._last_sample = now
                self.rate_series.append((now, fps))
                while self.rate_series and self.rate_series[0][0] < now - self.HISTORY:
                    self.rate_series.popleft()
            ids = []
            for (cid, ext), st in sorted(self.ids.items(), key=lambda kv: (kv[0][1], kv[0][0])):
                iv = list(st.intervals)
                mean = sum(iv) / len(iv) if iv else None
                jitter = (sum((x - mean) ** 2 for x in iv) / len(iv)) ** 0.5 if iv else None
                span = st.times[-1] - st.times[0] if len(st.times) > 1 else 0
                ids.append({"id": cid, "ext": ext, "count": st.count,
                            "rate": (len(st.times) - 1) / span if span > 0 else 0.0,
                            "period_ms": None if mean is None else mean * 1000,
                            "jitter_ms": None if jitter is None else jitter * 1000,
                            "dlc": st.dlc, "data": None if st.masked else st.data, "changed": st.changed,
                            "masked": st.masked, "last_t": st.last_t})
            errors = {k: v for k, v in self.errors.items() if k != "total"}
            snap = {
                "now": now, "total": self.total, "fps": fps,
                "load": sum(b for _, b in self.recent) / self.bitrate if fps else 0.0,
                "ids": ids, "errors": errors, "error_total": self.errors.get("total", 0), "cause": cause(errors),
                "overflows": self.overflows, "missed_frames": self.missed_frames,
                "missed_errors": self.missed_errors, "usb_lost": self.usb_lost,
                "status": dict(self.status),
                "values": {k: v for k, v in self.values.items()},
                "polls": {"requests": self.polls.count_requests, "replies": self.polls.count_replies,
                          "identify": self.polls.count_identify, "unanswered": self.polls.unanswered,
                          "recent": [dict(p) for p in self.polls.recent[-20:]]},
                "timing": self.timing.summary(),
                "trace": [e for e in self.trace if e[0] > since] if since < self.seq else [],
                "seq": self.seq,
                "ecu_seen": self.ecu_seen, "ecu_frames": self.ecu_frames,
                "listening_since": self.listening_since,
                "series": {},
            }
            for name in series:
                src = self.rate_series if name == "fps" else self.series.get(name, ())
                snap["series"][name] = list(src)
            return snap
