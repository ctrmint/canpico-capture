# Requirements

The tool's requirement IDs, in one place. Issues quote them; this file is the
authoritative wording. When a requirement changes, change it here first, with the ADR
that changes it, then the issues that quote it.

| ID | Requirement | Issues | Change |
|---|---|---|---|
| `CAP-01` | Record every classical CAN frame the CANPico receives (11 and 29-bit, data and remote) to a pcap file, link type `LINKTYPE_CAN_SOCKETCAN`, that Wireshark and `mbetool` read. | #1 |  |
| `CAP-02` | Listen-only by default: the CANPico never drives the bus unless asked. Transmitting needs an explicit bench-only option that warns every time. | #1 |  |
| `CAP-03` | Time frames with the controller's microsecond clock, unwrapped across its 32-bit wrap, and anchored to the laptop's clock. | #1 |  |
| `CAP-04` | Show progress while recording (frames a second, error events, the busiest IDs), and a count per ID at the end. Count the controller's error events. | #1, #9 |  |
| `CAP-05` | Always leave the CANPico offline when recording stops: after `--seconds`, on Ctrl-C, SIGTERM or SIGHUP (also when started in the background), on an error, and within 2 s by itself if the laptop side stops. Never write to the board's flash. | #1, #16 |  |
| `CAP-06` | Treat recordings as private vehicle data: never commit them (`.gitignore`), and say so at the end of every recording. | #1 |  |
| `CAP-07` | Optionally write a `candump -L` style text log of the same frames. | #1 |  |
| `CAP-08` | Replay a recording (pcap, pcapng, `candump -L`, or `mbetool can-dump` CSV) through the CANPico at its recorded timing, with a speed factor, a time window, ID filters and looping. Classical data frames only. | #7 | ADR 0002 |
| `CAP-09` | Replay transmits, so it runs only with `--bench` and warns every time. It never waits: a frame the transmit queue has no room for is skipped, and one the CANPico can't take over USB in time is dropped as late, both counted. It keeps the recorded order, reports what was sent (acknowledged on the bus), skipped and late, and stops with the reason when nothing acknowledges. It always leaves the CANPico offline: at the end, on Ctrl-C, SIGTERM or SIGHUP, on an error, and within 2 s by itself if the laptop side stops. | #7, #10, #11 | ADR 0002 |
| `CAP-10` | Count the frames the recorder couldn't keep: those lost when the CANPico's receive queue was full, and those lost on the way to the laptop. Show the count live with the error events and report it at the end, and mark each place frames may be missing in the recording: an RX-overflow error frame in the pcap, a comment in the log. A recording with losses must say so. | #9 |  |
| `TEST-01` | Test the laptop side end to end without hardware, with made-up frames only, never a recording of a real car. Confirm on hardware as in the test plan. | #1 |  |
