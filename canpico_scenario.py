#!/usr/bin/env python3
"""Run test scenarios on a Canis Labs CANPico: steps that listen, acknowledge, send made-up frames
or simulate the ECU, with checks on what each counts, and a Markdown and a JSON report of each run.

    python3 canpico_scenario.py list                       # the starter set (scenarios/)
    python3 canpico_scenario.py check my.scenario          # read it, without a board
    python3 canpico_scenario.py run scenarios/quiet-bus.scenario
    python3 canpico_scenario.py run --bench scenarios/acknowledged.scenario --reports ~/reports

The format is in docs/scenarios.md. Made-up data only: no step reads a recording.

**A scenario that sends or simulates TRANSMITS, so it only runs with --bench:** the CANPico wired
to a bench bus, never to a car. Before each step that transmits it listens for 2 s and stops if
any of the ECU's traffic is heard; the board's own guard stops a step at once if it appears.

**The CANPico is always left offline:** after every step, on Ctrl-C, SIGTERM or SIGHUP, and on
an error.

The exit status is 0 only if every scenario passed. Needs Python 3.9+ and pyserial.
"""
import argparse
import os
import sys

from canpico import boundary, scenario
from canpico.board import PROFILES, BoardError, find_port, info
from canpico.stopping import Stop, on_signals

WARNING = ("*** BENCH ONLY: this scenario TRANSMITS on the bus. Never connect the CANPico to a car "
           "for it. ***")


def load_all(paths):
    out, bad = [], False
    for p in paths:
        try:
            out.append((p, scenario.load(p)))
        except (scenario.Invalid, OSError, UnicodeDecodeError) as e:
            print(f"{p}: {e}", file=sys.stderr)
            bad = True
    return out, bad


def cmd_list(a):
    folder = a.folder or scenario.starter_folder()
    found = scenario.listing(folder)
    if not found:
        print(f"No scenarios in {folder}.")
        return 0
    for p, sc in found:
        if isinstance(sc, Exception):
            print(f"{os.path.basename(p)}: can't be read: {sc}")
            continue
        kind = "transmits, --bench" if sc.transmits else "listens only"
        print(f"{os.path.basename(p)}: {sc.title} ({kind}, about {sc.seconds:.0f} s)")
        if sc.needs:
            print(f"    needs {sc.needs}")
        if sc.mode:
            print(f"    the device in {sc.mode}: it may send {boundary.allowed(sc.mode)}")
    return 0


def cmd_check(a):
    found, bad = load_all(a.files)
    for p, sc in found:
        n = len(sc.steps)
        print(f"{p}: {sc.title}: {n} step{'s' if n != 1 else ''}, about {sc.seconds:.0f} s, "
              f"{'transmits' if sc.transmits else 'listens only'}")
        if sc.mode:
            print(f"  the device in {sc.mode}: every step but a wait checks it sends {boundary.allowed(sc.mode)}")
        for i, st in enumerate(sc.steps, 1):
            checks = ", ".join(c.text() for c in st.checks if not c.boundary)
            print(f"  {i}. {st.describe()}" + (f": expect {checks}" if checks else ""))
    return 1 if bad else 0


def show(event):
    if isinstance(event, scenario.Guarding):
        print(f"  listening {scenario.LISTEN:g} s first (the car guard)...", flush=True)
    elif isinstance(event, scenario.StepStarted):
        print(f"  {event.index + 1}. {event.step.describe()}...", flush=True)
    elif isinstance(event, scenario.StepEnded):
        o = event.outcome
        for c, w, g, p in o.checks:
            print(f"     {'pass' if p else 'FAIL'}: {c.text()}{' (the boundary)' if c.boundary else ''} "
                  f"(got {'nothing' if g is None else g})", flush=True)
        for h in o.outside:
            print(f"       outside the boundary: {h.text()}", flush=True)
        if o.why:
            print(f"     {o.why}", flush=True)


def cmd_run(a):
    found, bad = load_all(a.files)
    if bad:
        return 1
    if any(sc.transmits for _, sc in found) and not a.bench:
        sys.exit("A scenario here sends or simulates, so it transmits on the bus: it only runs on a bench. Wire "
                 "the CANPico to a bench bus (never to a car) and run it again with --bench.")
    if any(sc.transmits for _, sc in found):
        print(WARNING)
    port = a.port or find_port()
    stop = Stop()
    results = []
    with on_signals(stop):
        try:
            firmware = info(port)
        except BoardError as e:
            sys.exit(str(e))
        version = scenario.version()
        for p, sc in found:
            if stop.requested:
                break
            print(f"{sc.title} ({os.path.basename(p)})" + (f": needs {sc.needs}" if sc.needs else ""), flush=True)
            report = scenario.run(sc, port, bitrate=a.bitrate, stop=stop, on_event=show, firmware=firmware,
                                  version=version)
            md, _ = scenario.write_report(report, a.reports)
            word = {"passed": "Passed", "failed": "FAILED", "stopped": "Stopped"}[report.result]
            print(f"  {word}" + (f": {report.why}" if report.why else "") + f". Report: {md}", flush=True)
            results.append(report.result)
    print(f"\n{results.count('passed')} of {len(found)} passed. The CANPico is offline.")
    return 0 if results and all(r == "passed" for r in results) and len(results) == len(found) else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("list", help="the scenarios in a folder (default: the starter set)")
    p.add_argument("folder", nargs="?")
    p = sub.add_parser("check", help="read scenario files without a board")
    p.add_argument("files", nargs="+")
    p = sub.add_parser("run", help="run scenario files on the CANPico, one after another")
    p.add_argument("files", nargs="+")
    p.add_argument("--bench", action="store_true",
                   help="confirm the CANPico is on a bench bus, not a car (required for a scenario that transmits)")
    p.add_argument("--port", help="the CANPico's serial port (default: found automatically)")
    p.add_argument("--bitrate", type=int, default=500000, choices=sorted(PROFILES))
    p.add_argument("--reports", default="reports", help="where the reports go (default: ./reports)")
    a = ap.parse_args(argv)
    return {"list": cmd_list, "check": cmd_check, "run": cmd_run}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
