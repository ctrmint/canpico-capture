#!/usr/bin/env python3
"""Flood a CAN bus from a Canis Labs CANPico: frames made on the board itself, at a set rate, a
bus load, in bursts, as fast as the bus takes them, or a ramp of rates, with the rate reached
measured from the board's own transmit times. BENCH ONLY.

The CANPico transmits as fast as it's set to, so this is for a bench: the CANPico wired straight
to a dash or a CAN node, never to a car. It refuses to run without --bench, and goes offline at
once if the ECU's traffic appears on the bus.

    python3 canpico_flood.py --bench --id 18FF0001 --data 21 --rate 2000 --seconds 10
    python3 canpico_flood.py --bench --id 18FF0001 --data 21 --fill counter --max --seconds 10
    python3 canpico_flood.py --bench --ids 100-1FF --data A5 --load 50 --seconds 10
    python3 canpico_flood.py --bench --id 123 --data A5 --burst 20 --every 50 --seconds 10
    python3 canpico_flood.py --bench --id 18FF0001 --data 21 --ramp 500:3500:500 --step-seconds 5

IDs of up to three hex digits are 11-bit; longer ones 29-bit. --data gives the leading bytes;
--fill says what follows them, up to --dlc bytes: zeros (fixed), a counter, or random bytes. Keep
byte 0 outside the broadcast's row numbers (1 to 8 and FF) on a bench with a CAN node, so the
node can't take the flood for an ECU's broadcast. Nothing is ever sent on the ECU's request ID,
0x0CBE1101: ranges and random IDs skip it.

**Something on the bus must acknowledge the frames:** the dash with acknowledging on, or a CAN
node in an acknowledging mode. It stops after 6 s with nothing acknowledged.

**The CANPico is always left offline:** at the end, on Ctrl-C, SIGTERM or SIGHUP, on an error,
and if this side dies: the board goes offline by itself when it hears nothing from the laptop
for 2 s.

Needs Python 3.9+ and pyserial.
"""
import argparse
import sys

from canpico import create, flood
from canpico.board import PROFILES, QUIET_MS, BoardError, find_port
from canpico.flood import WARNING, Plan
from canpico.stopping import Stop, on_signals


def an_id(text):
    try:
        return create.parse_id(text)
    except create.Invalid as e:
        raise argparse.ArgumentTypeError(str(e)) from None


def a_range(text):
    lo, sep, hi = text.partition("-")
    if not sep:
        raise argparse.ArgumentTypeError("a range: LOW-HIGH, e.g. 100-1FF")
    (a, ea), (b, eb) = an_id(lo), an_id(hi)
    if ea != eb:
        raise argparse.ArgumentTypeError("both ends 11-bit (up to 3 hex digits) or both 29-bit")
    return a, b, ea


def a_ramp(text):
    try:
        start, stop, step = (int(x) for x in text.split(":"))
    except ValueError:
        raise argparse.ArgumentTypeError("FROM:TO:STEP in frames a second, e.g. 500:3500:500") from None
    return start, stop, step


