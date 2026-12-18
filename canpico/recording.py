"""The app's recording (CAP-22): a pcap and an optional candump log, split by size or time,
started by a trigger with the seconds before it kept, and markers with a note.

A Listening session writes to it from its own thread (write, marker); stats() may be read from
another. Recordings of a car are private vehicle data: keep them out of the repositories (CAP-06).
"""
from __future__ import annotations

import os
import threading
import time
from collections import deque

from . import ecu
from .files import CAN_EFF_FLAG, CAN_ERR_FLAG, CAN_RTR_FLAG, PCAP_HEADER, pcap_record


class Trigger:
    """Starts a recording: a frame with an ID (cid, and ext, or either format if ext is None), or
    a decoded broadcast value (value: its name; profile: "420R" or "620R") rising above or
    falling below level."""

    def __init__(self, cid=None, ext=None, value=None, profile="420R", level=None, rising=True):
        if (cid is None) == (value is None):
            raise ValueError("a trigger is an ID or a value")
        self.cid, self.ext, self.value, self.level, self.rising = cid, ext, value, level, rising
        self.profile = ecu.PROFILES[profile]
        if value is not None and value not in self.profile.by_name:
            raise ValueError(f"the {profile} has no value {value!r}")
        self.last = None

    def describe(self):
        if self.cid is not None:
            return f"ID 0x{self.cid:X}"
        return f"{self.value} {'above' if self.rising else 'below'} {self.level:g}"

    def check(self, word, data):
        if word & CAN_ERR_FLAG or word & CAN_RTR_FLAG:
            return False
        ext = bool(word & CAN_EFF_FLAG)
        cid = word & (0x1FFFFFFF if ext else 0x7FF)
        if self.cid is not None:
            return cid == self.cid and (self.ext is None or self.ext == ext)
        if not self.profile.is_broadcast(cid, ext):
            return False
        for v, x in self.profile.decode(data):
            if v.name == self.value:
                prev, self.last = self.last, x
                if prev is None:
                    return False
                return prev <= self.level < x if self.rising else prev >= self.level > x
        return False


class Recording:
    """Recording to pcap_path (and its .log with log=True). split_bytes or split_seconds start a new
    pair of files (name-001.pcap, name-002.pcap, ...) when the current one reaches that size or
    age. With a trigger, nothing is written until it fires; then the last before seconds go
    first. Markers go in the log as comments and in name.markers.txt beside it."""

    def __init__(self, pcap_path, log=False, split_bytes=None, split_seconds=None, trigger=None, before=0.0):
        self.base, _ = os.path.splitext(pcap_path)
        self.log, self.split_bytes, self.split_seconds = log, split_bytes, split_seconds
        self.trigger, self.before = trigger, before
        self.lock = threading.Lock()
        self.files, self.frames, self.bytes, self.markers, self.ids = [], 0, 0, 0, {}
        self.started = self.triggered = None
        self.closed = False
        self._pcap = self._logf = None
        self._part = 0
        self._file_t0 = None
        self._file_bytes = 0
        self._buffer = deque()

    # The session's side.

    def open(self):
        """Ready to write: the files open now, or at the trigger. Raises OSError if they can't be."""
        self.started = time.time()
        os.makedirs(os.path.dirname(self.base) or ".", exist_ok=True)
        if self.trigger is None:
            self._open_files()
        else:
            # Fail now rather than at the trigger if the folder can't be written.
            probe = self.base + ".markers.txt"
            with open(probe, "a"):
                pass

    def _name(self, ext):
        split = self.split_bytes or self.split_seconds
        return f"{self.base}-{self._part:03d}{ext}" if split else self.base + ext

    def _open_files(self):
        self._part += 1
        pcap_path = self._name(".pcap")
        pcap = open(pcap_path, "wb")
        pcap.write(PCAP_HEADER)
        logf = open(self._name(".log"), "w") if self.log else None
        with self.lock:
            self._pcap, self._logf = pcap, logf
            self.files.append(pcap_path)
        self._file_t0, self._file_bytes = None, len(PCAP_HEADER)

    def _close_files(self):
        with self.lock:
            pcap, logf, self._pcap, self._logf = self._pcap, self._logf, None, None
        if pcap:
            pcap.close()
        if logf:
            logf.close()

    def write(self, t, word, dlc, data, line):
        if self.closed:
            return
        if self._pcap is None:
            if self.trigger is None:
                return
            self._buffer.append((t, word, dlc, data, line))
            while self._buffer and self._buffer[0][0] < t - self.before:
                self._buffer.popleft()
            if not self.trigger.check(word, data):
                return
            self.triggered = t
            self._open_files()
            buffered, self._buffer = list(self._buffer), deque()
            for rec in buffered:
                self._write(*rec)
            return
        self._write(t, word, dlc, data, line)

    def _write(self, t, word, dlc, data, line):
        if self._file_t0 is None:
            self._file_t0 = t
        elif (self.split_bytes and self._file_bytes >= self.split_bytes) or \
                (self.split_seconds and t - self._file_t0 >= self.split_seconds):
            self._close_files()
            self._open_files()
            self._file_t0 = t
        rec = pcap_record(t, word, dlc, data)
        self._pcap.write(rec)
        if self._logf:
            self._logf.write(line)
        self._file_bytes += len(rec)
        with self.lock:
            self.bytes += len(rec)
            if not word & CAN_ERR_FLAG:
                self.frames += 1
                ext = bool(word & CAN_EFF_FLAG)
                key = (word & (0x1FFFFFFF if ext else 0x7FF), ext)
                self.ids[key] = self.ids.get(key, 0) + 1

    def marker(self, t, note):
        note = " ".join(str(note).split())
        with open(self.base + ".markers.txt", "a") as f:
            f.write(f"{t:.6f}\t{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(t))}\t{note}\n")
        if self._logf:
            self._logf.write(f"# ({t:.6f}) marker: {note}\n")
        with self.lock:
            self.markers += 1

    def close(self):
        self.closed = True
        self._close_files()

    # Anyone's side.

    @property
    def waiting(self):
        return self.trigger is not None and self.triggered is None and not self.closed

    def stats(self):
        with self.lock:
            return {"files": list(self.files), "frames": self.frames, "bytes": self.bytes,
                    "markers": self.markers, "ids": dict(self.ids), "waiting": self.waiting,
                    "started": self.started, "triggered": self.triggered, "closed": self.closed}
