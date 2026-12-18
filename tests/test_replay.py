"""canpico_replay.py, through a fake CANPico running the replayer.

The recordings are built here from made-up frames, with writers written from the pcap,
pcapng and LINKTYPE_CAN_SOCKETCAN layouts, independent of the code under test. No
recording of a real car is used or committed (TEST-01).
"""
import os
import signal
import struct
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
import canpico_replay as cr  # noqa: E402
from canpico import board, replayer  # noqa: E402
from canpico.files import Frame, load_frames  # noqa: E402
from canpico.stopping import Stop  # noqa: E402

EFF, RTR, ERR = 0x80000000, 0x40000000, 0x20000000

# (seconds, id, extended, remote, data): a broadcast row every 10 ms, a request/reply
# pair, an 11-bit frame and a remote frame, over about 0.3 s.
MADE_UP = []
for i in range(24):
    MADE_UP.append((1000.0 + i * 0.010, 0x0CBB0001, True, False, bytes([4 - i % 4, i, 0, 0, 0x39, 0, 0x90, 0x47])))
MADE_UP += [
    (1000.0125, 0x0CBE1101, True, False, bytes([0x10, 0x0B, 1, 0, 0, 0, 0, 0xF9])),
    (1000.0131, 0x0CBE0111, True, False, bytes([0x06, 0x81, 1, 2, 3, 4, 5, 0])),
    (1000.2000, 0x7DF, False, False, bytes([2, 1, 0])),
    (1000.2100, 0x123, False, True, b""),
]
MADE_UP.sort(key=lambda f: f[0])


def socketcan(cid, ext, rtr, data):
    word = cid | (EFF if ext else 0) | (RTR if rtr else 0)
    return struct.pack(">IB3x", word, len(data)) + data.ljust(8, b"\0")


def pcap_bytes(frames, nano=False, big=False):
    e = ">" if big else "<"
    magic = 0xA1B23C4D if nano else 0xA1B2C3D4
    out = struct.pack(e + "IHHiIII", magic, 2, 4, 0, 0, 65535, 227)
    for t, cid, ext, rtr, data in frames:
        rec = socketcan(cid, ext, rtr, data)
        sec = int(t)
        frac = round((t - sec) * (1e9 if nano else 1e6))
        out += struct.pack(e + "IIII", sec, frac, len(rec), len(rec)) + rec
    # an error frame, which the reader drops
    rec = struct.pack(">IB3x", ERR | 0x4, 8) + bytes(8)
    out += struct.pack(e + "IIII", 1001, 0, len(rec), len(rec)) + rec
    return out


def block(btype, body):
    body += b"\0" * (-len(body) % 4)
    n = 12 + len(body)
    return struct.pack("<II", btype, n) + body + struct.pack("<I", n)


def pcapng_bytes(frames):
    shb = block(0x0A0D0D0A, struct.pack("<IHHq", 0x1A2B3C4D, 1, 0, -1))
    other = block(1, struct.pack("<HHI", 1, 0, 65535))                     # an Ethernet interface: ignored
    tsresol = struct.pack("<HHB3x", 9, 1, 9) + struct.pack("<HH", 0, 0)     # nanoseconds
    can = block(1, struct.pack("<HHI", 227, 0, 65535) + tsresol)
    out = shb + other + can
    out += block(6, struct.pack("<IIIII", 0, 0, 0, 4, 4) + b"\xde\xad\xbe\xef")  # on the Ethernet interface
    for t, cid, ext, rtr, data in frames:
        rec = socketcan(cid, ext, rtr, data)
        ns = round(t * 1e9)
        out += block(6, struct.pack("<IIIII", 1, ns >> 32, ns & 0xFFFFFFFF, len(rec), len(rec)) + rec)
    return out


def candump_text(frames):
    lines = []
    for t, cid, ext, rtr, data in frames:
        idtxt = f"{cid:08X}" if ext else f"{cid:03X}"
        lines.append(f"({t:.6f}) can0 {idtxt}#{'R' if rtr else data.hex().upper()}")
    return "\n".join(lines) + "\n"


