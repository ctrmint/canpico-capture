# Using it

## Setting up

```bash
make venv          # a local Python (.venv) with pyserial; once per laptop
./capture --help
```

The CANPico needs Canis Labs' MicroPython build, as supplied. The script finds the
board on USB by itself (`/dev/serial/by-id/*MicroPython*-if00`). If you have more than
one, give `--port`.

## Connecting

**Three wires:** the CANPico's CAN-H, CAN-L and GND.

| Where | CAN-H | CAN-L | Ground |
|---|---|---|---|
| A car's OBD-II port | pin 6 | pin 14 | pin 5 (or 4) |
| The dash's board | CAN-H | CAN-L | a header GND pin |

**In the car,** share the bus through an OBD-II splitter, or in parallel with another device's lead at a join.

### Wiring an OBD-II plug: check the pin numbers

A car's OBD-II port is a **female** socket. Anything you make to plug into it has a
**male** plug, whose face is the **mirror image** of the socket:

![The car's OBD-II socket and a male plug, face on, with CAN-H, CAN-L, ground and +12 V marked](images/obd2-pinout.png)

- **On a male plug, looking at the pin tips** with the wider row at the top: CAN-H
  (pin 6) is in the top row, **3rd from the left**, and CAN-L (pin 14) is directly
  below it. Pin 16 (+12 V) is bottom left.
- **From the back of the plug** (where the wires and solder are), it looks like the
  car's socket: CAN-H is 3rd from the right.
- **Wiring a male plug from a picture of the socket puts the CAN wires on pins 3 and
  11**, which carry nothing on the 420R. The ground still works, because pins 4 and 5
  sit in the middle and just swap. You then record **0 frames and 0 errors**, while
  Easimap works fine through the same splitter. That's what happened before the first
  good recording.
- **Check with the meter** against the numbers moulded on your plug: CAN-H terminal
  to pin 6, CAN-L to pin 14, GND to pin 5 (or 4), and nothing on pin 16.
- **Wire colours aren't standard** in OBD leads and splitters, so identify each wire by
  its pin number, never its colour. For your own leads, pick one convention, for
  example SAE J1939's yellow for CAN-H and green for CAN-L, and label both ends.

### Termination (JP1)

A CAN bus needs **exactly two** 120 ohm terminators, one at each end.
- **The CANPico's own terminator is jumper JP1.** With JP1 fitted, its CAN-H to CAN-L reads about 120 ohms; with it removed, open.
- **In a car,** measure the bus first: across OBD pins 6 and 14, with the ignition off.
  - **About 60 ohms:** the bus already has both terminators. **Remove JP1.**
  - **About 120 ohms:** it has one. Fit JP1 **or** another device's terminator, not both.
- **On the bench:** one terminator is enough for a short bus.

## Recording

```bash
./capture -o stage1.pcap --log                 # until Ctrl-C
./capture -o idle.pcap --seconds 60            # a fixed length
./capture --mode ack                           # when nothing else acknowledges
./capture --bench-beacon                       # BENCH ONLY: transmits
```

**In listen-only mode** (the default) the CANPico can't acknowledge frames, so something else on the bus must:
- in a car: Easimap's interface, or the dash once it acknowledges;
- if nothing does, the sender resends one frame over and over, and the recording shows that.

- **While recording,** it shows frames a second, error events, frames missed and the busiest IDs.
- **Missed frames:** frames the CANPico couldn't keep, because its receive queue was full or a
  line was lost on the way to the laptop, are counted (#9). The summary then says
  "MISSED: this recording is incomplete", with the counts, and each place is marked in the
  recording: an RX-overflow error frame in the pcap (Wireshark shows "RX buffer overflow"), a
  comment line in the log. Up to about 3,000 frames a second get through; the 420R's bus with
  Easimap reading is about 550.
- **Error events** are the controller's: its diagnostic flags, as Canis Labs' library reports
  them. Several usually come together.
- **Stopping it:** Ctrl-C, `--seconds`, or SIGTERM or SIGHUP, also when it was started in the
  background. The CANPico goes offline, and the summary says so. If the laptop side dies some
  other way (`kill -9`, a crash), the CANPico goes offline by itself 2 s later; if the laptop
  stalls for 2 s, the recording stops with that reason.

### With the Caterham dash

This follows the logger project's ADR 0009: staged, parked tests.
- **Stage 1** (the dash listen-only), with Easimap reading: the recording shows the ECU's broadcast and Easimap's traffic, and **no frames from the dash**.
- **From stage 3,** the recording shows each read request the dash sends, on `0x0CBE1101`. It's an independent record of what reached the bus.
- **Never use `--bench-beacon` on the car.**

## Replaying a recording (bench only)

`./replay` plays a recording back through the CANPico at its recorded timing, so a dash
or a CAN node on the bench gets real traffic. **It transmits every frame, so it never goes
on a car.** It refuses to run without `--bench`.

```bash
./replay --bench car.pcap                              # the whole recording, as recorded
./replay --bench --id 0x0CBB0001 --loop car.pcap       # just the broadcast, round and round
./replay --bench --start 10 --seconds 30 --speed 2 car.log
```

- **Formats:** pcap and pcapng (`LINKTYPE_CAN_SOCKETCAN`, as `./capture`, candump and
  Wireshark write them), `candump -L` logs, and the CSV from `mbetool can-dump`.
- **Wiring:** the CANPico **straight to the device under test**, CAN-H to CAN-H, CAN-L to
  CAN-L, and a ground, as for test A in the logger project. There must be one or two
  terminators on that short bus: JP1, the device's own, or both.
- **Something must acknowledge the frames.** Use the dash with acknowledging on (`can ack on`,
  or SETUP > CAN's POLL), or a CAN node in an acknowledging mode (`can ack on` on
  caterham-can-node). Otherwise the controller resends its first frame endlessly: after 6 s
  of that, the replay stops and says so. A CAN node acknowledges only once its bitrate search
  has found the bus, which can take about 4 s, so a few skipped frames at the start are normal.
- **`--seconds` is a stretch of the recording, not a run time:** `--start 10 --seconds 30`
  plays the recording's 10th to 40th second. With `--loop`, that stretch plays again and
  again until it's stopped.
- **While it plays,** it shows frames handed over, sent (acknowledged on the bus), skipped and
  late. **At the end:** the totals, the CANPico's error counters, and that it's offline.
- **Stopping it:** Ctrl-C, or SIGTERM or SIGHUP, also when it was started in the background.
  It stops sending, and the CANPico goes offline. If the laptop side dies some other way
  (`kill -9`, a crash), the CANPico goes offline by itself 2 s later.
- **Speed:** up to about 1,000 frames a second. The 420R's broadcast is 50 a second, and the
  whole bus with Easimap polling about 400. Frames beyond what the CANPico can take over USB
  are dropped as late, never sent late.
- **The recorded order is kept,** whatever the IDs.
- **Remote frames** are counted and left out; error frames and CAN FD lines are dropped.
- **Recordings stay where they are.** Replay a reference capture from its own folder; never
  copy one into this repository.

| You see | Likely cause |
|---|---|
| "Stopped: nothing on the bus acknowledged a frame for 6 s", TEC at 128 or more | Nothing acknowledged: turn acknowledging on in the device, or check the wiring and termination |
| Skipped frames at the start, then none | The device was still finding the bitrate. Normal for a CAN node |
| Skipped frames at a very high rate | The recording is faster than the bus can carry at this bitrate: check `--bitrate` and `--speed` |
| Late frames | The recording is faster than the CANPico can take over USB (about 1,000 frames a second): lower `--speed`, or replay fewer IDs with `--id` |
| "No frames to play with those options" | The `--id`, `--start` or `--seconds` choice left nothing |

## A simulated ECU (bench only)

`./simulate` makes the CANPico do what the ECU does on the bus: it sends a car's broadcast and
answers read requests, so a dash or a CAN node can be tested on the bench, polling included.
**It transmits on the ECU's own IDs, so it never goes on a car.** It refuses to run without
`--bench`.

```bash
./simulate --bench                                   # the 420R, a made-up drive, until Ctrl-C
./simulate --bench --car 620R --held                 # the 620R (inferred), idle values held
./simulate --bench --delay-ms 20 --unanswered 10     # slow answers, 1 request in 10 unanswered
```

- **The broadcast:** rows 1 to 4, 10 ms apart, every 80 ms, as the 420R sends them on
  `0x0CBB0001`. The 620R's (`0x32E`) is inferred from its calibration. `--broadcast-id` sends it
  on another ID, for a bench where the dash shouldn't show it.
- **The values:** a made-up drive, round and round every minute (idle, a pull to 6,500 rpm, a
  lift, a cruise), or idle values held (`--held`).
- **Answers:** read requests on `0x0CBE1101` are answered on `0x0CBE0111` as the ECU does, with
  the variables caterham-can-node polls. `--delay-ms` holds each answer back; `--unanswered`
  leaves that share of requests without one. Anything but a read request gets no answer.
- **Wiring and acknowledging** as for `./replay`. It stops after 6 s with nothing acknowledged.
- **The car guard:** if another ECU's traffic appears (the broadcast or replies from elsewhere),
  it goes offline at once and says so.
- **At the end:** the frames sent and skipped, requests answered, unanswered and dropped, and the
  longest gap between a request's frames. And what it heard from other nodes, if anything: the
  frames of read requests, the others, and the first few others (#34).

### Faults (bench only)

`--fault` injects a fault into the simulated ECU: only what the CAN controller can make (ADR 0003),
each for a set time, one at a time. The board ends each fault itself, so its length doesn't
depend on USB. Repeat `--fault` for more.

```bash
./simulate --bench --fault "silent at 5 s for 3 s"
./simulate --bench --fault "bitrate 250k at 10 s for 2 s" --fault "late 300 ms at 20 s for 10 s"
```

A fault is written `<kind> [<value>] [at <time>] for <time>`:

| Fault | Value | What the CANPico does | What it tests on the device |
|---|---|---|---|
| `silent` | | No rows and no answers, still acknowledging | Staleness: values marked stale, then fresh again |
| `noack` | | Nothing sent and nothing acknowledged | A device that transmits with nothing acknowledging: its retries and error counters |
| `bitrate` | `125k`, `250k`, `500k` or `1M` | The rows at another bitrate | Bitrate finding and error handling |
| `unknown` | an ID | A frame on that ID in each of the gap's four slots (50 a second) | Unknown IDs ignored, the lock kept |
| `short` | 0 to 7 bytes | The rows with fewer bytes | The decoder's length check |
| `zeros`, `ones` | | Every byte after the row number `0x00`, or `0xFF` | The lowest and highest values |
| `order` | | Rows 4, 3, 2, 1 | Rows read by their number, not their place |
| `late` | 1 to 2000 ms | Answers after that delay | The poll's timeout |
| `missing` | | No answers | The poll's retries and timeout |
| `cut` | 1 to 7 bytes | Answers with their last bytes cut | The poll's length check |

- **The controller:** `silent` puts it in ACK_ONLY mode, `noack` in LISTEN_ONLY, and `bitrate`
  makes it again at the other bitrate; afterwards it's made again as it was. Each change takes
  the board about 0.7 ms.
- **Counted:** the frames a fault held back (rows, answers and one-off frames), and the faults
  made.
- **Never on the ECU's IDs:** `unknown` refuses them and the broadcast's own ID, and the unknown
  frames' byte 0 is `0x21`, not a row number.
- **At the wrong bitrate the car guard is blind:** the board can't read another ECU's frames
  then. Nothing acknowledges the rows either, by design, so the stop for nothing acknowledged
  waits until 1 s after the fault.
- **On the bench (2026-12-17):** after 2 s at 250 kbit/s, a caterham-can-node in LISTEN ACK took
  about 1.5 s more to find the bitrate again, and acknowledged nothing until it had.

## A flood (bench only)

`./flood` makes the CANPico load the bus: it makes frames itself, on the board, and keeps its
32-frame transmit queue fed, at a set rate, a bus load, in bursts or as fast as the bus takes
them. It measures the rate reached from the controller's own transmit times. **It transmits as
fast as it's set to, so it never goes on a car.** It refuses to run without `--bench`.

```bash
./flood --bench --id 18FF0001 --data 21 --rate 2000 --seconds 10    # 2,000 frames a second
./flood --bench --id 18FF0001 --data 21 --fill counter --max         # as fast as the bus takes them
./flood --bench --ids 100-1FF --data 21 --load 50 --seconds 10       # half the bus, IDs in turn
./flood --bench --random-ids 18FF0000-18FF00FF --data 21 --fill random --max
./flood --bench --id 123 --data A5 --burst 32 --every 20             # 32 back to back every 20 ms
./flood --bench --id 18FF0001 --data 21 --ramp 500:3500:500          # each rate for 5 s
```

- **The IDs:** `--id`, `--ids` (a range in turn) or `--random-ids` (random in a range). Up to
  three hex digits is 11-bit, longer 29-bit. Nothing is ever sent on the ECU's request ID,
  `0x0CBE1101`: a range or random IDs skip it, and a flood on it alone is refused.
- **The data:** `--data` gives the leading bytes; `--fill` what follows, up to `--dlc` bytes
  (8 by default): zeros (`fixed`), a `counter` (its last bytes, up to 4, from 1) or `random`
  bytes. On a bench with a CAN node, keep byte 0 outside the broadcast's row numbers (1 to 8
  and FF), as `21` is, so the node can't take the flood for an ECU's broadcast.
- **The pace:** `--rate` in frames a second, `--load` in percent of the bus (without stuff bits,
  so a little more in fact), `--max`, `--burst` with `--every` (ms), or `--ramp FROM:TO:STEP` with
  `--step-seconds` (5 by default). `--seconds` stops it (a ramp has its own length).
- **What the CANPico reaches** (bench, 2026-12-17, 500 kbit/s): about 2,970 frames a second of
  29-bit, 8-byte frames of zeros, 3,120 with random IDs and data (fewer stuff bits), 3,640 of
  11-bit ones, and 7,200 of 11-bit frames with no data. The CANPico leaves about 35 µs between
  frames itself, so it can't fill the bus completely.
- **Skipped** frames were due with no room in the transmit queue: the bus took fewer than asked.
  A ramp past the bus's limit shows where that is.
- **Wiring and acknowledging** as for `./replay`. It stops after 6 s with nothing acknowledged.
- **The car guard:** if the ECU's traffic appears (its broadcast or replies), it goes offline at
  once and says so.
- **At the end:** the frames sent and skipped, the rate reached at the last rate set (each step's
  for a ramp), and the controller's TEC and REC.

## Test scenarios

`./scenario` runs test scenarios: text files of steps that listen, acknowledge, send made-up frames,
simulate the ECU or flood the bus, with checks on what each counts, and a Markdown and a JSON report of each run.
The format and the starter set are in [scenarios.md](scenarios.md). A scenario's `Mode:` heading
(LISTEN, LISTEN ACK or POLL) checks the device's transmit boundary in every step: anything it sends
outside its mode fails the run, and the first frames outside are marked in the report (#34).

```bash
./scenario list                                              # the starter set
./scenario run scenarios/quiet-bus.scenario                  # listens only
./scenario run --bench scenarios/acknowledged.scenario       # transmits: bench only
```

- **Made-up data only:** no step reads a recording.
- **A scenario that transmits** needs `--bench`, listens for 2 s before each such step and stops on
  the ECU's traffic, as `./replay` does. **Never on a car.**
- **Reports** go in `./reports` (`--reports` for another folder); `.gitignore` keeps them out of
  the clone's commits. They never include the port's path.

## A node's log against a recording

`./compare` matches a caterham-can-node log, frame by frame, against a recording of the same run (#36).
It sends nothing and needs no CANPico.

```bash
./compare node-logs/node-….clog run.pcap                  # the node's log, then the recording
./compare node.clog run.log --tolerance-ms 20 --json result.json
```

- **The node's log** is a `.clog` from the node's `dev.py canlog`. It's read with the node's own
  reader, so caterham-can-node's clone must be beside this one (or `CATERHAM_CAN_NODE` names it).
- **The recording** is a pcap, pcapng, candump log or CSV: the CANPico's recording of the run, or
  on a bench the file that was replayed into the node.
- **The clocks are aligned:** the offset from frames that appear once or twice on each side, then
  the drift. The fit goes through medians, so a tail of late frames doesn't pull it.
- **Matched** frames have the same ID, format and bytes within the tolerance (10 ms unless
  `--tolerance-ms` says otherwise). **Late** ones match later than that, within 2 s.
- **Missing** frames are on one side and not the other, inside the span both cover. Frames before
  or after it are counted apart. So frames lost at the very start or end of a log count as outside.
- **Identical frames that repeat faster than twice the tolerance** can be paired one off after a
  loss: the counts stay right, those pairs' times don't. Use a smaller tolerance for them.
- **The timing** after the alignment is signed: + is later in the node's log. Earliest, 5 %,
  median, 95 % and latest.
- **Missing frames** are listed by time, ID and length; `--data` adds their bytes. A car's frames
  are private: keep both files and the result out of the repositories.
- **The exit status** is 0 when nothing is missing, 1 when something is, and 2 when the files
  can't be compared.

## End to end over Wi-Fi (bench only)

`./endtoend` measures a caterham-can-node from its CAN input to its Wi-Fi stream (#38): the
delay from each CAN frame to the stream, and every value lost or repeated on the way.

```bash
./endtoend --bench --seconds 60
./endtoend --bench --seconds 300 --json result.json
```

**It transmits rows numbered 1 to 4, so it needs `--bench`.** Wire the CANPico straight to the
node, never to a car. The node locks onto the rows and streams their values to every receiver: a
display on its network shows engine speeds counting up from 1.

- **On CAN:** the simulated ECU sends the 420R's broadcast (`--car 620R` for the other) with the
  engine speed counting 1, 2, 3, …, one step for each row 1, so a new count every 80 ms. The
  board notes when it sent each.
- **On the laptop:** the node's stream, received as a display receives it, on UDP port 5010
  (`--stream-port`), by multicast (`--group`, `--interface`) or by unicast with the laptop as
  one of the node's targets. The laptop must be on the node's network. It's read with the
  node's own `tools/c7ns.py`, from its clone beside this one (or `CATERHAM_CAN_NODE`). Nothing is
  sent to the node and no secret is used.
- **First it waits up to 3 s for the node's STATUS:** with none, it says so and the CANPico
  never transmits. It prints the node's version, mode and broadcast before and after.
- **One clock:** the board's times are carried onto the laptop's by its status lines, so the
  delays are measured on one clock. They read low by the least USB delay, about a millisecond.
- **The delay** is from each count's CAN frame to the first VALUES datagram showing it: earliest,
  5 %, median, 95 % and latest. The node sends VALUES every 50 ms, so up to 50 ms of it is the
  wait for the next one. The node's own age of the value in that datagram is shown too.
- **Lost** counts never appear in the stream, counted from the first one shown. The ones before
  it went while the node locked on, and are counted apart. **Older after newer** counts VALUES
  showing an older count than one already shown.
- **Datagrams:** the sequence numbers not received, and those received twice. A reply the node
  sent to another device also leaves a gap, so a gap here isn't always a loss.
- **The exit status** is 0 when every count arrived in order, 1 when one didn't, and 2 when it
  couldn't run: no stream, the node's clone missing, or no CANPico.

## Checking a capture

```bash
python3 <caterham-420r-ecu skill>/scripts/mbetool.py can-summary capture.pcap
python3 <caterham-420r-ecu skill>/scripts/mbetool.py easimap-trace --ec2 <definition> capture.pcap
```

- **`can-summary`:** IDs, 11 or 29-bit, frame rates, the broadcast's rows, and Easimap traffic.
- **Wireshark:** opens the pcap directly.
- **The `.log`:** works with `can-utils` (`canplayer`) and with `mbetool`.

## The desktop app

```bash
sudo dnf install gtk4 libadwaita python3-gobject   # Fedora, once
make venv                                          # sees the system's GTK
./canpico-app
make install-app                                   # CANPico in GNOME's app grid, run from this clone
```

![The Watch page: frames per ID, the 420R's broadcast decoded, the engine speed's graph, the node's polls and the trace, from made-up data](images/app-watch.png)

- **In the app grid:** `make install-app` puts CANPico in GNOME's app grid and dash, with its
  icon. It still runs from this clone, so run `make uninstall-app` before moving or deleting the
  clone. Both touch only `~/.local/share`; neither needs root.
- **Updating:** the installed app runs whatever the clone has checked out, so `git pull` (or
  `git checkout v2.1`) updates it; close the app and open it again. About gives the version and
  the commit. Run `make install-app` again only after moving the clone.
- **Light or dark:** the panel follows GNOME's style. Live data is on dark screens in both
  (ADR 0004).
- **The header strip:** the mode's lamp and word (*Listen only*, *Acknowledging*,
  *Transmitting*), the bus state's lamp and word (*Error active*, *Error passive*, *Bus off*),
  and the controller's TEC and REC. A lamp is green, amber, red or grey; the word beside it says
  the same.
- **The pages** are grouped by what they do to the bus: *Bus*, *Bench* (each marked *TX*: it
  can transmit) and *Checks*.
- **Why a button is greyed out:** the line under every run button says why it can't start, for
  example *Not connected*, *Bench mode is off*, *Recording* or *No recording*.
- **Readouts:** the screens' figures are in a fixed-width face with their units. A dash means
  nothing yet; a dimmed value hasn't changed for over a second.
- **The ECU's IDs** have a coloured square before them in the IDs table and the trace: amber the
  broadcast, blue read requests, pink replies.
- **Connect:** choose the board and the bitrate, then Connect. Every connection starts
  listen-only. *Mode* switches to acknowledging; the header always says which it is.
- **Watch:** what's on the bus. Bold bytes changed since the ID's last frame. The Broadcast card
  decodes the 420R's or the 620R's rows (the 620R's are inferred). The ECU's ID string is never
  shown. *Pause* freezes the trace; the search keeps only lines with that ID or those bytes.
- **Record:** recordings go in Documents/CANPico unless another folder is chosen, never in the
  repository. *Start on* waits for an ID or for a value crossing a level, and keeps the seconds
  before it. Ctrl+M adds a marker with the note.
- **Replay (bench only):** open a recording, choose the IDs, start, length, speed and loop,
  then *Replay*. It plays as `./replay` does and stops after 2 s if nothing acknowledges. When
  it ends, the CANPico listens again.
- **Create:** a car's broadcast with values held or ramped (*From*, *To*), and frames by ID and
  bytes; several steps separated by commas go in turn, one every period. *Write recording*
  saves a pcap and a log; *Send* (bench only) transmits them.
- **Simulate (bench only):** a simulated ECU, as `./simulate`: the car, a made-up drive or held
  values, and the broadcast's ID, then *Simulate*. The answers' delay and the share left
  unanswered can change while it runs. It shows its counts and the values it is sending.
  *Faults*: the fault, its value and how long, then *Inject* while it runs; the fault's subtitle
  says what it tests, and the counts show the fault under way and the frames held back.
  *Other frames heard* counts what other nodes sent that wasn't a read request.
- **Flood (bench only):** a flood, as `./flood`: the IDs, the data and the pace, then *Flood*.
  The rate set and reached, the bus load, sent, skipped, TEC and REC, once a second; a ramp's
  steps at its end. The rate and the load can change while it runs.
- **Scenarios:** the starter set, and files opened from disk, with what each needs and the device's mode. *Run*, then
  each step's state and checks as they come, and the result with its report. One that only
  listens runs once connected; one that transmits needs bench mode too. *Stop scenario* ends it
  and the CANPico listens again. Reports go in `reports` beside the recordings.
- **Compare:** a node's log and a recording, then *Compare*, as `./compare` does. The counts, the
  timing, and the first frames missing from each side; *Show bytes* adds their bytes. It needs
  no CANPico.
- **End to end (bench only):** the car, the seconds, and the stream's port and group, then
  *Run*, as `./endtoend --bench` does. Greyed out until bench mode is armed. While it runs: sent,
  skipped, the datagrams received and the engine speed in the stream. At the end: the node, the
  counts lost or out of order, the datagrams, and the delay. With no stream from a node, it says
  *No stream heard* and the CANPico listens again without transmitting.
- **Bench mode (bench only):** the *Bench* switch asks first, then lets this connection
  transmit. Armed, the box says *Armed* over hazard stripes and the *TX* tags turn red. It
  covers: the bench beacon, Replay, Create's *Send*, Simulate, Flood, scenarios that transmit and End to end. Before transmitting, the app listens
  for 2 s and refuses if the ECU's traffic is there; it stops if the ECU appears. That check
  can't see a sleeping ECU: **never arm it on a car.**
- **No ECU writes:** on the ECU's request ID `0x0CBE1101`, only read requests are ever sent.
  Create refuses anything else there; Replay and `./replay` leave it out and count it.
- **Stop** (Ctrl+.) takes the CANPico offline. Closing the window waits for it.
- **About** (in the menu) gives the version and the clone's commit.

| Shortcut | Does |
|---|---|
| Ctrl+. | Stop |
| Ctrl+Return | Connect or disconnect |
| Ctrl+R | Record or stop recording |
| Ctrl+M | Add a marker |
| Ctrl+P | Pause the trace |
| Alt+1 to Alt+9 | Connect, Watch, Record, Replay, Create, Simulate, Flood, Scenarios, Compare |
| Alt+0 | End to end |
| Ctrl+Q | Quit |

### The pages

These come from made-up data: the tests' fake CANPico, made-up files and a made-up node stream.

![Connect: the board, its firmware and access, the bitrate and the mode, and the wiring card with the plug drawn from its pins](images/app-connect.png)

![Watch in the dark style: the panel follows GNOME's style, the screens stay dark](images/app-watch-dark.png)

![Simulate, running: the car, the values, the broadcast ID, the answers, faults, and the counts](images/app-simulate.png)

![Scenarios: the starter set, with what each needs and the device's mode, and the steps](images/app-scenarios.png)

![Compare: a node's log against a recording, with the frames missing and the timing](images/app-compare.png)

![End to end: the counts, lost or in order, and the delay from CAN to the stream](images/app-endtoend.png)

## Troubleshooting

| You see | Likely cause |
|---|---|
| "No CANPico found" | Not plugged in, or more than one board connected: give `--port` |
| "Permission denied", or the app's *Access* says to use the dialout group | The user may not open serial ports: `sudo usermod -aG dialout $USER`, then log out and in again |
| "Could not exclusively lock port" | Another program has the CANPico open: stop it first |
| "The CANPico didn't start the recorder" | The board is busy or stuck. Unplug and replug its USB, then try again |
| 0 frames | No traffic reaches it: check the wiring (above all, a male plug wired as a mirror image: see "Wiring an OBD-II plug") and the ignition. Remember that in listen-only mode something else must acknowledge |
| One ID repeated thousands of times a second | Nothing acknowledges the sender, so it keeps resending. Add something that acknowledges, or use `--mode ack` |
| Many error events | A bitrate mismatch (try `--bitrate`), swapped CAN-H and CAN-L, or wrong termination |
| Thousands of error events a second, each ack, bit1, stuff and bus-off | The CANPico is transmitting (`--bench-beacon`) and nothing acknowledges, so it resends endlessly. Turn acknowledging on in the device |
| "MISSED: this recording is incomplete" | More traffic than the CANPico can pass over USB (about 3,000 frames a second), or a flood of error events filling its queue: check the error events too. The places are marked in the pcap and the log |
| "the CANPico went offline by itself" | The laptop side stalled for 2 s, or was suspended. Record again |
| "Stopped: the ECU's traffic is on the bus" | The car guard saw the ECU's broadcast or replies while transmitting, and went back to listen-only, disarmed. If this is a car, disconnect the CANPico |
| "frames on 0x0CBE1101 left out" | The recording has frames there that aren't read requests: they're never sent |

## Private data

A recording of a car is private. Keep it out of this repository and off GitHub:
`.gitignore` already excludes `*.pcap`, `*.pcapng` and `*.log`.
