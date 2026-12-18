"""The replayer's own code (canpico_replay.REPLAY_CODE), run here under CPython with stand-ins
for the CANPico's rp2, utime, ubinascii and uselect, and a clock the stand-ins move (#10, #11).

The frame records are read with the layout probed on the board (2026-12-16): CANFrame.from_bytes
takes 19-byte records; byte 0 bit 0 marks a remote frame; byte 1 is the DLC; bytes 7-10 are a
big-endian word whose bit 29 marks a 29-bit ID, bits 28-18 hold an 11-bit ID (or a 29-bit ID's
top 11 bits) and bits 17-0 the rest of a 29-bit ID; bytes 11-18 are the data.
"""
import binascii
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
from canpico import replayer  # noqa: E402
from canpico.files import Frame  # noqa: E402


def decode_record(rec):
    """(id, extended, remote, data) from one 19-byte record, by the probed layout."""
    assert len(rec) == 19
    word = int.from_bytes(rec[7:11], "big")
    ext = bool(word >> 29 & 1)
    cid = word & 0x1FFFFFFF if ext else word >> 18 & 0x7FF
    return cid, ext, bool(rec[0] & 1), bytes(rec[11:11 + (rec[1] & 0x0F)])


class Board:
    """The CANPico as the replayer sees it. lines: (ms, text) arriving over USB; text '!' is a
    Ctrl-C. room: free slots in the FIFO transmit queue. ack: whether queued frames get sent."""

    def __init__(self, lines, room=32, ack=True, fail_send=False, heard=(), guard=False, line_ms=0, write_ms=0,
                 us0=0):
        self.now = 0
        self.us0 = us0                        # utime.ticks_us() at board.now 0 (they wrap at 2**30)
        self.line_ms = line_ms                # what reading a line costs the board, ms
        self.write_ms = write_ms              # and writing one
        self.collected = 0                    # gc.collect() calls
        self.lines = list(lines)
        self.room, self.ack, self.fail_send = room, ack, fail_send
        self.heard = list(heard)              # (ms, record): frames from other nodes, as recv(as_bytes=True) gives
        self.guard, self.recv_calls = guard, 0
        self.modes, self.sent, self.events, self.out = [], [], 0, ""
        self.sent_at = []                     # board.now when each frame in sent was queued
        self.sent_profile = []                # and the controller's bitrate then
        self.now_modes = []                   # (board.now, profile, mode) at each CAN()
        board = self

        class CAN:
            BITRATE_500K_75, NORMAL, OFFLINE = "500K_75", "NORMAL", "OFFLINE"
            BITRATE_125K_75, BITRATE_250K_75, BITRATE_1M_75 = "125K_75", "250K_75", "1M_75"
            ACK_ONLY, LISTEN_ONLY = "ACK_ONLY", "LISTEN_ONLY"

            def __init__(self, profile=None, mode=None):
                board.modes.append((profile, mode))
                board.now_modes.append((board.now, profile, mode))

            def get_send_space(self, fifo=False):
                return board.room if fifo else 0          # the replayer must use the FIFO queue

            def send_frames(self, frames, fifo=False):
                assert fifo, "frames must keep their order: the FIFO queue"
                assert board.modes[-1][1] == "NORMAL", "a frame sent in " + str(board.modes[-1][1])
                if board.fail_send:
                    raise RuntimeError("SPI error")
                if len(frames) > board.room:
                    raise ValueError("insufficient room in the queues")
                board.sent += frames
                board.sent_at += [board.now] * len(frames)
                board.sent_profile += [board.modes[-1][0]] * len(frames)
                if board.ack:
                    board.events += len(frames)

            def recv_tx_events(self):
                n, board.events = board.events, 0
                return [(0, 0, 0)] * n

            def recv(self, as_bytes=False):
                assert as_bytes, "the guard reads records, not frame objects"
                board.recv_calls += 1
                due = [r for at, r in board.heard if at <= board.now][:13]     # 13 records a call at most
                for r in due:
                    board.heard.remove(next(x for x in board.heard if x[1] is r))
                return b"".join(due)

            def get_time_hz(self):
                return 1_000_000

            def __repr__(self):
                return f"CAN(mode={board.modes[-1][1]})"

        class CANFrame:
            @staticmethod
            def from_bytes(block):
                if not isinstance(block, bytes):
                    raise TypeError("block must be bytes")
                if len(block) % 19:
                    raise ValueError("not a multiple of the frame format")
                return [decode_record(block[i:i + 19]) for i in range(0, len(block), 19)]

        class Poll:
            def register(self, stream, flags):
                assert stream is board.stdin

            def poll(self, ms):
                assert board.now < 60_000, "still running a minute after its last line"
                if board.lines and board.lines[0][0] <= board.now + ms:
                    board.now = max(board.now, board.lines[0][0])
                    return [(board.stdin, 1)]
                board.now += ms
                return []

        class Stdin:
            def readline(self):
                at, text = board.lines.pop(0)
                board.now = max(board.now, at) + board.line_ms
                if text == "!":
                    raise KeyboardInterrupt
                return text + "\n"

        class Buffer:
            def write(self, b):
                assert isinstance(b, bytes)
                board.out += b.decode()
                board.now += board.write_ms

        class Stdout:
            buffer = Buffer()

            def write(self, s):
                board.out += s
                board.now += board.write_ms

        self.stdin, self.stdout = Stdin(), Stdout()
        self.modules = {
            "rp2": types.SimpleNamespace(CAN=CAN, CANFrame=CANFrame),
            "utime": types.SimpleNamespace(ticks_ms=lambda: board.now, ticks_diff=lambda a, b: a - b,
                                           ticks_us=lambda: (board.us0 + board.now * 1000) % (1 << 30),
                                           ticks_add=lambda a, b: a + b,
                                           sleep_ms=lambda ms: setattr(board, "now", board.now + ms)),
            "ubinascii": types.SimpleNamespace(unhexlify=binascii.unhexlify, hexlify=binascii.hexlify),
            "gc": types.SimpleNamespace(collect=lambda: setattr(board, "collected", board.collected + 1)),
            "uselect": types.SimpleNamespace(poll=Poll, POLLIN=1),
        }

    def run(self, monkeypatch, code=None):
        """Run the replayer (or code, another program) until it ends."""
        for name, mod in self.modules.items():
            monkeypatch.setitem(sys.modules, name, mod)
        monkeypatch.setattr(sys, "stdin", self.stdin)
        monkeypatch.setattr(sys, "stdout", self.stdout)
        code = code or replayer.code("BITRATE_500K_75", self.guard)
        try:
            exec(compile(code, "<replayer>", "exec"), {"__name__": "replayer"})
        finally:
            monkeypatch.undo()
        return self

    def status(self):
        """The last S line's numbers: queued, sent, skipped, bad."""
        last = [ln for ln in self.out.splitlines() if ln.startswith("S ")][-1]
        return tuple(int(x) for x in last.split()[1:5])


