"""A node's log against a recording of the same run (CAP-20, #36).

caterham-can-node's log (a .clog from `dev.py canlog`) is read with the node's own reader,
tools/caterham_logger/clog.py, loaded from its clone beside this one (or CATERHAM_CAN_NODE): one
copy of the format. The recording is anything canpico.files loads (pcap, pcapng, candump, CSV).

- **The clocks are aligned first:** the offset from frames that appear at most a few times on each
  side (ID, format and bytes), as the most common difference; then the offset and the drift as a
  line through the medians of time bins, from every frame matched within ALIGN of that offset. A
  median, not a mean: delays have a long tail on one side.
- **Frames are matched** by ID, format and bytes, in time order, within the tolerance after the
  alignment. Then what's left on each side is paired the same way within LATE: those are late,
  not missing.
- **Inside the span both cover,** a frame without a match is missing from the other side; frames
  outside it are counted apart.
- **Identical frames that repeat faster than twice the tolerance** can be paired one off after a
  loss: the counts stay right, the times of those pairs don't. Use a smaller tolerance for them.

Nothing here transmits, prints or needs GTK.
"""
from __future__ import annotations

import importlib.util
import os
import statistics
import sys
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from pathlib import Path

from .files import Frame, load_frames

TOLERANCE = 0.010          # seconds between a frame and its match, after the alignment
LATE = 2.0                 # seconds within which a frame left over is late rather than missing
ALIGN = 0.05               # seconds from the first offset, for the frames the drift is fitted to
BINS = 20                  # time bins for the fit, at most
RARE = 3                   # a key seen at most this often on each side helps find the offset
SAMPLE = 500               # recording frames used to find the offset when no key is rare
LISTED = 20                # missing frames kept on each side, to list
ROOT = Path(__file__).resolve().parents[1]


class Unavailable(Exception):
    """The node's reader isn't there, a file can't be read, or the two have nothing in common."""


def node_repo():
    """caterham-can-node's clone: CATERHAM_CAN_NODE, or beside this one."""
    return Path(os.environ.get("CATERHAM_CAN_NODE", ROOT.parent / "caterham-can-node"))


def node_reader(repo=None):
    """The node's clog module, loaded from its file (it needs only Python's standard library)."""
    path = Path(repo or node_repo()) / "tools" / "caterham_logger" / "clog.py"
    if not path.is_file():
        raise Unavailable("The node's log reader isn't there: clone caterham-can-node beside this one, "
                          "or set CATERHAM_CAN_NODE to its folder")
    name = "canpico_node_clog"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod                # its dataclasses look themselves up there
    try:
        spec.loader.exec_module(mod)
    except Exception:
        del sys.modules[name]
        raise
    return mod


def load_node_log(path, repo=None):
    """The CAN frames in a node's log, in time order (seconds on the node's clock); error frames
    left out."""
    clog = node_reader(repo)
    frames = []
    try:
        with open(path, "rb") as f:
            for block in clog.CLogReader(f).iter_blocks(recover_truncated_tail=True):
                for rec in block.records:
                    if rec.type_id != clog.RecordType.RAW_CAN:
                        continue
                    fr = clog.CanFrame.from_record(rec)
                    if fr.flags & clog.CanFlags.ERROR_FRAME:
                        continue
                    frames.append(Frame(fr.timestamp_us / 1e6, fr.arbitration_id,
                                        bool(fr.flags & clog.CanFlags.EXTENDED_ID),
                                        bool(fr.flags & clog.CanFlags.REMOTE_FRAME), bytes(fr.data)))
    except OSError as e:
        raise Unavailable(f"{os.path.basename(str(path))}: {e.strerror or e}") from None
    except clog.CLogError as e:
        raise Unavailable(f"{os.path.basename(str(path))}: not a log the node's reader can read ({e})") from None
    frames.sort(key=lambda f: f.t)
    return frames


def load_recording(path):
    try:
        frames = load_frames(path)
    except OSError as e:
        raise Unavailable(f"{os.path.basename(str(path))}: {e.strerror or e}") from None
    except Exception as e:                 # the loaders raise ValueError and friends for a damaged file
        raise Unavailable(f"{os.path.basename(str(path))}: not a recording ({e})") from None
    frames.sort(key=lambda f: f.t)
    return frames


def key(f):
    return (f.id, f.ext, f.rtr, bytes(f.data))


