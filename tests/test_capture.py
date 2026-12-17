"""canpico_capture.py, end to end on the laptop side, through a fake CANPico.

The fake serial port behaves like the board: silent until the recorder code is uploaded (raw
REPL, ending in Ctrl-D), then the recorder's lines, then the last status and OFFLINE after END.
The frames are made up: no recording of a real car is used or committed. The records are built
here from the layout probed on the board (2026-12-17), and the pcap is read back with a small
reader written here from the pcap and LINKTYPE_CAN_SOCKETCAN layouts, independent of the code
under test.
"""
import os
import signal
import struct
import sys
from pathlib import Path

import pytest
import serial

sys.path.insert(0, str(Path(__file__).parents[1]))
import canpico_capture as cc  # noqa: E402
from canpico import board  # noqa: E402

START_US = (1 << 32) - 2_000_000            # the CANPico's 32-bit timer wraps 2 s in
CAN_EFF_FLAG = 0x80000000
CAN_RTR_FLAG = 0x40000000
CAN_ERR_FLAG = 0x20000000
ACK_ERROR = 1 << 18                         # the error record's details: the controller's BDIAG1
CRC_ERROR = 1 << 21


def ts(t_us):
    return struct.pack(">I", (START_US + t_us) & 0xFFFFFFFF)


def frame_record(t_us, cid, ext, rtr, data, dlc=None):
    """A received frame as the board's recv(as_bytes=True) gives it: type 1 (bit 7 remote), the
    timestamp, the DLC, the filter index, the ID word, then 8 data bytes. The board leaves stale
    bytes beyond the DLC; so does this."""
    word = (1 << 29 | cid) if ext else cid << 18
    dlc = len(data) if dlc is None else dlc
    return (bytes([1 | (0x80 if rtr else 0)]) + ts(t_us) + bytes([dlc, 0]) + struct.pack(">I", word)
            + (data + b"\xa5" * 8)[:8])


def error_record(t_us, details):
    return bytes([3]) + ts(t_us) + b"\x8a\x00" + struct.pack(">I", details) + b"\x5a" * 8


def overflow_record(t_us, frames, errors):
    return bytes([2]) + ts(t_us) + b"\x20\xd0" + struct.pack(">II", frames, errors) + b"\x5a" * 4


def made_up_frames():
    """(t_us, id, extended, remote, data, dlc): a broadcast, request/reply pairs, an 11-bit
    frame and two remote frames, over about 5 s."""
    frames = []
    t = 0
    for i in range(500):
        t += 10_000
        row = (0xFF, 0xFF, 4, 3, 2, 1)[i % 6]
        frames.append((t, 0x0CBB0001, True, False, bytes([row, i & 0xFF, 0, 0, 0x39, 0, 0x90, 0x47]), 8))
        if i % 25 == 0:
            frames.append((t + 2_000, 0x0CBE1101, True, False, bytes([0x10, 0x12, 1, 0, 0, 0, 0, 0xF8]), 8))
            frames.append((t + 3_000, 0x0CBE0111, True, False, bytes([0x05, 0x81, 1, 2, 3, 4, 0, 0]), 8))
    frames.append((t + 4_000, 0x7DF, False, False, bytes([2, 1, 0]), 3))
    frames.append((t + 5_000, 0x123, False, True, b"", 0))
    frames.append((t + 6_000, 0x124, False, True, b"", 3))
    return frames


FRAMES = made_up_frames()


def records():
    """The frames, with an acknowledge error 1 ms in and a CRC error 2 s in."""
    out = [(f[0], frame_record(f[0], f[1], f[2], f[3], f[4], f[5])) for f in FRAMES]
    out += [(1_000, error_record(1_000, ACK_ERROR)), (2_000_000, error_record(2_000_000, CRC_ERROR | ACK_ERROR))]
    return [r for _, r in sorted(out, key=lambda x: x[0])]


