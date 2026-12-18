# Architecture

```text
CAN bus ── CANPico (CAN controller + transceiver, RP2040) ──USB── laptop: ./capture (canpico) ── capture.pcap
                │                                                         └─ capture.log (optional)
                └─ Canis Labs MicroPython, running the recorder uploaded by the script
```

## The code

`./capture`, `./replay` and, from phase 3 of #14, the desktop app are front ends over one core:
the `canpico` package (#20, ADR 0003). The command line's front ends, `canpico_capture.py` and
`canpico_replay.py`, hold only the options, the printing and the exit status.

| Module | What it holds |
|---|---|
| `canpico/board.py` | One program on one CANPico: finding the port, the upload through the raw REPL, `READY`, writing without waiting, and the stop (`END`, then Ctrl-C, then back to the REPL) |
| `canpico/stopping.py` | The stop request, and Ctrl-C, SIGTERM and SIGHUP for the command line |
| `canpico/files.py` | Frames, and the pcap, pcapng, candump and CSV files |
| `canpico/recorder.py` | The recorder: its program for the board, the records into the pcap and the log, and `record()` |
| `canpico/replayer.py` | The replayer: its program for the board, the timing, and `replay()` |

- **Sessions report through events.** `record()` and `replay()` give them to a callback, in
  the session's own thread: the recorder's `Started` and `Progress`, the replayer's
  `Progress`, once a second. They return a result with the counts and why they stopped. The
  core never prints, exits or needs GTK.
- **Board I/O runs in the thread that calls the session.** The app will run sessions off its
  UI thread and pass their events to it.
- **Stopping is one request** (`Stop`), checked at every pass of a session's loop. A signal
  handler or another thread sets it, and a session always stops the same way: `END`, the lines
  still on their way, the last status and `OFFLINE`, then Ctrl-C if that doesn't come within
  3 s.
- **One session per port** in a program. A `/dev/serial/by-id` link and the port it points to
  count as one.
- **Errors:** `BoardError`, with a message for people, when the CANPico can't be found, opened
  or started. A program that didn't start is stopped, and its port freed. A recording whose
  file can't be written stops the CANPico before saying so.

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
| `OFFLINE end` or `OFFLINE quiet` | CANPico to laptop | The controller is offline (its `finally` block, also after Ctrl-C or an error) |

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
- **Speed:** about 1,000 frames a second at most (bench, 2026-12-16). The board's USB reading
  is the limit: about 60 KB/s, and a line costs about 0.7 ms plus 16 µs a character. The
  first version, one frame per line split with `str.split()` (1.2 ms on the board), managed
  about 370.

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
