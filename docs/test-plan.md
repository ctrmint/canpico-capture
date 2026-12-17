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
made-up frames, with writers written from the formats, not from the code under test. The
lines the replay sends are read with the record layout found on the board (below), not with
the code under test.

| Test | Shows | Requirement |
|---|---|---|
| pcap: microseconds, nanoseconds, big-endian | Every frame read back exactly; an error frame dropped | CAP-08 |
| pcapng | Nanosecond `if_tsresol`, and packets on a non-CAN interface ignored | CAP-08 |
| candump log, mbetool CSV | Every frame read back; a CAN FD line left out | CAP-08 |
| Wrong link type | Refused with the link type named | CAP-08 |
| Window, IDs, remote frames | `--start`/`--seconds` and `--id` choose the right frames; remote frames are counted and left out | CAP-08 |
| Timing | Every frame in order, none handed over early nor more than a step late, at `--speed 2` | CAP-08 |
| Partial writes | A port taking 7 bytes at a time: every byte goes, whole lines, in order, and nothing waits | CAP-09 |
| A busy link | Due frames wait and share the next line; frames more than 50 ms behind are dropped as late; a backlog in the driver counts as busy | CAP-09 |
| Keep-alive | A 3 s gap in the recording: a line at least every 0.5 s | CAP-09 |
| Nothing acknowledging | Queued with none sent for 6 s: it stops with the reason. A slow start (a node's bitrate search) isn't taken for it | CAP-09 |
| Refuses without `--bench` | Exits with the reason, and the port is never opened | CAP-09 |
| End to end | The warning; normal mode at the chosen bitrate; the FIFO queue; never waiting on a full queue; offline in `finally` and after 2 s with no line; every data frame sent, in order; `END`; back to the REPL | CAP-08, CAP-09 |
| Signals | SIGINT (also arriving ignored, as from a shell's `&`), SIGTERM and SIGHUP each end it with `END`, and it's offline; the handlers are put back; SIGHUP stays ignored under `nohup` | CAP-09 |
| No answer | No answer to `END`: Ctrl-C, then offline. No answer at all: it says so, exit status 1 | CAP-09 |
| A lost port | Reported, exit status 1 | CAP-09 |
| Skips explained | Skipped frames are reported with the likely cause | CAP-09 |
| `--help` | `--seconds` is a stretch of the recording, not a run time | CAP-08 |

### The replayer's own code (`tests/test_replay_board.py`)

`REPLAY_CODE`, the MicroPython the board runs, executed under CPython with stand-ins for
`rp2`, `utime`, `ubinascii` and `uselect`, and a clock the stand-ins move. Their
`CANFrame.from_bytes` reads the 19-byte layout probed on the board on 2026-12-16; their
transmit queue only accepts `fifo=True`, and refuses more frames than it has room for.

| Test | Shows | Requirement |
|---|---|---|
| Records match the board's layout | 11 and 29-bit IDs at their limits, 0 to 8 data bytes; lines of 16 frames at most | CAP-08 |
| In order, then offline | Every frame through the FIFO queue in order; at `END`, the last status and `OFFLINE end`, the controller offline | CAP-08, CAP-09 |
| Offline by itself | 2 s after the last line, `OFFLINE quiet` and the controller offline | CAP-09 |
| Keep-alives | `K` lines hold it online through 6 s | CAP-09 |
| A full queue | Sends what fits, counts the rest as skipped | CAP-09 |
| `sent` | Counts transmit events (acknowledged frames), not frames queued | CAP-09 |
| Damaged lines | Counted and skipped; it carries on | CAP-09 |
| Ctrl-C or an error | The controller is still left offline | CAP-09 |
| Status | Every 0.5 s | CAP-09 |

Mutation checks when the tests were written (#7): each of these fails a test:
- dropping the `--bench` check;
- a send that waits on a full queue;
- handing frames over early;
- swapping the 29-bit flag;
- removing the offline step;
- replaying remote frames.

And for #10 and #11 (2026-12-16), each of these 15 fails a test:
- on the board: no quiet watchdog; the priority queue; no offline step in `finally`; queuing
  more than fits; counting queued frames as sent;
- on the laptop: SIGINT not handled; SIGHUP handled under `nohup`; frames never dropped as
  late; a busy link ignored; no stop when nothing acknowledges; no keep-alive; no Ctrl-C
  after an unanswered `END`; the 29-bit flag lost; a partial write's rest dropped; offline
  claimed without the board saying so.

The first three, with only the board tests run, each fail one of those too.

## On hardware

| Check | How | Pass | Status |
|---|---|---|---|
| **Live recording on the bench** | The CANPico on a bus with the dash, `--bench-beacon`, and the dash polling | The pcap shows the dash's read requests, `0x0CBE1101` only. `mbetool can-summary` reads it | To do |
| **The car's rate** | Record a second node replaying a car capture at its recorded rate (about 400 frames a second) | Every frame recorded (the counts match the replay), no USB backlog | To do |
| **In the car, listen-only** | The logger project's ADR 0009 stage 1, with Easimap reading | The ECU's broadcast and Easimap's traffic, and no frames from the dash. The CANPico's error counters stay at 0 | **Done in part, 2026-11-27.** At the 420R's OBD port with Easimap reading, it recorded the ECU's broadcast and Easimap's requests and replies, about 550 frames a second, and `mbetool can-summary` read the file. The dash wasn't on the bus, and the error counters weren't noted, so those two points are still to show |
| **Replay into a device** | `./replay --bench` of a recording into the dash or a CAN node, wired straight to it, with the device acknowledging | The device locks onto the broadcast and shows its values. The summary shows 0 skipped and the CANPico's counters at 0 | To do with `./replay`. **The scratch rig did this on 2026-11-27:** 19,793 frames in 56.8 s and 13,795 in 32.7 s into the dash, with 0 skipped and TEC and REC at 0 |
| **Replay safety and speed (#10, #11)** | `./replay --bench` into a caterham-can-node wired straight to the CANPico, made-up frames on `0x123` and `0x1ABCDE01` (never the broadcast's ID). The node acknowledging (`can ack on`), or not (`can ack off`) | At any rate: no crash, frames sent or counted, and the CANPico offline at the end. Order kept. Offline whatever stops the laptop side | **Done 2026-12-16** (bench). Acknowledging: 400 and 1,000 frames a second for 15 s, all sent (14,985 of 15,000 at 1,000; 15 late); 1,500 to 3,000 a second, about 1,000 a second sent, the rest late, offline each time. 5,000 frames at 1,000 a second read back from the node's own log: all there, in order, no repeats. Started as with `&` (SIGINT ignored): SIGINT and SIGTERM stopped it in 0.06 s, offline. 5 minutes at 50 a second: 0 skipped, 0 late. Not acknowledging: it stopped itself after 6.5 s with the reason, offline. `kill -9`: the node saw the CANPico's resends end about 2.2 s later (three runs). With the laptop silent and the port open, `OFFLINE quiet` came 2.06 s after the last line |
| **Always offline afterwards** | Ctrl-C, `--seconds`, and pulling the USB cable mid-recording | A later recording starts cleanly. With USB pulled, the board restarts with CAN off | To do |

Keep the evidence (`can-summary` output, counts, the controller's status) with the
logger project's private evidence. **Not the recordings themselves**: they stay off
GitHub.