def csv_text(frames):
    lines = ["timestamp,id,format,b0,b1,b2,b3,b4,b5,b6,b7"]
    for t, cid, ext, rtr, data in frames:
        if rtr:
            continue
        cells = [f"{b:02X}" for b in data] + [""] * (8 - len(data))
        lines.append(f"{t:.6f},0x{cid:X},{'29-bit' if ext else '11-bit'}," + ",".join(cells))
    return "\n".join(lines) + "\n"


def as_tuples(frames):
    return [(round(f.t, 6), f.id, f.ext, f.rtr, f.data) for f in frames]


EXPECTED = [(round(t, 6), cid, ext, rtr, data) for t, cid, ext, rtr, data in MADE_UP]


@pytest.mark.parametrize("nano,big", [(False, False), (True, False), (False, True)])
def test_pcap(tmp_path, nano, big):
    p = tmp_path / "r.pcap"
    p.write_bytes(pcap_bytes(MADE_UP, nano, big))
    assert as_tuples(load_frames(p)) == EXPECTED


def test_pcapng(tmp_path):
    p = tmp_path / "r.pcapng"
    p.write_bytes(pcapng_bytes(MADE_UP))
    assert as_tuples(load_frames(p)) == EXPECTED


def test_candump_log(tmp_path):
    p = tmp_path / "r.log"
    p.write_text(candump_text(MADE_UP) + "(1001.000000) can0 123##1AABB\n")   # a CAN FD line: left out
    assert as_tuples(load_frames(p)) == EXPECTED


def test_mbetool_csv(tmp_path):
    p = tmp_path / "r.csv"
    p.write_text(csv_text(MADE_UP))
    assert as_tuples(load_frames(p)) == [e for e in EXPECTED if not e[3]]


def test_wrong_link_type(tmp_path):
    b = bytearray(pcap_bytes(MADE_UP))
    b[20:24] = struct.pack("<I", 1)
    p = tmp_path / "eth.pcap"
    p.write_bytes(bytes(b))
    with pytest.raises(ValueError, match="link type 1"):
        load_frames(p)


def frames():
    return [Frame(*f) for f in MADE_UP]


def test_select_window_ids_and_remote():
    chosen, remote = replayer.select(frames())
    assert remote == 1 and len(chosen) == len(MADE_UP) - 1
    chosen, remote = replayer.select(frames(), ids={0x0CBB0001})
    assert remote == 0 and {f.id for f in chosen} == {0x0CBB0001} and len(chosen) == 24
    chosen, _ = replayer.select(frames(), start=0.045, seconds=0.1)     # edges between frames, clear of rounding
    assert all(0.045 <= f.t - 1000.0 < 0.145 for f in chosen) and len(chosen) == 10


def decode_lines(text):
    """The frames in B lines, read with the record layout probed on the board (see
    test_replay_board.py): (id, extended, data) each."""
    out = []
    for line in text.splitlines():
        if line.startswith("B "):
            raw = bytes.fromhex(line[2:])
            for i in range(0, len(raw), 19):
                rec = raw[i:i + 19]
                word = int.from_bytes(rec[7:11], "big")
                ext = bool(word >> 29 & 1)
                out.append((word & 0x1FFFFFFF if ext else word >> 18 & 0x7FF, ext, rec[11:11 + rec[1]]))
    return out


class Port:
    """For play() alone, on a clock the test moves. backlog(now): the bytes the driver still holds."""
    in_waiting = 0

    def __init__(self, backlog):
        self.backlog = backlog

    @property
    def out_waiting(self):
        return self.backlog()

    def read(self, n=1):
        return b""


