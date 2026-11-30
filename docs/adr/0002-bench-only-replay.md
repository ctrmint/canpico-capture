# ADR 0002: Replay recordings through the CANPico, as a separate bench-only command

- Status: accepted (owner request, #7, 2026-11-29)
- Date: 2026-11-29

## Context

- **What was done:** on 2026-11-27 the CANPico played recorded 420R traffic into the 7-inch dash on the bench, with quick scripts. The dash found the bitrate and showed the engine values. The scripts lived in a session's scratch folder, which a reboot clears.
- **Why it's needed again:** the CAN node (`ctrmint/caterham-can-node`) has its first bench test still to do (its issue #10). Playing the car's broadcast into it, at the real rate, is the obvious first test.
- **The risk:** replay transmits every frame. On a car, it would put a second copy of the ECU's traffic on the bus.
- **The lesson from the first version:** it hung when nothing acknowledged its frames. `send_frame` waited on a full transmit queue.

## Decision

1. **A separate command,** `./replay` (`canpico_replay.py`), not a mode of `./capture`. The recorder stays listen-only by default, and nothing about recording changes.
2. **It refuses to run without `--bench`,** and prints a warning every time. There's no way to replay without saying it's a bench.
3. **It never waits on a full transmit queue.** When there's no send space, it skips the frame and counts it. The summary explains what skips usually mean: nothing acknowledged the frames.
4. **The CANPico is always left offline,** as the recorder leaves it: at the end, on Ctrl-C, and on an error.
5. **Classical data frames only.** Remote frames are counted and left out; error frames and CAN FD lines are dropped.
6. **It reads the formats in use:** pcap and pcapng (`LINKTYPE_CAN_SOCKETCAN`), `candump -L` logs, and `mbetool can-dump` CSV.

## Consequences

- **The CANPico can now drive a bus for as long as a recording lasts,** or longer with `--loop`. The safeguards are the `--bench` flag, the warning, and the docs. Nothing can tell a bench from a car electrically.
- **Something must acknowledge the frames,** such as the dash with acknowledging on or a node in an acknowledging mode, or replay only fills the queue.
- **Third-party recordings,** such as the reference captures, can be replayed from where they are. They're never copied into this repository.
