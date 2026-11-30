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
REPL, which sets the controller to normal mode and reads one line per frame from USB:

| Line | Direction | Meaning |
|---|---|---|
| `READY` | CANPico to laptop | The replayer is running |
| `T <id hex> <ext 0/1> <data hex>` | Laptop to CANPico | Send this frame now, if there's room in the transmit queue; otherwise count it as skipped |
| `END` | Laptop to CANPico | Stop |
| `S <sent> <skipped> <controller status>` | CANPico to laptop | Once a second while frames arrive, and at the end |
| `OFFLINE` | CANPico to laptop | The controller is offline (its `finally` block, also after Ctrl-C) |

- **Timing is kept on the laptop.** Each line is written when its frame's time comes,
  relative to the first frame and scaled by `--speed`, in small batches.
- **The CANPico never waits:** `send_frame` is called only when `get_send_space()` is above
  0. A send that waited on a full queue was what hung the first version of the rig.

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
- **Not yet measured:** recording at the car's rate. Sending at that rate worked in the bench replays.
