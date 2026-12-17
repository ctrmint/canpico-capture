"""The recorder's own code (canpico_capture.PICO_CODE), run here under CPython with stand-ins for
the CANPico's rp2, utime, ubinascii and uselect, and a clock the stand-ins move (#9).

The stand-in's recv(as_bytes=True) behaves as the board's did when probed (2026-12-17): it
hands out at most 13 records of 19 bytes a call, and an empty bytes object when there are none.
Each pass of the recorder's loop costs 1 ms of the stand-in's clock.
"""
import binascii
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
import canpico_capture as cc  # noqa: E402


def rec(i):
    """A made-up 19-byte record, numbered so it can be told apart."""
    return bytes([1]) + i.to_bytes(4, "big") + bytes([2, 0]) + (0x123 << 18).to_bytes(4, "big") + bytes([i & 0xFF] * 8)


class Board:
    """The CANPico as the recorder sees it. incoming: (ms, record) arriving on the bus. lines:
    (ms, text) arriving over USB; text '!' is a Ctrl-C. fail_recv: recv raises at that time."""

    def __init__(self, incoming=(), lines=(), mode="LISTEN_ONLY", beacon=False, room=32, fail_recv=None):
        self.now = 0
        self.incoming = sorted(incoming, key=lambda x: x[0])
        self.lines = list(lines)
        self.mode, self.beacon, self.room, self.fail_recv = mode, beacon, room, fail_recv
        self.made, self.sent, self.calls, self.out = [], [], [], b""
        board = self

        class CAN:
            BITRATE_500K_75, LISTEN_ONLY, ACK_ONLY, NORMAL, OFFLINE = (
                "500K_75", "LISTEN_ONLY", "ACK_ONLY", "NORMAL", "OFFLINE")

            def __init__(self, profile=None, mode=None, recv_errors=False):
                board.made.append((profile, mode, recv_errors))

            def get_time_hz(self):
                return 1_000_000

            def recv(self, as_bytes=False):
                assert as_bytes, "the recorder takes records as bytes"
                if board.fail_recv is not None and board.now >= board.fail_recv:
                    raise RuntimeError("SPI error")
                due = [r for at, r in board.incoming if at <= board.now][:13]
                board.incoming = board.incoming[len(due):]
                board.calls.append(len(due))
                return b"".join(due)

            def get_send_space(self):
                return board.room

            def send_frame(self, f):
                assert board.room > 0, "sent with no room: send_frame would raise on the board"
                board.sent.append((board.now, f))

            def __repr__(self):
                return f"CAN(mode={board.made[-1][1]}, TEC=0, REC=0)"

        class CANID:
            def __init__(self, cid, extended=False):
                self.id, self.ext = cid, extended

        class CANFrame:
            def __init__(self, canid, data=b""):
                self.canid, self.data = canid, data

        class Poll:
            def register(self, stream, flags):
                assert stream is board.stdin

            def poll(self, ms):
                assert ms == 0, "the recorder must not wait: frames keep arriving"
                assert board.now < 60_000, "still running a minute after its last line"
                board.now += 1                       # what a pass of the loop costs here
                if board.lines and board.lines[0][0] <= board.now:
                    return [(board.stdin, 1)]
                return []

        class Stdin:
            def readline(self):
                at, text = board.lines.pop(0)
                if text == "!":
                    raise KeyboardInterrupt
                return text + "\n"

        class Buffer:
            def write(self, x):
                board.out += x.encode() if isinstance(x, str) else bytes(x)

        class Stdout:
            buffer = Buffer()

            def write(self, s):
                raise AssertionError("text output sends one character per USB packet: use sys.stdout.buffer")

        self.stdin, self.stdout = Stdin(), Stdout()
        self.modules = {
            "rp2": types.SimpleNamespace(CAN=CAN, CANFrame=CANFrame, CANID=CANID),
            "utime": types.SimpleNamespace(ticks_ms=lambda: board.now, ticks_diff=lambda a, b: a - b,
                                           ticks_add=lambda a, b: a + b),
            "ubinascii": types.SimpleNamespace(hexlify=binascii.hexlify),
            "uselect": types.SimpleNamespace(poll=Poll, POLLIN=1),
        }

    def run(self, monkeypatch):
        for name, mod in self.modules.items():
            monkeypatch.setitem(sys.modules, name, mod)
        monkeypatch.setattr(sys, "stdin", self.stdin)
        monkeypatch.setattr(sys, "stdout", self.stdout)
        code = cc.PICO_CODE.format(profile="BITRATE_500K_75", mode=self.mode, beacon=self.beacon,
                                   calls=cc.CALLS, quiet_ms=cc.QUIET_MS)
        try:
            exec(compile(code, "<recorder>", "exec"), {"__name__": "recorder"})
        finally:
            monkeypatch.undo()
        return self

    def text(self):
        return self.out.decode()

    def blocks(self):
        """(first record's number, the records) for each B line."""
        out = []
        for ln in self.text().splitlines():
            if ln.startswith("B "):
                _, first, hx = ln.split()
                data = bytes.fromhex(hx)
                assert len(data) % 19 == 0
                out.append((int(first), [data[i:i + 19] for i in range(0, len(data), 19)]))
        return out

    def last_count(self):
        return int([ln for ln in self.text().splitlines() if ln.startswith("S ")][-1].split()[1])


