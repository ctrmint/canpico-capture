# Test scenarios (CAP-19)

A scenario is a text file of steps that listen, acknowledge, send made-up frames or simulate the
ECU, with checks on what each step counts. `./scenario` runs them from the command line and the
app's Scenarios page runs them in a window. Every run writes a Markdown report and a JSON report.

**Made-up data only:** no step reads a recording, so a scenario can't carry a car's data.

## The starter set (`scenarios/`)

| File | What it does | Needs |
|---|---|---|
| `quiet-bus.scenario` | Listens for 10 s: no frames, no error events, nothing missed | A CAN node in LISTEN or LISTEN ACK |
| `acknowledged.scenario` | Sends 100 frames a second on a bench ID for 10 s, then listens for 3 s: every frame sent, none skipped or late, TEC 0, and nothing heard afterwards | A CAN node acknowledging (LISTEN ACK) |
| `busy-bus.scenario` | Two bench IDs at once, 400 and 100 frames a second, for 10 s: about a fifth of the bus at 500 kbit/s | A CAN node acknowledging (LISTEN ACK) |
| `node-polling.scenario` | Simulates the 420R for 60 s with a made-up drive: at least 600 read requests answered, none dropped | A CAN node in POLL, and its display showing made-up values |

The bench IDs' byte 0 (`0x21`, `0xA5`) is outside the broadcast's row numbers (1 to 8 and `0xFF`),
so a CAN node can't take them for an ECU's broadcast. `node-polling` sends on the 420R's own
broadcast ID, `0x0CBB0001`, so a node streams its made-up values to the display: run it only when
that's wanted.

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
- **A scenario that transmits** (a `send` or `simulate` step) needs `--bench`, and is refused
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

send for 10 s
  frame 18FF0001 21 00 00 00 00 00 00 00 every 10 ms
  expect sent = all
  expect skipped = 0
listen 3 s
  expect heard = 0
```

- **The heading lines** come first: `Title:` (required), `About:` and `Needs:`, once each. `Needs`
  says what the bench must have, in words; the app shows it before the run.
- **Steps** start at the beginning of a line. **Indented lines** belong to the step above:
  `frame` lines under `send`, and `expect` lines under any step but `wait`.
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
| `wait <time>` | Nothing: the CANPico stays offline | No |

On the ECU's request ID, `0x0CBE1101` (29-bit), a `frame` line can only be a read request, as in
the app's Create (`ecu.RequestRule`); anything else there is refused when the file is read.

### Checks

`expect <count> <op> <number>`, where `<op>` is one of `=`, `!=`, `<`, `<=`, `>` and `>=`. The counts
each step has:

| Step | Counts |
|---|---|
| `listen`, `acknowledge` | `heard` (frames), `heard <ID>` (frames on that ID), `ids`, `errors` (error events), `missed` (frames the board couldn't keep), `ecu` (the ECU's frames), `tec`, `rec` |
| `send` | `planned`, `handed` (to the board), `sent`, `skipped`, `late`, `refused`, `tec`, `rec` |
| `simulate` | `sent`, `skipped`, `answered`, `unanswered`, `dropped`, `gap` (the longest gap in a request, µs), `tec`, `rec` |

`expect sent = all` in a `send` step means every frame planned. TEC and REC are the controller's
at the step's end.

## What a run does

- **Each step is a session of its own:** the board is uploaded the step's program (the recorder,
  the replayer or the simulator, with their own guards), and goes offline at the end of the step.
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
