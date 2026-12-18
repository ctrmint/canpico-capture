# CANPico capture

Records a CAN bus to a **pcap** file with a Canis Labs **CANPico** plugged into a laptop's
USB. It is **listen-only by default**: the CANPico never drives the bus.

It was built for the Caterham CAN Logger Display project, to give:
- **an independent view of the car's bus:** what the ECU, Easimap and the dash actually send;
- **bench tests of the dash:** recording what it sends, without a commercial USB-CAN adapter;
- **bench traffic:** `./replay` plays a recording back into a dash or a CAN node, `./simulate` acts as the ECU, answering its read requests, with faults if wanted, and `./flood` loads the bus up to its limit. All three transmit, so they're **bench only**.

Wireshark opens the files, and the Caterham ECU skills' `mbetool` reads them:
`can-summary`, `decode-can` and `easimap-trace`.

## Quick start

```bash
make venv                                   # once: a local Python with pyserial
./capture                                   # listen-only, 500 kbit/s, until Ctrl-C
./capture -o idle.pcap --seconds 60 --log   # stop after 60 s; also a candump-style .log
```

- **While recording,** it shows frames a second, error events, frames missed and the busiest IDs, once a second.
- **At the end,** it switches the CANPico off the bus and prints a count per ID. If the CANPico
  couldn't keep every frame, it says so, and the places are marked in the recording.
- **It always leaves the CANPico offline:** on Ctrl-C, SIGTERM or SIGHUP, and by itself 2 s
  after the laptop side stops, even if that is killed.
- **`capture`** uses this folder's `.venv` when it exists, so there's nothing to activate.

## Modes

| Option | What the CANPico does on the bus | Where |
|---|---|---|
| *(default)* `--mode listen` | **Nothing at all:** no frames, no acknowledgements, no error flags | Safe on a car. Something else must acknowledge the frames |
| `--mode ack` | Acknowledges the frames it receives; sends none | Only when nothing else on the bus acknowledges |
| `--bench-beacon` | **Transmits** a frame on `0x0CBB0001` every 10 ms, so a dash on the bench has traffic to find the bitrate from | **Bench only. Never on a car** |

## The desktop app

`./canpico-app` watches, records and replays a bus in a window. It also makes up frames,
simulates the ECU with faults, floods the bus, runs test scenarios, compares a node's log with a
recording and measures a node end to end. It runs on GNOME, with GTK 4 and libadwaita from the
system's packages, and `make install-app` puts it in the app grid.
- **Every connection starts listen-only,** and the header always shows whether the CANPico is
  listening, acknowledging or transmitting.
- **Transmitting needs bench mode,** armed for each connection.
- **On the ECU's request ID, only read requests are ever sent.**
- **It reads like a bench instrument** (ADR 0004): live data on dark screens, a lamp beside
  each state's word, and under every run button the reason it can't start.
- **An installed app runs from this clone,** so `git pull` updates it: close it and open it again.

