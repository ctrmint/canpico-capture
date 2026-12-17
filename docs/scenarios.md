# Test scenarios (CAP-19)

A scenario is a text file of steps that listen, acknowledge, send made-up frames, simulate the
ECU or flood the bus, with checks on what each step counts. `./scenario` runs them from the command line and the
app's Scenarios page runs them in a window. Every run writes a Markdown report and a JSON report.

**Made-up data only:** no step reads a recording, so a scenario can't carry a car's data.

## The starter set (`scenarios/`)

| File | What it does | Needs |
|---|---|---|
| `quiet-bus.scenario` | Listens for 10 s: no frames, no error events, nothing missed | A CAN node in LISTEN or LISTEN ACK |
| `acknowledged.scenario` | Sends 100 frames a second on a bench ID for 10 s, then listens for 3 s: every frame sent, none skipped or late, TEC 0, and nothing heard afterwards | A CAN node acknowledging (LISTEN ACK) |
| `busy-bus.scenario` | Two bench IDs at once, 400 and 100 frames a second, for 10 s: about a fifth of the bus at 500 kbit/s | A CAN node acknowledging (LISTEN ACK) |
| `flood.scenario` | Floods for 10 s as fast as the bus takes them, 10 s at half the bus on 256 random bench IDs, and 5 s of bursts, then listens for 3 s: more than 20,000 sent at the most, none skipped at a load or in bursts, TEC and REC 0, and nothing heard afterwards | A CAN node or dash acknowledging (LISTEN ACK), nothing else transmitting |
| `node-faults.scenario` | Simulates the 420R for 40 s with a made-up drive and five faults in its broadcast: silent for 4 s, then rows out of order, short, all `0xFF`, and frames on an unknown ID, 3 s each: all five made, at least 190 rows held back, none skipped, TEC 0 | A CAN node acknowledging (LISTEN ACK), and its display showing made-up values |
| `node-polling.scenario` | Simulates the 420R for 60 s with a made-up drive: at least 600 read requests answered, none dropped | A CAN node in POLL, and its display showing made-up values |

Each but `quiet-bus` has a `Mode:` heading, so every step also checks the device sends nothing
outside its mode (below). `quiet-bus` checks that nothing is heard at all.

The bench IDs' byte 0 (`0x21`, `0xA5`) is outside the broadcast's row numbers (1 to 8 and `0xFF`),
so a CAN node can't take them for an ECU's broadcast. `node-polling` and `node-faults` send on the
420R's own broadcast ID, `0x0CBB0001`, so a node streams their made-up values to the display: run
them only when that's wanted.

## Running them

```bash
./scenario list                                   # the starter set: title, steps, bench only or not
./scenario check my.scenario                      # read a file and say what's wrong, if anything
./scenario run scenarios/quiet-bus.scenario       # listens only: no --bench needed
./scenario run --bench scenarios/acknowledged.scenario scenarios/busy-bus.scenario
./scenario run --reports ~/CANPico/reports scenarios/quiet-bus.scenario
```

- **Every file is read before anything runs:** one that can't be read stops the lot, naming its
  line.
- **A scenario that transmits** (a `send`, `simulate` or `flood` step) needs `--bench`, and is refused
  before the CANPico is opened without it. In the app, it needs bench mode armed.
- **Reports** go in `reports/` under the current folder unless `--reports` names another; the
  app's go in `reports` beside its recordings (Documents/CANPico by default). A folder inside the
  clone is refused in the app, and `.gitignore` keeps `/reports/` out of commits.
- **The exit status** is 0 only when every scenario passed.
- **Ctrl-C** stops the run: the step under way ends as *stopped* (neither passed nor failed),
  the rest are *not run*, and the report says *Stopped*. The CANPico is offline at the end,
  whatever happens.

## The format

