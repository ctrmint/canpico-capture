# Test plan

## Host tests (`make test`, and CI on every push)

These run `tests/test_capture.py` through a fake CANPico. It behaves like the board:
silent until the recorder is uploaded, then the recorder's lines, then the last status and
`OFFLINE` after `END`. The frames are made up, and their records are built in the test from
the layout checked on the board (docs/architecture.md), with stale bytes past the DLC as the
board leaves them. The pcap is read back by a small reader in the test, written from the
format, not from the code under test.

| Test | Shows | Requirement |
|---|---|---|
| Every frame is in the pcap as sent | ID, 29-bit flag, remote flag, DLC and data of every frame; nothing past the DLC; no markers | CAP-01 |
| Timestamps survive the timer wrapping | In order across a wrap 2 s in, and the right total span | CAP-03 |
| candump log | One line per frame; 8 or 3 hex digit IDs; `#R`, or `#R3` with a DLC, for remote frames | CAP-07 |
| Summary | Per-ID counts, error events by kind (from the details' bits), the board's status, offline, the privacy reminder | CAP-04, CAP-06 |
| Listen-only by default, always left offline | The uploaded code is listen-only, asks for error events, has no beacon, goes offline in `finally` and after 2 s with no line, and writes through the byte output; `END`, then back to the REPL | CAP-02, CAP-05 |
| Ack mode | `--mode ack` uploads acknowledge-only | CAP-02 |
| Bench beacon | Transmits only with `--bench-beacon`, and warns | CAP-02 |
| Keep-alives | `K` at least every 0.5 s while recording | CAP-05 |
| An overflow | Counted live and in the summary; one marker, at its time and place, in the pcap and the log | CAP-10 |
| Only error events lost | Counted, but not called an incomplete recording, and not marked | CAP-10 |
| A line lost on the way | Its records counted as missed, from the gap in the numbering; marked before the next line's records | CAP-10 |
| A damaged line | Counted, and its records missed | CAP-10 |
| Lines lost at the end | Found from the board's last count | CAP-10 |
| Unknown records | Counted and left out | CAP-10 |
| Signals | SIGINT (also arriving ignored, as from a shell's `&`), SIGTERM and SIGHUP each end it with `END`; the lines on their way are kept; it's offline; the handlers are put back; SIGHUP stays ignored under `nohup` | CAP-05 |
| The board going offline by itself | `OFFLINE quiet`: the reason given, exit status 1 | CAP-05 |
| The recorder failing on the board | The board's error quoted, exit status 1 | CAP-05 |
| No answer | No answer to `END`: Ctrl-C, then offline. No answer at all: it says so, exit status 1 | CAP-05 |
| A lost port | Reported, exit status 1 | CAP-05 |
| A file that can't be written | Reported without a traceback, after the CANPico is stopped (#20) | CAP-05 |
| The node's ECU simulator | `find_port`, `PROFILES` and `stop` are still in `canpico_capture` (#20) | CAP-11 |

Mutation checks when the tests were written: losing the 32-bit wrap, and dropping
the 29-bit flag, each fail a test.

### The recorder's own code (`tests/test_capture_board.py`)

`canpico.recorder.CODE`, the MicroPython the board runs, executed under CPython with stand-ins for `rp2`,
`utime`, `ubinascii` and `uselect`, and a clock the stand-ins move: each pass of the loop costs
1 ms. Their `recv(as_bytes=True)` hands out at most 13 records a call, as the board does; their
text output refuses to be used.

| Test | Shows | Requirement |
|---|---|---|
| Every record, numbered, then offline | A burst of 400 records: each once, in order, byte for byte; each line numbered from its first record; at `END`, the count and `OFFLINE end`, the controller offline | CAP-01, CAP-10 |
| Many records a line | A full queue (128) goes in one line | CAP-10 |
| Error events | Asked for in every mode | CAP-04 |
| Offline by itself | 2 s after the last line, `OFFLINE quiet` and the controller offline | CAP-05 |
| Keep-alives | `K` lines hold it online through 6 s | CAP-05 |
| Ctrl-C or an error | The controller is still left offline: `OFFLINE stopped`, `OFFLINE error` | CAP-05 |
| Status | About once a second, with the running count | CAP-04, CAP-10 |
| The bench beacon | Every 10 ms, only with room in the queue; never in listen-only mode | CAP-02 |

For #9 and #16 (2026-12-17), each of these 24 fails a test:
- on the board: no error events asked for; the text output; no quiet watchdog; no offline step
  in `finally`; wrong numbering; one `recv` a line; the beacon sent with no room; the wrong
  reason after Ctrl-C;
- on the laptop: the remote flag, the 11-bit ID, bytes past the DLC, a remote frame's DLC, the
  overflow's two counts swapped, no check of the numbering, no check of the last count, no
  marker in the pcap, the error kinds' bits, the wrap, SIGINT not handled, SIGHUP handled under
  `nohup`, no keep-alive, no Ctrl-C after an unanswered `END`, the board stopping by itself not
  a failure, the lines on their way dropped at the stop.

The first four, with only the board tests run, each fail one of those too.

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
| A port that can't be opened | Reported without a traceback (#20) | CAP-09 |
| A signal while the replayer starts | It still ends with `END` and the CANPico offline (#20) | CAP-09 |
| Only read requests on `0x0CBE1101` (#24) | Writes and stray frames there left out and counted, read requests and their continuations sent; a recording of nothing but writes sends nothing and never opens the port; `./replay` says what it left out | CAP-12, CAP-09 |
| The board going offline mid-replay (#20, #24) | `OFFLINE quiet` or `OFFLINE ecu` ends the replay at once, as a fault, with the reason | CAP-09, CAP-12 |
| The car guard and a shorter limit (#24) | The guard is in the program only when asked; a 0.5 s acknowledge limit stops it in time | CAP-12, CAP-16 |

### The replayer's own code (`tests/test_replay_board.py`)

`canpico.replayer.CODE`, the MicroPython the board runs, executed under CPython with stand-ins for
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
| The car guard on the board (#24) | With `guard`, the ECU's frames (`0x0CBB0001` and `0x0CBE0111` as 29-bit, `0x32E` in either format) put it offline at once, `OFFLINE ecu`, before its next line; other IDs, the requests and error records don't; without `guard`, nothing received is read; with 30 other frames ahead of the broadcast, at 13 records a call, it's still found within one pass | CAP-12 |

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

### The simulated ECU (`tests/test_simulator.py`, #26)

The simulator's program runs under the replayer's stand-ins for the board (above); the laptop
side and `./simulate` run against a fake port that keeps what it's sent. The node's side of a
poll is written here as the node's firmware does it: `mbe_request_frames()` and
`isotp_rx_feed()`.

| Test | Shows | Requirement |
|---|---|---|
| The node's variables | `VARS` is the node's `MBE_9A4_VARS` in `mbe_poll.c`: names, pages, addresses, sizes and scales. Skipped when the node's clone isn't beside this one (`CATERHAM_CAN_NODE` names another place) | CAP-15 |
| Answered as the node expects | Through the made-up drive, every page's request as the node frames it, reassembled on the board, answered, and reassembled as the node does: every variable within a step of its value, raw bytes exact | CAP-15 |
| Not a read request | Another service, a nonzero header byte or no address: no answer | CAP-15 |
| The broadcast's timing | Rows 1 to 4 in order, 10 ms apart, then the 50 ms gap: 50 frames a second, 29-bit; the garbage collected once a cycle, in the gap | CAP-15 |
| Slots on time while USB is slow | Reading a line costing the board 5 ms and writing one 12 ms (the stand-ins charge their clock), with bursts of lines: every row 10 or 11 ms after the last, the gap 49 to 51 ms; the lines and the status lines still get through | CAP-15 |
| The 620R and a bench ID | The 620R's rows on `0x32E`; another ID when asked, and nothing on `0x0CBB0001` | CAP-15 |
| Answers on the board | A request answered at once, its bytes exact, and the gap between its frames measured; with a delay, 25 ms later; with 30 % unanswered, 3 of 10 left unanswered | CAP-15 |
| The car guard on the board | The broadcast or the replies (29-bit) or `0x32E` (11-bit) from elsewhere: `OFFLINE ecu` at once; found past 30 other frames within one pass | CAP-12, CAP-15 |
| Offline | By itself after 2 s with no line; after `END`; after Ctrl-C, still offline | CAP-15 |
| One frame now | A `T` line's frame sent as given, in the gap | CAP-15 |
| The laptop side | The rows and the memory sent, then `END`, offline, port closed; the delay and the share changed while it runs; one-off frames; the board going offline (`ecu`, `quiet`) ends it at once as a fault, with the reason; nothing acknowledged ends it; a stop from another thread | CAP-15 |
| `./simulate` | Refuses without `--bench`, opening nothing; the car, the delay, the share and the ID reach the board; the 620R is labelled inferred; a fault gives exit status 1 | CAP-15 |
| No real ports (#26) | Without a fake, no CANPico is found and no port opens: `tests/conftest.py`'s `no_real_ports`, for every test | TEST-01 |

`no_real_ports` was added after a mutation run reached the real CANPico on the bench: with
`./simulate`'s `--bench` check mutated away, that test, which had no fake port then, found the
board and ran the simulator until the run's timeout (2026-12-17, about 300 s of the 420R's
broadcast on the bench bus).

### The flood (`tests/test_flood.py`, #30)

The flood's program runs under CPython with a stand-in board whose bus takes one frame every
1/`bus_fps` s from a 32-frame FIFO queue, and only when something acknowledges; each pass of the
loop costs the stand-in's clock 150 µs, and its transmit events carry the controller's clock, not
the board's. The viper functions run as plain Python there, so they were also run on the board
and compared with CPython's results (below). The laptop side and `./flood` run against a fake
port that sends frames at the set rate up to a bus limit.

| Test | Shows | Requirement |
|---|---|---|
| As fast as the bus takes them | The bus never idles: the queue kept fed (16 to 32 frames waiting at every status line), nothing skipped, the rate reached measured from the transmit times; the stand-ins refuse text output and the priority queue | CAP-17 |
| A set rate, and more than the bus takes | 1,000 a second gives 2,000 frames in 2 s; 5,000 a second on a 3,500 bus: 3,500 reached, the rest skipped | CAP-17 |
| A new rate | Takes effect at once, with its own status line, the count due restarting | CAP-17 |
| Bursts | 20 frames queued at once every 50 ms | CAP-17 |
| The IDs | A range in turn; random IDs within their range; 11- and 29-bit | CAP-17 |
| Never `0x0CBE1101` | Skipped in a range and by random IDs; the board refuses a flood on it alone, sending nothing, even with the laptop's check bypassed | CAP-12, CAP-17 |
| The data | Fixed, a counter (from 1, round again after its width or 2³⁰) and random bytes after the leading ones; byte 0 kept; no data at all | CAP-17 |
| The car guard on the board | The broadcast, the replies, `0x32E` 11- or 29-bit: `OFFLINE ecu` at once, nothing queued after it; without the guard, ignored | CAP-12 |
| Offline | By itself after 2 s with no line; after Ctrl-C, still offline; nothing acknowledging: nothing sent, the queue full, the rest skipped | CAP-05 |
| The plan | Every setting checked with a sentence for people: bits, ranges, the request ID, lengths, rates, bursts; descriptions; the bus's limit and a load as a rate; a ramp's rates | CAP-17 |
| The rate reached | From transmit timestamps, across their wrap; at the last rate set, not averaged over a change | CAP-17 |
| The laptop side | `Started` with the queue's room, Progress with the rate reached and the load; a ramp's steps, each its own rate reached; a new rate from another thread; the board's `ecu`, `quiet` or `refused` ends it as a fault; nothing acknowledged ends it | CAP-17 |
| `./flood` | Refuses without `--bench`, opening nothing; bad settings refused before the board is opened; the rate, a load, the most and a ramp reach the board; the car guard on; a fault gives exit status 1 | CAP-12, CAP-17 |

### Faults (`tests/test_faults.py`, #32)

The simulator's program runs under the replayer's stand-ins for the board, which now know the
controller's ACK_ONLY and LISTEN_ONLY modes and its other bitrates, record each change with its
time, and refuse a frame sent in any mode but NORMAL. The laptop side and `./simulate` run against
the simulator's fake port, which keeps the `F` lines it's sent.

| Test | Shows | Requirement |
|---|---|---|
| Silent | ACK_ONLY from the fault's start, NORMAL again at its end to the millisecond, no rows between and rows again at once; the status line says `silent` while it lasts; the rows held counted | CAP-18 |
| Acknowledging stops | LISTEN_ONLY for its length, no rows, then NORMAL | CAP-18 |
| The wrong bitrate | The rows at 250 kbit/s for its length, at 500 kbit/s before and after | CAP-18 |
| Unknown IDs | A frame on the ID in each of the gap's four slots, 50 a second, never in a row's slot, its byte 0 `0x21`; the rows go on | CAP-18 |
| Malformed rows | Short (3 bytes, and none), all `0x00`, all `0xFF` after the row number, for the fault's length; whole rows after | CAP-18 |
| Rows out of order | 4, 3, 2, 1 in each cycle of the fault, each row whole; 1 to 4 after | CAP-18 |
| The answers | Late: 120 ms after the request in the fault, the usual delay after; missing: none, held; short: two bytes cut, as the node reassembles it, never the `0x81` | CAP-18 |
| Held while silent | Answers waiting their delay, new answers and one-off frames: none sent, all counted | CAP-18 |
| One at a time | A new fault ends the one under way: the controller put back, then changed again | CAP-18 |
| The guard and offline | The car guard still hears another ECU in ACK_ONLY and LISTEN_ONLY; Ctrl-C or 2 s of quiet during a fault still leave it offline | CAP-05, CAP-12 |
| As people write them | 18 faults read (times in s or ms, bitrates as `250k` or `1M`, IDs, bytes); 24 mistakes named: an unknown kind, no length, a bad time, a value where none is taken or none where one is, a bitrate the CANPico hasn't got or the run's own, one of the ECU's IDs or the broadcast's own, values out of range | CAP-12, CAP-18 |
| The board's lines and descriptions | Each kind's `F` line; descriptions for people; overlapping faults found | CAP-18 |
| The laptop side | Faults sent at their times, `Injected` events; one injected from another thread; the fault under way in `Progress`; no stop for nothing acknowledging during a fault and 1 s after, but after that | CAP-18 |
| `./simulate --fault` | Faults reach the board and are shown as they start; a bad, overlapping or too-long fault, or one on the ECU's IDs or the broadcast's own, refused before the board is opened; still nothing without `--bench` | CAP-12, CAP-18 |

### The device's transmit boundary (`tests/test_boundary.py`, #34)

The board's sorting runs under the replayer's and the flood's stand-ins, hearing frames from
other nodes; the laptop's runs on the same frames.

| Test | Shows | Requirement |
|---|---|---|
| The simulator sorts what it hears | A read request in one frame and one in four (first frame and continuations) are requests; the identify request, a continuation out of sequence, an 11-bit, a 29-bit and an empty frame are others; the first 4 requests and 8 others kept, with when; the requests still answered | CAP-20 |
| Only the first few marked | 7 requests and 12 others counted, 4 and 8 kept | CAP-20 |
| Counts said when they change | One `H` line on a quiet bus; then only when the counts change | CAP-20 |
| One write | The `H` and `X` lines go in the same write as the status line, which the simulator makes only in the broadcast's gap | CAP-20 |
| The laptop sorts as the board does | Six seeds of random traffic (read requests, frames on the request ID of every kind, other IDs of both formats): the board's counts and kept frames match the laptop's, and both match `ecu.RequestRule` | CAP-20 |
| The replayer and the flood | Sort what they hear when they guard; the replayer without the guard never reads | CAP-20 |
| The ECU's own | Stop every program, uncounted | CAP-12, CAP-20 |
| The lines and the laptop | `H` and `X` lines read, damaged ones ignored; marked frames for people and in JSON; modes as people write them, and what isn't one; what each mode allows; the laptop leaves out the ECU's frames | CAP-20 |
| A scenario's `Mode:` | Read in any case and as `LISTEN+ACK`; its checks added to every step but `wait` (`others = 0`, and `requests = 0` but in POLL), with the Mode's line; a bad mode, the Mode twice, and LISTEN with a step that transmits, refused | CAP-19, CAP-20 |
| A run judged by its Mode | Listening in POLL to read requests passes; a frame outside fails the run (the steps still run), marked in the Markdown and JSON reports, the ECU's frames left out; in POLL, the identify request is outside; without a Mode, counted but not judged; simulate, send and flood steps judged by the board's lines | CAP-19, CAP-20 |
| The starter set | Says its device's mode: LISTEN ACK, or POLL for `node-polling`; none for `quiet-bus` | CAP-19 |
| `./simulate` and its events | The counts in `Progress` and the result; the summary says what was heard and lists the others, not the requests | CAP-20 |

`tests/test_simulator.py` also has the bug the random traffic found: a one-byte ISO-TP first
frame on `0x0CBE1101` stopped the simulator's program (it read the frame's second byte).

### A node's log against a recording (`tests/test_compare.py`, #36)

Logs from the node's own writer and recordings made here, with the node's clock offset, drifting
and jittering. The three tests that read `.clog` files need caterham-can-node's clone beside this
one (or `CATERHAM_CAN_NODE`). Without it they're skipped, as in CI, which doesn't have the node's
private repository; they ran locally for #36. The rest use recordings in place of the node's log.

| Test | Shows | Requirement |
|---|---|---|
| The same run | Every frame matched, none late; the offset to a millisecond, the drift; the timing within the jitter, signed and in order | CAP-20 |
| A large drift | −800 ppm over 30 s found, every frame matched within 0.5 ms | CAP-20 |
| Missing from either side | Three frames the node lost and two it alone has, counted and listed by their time from the recording's first frame | CAP-20 |
| What both cover | A node's log that starts late and ends early, and a recording that does: the rest counted as outside, not missing; the span exact | CAP-20 |
| Late, not missing | Frames 20 ms and 1.5 s late are late; 2.5 s late, missing from both sides; a larger tolerance takes the 20 ms one | CAP-20 |
| A tail of late frames | One frame in ten 3–9 ms late: the alignment stays on the rest (median 0), the drift found, the latest shown | CAP-20 |
| Repeats and the other format | A resend on one side only is one frame missing from the other; the same ID and bytes as 11-bit and 29-bit are two frames | CAP-20 |
| Frames that all repeat | Rows identical every cycle: aligned from a sample | CAP-20 |
| An earlier run in the log | The node's log holds part of an earlier run of the same frames: aligned on the run that matches most, the earlier one outside | CAP-20 |
| Nothing in common, no frames | Said, not compared | CAP-20 |
| JSON | The counts, the timing, the frames missing without bytes, and with them | CAP-20 |
| The node's own reader | Its frames read with their formats and remote frames, error frames and metadata left out; a file it can't read, and one that isn't there, said with the file's name; without the clone, how to get it | CAP-20 |
| Against a pcap | A log from the node's writer against a recording from `create.write` | CAP-20 |
| `./compare` | The summary, the timing, the missing frames without bytes and with `--data`, the JSON; exit 0 when whole, 1 when frames are missing, 2 when it can't compare; a bad tolerance refused | CAP-20 |

### End to end over Wi-Fi (`tests/test_endtoend.py`, #38)

The simulator's own program counting under the stand-ins for MicroPython (`tests/test_replay_board.py`'s,
with `utime.ticks_us()` and `sys.stdout.buffer`); the laptop's side with made-up streams; the node's
own `c7ns.py` on a real UDP socket; and the node's own C, built for the laptop (`make build/host-node`
in caterham-can-node), sending its stream. The two tests that need the node's clone are skipped
without it, as in CI; they ran locally for #38.

| Test | Shows | Requirement |
|---|---|---|
| The board counts | Row 1's engine speed 1, 2, 3, … one a cycle, the rest of row 1 and the other rows as they were; each count's `V` line with the time it was sent | CAP-20 |
| The board's clock first | Each status write starts with `Q`, then the `S` line, then the `V` lines; nothing else | CAP-20 |
| Without counting | No `Q` or `V` lines, row 1 unchanged | CAP-20 |
| No room, a fault | A row that can't be queued isn't counted; while a fault changes the rows, the laptop's row goes out uncounted and the count carries on after | CAP-20, CAP-18 |
| Wraps | The count goes 65,535, then 1, never 0; the board's µs wrap at 2^30 | CAP-20 |
| The lines read | `Q` and `V` lines kept with their arrival; a `V` before any `Q` dropped | CAP-20 |
| The board's clock on the laptop's | Arrivals 1–9 ms late at random and 50 ppm of drift: each time within 0.8 ms; across a wrap | CAP-20 |
| A whole stream | Every count shown in order; the delay and the node's age as made | CAP-20 |
| Lost and before | Counts lost after the first shown are lost; those before it are counted apart | CAP-20 |
| Older after newer, twice, another session | An older count after a newer one counted; a datagram received twice, even seconds later, taken once and counted, and the run not whole; sequence numbers per session | CAP-20 |
| Not counts | A speed marked not valid, or one that isn't a whole count, isn't a count | CAP-20 |
| A stall | Counts held up 300 ms are late, not lost | CAP-20 |
| The receiver | The node's own `c7ns.py` on a UDP socket: STATUS, VALUES and FRAMES kept; a COMMAND (another device's) left out; a datagram that isn't C7NS counted by its reason; the last engine speed | CAP-20 |
| The node's host build | caterham-can-node's own decoder and stream code, built for the laptop, sending its made-up rows: every speed shown, in order, no datagram missed | CAP-20 |
| A port, the clone | A port in use, and the node's clone missing, said | CAP-20 |
| A run | With the fake board counting and a fake node's stream: the node before, the CANPico offline and the receiver closed at the end, every count shown; no stream in time: `NoStream` and the CANPico never opened; stopped first: nothing sent | CAP-20 |
| `./endtoend` | Refused without `--bench`; the warning first, the node before and after, the counts, the delay, the JSON, exit 0; counts lost: listed, exit 1; no stream: exit 2; `--seconds` checked | CAP-20 |

### Scenarios (`tests/test_scenario.py`, #28)

Scenario files read and run against the fake boards: the recorder's, the replayer's and the
simulator's.

| Test | Shows | Requirement |
|---|---|---|
| The format | The headings, the steps, frame lines and checks; times as `5 s`, `5s` or `500 ms`; IDs 11- and 29-bit; comments; what transmits and how long it lasts; a step's description | CAP-19 |
| What isn't read | Each mistake named with its line: no title, no steps, a heading twice or after the steps, an unknown step or count, a check on a wait, a frame outside a send, a bad time, ID, byte or period, a step over an hour, a write on `0x0CBE1101` | CAP-12, CAP-19 |
| The starter set | All six read; only `node-polling` and `node-faults` use the ECU's IDs, and say a display shows them; the others' bytes 0 are outside the broadcast's row numbers, so a node can't lock onto them, and `flood`'s IDs and ranges stay clear of the ECU's; `node-faults`'s unknown ID isn't one of the ECU's; none sends on `0x0CBE1101` | CAP-19 |
| Listening steps | The counts (frames, IDs, error events, missed frames, the ECU's frames, by ID, TEC, REC); a failed check fails the scenario and the rest still run; acknowledging uses the acknowledging program | CAP-19 |
| A send step | 2 s of listening first, then every frame planned, with the board's guard on and a stop after 2 s with nothing acknowledged | CAP-12, CAP-19 |
| The car guard | The 420R's broadcast or the 620R's `0x32E` heard before a step that transmits stops the run there, with nothing sent | CAP-12 |
| A simulate step | The simulator's counts; the broadcast off sends only the answers | CAP-15, CAP-19 |
| Fault lines (#32) | Under a simulate step only; read with their lines and in the step's description; each mistake named with its line: a bad fault, one that ends after the step, overlapping ones, one on the ECU's IDs or the broadcast's own; the faults reach the board at their times and `held` and `faults` are counted; a bitrate fault at the run's own bitrate fails the run before any step | CAP-18, CAP-19 |
| A flood step (#30) | Its lines read (`ids`, `data`, `burst`) and every mistake named with its line; the flood's counts with the board's guard on; a load made a rate at the run's bitrate; a rate reached below a check fails it without a fault; the board's `ecu` stops the run | CAP-17, CAP-19 |
| Wait, Stop and faults | A wait leaves the board offline; Stop, also during the guard or the last step, ends the run with the step under way *stopped*, not failed, and the rest *not run*; no board, or a board that doesn't say `OFFLINE`, is a fault | CAP-05, CAP-19 |
| The reports | The JSON's fields and the Markdown's sections; steps not run; the version from the clone's `pyproject.toml` (#40: an editable install's metadata can lag behind it) and `git describe`; **never the port's path** | CAP-19 |
| The command line | `list`, `check` and `run`; a scenario that transmits refused without `--bench` before the board is opened; every file read before anything runs; exit 1 when a check fails; the `./scenario` launcher | CAP-12, CAP-19 |

Mutation checks for #28, each of which fails a test: no listening before a step that transmits;
the ECU's traffic ignored then; the board's guard off for a send step; a simulate step not counted
as transmitting; `./scenario` without `--bench`; Stop ignored after a step; a stopped step shown as
failed; the board not saying offline accepted; a failed check stopping the run, or not failing it; a
fault not stopping it; the port's path in a report; the app's scenarios unarmed or without 2 s of
listening, other jobs allowed while one runs, the ECU's stop keeping the arming, a fault listening
again; Run working unarmed for one that transmits; *Stop scenario* going offline; reports allowed
in the repository.

### On the desktop (`tests/test_desktop.py`, #40)

`canpico_app/desktop.py` with `XDG_DATA_HOME` in a temporary folder, so nothing touches the real
`~/.local/share`. No GTK needed. `desktop-file-validate` and `make` are installed in CI's Fedora job;
without them, the tests that use them are skipped.

| Test | Shows | Requirement |
|---|---|---|
| Install | The entry and both icons written where GNOME looks; no icon cache | CAP-11 |
| The app's ID | The window's application ID is the entry's file name and its `StartupWMClass` | CAP-11 |
| The entry | Valid to `desktop-file-validate`, for a clone in a folder with a space, and one with `"`, `$`, `` ` ``, `%` and `\` in its name: its `Exec` unquotes to that clone's `./canpico-app` | CAP-11 |
| Uninstall | Only the three files it wrote removed; another program's icon beside them kept | CAP-11 |
| Refused | No executable `./canpico-app` in the clone: nothing written, said | CAP-11 |
| `make install-app`, `make uninstall-app` | Run through `make`, as the docs say; an unknown action gives 2 | CAP-11 |
| The data folder | A relative `XDG_DATA_HOME` ignored, as the XDG spec says | CAP-11 |
| The icons | Square SVGs; the symbolic one with fills only, so GTK can recolour it | CAP-11 |
| The package | Every command's script in `pyproject.toml`, and every `canpico_*` module | CAP-11 |

### The core on its own (`tests/test_core.py`, #20)

The core as the app will use it, through the same fake boards: events instead of printing, a
stop requested from another thread instead of a signal, and one session per port.

| Test | Shows | Requirement |
|---|---|---|
| Events | A recording gives `Started` (rate, mode, files), then `Progress` once a second with the counts and the four busiest IDs, and prints nothing | CAP-04, CAP-11 |
| A stop from another thread | A recording and a looping replay, each run off the main thread, stop cleanly (`END`, offline, port closed) when asked; the core leaves the signal handlers alone | CAP-05, CAP-09, CAP-11 |
| One session per port | A second session on a port in use, or on a `/dev/serial/by-id` link to it, is refused before anything is opened; the port is free again once closed | CAP-11 |
| A program that doesn't start | `BoardError` quotes the board; Ctrl-C and back to the REPL; the port freed; no file written | CAP-05 |
| A file that can't be written | The CANPico is stopped first, and the port freed | CAP-05 |
| Signals | SIGTERM requests a stop; a second signal doesn't change the reason; the handlers are put back | CAP-05 |
| No GTK | The core and the command line import without `gi` | CAP-11 |

**The command line unchanged (#20).** A one-off comparison when the core was written ran the old
and the new `./capture` and `./replay` through these fake boards, in 41 cases: each option, every
kind of loss, the board going offline by itself or failing, no answer, a lost port, each signal,
`--help`, and the refusals. stdout, the exit status, the pcap and the log were compared, with
times masked. 38 were identical. The other 3 are the deliberate changes: a file that can't be
written, a port that can't be opened, and a signal while the replayer starts.

Mutation checks for #20, each of which fails a test: the recording or the replay ignoring a stop
request; no claim on the port; claiming by name rather than by device; not freeing the port on
close; a file error without stopping the board.

### The app's core (`tests/test_app_core.py`, #22)

| Test | Shows | Requirement |
|---|---|---|
| The ECU's rows | The 420R's row 1 decodes as the node does; every value of both cars encodes to the nearest step and back; the 620R's broadcast is labelled inferred and found as 11- or 29-bit | CAP-13 |
| The ECU's traffic | The guard's IDs: `0x0CBB0001` and `0x0CBE0111` (29-bit), `0x32E` (either); not the requests on `0x0CBE1101` | CAP-12 |
| ISO-TP and polls | The node's F8 request reassembled; requests paired with replies, with the delay; unanswered requests counted | CAP-13 |
| The identify reply masked | Every frame of it, asked for or recognised by its first byte, is masked in the polls, the ID table and the trace; its bytes appear nowhere in a snapshot | CAP-13 |
| The monitor | Count, rate, period, jitter and changed bytes per ID; frames a second and bus load; the broadcast's decoded values and each row's period, with late rows; the status line's TEC, REC and error state; the likely cause of error events | CAP-13 |
| The monitor hears the recorder | Every frame, error event and status line of a session reaches it | CAP-13 |
| The app's recording | Split by size and by time (numbered files, with the log); a trigger on an ID or a value crossing a level, rising or falling, keeping the seconds before it; markers in a file beside it and in the log | CAP-22 |
| Recording while listening | A session's file starts, takes markers and stops while it runs; a file that can't be written is reported and the session goes on; it counts as recording from the moment it's asked for until the loop has closed it (#42) | CAP-22, CAP-12 |
| Arming | For one connection only; never kept; refused when not connected | CAP-12 |
| The car guard | 2 s of listening first; refused with the ECU's traffic in the last 2 s; a run stopped as soon as any appears, or after 200 acknowledge errors | CAP-12 |
| The connection | Listen-only at every connection; acknowledging restarts the session; the beacon only when armed and guarded; the guard's stop goes back to listen-only, disarmed, even from acknowledging; nothing acknowledging, a lost port, a port it may not open, or a fault in the worker all end offline and disarmed; closing waits for offline; no switching while recording, even before the loop has opened the file (#42) | CAP-05, CAP-12, CAP-21 |
| The boards | Found by their `/dev/serial/by-id` paths; the firmware's banner; the dialout advice when access is refused; the port opened locked | CAP-21 |
| Create (#24) | IDs and bytes as people type them; frames at a period, and a sequence in turn; the 420R's rows 10 ms apart in an 80 ms cycle, values held and ramped; frames in time order; a written pcap and log read back exactly | CAP-14 |
| The read-request rule (#24) | Single frames of the read form; a first frame and its continuations in sequence; nothing else on `0x0CBE1101` (29-bit); Create refuses the rest | CAP-12 |
| The connection's replays (#24) | Refused unless connected, armed, after 2 s of listening, with none of the ECU's traffic; run with the guard on the board in normal mode, writes left out, then listening again; the guard's stop gives listen-only, disarmed; 2 s with nothing acknowledged, or the board going quiet, gives offline; *Stop replay* listens again; Stop goes offline, and nothing brings listening back after it | CAP-12, CAP-16 |
| The connection's simulator (#26) | Refused as a replay is; while it runs, the mode, a replay and a second simulator refused ("Simulating"); the delay and the share changed while it runs; the board's normal-mode status in the header; ending it listens again, still armed; the guard's stop gives listen-only, disarmed; the board going quiet, or 2 s with nothing acknowledged, gives offline; Stop goes offline | CAP-12, CAP-15 |
| The connection's faults (#32) | Refused unless simulating ("Not simulating"), also after it ends; checked against the simulation's bitrate and broadcast ID; sent to the board, with `Injected`, and the fault under way in `Progress`; still armed afterwards | CAP-18 |
| The connection's floods (#30) | Refused as a replay is, and on `0x0CBE1101`; run with the guard on the board in normal mode; while it runs, the mode, a replay, the simulator and a second flood refused ("Flooding"); a new rate reaches the board; a timed flood and a ramp end by themselves and it listens again, still armed; the guard's stop gives listen-only, disarmed; the board going quiet, or 2 s with nothing acknowledged, gives offline; Stop goes offline | CAP-12, CAP-17 |
| The connection's end to end (#38) | Refused unless armed and after 2 s of listening; with no stream from a node, `EndToEndEnded` says so, the CANPico never transmits and the connection goes back to its mode, still armed | CAP-12, CAP-20 |
| The connection's scenarios (#28) | One that only listens runs unarmed, through *Acknowledging* and *Idle*, never *Transmitting*, and listens again; one that transmits is refused unless armed and after 2 s of listening; while it runs, the mode, a replay, the simulator and another scenario refused ("Running a scenario"); the ECU's traffic before a send ends it listen-only and disarmed, with nothing sent; *Stop scenario* listens again and Stop goes offline; a fault goes offline; a failed check isn't a fault; the report written, or why not | CAP-12, CAP-19 |

### The app (`tests/test_app.py`, #22, #24, #26, #28, #30, #32, #34, #36, #38, #40)

The real window under a display, against the fake CANPico. Skipped without GTK 4, libadwaita or
a display; CI's Fedora 44 job runs them under Xvfb with `CANPICO_APP_TESTS=1`, which makes a skip
a failure.

| Test | Shows | Requirement |
|---|---|---|
| It opens offline | *Offline* in the header; Stop, the bench switch, the mode and the beacon greyed out, not hidden | CAP-12 |
| Connecting | *Listen only*, the listen-only program, TEC and REC in the header; Watch shows the IDs, the 420R's values, the error events and the trace | CAP-12, CAP-13, CAP-21 |
| Stop, and acknowledging | Stop puts it offline (`END`, port closed); *Acknowledging* with the acknowledging program | CAP-05, CAP-12 |
| Bench mode | The switch asks first, naming `0x0CBB0001` and "Never on a car"; Cancel leaves it disarmed; then the beacon shows *Transmitting*; a new connection is disarmed | CAP-12 |
| The car guard | The beacon refused on a bus with the broadcast; a beacon stopped when the ECU appears, back to *Listen only* and disarmed | CAP-12 |
| Closing, and a lost port | Closing waits for offline; a lost port shows *Offline* and why, disarmed | CAP-05 |
| Recording | A pcap, log and marker file; no mode switch from the moment Record is pressed (#42); the counts per ID afterwards; a trigger that waits, then records; a folder in the repository refused | CAP-06, CAP-22 |
| Signals | SIGTERM, SIGINT and SIGHUP close the app with the CANPico offline, exit status 0 | CAP-05 |
| Replay (#24) | A recording's frames and IDs; Replay greyed out, not hidden, until armed; *Transmitting*, then *Done* and *Listen only*, still armed; the counts, with the write left out; only the chosen IDs sent | CAP-12, CAP-16 |
| Stop during a replay (#24) | The mode, the beacon and Record greyed out while it runs; Stop gives *Offline*, disarmed, port closed | CAP-05, CAP-12 |
| The guard during a replay (#24) | `OFFLINE ecu` from the board: *Listen only*, disarmed, the reason shown | CAP-12 |
| Create (#24) | The 420R's broadcast with a ramp and a sequence written as a pcap and log that read back; a write on `0x0CBE1101` refused; Send greyed out, not hidden, until armed, then the frames sent | CAP-12, CAP-14 |
| Simulate (#26) | The car's ID filled in (the 620R's too); Simulate greyed out, not hidden, until armed, and for an ID that isn't one; while it runs, the counts and the values sent, the car and ID greyed out, the share changed live, the mode, Record, Replay and Send greyed out and Ctrl+R refused ("Simulating"); ending it gives *Stopped* and *Listen only*, still armed | CAP-12, CAP-15 |
| The guard during the simulator (#26) | `OFFLINE ecu` from the board: *Listen only*, disarmed, the reason shown | CAP-12 |
| Stop during the simulator (#26) | Held values shown (900 rpm); Stop gives *Offline*, disarmed, port closed | CAP-05, CAP-12 |
| Compare (#36) | Compare greyed out, not hidden, until both files are chosen; the counts and the timing, signed; the first frame missing from the node's log listed by time, ID and length, its bytes only with *Show bytes*; a pair it can't compare says why and clears the counts; no CANPico used | CAP-20 |
| End to end (#38) | Run greyed out, not hidden, when offline, when not armed, and for a group that isn't multicast; while it runs, the settings and Simulate greyed out and Ctrl+R refused ("Running end to end"), *Counting* and the engine speed in the stream, *Transmitting* in the header; at the end *Every count arrived*, the node, the counts, no gaps, the delay, and *Listen only*, still armed; with no stream, *No stream heard* with the port, the reason in its tooltip, the old result cleared | CAP-12, CAP-20 |
| The app's icon (#40) | The icon and its symbolic form found in the theme without installing; the windows' default icon | CAP-11 |
| Every icon in the theme (#40) | Each symbolic icon the app names is in the icon theme (Adwaita 50 has no `utilities-system-monitor-symbolic`) | CAP-11 |
| A scenario's device mode (#34) | The Device mode row says the mode and what it allows, or `–` (the row kept); a step's own checks listed without the Mode's; a run with a frame outside: the step failed, its result ending "1 frame outside LISTEN ACK", the frame in the report. The Simulate page's *Other frames heard* | CAP-19, CAP-20 |
| A fault from the Simulate page (#32) | The fault's subtitle says what it tests; its value greyed out when it takes none, titled for the kind, and an ID that isn't allowed marked; *Inject* greyed out, not hidden, until simulating, and for the run's own bitrate; injected while it runs, the fault under way shown; after *Stop simulating*, *None*, still armed, and *Inject* refused | CAP-12, CAP-18 |
| Flood (#30) | The plan described as it's set; `0x0CBE1101` refused, with the reason; an ID that isn't one marked; the last ID greyed out for one ID; Flood greyed out, not hidden, until armed; while it runs, the counts once a second, the rate changed live (and the description with it), Replay and Simulate greyed out and Ctrl+R refused ("Flooding"); *Stop flood* gives *Stopped* and *Listen only*, still armed | CAP-12, CAP-17 |
| A flood's ramp (#30) | Only the ramp's settings sensitive; its steps listed at its end, a placeholder before; a new run clears them | CAP-17 |
| The guard and Stop during a flood (#30) | `OFFLINE ecu` from the board: *Listen only*, disarmed, the reason shown; Stop during bursts gives *Offline*, disarmed, port closed | CAP-05, CAP-12 |
| Scenarios (#28) | The starter set listed, with what each needs and whether it transmits; a file opened from disk; Run greyed out, not hidden, until connected; one that listens runs unarmed, through *Idle*, with each step's result, the checks' values and the report; one that transmits waits for bench mode, and while it runs Simulate, Send and Ctrl+R are refused ("Running a scenario"); a file that can't be read is listed, greyed out, with its line; *Stop scenario* listens again with the rest *Not run*; Stop goes offline; a report folder in the repository refused | CAP-12, CAP-19 |

**The command line unchanged (#22, #24, #26).** The comparison from #20, rerun on #22's branch: all
41 cases identical to #20's. On #24's: 40 of 41 identical to #22's; `./replay --help` has one more
sentence, about the read-request rule. On #26's: all 41 identical to #24's, three times, the
last after the board's timing changes. On #30's: all 41 identical to #28's, twice. On #32's: all 41 identical to #30's. On #34's: all 41 identical to #32's. On #36's: all 41 identical to #34's. On #38's: all 41 identical to #36's. On #40's: all 41 identical to #38's.

Mutation checks for #22, each of which fails a test: arming not checked; arming kept across
connections or after the session ends; no 2 s of listening; the ECU's traffic ignored at the
start or during a run; the guard's stop going back to acknowledging; nothing acknowledging
ignored; Stop not stopping the session; the beacon without the guard; the window closing
without waiting; the app ignoring signals; the bench switch arming without asking; a lost port
not reported; the identify reply shown; recordings allowed in the repository.

Mutation checks for #24, each of which fails a test: the read-request rule letting a write
through, or any continuation; the replayer, `./replay` or Create sending writes; the guard on
the board ignoring the broadcast or the 620R's 11-bit ID, or reading once a pass; the app's
replays unguarded; TEC and REC not shown while replaying; a replay
without arming, without 2 s of listening, or on an ECU's bus; the guard's stop keeping the
arming; nothing acknowledging a replay ignored, or given 6 s rather than 2; the board going
offline mid-replay ignored; listening coming back after Stop; Replay or Send working unarmed;
the beacon left on while replaying.

Mutation checks for #26, each of which fails a test: on the board, slots every 5 ms, no 50 ms
gap, lines read or the status written with a row due, the guard ignoring the broadcast or the 620R's 11-bit ID or reading once a pass, the delay
ignored, one answer too many, no offline by itself or in `finally`, a write answered; values
big-endian; a variable moved from the node's address; nothing acknowledging unnoticed; the
board's `ecu` reported as something else; the settings never reaching the board; `./simulate`
without `--bench`, or ignoring `--broadcast-id`; the app's simulator without arming or the car
guard, the guard's stop keeping the arming, acknowledging switchable while it runs, no stop for
nothing acknowledging; Simulate working unarmed; changes while it runs going nowhere; recording
allowed while it runs.

Mutation checks for #30, each of which fails a test: on the board, the request ID not skipped in
a range or by random IDs, a flood on it alone not refused, the guard ignoring the broadcast or the
620R's 11-bit ID, no offline by itself or in `finally`, frames queued with no room, frames queued
counted as sent, a new rate keeping the old count, the status through text output; on the laptop,
a flood on the request ID allowed, nothing acknowledging unnoticed, the board's `ecu` reported as
something else, a new rate never sent, the rate reached averaged over the run; `./flood` without
`--bench` or without the car guard; the app's flood unarmed, without 2 s of listening or without the
board's guard, other jobs allowed while it runs; Flood working unarmed; *Stop flood* going offline;
a new rate on the page going nowhere; a flood step not counted as transmitting, without the
board's guard, or its load taken at 500 kbit/s whatever the bitrate. A first run missed "frames
queued counted as sent": the test for it never had a transmit event. The test now checks the
queue is kept fed.

Mutation checks for #32, each of which fails a test: on the board, silent or acknowledging
stopped in the wrong mode, a fault never ending, the controller not put back, rows sent while
silent, answers sent while missing, answers already due or one-off frames sent while silent, late
answers at the usual delay, short answers whole, a cut taking the `0x81`, rows in order during
`order`, short rows whole, zeros and ones swapped, no unknown frames, the wrong bitrate at the
right one, a new fault not ending the last; on the laptop, unknown frames on the ECU's IDs or the
broadcast's own, a wrong bitrate that's the run's own, nothing acknowledging not paused for a
fault, faults never sent, an injected fault ignored; `./simulate` allowing overlapping faults or
one after `--seconds`; the app's fault unchecked; *Inject* working when not simulating; a step's
faults never sent, overlapping faults or one outlasting its step read, a fault at the run's own
bitrate run. A first run found the `./simulate` overlap test hanging instead of failing (with
the check gone, it simulated until stopped); its tests now give `--seconds`.

Mutation checks for #34, each of which fails a test: on the board, a single frame of any length,
a first frame without the read form, a continuation out of sequence or past the request's length,
or any frame on the request ID taken for a request; others not counted or none kept; the `H` line
only at the start or every time; the simulator never sorting others, 11-bit frames or requests;
its `H` line in a write of its own; the replayer or the flood never sorting; the one-byte first
frame stopping the simulator. On the laptop, `H` lines not read, the ECU's frames counted, the
request rule ignored, POLL allowing anything, LISTEN ACK allowing requests, listening steps never
sorted. In scenarios, no checks from the Mode, LISTEN with a transmitting step or a bad Mode
read, the frames outside not reported, a simulate step's counts not taken. In the app, the Mode's
checks listed with the step's own, the device mode not shown. A first run missed two, and their
tests were added: a continuation out of sequence in the middle of a request, and a frame heard
after the first status line.

Mutation checks for #36, each of which fails a test: on reading, error frames kept, the
extended or remote flag ignored, a log the reader can't read or a damaged recording raised as it
is, no message without the node's clone; on aligning, the offset taken from the first frames
only, no drift, the drift by means, the offset alone always, no sample when nothing is rare; on
matching, a key without the bytes or the format, no tolerance, no late pass or one without a limit,
late frames left out of the timing, frames outside the span counted missing (either side), the span
widened by the tolerance, the node's frames listed on its own clock, the timing by size;
`./compare` listing bytes without `--data`, exiting 0 with frames missing or 1 when it can't
compare, not checking the tolerance, writing no JSON; the page comparing before both files are
chosen, showing bytes always, keeping the old result after a failure, not showing Late. A first run
missed two: the format left out of the key had no test (one was added), and the timing by size
was run with a `-k` expression the script split, so pytest never ran.

Mutation checks for #38, each of which fails a test: on the board, no counting, the count not put
in row 1 or big-endian, its time not noted, counts stepping by 2 or wrapping to 0, the `Q` line
after the status, counting or noting a count while a fault changes the rows, counting never
passed to the board; on the laptop, `V` lines ignored or without their `Q`, the board's µs not
unwrapped, the offset from the first `Q` only, by the mean or the least of the whole run, a count's
time across a wrap, counts without arrival times; COMMAND and REPLY kept, datagrams that aren't
C7NS not counted, a port in use raised as it is; datagrams received twice taken twice, older after
newer not counted, lost counted from the first sent, invalid speeds or fractions counted, the delay
to the last VALUES showing a count, the node's age in its own steps, sequence numbers across
sessions, a run whole with datagrams twice; simulating with no stream, the receiver left open, no
live events; `./endtoend` without `--bench`, exiting 0 with counts lost or 1 when it can't run,
`--seconds` unchecked; the connection's end to end unarmed, without the car guard, *Transmitting*
while waiting for the stream, not listening again without one, other jobs allowed while it runs;
the page's Run working unarmed or for any group, the last result kept, no stream shown as anything
else. A first run missed four, and their tests were made stricter: no count had its time before the
wrap and its `Q` after it; a datagram received twice came straight after the first, so taking it
twice changed nothing else, and the run's "not whole" came from a lost count; the node's age was
checked only against a bound. Not checked here: the status through text output (the stand-ins give
text and bytes the same cost) and joining the multicast group (the tests use unicast to the
laptop itself).

Mutation checks for #40, each of which fails a test: a relative `XDG_DATA_HOME` taken, or the
files written elsewhere in it; `%` not doubled, a space not quoted, `$` not escaped, or the
backslashes not escaped again in `Exec`; the wrong icon name, no `StartupWMClass`, `Terminal=true`
or no main category; installed without the launcher, or a refused install exiting 0; the symbolic
icon not installed; an icon cache written; uninstall taking the whole folder; an unknown action
accepted; the app's ID not the file's name; the app's icons not added to the theme, or no default
icon; Watch's missing icon back; the version from the package's metadata only, or without the
commit. One was missed at first, a refused install exiting 0, and a test was added for it.

## On hardware

| Check | How | Pass | Status |
|---|---|---|---|
| **Live recording on the bench** | The CANPico on a bus with the dash, `--bench-beacon`, and the dash polling | The pcap shows the dash's read requests, `0x0CBE1101` only. `mbetool can-summary` reads it | To do |
| **The car's rate** | Record a second node replaying a car capture at its recorded rate (about 550 frames a second) | Every frame recorded (the counts match the replay), none missed | To do |
| **Losses counted and marked (#9)** | `./capture --bench-beacon --log` into a caterham-can-node that isn't acknowledging (`can ack off`), so the beacon frame is never completed and every resend is an error event: a flood of error records | Error events counted; the queue's overflows counted and marked in the pcap and the log; offline at the end | **Done 2026-12-17** (bench). 6.2 s: 17,233 error events recorded, about 3,000 a second; the queue full 41 times, 1,911 error events lost and 0 frames; 41 markers in the pcap (Wireshark: "RX buffer overflow") and comments in the log, which `mbetool` and `./replay` skip; offline. That version marked every overflow; since the POLL run below, only those that lost frames are marked |
| **The node's POLL bursts (#9's own check)** | `./capture --bench-beacon --log` into a caterham-can-node, which polls (`can mode poll`) for 5 minutes with nothing answering, then goes back to LISTEN ACK. Its requests rebuilt from the pcap by a reader written for the check | Every request complete, in order; frames missed counted, if any | **Done 2026-12-17** (bench, 330 s). 1,523 frames, all on `0x0CBE1101`, every one a complete read request; 77 bursts: 76 of exactly 20 (the node's 20 tries) and one of 3, cut by the switch back. 0 frames missed. Between bursts the node checks the bitrate listen-only, so nothing acknowledged the beacon: 565,225 error events (ack), the queue full 1,006 times, 24,341 error events lost, 0 frames. Offline at the end. In #9's run, the old recorder lost about 1.7% of the node's frames in this set-up. The run found that every overflow was marked, even with no frame lost: fixed, with a test |
| **In the car, listen-only** | The logger project's ADR 0009 stage 1, with Easimap reading | The ECU's broadcast and Easimap's traffic, and no frames from the dash. The CANPico's error counters stay at 0 | **Done in part, 2026-11-27.** At the 420R's OBD port with Easimap reading, it recorded the ECU's broadcast and Easimap's requests and replies, about 550 frames a second, and `mbetool can-summary` read the file. The dash wasn't on the bus, and the error counters weren't noted, so those two points are still to show |
| **Replay into a device** | `./replay --bench` of a recording into the dash or a CAN node, wired straight to it, with the device acknowledging | The device locks onto the broadcast and shows its values. The summary shows 0 skipped and the CANPico's counters at 0 | To do with `./replay`. **The scratch rig did this on 2026-11-27:** 19,793 frames in 56.8 s and 13,795 in 32.7 s into the dash, with 0 skipped and TEC and REC at 0 |
| **Replay safety and speed (#10, #11)** | `./replay --bench` into a caterham-can-node wired straight to the CANPico, made-up frames on `0x123` and `0x1ABCDE01` (never the broadcast's ID). The node acknowledging (`can ack on`), or not (`can ack off`) | At any rate: no crash, frames sent or counted, and the CANPico offline at the end. Order kept. Offline whatever stops the laptop side | **Done 2026-12-16** (bench). Acknowledging: 400 and 1,000 frames a second for 15 s, all sent (14,985 of 15,000 at 1,000; 15 late); 1,500 to 3,000 a second, about 1,000 a second sent, the rest late, offline each time. 5,000 frames at 1,000 a second read back from the node's own log: all there, in order, no repeats. Started as with `&` (SIGINT ignored): SIGINT and SIGTERM stopped it in 0.06 s, offline. 5 minutes at 50 a second: 0 skipped, 0 late. Not acknowledging: it stopped itself after 6.5 s with the reason, offline. `kill -9`: the node saw the CANPico's resends end about 2.2 s later (three runs). With the laptop silent and the port open, `OFFLINE quiet` came 2.06 s after the last line |
| **The core (#20)** | The new `./capture` and `./replay` with the CANPico on a caterham-can-node in LISTEN ACK, made-up frames on `0x123` and `0x18FF0001` (never the ECU's IDs) | The same results as before the core | **Done 2026-12-17** (bench). Recording listen-only, 5 s on a quiet bus: 0 frames, offline, exit 0. Replay of 600 frames at 100 a second: all sent; while the node was still finding the bitrate, 311 skipped and 289 sent, as before. 4,000 frames at 800 a second: all sent in 5.1 s, none late or skipped. A looping replay started from a background shell (SIGINT ignored): SIGINT stopped it in 0.4 s, 15,181 of 15,181 sent, offline. A recording stopped by SIGTERM: 0.31 s, offline, exit 0. Not checked: a recording with traffic on the bus |
| **The app (#22)** | `./canpico-app` with the CANPico on a caterham-can-node in LISTEN ACK: the board's firmware, connect, Watch, a recording with a marker and a log, Acknowledge and back, close. The beacon left off | The header follows the board; files written; offline at the end; the node unchanged | **Done 2026-12-17** (bench, under a headless display). Firmware read as "MicroPython v1.16-canpico"; *Listen only* with TEC 0 and REC 0 from the board's status; a 4 s recording with its log and marker file; *Acknowledging* (the board's status said `ACK_ONLY`), then *Listen only* again; closing: "Closed.", the CANPico offline. The node stayed listening in LISTEN+ACK with 0 bus errors. **Not checked:** traffic on the bus (the bench bus was quiet), the beacon, the car guard with a real ECU, a real display and phone sizes |
| **Replay and Create in the app (#24)** | `./canpico-app` with the CANPico on a caterham-can-node in LISTEN ACK: arm, then Replay of a made-up recording on `0x123` and `0x18FF0001`, *Stop replay*, Stop; Create's frames on those IDs written and sent. Never the ECU's IDs | Sent counts match handed; *Transmitting*, then *Listen only*; offline after Stop; the node's error counters unchanged | **Done** 2026-12-17: armed through the confirmation; Replay of 2,000 frames (500 a second): 2,000 handed over and sent, none skipped or late, 4.1 s, then *Listen only*, still armed; looping, then *Stop replay*: 1,451 handed over and sent, *Listen only*; Create's 450 frames written, then sent, 450 sent; Stop during a loop: *Offline*, disarmed; the board's normal-mode status (TEC 0, REC 0) in the header; the node's bus errors 0 throughout. Not checked: the guard's stop on the board, which needs the ECU's IDs on the bus |
| **The simulated ECU (#26)** | The CANPico on a caterham-can-node in LISTEN ACK. **A:** the simulator's program from `canpico/simulator.py` for 40 s, its broadcast on `0x18FF0002` with made-up rows whose byte 0 is `0x21`–`0x24` (not row numbers, so the node can't lock onto them and nothing reaches the display), 6-byte frames on `0x123` every 100 ms, memory updates, and the delay and share changed halfway. The timing read from the node's own log (timestamped in its receive interrupt), as statistics. **B:** the app: arm, Simulate on `0x18FF0002` (the same made-up rows), change the delay and share, *Stop simulating*, Simulate again, Stop. Never the ECU's IDs | Rows on time; nothing skipped; *Transmitting*, then *Listen only*; offline after Stop; the node's error counters unchanged and its stream not locked | **Done 2026-12-17** (bench).<br>**A:** 2,368 frames sent in 40.1 s, none skipped, TEC 0 and REC 0, offline at `END`. On the wire, 2,000 broadcast frames (50.06 a second), all in order: within a cycle 10.01 ms apart on average (7.99 to 11.84 ms, standard deviation 0.69 ms), the gap 47.9 to 51.5 ms, each row every 80.00 ms (78.4 to 81.8). The first version was 93 gaps over 12 ms (worst 21 ms): USB on the board took up to 11.4 ms a line and 12.8 ms a status line (timed on the board), so USB now waits for the gap. A probe sending one frame every 10 ms with nothing else in its loop was on time through either queue (standard deviation 0.35 ms).<br>**B:** the board's firmware read; armed through the confirmation; *Transmitting*, the header in normal mode with TEC 0 and REC 0, about 51 broadcast frames a second, the drive's values shown; *Stop simulating*: *Stopped*, *Listen only*, still armed; Stop: *Offline*, disarmed.<br>The node stayed in LISTEN+ACK, its stream unlocked, bus errors 0.<br>**Not done:** answers to read requests on the board (they need the node in POLL, which wasn't asked for); the guard's stop on the board (it needs the ECU's IDs on the bus); the car broadcast on `0x0CBB0001` and `0x32E` (the node would stream it to the display) |
| **Scenarios (#28)** | The CANPico on a caterham-can-node in LISTEN ACK. **A:** `./scenario run` of the starter set's `quiet-bus`, then `run --bench` of `acknowledged` and `busy-bus`. **B:** the app: `quiet-bus` unarmed; arm, `acknowledged`; run it again and *Stop scenario*; again and Stop. The node's CAN line before and after. Not `node-polling`, which needs the node in POLL and sends on `0x0CBB0001` | All pass; the reports written, without the port; offline at the end; the node's bus errors unchanged and its stream not locked | **Done 2026-12-17** (bench).<br>**A:** all three passed, exit 0, "The CANPico is offline." `quiet-bus`: 0 frames, 0 error events, 0 missed in 10 s. `acknowledged`: 2 s of listening first (0 frames heard), then 1,000 of 1,000 sent, none skipped or late, TEC 0; 0 frames heard afterwards. `busy-bus`: 5,000 of 5,000 sent (400 and 100 a second), none skipped or late, TEC 0; then 0 frames and 0 error events. No report names the port.<br>**B:** `acknowledged` greyed out until armed, `quiet-bus` not; `quiet-bus` passed unarmed (11.1 s); `acknowledged` showed *Transmitting* and passed (1,000 sent, 18.0 s), then *Listen only*, still armed; *Stop scenario* after 237 frames: step 1 *Stopped*, step 2 *Not run*, *Listen only*, still armed; Stop after 233 frames: *Offline*, disarmed.<br>The node stayed in LISTEN+ACK, its stream unlocked, bus errors 0, before and after both |
| **The flood (#30)** | The CANPico on a caterham-can-node in LISTEN ACK, made-up frames on `0x18FF0001`, `0x18FF0000`–`0x18FF00FF`, `0x100`–`0x1FF` and `0x123`, byte 0 `0x21` (not a row number). **A:** `./flood` at set rates, a load, bursts, the most, a ramp; random IDs and data; with the node's acknowledging off for one run (`can ack off`, then on). **B:** the viper code checked on the board against CPython, listen-only. **C:** `./scenario run --bench scenarios/flood.scenario`. **D:** the app's Flood page. The node's CAN line before and after. Never the ECU's IDs | Rates reached as set up to the CANPico's limit; skipped only past it; TEC 0; offline each time; the node's bus errors unchanged and its stream not locked | **Done 2026-12-17** (bench, 500 kbit/s).<br>**A:** 1,000 a second: 1,000 reached, 0 skipped. 50 %: 1,908 a second, 50 %. Bursts of 32 every 20 ms: 1,604 a second. The most, 29-bit, 8 bytes: about 2,970 a second with zeros or a counter (2,996 with the guard on), 3,119 with random IDs and data, 3,638 with 11-bit random IDs, 7,205 with 11-bit frames of no data: the CANPico leaves about 35 µs between frames itself. In plain MicroPython, a counter reached only 1,300 a second and random IDs and data 1,988: the frames are now made by viper code. A ramp of 1,000 to 4,000 a second: 1,000, 1,999, 2,983 and 2,999 reached, the excess skipped. TEC 0 and REC 0 throughout, offline each time. With the node's acknowledging off: 0 sent, stopped after 6 s with the reason, TEC 128 (error passive), exit status 1. On the first flood after it was turned back on, while the node found the bitrate again, the CANPico's REC reached 135; the next runs started at 0.<br>**B:** every mode's bytes identical on the board and in CPython (ranges with `0x0CBE1101`, 11-bit, counters of 1 to 7 bytes, a counter's wrap at 2³⁰); random IDs within their ranges, never `0x0CBE1101`.<br>**C:** passed: 30,161 sent in 10 s at the most, 1,908 a second at 50 % on 256 random IDs, 8,096 in bursts, TEC and REC 0, then 0 frames heard.<br>**D:** greyed out until armed; 1,000 a second, then 2,500 set while it ran (2,500 reached); *Stop flood*: *Listen only*, still armed; a ramp with its four steps listed; the most for 5 s, 2,994 a second; Stop: *Offline*, disarmed.<br>The node stayed in LISTEN+ACK, its stream unlocked, bus errors 0, no restart. Its receive queue overflowed for 3,953 frames (`dropped` 3,059 to 7,012) during the first floods at the most, not afterwards.<br>**Not done:** the guard's stop on the board (it needs the ECU's IDs on the bus) |
| **The transmit boundary (#34)** | The CANPico on a caterham-can-node in LISTEN ACK: the starter scenarios `acknowledged`, `busy-bus` and `flood`, each now with `Mode: LISTEN ACK`; then the simulator (rows on `0x18FF0002` with byte 0 `0x21`–`0x24`), the replayer and the flood, a few seconds each, guarding. And the board's sorting (`HEARD`) on the CANPico's own MicroPython, fed 17 made-up frames as bytes, with no CAN controller made: nothing sent. Never the ECU's IDs | Nothing outside LISTEN ACK; the `H` lines from every program; the board's sorting the laptop's | **Done 2026-12-17** (bench).<br>**Scenarios:** all three passed, every step's boundary with nothing heard from the node (`requests` 0, `others` 0).<br>**The programs:** each sent its `H` line (0 and 0) and went offline at the end: the simulator 304 rows, the replayer 500 frames, the flood 5,016, none skipped.<br>**On MicroPython:** 5 frames of read requests and 12 others, the same 12 frames kept (4 and 8) as the laptop's. `heard()` about 0.1 ms for a frame on another ID and 0.37 ms for one of a read request; formatting the kept frames about 2 ms each, so it was moved into `htext()` (the gap), and the simulator now sorts a request's frame after answering it. MicroPython's native code saved only a quarter on request frames, so it isn't used.<br>The node stayed in LISTEN+ACK, its stream unlocked, `bus_errors` 0.<br>**Not done:** a node in POLL (never switched on unasked), so no frames were heard from it on hardware; nor `node-polling` and `node-faults`, which send on `0x0CBB0001` |
| **The node's log against the recording (#36)** | A made-up recording of 3,000 frames over 16.5 s, gaps of 2–9 ms (`0x18FF0005`, 29-bit, byte 0 `0x21`, a counter and a random tag for the run; `0x125`, 11-bit, every 7th frame), replayed by the CANPico into a caterham-can-node in LISTEN ACK, guarding. Then the node's log downloaded with `dev.py canlog` (kept out of the repository) and `./compare` of it against the file replayed. Never the ECU's IDs | Every frame replayed in the node's log, none missing; the two clocks aligned; the node's frames outside the run counted apart | **Done 2026-12-17** (bench).<br>**The replay:** 3,000 sent, none skipped or late, nothing heard from the node.<br>**`./compare`:** the node's log held 316,740 frames (everything since it was powered up); 3,000 matched, 16 of them later than 10 ms; none missing from either side; 313,740 of the node's outside the run. The node's clock +17.5 ppm against the CANPico's. The timing after the alignment, ms: earliest −1.9, 5 % −1.5, median 0.0, 95 % +4.0, latest +13.9. It's the replay's lateness and the node's together: a second CANPico recording the bus would separate them. About 2 s for the 10 MB log.<br>**Checked by hand:** the run's frames joined on their counter and tag, without `./compare`: all 3,000 found once, the drift the same.<br>**The first design** (a 5 ms tolerance, no late pass, a least-squares fit) called 105 frames missing from both sides: the same frames, 5–14 ms late. Hence late frames, the 10 ms default and the medians.<br>The node stayed in LISTEN+ACK, its stream unlocked, `bus_errors` 0, nothing more dropped |
| **End to end over Wi-Fi (#38)** | `./endtoend --bench --seconds 60` with the CANPico wired straight to a caterham-can-node in LISTEN ACK, and the laptop on the node's network receiving its stream; then the app's End to end page. The node's CAN line before and after. **It sends rows numbered 1 to 4, so the node streams them to every display: only with the owner's OK** | The node locks on; every count after the first shown arrives, in order; the delay's spread reported; the node's stream unlocked again afterwards and its bus errors unchanged | **To do**, waiting for the owner's OK. Run so far: the node's own decoder and stream code built for the laptop, sending to it: every speed shown, in order, no datagram missed |
| **On the desktop (#40)** | In a GNOME session on Fedora: `make install-app`, then CANPico from the app grid; light and dark in GNOME's settings while it runs; then `make uninstall-app` | CANPico in the app grid and the dash with its icon; the window grouped under it, not as a separate app; the pages readable in both styles; gone after uninstalling | **To do.** Run so far: the install against a temporary folder, `desktop-file-validate`, and every page in forced light and dark under a headless display |
| **The instrument look (#46)** | In a GNOME session on Fedora, at the laptop's own size and scaling: every page in light and dark; then on the bench, a CANPico on a caterham-can-node in LISTEN ACK: connect, Watch, arm, a made-up replay, Stop | Readable at a glance in both styles; nothing clipped or moving as values change; the lamps and words agree with the board; *Armed* and the red *TX* tags while armed; each greyed-out run button says why | **To do.** Run so far: every page in forced light and dark under a headless display at 1400 by 900, from the tests' fake CANPico and made-up data, and the app's tests (each interlock reason, the armed display, the groups, the colours, the plug, the readouts, the graph, the style switch) |
| **Faults (#32)** | The CANPico on a caterham-can-node in LISTEN ACK: the simulator with made-up rows on `0x18FF0002` (byte 0 `0x21`–`0x24`, not row numbers, so the node can't lock onto them) and eight faults of 2 s, 2 s apart: silent, acknowledging stops, rows out of order, short rows (4 bytes), rows of `0x00`, rows of `0xFF`, unknown IDs (`0x18FF0003`), and 250 kbit/s. What the node received read from its own log, as statistics. Never the ECU's IDs. Not the answer faults, which need the node in POLL | Each fault on the wire for its length, and the rows whole again after; the node's stream not locked | **Done 2026-12-17** (bench, 37 s).<br>**The CANPico:** all 8 faults made, 100 rows held by each of the first two (ACK_ONLY, then LISTEN_ONLY, as its status said), the rows going on through the others, about 100 frames more for the unknown ID; offline at the end. At 250 kbit/s nothing acknowledged and it went error passive (TEC 128); back at 500 kbit/s, nothing acknowledged for about 2.5 s more, 124 rows skipped, then its TEC fell to 0.<br>**The node's log:** gaps of 2.05 s for the first two; rows 4, 3, 2, 1 for 2 s; 100 frames of 4 bytes, 100 of `0x00` and 100 of `0xFF` after the row number, each in its 2 s; 101 frames on `0x18FF0003` at 50.6 a second, byte 0 `0x21`; byte 0 of every broadcast frame `0x21`–`0x24`. 50 frames a second, none repeated, through the first 31 s. After the 250 kbit/s fault, nothing for 3.45 s in all (2 s of the fault and about 1.45 s more), then 1,314 repeats of unacknowledged frames before the node acknowledged again: it finds the bitrate again listen-only.<br>The node stayed in LISTEN+ACK, its stream unlocked, `bus_errors` 0 and `dropped` unchanged, no restart.<br>**Not done:** the answer faults (late, missing, short), which need the node in POLL; the starter scenario `node-faults`, which sends on `0x0CBB0001` so the node would stream it to the display |
| **Always offline afterwards (#16)** | `./capture --bench-beacon` into a caterham-can-node, stopped by SIGINT (started with SIGINT ignored, as by a shell's `&`), SIGTERM, SIGHUP and `kill -9`; `kill -9` also during an error flood (`can ack off`), with the CANPico writing all the time to a port nobody reads. The node's frame count shows when the beacon stops. Also `--seconds`, and pulling the USB cable mid-recording | Offline each time, said so, and a later recording starts cleanly. After `kill -9`, the beacon stops within about 2 s. With USB pulled, the board restarts with CAN off | **Done 2026-12-17 in part** (bench). SIGINT, SIGTERM and SIGHUP: each stopped it in 0.26 s with exit status 0 and "The CANPico is offline.", and the node saw no beacon frame after it. `kill -9` on a quiet bus: the beacon had stopped by the node's first reading, 1.6 s after. During the flood: 191 more resends after the reading at 1.6 s, at about 3,200 a second, so it stopped about 1.7 s after. Every next recording started cleanly, and the CANPico answered at the REPL afterwards. `--seconds`: the 330 s POLL run, offline, exit status 0. **Not done:** pulling the USB cable |

Keep the evidence (`can-summary` output, counts, the controller's status) with the
logger project's private evidence. **Not the recordings themselves**: they stay off
GitHub.
