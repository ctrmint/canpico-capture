# Architecture decision records

Each ADR records one decision: its context, what was decided, and what follows. A
later ADR amends or supersedes an earlier one, and says so; accepted ADRs aren't
rewritten.

| ADR | Decision | Status |
|---|---|---|
| [0001](0001-canpico-recorder.md) | Record with a CANPico running Canis Labs' MicroPython, through an uploaded recorder, to pcap; listen-only by default | Accepted |
| [0002](0002-bench-only-replay.md) | Replay recordings through the CANPico as a separate command that only runs with `--bench`, skips rather than waits, and leaves the CANPico offline | Accepted |
| [0003](0003-gnome-app.md) | A GNOME desktop app (GTK 4, libadwaita) over one core with the command line; transmitting armed per connection, behind a car guard; the ECU simulator moved here; faults only from the controller | Accepted |
| [0004](0004-bench-instrument-look.md) | The app looks and reads like a bench instrument: a panel with dark screens, readouts, lamps beside words, the bench interlock shown with its reasons, identity colours for the ECU's IDs; amends 0003's item 9 | Proposed |