def run_play(chosen, speed=1.0, loop=False, accept=None, status=None, backlog=None):
    """Play through Port on a fake clock that moves 1 ms per sleep. accept(now, data) says how
    many bytes the port takes; status(now) gives the replayer's lines; backlog(now) the bytes
    still in the driver. Returns (writes, state)."""
    now = [0.0]
    writes = []
    port = Port(lambda: backlog(now[0]) if backlog else 0)

    def send(data):
        n = len(data) if accept is None else accept(now[0], data)
        if n:
            writes.append((now[0], data[:n]))
        return n

    if status:
        port.in_waiting = 1
        port.read = lambda n=1: status(now[0]).encode()

    def sleep(dt):
        now[0] += 0.001

    state = replayer.play(port, chosen, speed=speed, loop=loop, clock=lambda: now[0], sleep=sleep, send=send)
    return writes, state


def test_play_keeps_the_recorded_timing():
    """Each frame goes out no earlier than its time, scaled by --speed, and in order."""
    chosen, _ = replayer.select(frames())
    writes, state = run_play(chosen, speed=2.0)
    assert state["handed"] == len(chosen) and state["rounds"] == 1 and state["late"] == 0
    sent = [(t, f) for t, b in writes for f in decode_lines(b.decode())]
    assert [f for _, f in sent] == [(f.id, f.ext, f.data) for f in chosen]
    for (t, _), f in zip(sent, chosen):
        assert t * 2.0 >= (f.t - chosen[0].t) - 1e-9          # never early
        assert t * 2.0 <= (f.t - chosen[0].t) + 0.004          # and not late beyond a step


def test_partial_writes_go_out_whole_and_in_order():
    """The port takes 7 bytes at a time: every byte still goes, in order, and nothing waits."""
    chosen, _ = replayer.select(frames())
    writes, state = run_play(chosen, speed=20.0, accept=lambda now, data: min(7, len(data)))
    text = (b"".join(b for _, b in writes) + state["outbox"]).decode()   # finish() sends the rest
    handed = [(f.id, f.ext, f.data) for f in chosen if (f.id, f.ext, f.data) in decode_lines(text)]
    assert decode_lines(text) == handed and len(handed) == state["handed"]
    assert state["handed"] + state["late"] == len(chosen) and state["late"] > 0


def test_frames_wait_for_a_busy_link_then_share_a_line_or_count_as_late():
    """#10: while the link is busy, due frames wait; any more than LATE behind are dropped as late."""
    fs = [Frame(i * 0.001, 0x100 + i, False, False, bytes([i])) for i in range(200)]
    busy_until = 0.120
    writes, state = run_play(fs, backlog=lambda now: replayer.BACKLOG + 1 if now < busy_until else 0)
    sent = [f for _, b in writes for f in decode_lines(b.decode())]
    late = state["late"]
    assert 60 <= late <= 75                                    # behind by more than LATE (50 ms) when it freed
    assert sent == [(f.id, f.ext, f.data) for f in fs[late:]]   # the rest in order, nothing twice
    first = writes[0]
    assert first[0] >= busy_until and len(decode_lines(first[1].decode())) > 1   # the waiting frames together


def test_a_backlog_in_the_driver_counts_as_busy():
    fs = [Frame(i * 0.001, 0x100, False, False, b"") for i in range(100)]
    _, state = run_play(fs, backlog=lambda now: replayer.BACKLOG + 1)
    assert state["handed"] == 0 and state["late"] > 40


def test_keepalives_through_a_gap():
    """A 3 s gap in the recording: the laptop still writes at least every KEEPALIVE."""
    fs = [Frame(0.0, 0x100, False, False, b""), Frame(3.0, 0x101, False, False, b"")]
    writes, _ = run_play(fs)
    times = [t for t, _ in writes]
    assert max(b - a for a, b in zip(times, times[1:])) <= replayer.KEEPALIVE + 0.002
    assert sum(b == b"K\n" for _, b in writes) >= 5


