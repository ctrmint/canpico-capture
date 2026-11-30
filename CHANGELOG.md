# Changelog

## Unreleased

- **`./replay` (bench only):** plays a recording back through the CANPico at its recorded
  timing, into a dash or a CAN node on the bench (#7, CAP-08, CAP-09, ADR 0002).
  - Reads pcap, pcapng, `candump -L` logs and `mbetool can-dump` CSV.
  - `--speed`, `--start`, `--seconds`, `--id` and `--loop`.
  - Refuses to run without `--bench`, warns every time, skips rather than waits on a full
    transmit queue, and always leaves the CANPico offline.
  - It's the 2026-11-27 replay rig made into a tested command.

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