def per_second(rate):
    return f"{rate:,.0f} a second" if rate else "as fast as the bus takes them"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bench", action="store_true", help="confirm the CANPico is on a bench bus, not a car (required)")
    ap.add_argument("--port", help="the CANPico's serial port (default: found automatically)")
    ap.add_argument("--bitrate", type=int, default=500000, choices=sorted(PROFILES))
    ids = ap.add_mutually_exclusive_group(required=True)
    ids.add_argument("--id", type=an_id, metavar="HEX", help="one ID")
    ids.add_argument("--ids", type=a_range, metavar="LOW-HIGH", help="a range of IDs, in turn")
    ids.add_argument("--random-ids", type=a_range, metavar="LOW-HIGH", help="random IDs in a range")
    ap.add_argument("--data", default="", metavar="HEX", help="the leading data bytes (default none)")
    ap.add_argument("--fill", choices=list(flood.FILLS), default="fixed",
                    help="after the leading bytes: zeros (fixed, the default), a counter, or random bytes")
    ap.add_argument("--dlc", type=int, default=8, help="data bytes in each frame (default 8)")
    pace = ap.add_mutually_exclusive_group(required=True)
    pace.add_argument("--rate", type=int, metavar="FPS", help="frames a second")
    pace.add_argument("--load", type=float, metavar="PERCENT", help="a bus load, without stuff bits")
    pace.add_argument("--max", action="store_true", help="as fast as the bus takes them")
    pace.add_argument("--burst", type=int, metavar="N", help="N frames back to back, every --every ms")
    pace.add_argument("--ramp", type=a_ramp, metavar="FROM:TO:STEP", help="a ramp of rates, frames a second")
    ap.add_argument("--every", type=int, default=0, metavar="MS", help="ms between bursts")
    ap.add_argument("--step-seconds", type=float, default=5.0, help="seconds at each rate of a ramp (default 5)")
    ap.add_argument("--seconds", type=float, help="stop after this long (default: until Ctrl-C; a ramp's own length)")
    a = ap.parse_args(argv)
    if not a.bench:
        sys.exit("The flood transmits as fast as it's set to, so it only runs on a bench. Wire the CANPico "
                 "straight to the dash or node (never to a car) and run it again with --bench.")
    try:
        data = create.parse_data(a.data)
    except create.Invalid as e:
        sys.exit(str(e))
    if a.id is not None:
        (lo, ext), hi, pick = a.id, None, "one"
    else:
        lo, hi, ext = a.ids or a.random_ids
        pick = "range" if a.ids else "random"
    plan = Plan(lo, hi, ext=ext, pick=pick, lead=data, dlc=a.dlc, fill=a.fill)
    ramp = None
    try:
        if a.rate is not None:
            plan.rate = a.rate
        elif a.load is not None:
            plan.rate = flood.rate_for_load(a.load, plan, a.bitrate)
        elif a.burst is not None:
            plan.burst, plan.every = a.burst, a.every
        elif a.ramp:
            ramp = flood.ramp_rates(*a.ramp)
            plan.rate = ramp[0]
        plan.check()
    except flood.Invalid as e:
        sys.exit(str(e))
    print(WARNING)
    if ramp:
        how = f"a ramp from {ramp[0]:,} to {ramp[-1]:,} a second, {len(ramp)} steps of {a.step_seconds:g} s"
        print(f"flooding: {plan.ids_text()}, {plan.data_text()}, {how}, at {a.bitrate // 1000} kbit/s. "
              "Ctrl-C to stop.")
    else:
        print(f"flooding: {plan.describe()}, at {a.bitrate // 1000} kbit/s. The bus takes about "
              f"{flood.max_rate(plan, a.bitrate):,} a second at most, fewer with stuff bits. Ctrl-C to stop.")

    def show(event):
        if isinstance(event, flood.Progress):
            got = "–" if event.reached is None else f"{event.reached:,.0f} reached ({event.load:.0f}% of the bus)"
            print(f"\r{event.elapsed:5.0f} s: {per_second(event.rate)} set, {got}, {event.sent:,} sent, "
                  f"{event.skipped:,} skipped   ", end="", flush=True)

    stop_request = Stop()
    with on_signals(stop_request):
        try:
            r = flood.flood(a.port or find_port(), plan, seconds=a.seconds, ramp=ramp, step_seconds=a.step_seconds,
                            bitrate=a.bitrate, stop=stop_request, on_event=show, guard=True)
        except BoardError as e:
            sys.exit(str(e))
    s = r.state
    print()
    print()
    line = f"{r.elapsed:.1f} s: {s.get('sent', 0):,} frames sent"
    if r.reached is not None and not r.steps:                     # a ramp's steps say what each reached
        line += (f", reached about {r.reached:,.0f} a second ({flood.load_for(r.reached, plan, a.bitrate):.0f}% of "
                 f"the bus at {a.bitrate // 1000} kbit/s, without stuff bits)")
    print(line + f", {s.get('skipped', 0):,} skipped")
    for st in r.steps:
        got = "nothing sent" if st.reached is None else (
            f"reached about {st.reached:,.0f} ({flood.load_for(st.reached, plan, a.bitrate):.0f}%)")
        print(f"  {st.rate:,} a second: {got}, {st.sent:,} sent, {st.skipped:,} skipped")
    if s.get("status"):
        print(f"  CANPico at the end: {s['status']}")
    if r.why:
        print(f"  {r.why}.")
    if s.get("skipped"):
        print("  Skipped frames were due with no room in the transmit queue: the bus took fewer than asked.")
    if r.offline:
        print("  The CANPico is offline.")
    else:
        print(f"  The CANPico didn't confirm it's offline. It goes offline by itself {QUIET_MS // 1000} s after "
              "the laptop stops talking to it; check before rewiring.")
    if r.failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