def test_stops_when_nothing_acknowledges():
    """#11: frames queued, none sent, for NO_ACK seconds."""
    fs = [Frame(i * 0.02, 0x100, False, False, b"") for i in range(1000)]

    def status(now):
        q = int(now / 0.02) + 1
        return f"S {q} 0 0 0 CAN(mode=CAN_MODE_NORMAL, TEC=128, REC=0, Error Passive)\n"

    with pytest.raises(replayer.Stopped) as e:
        run_play(fs, status=status)
    assert e.value.failed and "acknowledged" in str(e.value)
    assert f"{replayer.NO_ACK:g} s" in str(e.value)


def test_a_slow_start_isnt_mistaken_for_no_acknowledgement():
    """A CAN node acknowledges only after its bitrate search: sent moving again resets the wait."""
    fs = [Frame(i * 0.02, 0x100, False, False, b"") for i in range(500)]

    def status(now):
        q = int(now / 0.02) + 1
        sent = 0 if now < replayer.NO_ACK - 1 else q - 1
        return f"S {q} {sent} 0 0 CAN(mode=CAN_MODE_NORMAL, TEC=0, REC=0)\n"

    _, state = run_play(fs, status=status)
    assert state["handed"] == 500


class FakeReplayer:
    """A serial port that behaves like the CANPico running the replayer. Lines arrive through a
    real pipe as well (play writes with os.write on the port's descriptor). It reads the B lines'
    records with the layout probed on the board, and answers END with its counts and OFFLINE.
    Class settings: skipped (frames it reports skipped), acked (whether queued frames get sent),
    answer_end (False: only Ctrl-C gets an answer), deaf (nothing gets an answer once started),
    on_line(port, n) after each B line, offline_after ((B lines, why): goes offline by itself)."""
    last = None
    skipped = 0
    acked = True
    heard = b""            # H and X lines (canpico/boundary.py) it says once it's running
    answer_end = True
    deaf = False
    on_line = None
    offline_after = None

    def __init__(self, *args, **kwargs):
        self.written = b""
        self.out = b""
        self.running = False
        self.partial = b""
        self.frames = []
        self.keepalives = 0
        self.closed = False
        self.out_waiting = 0
        self.r, self.w = os.pipe()
        os.set_blocking(self.r, False)
        FakeReplayer.last = self

    def fileno(self):
        return self.w

    def _pump(self):
        while True:
            try:
                b = os.read(self.r, 65536)
            except BlockingIOError:
                return
            if not b:
                return
            self._take(b)

    @property
    def in_waiting(self):
        self._pump()
        return len(self.out)

    def read(self, n=1):
        self._pump()
        b, self.out = self.out[:n], self.out[n:]
        return b

    def write(self, b):
        self._pump()
        self._take(b)
        return len(b)

    def _status(self):
        queued = len(self.frames) - FakeReplayer.skipped
        sent = queued if FakeReplayer.acked else 0
        tec = "TEC=0, REC=0" if FakeReplayer.acked else "TEC=128, REC=0, Error Passive"
        return f"S {queued} {sent} {FakeReplayer.skipped} 0 CAN(mode=CAN_MODE_NORMAL, {tec})\n".encode()

    def _take(self, b):
        self.written += b
        if not self.running:
            if b.endswith(b"\x04"):
                self.running = True
                self.out += b"READY\n" + FakeReplayer.heard
            return
        if FakeReplayer.deaf:
            return
        if b == b"\x03":
            self.out += b"OFFLINE end\n"
            return
        if b == b"\x02":
            return
        self.partial += b
        *lines, self.partial = self.partial.split(b"\n")
        for line in lines:
            text = line.decode()
            if text.startswith("B "):
                self.frames += decode_lines(text)
                self.lines = getattr(self, "lines", 0) + 1
                if FakeReplayer.offline_after and self.lines == FakeReplayer.offline_after[0]:
                    self.out += self._status() + b"OFFLINE %s\n" % FakeReplayer.offline_after[1].encode()
                    FakeReplayer.deaf = True
                if not FakeReplayer.acked:
                    self.out += self._status()
                if FakeReplayer.on_line:
                    FakeReplayer.on_line(self, len(self.frames))
            elif text == "K":
                self.keepalives += 1
            elif text == "END" and FakeReplayer.answer_end:
                self.out += self._status() + b"OFFLINE end\n"

    def close(self):
        if not self.closed:
            os.close(self.r)
            os.close(self.w)
        self.closed = True


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(board.serial, "Serial", FakeReplayer)
    monkeypatch.setattr(board.time, "sleep", lambda s: None)
    monkeypatch.setattr(board, "END_WAIT", 0.2)
    FakeReplayer.skipped, FakeReplayer.acked, FakeReplayer.answer_end = 0, True, True
    FakeReplayer.deaf, FakeReplayer.on_line, FakeReplayer.offline_after = False, None, None
    yield FakeReplayer
    FakeReplayer.on_line, FakeReplayer.offline_after = None, None


