# Changelog

## 2.1 (2026-12-18)

The app as a bench instrument (#46, CAP-23, ADR 0004): a new look on every page, with the same behaviour.

- **Screens and readouts:** live data on dark screens in both styles, each figure in a
  fixed-width face with its unit, in a slot that doesn't move as the value changes.
- **The header strip:** lamps beside the mode's and the bus state's words, then TEC and REC.
- **The bench interlock:** *Armed* over hazard stripes in the header, red *TX* tags on the pages
  that transmit, and under every run button the reason it can't start (the owner asked why
  Replay was greyed out: bench mode wasn't armed).
- **The pages grouped** as Bus, Bench and Checks.
- **A scope's graph,** identity colours for the ECU's broadcast, requests and replies in the IDs
  table and the trace, and the OBD plug drawn from its pins on the wiring card.
- **Updating an installed app (#48):** the docs say how. CANPico in the app grid runs from the
  clone, so pulling or checking out a release updates it; close the app and open it again.

## 2.0 (2026-12-18)

The desktop app (#14, ADR 0003): ten pages over one core library, with the bench tools also as commands.

- **On the desktop (#40):** `make install-app` puts CANPico in GNOME's app grid with its own icon,
  still run from the clone; `make uninstall-app` takes it away. About gives the clone's version
  and commit.
- **The Watch page's icon** was missing on Adwaita 50, which has no
  `utilities-system-monitor-symbolic`: it's an eye now, and a test checks every icon the app names.
- **Every command is in the package** (`pyproject.toml`), and the docs show each page, from made-up
  data.
- **End to end over Wi-Fi (#38, CAP-20; bench only):** `./endtoend --bench` and an **End to end**
  page measure a caterham-can-node from its CAN input to its stream.
  - **On CAN,** the simulated ECU counts row 1's engine speed, 1, 2, 3, …, and the board notes
    when it sent each. Its status lines carry its clock onto the laptop's.
  - **The stream** is received as a display receives it, read with the node's own `c7ns.py`:
    nothing is sent to the node and no secret is used.
  - **It reports** the delay from each count's CAN frame to the first VALUES showing it, the counts
    lost or seen after a newer one, and the datagrams missed or received twice.
  - **It needs a stream first:** with no STATUS from a node in 3 s, the CANPico never transmits.
- **A node's log against a recording (#36, CAP-20):** `./compare` and a **Compare** page match a
  caterham-can-node log frame by frame against a recording of the same run.
  - **The node's own reader** reads the log, from its clone beside this one: one copy of the format.
  - **The two clocks are aligned** (the offset, then the drift, through medians). Frames are
    matched by ID, format and bytes within a tolerance, and what's left within 2 s is late.
  - **It reports** the frames missing from either side inside what both cover, and the timing
    after the alignment. Missing frames' bytes only when asked: a car's are private.
- **The device's transmit boundary, on the bench (#34, CAP-20):** the hardware counterpart of
  caterham-can-node's `tests/test_can_transmit_boundary.py`.
  - **Everything the CANPico hears from another node is sorted:** frames of read requests in
    Easimap's form on `0x0CBE1101`, and others. The simulator does it on the board, as do the
    replayer and the flood when they guard, and listening steps from the recorder's frames.
  - **A scenario's `Mode:` heading** (LISTEN, LISTEN ACK or POLL) checks every step against what
    the device may send in that mode; a frame outside fails the run and is marked in the report.
    The starter set says its mode.
  - **`./simulate` and the Simulate page** say what was heard from other nodes.
  - **Fixed:** the simulator's program stopped on a one-byte ISO-TP first frame on `0x0CBE1101`.
- **Faults in the simulated ECU (#32, CAP-18):** only what the CAN controller can make, each
  for a set time and naming what it tests on the device.
  - **Silence** (still acknowledging), **nothing acknowledged**, **the wrong bitrate**, **unknown
    IDs** in the broadcast's gap, rows **short**, all `0x00` or all `0xFF`, rows **out of order**,
    and answers **late**, **missing** or **cut short**.
  - **`./simulate --fault "silent at 5 s for 3 s"`** (repeatable), a *Faults* group on the
    Simulate page (*Inject* while it runs), and `fault` lines under a scenario's simulate step.
  - **The board ends each fault itself,** so its length doesn't depend on USB; changing the
    controller's mode or bitrate takes it about 0.7 ms.
  - **Counted:** the frames a fault held back, and the faults made.
  - **A starter scenario,** `node-faults.scenario`, for a node's staleness and decoder (on the
    420R's own broadcast ID: its display shows the made-up values).
- **The flood (#30, CAP-17):** frames made on the CANPico itself, so USB isn't the limit.
  - **`./flood --bench`** and a **Flood** page in the app (Alt+7; Scenarios moves to Alt+8): one
    ID, a range in turn or random IDs; leading bytes, then zeros, a counter or random bytes; at a
    rate, a bus load, in bursts, as fast as the bus takes them, or a ramp of rates.
  - **The rate reached is measured on the wire,** from the controller's own transmit times, and
    shown once a second with the bus load, frames sent and skipped, TEC and REC; a ramp shows each
    step's. The app can change the rate while it runs.
  - **Up to what the CANPico can send** (bench, 2026-12-17, 500 kbit/s): about 2,970 frames a
    second of 29-bit, 8-byte frames, 3,640 of 11-bit ones. The frames are made by MicroPython's
    viper code, a few µs each.
  - **Never on `0x0CBE1101`:** ranges and random IDs skip it, and a flood on it alone is refused,
    on the laptop and on the board.
  - **Guarded like a replay:** bench mode, 2 s of listening first in the app, offline at once on
    the ECU's traffic, and a stop when nothing acknowledges.
  - **A `flood` step in scenarios,** and a starter scenario, `flood.scenario`.
- **Test scenarios (#28, CAP-19):** text files of steps that listen, acknowledge, send made-up
  frames or simulate the ECU, with checks on what each counts (`docs/scenarios.md`).
  - **`./scenario list`, `check` and `run`,** and a **Scenarios** page in the app: each step's
    state and checks as they come, and the result.
  - **A starter set:** a quiet bus, made-up frames acknowledged, a busier bus, and a node's
    polling answered by the simulated ECU.
  - **Every run writes a Markdown and a JSON report,** with the scenario's SHA-256, the
    CANPico's firmware and canpico-capture's version, but never the port's path.
  - **Guarded as the rest:** one that transmits needs `--bench` or bench mode, and listens for
    2 s without the ECU's traffic before each step that transmits.
- **The simulated ECU, here (#26, CAP-15):** moved from caterham-can-node's `tools/ecu_sim.py`,
  which now calls it.
  - **`./simulate --bench`** and a **Simulate** page in the app: the 420R's broadcast (measured)
    or the 620R's (inferred), a made-up drive or held values, and answers to read requests as
    the ECU gives them, with a settable delay and a share left unanswered.
  - **The board keeps the timing** of the broadcast and answers itself; the laptop sends only
    the values. It reads and writes USB only in the 50 ms gap after row 4, so on the wire (the
    bench, by the node's log) the rows stay 8 to 11.8 ms apart and each comes every 80 ms.
  - **The variables** are the node's polled ones; a test keeps them to the node's table when the
    node's clone is beside this one.
  - **Guarded like a replay:** bench mode, 2 s of listening first, offline at once on another
    ECU's traffic, and a stop when nothing acknowledges.
- **No test can open a real port (#26):** `tests/conftest.py` refuses real serial ports and finds
  no CANPico unless a test's fake is in place.
- **Replay and Create in the app (#24, CAP-12, CAP-14, CAP-16):**
  - **Replay:** a recording, its IDs, start, length, speed and loop, with the counts as it runs.
    It stops after 2 s with nothing acknowledged, and listens again when it ends.
  - **Create:** the 420R's or the 620R's broadcast with values held or ramped, and frames by ID
    and bytes, alone or as a sequence; written as a pcap and log, or sent.
  - **Transmitting stays deliberate:** both need bench mode and 2 s of listening without the
    ECU's traffic. While they run, the replayer itself watches for the ECU's frames and goes
    offline at once (`OFFLINE ecu`): the app goes back to listen-only, disarmed.
- **No ECU writes, with no override (#24):** on `0x0CBE1101`, only read requests (and their
  ISO-TP continuations) are sent. `./replay` leaves anything else there out and says how many;
  Create refuses it.
- **A replay notices the CANPico going offline by itself** (found in #20) and stops, saying why.
- **The desktop app's first pages (#22, CAP-11, CAP-12, CAP-13, CAP-21, CAP-22):**
  `./canpico-app`, on GTK 4 and libadwaita.
  - **The header** always shows the board's state (*Offline*, *Listen only*, *Acknowledging*,
    *Transmitting*), with TEC, REC and the error state; Stop on Ctrl+.
  - **Connect:** the boards, their firmware, the bitrate and the mode, what to do when the port's
    access is refused, and the wiring card.
  - **Watch:** a table per ID, the 420R's or 620R's decoded values, the broadcast's timing, the
    polls (the ECU's ID string masked), error events with their likely cause, a graph, and the
    trace.
  - **Record:** split by size or time, a trigger with the seconds before it, markers, and the
    count per ID afterwards; never into the repository.
  - **Bench mode** is armed per connection after a confirmation; the bench beacon needs it, and
    the car guard: 2 s of listening without the ECU's traffic, and a stop if it appears.
  - **Always offline** after Stop, closing, a signal, a lost port or a fault.
  - `make venv` now makes the venv with the system's packages, for GTK: remake an existing one
    (`rm -rf .venv && make venv`).
- **The port is locked while in use:** a second program, `./capture` included, can't open a
  CANPico that's already recording or replaying. A board-access error now says how to get
  access (the dialout group).
- **One core under `./capture` and `./replay` (#20, CAP-11):** the `canpico` package, which
  the desktop app will use too. The command line behaves as before, except on four error paths:
  - `./capture` reports an output file it can't write, after stopping the CANPico, instead of
    a Python traceback;
  - `./replay` reports a port it can't open instead of a traceback;
  - a stop while the replayer starts now waits for it to start, then stops it like any other
    stop and confirms it's offline. It used to exit at once and leave the CANPico to go
    offline by itself 2 s later;
  - if the port fails after the CANPico has said it's offline, `./capture`'s summary now says
    it's offline, as `./replay`'s did.
- **The desktop app is decided (#14, #18):** ADR 0003, and its requirements CAP-11 to CAP-20.
- **`./replay` (bench only):** plays a recording back through the CANPico at its recorded
  timing, into a dash or a CAN node on the bench (#7, CAP-08, CAP-09, ADR 0002).
  - Reads pcap, pcapng, `candump -L` logs and `mbetool can-dump` CSV.
  - `--speed`, `--start`, `--seconds`, `--id` and `--loop`.
  - Refuses to run without `--bench`, warns every time, skips rather than waits on a full
    transmit queue, and always leaves the CANPico offline.
  - It's the 2026-11-27 replay rig made into a tested command.
- **Replay always leaves the CANPico offline, and goes faster (#10, #11, CAP-09):**
  - **The CANPico goes offline by itself** 2 s after the laptop stops talking to it, so a
    killed or crashed replay no longer leaves it online, resending.
  - **Ctrl-C, SIGTERM and SIGHUP stop it cleanly,** also when it was started in the
    background, where SIGINT used to be ignored.
  - **It stops when nothing acknowledges,** after 6 s, and says why.
  - **No more write timeouts at high rates:** the laptop never waits on USB. Frames the
    CANPico can't take in time are dropped as late and counted.
  - **About 1,000 frames a second,** up from about 370: frames go over in batches, as
    `CANFrame.from_bytes` records.
  - **The recorded order is kept:** frames go through the controller's FIFO queue.
  - **"sent" now counts frames acknowledged on the bus,** not frames queued.
  - `--help` says `--seconds` is a stretch of the recording, not a run time.
- **The recorder counts the frames it misses (#9, CAP-10, CAP-04):**
  - **Frames it couldn't keep are counted,** shown while recording and in the summary, and
    marked where they happened: an RX-overflow error frame in the pcap, a comment in the log.
    The CANPico's own overflow records give the exact count; numbered lines show any lost on the
    way to the laptop.
  - **About 3,000 frames a second,** up from about 220: the CANPico sends its records in
    batches through its byte output. Its text output sent each character in its own USB
    packet; that is the likely cause of #9's losses, not yet confirmed.
  - **Error events are counted:** the CANPico kept none before, because the recorder didn't
    ask for them, so every recording said `errors 0`.
  - **A remote frame keeps its DLC** in the pcap and the log (`#R3`).
- **The recorder always leaves the CANPico offline (#16, CAP-05):** Ctrl-C, SIGTERM and SIGHUP
  stop it cleanly, also when it was started in the background; the CANPico goes offline by
  itself 2 s after the laptop side stops; and the summary says whether the CANPico confirmed
  it's offline, with exit status 1 if it didn't.
- **Fixed: no switching from the moment Record is pressed (#42, CAP-12).** Until the session
  had opened the recording, a moment later, the mode could still be switched and the other pages'
  controls stayed enabled. Main's CI caught it once on a slow runner.

## 1.0 (2026-11-28)

The first release.

- **Records a CAN bus to pcap** with a Canis Labs CANPico on a laptop's USB, in the
  SocketCAN format (`LINKTYPE_CAN_SOCKETCAN`) that Wireshark and the Caterham ECU
  skills' `mbetool` read. Optionally also a `candump -L` text log.
- **Listen-only by default:** the CANPico never drives the bus. `--mode ack`
  acknowledges frames, and `--bench-beacon` transmits for bench tests only, with a
  warning every time.
- **Timestamps from the controller's microsecond clock,** unwrapped across its 32-bit
  wrap and anchored to the laptop's clock.
- **Progress while recording** (frames a second, error events, the busiest IDs), a
  count per ID at the end, and the CANPico always left offline.
- **Nothing written to the board's flash:** the recorder is uploaded through the raw
  REPL at every start.
- **`./capture` launcher, `make venv`, `make test`,** and CI on every push.
- **Tests:** end to end through a fake CANPico with made-up frames, read back by an
  independent pcap reader (7 tests).
- **Docs:** using it (wiring, termination with JP1, the mirrored-plug trap, a pinout
  diagram), architecture, requirements (CAP-01 to CAP-07, TEST-01), test plan, and
  ADR 0001.
- **Recorded a live bus** on 2026-11-27: a Caterham 420R at the OBD port, listen-only,
  with Easimap reading.