FRAMES = [Frame(0, 0x123, False, False, b"\x01\x02"), Frame(0, 0x0CBB0001, True, False, bytes(range(8))),
          Frame(0, 0x7FF, False, False, b""), Frame(0, 0x1FFFFFFF, True, False, b"\xff" * 8),
          Frame(0, 0x000, False, False, b"\x00")]


def b_lines(frames, at=0):
    return [(at, ln) for ln in replayer.lines_for(frames).decode().splitlines()]


def test_records_match_the_boards_layout():
    for f in FRAMES:
        rec = replayer.record_for(f)
        assert decode_record(rec) == (f.id, f.ext, False, f.data)
        assert rec[2:7] == bytes(5)


def test_lines_hold_at_most_per_line_frames():
    many = [Frame(0, i, False, False, bytes([i])) for i in range(replayer.PER_LINE * 2 + 3)]
    lines = replayer.lines_for(many).decode().splitlines()
    assert [len(ln) for ln in lines] == [2 + 38 * replayer.PER_LINE] * 2 + [2 + 38 * 3]
    assert all(ln.startswith("B ") for ln in lines)


def test_sends_every_frame_in_order_then_goes_offline(monkeypatch):
    b = Board(b_lines(FRAMES) + [(10, "END")]).run(monkeypatch)
    assert b.sent == [(f.id, f.ext, False, f.data) for f in FRAMES]
    assert b.modes == [("500K_75", "NORMAL"), (None, "OFFLINE")]
    assert b.out.startswith("READY\n") and b.out.endswith("OFFLINE end\n")
    assert b.status() == (5, 5, 0, 0)


def test_goes_offline_by_itself_when_the_laptop_goes_quiet(monkeypatch):
    """#10, #11: the laptop side crashed or was killed; nothing more arrives."""
    b = Board(b_lines(FRAMES[:2], at=100)).run(monkeypatch)
    assert b.out.endswith("OFFLINE quiet\n") and b.modes[-1] == (None, "OFFLINE")
    assert replayer.QUIET_MS <= b.now - 100 < replayer.QUIET_MS + 100
    assert b.status()[:2] == (2, 2)


def test_keepalives_hold_it_online(monkeypatch):
    keep = [(t, "K") for t in range(500, 6001, 500)]
    b = Board(b_lines(FRAMES[:1]) + keep + [(6100, "END")]).run(monkeypatch)
    assert b.out.endswith("OFFLINE end\n") and b.now >= 6100


