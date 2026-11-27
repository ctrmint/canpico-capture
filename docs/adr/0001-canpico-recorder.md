# ADR 0001: Record with a CANPico through an uploaded MicroPython recorder, to pcap

- Status: accepted (owner request, #1, 2026-11-27)
- Date: 2026-11-27

## Context

- **No adapter.** The Caterham CAN Logger Display project needs an independent view of the car's CAN bus, and of what the dash sends on it. There's no commercial USB-CAN adapter: that's why the logger project's ADR 0009 accepted "no independent capture" as a risk.
- **What there is:** a Canis Labs **CANPico**, an RP2040 board with a CAN controller and transceiver, running Canis Labs' MicroPython build with a CAN library. On the bench it has already replayed recorded 420R traffic into the dash, and captured the dash's read requests.
- **What's needed:** recordings in a format the existing tools read: Wireshark, and `mbetool` from the Caterham ECU skills. That's what the third-party 420R reference captures use: pcap, SocketCAN.

## Decision

1. **The CANPico is the recorder,** with Canis Labs' MicroPython as supplied. No custom firmware.
2. **The recorder is uploaded through the raw REPL at every start.** Nothing is written to the board's flash, so it stays usable for anything else.
3. **One text line per frame over USB,** timestamped by the controller's microsecond clock. It's simple to debug, and fast enough for the car's roughly 400 frames a second.
4. **The output is classic pcap, `LINKTYPE_CAN_SOCKETCAN`** (link type 227, big-endian ID word), like Linux SocketCAN captures. Optionally there's also a `candump -L` log.
5. **Listen-only by default.**
   - Acknowledge-only is an option.
   - Transmitting is possible only with `--bench-beacon`, which warns every time and is for the bench only.
   - On a car, the recorder follows the logger project's rules (ADR 0009): it never drives the bus.
6. **Recordings are private** vehicle data. They're excluded by `.gitignore`, and every recording ends with a reminder.
7. **Tested without hardware** through a fake CANPico, with made-up frames only. The third-party captures can't be committed.

## Consequences

- **Any laptop with Python 3.9+ and pyserial can record.** `make venv` sets that up.
- **The recorder's code travels inside the script.** A change to it is a change to `canpico_capture.py`, covered by the host tests through the fake board.
- **Limits:** classical CAN only, and Canis Labs' fixed bitrate profiles. The rate ceiling of the text protocol isn't measured yet; the test plan's "car's rate" check covers it.
- **Listen-only needs another node to acknowledge.** On a bus where nothing else does, the sender resends one frame endlessly. The troubleshooting table explains this, and `--mode ack` fixes it.
