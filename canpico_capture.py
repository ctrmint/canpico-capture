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

Frames the CANPico couldn't keep are counted, shown while recording and at the end, and
marked where they happened: an RX-overflow error frame in the pcap, a comment in the log.

Stopping: Ctrl-C, SIGTERM or SIGHUP, also when started in the background. If this side
dies some other way, the CANPico goes offline by itself 2 s later.

A capture of your car is private vehicle data (it includes the ECU's ID string in
Easimap's identify reply): keep it off GitHub and out of the repositories.

Needs Python 3.8+ and pyserial.
"""
import argparse
import sys
import time

from canpico import recorder
from canpico.board import PROFILES, QUIET_MS, BoardError, stop
from canpico.board import find_port as _find_port
from canpico.stopping import Stop, on_signals

# The node's tools/ecu_sim.py uses find_port, PROFILES and stop from here, until the simulator
# moves into this repository (#14, phase 5).
__all__ = ["main", "find_port", "PROFILES", "stop"]


def find_port():
    """The CANPico's port, or exit saying there's none."""
    try:
        return _find_port()
    except BoardError as e:
        sys.exit(str(e))


def show(event):
    if isinstance(event, recorder.Started):
        print(f"recording {event.bitrate // 1000} kbit/s, {event.mode.lower().replace('_', '-')}, to {event.pcap}"
              f"{' and ' + event.log if event.log else ''}. Ctrl-C to stop.")
    elif isinstance(event, recorder.Progress):
        top = ", ".join(f"{k} {v}" for k, v in event.busiest)
        print(f"\r{event.elapsed:6.0f} s  {event.frames} frames ({event.rate:.0f}/s)"
              f"  errors {event.errors}  missed {event.missed}  {top}   ", end="", flush=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-o", "--out", help="pcap file (default canpico-YYYYMMDD-HHMMSS.pcap here)")
    ap.add_argument("--port", help="the CANPico's serial port (default: found automatically)")
    ap.add_argument("--bitrate", type=int, default=500000, choices=sorted(PROFILES))
    ap.add_argument("--mode", choices=("listen", "ack"), default="listen")
    ap.add_argument("--seconds", type=float, help="stop after this long (default: until Ctrl-C)")
    ap.add_argument("--log", action="store_true", help="also write a candump-style .log next to the pcap")
    ap.add_argument("--bench-beacon", action="store_true",
                    help="BENCH ONLY: send a frame on 0x0CBB0001 every 10 ms so a dash has traffic")
    a = ap.parse_args(argv)

    if a.bench_beacon:
        print("*** BENCH ONLY: --bench-beacon TRANSMITS on the bus. Never use it on the car. ***")
    out = a.out or time.strftime("canpico-%Y%m%d-%H%M%S.pcap")
    port = a.port or find_port()
    stop_request = Stop()
    with on_signals(stop_request):
        try:
            r = recorder.record(port, out, bitrate=a.bitrate, mode=a.mode, beacon=a.bench_beacon, log=a.log,
                                seconds=a.seconds, stop=stop_request, on_event=show)
        except BoardError as e:
            sys.exit(str(e))
        except OSError as e:
            sys.exit(f"Can't write the recording: {e}")
    rec = r.recorder
    print(f"\n\n{rec.frames} frames in {r.elapsed:.1f} s written to {out}")
    for k, v in sorted(rec.ids.items(), key=lambda kv: -kv[1]):
        print(f"  {k:>18}  {v}")
    if rec.errors:
        print(f"  error events: {rec.errors} ({', '.join(f'{k} {v}' for k, v in rec.err_kinds.items())})")
    if rec.missed:
        print("  MISSED: this recording is incomplete. Each place is marked: an RX-overflow error frame "
              "in the pcap" + (", a comment in the log." if r.log else "."))
    if rec.overflows:
        times = "once" if rec.overflows == 1 else f"{rec.overflows} times"
        print(f"  the CANPico's receive queue was full {times}: {rec.missed_frames} frames "
              f"and {rec.missed_errors} error events lost")
    if rec.usb_lost or rec.damaged:
        print(f"  lost between the CANPico and the laptop: {rec.usb_lost} records (frames or error "
              f"events), {rec.damaged} damaged lines")
    if rec.unknown:
        print(f"  {rec.unknown} records of a kind this script doesn't know were left out")
    if rec.status:
        print(f"  CANPico at the end: {rec.status}")
    if r.reason:
        print(r.reason)
    if r.offline:
        print("The CANPico is offline.")
    else:
        print(f"The CANPico didn't confirm it's offline. It goes offline by itself {QUIET_MS // 1000} s after "
              "the laptop stops writing to it; to be sure, unplug its USB.")
    print("A capture of your car is private: keep it off GitHub and out of the repositories.")
    if r.failed:
        sys.exit(1)



if __name__ == "__main__":
    main()