class FakeCANPico:
    """A serial port that behaves like the CANPico running the recorder. Lines from the laptop also
    arrive through a real pipe (K, END and Ctrl-C are written with os.write on its descriptor).
    Class settings: records (what the board sends, 13 to a B line), drop (B lines lost on the way),
    damage (B lines that arrive damaged), answer_end (False: only Ctrl-C gets an answer), deaf
    (nothing gets an answer), offline_by_itself ('quiet' or 'error' after its lines), on_read(port, n)."""
    last = None
    records = None
    drop = damage = ()
    answer_end = True
    deaf = False
    offline_by_itself = None
    on_read = None

    def __init__(self, *args, **kwargs):
        self.written = b""
        self.out = b""
        self.running = self.closed = self.ended = False
        self.partial = b""
        self.keepalives = self.reads = 0
        self.r, self.w = os.pipe()
        os.set_blocking(self.r, False)
        FakeCANPico.last = self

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
        self.reads += 1
        if FakeCANPico.on_read:
            FakeCANPico.on_read(self, self.reads)
        b, self.out = self.out[:n], self.out[n:]
        return b

    def write(self, b):
        self._pump()
        self._take(b)
        return len(b)

    def _start(self):
        recs = FakeCANPico.records if FakeCANPico.records is not None else records()
        out = [b"READY 1000000"]
        for i in range(0, len(recs), 13):
            line = b"B %d " % i + b"".join(recs[i:i + 13]).hex().encode()
            if i // 13 in FakeCANPico.damage:
                line = line[:len(line) // 2] + b"zz" + line[len(line) // 2 + 2:]
            if i // 13 not in FakeCANPico.drop:
                out.append(line)
        self.total = len(recs)
        out.append(b"S %d CAN(mode=CAN_MODE_LISTEN_ONLY, recv_errors=True, TEC=0, REC=8)" % self.total)
        if FakeCANPico.offline_by_itself == "quiet":
            out.append(b"OFFLINE quiet")
        elif FakeCANPico.offline_by_itself == "error":
            out += [b"OFFLINE error", b"\x04Traceback (most recent call last):",
                    b'  File "<stdin>", line 23, in <module>', b"RuntimeError: SPI error", b"\x04>"]
        self.out += b"\n".join(out) + b"\n"

    def _last_words(self, why):
        if FakeCANPico.offline_by_itself is None:
            self.out += b"S %d CAN(mode=CAN_MODE_LISTEN_ONLY, recv_errors=True, TEC=0, REC=8)\nOFFLINE %s\n" % (
                self.total, why)

    def _take(self, b):
        self.written += b
        if not self.running:
            if b.endswith(b"\x04"):
                self.running = True
                self._start()
            return
        if FakeCANPico.deaf:
            return
        if b == b"\x03":
            self._last_words(b"stopped")
            return
        if b == b"\x02":
            return
        self.partial += b
        *lines, self.partial = self.partial.split(b"\n")
        for line in lines:
            if line == b"K":
                self.keepalives += 1
            elif line == b"END":
                self.ended = True
                if FakeCANPico.answer_end:
                    self._last_words(b"end")

    def close(self):
        if not self.closed:
            os.close(self.r)
            os.close(self.w)
        self.closed = True


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(board.serial, "Serial", FakeCANPico)
    monkeypatch.setattr(board.time, "sleep", lambda s: None)
    monkeypatch.setattr(board, "END_WAIT", 0.2)
    FakeCANPico.records, FakeCANPico.drop, FakeCANPico.damage = None, (), ()
    FakeCANPico.answer_end, FakeCANPico.deaf, FakeCANPico.offline_by_itself = True, False, None
    FakeCANPico.on_read = None
    yield FakeCANPico
    FakeCANPico.on_read = None


def run(tmp_path, *extra, seconds="0.3"):
    out = tmp_path / "rec.pcap"
    cc.main(["--port", "fake", "-o", str(out), *(["--seconds", seconds] if seconds else []), *extra])
    return out


def run_failing(tmp_path, *extra, seconds="0.3"):
    with pytest.raises(SystemExit) as e:
        run(tmp_path, *extra, seconds=seconds)
    return e.value.code


def read_pcap(path):
    """(time, ID word, DLC, data) for each record."""
    data = path.read_bytes()
    magic, major, minor, _, _, snaplen, linktype = struct.unpack("<IHHiIII", data[:24])
    assert (magic, major, minor, linktype) == (0xA1B2C3D4, 2, 4, 227)
    out, off = [], 24
    while off < len(data):
        sec, usec, incl, orig = struct.unpack("<IIII", data[off:off + 16])
        body = data[off + 16:off + 16 + incl]
        assert incl == orig == 16
        word, dlc = struct.unpack(">IB", body[:5])
        out.append((sec + usec / 1e6, word, dlc, body[8:16]))
        off += 16 + incl
    return out


def frames_in(path):
    return [r for r in read_pcap(path) if not r[1] & CAN_ERR_FLAG]


def marks_in(path):
    """The loss markers: SocketCAN error frames, controller problem (4), RX overflow (data[1] 1)."""
    marks = [r for r in read_pcap(path) if r[1] & CAN_ERR_FLAG]
    assert all(r[1] == CAN_ERR_FLAG | 4 and r[2] == 8 and r[3] == bytes([0, 1, 0, 0, 0, 0, 0, 0]) for r in marks)
    return marks


def test_every_frame_is_in_the_pcap_as_sent(tmp_path, fake):
    recs = frames_in(run(tmp_path))
    assert len(recs) == len(FRAMES)
    for (_, word, dlc, data), (_, cid, ext, rtr, sent, sent_dlc) in zip(recs, FRAMES):
        assert word & 0x1FFFFFFF == cid
        assert bool(word & CAN_EFF_FLAG) == ext
        assert bool(word & CAN_RTR_FLAG) == rtr
        assert dlc == sent_dlc                                # a remote frame keeps its DLC
        assert data == sent.ljust(8, b"\0"), "nothing past the DLC, and no data in a remote frame"
    assert marks_in(tmp_path / "rec.pcap") == []


def test_timestamps_survive_the_timer_wrapping(tmp_path, fake):
    times = [t for t, *_ in frames_in(run(tmp_path))]
    assert all(b >= a for a, b in zip(times, times[1:])), "time went backwards across the wrap"
    assert times[-1] - times[0] == pytest.approx((FRAMES[-1][0] - FRAMES[0][0]) / 1e6, abs=1e-3)


def test_candump_log(tmp_path, fake):
    run(tmp_path, "--log")
    lines = (tmp_path / "rec.log").read_text().splitlines()
    assert len(lines) == len(FRAMES)
    assert lines[0].endswith(" can0 0CBB0001#FF00000039009047")
    assert lines[-3].endswith(" can0 7DF#020100")      # 11-bit: three hex digits
    assert lines[-2].endswith(" can0 123#R")           # a remote frame
    assert lines[-1].endswith(" can0 124#R3")          # with its DLC, as candump writes it


def test_summary_counts_ids_and_error_events(tmp_path, fake, capsys):
    run(tmp_path)
    out = capsys.readouterr().out
    assert f"{len(FRAMES)} frames" in out
    assert "0xCBB0001  500" in out
    assert "error events: 2 (ack 2, crc 1)" in out
    assert "MISSED" not in out and "receive queue" not in out
    assert "CANPico at the end: CAN(mode=CAN_MODE_LISTEN_ONLY" in out and "The CANPico is offline." in out
    assert "private" in out


def test_listen_only_by_default_asks_for_errors_and_is_always_left_offline(tmp_path, fake):
    run(tmp_path)
    port = FakeCANPico.last
    code = port.written.split(b"\x01", 1)[1]
    assert b"mode=CAN.LISTEN_ONLY, recv_errors=True" in code and b"beacon = False" in code
    assert b"c = CAN(mode=CAN.OFFLINE)" in code
    assert f">= {cc.QUIET_MS}:".encode() in code          # and by itself when the laptop goes quiet
    assert b"sys.stdout.buffer.write" in code              # not the slow text stream
    assert b"\nEND\n" in port.written and port.written.endswith(b"\x02") and port.closed


def test_ack_mode(tmp_path, fake):
    run(tmp_path, "--mode", "ack")
    assert b"mode=CAN.ACK_ONLY, recv_errors=True" in FakeCANPico.last.written
    assert b"beacon = False" in FakeCANPico.last.written


def test_bench_beacon_transmits_only_when_asked_and_warns(tmp_path, fake, capsys):
    run(tmp_path, "--bench-beacon")
    assert b"mode=CAN.NORMAL, recv_errors=True" in FakeCANPico.last.written
    assert b"beacon = True" in FakeCANPico.last.written
    assert "BENCH ONLY" in capsys.readouterr().out


def test_keepalives_while_recording(tmp_path, fake):
    run(tmp_path, seconds="1.2")
    assert FakeCANPico.last.keepalives >= 2


def test_an_overflow_is_counted_shown_and_marked(tmp_path, fake, capsys):
    recs = records()
    recs.insert(100, overflow_record(1_000_500, 7, 2))
    FakeCANPico.records = recs
    run(tmp_path, "--log", seconds="1.1")
    out = capsys.readouterr().out
    assert "missed 7" in out                               # live
    assert "MISSED: this recording is incomplete" in out
    assert "receive queue was full once: 7 frames and 2 error events lost" in out
    marks = marks_in(tmp_path / "rec.pcap")
    assert len(marks) == 1 and marks[0][0] - frames_in(tmp_path / "rec.pcap")[0][0] == pytest.approx(
        (1_000_500 - FRAMES[0][0]) / 1e6, abs=1e-5)
    pcap = read_pcap(tmp_path / "rec.pcap")
    assert pcap.index(marks[0]) == 99, "marked where it happened: after the ack error and 99 frames"
    log = (tmp_path / "rec.log").read_text().splitlines()
    assert log[99].startswith("# (") and "missed 7 frames and 2 error events" in log[99]
    assert len(log) == len(FRAMES) + 1


def test_only_error_events_lost_isnt_called_incomplete(tmp_path, fake, capsys):
    recs = records()
    recs.insert(100, overflow_record(1_000_500, 0, 40))
    FakeCANPico.records = recs
    run(tmp_path, "--log")
    out = capsys.readouterr().out
    assert "MISSED" not in out and "0 frames and 40 error events lost" in out
    assert len(frames_in(tmp_path / "rec.pcap")) == len(FRAMES)
    assert marks_in(tmp_path / "rec.pcap") == [], "no frame was lost, so nothing to mark"
    assert "missed" not in (tmp_path / "rec.log").read_text()


def test_a_line_lost_on_the_way_is_counted_and_marked(tmp_path, fake, capsys):
    FakeCANPico.drop = (3,)
    run(tmp_path, "--log")
    out = capsys.readouterr().out
    assert "MISSED: this recording is incomplete" in out
    assert "lost between the CANPico and the laptop: 13 records (frames or error events), 0 damaged lines" in out
    pcap = read_pcap(tmp_path / "rec.pcap")
    marks = marks_in(tmp_path / "rec.pcap")
    assert len(marks) == 1 and pcap.index(marks[0]) == 39 - 1     # before line 4's first record
    assert len(frames_in(tmp_path / "rec.pcap")) == len(FRAMES) - 13
    assert "missed 13 records" in (tmp_path / "rec.log").read_text()


def test_a_damaged_line_is_counted_and_its_records_missed(tmp_path, fake, capsys):
    FakeCANPico.damage = (5,)
    run(tmp_path)
    out = capsys.readouterr().out
    assert "lost between the CANPico and the laptop: 13 records (frames or error events), 1 damaged lines" in out
    assert len(marks_in(tmp_path / "rec.pcap")) == 1


def test_lines_lost_at_the_end_are_found_from_the_last_count(tmp_path, fake, capsys):
    last = (len(records()) - 1) // 13
    FakeCANPico.drop = (last,)
    run(tmp_path)
    out = capsys.readouterr().out
    lost = len(records()) - 13 * last
    assert f"lost between the CANPico and the laptop: {lost} records" in out
    assert len(marks_in(tmp_path / "rec.pcap")) == 1


def test_unknown_record_kinds_are_left_out_and_counted(tmp_path, fake, capsys):
    recs = records()
    recs.insert(10, bytes([7]) + ts(55_000) + bytes(14))
    FakeCANPico.records = recs
    run(tmp_path)
    assert "1 records of a kind this script doesn't know were left out" in capsys.readouterr().out
    assert len(frames_in(tmp_path / "rec.pcap")) == len(FRAMES)


@pytest.mark.parametrize("sig", ["SIGINT", "SIGTERM", "SIGHUP"])
def test_a_signal_stops_it_cleanly_even_from_the_background(tmp_path, fake, capsys, sig):
    """As #11 for replay: started with '&', SIGINT arrives ignored; SIGTERM used to end it with
    no clean-up, leaving the CANPico online (acknowledging, or sending the beacon)."""
    sig = getattr(signal, sig)
    before = signal.signal(signal.SIGINT, signal.SIG_IGN)       # as a shell's '&' leaves it
    try:
        def on_read(port, n):
            assert n < 100_000 or port.ended, "the signal didn't stop it"
            if n == 50:
                os.kill(os.getpid(), sig)
        FakeCANPico.on_read = on_read
        run(tmp_path, seconds=None)
        assert signal.getsignal(signal.SIGINT) is signal.SIG_IGN   # put back as it was
    finally:
        signal.signal(signal.SIGINT, before)
    port = FakeCANPico.last
    assert b"\nEND\n" in port.written and port.closed
    out = capsys.readouterr().out
    assert f"Stopped by {sig.name}." in out and "The CANPico is offline." in out
    assert len(frames_in(tmp_path / "rec.pcap")) == len(FRAMES), "the lines on their way are kept"


def test_hangup_stays_ignored_under_nohup(tmp_path, fake):
    seen = []
    before = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        FakeCANPico.on_read = lambda port, n: seen.append(signal.getsignal(signal.SIGHUP))
        run(tmp_path)
    finally:
        signal.signal(signal.SIGHUP, before)
    assert seen and all(h is signal.SIG_IGN for h in seen)


def test_the_board_going_offline_by_itself_is_a_failure(tmp_path, fake, capsys):
    FakeCANPico.offline_by_itself = "quiet"
    assert run_failing(tmp_path, seconds=None) == 1
    out = capsys.readouterr().out
    assert "went offline by itself: it heard nothing from the laptop for 2 s" in out
    assert "The CANPico is offline." in out


def test_the_recorder_failing_on_the_board_says_why(tmp_path, fake, capsys):
    FakeCANPico.offline_by_itself = "error"
    assert run_failing(tmp_path, seconds=None) == 1
    out = capsys.readouterr().out
    assert "Stopped: the recorder on the CANPico stopped (RuntimeError: SPI error)." in out
    assert "The CANPico is offline." in out


def test_no_answer_to_end_interrupts_it(tmp_path, fake, capsys):
    FakeCANPico.answer_end = False
    run(tmp_path)
    port = FakeCANPico.last
    assert b"\nEND\n" in port.written and b"\x03" in port.written.split(b"END", 1)[1]
    assert "The CANPico is offline." in capsys.readouterr().out


def test_no_answer_at_all_says_so(tmp_path, fake, capsys):
    FakeCANPico.deaf = True
    assert run_failing(tmp_path) == 1
    out = capsys.readouterr().out
    assert "didn't confirm it's offline" in out and "2 s after" in out
    assert FakeCANPico.last.closed


def test_losing_the_port_is_reported(tmp_path, fake, capsys):
    def on_read(port, n):
        if n > 20:
            raise serial.SerialException("device reports readiness to read but returned no data")
    FakeCANPico.on_read = on_read
    assert run_failing(tmp_path, seconds=None) == 1
    out = capsys.readouterr().out
    assert "Stopped: lost the CANPico (device reports readiness" in out
    assert "didn't confirm it's offline" in out and FakeCANPico.last.closed


def test_an_output_file_that_cant_be_written_is_reported_and_the_board_stopped(tmp_path, fake):
    """#20: it used to end in a traceback, with the CANPico left to go offline by itself."""
    with pytest.raises(SystemExit) as e:
        cc.main(["--port", "fake", "-o", str(tmp_path / "no" / "rec.pcap"), "--seconds", "0.3"])
    assert str(e.value).startswith("Can't write the recording: [Errno 2]")
    assert FakeCANPico.last.written.endswith(b"\x03\x02") and FakeCANPico.last.closed


def test_the_nodes_ecu_simulator_still_finds_what_it_uses():
    """caterham-can-node's tools/ecu_sim.py imports these from here until the simulator moves (#14)."""
    assert cc.PROFILES[500000] == "BITRATE_500K_75" and callable(cc.find_port) and callable(cc.stop)


def test_a_port_failing_after_offline_still_counts_as_offline(tmp_path, fake, capsys, monkeypatch):
    """#20: the board said OFFLINE, then the port failed on the way back to the REPL. The summary
    says it's offline, as replay's does; it used to say the CANPico didn't confirm it."""
    class FailsAtTheEnd(FakeCANPico):
        def write(self, b):
            if b == b"\x02":
                raise serial.SerialException("write failed: [Errno 5] Input/output error")
            return super().write(b)
    monkeypatch.setattr(board.serial, "Serial", FailsAtTheEnd)
    run(tmp_path)
    out = capsys.readouterr().out
    assert "The CANPico is offline." in out and "didn't confirm" not in out
    assert FailsAtTheEnd.last.closed