def first_offset(node, rec):
    """The node's time minus the recording's for the same frames: the most common difference, to
    the millisecond (with its neighbours), from rare frames, else from a sample."""
    nk, rk = Counter(map(key, node)), Counter(map(key, rec))
    times = defaultdict(list)
    for f in node:
        times[key(f)].append(f.t)
    rare = [f for f in rec if rk[key(f)] <= RARE and 0 < nk.get(key(f), 0) <= RARE]
    pool = rare if len(rare) >= 3 else rec[::max(1, len(rec) // SAMPLE)]
    hist = Counter()
    for f in pool:
        for t in times.get(key(f), ())[:200]:
            hist[round((t - f.t) * 1000)] += 1
    if not hist:
        raise Unavailable("No frame is in both: they aren't of the same run")
    best = max(hist, key=lambda b: (hist[b - 1] + hist[b] + hist[b + 1], hist[b]))
    return best / 1000


def match(node, rec, a, b, tol):
    """Each recording frame against the node's of the same key, at node time a + b × its time:
    (pairs (rec, node), recording frames unmatched, node frames unmatched)."""
    queues = defaultdict(deque)
    for f in node:
        queues[key(f)].append(f)
    pairs, rec_only, node_only = [], [], []
    for r in rec:
        q, tm = queues[key(r)], a + b * r.t
        while q and q[0].t < tm - tol:
            node_only.append(q.popleft())
        if q and q[0].t <= tm + tol:
            pairs.append((r, q.popleft()))
        else:
            rec_only.append(r)
    for q in queues.values():
        node_only += q
    node_only.sort(key=lambda f: f.t)
    return pairs, rec_only, node_only


def fit(pairs, a):
    """(a, b) for node time = a + b × recording time: a line through the median difference of each
    time bin, so a tail of late frames doesn't pull it; the offset alone under a second."""
    if not pairs:
        return a, 1.0
    pairs = sorted(pairs, key=lambda p: p[0].t)
    n = min(BINS, max(1, len(pairs) // 50))
    pts = []
    for i in range(n):
        part = pairs[i * len(pairs) // n:(i + 1) * len(pairs) // n]
        pts.append((statistics.median(r.t for r, _ in part), statistics.median(m.t - r.t for r, m in part)))
    if n < 2 or pts[-1][0] - pts[0][0] < 1.0:
        return statistics.median(m.t - r.t for r, m in pairs), 1.0
    mx, my = statistics.fmean(x for x, _ in pts), statistics.fmean(y for _, y in pts)
    c = sum((x - mx) * (y - my) for x, y in pts) / sum((x - mx) ** 2 for x, _ in pts)
    return my - c * mx, 1.0 + c


@dataclass
class Comparison:
    node_frames: int
    rec_frames: int
    matched: int               # within the tolerance
    late: int                  # matched later than the tolerance, within LATE
    offset: float              # the node's clock minus the recording's, at the recording's first frame, s
    drift_ppm: float           # how much faster the node's clock runs, parts per million
    span: tuple                # (start, end): seconds from the recording's first frame, covered by both
    missing_from_node: int     # recording frames in the span with no match in the node's log
    missing_from_recording: int
    outside: tuple             # (recording frames, node frames) outside the span
    residuals: list = field(default_factory=list)   # node time - aligned recording time of each match, s
    first_missing_from_node: list = field(default_factory=list)       # Frames, t from the recording's start
    first_missing_from_recording: list = field(default_factory=list)  # Frames, t from the recording's first frame

    @property
    def complete(self):
        return not self.missing_from_node and not self.missing_from_recording

    def timing(self):
        """The timing differences after the alignment, in ms, signed (+: later in the node's log):
        the earliest, 5th percentile, median, 95th percentile and latest; None with no match."""
        if not self.residuals:
            return None
        ms = sorted(x * 1000 for x in self.residuals)
        def pct(q):
            return ms[min(len(ms) - 1, int(q * len(ms)))]
        return {"min": ms[0], "p5": pct(0.05), "median": statistics.median(ms), "p95": pct(0.95), "max": ms[-1]}

    def to_dict(self, data=False):
        def frames(fs):
            return [{"t": round(f.t, 6), "id": id_text(f), "len": len(f.data), **({"data": f.data.hex()} if data else {})}
                    for f in fs]
        return {"node_frames": self.node_frames, "recording_frames": self.rec_frames, "matched": self.matched,
                "late": self.late,
                "offset_s": round(self.offset, 6), "drift_ppm": round(self.drift_ppm, 2),
                "span_s": [round(self.span[0], 6), round(self.span[1], 6)],
                "missing_from_node": self.missing_from_node, "missing_from_recording": self.missing_from_recording,
                "outside": {"recording": self.outside[0], "node": self.outside[1]},
                "timing_ms": {k: round(v, 3) for k, v in self.timing().items()} if self.residuals else None,
                "first_missing_from_node": frames(self.first_missing_from_node),
                "first_missing_from_recording": frames(self.first_missing_from_recording)}


def id_text(f):
    return f"{f.id:08X}" if f.ext else f"{f.id:03X}"


def frame_text(f, data=False):
    hexes = " ".join(f"{x:02X}" for x in f.data) if data and f.data else ""
    return f"{f.t:10.6f} s  {id_text(f):>8} [{len(f.data)}]{'  ' + hexes if hexes else ''}"


def compare(node, rec, tolerance=TOLERANCE):
    """The node's frames (its log) against the recording's, both in time order."""
    if not node or not rec:
        raise Unavailable("The node's log has no frames" if not node else "The recording has no frames")
    t0 = rec[0].t
    rec = [Frame(f.t - t0, f.id, f.ext, f.rtr, f.data) for f in rec]
    off = first_offset(node, rec)
    pairs, _, _ = match(node, rec, off, 1.0, ALIGN)
    a, b = fit(pairs, off)
    pairs, rec_only, node_only = match(node, rec, a, b, tolerance)
    late, rec_only, node_only = match(node_only, rec_only, a, b, max(LATE, tolerance))
    lo = max(rec[0].t, (node[0].t - a) / b)
    hi = min(rec[-1].t, (node[-1].t - a) / b)
    inside = [f for f in rec_only if lo <= f.t <= hi]
    mapped = [Frame((f.t - a) / b, f.id, f.ext, f.rtr, f.data) for f in node_only]
    n_inside = [f for f in mapped if lo <= f.t <= hi]
    return Comparison(len(node), len(rec), len(pairs), len(late), a, (b - 1) * 1e6,
                      (lo, hi), len(inside), len(n_inside),
                      (len(rec_only) - len(inside), len(mapped) - len(n_inside)),
                      [n.t - (a + b * r.t) for r, n in pairs + late], inside[:LISTED], n_inside[:LISTED])


def compare_files(node_log, recording, tolerance=TOLERANCE, repo=None):
    return compare(load_node_log(node_log, repo), load_recording(recording), tolerance)
