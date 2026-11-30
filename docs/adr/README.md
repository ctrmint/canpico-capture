# Architecture decision records

Each ADR records one decision: its context, what was decided, and what follows. A
later ADR amends or supersedes an earlier one, and says so; accepted ADRs aren't
rewritten.

| ADR | Decision | Status |
|---|---|---|
| [0001](0001-canpico-recorder.md) | Record with a CANPico running Canis Labs' MicroPython, through an uploaded recorder, to pcap; listen-only by default | Accepted |
| [0002](0002-bench-only-replay.md) | Replay recordings through the CANPico as a separate command that only runs with `--bench`, skips rather than waits, and leaves the CANPico offline | Accepted |
