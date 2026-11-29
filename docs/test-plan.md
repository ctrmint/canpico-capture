# Test plan

## Host tests (`make test`, and CI on every push)

These run `tests/test_capture.py` through a fake CANPico. It behaves like the board:
silent until the recorder is uploaded, then the recorder's lines, then `OFFLINE` after
Ctrl-C. The frames are made up. The pcap is read back by a small reader in the test,
written from the format, not from the code under test.

| Test | Shows | Requirement |
|---|---|---|
| Every frame is in the pcap as sent | ID, 29-bit flag, remote flag and data of every frame | CAP-01 |
| Timestamps survive the timer wrapping | In order across a wrap 2 s in, and the right total span | CAP-03 |
| candump log | One line per frame; 8 or 3 hex digit IDs; `#R` for remote frames | CAP-07 |
| Summary | Per-ID counts, error events by kind, the privacy reminder | CAP-04, CAP-06 |
| Listen-only by default, always left offline | The uploaded code is listen-only with no beacon; the recorder is stopped, and the CANPico is switched offline | CAP-02, CAP-05 |
| Ack mode | `--mode ack` uploads acknowledge-only | CAP-02 |
| Bench beacon | Transmits only with `--bench-beacon`, and warns | CAP-02 |

Mutation checks when the tests were written: losing the 32-bit wrap, and dropping
the 29-bit flag, each fail a test.

### Replay (`tests/test_replay.py`)

Through a fake CANPico running the replayer. The recordings are built in the test from
made-up frames, with writers written from the formats, not from the code under test.

| Test | Shows | Requirement |
|---|---|---|
| pcap: microseconds, nanoseconds, big-endian | Every frame read back exactly; an error frame dropped | CAP-08 |
| pcapng | Nanosecond `if_tsresol`, and packets on a non-CAN interface ignored | CAP-08 |
| candump log, mbetool CSV | Every frame read back; a CAN FD line left out | CAP-08 |
| Wrong link type | Refused with the link type named | CAP-08 |
| Window, IDs, remote frames | `--start`/`--seconds` and `--id` choose the right frames; remote frames are counted and left out | CAP-08 |
| Timing | No frame is handed over early, nor more than a step late, at `--speed 2` | CAP-08 |
| Refuses without `--bench` | Exits with the reason, and the port is never opened | CAP-09 |
| End to end | The warning; normal mode at the chosen bitrate; never waiting on a full queue; offline in `finally`; every data frame sent in order; `END`; back to the REPL | CAP-08, CAP-09 |
| Skips explained | Skipped frames are reported with the likely cause | CAP-09 |

Mutation checks when the tests were written: each of these fails a test:
- dropping the `--bench` check;
- a send that waits on a full queue;
- handing frames over early;
- swapping the 29-bit flag;
- removing the offline step;
- replaying remote frames.

## On hardware

| Check | How | Pass | Status |
|---|---|---|---|
| **Live recording on the bench** | The CANPico on a bus with the dash, `--bench-beacon`, and the dash polling | The pcap shows the dash's read requests, `0x0CBE1101` only. `mbetool can-summary` reads it | To do |
| **The car's rate** | Record a second node replaying a car capture at its recorded rate (about 400 frames a second) | Every frame recorded (the counts match the replay), no USB backlog | To do |
| **In the car, listen-only** | The logger project's ADR 0009 stage 1, with Easimap reading | The ECU's broadcast and Easimap's traffic, and no frames from the dash. The CANPico's error counters stay at 0 | **Done in part, 2026-11-27.** At the 420R's OBD port with Easimap reading, it recorded the ECU's broadcast and Easimap's requests and replies, about 550 frames a second, and `mbetool can-summary` read the file. The dash wasn't on the bus, and the error counters weren't noted, so those two points are still to show |
| **Replay into a device** | `./replay --bench` of a recording into the dash or a CAN node, wired straight to it, with the device acknowledging | The device locks onto the broadcast and shows its values. The summary shows 0 skipped and the CANPico's counters at 0 | To do with `./replay`. **The scratch rig did this on 2026-11-27:** 19,793 frames in 56.8 s and 13,795 in 32.7 s into the dash, with 0 skipped and TEC and REC at 0 |
| **Always offline afterwards** | Ctrl-C, `--seconds`, and pulling the USB cable mid-recording | A later recording starts cleanly. With USB pulled, the board restarts with CAN off | To do |

Keep the evidence (`can-summary` output, counts, the controller's status) with the
logger project's private evidence. **Not the recordings themselves**: they stay off
GitHub.
