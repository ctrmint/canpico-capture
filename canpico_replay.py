#!/usr/bin/env python3
"""Replay a CAN recording through a Canis Labs CANPico, at its recorded timing. BENCH ONLY.

The CANPico transmits every frame, so this is for a bench: the CANPico wired straight to
a dash or a CAN node, never to a car. It refuses to run without --bench.

    python3 canpico_replay.py --bench recording.pcap
    python3 canpico_replay.py --bench --id 0x0CBB0001 --loop recording.pcap   # the broadcast, over and over
    python3 canpico_replay.py --bench --start 10 --seconds 30 --speed 2 recording.log

Reads pcap and pcapng (LINKTYPE_CAN_SOCKETCAN, as canpico_capture.py, candump and Wireshark
write them), candump -L text logs, and the CSV from mbetool's can-dump. Classical data
frames only: remote frames are counted and left out. On the ECU's request ID 0x0CBE1101, only
read requests are sent: any other frame there is counted and left out (no ECU writes).

**Something on the bus must acknowledge the frames:** the dash with acknowledging on, or a
CAN node in an acknowledging mode. Otherwise the controller resends its first frame
endlessly; the replay stops after 6 s of that and says so.

**The CANPico is always left offline:** at the end, on Ctrl-C, SIGTERM or SIGHUP, on an
error, and if this side dies: the board goes offline by itself when it hears nothing from
the laptop for 2 s. It never waits: frames the controller has no room for are skipped,
and frames the CANPico can't take in time over USB are dropped as late, all counted.

Needs Python 3.8+ and pyserial.
"""
import argparse
import sys

from canpico import replayer
from canpico.board import PROFILES, QUIET_MS, BoardError, find_port
from canpico.ecu import REQUEST_ID, only_read_requests
from canpico.files import load_frames
from canpico.replayer import WARNING, select
from canpico.stopping import Stop, on_signals


def show(event):
    print(f"\r{event.handed} frames handed over · sent {event.sent} · "
          f"skipped {event.skipped} · late {event.late}   ", end="", flush=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("recording", help="pcap, pcapng, candump -L log, or mbetool can-dump CSV")
    ap.add_argument("--bench", action="store_true", help="confirm the CANPico is on a bench bus, not a car (required)")
    ap.add_argument("--port", help="the CANPico's serial port (default: found automatically)")
    ap.add_argument("--bitrate", type=int, default=500000, choices=sorted(PROFILES))
    ap.add_argument("--id", action="append", default=[], help="play only this CAN ID (hex, repeatable)")
    ap.add_argument("--start", type=float, default=0.0, help="start this many seconds into the recording")
    ap.add_argument("--seconds", type=float,
                    help="play this many seconds of the recording, from --start (default: to the end). "
                         "A stretch of the recording, not a run time: with --loop, it plays again and again")
    ap.add_argument("--speed", type=float, default=1.0, help="playback speed (default 1: as recorded)")
    ap.add_argument("--loop", action="store_true", help="play it again and again until Ctrl-C")
    a = ap.parse_args(argv)
    if not a.bench:
        sys.exit("Replay transmits every frame on the bus, so it only runs on a bench. Wire the CANPico "
                 "straight to the dash or node (never to a car) and run it again with --bench.")
    if a.speed <= 0:
        sys.exit("--speed must be above 0")
    try:
        frames = load_frames(a.recording)
        ids = {int(x, 16) for x in a.id}
    except (OSError, ValueError) as e:
        sys.exit(f"Can't read {a.recording}: {e}")
    chosen, remote = select(frames, ids, a.start, a.seconds)
    chosen, refused = only_read_requests(chosen)
    if not chosen:
        sys.exit("No frames to play with those options.")
    print(WARNING)
    span = chosen[-1].t - chosen[0].t
    print(f"replaying {len(chosen)} frames ({span:.1f} s recorded, x{a.speed:g}{', looping' if a.loop else ''}) "
          f"at {a.bitrate // 1000} kbit/s. Ctrl-C to stop.")
    if remote:
        print(f"  {remote} remote frames left out (classical data frames only)")
    if refused:
        print(f"  {refused} frames on 0x{REQUEST_ID:08X} left out: only read requests may be sent to the ECU")
    stop_request = Stop()
    with on_signals(stop_request):
        try:
            r = replayer.replay(a.port or find_port(), chosen, speed=a.speed, loop=a.loop, bitrate=a.bitrate,
                                stop=stop_request, on_event=show)
        except BoardError as e:
            sys.exit(str(e))
    state = r.state
    rounds = f" ({state['rounds']} rounds)" if a.loop else ""
    print(f"\n\n{state['handed']} frames handed over in {r.elapsed:.1f} s{rounds}: "
          f"sent {state.get('sent', '?')}, skipped {state.get('skipped', '?')}, late {state['late']}")
    if state.get("status"):
        print(f"  CANPico at the end: {state['status']}")
    if r.why:
        print(f"  {r.why}.")
    if (r.why or "").startswith("Stopped: nothing") or state.get("skipped"):
        print("  Nothing acknowledged the frames, or not fast enough: turn acknowledging on in the dash or node "
              "(can ack on), or check the wiring and termination. Skipped frames found the transmit queue full.")
    if state["late"]:
        print("  Late frames: the CANPico couldn't take them over USB as fast as the recording needs. "
              "Try a lower --speed.")
    if state.get("bad"):
        print(f"  {state['bad']} lines reached the CANPico damaged and were dropped.")
    if r.offline:
        print("  The CANPico is offline.")
    else:
        print(f"  The CANPico didn't confirm it's offline. It goes offline by itself {QUIET_MS // 1000} s after "
              "the laptop stops talking to it; check before rewiring.")
    if r.failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
