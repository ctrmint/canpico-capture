# Using it

## Setting up

```bash
make venv          # a local Python (.venv) with pyserial; once per laptop
./capture --help
```

The CANPico needs Canis Labs' MicroPython build, as supplied. The script finds the
board on USB by itself (`/dev/serial/by-id/*MicroPython*-if00`). If you have more than
one, give `--port`.

## Connecting

**Three wires:** the CANPico's CAN-H, CAN-L and GND.

| Where | CAN-H | CAN-L | Ground |
|---|---|---|---|
| A car's OBD-II port | pin 6 | pin 14 | pin 5 (or 4) |
| The dash's board | CAN-H | CAN-L | a header GND pin |

**In the car,** share the bus through an OBD-II splitter, or in parallel with another device's lead at a join.

### Termination (JP1)

A CAN bus needs **exactly two** 120 ohm terminators, one at each end.
- **The CANPico's own terminator is jumper JP1.** With JP1 fitted, its CAN-H to CAN-L reads about 120 ohms; with it removed, open.
- **In a car,** measure the bus first: across OBD pins 6 and 14, with the ignition off.
  - **About 60 ohms:** the bus already has both terminators. **Remove JP1.**
  - **About 120 ohms:** it has one. Fit JP1 **or** another device's terminator, not both.
- **On the bench:** one terminator is enough for a short bus.

## Recording

```bash
./capture -o stage1.pcap --log                 # until Ctrl-C
./capture -o idle.pcap --seconds 60            # a fixed length
./capture --mode ack                           # when nothing else acknowledges
./capture --bench-beacon                       # BENCH ONLY: transmits
```

**In listen-only mode** (the default) the CANPico can't acknowledge frames, so something else on the bus must:
- in a car: Easimap's interface, or the dash once it acknowledges;
- if nothing does, the sender resends one frame over and over, and the recording shows that.

### With the Caterham dash

This follows the logger project's ADR 0009: staged, parked tests.
- **Stage 1** (the dash listen-only), with Easimap reading: the recording shows the ECU's broadcast and Easimap's traffic, and **no frames from the dash**.
- **From stage 3,** the recording shows each read request the dash sends, on `0x0CBE1101`. It's an independent record of what reached the bus.
- **Never use `--bench-beacon` on the car.**

## Checking a capture

```bash
python3 <caterham-420r-ecu skill>/scripts/mbetool.py can-summary capture.pcap
python3 <caterham-420r-ecu skill>/scripts/mbetool.py easimap-trace --ec2 <definition> capture.pcap
```

- **`can-summary`:** IDs, 11 or 29-bit, frame rates, the broadcast's rows, and Easimap traffic.
- **Wireshark:** opens the pcap directly.
- **The `.log`:** works with `can-utils` (`canplayer`) and with `mbetool`.

## Troubleshooting

| You see | Likely cause |
|---|---|
| "No CANPico found" | Not plugged in, or more than one board connected: give `--port` |
| "The CANPico didn't start the recorder" | The board is busy or stuck. Unplug and replug its USB, then try again |
| 0 frames | No traffic reaches it: check the wiring and the ignition. Remember that in listen-only mode something else must acknowledge |
| One ID repeated thousands of times a second | Nothing acknowledges the sender, so it keeps resending. Add something that acknowledges, or use `--mode ack` |
| Many error events | A bitrate mismatch (try `--bitrate`), swapped CAN-H and CAN-L, or wrong termination |

## Private data

A recording of a car is private. Keep it out of this repository and off GitHub:
`.gitignore` already excludes `*.pcap`, `*.pcapng` and `*.log`.