def recording(tmp_path):
    p = tmp_path / "r.log"
    p.write_text(candump_text(MADE_UP))
    return p


def test_refuses_without_bench(tmp_path, fake, capsys):
    FakeReplayer.last = None
    with pytest.raises(SystemExit) as e:
        cr.main([str(recording(tmp_path)), "--port", "x"])
    assert "--bench" in str(e.value) and "never to a car" in str(e.value)
    assert FakeReplayer.last is None                      # the port was never opened


def test_replay_end_to_end(tmp_path, fake, capsys):
    cr.main(["--bench", "--speed", "20", "--port", "x", str(recording(tmp_path))])
    port = FakeReplayer.last
    code = port.written.split(b"\x01", 1)[1]
    assert b"mode=CAN.NORMAL" in code and b"BITRATE_500K_75" in code
    assert b"CAN(mode=CAN.OFFLINE)" in code               # the replayer always goes offline
    assert b"fifo=True" in code and b"skipped +=" in code  # in order, never waiting on a full queue
    assert f">= {cr.QUIET_MS}:".encode() in code            # and by itself when the laptop goes quiet
    data = [f for f in frames() if not f.rtr]
    assert port.frames == [(f.id, f.ext, f.data) for f in data]
    assert b"\nEND\n" in port.written and port.written.endswith(b"\x02") and port.closed
    out = capsys.readouterr().out
    assert cr.WARNING in out
    assert "1 remote frames left out" in out
    assert f"sent {len(data)}, skipped 0, late 0" in out and "The CANPico is offline." in out


def test_id_filter_and_bitrate(tmp_path, fake):
    p = tmp_path / "r.pcap"
    p.write_bytes(pcap_bytes(MADE_UP))
    cr.main(["--bench", "--speed", "20", "--id", "0CBE1101", "--id", "0x7DF", "--bitrate", "250000", "--port", "x", str(p)])
    port = FakeReplayer.last
    assert b"BITRATE_250K_75" in port.written
    assert port.frames == [(0x0CBE1101, True, bytes.fromhex("100b0100000000f9")), (0x7DF, False, bytes.fromhex("020100"))]


def test_skips_are_explained(tmp_path, fake, capsys):
    FakeReplayer.skipped = 5
    cr.main(["--bench", "--speed", "20", "--port", "x", str(recording(tmp_path))])
    out = capsys.readouterr().out
    assert "skipped 5" in out and "Skipped frames found the transmit queue full" in out


@pytest.mark.parametrize("sig", ["SIGINT", "SIGTERM", "SIGHUP"])
def test_a_signal_stops_it_cleanly_even_from_the_background(tmp_path, fake, capsys, sig):
    """#11: started with '&', SIGINT arrives ignored; SIGTERM used to end it with no clean-up."""
    sig = getattr(signal, sig)
    before = signal.signal(signal.SIGINT, signal.SIG_IGN)       # as a shell's '&' leaves it
    try:
        def on_line(port, n):
            assert n < 5000, "the signal didn't stop it"
            if n >= 5:
                os.kill(os.getpid(), sig)
        FakeReplayer.on_line = on_line
        cr.main(["--bench", "--loop", "--port", "x", str(recording(tmp_path))])
        assert signal.getsignal(signal.SIGINT) is signal.SIG_IGN   # put back as it was
    finally:
        signal.signal(signal.SIGINT, before)
    port = FakeReplayer.last
    assert b"\nEND\n" in port.written and port.closed
    out = capsys.readouterr().out
    assert f"Stopped by {sig.name}." in out and "The CANPico is offline." in out