def test_never_waits_on_a_full_queue(monkeypatch):
    b = Board(b_lines(FRAMES) + [(10, "END")], room=3).run(monkeypatch)
    assert b.sent == [(f.id, f.ext, False, f.data) for f in FRAMES[:3]]
    assert b.status() == (3, 3, 2, 0)


def test_counts_only_acknowledged_frames_as_sent(monkeypatch):
    b = Board(b_lines(FRAMES) + [(10, "END")], ack=False).run(monkeypatch)
    assert b.status() == (5, 0, 0, 0) and b.modes[-1] == (None, "OFFLINE")


def test_a_damaged_line_is_counted_and_skipped(monkeypatch):
    lines = [(0, "B 0102"), (1, "B zz")] + b_lines(FRAMES[:1], at=2) + [(3, "\n"), (10, "END")]
    b = Board(lines).run(monkeypatch)
    assert b.status() == (1, 1, 0, 2) and len(b.sent) == 1


def test_ctrl_c_or_an_error_still_leaves_it_offline(monkeypatch):
    b = Board(b_lines(FRAMES[:1]) + [(50, "!")])
    with pytest.raises(KeyboardInterrupt):
        b.run(monkeypatch)
    assert b.modes[-1] == (None, "OFFLINE") and b.out.endswith("OFFLINE end\n")
    b = Board(b_lines(FRAMES[:1]), fail_send=True)
    with pytest.raises(RuntimeError):
        b.run(monkeypatch)
    assert b.modes[-1] == (None, "OFFLINE") and b.out.endswith("OFFLINE end\n")


def test_status_every_half_second(monkeypatch):
    keep = [(t, "K") for t in range(100, 2001, 100)]
    b = Board(keep + [(2050, "END")]).run(monkeypatch)
    assert 4 <= sum(ln.startswith("S ") for ln in b.out.splitlines()) <= 6


def received(cid, ext, kind=1):
    """A record as recv(as_bytes=True) gives it: type, timestamp, DLC, filter, ID word, data."""
    word = (1 << 29 | cid) if ext else cid << 18
    return bytes([kind]) + bytes(4) + bytes([8, 0]) + word.to_bytes(4, "big") + bytes(8)


@pytest.mark.parametrize("cid, ext", [(0x0CBB0001, True), (0x0CBE0111, True), (0x32E, False), (0x32E, True)])
def test_the_guard_goes_offline_on_the_ecus_traffic(monkeypatch, cid, ext):
    """#24: the app's car guard, on the board: offline at once, before the next line is taken."""
    b = Board(b_lines(FRAMES) + [(500, "K"), (1000, "K"), (1500, "END")], heard=[(300, received(cid, ext))],
              guard=True).run(monkeypatch)
    assert b.out.rstrip().endswith("OFFLINE ecu") and b.modes[-1][1] == "OFFLINE"
    assert b.now < 520 and len(b.lines) >= 2


@pytest.mark.parametrize("cid, ext, kind", [(0x123, False, 1), (0x7DF, False, 1), (0x0CBE1101, True, 1),
                                            (0x32F, False, 1), (0x0CBB0001, True, 3)])
def test_the_guard_lets_other_traffic_pass(monkeypatch, cid, ext, kind):
    """Other IDs, the requests, and error records don't stop it."""
    b = Board(b_lines(FRAMES) + [(500, "K"), (1000, "END")], heard=[(300, received(cid, ext, kind))],
              guard=True).run(monkeypatch)
    assert b.out.rstrip().endswith("OFFLINE end") and b.recv_calls > 0 and len(b.sent) == len(FRAMES)


def test_without_the_guard_it_never_reads(monkeypatch):
    """./replay as before: nothing received is read, so nothing stops it."""
    b = Board(b_lines(FRAMES) + [(1000, "END")], heard=[(300, received(0x0CBB0001, True))]).run(monkeypatch)
    assert b.out.rstrip().endswith("OFFLINE end") and b.recv_calls == 0


def test_the_guard_reads_past_a_busy_bus(monkeypatch):
    """recv gives 13 records a call: 30 other frames then the broadcast, all due at once, are read
    within one pass, before the next line."""
    heard = [(300, received(0x123 + i, False)) for i in range(30)] + [(300, received(0x0CBB0001, True))]
    b = Board(b_lines(FRAMES) + [(320, "K"), (1000, "END")], heard=heard, guard=True).run(monkeypatch)
    assert b.out.rstrip().endswith("OFFLINE ecu") and len(b.lines) == 2
