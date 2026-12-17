# Architecture

```text
CAN bus ── CANPico (CAN controller + transceiver, RP2040) ──USB── laptop: canpico_capture.py ── capture.pcap
                │                                                         └─ capture.log (optional)
                └─ Canis Labs MicroPython, running the recorder uploaded by the script
```

## Two halves

**On the CANPico: the recorder.** It is a short MicroPython program, `PICO_CODE` in
`canpico_capture.py`.
- **How it gets there:** the script uploads it through the **raw REPL** every time it starts. Nothing is written to the board's flash, so the board is unchanged afterwards.
- **What it uses:** Canis Labs' built-in CAN library (`rp2.CAN`, `CANFrame`, `CANID`, `CANError`).
- **Its loop:**
  - receive whatever has arrived (frames, and error events);
  - print one line per item;
  - in bench-beacon mode, send its beacon frame every 10 ms;
  - once a second, print a status line.
- **On Ctrl-C,** its `finally` block switches the controller **offline**. The script also sends `CAN(mode=CAN.OFFLINE)` afterwards, to make sure.

**On the laptop: `canpico_capture.py`.** It reads the lines, writes the pcap and the optional log, and shows progress.

## The line protocol (CANPico to laptop)

| Line | Meaning |
|---|---|
| `READY <hz>` | The recorder is running. `<hz>` is the timestamp clock: 1,000,000 (microseconds) |
| `F <ts> <id hex> <ext 0/1> <rtr 0/1> <data hex>` | One frame. `<ts>` is the controller's timestamp |
| `E <ts> <7 flags>` | An error event. The flags, in order: ack, bit0, bit1, CRC, form, stuff, bus-off |
| `S <frames> <controller status>` | Once a second: the frames so far, and the controller's mode, TEC, REC and state |
| `OFFLINE` | The recorder has stopped, and the controller is offline |

Text lines are easy to read and debug, and fast enough for the car's traffic:
about 400 frames a second, roughly 12 KB/s over USB.

## Replay (`canpico_replay.py`, bench only)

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

## The candump log (`--log`)

One line per frame, in `candump -L` style:
`(1795796520.397628) can0 0CBB0001#FF00000000000000`.
- A 29-bit ID is written with 8 hex digits, an 11-bit one with 3.
- A remote frame is written as `#R`.

## Limits

- **Classical CAN only.** The CANPico library can do CAN FD, but the car doesn't use it.
- **One bitrate profile per rate:** Canis Labs' `BITRATE_*_75` (a 75% sample point).
- **Not yet measured:** recording at the car's rate. Replay sends up to about 1,000 frames a second.