def test_hangup_stays_ignored_under_nohup(tmp_path, fake):
    seen = []
    before = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        FakeReplayer.on_line = lambda port, n: seen.append(signal.getsignal(signal.SIGHUP))
        cr.main(["--bench", "--speed", "20", "--port", "x", str(recording(tmp_path))])
    finally:
        signal.signal(signal.SIGHUP, before)
    assert seen and all(h is signal.SIG_IGN for h in seen)


def test_nothing_acknowledging_stops_it_with_the_reason(tmp_path, fake, capsys, monkeypatch):
    monkeypatch.setattr(replayer, "NO_ACK", 0.05)
    FakeReplayer.acked = False
    with pytest.raises(SystemExit) as e:
        cr.main(["--bench", "--loop", "--port", "x", str(recording(tmp_path))])
    assert e.value.code == 1
    out = capsys.readouterr().out
    assert "Stopped: nothing on the bus acknowledged a frame" in out and "can ack on" in out
    assert "The CANPico is offline." in out and b"\nEND\n" in FakeReplayer.last.written


def test_no_answer_to_end_interrupts_it(tmp_path, fake, capsys):
    FakeReplayer.answer_end = False
    cr.main(["--bench", "--speed", "20", "--port", "x", str(recording(tmp_path))])
    port = FakeReplayer.last
    assert port.written.endswith(b"\nEND\n\x03\x02")       # END, then Ctrl-C, then back to the REPL
    assert "The CANPico is offline." in capsys.readouterr().out


def test_no_answer_at_all_says_so(tmp_path, fake, capsys):
    FakeReplayer.deaf = True
    with pytest.raises(SystemExit) as e:
        cr.main(["--bench", "--speed", "20", "--port", "x", str(recording(tmp_path))])
    assert e.value.code == 1
    out = capsys.readouterr().out
    assert "didn't confirm it's offline" in out and f"{cr.QUIET_MS // 1000} s" in out


def test_losing_the_port_is_reported(tmp_path, fake, capsys, monkeypatch):
    def gone(s, data):
        raise OSError(5, "Input/output error")
    monkeypatch.setattr(replayer, "try_write", gone)
    with pytest.raises(SystemExit) as e:
        cr.main(["--bench", "--speed", "20", "--port", "x", str(recording(tmp_path))])
    assert e.value.code == 1
    assert "Stopped: lost the CANPico" in capsys.readouterr().out


def test_seconds_help_says_it_is_a_stretch_not_a_run_time(capsys):
    with pytest.raises(SystemExit):
        cr.main(["--help"])
    assert "not a run time" in " ".join(capsys.readouterr().out.split())


def test_a_port_that_cant_be_opened_is_reported(tmp_path, fake, monkeypatch):
    """#20: it used to end in a traceback."""
    def cant_open(*args, **kwargs):
        raise board.serial.SerialException("[Errno 2] could not open port x")
    monkeypatch.setattr(board.serial, "Serial", cant_open)
    with pytest.raises(SystemExit) as e:
        cr.main(["--bench", "--port", "x", str(recording(tmp_path))])
    assert str(e.value) == "Couldn't open the CANPico at x: [Errno 2] could not open port x"