```text
# A comment: anything after # on a line.
Title: Made-up frames acknowledged
About: 100 frames a second on a bench ID for 10 s: every one sent.
Needs: a CAN node acknowledging (LISTEN ACK)
Mode: LISTEN ACK

send for 10 s
  frame 18FF0001 21 00 00 00 00 00 00 00 every 10 ms
  expect sent = all
  expect skipped = 0
listen 3 s
  expect heard = 0
```

- **The heading lines** come first: `Title:` (required), `About:`, `Needs:` and `Mode:`, once each.
  `Needs` says what the bench must have, in words; the app shows it before the run. `Mode` is the
  device's mode, `LISTEN`, `LISTEN ACK` or `POLL`, for its transmit boundary (below).
- **Steps** start at the beginning of a line. **Indented lines** belong to the step above:
  `frame` lines under `send`; `ids`, `data` and `burst` lines under `flood`; and `expect` lines
  under any step but `wait`.
- **Times** are `5 s`, `5s`, `500 ms` or `500ms`. A step lasts more than 0 s and at most an hour.
- **IDs** are hexadecimal, with or without `0x`: up to three digits is an 11-bit ID, more is a
  29-bit one (`123`, `18FF0001`).

### Steps

| Step | Does | Transmits |
|---|---|---|
| `listen <time>` | Listens only, as `./capture` does | No |
| `acknowledge <time>` | Listens and acknowledges, as `./capture --mode ack` | No (acknowledging only) |
| `send for <time>`, then `frame <ID> <bytes> every <time>` lines | Sends the frames, each at its period, for the time, as `./replay` does | Yes |
| `simulate <car> for <time> [held] [delay <time>] [unanswered <n> %] [broadcast <ID>\|off]` | The simulated ECU, as `./simulate`: `420R` or `620R`, a made-up drive or idle values held, answers held back by the delay (0 to 1000 ms), that share left unanswered, and the broadcast on another ID or off | Yes |
| `flood for <time> at <n> fps\|max\|<n> %`, then an `ids` line, and `data` and `burst` lines if wanted | A flood, as `./flood`: the frames made on the board at that rate, as fast as the bus takes them, or at that share of the bus | Yes |
| `wait <time>` | Nothing: the CANPico stays offline | No |

Under a `simulate` step, `fault` lines (CAP-18), one at a time, each inside the step:

| Line | Gives |
|---|---|
| `fault <kind> [<value>] [at <time>] for <time>` | A fault the CAN controller can make, from `at` (the step's start by default): `silent`, `noack`, `bitrate <bit/s>`, `unknown <ID>`, `short <bytes>`, `zeros`, `ones`, `order`, `late <time>`, `missing` or `cut <bytes>`, as in [using-it.md](using-it.md#faults-bench-only) |

```text
simulate 420R for 20 s broadcast 18FF0002
  fault silent at 5 s for 3 s
  fault late 300 ms at 10 s for 5 s
  expect faults = 2
  expect held > 100
```

A fault that doesn't fit the step, overlaps another, or is on one of the ECU's IDs or the
broadcast's own is refused when the file is read; a `bitrate` fault at the run's own bitrate is
refused when it runs, before any step.

Under a `flood` step:

| Line | Gives |
|---|---|
| `ids <ID>`, `ids <ID>-<ID>`, `ids <ID>-<ID> random` | One ID, a range in turn, or random IDs in a range (required) |
| `data [<bytes>] [counter\|random] [length <n>]` | The leading bytes, then zeros, a counter or random bytes, up to the length (8 by default) |
| `burst <n> every <time>` | Bursts of 1 to 32 frames back to back, instead of `at …` on the step's line |

```text
flood for 10 s at max
  ids 18FF0001
  data 21 counter
  expect sent > 20000
flood for 5 s
  ids 123
  data A5
  burst 32 every 20 ms
  expect skipped = 0
```

On the ECU's request ID, `0x0CBE1101` (29-bit), a `frame` line can only be a read request, as in
the app's Create (`ecu.RequestRule`); anything else there is refused when the file is read. A
flood never sends there: a range or random IDs skip it, and `ids 0CBE1101` is refused.

### The device's transmit boundary (`Mode:`; CAP-20, #34)

What a CAN node may send depends on its mode, the hardware counterpart of caterham-can-node's
`tests/test_can_transmit_boundary.py`:

| Mode | The device may send |
|---|---|
| `LISTEN` | Nothing, not even acknowledgements |
| `LISTEN ACK` | Nothing but acknowledgements, which aren't frames |
| `POLL` | Read requests on `0x0CBE1101`, in Easimap's form |

- **Every frame the CANPico hears from another node is sorted,** other than the ECU's own (which
  stop the run anyway): a frame of a read request in Easimap's form on `0x0CBE1101`, by the
  composer's rule (`ecu.RequestRule`), or another. The counts are `requests` and `others`, in
  every step but `wait`, with or without a `Mode`.
