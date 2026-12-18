"""One program on one CANPico: uploaded through the raw REPL, lines both ways, and always offline
at the end.

Nothing is written to the board's flash. The programs (the recorder, the replayer) go offline in
their own finally block, at END, on Ctrl-C or an error, and by themselves after QUIET_MS with no
line from the laptop, so a laptop side that dies doesn't leave the board online (#10, #16).
"""
import errno
import glob
import os
import threading
import time

import serial

PROFILES = {125000: "BITRATE_125K_75", 250000: "BITRATE_250K_75", 500000: "BITRATE_500K_75",
            1000000: "BITRATE_1M_75"}
QUIET_MS = 2000      # a program on the board goes offline by itself after this long with no line from here
KEEPALIVE = 0.5      # so the laptop writes at least this often
END_WAIT = 3.0       # how long to wait for OFFLINE after END, and again after Ctrl-C
START_WAIT = 5.0     # how long to wait for READY after the upload


class BoardError(Exception):
    """The CANPico couldn't be found, opened or started. The message is for people."""


class Busy(BoardError):
    """The port already has a session in this program: one session per port."""


_ports = set()
_ports_lock = threading.Lock()


BY_ID = "/dev/serial/by-id/*MicroPython*-if00"


def list_boards():
    """The CANPicos plugged in: their /dev/serial/by-id paths, sorted."""
    return sorted(glob.glob(BY_ID))


def find_port():
    ports = list_boards()
    if not ports:
        raise BoardError(f"No CANPico found (looked for {BY_ID}). Use --port.")
    return ports[0]


def no_access(e):
    """True if e says the port's permissions keep this user out."""
    return getattr(e, "errno", None) == errno.EACCES or "Permission denied" in str(e)


ACCESS_ADVICE = ("This user can't open serial ports: add it to the dialout group "
                 "(sudo usermod -aG dialout $USER), then log out and in again.")


def opening_error(port, e):
    msg = f"Couldn't open the CANPico at {port}: {e}"
    if no_access(e):
        msg += " " + ACCESS_ADVICE
    return msg


def info(port, wait=1.0):
    """The firmware's banner line (e.g. 'MicroPython v1.16 on ...'), or None. Interrupts whatever
    the board is running (its finally takes it offline) and asks the REPL for its banner; nothing
    goes on the bus. Raises BoardError if the port can't be opened."""
    try:
        s = serial.Serial(port, 115200, timeout=0.05, write_timeout=3, exclusive=True)
    except (serial.SerialException, OSError) as e:
        raise BoardError(opening_error(port, e)) from e
    try:
        s.write(b"\r\x03\x03\x02")
        buf, end = b"", time.time() + wait
        while time.time() < end:
            buf += s.read(1024)
            if b"MicroPython" in buf and buf.rstrip().endswith(b">>>"):
                break
    finally:
        s.close()
    for line in buf.decode("utf-8", "replace").splitlines():
        if line.startswith("MicroPython"):
            return line.strip()
    return None


def try_write(s, data):
    """Write what the port takes now, never waiting (#10): the bytes written. pyserial opens the
    port non-blocking, but its own write waits, or spins with a zero write_timeout."""
    try:
        return os.write(s.fileno(), data)
    except BlockingIOError:
        return 0


def stop(s):
    """Ctrl-C to the board, wait for OFFLINE, back to the normal REPL, and close. For a board whose
    program didn't start as expected: whatever it was doing, its finally takes it offline."""
    try:
        s.write(b"\x03")
        end = time.time() + END_WAIT
        buf = b""
        while time.time() < end and b"OFFLINE" not in buf:
            buf += s.read(1024)
        s.write(b"\x02")                 # back to the normal REPL
    finally:
        s.close()


class Board:
    """One program on the CANPico at port. Board(port) claims the port and opens it, start()
    uploads the program, finish() stops it and closes the port. One Board per port at a time in
    this program (Busy); a /dev/serial/by-id link and the port it points to count as one. The
    port is locked while open, so another program can't use it at the same time."""

    def __init__(self, port):
        self.port = port
        self._key = os.path.realpath(port)
        with _ports_lock:
            if self._key in _ports:
                raise Busy(f"The CANPico at {port} is already in use.")
            _ports.add(self._key)
        self.closed = False
        try:
            self.s = serial.Serial(port, 115200, timeout=0.05, write_timeout=3, exclusive=True)
        except (serial.SerialException, OSError) as e:
            self.closed = True
            self._release()
            raise BoardError(opening_error(port, e)) from e

    def _release(self):
        with _ports_lock:
            _ports.discard(self._key)

    def close(self):
        if not self.closed:
            self.closed = True
            try:
                self.s.close()
            finally:
                self._release()

    def start(self, code, what):
        """Upload code through the raw REPL and wait for its READY line. Returns the words after
        READY on that line, and whatever arrived after it. If it doesn't start, the board is
        stopped, the port closed, and BoardError says why ("the CANPico didn't start the <what>")."""
        s = self.s
        try:
            s.write(b"\x03\x03")             # stop whatever is running
            time.sleep(0.3)
            s.read(65536)
            s.write(b"\x01")                 # raw REPL
            time.sleep(0.3)
            s.read(65536)
            s.write(code.encode() + b"\x04")
            buf = b""
            end = time.time() + START_WAIT
            while time.time() < end and not (b"READY" in buf and b"\n" in buf[buf.index(b"READY"):]):
                buf += s.read(256)
            if b"READY" not in buf:
                self.abort()
                raise BoardError(f"The CANPico didn't start the {what}: " + buf.decode("utf-8", "replace")[-300:])
        except (serial.SerialException, OSError) as e:
            self.close()
            raise BoardError(f"Couldn't open the CANPico at {self.port}: {e}") from e
        line, _, rest = buf[buf.index(b"READY"):].partition(b"\n")
        return line.split()[1:], rest

    def read(self):
        """What has arrived, waiting at most the port's timeout (50 ms) for the first byte."""
        return self.s.read(self.s.in_waiting or 1)

    def write_now(self, data):
        """Write what the port takes now, never waiting: the bytes written."""
        return try_write(self.s, data)

    def abort(self):
        """Stop a program that didn't start or can't go on (stop() above), and close."""
        try:
            stop(self.s)
        finally:
            self.close()

    def finish(self, feed, offline, out=b"", linger=0.0):
        """Stop the program and close the port. out (the rest of a line on its way) and END go
        first, written without waiting; if OFFLINE doesn't come within END_WAIT, Ctrl-C, and wait
        again. feed(data) gets everything that arrives meanwhile, and offline() says whether
        OFFLINE has been seen. Once it has: linger seconds more for anything after it (a
        traceback), then back to the normal REPL. True once the board said it's offline, also if
        the port failed after that."""
        s = self.s
        try:
            for msg in (out + b"\nEND\n", b"\x03"):
                if offline():
                    break
                end = time.time() + END_WAIT
                while True:
                    if msg:
                        msg = msg[try_write(s, msg):]
                    if offline() or time.time() >= end:
                        break
                    feed(s.read(s.in_waiting or 1))
            if not offline():
                return False
            end = time.time() + linger
            while time.time() < end:
                feed(s.read(s.in_waiting or 1))
            s.write(b"\x02")                 # back to the normal REPL
            return True
        except (serial.SerialException, OSError):
            return offline()
        finally:
            self.close()
