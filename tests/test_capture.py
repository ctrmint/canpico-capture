"""canpico_capture.py, end to end on the laptop side, through a fake CANPico.

The fake serial port behaves like the board: silent until the recorder code is
uploaded (raw REPL, ending in Ctrl-D), then the recorder's lines, then OFFLINE after
Ctrl-C. The frames are made up: no recording of a real car is used or committed.
The pcap is read back with a small reader written here from the pcap and
LINKTYPE_CAN_SOCKETCAN layouts, independent of the code under test.
"""
import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
import canpico_capture as cc  # noqa: E402

START_US = (1 << 32) - 2_000_000            # the CANPico's 32-bit timer wraps 2 s in
CAN_EFF_FLAG = 0x80000000
CAN_RTR_FLAG = 0x40000000


def made_up_frames():
    """(t_us, id, extended, remote, data): a broadcast, request/reply pairs, an 11-bit
    frame and a remote frame, over about 5 s."""
    frames = []
    t = 0
    for i in range(500):
        t += 10_000
        row = (0xFF, 0xFF, 4, 3, 2, 1)[i % 6]
        frames.append((t, 0x0CBB0001, True, False, bytes([row, i & 0xFF, 0, 0, 0x39, 0, 0x90, 0x47])))
        if i % 25 == 0:
            frames.append((t + 2_000, 0x0CBE1101, True, False, bytes([0x10, 0x12, 1, 0, 0, 0, 0, 0xF8])))
            frames.append((t + 3_000, 0x0CBE0111, True, False, bytes([0x05, 0x81, 1, 2, 3, 4, 0, 0])))
    frames.append((t + 4_000, 0x7DF, False, False, bytes([2, 1, 0])))
    frames.append((t + 5_000, 0x123, False, True, b""))
    return frames


FRAMES = made_up_frames()


def recorder_lines(frames):
    lines = ["READY 1000000"]
    for t, cid, ext, rtr, data in frames:
        lines.append(f"F {(START_US + t) & 0xFFFFFFFF} {cid:x} {int(ext)} {int(rtr)} {data.hex()}")
    lines.append(f"E {(START_US + 1_000) & 0xFFFFFFFF} 1000000")      # one acknowledge error
    lines.append(f"S {len(frames)} CAN(mode=CAN_MODE_LISTEN_ONLY, TEC=0, REC=0)")
    return ("\n".join(lines) + "\n").encode()


class FakeCANPico:
    """A serial port that behaves like the CANPico running the recorder."""
    last = None

    def __init__(self, *args, **kwargs):
        self.payload = recorder_lines(FRAMES)
        self.running = self.stopped = False
        self.written = b""
        FakeCANPico.last = self

    @property
    def in_waiting(self):
        return min(len(self.payload), 65536) if self.running else 0

    def read(self, n=1):
        if self.stopped:
            return b"OFFLINE\n"
        if not self.running:
            return b""
        out, self.payload = self.payload[:n], self.payload[n:]
        return out

    def write(self, b):
        self.written += b
        if b.endswith(b"\x04"):
            self.running = True
        if b == b"\x03" and self.running:
            self.stopped = True
        return len(b)

    def close(self):
        pass


def run(monkeypatch, tmp_path, *extra):
    monkeypatch.setattr(cc.serial, "Serial", FakeCANPico)
    out = tmp_path / "rec.pcap"
    monkeypatch.setattr(sys, "argv", ["canpico_capture.py", "--port", "fake", "-o", str(out), "--seconds", "0.5", *extra])
    cc.main()
    return out


def read_pcap(path):
    data = path.read_bytes()
    magic, major, minor, _, _, snaplen, linktype = struct.unpack("<IHHiIII", data[:24])
    assert (magic, major, minor, linktype) == (0xA1B2C3D4, 2, 4, 227)
    records, off = [], 24
    while off < len(data):
        sec, usec, incl, orig = struct.unpack("<IIII", data[off:off + 16])
        body = data[off + 16:off + 16 + incl]
        assert incl == orig == 16
        word, dlc = struct.unpack(">IB", body[:5])
        records.append((sec + usec / 1e6, word, body[8:8 + dlc]))
        off += 16 + incl
    return records


def test_every_frame_is_in_the_pcap_as_sent(monkeypatch, tmp_path):
    records = read_pcap(run(monkeypatch, tmp_path))
    assert len(records) == len(FRAMES)
    for (_, word, data), (_, cid, ext, rtr, sent) in zip(records, FRAMES):
        assert word & 0x1FFFFFFF == cid
        assert bool(word & CAN_EFF_FLAG) == ext
        assert bool(word & CAN_RTR_FLAG) == rtr
        assert data == sent


def test_timestamps_survive_the_timer_wrapping(monkeypatch, tmp_path):
    records = read_pcap(run(monkeypatch, tmp_path))
    times = [t for t, _, _ in records]
    assert all(b >= a for a, b in zip(times, times[1:])), "time went backwards across the wrap"
    span = times[-1] - times[0]
    assert span == pytest.approx((FRAMES[-1][0] - FRAMES[0][0]) / 1e6, abs=1e-3)


def test_candump_log(monkeypatch, tmp_path):
    run(monkeypatch, tmp_path, "--log")
    lines = (tmp_path / "rec.log").read_text().splitlines()
    assert len(lines) == len(FRAMES)
    assert lines[0].endswith(" can0 0CBB0001#FF00000039009047")
    assert lines[-2].endswith(" can0 7DF#020100")      # 11-bit: three hex digits
    assert lines[-1].endswith(" can0 123#R")           # a remote frame


def test_summary_counts_ids_and_error_events(monkeypatch, tmp_path, capsys):
    run(monkeypatch, tmp_path)
    out = capsys.readouterr().out
    assert f"{len(FRAMES)} frames" in out
    assert "0xCBB0001  500" in out
    assert "error events: 1 (ack 1)" in out
    assert "private" in out


def test_listen_only_by_default_and_always_left_offline(monkeypatch, tmp_path):
    run(monkeypatch, tmp_path)
    fake = FakeCANPico.last
    assert b"mode=CAN.LISTEN_ONLY" in fake.written
    assert b"beacon = False" in fake.written
    assert fake.stopped, "the recorder wasn't stopped (Ctrl-C), so the CANPico wasn't switched offline"
    assert b"CAN(mode=CAN.OFFLINE)" in fake.written


def test_ack_mode(monkeypatch, tmp_path):
    run(monkeypatch, tmp_path, "--mode", "ack")
    assert b"mode=CAN.ACK_ONLY" in FakeCANPico.last.written
    assert b"beacon = False" in FakeCANPico.last.written


def test_bench_beacon_transmits_only_when_asked_and_warns(monkeypatch, tmp_path, capsys):
    run(monkeypatch, tmp_path, "--bench-beacon")
    assert b"mode=CAN.NORMAL" in FakeCANPico.last.written
    assert b"beacon = True" in FakeCANPico.last.written
    assert "BENCH ONLY" in capsys.readouterr().out
