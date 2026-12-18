#!/usr/bin/env python3
"""End to end over Wi-Fi: a count on CAN against a caterham-can-node's stream, on one clock (CAP-20, #38).

    python3 canpico_endtoend.py --bench --seconds 30
    python3 canpico_endtoend.py --bench --seconds 60 --json result.json

The simulated ECU counts row 1's engine speed on the CANPico, 1, 2, 3, ..., one step a cycle,
noting when it sends each. The node decodes it and streams it (C7NS, UDP port 5010, by multicast or
unicast); this computer receives the stream, as a display does, and says how long each count took
from its CAN frame to the stream, and which never arrived or came back after a newer one.

**It TRANSMITS rows numbered 1 to 4, so it only runs with --bench:** the CANPico wired to the node
on a bench, never to a car. The node locks onto them and streams their values to every receiver,
a display included. The board's guards stop it if the ECU's traffic appears or nothing
acknowledges, and the CANPico is always left offline.

It needs this computer on the node's network, receiving its stream, and the node's clone beside this
one (or CATERHAM_CAN_NODE) for its stream reader. It sends nothing to the node and uses no secret.
The exit status is 0 when every count arrived in order, 1 when one didn't, 2 when it couldn't run.
"""
import argparse
import json
import sys

from canpico import ecu, endtoend
from canpico.board import PROFILES, QUIET_MS, BoardError, find_port
from canpico.stopping import Stop, on_signals
from canpico_simulate import hex_id

WARNING = ("*** BENCH ONLY: this TRANSMITS rows numbered 1 to 4, and the node streams their values to every "
           "receiver, a display included. Never connect the CANPico to a car for it. ***")


def show(event):
    if isinstance(event, endtoend.Live):
        p = event.progress
        rpm = "–" if event.last_rpm is None else f"{event.last_rpm:.0f}"
        print(f"\r{p.elapsed:5.0f} s  sent {p.sent:6d}  skipped {p.skipped:4d}  datagrams {event.received:6d}  "
              f"engine speed in the stream {rpm:>6}   ", end="", flush=True)


def ms(d):
    return (f"earliest {d['min']:.1f}, 5 % {d['p5']:.1f}, median {d['median']:.1f}, 95 % {d['p95']:.1f}, "
            f"latest {d['max']:.1f}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--bench", action="store_true", help="confirm the CANPico is on a bench bus, not a car (required)")
    ap.add_argument("--port", help="the CANPico's serial port (default: found automatically)")
    ap.add_argument("--bitrate", type=int, default=500000, choices=sorted(PROFILES))
    ap.add_argument("--car", choices=sorted(ecu.PROFILES), default="420R", help="whose broadcast (default 420R)")
    ap.add_argument("--broadcast-id", type=hex_id, metavar="HEX", help="send the broadcast on this ID instead")
    ap.add_argument("--seconds", type=float, default=30.0, help="how long to count (default 30)")
    ap.add_argument("--stream-port", type=int, default=endtoend.PORT, help="the stream's UDP port (default 5010)")
    ap.add_argument("--group", default=endtoend.GROUP, help="the stream's multicast group (default 239.10.10.10)")
    ap.add_argument("--interface", default="0.0.0.0", metavar="ADDRESS",
                    help="this computer's address on the node's network, for the group (default: any)")
    ap.add_argument("--json", metavar="FILE", help="also write the result as JSON")
    a = ap.parse_args(argv)
    if not a.bench:
        print("It transmits rows numbered 1 to 4, so it only runs on a bench. Wire the CANPico straight to the "
              "node (never to a car) and run it again with --bench.", file=sys.stderr)
        return 2
    if not 1 <= a.seconds <= 3600:
        ap.error("--seconds: 1 to 3600")
    profile = ecu.PROFILES[a.car]
    bid = (a.broadcast_id, a.broadcast_id > 0x7FF) if a.broadcast_id is not None else None
    print(WARNING)
    print(f"counting row 1's engine speed on 0x{(bid[0] if bid else profile.id):X} for {a.seconds:g} s, "
          f"and receiving the node's stream on UDP port {a.stream_port}. Ctrl-C to stop.")
    stop_request = Stop()
    with on_signals(stop_request):
        try:
            r = endtoend.run(a.port or find_port(), a.seconds, profile=profile, bitrate=a.bitrate, broadcast_id=bid,
                             stream_port=a.stream_port, group=a.group, interface=a.interface, stop=stop_request,
                             on_event=show)
        except (endtoend.Unavailable, BoardError) as e:
            print(str(e), file=sys.stderr)
            return 2
    print(f"\n\nthe node before: {endtoend.node_text(r.node_before)}")
    if r.sim is None:
        print("Stopped before simulating.")
        return 2
    c, s = r.outcome, r.sim.state
    print(f"the node after: {endtoend.node_text(c.node)}")
    print(f"{r.sim.elapsed:.1f} s on CAN: {s.get('sent', 0):,} frames sent, {s.get('skipped', 0):,} skipped; "
          f"{c.counted:,} counts")
    if c.seen:
        print(f"the stream showed {c.seen:,} counts, from the first it showed ({c.before:,} sent before it, while the "
              f"node locked on); lost {len(c.lost):,}; older after newer {c.backwards:,}")
        print(f"from the CAN frame to the first VALUES showing it, ms: {ms(c.delay())}")
        print(f"the node's age of the value in that VALUES, ms: {ms(c.age())}")
    else:
        print("the stream showed none of the counts: is the node locked onto the broadcast, and in LISTEN ACK?")
    if c.lost:
        print("  lost: " + ", ".join(str(k) for k in c.lost[:20]) + (" …" if len(c.lost) > 20 else ""))
    print(f"datagrams: {c.values:,} VALUES, {c.statuses:,} STATUS, {c.frames:,} FRAMES; sequence numbers not "
          f"received {c.missing_seq:,}; twice {c.duplicates:,}" + (f"; the node restarted ({c.sessions} sessions)"
                                                                     if c.sessions > 1 else ""))
    if c.not_counted:
        print(f"  {c.not_counted:,} VALUES showed an engine speed that wasn't counted")
    if c.bad:
        print("  not C7NS: " + ", ".join(f"{k} {n}" for k, n in sorted(c.bad.items())))
    if r.sim.why:
        print(f"  {r.sim.why}.")
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump({"seconds": round(r.sim.elapsed, 3), "sent": s.get("sent"), "skipped": s.get("skipped"),
                       **c.to_dict()}, f, indent=1)
    if r.sim.offline:
        print("  The CANPico is offline.")
    else:
        print(f"  The CANPico didn't confirm it's offline. It goes offline by itself {QUIET_MS // 1000} s after "
              "the laptop stops talking to it; check before rewiring.")
    if r.sim.failed:
        return 1
    print("every count arrived, in order" if c.whole else "counts were lost or out of order")
    return 0 if c.whole else 1


if __name__ == "__main__":
    sys.exit(main())
