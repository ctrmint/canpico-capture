#!/usr/bin/env python3
"""Run a simulated ECU on a Canis Labs CANPico: a car's broadcast, and answers to read requests
as the ECU gives them. BENCH ONLY.

The CANPico transmits on the ECU's own IDs, so this is for a bench: the CANPico wired straight
to a dash or a CAN node, never to a car. It refuses to run without --bench, and goes offline
at once if another ECU's traffic appears on the bus.

    python3 canpico_simulate.py --bench                            # the 420R, a made-up drive
    python3 canpico_simulate.py --bench --car 620R --held           # the 620R (inferred), values held
    python3 canpico_simulate.py --bench --delay-ms 20 --unanswered 10 --seconds 60

The board keeps the broadcast's timing itself (rows 1 to 4, 10 ms apart, every 80 ms) and
answers read requests on 0x0CBE1101 on 0x0CBE0111, ISO-TP with no flow control, after
--delay-ms, leaving --unanswered percent of them unanswered. The laptop only sends the values.
--broadcast-id sends the broadcast on another ID, for a bench where the dash shouldn't show it.

**Something on the bus must acknowledge the frames:** the dash with acknowledging on, or a
CAN node in an acknowledging mode. It stops after 6 s with nothing acknowledged.

**The CANPico is always left offline:** at the end, on Ctrl-C, SIGTERM or SIGHUP, on an error,
and if this side dies: the board goes offline by itself when it hears nothing from the laptop
for 2 s.

Needs Python 3.8+ and pyserial.
"""
import argparse
import sys

from canpico import ecu, simulator
from canpico.board import PROFILES, QUIET_MS, BoardError, find_port
from canpico.simulator import WARNING
from canpico.stopping import Stop, on_signals


def show(event):
    if isinstance(event, simulator.Progress):
        print(f"\r{event.elapsed:5.0f} s · sent {event.sent} · skipped {event.skipped} · answered {event.answered} "
              f"· unanswered {event.unanswered} · dropped {event.dropped}   ", end="", flush=True)


def hex_id(text):
    n = int(text, 16)
    if not 0 <= n <= 0x1FFFFFFF:
        raise argparse.ArgumentTypeError("a CAN ID is at most 29 bits")
    return n


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bench", action="store_true", help="confirm the CANPico is on a bench bus, not a car (required)")
    ap.add_argument("--port", help="the CANPico's serial port (default: found automatically)")
    ap.add_argument("--bitrate", type=int, default=500000, choices=sorted(PROFILES))
    ap.add_argument("--car", choices=sorted(ecu.PROFILES), default="420R",
                    help="whose broadcast: the 420R (measured) or the 620R (inferred). Default 420R")
    ap.add_argument("--held", action="store_true", help="hold idle values instead of the made-up drive")
    ap.add_argument("--delay-ms", type=int, default=0, help="wait this long before each answer (default 0)")
    ap.add_argument("--unanswered", type=int, default=0, metavar="PERCENT",
                    help="leave this share of read requests unanswered (default 0)")
    ap.add_argument("--broadcast-id", type=hex_id, metavar="HEX",
                    help="send the broadcast on this ID instead (29-bit above 7FF), not the car's")
    ap.add_argument("--seconds", type=float, help="stop after this long (default: until Ctrl-C)")
    a = ap.parse_args(argv)
    if not a.bench:
        sys.exit("The simulated ECU transmits on the ECU's IDs, so it only runs on a bench. Wire the CANPico "
                 "straight to the dash or node (never to a car) and run it again with --bench.")
    if not 0 <= a.delay_ms <= 1000:
        sys.exit("--delay-ms must be 0 to 1000")
    if not 0 <= a.unanswered <= 100:
        sys.exit("--unanswered must be 0 to 100")
    profile = ecu.PROFILES[a.car]
    bid = (a.broadcast_id, a.broadcast_id > 0x7FF) if a.broadcast_id is not None else None
    drive = simulator.Drive()

    def update(t):
        return simulator.scene(profile, simulator.HELD if a.held else drive.values(t))

    shown_id = bid[0] if bid else profile.id
    print(WARNING)
    print(f"simulating the {profile.name}'s ECU ({'inferred' if profile.inferred else 'measured'}): "
          f"its broadcast on 0x{shown_id:X}, {'held values' if a.held else 'a made-up drive'}, "
          f"answers after {a.delay_ms} ms, {a.unanswered}% unanswered, at {a.bitrate // 1000} kbit/s. "
          "Ctrl-C to stop.")
    stop_request = Stop()
    with on_signals(stop_request):
        try:
            r = simulator.simulate(a.port or find_port(), update, profile=profile, bitrate=a.bitrate,
                                   delay_ms=a.delay_ms, unanswered=a.unanswered, seconds=a.seconds,
                                   stop=stop_request, on_event=show, broadcast_id=bid)
        except BoardError as e:
            sys.exit(str(e))
    s = r.state
    print(f"\n\n{r.elapsed:.1f} s: broadcast frames sent {s.get('sent', '?')}, skipped {s.get('skipped', '?')}; "
          f"read requests answered {s.get('answered', '?')}, unanswered {s.get('unanswered', '?')}, "
          f"dropped {s.get('dropped', '?')}")
    if s.get("gap_max_us"):
        print(f"  within requests, frames came at most {s['gap_max_us']} µs apart (mean {s['gap_mean_us']} µs)")
    if s.get("status"):
        print(f"  CANPico at the end: {s['status']}")
    if r.why:
        print(f"  {r.why}.")
    if s.get("skipped") or s.get("dropped"):
        print("  Skipped or dropped frames found the transmit queue full: turn acknowledging on in the dash or "
              "node (can ack on), or check the wiring and termination.")
    if r.offline:
        print("  The CANPico is offline.")
    else:
        print(f"  The CANPico didn't confirm it's offline. It goes offline by itself {QUIET_MS // 1000} s after "
              "the laptop stops talking to it; check before rewiring.")
    if r.failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