Details are in [docs/using-it.md](docs/using-it.md#the-desktop-app).

![The Watch page, from made-up data](docs/images/app-watch.png)

## Replay (bench only)

```bash
./replay --bench car.pcap                          # play a recording into a dash or node on the bench
./replay --bench --id 0x0CBB0001 --loop car.pcap   # just the broadcast, round and round
```

It reads pcap, pcapng, `candump -L` logs and `mbetool can-dump` CSV, and keeps the recorded
timing and order (`--speed`, `--start`, `--seconds`), up to about 1,000 frames a second. It
refuses to run without `--bench`, never waits, stops when nothing acknowledges, and leaves the
CANPico offline, even if it's killed. Details are in [docs/using-it.md](docs/using-it.md).

## A simulated ECU (bench only)

```bash
./simulate --bench                                 # the 420R's broadcast and answers, a made-up drive
./simulate --bench --delay-ms 20 --unanswered 10   # slow answers, and some left unanswered
./simulate --bench --fault "silent at 5 s for 3 s"  # a fault: the broadcast stops for 3 s
```

The board keeps the broadcast's timing itself and answers read requests as the ECU does, with the
variables caterham-can-node polls (its `tools/ecu_sim.py` calls this). It refuses to run without
`--bench`, goes offline at once if another ECU's traffic appears, and leaves the CANPico offline.
`--fault` injects what only the CAN controller can make, each naming what it tests: silence, nothing
acknowledged, the wrong bitrate, unknown IDs, short, empty or full rows, rows out of order, and late,
missing or short answers. Details are in [docs/using-it.md](docs/using-it.md#a-simulated-ecu-bench-only)
and [docs/using-it.md](docs/using-it.md#faults-bench-only).

## A flood (bench only)

```bash
./flood --bench --id 18FF0001 --data 21 --max --seconds 10           # as fast as the bus takes them
./flood --bench --id 18FF0001 --data 21 --ramp 500:3500:500          # a ramp of rates, 5 s each
./flood --bench --random-ids 100-1FF --data 21 --fill random --load 50
```

The board makes the frames itself: one ID, a range in turn or random IDs; leading bytes, then
zeros, a counter or random bytes; at a rate, a bus load, in bursts or as fast as the bus takes
them. The rate reached is measured from the board's own transmit times. Nothing is ever sent on
the ECU's request ID. It refuses to run without `--bench` and leaves the CANPico offline. Details
are in [docs/using-it.md](docs/using-it.md#a-flood-bench-only).

## Test scenarios

```bash
./scenario list                                    # the starter set
./scenario run --bench scenarios/acknowledged.scenario
```

Text files of steps that listen, acknowledge, send made-up frames, simulate the ECU or flood the bus, with checks
on what each counts, and a Markdown and a JSON report of every run. Made-up data only. One that
transmits needs `--bench` (or bench mode in the app). Details are in
[docs/scenarios.md](docs/scenarios.md).

## A node's log against a recording

```bash
./compare node-logs/node-….clog run.pcap
```

It matches a caterham-can-node log frame by frame against a recording of the same run. It says the
frames missing from either side and the timing differences, after aligning the two clocks. It uses
the node's own log reader, from its clone beside this one, and sends nothing. Details are in
[docs/using-it.md](docs/using-it.md#a-nodes-log-against-a-recording).

## End to end over Wi-Fi (bench only)

```bash
./endtoend --bench --seconds 60
```

The simulated ECU counts the engine speed up from 1 on CAN while the laptop receives the node's
Wi-Fi stream, as a display does. It says how long each count took from its CAN frame to the
stream, and which were lost or came back after a newer one. **It transmits rows numbered 1 to 4:**
the CANPico wired to the node on a bench, never to a car. Details are in
[docs/using-it.md](docs/using-it.md#end-to-end-over-wi-fi-bench-only).

`--bitrate` takes 125000, 250000, 500000 (the default) or 1000000.

## Private data

**A recording of your car is private vehicle data.** For example, Easimap's identify reply includes the ECU's ID string.
- `.gitignore` keeps `*.pcap`, `*.pcapng` and `*.log` out of this repository.
- Keep recordings off GitHub altogether.

## Documentation

| Document | What's in it |
|---|---|
| [docs/using-it.md](docs/using-it.md) | Connecting on the bench and the car, termination (JP1), recording, replaying, simulating the ECU with faults and flooding on the bench, checking a capture, troubleshooting |
| [docs/scenarios.md](docs/scenarios.md) | Test scenarios: the format, the starter set, the reports |
| [docs/architecture.md](docs/architecture.md) | How it works: the recorder on the CANPico, the line protocol, the pcap format, timestamps |
| [docs/requirements.md](docs/requirements.md) | The requirements, with IDs |
| [docs/test-plan.md](docs/test-plan.md) | Host tests, bench and car checks |
| [docs/adr/](docs/adr/README.md) | Architecture decision records |

## Status

- **The laptop side** is covered by `make test`, which feeds made-up frames through a fake CANPico, including a timer wrap and lost lines, and reads the pcap back. The code the CANPico runs is tested too, under CPython with a stand-in for the board.
- **The same CANPico** has replayed recorded traffic into the dash and captured the dash's read requests on the bench, using simpler scripts. `./replay` is those scripts made into a tested command; its own hardware check is in the test plan.
- **It has recorded a live bus:** on 2026-11-27, a Caterham 420R's bus at the OBD port, listen-only, with Easimap reading. The other hardware checks are listed in the [test plan](docs/test-plan.md).
- **The desktop app** (#14) has every page planned for it, and its tests drive the real window under a virtual display. Connect, Watch, Record, Replay, Create, Simulate, Flood and Scenarios have run on the bench with a CANPico; End to end hasn't yet. The look of 2.1 (#46) has so far been checked only under a virtual display, not yet in a GNOME session or on the bench. The [test plan](docs/test-plan.md) says what each hardware check covered and what's still to do.
- **Changes** are listed in [CHANGELOG.md](CHANGELOG.md).