def test_every_record_goes_out_in_numbered_lines_then_offline(monkeypatch):
    sent = [(t // 3, rec(t)) for t in range(400)]          # a burst: 3 records a millisecond
    b = Board(sent, [(500, "END")]).run(monkeypatch)
    blocks = b.blocks()
    got = [r for _, rs in blocks for r in rs]
    assert got == [r for _, r in sent], "every record, once, in order, byte for byte"
    n = 0
    for first, rs in blocks:
        assert first == n, "each line says the number of its first record"
        assert len(rs) <= 13 * cc.CALLS
        n += len(rs)
    assert b.last_count() == 400
    assert b.made == [("500K_75", "LISTEN_ONLY", True), (None, "OFFLINE", False)]
    assert b.text().startswith("READY 1000000\n") and b.text().endswith("OFFLINE end\n")


def test_takes_many_records_a_line_when_they_wait(monkeypatch):
    """A full queue (128) goes out in one line rather than 10."""
    b = Board([(0, rec(i)) for i in range(128)], [(50, "END")]).run(monkeypatch)
    first, rs = b.blocks()[0]
    assert first == 0 and len(rs) == 128


def test_error_events_are_asked_for_in_every_mode(monkeypatch):
    """The CANPico keeps no error events unless asked (probed 2026-12-17): #9's 'errors 0'."""
    for mode in ("LISTEN_ONLY", "ACK_ONLY", "NORMAL"):
        b = Board(lines=[(5, "END")], mode=mode).run(monkeypatch)
        assert b.made[0] == ("500K_75", mode, True)


def test_goes_offline_by_itself_when_the_laptop_goes_quiet(monkeypatch):
    b = Board([(10, rec(1))], [(100, "K")]).run(monkeypatch)
    assert b.text().endswith("OFFLINE quiet\n") and b.made[-1][1] == "OFFLINE"
    assert cc.QUIET_MS <= b.now - 100 <= cc.QUIET_MS + 2
    assert b.last_count() == 1


def test_keepalives_hold_it_online(monkeypatch):
    keep = [(t, "K") for t in range(500, 6001, 500)]
    b = Board(lines=keep + [(6100, "END")]).run(monkeypatch)
    assert b.text().endswith("OFFLINE end\n") and b.now >= 6100


def test_ctrl_c_or_an_error_still_leaves_it_offline(monkeypatch):
    b = Board([(1, rec(1))], [(50, "!")]).run(monkeypatch)
    assert b.made[-1][1] == "OFFLINE" and b.text().endswith("S 1 CAN(mode=LISTEN_ONLY, TEC=0, REC=0)\nOFFLINE stopped\n")
    b = Board([(1, rec(1))], [(500, "END")], fail_recv=30)
    with pytest.raises(RuntimeError):
        b.run(monkeypatch)
    assert b.made[-1][1] == "OFFLINE" and b.text().endswith("OFFLINE error\n")


def test_status_about_once_a_second(monkeypatch):
    keep = [(t, "K") for t in range(100, 3001, 100)]
    b = Board([(t, rec(t)) for t in range(0, 3000, 7)], keep + [(3050, "END")]).run(monkeypatch)
    counts = [int(ln.split()[1]) for ln in b.text().splitlines() if ln.startswith("S ")]
    assert 3 <= len(counts) <= 5                    # 3 a second apart, and the last one
    assert counts == sorted(counts) and counts[-1] == len(range(0, 3000, 7))


def test_the_bench_beacon_sends_every_10_ms_and_only_with_room(monkeypatch):
    keep = [(t, "K") for t in range(100, 1001, 100)]
    b = Board(lines=keep + [(1000, "END")], mode="NORMAL", beacon=True).run(monkeypatch)
    assert 95 <= len(b.sent) <= 101
    assert {f.canid.id for _, f in b.sent} == {0x0CBB0001}
    b = Board(lines=keep + [(1000, "END")], mode="NORMAL", beacon=True, room=0).run(monkeypatch)
    assert b.sent == []
    b = Board(lines=keep + [(1000, "END")]).run(monkeypatch)
    assert b.sent == [], "listen-only never sends"
