"""The core of canpico-capture: the CANPico board session, the recorder and the replayer (#20).

`./capture`, `./replay`, `./simulate`, `./flood`, `./scenario`, `./compare`, `./endtoend` and the
desktop app (#14, ADR 0003) are front ends over it. Nothing here
prints, exits or needs GTK:
- a session runs in whichever thread calls it (the app's never runs on its UI thread);
- it reports through events, given to an on_event callback in that thread;
- it stops when asked through a canpico.stopping.Stop, from a signal or another thread;
- it raises canpico.board.BoardError, with a message for people, when the CANPico can't be
  found, opened or started.

board      one program on one CANPico: upload, lines both ways, always offline at the end
stopping   the stop request, and Ctrl-C, SIGTERM and SIGHUP for the command line
files      CAN frames, and the pcap, pcapng, candump and CSV files they're kept in
recorder   listening and recording to pcap and a candump log, counting what was lost
replayer   replaying a recording at its timing (BENCH ONLY: it transmits)
ecu        the ECUs' IDs, broadcast rows, ISO-TP and polls, and the identify reply's masking
monitor    what's on the bus, for Watch and the car guard
recording  the app's recording: split, triggered, with markers
safety     arming per connection and the car guard
connection one board as the app uses it: sessions in a worker thread, Stop, always offline
create     made-up frames and a car's broadcast, written as a recording or sent
simulator  the simulated ECU (BENCH ONLY: it transmits)
faults     faults the controller can make, injected into the simulated ECU (BENCH ONLY)
boundary   the device's transmit boundary: what it may send in each mode, and what was heard from it
flood      frames made on the board at a rate, in bursts or as fast as the bus takes them (BENCH ONLY)
scenario   test scenarios: steps, checks and reports (BENCH ONLY for those that transmit)
nodetools  caterham-can-node's own tools (its log reader, its stream reader), loaded from its clone
compare    a caterham-can-node log against a recording of the same run, with the node's own reader
endtoend   a count on CAN against the node's Wi-Fi stream, on one clock (BENCH ONLY)
"""