def test_a_signal_while_the_replayer_starts_still_stops_it_cleanly(tmp_path, fake, capsys, monkeypatch):
    """#20: it used to exit at once, leaving the CANPico to go offline by itself 2 s later."""
    class SignalAtStart(FakeReplayer):
        def _take(self, b):
            if not self.running and b.endswith(b"\x04"):
                os.kill(os.getpid(), signal.SIGTERM)
            super()._take(b)
    monkeypatch.setattr(board.serial, "Serial", SignalAtStart)
    cr.main(["--bench", "--port", "x", str(recording(tmp_path))])
    out = capsys.readouterr().out
    assert "0 frames handed over" in out and "Stopped by SIGTERM." in out and "The CANPico is offline." in out
    assert SignalAtStart.last.written.endswith(b"\nEND\n\x02") and SignalAtStart.last.closed


def test_only_read_requests_go_on_the_ecus_request_id(fake):
    """#24: no ECU writes. A recording with anything else on 0x0CBE1101 has it left out and counted;
    read requests and their continuations still go."""
    R = 0x0CBE1101
    frames = [Frame(1000.0 + i * 0.01, R, True, False, bytes.fromhex(h)) for i, h in enumerate(
        ["070100000000f8a4", "0702000000 00f8a4".replace(" ", ""), "10120100000000f8", "2136374445606164",
         "227c7d9e9fa40000", "0304000d", "2101"])]
    frames.append(Frame(1000.1, 0x123, False, False, b"\x01"))
    r = replayer.replay("x", frames, speed=50)
    assert r.state["refused"] == 3 and r.offline and not r.failed
    assert [d.hex() for _, _, d in fake.last.frames] == [
        "070100000000f8a4", "10120100000000f8", "2136374445606164", "227c7d9e9fa40000", "01"]


def test_nothing_but_writes_sends_nothing(fake):
    fake.last = None
    r = replayer.replay("x", [Frame(1000.0, 0x0CBE1101, True, False, bytes.fromhex("0702000000f8a400"))])
    assert r.state["refused"] == 1 and r.state["handed"] == 0 and fake.last is None     # never opened
    assert "only read requests" in r.why


def test_the_cli_says_what_it_left_out(fake, tmp_path, capsys):
    p = tmp_path / "w.log"
    p.write_text(candump_text([(1000.0, 0x0CBE1101, True, False, bytes.fromhex("0702000000f8a400")),
                               (1000.01, 0x123, False, False, b"\x01")]))
    cr.main(["--bench", "--port", "x", str(p)])
    out = capsys.readouterr().out
    assert "1 frames on 0x0CBE1101 left out: only read requests may be sent to the ECU" in out
    assert fake.last.frames == [(0x123, False, b"\x01")]


@pytest.mark.parametrize("why, says", [("quiet", "went offline by itself"), ("ecu", "the ECU's traffic is on the bus")])
def test_a_board_that_goes_offline_stops_the_replay(fake, why, says):
    """#20: the replayer going offline by itself mid-replay ends it at once, as a fault, saying why."""
    fake.offline_after = (2, why)
    t0 = time.monotonic()
    stop = Stop()
    timer = threading.Timer(3, stop.request, ("not noticed",))
    timer.start()
    try:
        r = replayer.replay("x", frames(), speed=0.5, loop=True, stop=stop)
    finally:
        timer.cancel()
    assert time.monotonic() - t0 < 2 and r.failed and r.offline and says in r.why
    assert r.state["offline"] == why


def test_the_guard_runs_on_the_board_only_when_asked(fake):
    replayer.replay("x", frames(), speed=50)
    assert b"guard = False" in fake.last.written
    replayer.replay("x", frames(), speed=50, guard=True)
    assert b"guard = True" in fake.last.written


def test_a_shorter_acknowledge_limit(fake):
    """The app stops after 2 s with nothing acknowledged (#24); ./replay keeps NO_ACK."""
    fake.acked = False
    t0 = time.monotonic()
    r = replayer.replay("x", frames(), speed=1, loop=True, no_ack=0.5)
    assert r.failed and "for 0.5 s" in r.why and time.monotonic() - t0 < 3
