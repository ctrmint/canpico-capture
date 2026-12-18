#!/usr/bin/env python3
"""Compare a caterham-can-node log with a recording of the same run, frame by frame (CAP-20, #36).

    python3 canpico_compare.py node-logs/session.clog run.pcap
    python3 canpico_compare.py node.clog run.log --tolerance-ms 10 --data --json result.json

The node's log is a .clog from its `dev.py canlog`, read with the node's own reader from its clone
beside this one (or CATERHAM_CAN_NODE). The recording is a pcap, pcapng, candump log or CSV, as
./replay loads them: the CANPico's recording of the run, or on a bench the file that was replayed.

The clocks are aligned first (the offset, then the drift); then each frame is matched by ID,
format and bytes within the tolerance, and what's left within 2 s is late. It says what both
cover, the frames missing from either side there (by time, ID and length; their bytes too with
--data: a car's are private), and the timing differences after the alignment.

Nothing is sent: the CANPico isn't used. The exit status is 0 when nothing is missing on either
side, 1 when something is, and 2 when the files can't be compared.
"""
import argparse
import json
import sys

from canpico import compare


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("node_log", help="the node's log (.clog)")
    ap.add_argument("recording", help="the recording: pcap, pcapng, candump log or CSV")
    ap.add_argument("--tolerance-ms", type=float, default=compare.TOLERANCE * 1000,
                    help="time between a frame and its match, after the alignment (default 10); "
                         "later than that but within 2 s, it's late")
    ap.add_argument("--data", action="store_true", help="list the missing frames' bytes too")
    ap.add_argument("--json", metavar="FILE", help="also write the result as JSON")
    a = ap.parse_args(argv)
    if not 0 < a.tolerance_ms <= 1000:
        ap.error("--tolerance-ms: more than 0, at most 1000")
    try:
        c = compare.compare_files(a.node_log, a.recording, a.tolerance_ms / 1000)
    except compare.Unavailable as e:
        print(str(e), file=sys.stderr)
        return 2
    print(f"node log: {c.node_frames:,} frames; recording: {c.rec_frames:,} frames")
    print(f"aligned: the node's clock read {c.offset:.6f} s at the recording's first frame, and runs "
          f"{c.drift_ppm:+.1f} ppm against it")
    print(f"both cover {c.span[0]:.3f} to {c.span[1]:.3f} s of the recording")
    print(f"matched {c.matched:,}; late {c.late:,}; missing from the node's log {c.missing_from_node:,}; missing "
          f"from the recording {c.missing_from_recording:,}; outside what both cover: {c.outside[0]:,} in the "
          f"recording, {c.outside[1]:,} in the node's log")
    t = c.timing()
    if t:
        print(f"timing after the alignment, ms (+: later in the node's log): earliest {t['min']:+.3f}, "
              f"5 % {t['p5']:+.3f}, median {t['median']:+.3f}, 95 % {t['p95']:+.3f}, latest {t['max']:+.3f}")
    for title, n, fs in (("missing from the node's log", c.missing_from_node, c.first_missing_from_node),
                         ("missing from the recording", c.missing_from_recording, c.first_missing_from_recording)):
        if fs:
            print(f"{title}{', the first ' + str(len(fs)) if n > len(fs) else ''} (s from the recording's first frame):")
            for f in fs:
                print("  " + compare.frame_text(f, a.data))
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(c.to_dict(a.data), f, indent=1)
    print("nothing missing on either side" if c.complete else "frames are missing")
    return 0 if c.complete else 1


if __name__ == "__main__":
    sys.exit(main())
