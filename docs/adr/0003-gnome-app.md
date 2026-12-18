# ADR 0003: A GNOME desktop app over one core, with transmitting armed per connection

- Status: accepted (the owner's decisions on #14, 2026-12-16)
- Date: 2026-12-17

## Context

- **Bench work is scattered:**
  - `./capture` and `./replay` here;
  - the CAN node's `tools/ecu_sim.py` and `tools/gear_sim.py`, which drive this repository's
    CANPico code;
  - flood scripts written by hand for each run;
  - recordings compared with the node's downloaded log by hand.

  Every test is a terminal session, and its results are copied into test plans by hand.
- **The program it serves:**
  - the CAN node (`ctrmint/caterham-can-node`);
  - the display and the web page that read the node's stream;
  - the current product's CAN receiver (only its board, never its repository);
  - Derek, which opens the recordings.
- **Those runs found #9, #10 and #11:** frames lost without a word, replay crashing at about
  360 frames a second, and the CANPico left resending after a stop.
- **What the board can do over USB (#9, #10):**
  - Lines handed over one by one cap replay at about 1,000 frames a second.
  - Batched bytes carry about 3,000 records a second to the laptop.
  - So anything faster, such as a flood near the bus's limit (about 3,300–3,800 frames a
    second at 500 kbit/s), has to be generated on the board.
- **The risk:** the CANPico can drive a bus. On a car, only the node sends, only read requests,
  nothing ever writes to the ECU, and car tests follow the logger project's ADR 0009. Nothing
  tells a bench from a car electrically (ADR 0002).
- **The toolkits considered:**
  - GTK 4 and libadwaita through PyGObject;
  - Qt through PySide6;
  - a local web page, as Derek is.

## Decision

1. **A desktop app for GNOME on Fedora,** built with **GTK 4 and libadwaita through
   PyGObject.**
   - It's native on GNOME, and every part comes from Fedora's own packages: `gtk4`,
     `libadwaita` and `python3-gobject`. Fedora 44 has GTK 4.22, libadwaita 1.9 and
     PyGObject 3.56.
   - Python, like the rest of the repository. The venv is made with
     `--system-site-packages` so it can see them.
2. **One core, two front ends.**
   - The board session, the recorder, the replayer, the generators, the simulator and the
     scenario runner move into a library with an event interface.
   - `./capture`, `./replay` and the app all use it. The command line behaves exactly as it
     does now, and never needs GTK.
   - Every transmitting feature can also run headless from the command line.
   - Board I/O never runs on the UI thread.
3. **One board per window.** The core keeps one session per port, so a second board can be
   added later.
4. **On the board:**
   - The code is still uploaded through the raw REPL, and nothing is written to flash.
   - For floods and the simulator's timing, the board generates frames itself from a short
     description.
   - The laptop sends value updates and reads batched lines, as the recorder now does (#9).
5. **Transmitting is deliberate:**
   - **Listen-only at every connection.** The header always shows the board's state
     (*Listen only*, *Acknowledging* or *Transmitting*), with TEC, REC and the controller's
     state.
   - **Bench mode is armed per connection:** one switch, then a confirmation that names what
     will transmit. Unplugging, reconnecting or restarting the app disarms it; it's never
     remembered. Until it's armed, the transmitting features are greyed out, not hidden.
   - **A car guard:** before transmitting, the app listens for 2 s. It refuses to start if
     the ECU's traffic is on the bus (the broadcast `0x0CBB0001`, the replies on
     `0x0CBE0111`, or the 620R's `0x32E`), and stops at once if it appears during a run.
   - **No ECU writes:** on the ECU's request ID `0x0CBE1101`, only Easimap's read-request form
     (`01 00 00 00 00 <page> <addresses…>` and its ISO-TP continuations) can be sent. Anything
     else is refused, with no override.
   - **Stop,** always visible and on a keyboard shortcut, drops what's pending, puts the
     controller offline, and waits for `OFFLINE`. If the board doesn't answer, it interrupts
     it, as the recorder does.
   - **Always offline afterwards:** after Stop, closing the window, a crash, a write
     timeout, nothing acknowledging, or the USB cable being pulled (CAP-05, CAP-09).
   - **On a car, only Watch and Record:** listen-only, or acknowledging only where the
     procedure calls for it. That is ADR 0009's first stage, unchanged.
6. **The ECU simulator moves here** from the node's `tools/ecu_sim.py`, so there is one copy
   and the app stands alone.
   - The node's script becomes a thin call into it, in a node PR.
   - A test here keeps it to the node's poll table when the node repository is beside this
     one.
7. **Faults: only what the CAN controller can make.** Examples are silence, the wrong
   bitrate, malformed rows, and late or missing poll replies. Error-frame injection (Canis
   Labs' CANHack) is left for a later research issue.
8. **On the desktop:** `make install-app` puts a `.desktop` file and an icon in
   `~/.local/share`, and the app runs from the clone. Flatpak isn't planned; serial access
   would need a device permission there.
9. **The program's UI rules apply:**
   - a static layout: fixed slots, greyed out rather than hidden;
   - sparse text: titles and short status words, with the detail in the docs;
   - GNOME's light and dark styles (amended by ADR 0004: live data on dark screens in both);
   - keyboard shortcuts.
10. **Built in phases,** each its own issue and PR (#14), and released as canpico-capture 2.0.

## Consequences

- **The app needs the system's GTK.** It can't be installed with pip alone: another
  distribution needs its own `gtk4`, `libadwaita` and PyGObject packages. The core and the
  command line don't, so they keep working anywhere Python and pyserial do.
- **CI** has to install GTK and libadwaita, and run the app's tests under a virtual display.
  That is settled when the first page arrives (phase 3).
- **The car guard is only a heuristic.** A sleeping ECU is silent, and the app's own boards'
  frames don't count. Arming stays the real safeguard, and the docs say so.
- **The node depends on this repository for its simulator.** It already uses this
  repository's CANPico code.
- **Floods aren't held to the USB link's rate,** but the board's code grows. It is tested under
  CPython with stand-ins for the board (`tests/test_capture_board.py`,
  `tests/test_replay_board.py`), and every rate reached is measured, not assumed.
- **CANHack stays out for now.** On 2026-12-17, running it on the CANPico's second core as a
  frame source hung the board's USB until it was replugged (#9's bench work). The research
  issue starts from that.
- **Not in scope:** transmitting on a car in any form; writing to an ECU; changing
  `Caterham-CAN-Logger-Display`; committing recordings, Easimap files or the ECU's ID string;
  CAN FD.
