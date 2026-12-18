# Architecture

```text
CAN bus ── CANPico (CAN controller + transceiver, RP2040) ──USB── laptop: ./capture (canpico) ── capture.pcap
                │                                                         └─ capture.log (optional)
                └─ Canis Labs MicroPython, running the recorder uploaded by the script
```

## The code

`./capture`, `./replay`, `./simulate`, `./flood`, `./scenario`, `./compare`, `./endtoend` and the
desktop app (`./canpico-app`) are front ends over one core: the `canpico` package (#20, ADR 0003).
The command line's front ends, `canpico_capture.py`, `canpico_replay.py`, `canpico_simulate.py`,
`canpico_flood.py`, `canpico_scenario.py`, `canpico_compare.py` and `canpico_endtoend.py`, hold
only the options, the printing and the exit status. The app's,
`canpico_app/`, holds only its window and pages (#22).

| Module | What it holds |
|---|---|
| `canpico/board.py` | One program on one CANPico: finding the port, the upload through the raw REPL, `READY`, writing without waiting, and the stop (`END`, then Ctrl-C, then back to the REPL) |
| `canpico/stopping.py` | The stop request, and Ctrl-C, SIGTERM and SIGHUP for the command line |
| `canpico/files.py` | Frames, and the pcap, pcapng, candump and CSV files |
| `canpico/recorder.py` | The recorder: its program for the board, the records, `Listening` (the session, whose files can start and stop while it runs) and `record()` (one file from start to end) |
| `canpico/replayer.py` | The replayer: its program for the board, the timing, and `replay()` |
| `canpico/ecu.py` | The ECUs' IDs, both cars' broadcast rows (decoded and encoded), ISO-TP, read requests and their replies, the identify reply's masking, and the rule that only read requests go on the request ID |
| `canpico/monitor.py` | What Watch shows: per ID, the trace, bus load, error events, TEC and REC, decoded values, polls, the broadcast's timing; and what the car guard looks for |
| `canpico/recording.py` | The app's recording: splitting by size or time, a trigger with the seconds before it, markers |
| `canpico/safety.py` | Arming per connection, and the car guard |
| `canpico/connection.py` | One board as the app uses it: sessions one after another in a worker thread, the mode, the beacon, replays, the simulator, floods, scenarios, end to end, Stop |
| `canpico/create.py` | Made-up frames: frames by ID and bytes, a car's broadcast rows with values held or ramped, written as a recording |
| `canpico/simulator.py` | The simulated ECU: its program for the board, the variables the node polls, a made-up drive, faults while it runs, and `simulate()` |
| `canpico/faults.py` | Faults (CAP-18): what each does and tests, as people write them, their checks, and their lines to the board |
| `canpico/boundary.py` | The device's transmit boundary (CAP-20): what a node may send in each mode, the board's sorting of what it hears (shared by the simulator, the replayer and the flood) and the laptop's, and the marked frames |
| `canpico/flood.py` | The flood: its program for the board, the plan (IDs, data, pace) and its checks, the rate reached from the board's transmit times, and `flood()` |
| `canpico/scenario.py` | Test scenarios: the format, the runner (each step through the recorder, the replayer, the simulator or the flood), the checks and the reports |
| `canpico/nodetools.py` | caterham-can-node's own tools, loaded by file from its clone (beside this one, or `CATERHAM_CAN_NODE`): its log reader and its stream reader, so neither format is copied here |
| `canpico/compare.py` | A caterham-can-node log against a recording (CAP-20): the node's own reader; the clocks' alignment; matching, late and missing frames; the timing |
| `canpico/endtoend.py` | End to end over Wi-Fi (CAP-20): the board's clock on the laptop's, the node's stream received, and each count's delay, losses and repeats |

- **Sessions report through events.** `record()`, `replay()`, `simulate()`, `flood()` and a
  scenario's `run()` give them to a callback, in the session's own thread: the recorder's `Started`
  and `Progress`, the replayer's, the simulator's and the flood's `Progress`, once a second (the
  flood's `Started` and a ramp's `StepEnded` too, and the simulator's `Injected` for a fault), and a scenario's
  `RunStarted`, `Guarding`, `StepStarted`, `StepProgress`, `StepEnded` and `RunEnded`. They return a result with the counts and why they stopped. The
  core never prints, exits or needs GTK.
- **Board I/O runs in the thread that calls the session.** The app runs them in a worker
  thread (`canpico/connection.py`) and passes their events to its UI thread. The UI reads the
  monitor four times a second.
- **Stopping is one request** (`Stop`), checked at every pass of a session's loop. A signal
  handler or another thread sets it, and a session always stops the same way: `END`, the lines
  still on their way, the last status and `OFFLINE`, then Ctrl-C if that doesn't come within
  3 s.
- **One session per port** in a program. A `/dev/serial/by-id` link and the port it points to
  count as one. The port is also locked while it's open (`exclusive`), so a second program
  can't use it at the same time.
- **Errors:** `BoardError`, with a message for people, when the CANPico can't be found, opened
  or started. A program that didn't start is stopped, and its port freed. A recording whose
  file can't be written stops the CANPico before saying so.

## The app (`canpico_app/`, #22 to #40)

- **The header** always shows the board's state: *Offline*, *Listen only*, *Acknowledging*,
  *Transmitting* or *Idle* (offline between a scenario's steps), from the session's own start, with TEC, REC and the error state from the
  board's status line. Stop (Ctrl+.) and the bench switch are beside it.
- **The pages are in a sidebar** (#26), Alt+1 to Alt+0: Connect, Watch, Record, Replay, Create,
  Simulate, Flood, Scenarios, Compare and End to end. A header has no room for ten.
- **Each page is a class of its own** (`canpico_app/*_page.py`), most of them two columns of
  preference groups that keep their places (`columns.py`). The window passes each page the
  connection's state changes and events, and asks each to update its controls. The board's
  sessions run in the connection's worker, never in a page; only Connect touches the board
  itself, to list the CANPicos and read one's firmware before connecting.
- **Light and dark** follow GNOME's style: the CSS (`style.css`) uses only the theme's colours.
  Every symbolic icon the app names must be in the icon theme (a test checks it: Adwaita 50
  has no `utilities-system-monitor-symbolic`).
- **On the desktop** (#40): `canpico_app/desktop.py`, run by `make install-app`, writes
  `io.github.ctrmint.CANPico.desktop` and the app's icons in `~/.local/share` (or
  `$XDG_DATA_HOME`), the `Exec` key naming this clone's `./canpico-app`. The file's name is the
  application's ID, so GNOME matches the window to it. No icon cache is written: GNOME reads
  that folder without one, and a cache left there would hide icons other programs add later.
  `make uninstall-app` removes those three files and nothing else. The icons live in the
  package (`canpico_app/icons`), and the app adds that folder to the icon theme at start, so
  they show whether it's installed or not. The version in About is the clone's (`pyproject.toml`
  and its commit), as in the scenario reports.
- **Every connection starts listen-only and disarmed.** Switching to acknowledging, or to the
  beacon, restarts the session with the new program: the board goes offline in between.
  Nothing switches while recording, from the moment Record is pressed: the session counts a
  recording it has been asked for before its loop has opened it (#42).
- **Transmitting** (the bench beacon, Replay, Create's Send, Simulate, Flood and a scenario that
  sends, simulates or floods) needs bench mode armed
  for this connection, after a confirmation that names what will transmit. Then the car guard: 2 s of
  listening with none of the ECU's traffic (`0x0CBB0001`, `0x0CBE0111`, `0x32E`), and during
  the run, a stop as soon as any appears (back to listen-only, disarmed) or once nothing is
  acknowledging (offline). The guard is a heuristic; arming is the safeguard.
  - **The beacon** runs in the recorder's session, so the monitor sees the bus: the guard stops
    it on the ECU's traffic, or after 200 acknowledge errors.
  - **A replay** runs the replayer, which doesn't pass on what it receives. So the guard runs
    on the board: the replayer reads its receive queue and goes offline at once
    (`OFFLINE ecu`) on any of the ECU's frames. It stops after 2 s with nothing
    acknowledged. When it ends by itself, or with *Stop replay*, the board listens again, in
    the mode it had, and the 2 s of listening start again before the next run. While it runs,
    the header's TEC and REC come from the replayer's status lines.
  - **The simulator** and **the flood** are guarded the same way on the board, and end the
    same way.
  - **A scenario** listens for 2 s again before each step that transmits, and stops there on
    the ECU's traffic: listen-only, disarmed. Its steps are the recorder's, the replayer's, the
    simulator's and the flood's sessions, with their own guards.
  - **No ECU writes:** on `0x0CBE1101` (29-bit), only a single frame
    `07 01 00 00 00 00 <page> <address>` or a first frame of that form followed by its
    continuations, in sequence, can be sent (`ecu.RequestRule`). Create refuses anything else
    there; Replay and `./replay` leave it out and count it. There is no override.
- **Create** makes a car's broadcast (rows 1 to 4 in 10 ms slots of an 80 ms cycle: the
  420R's, measured; the 620R's timing is inferred), its values held or ramped evenly over the
  run, and frames by ID and bytes, one or several in turn at a period. It writes them as a
  pcap with a candump log, or sends them as a replay. Nothing in it transmits by itself.
- **Simulate** runs the simulated ECU (below) until *Stop simulating*: the car, a made-up drive
  or held values, and the broadcast's ID are set before it starts; the answers' delay and the
  share left unanswered can change while it runs. It shows the counts and the values it is
  sending. A fault (CAP-18), with its value and length, is injected while it runs
  (`connection.inject_fault`), checked against the simulation's bitrate and broadcast ID.
- **Flood** runs a flood (below) until its time is up, *Stop flood* or a ramp's end: the IDs,
  the data and the pace are set before it starts; the rate or the load can change while it
  runs. It shows the rate set and reached, sent, skipped, TEC and REC, and a ramp's steps.
- **Scenarios** run one at a time, from the starter set or a file, until they end or *Stop
  scenario*; each step shows its state and checks as they come, and the report goes in
  `reports` beside the recordings. One that only listens needs no arming.
- **Compare** runs `compare.compare_files` in a thread of its own, not the board's worker: it
  never touches the CANPico, and works offline.
- **End to end** runs `endtoend.run` in the board's worker (`connection.end_to_end`), guarded and
  armed as Simulate is: the header says *Transmitting* only once the simulator has started. With
  no stream from a node it ends before the CANPico transmits, and the connection listens again.
- **Always offline at the end:** Stop, closing the window (it waits for `OFFLINE`, at most
  10 s), Ctrl+Q, SIGINT, SIGTERM or SIGHUP, a lost port, or a fault in the worker. If the app
  itself dies, the board goes offline by itself 2 s later.
- **Recordings** go in a folder outside the repository (Documents/CANPico by default); one
  inside it is refused.

## Two halves

**On the CANPico: the recorder.** It is a short MicroPython program, `CODE` in
`canpico/recorder.py`.
- **How it gets there:** the script uploads it through the **raw REPL** every time it starts. Nothing is written to the board's flash, so the board is unchanged afterwards.
- **What it uses:** Canis Labs' built-in CAN library (`rp2.CAN`, `CANFrame`, `CANID`), with
  error events switched on (`recv_errors=True`): without it, the controller keeps none (#9).
- **Its loop:**
  - take whatever has arrived (frames, error events, overflow records) as bytes, with
    `recv(as_bytes=True)`, and send it in one numbered line;
  - in bench-beacon mode, send its beacon frame every 10 ms;
  - read the laptop's lines: `K` keeps it going, `END` stops it;
  - once a second, write a status line.
- **It goes offline:** at `END`, on Ctrl-C or an error (its `finally` block), and by itself when
  no line has arrived from the laptop for 2 s, so it doesn't stay online if the laptop side is
  killed or crashes (#16).

**On the laptop: `canpico/recorder.py`, under `./capture`.** It reads the lines, writes the pcap and the optional
log, counts what was lost, and shows progress. It writes `K` every 0.5 s. Ctrl-C, SIGTERM and
SIGHUP (unless ignored, as under `nohup`) all stop it the same way: `END`, then the lines still
on their way, the last status and `OFFLINE`; if that doesn't come within 3 s, Ctrl-C to the
board. SIGINT is handled even when a shell started it in the background, where it arrives
ignored (#16, as #11 for replay).

## The line protocol

| Line | Direction | Meaning |
|---|---|---|
| `READY <hz>` | CANPico to laptop | The recorder is running. `<hz>` is the timestamp clock: 1,000,000 (microseconds) |
| `B <n> <records hex>` | CANPico to laptop | Records of 19 bytes (below), up to 130 a line. `<n>` is the number of the line's first record, counting from 0 |
| `S <records> <controller status>` | CANPico to laptop | Once a second, and at the end: the records sent so far, and the controller's mode, TEC, REC and state |
| `OFFLINE <why>` | CANPico to laptop | The controller is offline: `end`, `stopped` (Ctrl-C), `quiet` (nothing from the laptop for 2 s) or `error` |
| `K` | Laptop to CANPico | Keep-alive, every 0.5 s |
| `END` | Laptop to CANPico | Stop |

**The records** are those of the CANPico's `recv(as_bytes=True)`, which the manual doesn't
describe. The layout comes from Canis Labs' driver source (`canis-can-sdk`,
`mcp25xxfd.c`) and was checked on the board on 2026-12-17:

| Bytes | Frame (type 1) | Overflow (type 2) | Error event (type 3) |
|---|---|---|---|
| 0 | Type 1; bit 7 set for a remote frame | Type 2 | Type 3 |
| 1–4 | Timestamp, big-endian | Time of the first loss | Timestamp |
| 5 | DLC | | |
| 6 | ID filter index | | |
| 7–10 | ID word, big-endian: bit 29 marks a 29-bit ID (then bits 28–0 are the ID); an 11-bit ID is in bits 28–18 | Frames lost | Details: the controller's `BDIAG1` register. Bits 16–21: bit0, bit1, ack, form, stuff and CRC errors; bit 23: bus-off |
| 11–18 | Data (bytes past the DLC are stale) | Error events lost (11–14) | |

**Counting what was lost (#9):**
- **The receive queue** holds 128 records. When it fills, the driver turns its last place into
  an overflow record and counts the frames and error events it drops there. The recorder
  passes it on like any other record, so the loss is counted exactly, at the point it
  happened.
- **On the way to the laptop:** each line carries the number of its first record, and the
  status lines the count so far, so a line lost or damaged on the way shows as a gap, with the
  number of records in it.
- **Not seen:** the controller's own 32-frame buffer, before the driver's queue. The driver
  doesn't report its overflows. It would take the CANPico's interrupt handling stalling for
  32 frame times, about 8 ms at full load.

**Speed:** about 3,000 records a second at most (bench, 2026-12-17: an error-event flood).
USB is the limit:
- The board's text output (`sys.stdout.write`) sends each character in its own USB packet:
  about 10 to 20 KB/s, 220 frames a second with one text line per frame. That is the likely
  cause of #9's losses, not confirmed: the old recorder couldn't report where it lost them.
- Its byte output (`sys.stdout.buffer.write`), which the recorder uses, manages about 110 KB/s,
  and a record takes 38 hex characters.
- Taking a full queue (128 records) as bytes costs about 3 ms, and hex-encoding it 2 ms.

## Replay (`canpico/replayer.py`, under `./replay`; bench only)

The same idea in the other direction. The script uploads a small replayer through the raw
REPL, which sets the controller to normal mode and reads lines from USB (#10, #11):

| Line | Direction | Meaning |
|---|---|---|
| `READY` | CANPico to laptop | The replayer is running |
| `B <hex>` | Laptop to CANPico | Send these frames now: up to 16 records of 19 bytes, in the layout `CANFrame.from_bytes` takes. As many as the transmit FIFO has room for go to `send_frames(…, fifo=True)`; the rest are counted as skipped |
| `K` | Laptop to CANPico | Keep-alive: the laptop is still there |
| `END` | Laptop to CANPico | Stop |
| `S <queued> <sent> <skipped> <bad> <controller status>` | CANPico to laptop | Every 0.5 s, and at the end. `sent` counts transmit events: frames that went out and were acknowledged. `bad` counts damaged lines |
| `H <read-request frames> <others>`, `X r\|o <ms> <id hex> <1 or 0> <hex or ->` | CANPico to laptop | When it guards: what it heard from other nodes (`canpico/boundary.py`, #34), with the status line when the counts change: the frames of read requests in Easimap's form on `0x0CBE1101`, and the others, the ECU's own left out; then each of the first 4 and 8 kept, from the program's start |
| `OFFLINE end`, `OFFLINE quiet` or `OFFLINE ecu` | CANPico to laptop | The controller is offline (its `finally` block, also after Ctrl-C or an error). `ecu`: the app's car guard saw the ECU's traffic |

- **Timing is kept on the laptop.** The frames due at each pass, every 2 ms or so, go in
  one `B` line, relative to the first frame and scaled by `--speed`.
- **The record layout** was found on the board (2026-12-16; the manual doesn't give it):
  byte 0 bit 0 marks a remote frame; byte 1 is the DLC; bytes 7–10 are a big-endian word
  whose bit 29 marks a 29-bit ID, bits 28–18 hold an 11-bit ID (or a 29-bit ID's top 11
  bits) and bits 17–0 the rest of a 29-bit ID; bytes 11–18 are the data.
- **The FIFO queue keeps the recorded order.** The default priority queue sends the lowest ID
  first, so a batch's 11-bit frames would overtake its 29-bit ones.
- **Neither side waits:**
  - **The CANPico** queues only what the transmit FIFO has room for, and counts the rest as
    skipped. A send that waited on a full queue was what hung the first version of the rig.
  - **The laptop** writes without blocking. While earlier lines are still on their way (more
    than 3840 bytes in the USB serial driver, which counts each buffer in use as 1280), due
    frames wait and share the next line; a frame more than 50 ms behind its time is dropped
    as late. A blocking write is what crashed replay at high rates (#10).
- **The CANPico goes offline by itself** when no line has arrived for 2 s, so it doesn't stay
  online if the laptop side is killed or crashes (#10, #11). The laptop writes `K` at least
  every 0.5 s through gaps in the recording.
- **Stopping:** Ctrl-C, SIGTERM and SIGHUP (unless ignored, as under `nohup`) end the replay
  the same way: `END`, then the last status and `OFFLINE`; if that doesn't come within 3 s,
  Ctrl-C to the board. SIGINT is handled even when the shell started the replay in the
  background, where it arrives ignored (#11).
- **Nothing acknowledging:** if frames stay queued with none sent for 6 s, the replay stops
  and says so. A CAN node acknowledges only after its bitrate search, which can take about 4 s.
  The app stops after 2 s (CAP-16): there, the board has been listening before it starts.
- **The board going offline by itself** (it heard nothing for 2 s, or the car guard) ends the
  replay at once, as a fault, saying why (#20, #24).
- **The car guard on the board** (the app only): with `guard`, each pass reads the receive
  queue as records (`recv(as_bytes=True)`, 19 bytes each) and goes offline on any of the ECU's
  own frames: `0x0CBB0001` or `0x0CBE0111` as 29-bit, or `0x32E` in either format. A call
  gives at most 13 records, so it makes up to four calls a pass while they come back full. The
  CANPico's own frames never come back to it. `./replay` doesn't use it.
- **Only read requests on `0x0CBE1101`,** as in the app: anything else there is left out
  before the replay starts, and counted.
- **Speed:** about 1,000 frames a second at most (bench, 2026-12-16). The board's USB reading
  is the limit: about 60 KB/s, and a line costs about 0.7 ms plus 16 µs a character. The
  first version, one frame per line split with `str.split()` (1.2 ms on the board), managed
  about 370.

## The simulated ECU (`canpico/simulator.py`, under `./simulate`; bench only)

A CANPico that does what the ECU does on the bus (CAP-15, #26), for testing the node and the dash
on a bench. It moved here from the node's `tools/ecu_sim.py` (ADR 0003, decision 6), which now
calls it.

| Line | Direction | Meaning |
|---|---|---|
| `READY` | CANPico to laptop | The simulator is running |
| `R <row> <hex>` | Laptop to CANPico | A broadcast row's 8 bytes, kept until changed |
| `M <hex>` | Laptop to CANPico | Memory: triples of page, address and byte, up to 20 a line |
| `C <delay ms> <unanswered %>` | Laptop to CANPico | The answers' delay and the share left unanswered |
| `T <id hex> <1 or 0> <hex>` | Laptop to CANPico | One frame now, 29-bit or 11-bit (the node's broadcast diagnostics, #78) |
| `F <fault> <ms> [<value>…]` | Laptop to CANPico | A fault for that long (CAP-18, #32), ending any under way: `silent`, `noack`, `zeros`, `ones`, `order`, `missing`; `bitrate <profile>`; `unknown <id hex> <1 or 0> <hex>`; `short <length>`, `late <ms>`, `cut <bytes>` |
| `K` | Laptop to CANPico | Keep-alive |
| `END` | Laptop to CANPico | Stop |
| `S <sent> <skipped> <answered> <unanswered> <dropped> <gap max µs> <gap mean µs> <held> <faults> <fault or -> <controller status>` | CANPico to laptop | Every 0.5 s, and at the end. The gaps are between a request's frames, as the board received them; held, the frames faults kept back; faults, how many were made; then the fault under way |
| `Q <µs>`, then the `S` line, then `V <count> <µs>` lines | CANPico to laptop | Counting only (`./endtoend`, #38): in place of the `S` line alone, the board's clock as it starts writing, the status, then each count sent since the last, with when its row 1 went out. Written as bytes in one go: text writes run at about 12 KB/s, bytes at about 110 KB/s |
| `H <read-request frames> <others>`, `X r\|o <ms> <id hex> <1 or 0> <hex or ->` | CANPico to laptop | What it heard from other nodes (`canpico/boundary.py`, #34), with the status line when the counts change: the frames of read requests in Easimap's form on `0x0CBE1101`, and the others, the ECU's own left out; then each of the first 4 and 8 kept, from the program's start |
| `OFFLINE end`, `OFFLINE quiet` or `OFFLINE ecu` | CANPico to laptop | As the replayer's |

- **The board keeps the broadcast's timing** (ADR 0003, decision 4): rows 1 to 4, one every
  10 ms, then a 50 ms gap, so each row every 80 ms, as the 420R sends them. The laptop sends a
  row only when it changes, at most every 50 ms.
  - **USB waits for the gap.** On the board, reading a line took up to 11.4 ms and writing the
    status line up to 12.8 ms (bench, 2026-12-17), so a slot could be 10 ms late. Now the board
    reads lines and writes its status only while the next row is at least 15 ms away (`USB_MS`):
    in the gap after row 4, which leaves about 35 ms of every 80 for USB. The status goes first,
    so lines can't starve it, and a memory line holds at most 20 bytes.
  - **No pauses inside a cycle:** each row's frame is built once, when the row arrives, and the
    garbage is collected in the gap.
  - **Measured on the wire** by the node's log (bench, 2026-12-17): frames within a cycle 10.01 ms
    apart on average (7.99 to 11.84 ms), each row every 80.00 ms (78.4 to 81.8). Before these
    changes, 93 of 1,500 gaps in a cycle were over 12 ms, the worst 21 ms.
  - A slot more than 40 ms late starts the cycle again rather than sending a burst.
  - One-off frames (`T`) go out in the gap too; answers go out at once, whenever a request
    arrives.
- **Answers** come from the memory map: a read request on `0x0CBE1101` (ISO-TP, reassembled on
  the board) gets `81 <bytes>` on `0x0CBE0111`, ISO-TP with no flow control, through the FIFO
  queue so a reply's frames keep their order (#73 in the node). Anything but a read request
  gets no answer. The delay holds an answer back; the share is spread evenly (with 25 %,
  every fourth request).
- **The variables** are the node's polled ones (`MBE_9A4_VARS` in the node's `mbe_poll.c`),
  scaled and little-endian as the ECU stores them. `tests/test_simulator.py` checks them
  against the node's table when the node's clone is beside this one (or
  `CATERHAM_CAN_NODE` names it), and checks every page's answer as the node reassembles it.
- **The cars:** the 420R's broadcast as measured on the owner's car (29-bit `0x0CBB0001`); the
  620R's on `0x32E` with the rows its calibration configures, inferred. The made-up drive:
  idle, a pull to 6,500 rpm, a lift and a cruise, every 60 s, warming from 60 °C to 88 °C.
- **The car guard runs on the board** as in the replayer: any of the ECU's traffic other than
  its own (it never hears itself) takes it offline at once. It stops after 6 s with nothing
  acknowledged on the command line, 2 s in the app.
- **Offline at the end** as the other programs: `END`, Ctrl-C, or 2 s with nothing from the
  laptop.

### Faults (`canpico/faults.py`; CAP-18, #32)

Only what the CAN controller can make (ADR 0003, decision 7), injected into the simulator; error
frames are left for a later research issue.

- **The board times them:** an `F` line starts a fault and the board ends it itself, at its own
  clock, even in the middle of a cycle, so a fault's length doesn't depend on USB. One at a
  time: a new `F` line ends the one under way first.
- **The controller's modes:** `silent` makes the controller again in ACK_ONLY mode (nothing
  sent, still acknowledging), `noack` in LISTEN_ONLY (nothing sent or acknowledged), `bitrate`
  in NORMAL at another bitrate; at the end it's made again in NORMAL at the run's own. Each change
  took the board about 0.7 ms (bench, 2026-12-17), inside one row's slot. In ACK_ONLY or
  LISTEN_ONLY, rows, answers (also those already waiting their delay) and one-off frames are
  held back and counted, never sent.
- **The rows:** `order` sends row 4 in row 1's slot and so on; `short`, `zeros` and `ones` build
  each row's frame from its bytes as it goes out (the board keeps every row's bytes); `unknown`
  sends a frame, built once, in each of the gap's four 10 ms slots.
- **The answers:** `late` replaces the delay, `missing` holds every answer back, and `cut` drops
  the last bytes of each (never the `0x81`), so its ISO-TP length says fewer.
- **The car guard:** still on in ACK_ONLY and LISTEN_ONLY, which receive; blind at a wrong
  bitrate. The laptop's stop for nothing acknowledged waits until 1 s after a fault, since
  nothing acknowledges the rows at a wrong bitrate.
- **Checks on the laptop** (`Fault.check`): the value's range, never one of the ECU's IDs or the
  broadcast's own for `unknown`, never the run's own bitrate; `./simulate` and scenarios also
  refuse faults that overlap or outlast the simulation.

## The flood (`canpico/flood.py`, under `./flood`; bench only)

Frames made on the CANPico itself (CAP-17, #30, ADR 0003 decision 4), so USB isn't the limit.

| Line | Direction | Meaning |
|---|---|---|
| `READY <room>` | CANPico to laptop | Running; the room in the FIFO transmit queue (32) |
| `R <frames a second>` | Laptop to CANPico | A new rate, from now; 0 for as fast as the bus takes them |
| `K` | Laptop to CANPico | Keep-alive |
| `END` | Laptop to CANPico | Stop |
| `S <ms> <made> <queued> <sent> <skipped> <last µs> <rate> <controller status>` | CANPico to laptop | At the start, every 0.5 s, at each new rate and at the end |
| `H <read-request frames> <others>`, `X r\|o <ms> <id hex> <1 or 0> <hex or ->` | CANPico to laptop | When it guards: what it heard from other nodes (`canpico/boundary.py`, #34), with the status line when the counts change: the frames of read requests in Easimap's form on `0x0CBE1101`, and the others, the ECU's own left out; then each of the first 4 and 8 kept, from the program's start |
| `OFFLINE end`, `quiet`, `ecu` or `refused` | CANPico to laptop | As the replayer's; `refused` for a flood on `0x0CBE1101` alone |

- **The queue is kept fed:** each pass of the board's loop reads the room in the FIFO queue
  (`get_send_space`) and queues what is due: at a rate, the frames due since the rate was set;
  in bursts, the burst every period; at the most, the room. What is due with no room is
  *skipped*, so a rate past the bus's limit shows how far past.
- **The rate reached is measured on the wire:** `sent` counts the controller's transmit events
  (`recv_tx_events`, 9-byte records), and `last µs` is the latest one's timestamp on the
  controller's clock (its clock at the start, before any). The laptop divides the frames sent by
  the time between samples: once a second for Progress, and from the start of the last rate set
  for the result. A ramp's steps are split at the board's own S line for each new rate.
- **Frames are made in batches of 16** as 19-byte records for `CANFrame.from_bytes` (the
  replayer's layout), patched in place by viper functions (MicroPython's native code with raw
  pointers): 5 to 20 µs a frame, against up to 250 µs in plain MicroPython, which held random IDs
  and data to about 2,000 frames a second (bench, 2026-12-17). One ID with fixed data is made once.
  A counter is the frame's last bytes, up to 4, from 1, round again after 2³⁰ (or its width).
  Random IDs and bytes come from `uos.urandom`, one call a batch.
- **Never on the ECU's request ID:** a range or random IDs skip `0x0CBE1101` (29-bit), and the
  board refuses a flood on it alone (`OFFLINE refused`) even if the laptop's check were
  bypassed. The laptop refuses it first (`Plan.check`).
- **The CANPico's own limit** (bench, 2026-12-17, 500 kbit/s): about 35 µs between frames on top
  of the frame itself, so about 2,970 frames a second of 29-bit, 8-byte frames of zeros (about 89 %
  of the bus with stuff bits), and 7,200 of 11-bit frames with no data.
- **The car guard runs on the board** as in the replayer, from `./flood`, the app and scenarios
  alike: any of the ECU's traffic takes it offline at once (`OFFLINE ecu`). Reading the receive
  queue costs nothing measurable at the most (bench, 2026-12-17). It stops after 6 s with nothing
  acknowledged on the command line, 2 s in the app and in scenarios.
- **Offline at the end** as the other programs: `END`, Ctrl-C, or 2 s with nothing from the
  laptop.

## Scenarios (`canpico/scenario.py`, under `./scenario`; CAP-19, #28)

The format, the steps, the checks and the reports are in [scenarios.md](scenarios.md).

- **No program of its own:** each step uploads the recorder (`listen`, `acknowledge`), the
  replayer (`send`, from `create.build`), the simulator (`simulate`, with its faults) or the flood
  (`flood`; a load is made a rate at the run's bitrate), and the board goes
  offline at the end of every step. `wait` leaves it offline.
- **The car guard, again before each step that transmits:** 2 s with the recorder, listen-only;
  any of the ECU's traffic stops the run there (`ECU_SEEN`). During the step, the board's own
  guard (`OFFLINE ecu`) and a stop after 2 s with nothing acknowledged.
- **The device's transmit boundary** (`Mode:`, #34): each step's `requests` and `others` come from
  the board's `H` and `X` lines (the replayer and the flood guard in scenarios), or for listening
  from a `boundary.Listener` the `Monitor` feeds with every frame. The Mode adds `expect` checks
  (`boundary=True`), and the frames outside it, of those kept, go in the report. On the board,
  `heard()` keeps a frame and `htext()` formats it with the status, so formatting (about 2 ms a
  frame) falls in the simulator's gap; the simulator sorts a request's frame after answering it
  (about 0.4 ms a frame; bench, 2026-12-17).
- **Checks don't stop a run; faults do:** a failed check fails the scenario after every step
  has run, while the board going quiet, nothing acknowledging, the ECU's traffic or Stop end it
  there, and the rest are *not run*.
- **Counts:** a listening step's come from a `Monitor` fed by the recorder (frames, IDs, error
  events, missed frames, the ECU's frames, by ID) and the board's last status line (TEC, REC); a
  send step's from the replayer's result; a simulate step's from the simulator's; a flood step's
  from the flood's, its `rate` the rate reached.
- **In the app** (`connection.run_scenario`), a scenario is one job in the worker thread: the
  header follows its steps, Stop or *Stop scenario* end it, and afterwards the board listens
  again in the mode it had (or stays offline after a fault or Stop). The reports are written by
  the worker; a folder that can't be written is reported, and the run still counts.
- **Reports** never include the port's path, which carries the board's serial number.

## A node's log against a recording (`canpico/compare.py`, under `./compare`; CAP-20, #36)

- **The node's own reader:** `tools/caterham_logger/clog.py` from caterham-can-node's clone (beside
  this one, or `CATERHAM_CAN_NODE`), loaded from its file with `importlib` (`canpico/nodetools.py`):
  it needs only Python's standard library. Nothing of the format is copied here. Error frames are left out.
- **The offset:** the most common difference, to the millisecond, between the two sides' times
  for frames that appear at most 3 times on each side (ID, format, remote, bytes). With fewer than
  3 of those, a sample of 500 of the recording's frames.
- **The drift:** frames matched within 50 ms of that offset, sorted by time, in up to 20 bins; a
  line by least squares through each bin's median time and median difference. Medians, not
  means: delays have a tail on one side only (bench: −1.9 to +13.9 ms around the median). Under
  a second of span, the offset alone.
- **Matching:** each recording frame, in time order, takes the earliest frame of the node's with
  the same key within the tolerance of its aligned time (10 ms by default). What's left on each
  side is paired the same way within 2 s: late. The rest, inside the span both logs cover, is
  missing; outside it, counted apart. The first 20 missing on each side are kept to list.
- **Speed:** about 2 s for a 10 MB log (317,000 frames) against 3,000 frames.

## End to end over Wi-Fi (`canpico/endtoend.py`, under `./endtoend`; CAP-20, #38; bench only)

- **Counting on the board:** the simulator, with `count`, puts a count in row 1's engine speed
  (bytes 2 and 3, 1 rpm a step) as it sends each row 1, and notes `utime.ticks_us()` as it hands
  the frame to the controller (about 0.25 ms before it has left, on a free bus at 500 kbit/s). The laptop can't time the rows itself: it sends a row's values only when they
  change, and the board sends them in its own slots.
- **The board's clock on the laptop's:** each `Q` line's µs is unwrapped (it wraps at 2^30, about
  18 minutes), and its arrival minus it is an offset that includes USB's delay. The least offset
  within 10 s either side is taken: the drift between the clocks is followed, and USB's delays
  drop out but for the least of them.
- **The stream** is read with the node's `tools/c7ns.py`, which checks each datagram's CRC. VALUES,
  STATUS and FRAMES are kept with their arrival times. COMMAND and REPLY, which carry the node's
  HMAC, are left alone. The socket joins the group on the interface given, and takes unicast to
  the port too. Nothing is sent.
- **The analysis:** each datagram is taken once per (session, sequence). For each count, the
  first VALUES showing it as valid gives the delay and the node's age. Lost counts are the ones
  after the first shown that never appear. A VALUES showing an older count than the newest shown
  is older after newer. Sequence numbers not received are counted per session.
- **A run:** the receiver starts and waits up to 3 s for a STATUS, so the node and its mode are
  known before and after. Then the simulator runs with held values and counting, and the stream
  is read for 0.5 s more before the receiver closes.

## Timestamps

- **Where they come from:** the controller's free-running **32-bit microsecond** counter, so frame timing doesn't depend on USB.
- **The wrap:** the counter wraps about every 71.6 minutes. The script adds 2³² µs whenever a timestamp drops by more than half the range.
- **Anchoring:** the first frame is anchored to the laptop's clock at the moment it arrived. Every later frame is placed by the counter.

## The pcap format

- **The file:** classic libpcap (magic `0xA1B2C3D4`, version 2.4, microseconds), link type **227, `LINKTYPE_CAN_SOCKETCAN`**: the format of Linux SocketCAN captures.
- **Each record** is 16 bytes:

| Bytes | Content |
|---|---|
| 0–3 | CAN ID and flags, **big-endian**: the ID in bits 0–28; bit 31 = 29-bit (EFF); bit 30 = remote (RTR) |
| 4 | Data length (0–8) |
| 5–7 | Padding |
| 8–15 | Data, padded with zeros |

- **Error events** aren't written to the pcap. They're counted and reported.
- **A remote frame** keeps its DLC in the length byte, with no data.
- **A place where frames may be missing is marked** with a SocketCAN error frame:
  ID word `0x20000004` (error flag, controller problem), length 8, data
  `00 01 00 00 00 00 00 00` (RX overflow). Wireshark shows it as "RX buffer overflow";
  `mbetool` and `./replay` skip error frames. An overflow that lost only error events isn't
  marked: they aren't in the recording, so nothing is missing from it.

## The candump log (`--log`)

One line per frame, in `candump -L` style:
`(1795796520.397628) can0 0CBB0001#FF00000000000000`.
- A 29-bit ID is written with 8 hex digits, an 11-bit one with 3.
- A remote frame is written as `#R`, followed by its DLC when that isn't 0 (`#R3`), as
  candump writes it.
- A loss is a comment line where it happened, for example
  `# (1795796520.397628) missed 7 frames and 2 error events: the CANPico's receive queue was full`.
  candump-style readers (`canplayer`, `mbetool`, `./replay`) skip lines that don't start with `(`.

## Limits

- **Classical CAN only.** The CANPico library can do CAN FD, but the car doesn't use it.
- **One bitrate profile per rate:** Canis Labs' `BITRATE_*_75` (a 75% sample point).
- **Recording:** about 3,000 records a second at most; losses beyond that are counted and
  marked. The car's whole bus with Easimap polling is about 550 frames a second. Replay sends up
  to about 1,000 frames a second.
