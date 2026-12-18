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
| `CAP-11` | A desktop app for GNOME on Fedora (GTK 4 and libadwaita through PyGObject), one board per window, over the same core as the command line. The command line keeps its behaviour and never needs GTK. Every transmitting feature can also run headless from the command line. It follows GNOME's light and dark styles, and `make install-app` puts it in the user's app grid with its icon, still run from the clone. | #14, #20, #22, #40 | ADR 0003 |
| `CAP-12` | Transmitting in the app is deliberate: listen-only at every connection, with the board's state always shown; bench mode armed per connection, with a confirmation naming what will transmit, never remembered, and the transmitting features greyed out until then; a car guard that refuses to start, or stops, when the ECU's traffic is seen; on `0x0CBE1101`, only Easimap's read-request form, with no override; Stop always visible; always offline afterwards, including when the window closes or USB is pulled. On a car, only Watch and Record. | #14, #22, #24 | ADR 0003 |
| `CAP-13` | Watch a bus live: frames per ID with rate and jitter, decoded values and polls, bus load, error events by kind, TEC, REC and overflows. The ECU's ID string is masked. | #14, #22 | ADR 0003 |
| `CAP-14` | Create frames and sequences, set values in engineering units, and write made-up recordings. | #14, #24 | ADR 0003 |
| `CAP-15` | Simulate the ECU: the broadcast, and answers to read requests with a settable delay and share left unanswered, with the 420R profile as measured and the 620R's labelled inferred. One copy, here; a test keeps it to the node's poll table. | #14, #26 | ADR 0003 |
| `CAP-16` | Replay in the app, with CAP-08 and CAP-09's behaviour, and nothing acknowledging detected within 2 s. | #14, #24 | ADR 0003 |
| `CAP-17` | Flood and stress, generated on the board, up to the bus's limit, with the rate reached measured and shown. | #14, #30 | ADR 0003 |
| `CAP-18` | Inject faults on the bench, only those the CAN controller can make: silence, the wrong bitrate, malformed rows, late or missing poll replies. Error frames are left for a later research issue. | #14, #32 | ADR 0003 |
| `CAP-19` | Test scenarios in text files, with made-up data only, run from the app or the command line, each run with a Markdown and a JSON report. | #14, #28 | ADR 0003 |
| `CAP-20` | Program checks: the device's transmit boundary per mode, the node's log against the recording, and delay and loss end to end through the node's stream. | #14, #34, #36, #38 | ADR 0003 |
| `CAP-21` | Connect in the app: the CANPicos found by their `/dev/serial/by-id` paths, the board's firmware, the bitrate and the mode, listen-only at every connection; when access to the port is refused, why and what to do; and a wiring card: the OBD pins as seen from the plug's pins, the CANPico's terminator (JP1), and the 60 Ω check. | #14, #22 | ADR 0003 |
| `CAP-22` | Record in the app, with CAP-01, CAP-06, CAP-07 and CAP-10's behaviour: recordings in a folder outside the clone; markers with a note, in the log and in a file beside the recording; a trigger on an ID or on a decoded value crossing a level, keeping the seconds before it; splitting by size or by time; afterwards, the count per ID, the privacy reminder, and *Open in Wireshark* when it's installed. | #14, #22 | ADR 0003 |
| `TEST-01` | Test the laptop side end to end without hardware, with made-up frames only, never a recording of a real car. Confirm on hardware as in the test plan. | #1 |  |