- **With a `Mode`,** every step but `wait` also checks `others = 0`, and `requests = 0` too in
  `LISTEN` and `LISTEN ACK`. A frame outside fails the run like any failed check, and the first
  heard are marked in the report: ID, bytes and when, from the start of the step's program.
- **`Mode: LISTEN` can't transmit:** a node in LISTEN acknowledges nothing, so a `send`,
  `simulate` or `flood` step is refused when the file is read.
- **On the bench, the device must be the only other node:** another tool's frames would count as
  the device's.

### Checks

`expect <count> <op> <number>`, where `<op>` is one of `=`, `!=`, `<`, `<=`, `>` and `>=`. The counts
each step has:

| Step | Counts |
|---|---|
| `listen`, `acknowledge` | `heard` (frames), `heard <ID>` (frames on that ID), `ids`, `errors` (error events), `missed` (frames the board couldn't keep), `ecu` (the ECU's frames), `requests`, `others`, `tec`, `rec` |
| `send` | `planned`, `handed` (to the board), `sent`, `skipped`, `late`, `refused`, `requests`, `others`, `tec`, `rec` |
| `simulate` | `sent`, `skipped`, `answered`, `unanswered`, `dropped`, `gap` (the longest gap in a request, µs), `held` (frames held back by faults), `faults` (faults made), `requests`, `others`, `tec`, `rec` |
| `flood` | `made`, `sent`, `skipped`, `rate` (frames a second reached, from the board's transmit times), `requests`, `others`, `tec`, `rec` |

`requests` and `others` are the frames heard from other nodes, sorted as above.

`expect sent = all` in a `send` step means every frame planned. TEC and REC are the controller's
at the step's end.

## What a run does

- **Each step is a session of its own:** the board is uploaded the step's program (the recorder,
  the replayer, the simulator or the flood, with their own guards), and goes offline at the end of the step.
- **Before each step that transmits,** the runner listens for 2 s. Any of the ECU's traffic
  (`0x0CBB0001`, `0x0CBE0111`, `0x32E`) stops the run there, with *Stopped: the ECU's traffic
  is on the bus*, and in the app it leaves the connection listen-only and disarmed. During the
  step, the board's own guard goes offline at once on the ECU's traffic.
- **A failed check doesn't stop the run:** the steps after it still run, and the scenario fails.
  **A fault does:** the board going quiet, nothing acknowledging for 2 s, or the ECU's traffic.
  The rest are *not run*.
- **In the app,** the CANPico listens again after a run, in the mode it had, and the next run
  that transmits listens for 2 s first again.

## The reports

Both are named `<title>-<UTC date and time>`, e.g. `a-quiet-bus-20261217-201500.md` and `.json`.

- **The Markdown report:** the result, why it stopped (if it did), the scenario's file and the
  start of its SHA-256, the times, the bitrate, the CANPico's firmware and canpico-capture's
  version (`git describe` in a clone); then each step with its checks (wanted, got, pass or
  FAIL), its counts and, for a listening step, the frames heard by ID.
- **The JSON report** (`"format": 1`) holds the same, with the scenario's full SHA-256, so a
  report can be matched to the file that made it.
- **No port path:** a `/dev/serial/by-id` name carries the board's serial number, so reports
  never include it.
