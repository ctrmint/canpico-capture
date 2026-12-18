"""The flood (CAP-17, #30): its own program, run here under CPython with a stand-in board whose
bus takes frames from a 32-frame queue at a set rate, and the laptop side against a fake port.

Made-up frames only, on bench IDs."""
import binascii
import os
import random
import re
import sys
import time
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
from canpico import board, ecu, flood  # noqa: E402
from canpico.flood import Plan  # noqa: E402
from canpico.stopping import Stop  # noqa: E402
from test_replay_board import decode_record  # noqa: E402

ROOT = Path(__file__).parents[1]


# The board's own program.

class Bus:
    """The CANPico as the flood sees it, on a bus that takes one frame every 1e6 / bus_fps µs
    from its 32-frame FIFO queue. Each pass of the program's loop costs pass_us. lines: (ms, text)
    arriving over USB; '!' is a Ctrl-C. ack: whether anything acknowledges (if not, the first
    frame is resent for ever and nothing more goes)."""

    def __init__(self, lines, bus_fps=3500, pass_us=150, ack=True, heard=(), seed=1):
        self.us = 0
        self.lines = list(lines)
        self.bus_fps, self.pass_us, self.ack = bus_fps, pass_us, ack
        self.heard = list(heard)              # (ms, record): frames from other nodes
        self.queue, self.free_at = [], 0      # frames waiting; when the bus can start the next
        self.sent, self.events = [], b""      # (frame, µs it went out); events not yet read
        self.queued_at = []                   # µs each frame was queued
        self.modes, self.out = [], ""
        self.rng = random.Random(seed)
        bus = self

        class CAN:
            BITRATE_500K_75, NORMAL, OFFLINE = "500K_75", "NORMAL", "OFFLINE"

            def __init__(self, profile=None, mode=None):
                bus.modes.append((profile, mode))

            def get_send_space(self, fifo=False):
                assert fifo, "the flood keeps its frames in order: the FIFO queue"
                bus.drain()
                return 32 - len(bus.queue)

            def send_frames(self, frames, fifo=False):
                assert fifo
                bus.drain()
                if len(frames) > 32 - len(bus.queue):
                    raise ValueError("insufficient room in the queues")
                bus.queue += frames
                bus.queued_at += [bus.us] * len(frames)

            def recv_tx_events(self, as_bytes=False):
                assert as_bytes, "the flood reads transmit events as bytes"
                bus.drain()
                b, bus.events = bus.events, b""
                return b

            def recv(self, as_bytes=False):
                assert as_bytes
                due = [r for at, r in bus.heard if at * 1000 <= bus.us][:13]
                for r in due:
                    bus.heard.remove(next(x for x in bus.heard if x[1] is r))
                return b"".join(due)

            def get_time(self):
                return (bus.us + 7_000_000) & 0xFFFFFFFF      # the controller's clock: not the board's

            def __repr__(self):
                return f"CAN(mode={bus.modes[-1][1]}, TEC=0, REC=0)"

        class CANFrame:
            @staticmethod
            def from_bytes(block):
                assert isinstance(block, bytes) and len(block) % 19 == 0
                return [decode_record(block[i:i + 19]) for i in range(0, len(block), 19)]

        class Poll:
            def register(self, stream, flags):
                pass

            def poll(self, ms):
                assert bus.us < 120_000_000, "still running two minutes in"
                bus.us += bus.pass_us                # a pass of the loop
                if bus.lines and bus.lines[0][0] * 1000 <= bus.us + ms * 1000:
                    bus.us = max(bus.us, bus.lines[0][0] * 1000)
                    return [(None, 1)]
                bus.us += ms * 1000
                return []

        class Stdin:
            def readline(self):
                at, text = bus.lines.pop(0)
                if text == "!":
                    raise KeyboardInterrupt
                return text + "\n"

        class Out:
            def write(self, b):
                assert isinstance(b, bytes), "status goes out as bytes: stdout.buffer"
                bus.out += b.decode()

        self.stdin = Stdin()
        self.stdout = types.SimpleNamespace(buffer=Out(), write=lambda s: pytest.fail("text stdout is slow"))
        self.modules = {
            "rp2": types.SimpleNamespace(CAN=CAN, CANFrame=CANFrame),
            "utime": types.SimpleNamespace(ticks_ms=lambda: bus.us // 1000, ticks_diff=lambda a, b: a - b,
                                           ticks_add=lambda a, b: a + b,
                                           sleep_ms=lambda ms: setattr(bus, "us", bus.us + ms * 1000)),
            "uselect": types.SimpleNamespace(poll=Poll, POLLIN=1),
            "ubinascii": types.SimpleNamespace(hexlify=binascii.hexlify),
            "uos": types.SimpleNamespace(urandom=lambda n: bytes(self.rng.getrandbits(8) for _ in range(n))),
            "micropython": types.SimpleNamespace(viper=lambda f: f, native=lambda f: f),
        }

    def drain(self):
        """Frames the bus has taken by now."""
        if not self.ack or self.modes[-1][1] != "NORMAL":
            return
        per = 1_000_000 / self.bus_fps
        while self.queue:
            start = max(self.free_at, self.queued_at[len(self.sent)])
            if start + per > self.us:
                break
            self.free_at = start + per
            f = self.queue.pop(0)
            t = int(self.free_at)
            self.sent.append((f, t))
            self.events += bytes(5) + ((t + 7_000_000) & 0xFFFFFFFF).to_bytes(4, "big")

    def run(self, monkeypatch, code):
        for name, mod in self.modules.items():
            monkeypatch.setitem(sys.modules, name, mod)
        monkeypatch.setattr(sys, "stdin", self.stdin)
        monkeypatch.setattr(sys, "stdout", self.stdout)
        try:
            exec(compile(code, "<flood>", "exec"), {"__name__": "flood", "ptr8": "ptr8"})  # viper's pointer type
        finally:
            monkeypatch.undo()
        return self

    def samples(self):
        state = {}
        flood.parse_status(self.out, state)
        return state.get("samples", []), state

    def ids(self):
        return [f[0] for f, _ in self.sent]

    def datas(self):
        return [f[3] for f, _ in self.sent]


BENCH = Plan(0x18FF0001, lead=b"\x21")


def keepalives(until_ms, every=400, end=True):
    return [(t, "K") for t in range(every, until_ms, every)] + ([(until_ms, "END")] if end else [])


def run_board(monkeypatch, plan=BENCH, lines=None, guard=False, code=None, **kw):
    return Bus(keepalives(2000) if lines is None else lines, **kw).run(
        monkeypatch, code or flood.code(plan, "BITRATE_500K_75", guard))


def test_as_fast_as_the_bus_takes_them(monkeypatch):
    b = run_board(monkeypatch)
    samples, state = b.samples()
    assert b.out.startswith("READY 32\n") and b.out.endswith("OFFLINE end\n")
    assert b.modes == [("500K_75", "NORMAL"), (None, "OFFLINE")]
    assert 3500 * 2 * 0.97 <= len(b.sent) <= 3500 * 2 + 32         # the bus never idles; the queue drains at END
    assert state["skipped"] == 0 and state["sent"] == len(b.sent) and state["rate"] == 0
    assert flood.reached(samples) == pytest.approx(3500, rel=0.01)  # measured from its own transmit times
    gaps = [b2 - a for (_, a), (_, b2) in zip(b.sent, b.sent[1:])]
    assert max(gaps) <= 1_000_000 / 3500 + 1
    lines = [ln.split() for ln in b.out.splitlines() if ln.startswith("S ")][1:-1]     # mid-run
    waiting = [int(p[3]) - int(p[4]) for p in lines]               # queued - sent: from transmit events
    assert lines and all(16 <= w <= 32 for w in waiting), waiting  # the queue kept fed


def test_a_set_rate(monkeypatch):
    b = run_board(monkeypatch, Plan(0x18FF0001, lead=b"\x21", rate=1000))
    samples, state = b.samples()
    assert 1990 <= len(b.sent) <= 2010 and state["skipped"] == 0
    assert flood.reached(samples) == pytest.approx(1000, rel=0.02)


def test_more_than_the_bus_takes_is_skipped(monkeypatch):
    b = run_board(monkeypatch, Plan(0x18FF0001, lead=b"\x21", rate=5000))
    samples, state = b.samples()
    assert 6800 <= len(b.sent) <= 7032 and state["made"] == pytest.approx(10000, abs=60)
    assert state["skipped"] == state["made"] - state["queued"] > 2900
    assert flood.reached(samples) == pytest.approx(3500, rel=0.01)


def test_a_new_rate_and_its_own_status_line(monkeypatch):
    lines = [(400, "K"), (800, "R 2000"), (1200, "K"), (1600, "END")]
    b = run_board(monkeypatch, Plan(0x18FF0001, lead=b"\x21", rate=500), lines=lines)
    samples, _ = b.samples()
    first = next(i for i, s in enumerate(samples) if s[3] == 2000)
    assert abs(samples[first][0] - 800) <= 1                           # at once, at the change
    at = [t for _, t in b.sent]
    assert sum(1 for t in at if t < 800_000) == pytest.approx(400, abs=3)
    assert sum(1 for t in at if 800_000 <= t < 1_600_000) == pytest.approx(1600, abs=5)


def test_bursts(monkeypatch):
    b = run_board(monkeypatch, Plan(0x123, ext=False, lead=b"\xa5", burst=20, every=50),
                  lines=keepalives(1000), bus_fps=4000)
    assert len(b.queued_at) == 20 * 20
    starts = sorted(set(b.queued_at))
    assert [round(t / 1000) for t in starts] == list(range(0, 1000, 50))
    assert all(b.queued_at.count(t) == 20 for t in starts)            # 20 back to back, then a gap


def test_a_range_in_turn_and_11_bit_ids(monkeypatch):
    b = run_board(monkeypatch, Plan(0x100, 0x103, ext=False, pick="range", lead=b"\x21", rate=400))
    assert b.ids()[:9] == [0x100, 0x101, 0x102, 0x103, 0x100, 0x101, 0x102, 0x103, 0x100]
    assert all(f[1] is False for f, _ in b.sent)


def test_random_ids_stay_in_their_range(monkeypatch):
    b = run_board(monkeypatch, Plan(0x18FF0000, 0x18FF00FF, pick="random", lead=b"\x21", rate=1000))
    ids = b.ids()
    assert all(0x18FF0000 <= i <= 0x18FF00FF for i in ids) and len(set(ids)) > 200
    assert all(f[1] is True for f, _ in b.sent)


@pytest.mark.parametrize("pick", ["range", "random"])
def test_the_request_id_is_skipped(monkeypatch, pick):
    b = run_board(monkeypatch, Plan(ecu.REQUEST_ID - 1, ecu.REQUEST_ID + 1, pick=pick, lead=b"\x21", rate=1500))
    ids = b.ids()
    assert len(ids) > 2000 and ecu.REQUEST_ID not in ids
    assert set(ids) == {ecu.REQUEST_ID - 1, ecu.REQUEST_ID + 1}


def test_the_board_refuses_the_request_id_alone(monkeypatch):
    """Even with the laptop's check bypassed, nothing goes on 0x0CBE1101."""
    plan = Plan(ecu.REQUEST_ID, lead=b"\x21")
    code = flood.CODE.format(profile="BITRATE_500K_75", ext=True, lo=plan.lo, hi=plan.lo, pick=0, dlc=8,
                             lead=repr(b"\x21"), fill=0, burst=0, every=0, n=flood.BATCH, rate=0, guard=False,
                             quiet_ms=board.QUIET_MS)
    b = run_board(monkeypatch, code=code)
    assert b.sent == [] and b.queued_at == [] and b.out.endswith("OFFLINE refused\n")


def test_the_data(monkeypatch):
    fixed = run_board(monkeypatch, Plan(0x123, ext=False, lead=b"\x21\x11", dlc=4, rate=200))
    assert set(fixed.datas()) == {b"\x21\x11\x00\x00"}
    counter = run_board(monkeypatch, Plan(0x123, ext=False, lead=b"\x21", fill="counter", rate=1000))
    d = counter.datas()
    assert all(x[0] == 0x21 and len(x) == 8 for x in d)               # byte 0 kept: no row number
    assert [int.from_bytes(x[1:], "big") for x in d[:300]] == list(range(1, 301))
    rnd = run_board(monkeypatch, Plan(0x123, ext=False, lead=b"\x21\x00", dlc=6, fill="random", rate=1000))
    d = rnd.datas()
    assert all(x[:2] == b"\x21\x00" and len(x) == 6 for x in d) and len({x[2:] for x in d}) > 1900
    empty = run_board(monkeypatch, Plan(0x123, ext=False, dlc=0, rate=100))
    assert set(empty.datas()) == {b""}
    short = run_board(monkeypatch, Plan(0x123, ext=False, lead=b"\x21", dlc=2, fill="counter", rate=1000))
    assert [x[1] for x in short.datas()[:300]] == [n & 255 for n in range(1, 301)]     # round again after 255


def test_a_counter_goes_round_after_2_to_the_30(monkeypatch):
    code = flood.code(Plan(0x123, ext=False, lead=b"\x21", fill="counter", rate=200)).replace(
        "\ncnt = 0\n", "\ncnt = %d\n" % (2 ** 30 - 3))
    d = run_board(monkeypatch, code=code).datas()
    assert [int.from_bytes(x[1:], "big") for x in d[:5]] == [2 ** 30 - 2, 2 ** 30 - 1, 0, 1, 2]


@pytest.mark.parametrize("cid, ext", [(ecu.BROADCAST_ID, True), (ecu.REPLY_ID, True), (0x32E, False), (0x32E, True)])
def test_the_ecus_traffic_takes_it_offline(monkeypatch, cid, ext):
    from test_simulator import heard
    b = run_board(monkeypatch, guard=True, heard=[(300, heard(0x123, False, b"\x01", 0)),
                                                   (700, heard(cid, ext, bytes(8), 0))])
    assert b.out.endswith("OFFLINE ecu\n") and b.modes[-1] == (None, "OFFLINE")
    assert max(t for _, t in b.sent) < 700_000 + 32 * 1_000_000 / 3500 + 1   # nothing queued after it


def test_without_the_guard_other_traffic_is_ignored(monkeypatch):
    from test_simulator import heard
    b = run_board(monkeypatch, heard=[(300, heard(ecu.BROADCAST_ID, True, bytes(8), 0))])
    assert b.out.endswith("OFFLINE end\n")


def test_it_goes_offline_by_itself(monkeypatch):
    b = run_board(monkeypatch, lines=[(300, "K")])
    assert b.out.endswith("OFFLINE quiet\n") and b.modes[-1] == (None, "OFFLINE")
    assert board.QUIET_MS <= b.us / 1000 - 300 < board.QUIET_MS + 50


def test_ctrl_c_still_leaves_it_offline(monkeypatch):
    b = Bus([(300, "!")])
    with pytest.raises(KeyboardInterrupt):
        b.run(monkeypatch, flood.code(BENCH))
    assert b.modes[-1] == (None, "OFFLINE") and b.out.endswith("OFFLINE end\n")


def test_nothing_acknowledging(monkeypatch):
    b = run_board(monkeypatch, Plan(0x18FF0001, lead=b"\x21", rate=1000), ack=False)
    _, state = b.samples()
    assert state["sent"] == 0 and state["queued"] == 32 and state["skipped"] > 1900


def test_status_lines(monkeypatch):
    b = run_board(monkeypatch)
    lines = [ln for ln in b.out.splitlines() if ln.startswith("S ")]
    assert lines[0].startswith("S 0 0 0 0 0 7000000 0 CAN(")          # at the start: the controller's clock
    assert 4 <= len(lines) <= 7 and all(len(ln.split(" ", 8)) == 9 for ln in lines)


# The laptop side's helpers.

def test_plans_are_checked():
    ok = [Plan(0x18FF0001), Plan(0x7FF, ext=False), Plan(0x100, 0x1FF, ext=False, pick="range"),
          Plan(0, 0x1FFFFFFF, pick="random", fill="random"), Plan(0x123, ext=False, dlc=0),
          Plan(0x123, ext=False, burst=32, every=1), Plan(0x123, ext=False, rate=flood.MAX_RATE)]
    for p in ok:
        p.check()
    bad = [(Plan(0x800, ext=False), "11 bits"), (Plan(0x20000000), "29 bits"),
           (Plan(0x100, 0x101, ext=False), "One ID"), (Plan(0x101, 0x100, ext=False, pick="range"), "A range"),
           (Plan(ecu.REQUEST_ID), "No flood on 0x0CBE1101"), (Plan(0x123, dlc=9), "0 to 8"),
           (Plan(0x123, lead=b"\x00\x01", dlc=1), "More leading bytes"),
           (Plan(0x123, lead=bytes(8), fill="counter"), "No bytes left"),
           (Plan(0x123, rate=flood.MAX_RATE + 1), "at most"), (Plan(0x123, burst=33, every=10), "1 to 32"),
           (Plan(0x123, burst=5), "every 1 to"), (Plan(0x123, burst=5, every=10, rate=100), "not both"),
           (Plan(0x123, pick="all"), "IDs:"), (Plan(0x123, fill="ramp"), "Data:")]
    for p, says in bad:
        with pytest.raises(flood.Invalid, match=re.escape(says)):
            p.check()
    with pytest.raises(flood.Invalid):
        flood.code(Plan(ecu.REQUEST_ID))


def test_descriptions():
    assert BENCH.describe() == "18FF0001, 8 bytes: 21, as fast as the bus takes them"
    p = Plan(ecu.REQUEST_ID - 1, ecu.REQUEST_ID + 1, pick="random", lead=b"\x21\x00", dlc=6, fill="counter",
             rate=2000)
    assert p.describe() == ("0CBE1100 to 0CBE1102 at random, skipping 0CBE1101, 6 bytes: 21 00, then a counter, "
                            "2,000 a second")
    assert Plan(0x123, ext=False, burst=20, every=50).describe() == "123, 8 bytes of zeros, bursts of 20 every 50 ms"


def test_rates_and_loads():
    assert flood.max_rate(BENCH) == 500000 // 131 == 3816            # 29-bit, 8 bytes, no stuff bits
    assert flood.max_rate(Plan(0x123, ext=False)) == 500000 // 111
    assert flood.rate_for_load(50, BENCH) == round(0.5 * 500000 / 131)
    assert flood.load_for(1908, BENCH) == pytest.approx(49.99, abs=0.02)
    assert flood.ramp_rates(500, 2000, 500) == [500, 1000, 1500, 2000]
    assert flood.ramp_rates(500, 1900, 500) == [500, 1000, 1500]
    for bad in [(0, 100, 10), (100, 50, 10), (100, 200, 0), (1, 10_000, 1)]:
        with pytest.raises(flood.Invalid):
            flood.ramp_rates(*bad)


def test_the_rate_reached_at_the_last_rate_set():
    s = [(0, 0, 100, 1000, 0), (500, 500, 500_100, 1000, 0), (1000, 1000, 1_000_100, 1000, 0),
         (1000, 1000, 1_000_100, 3000, 0), (1500, 2500, 1_500_100, 3000, 0), (2000, 4000, 2_000_100, 3000, 0)]
    assert flood.last_rate(s) == s[3:] and flood.reached(flood.last_rate(s)) == pytest.approx(3000)
    assert flood.last_rate(s[:3]) == s[:3] and flood.last_rate([]) == []


def test_the_wire_rate_from_samples():
    s = [(0, 0, 0, 0, 0), (500, 1000, 1_000_000, 0, 0), (1000, 3000, 2_000_000, 0, 0)]
    assert flood.reached(s) == pytest.approx(2000)                     # from the first frame sent
    assert flood.wire_rate((0, 10, 0xFFFFFF00, 0, 0), (1, 20, 0x00000100, 0, 0)) == pytest.approx(10e6 / 0x200)
    assert flood.reached(s[:2]) is None and flood.wire_rate(s[1], s[1]) is None


# The laptop side against a fake port.

class FakeFlood:
    """A serial port that behaves like the CANPico running the flood: frames go at the set rate
    up to bus_fps a second (as fast as the bus takes them with no rate), the rest are skipped;
    with acked False, none go. It goes offline by itself after offline_after lines."""
    last = None
    bus_fps = 3000
    acked = True
    offline_after = None
    heard = b""            # H and X lines (canpico/boundary.py) it says once it's running

    def __init__(self, *args, **kwargs):
        self.written, self.out, self.partial = b"", b"", b""
        self.running = self.closed = False
        self.rates, self.lines = [], 0
        self.r, self.w = os.pipe()
        os.set_blocking(self.r, False)
        self.out_waiting = 0
        self.made = self.sent = self.skipped = 0.0
        FakeFlood.last = self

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

    def _advance(self):
        now = time.monotonic()
        dt, self.t = now - self.t, now
        want = (self.burst * 1000 / self.every if self.burst else self.rate or self.bus_fps) * dt
        self.made += want
        if FakeFlood.acked:
            took = min(want, self.bus_fps * dt)
            self.sent += took
            self.skipped += want - took
        else:
            self.skipped += want

    def _status(self):
        self._advance()
        sent = int(self.sent)
        queued = sent + (32 if not FakeFlood.acked else 0)
        lt = int((self.t - self.t0) * 1e6) + 5_000_000       # the controller's clock
        return (f"S {int((self.t - self.t0) * 1000)} {int(self.made)} {queued} {sent} {int(self.skipped)} {lt} "
                f"{self.rate} CAN(mode=CAN_MODE_NORMAL, TEC=0, REC=0)\n").encode()

    @property
    def in_waiting(self):
        self._pump()
        if self.running and time.monotonic() - getattr(self, "shown", 0) > 0.5:
            self.shown = time.monotonic()
            self.out += self._status()
        return len(self.out)

    def read(self, n=1):
        self._pump()
        b, self.out = self.out[:n], self.out[n:]
        return b

    def write(self, b):
        self._pump()
        self._take(b)
        return len(b)

    def _take(self, b):
        self.written += b
        if not self.running:
            if b.endswith(b"\x04"):
                code = self.written.decode()
                self.rate = int(re.search(r"\nrate = (\d+)\n", code).group(1))
                self.burst = int(re.search(r"\nBURST = (\d+)\n", code).group(1))
                self.every = int(re.search(r"\nEVERY = (\d+)\n", code).group(1))
                self.guard = "\nguard = True\n" in code
                self.running, self.t0 = True, time.monotonic()
                self.t = self.t0
                self.out += b"READY 32\n" + self._status() + FakeFlood.heard
            return
        if b in (b"\x03", b"\x02"):
            return
        self.partial += b
        *lines, self.partial = self.partial.split(b"\n")
        for line in lines:
            text = line.decode()
            self.lines += 1
            if text.startswith("R "):
                self._advance()
                self.rate = int(text[2:])
                self.rates.append(self.rate)
                self.out += self._status()
            elif text == "END":
                self.out += self._status() + b"OFFLINE end\n"
                self.running = False
            if FakeFlood.offline_after and self.lines == FakeFlood.offline_after[0]:
                self.out += self._status() + b"OFFLINE %s\n" % FakeFlood.offline_after[1].encode()
                self.running = False

    def close(self):
        if not self.closed:
            os.close(self.r)
            os.close(self.w)
        self.closed = True


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(board.serial, "Serial", FakeFlood)
    monkeypatch.setattr(board.time, "sleep", lambda s: None)
    monkeypatch.setattr(board, "END_WAIT", 0.2)
    FakeFlood.acked, FakeFlood.offline_after, FakeFlood.last, FakeFlood.bus_fps = True, None, None, 3000
    yield FakeFlood
    FakeFlood.offline_after = None


def test_a_flood_as_fast_as_the_bus_takes_them(fake):
    events = []
    r = flood.flood("x", BENCH, seconds=1.6, on_event=events.append)
    assert r.offline and not r.failed and r.why is None
    assert isinstance(events[0], flood.Started) and events[0].queue == 32 and events[0].plan == BENCH
    p = [e for e in events if isinstance(e, flood.Progress)]
    assert p and p[-1].reached == pytest.approx(3000, rel=0.05) and p[-1].load == pytest.approx(78.6, abs=4)
    assert r.reached == pytest.approx(3000, rel=0.05) and r.state["sent"] > 4000 and r.state["skipped"] == 0
    w = fake.last.written
    assert b"\nEXT = True\n" in w and b"\nLO = %d\n" % 0x18FF0001 in w and b"\nrate = 0\n" in w and b"\nguard = False\n" in w
    assert w.endswith(b"END\n") or b"END\n" in w


def test_a_ramp(fake):
    events = []
    r = flood.flood("x", BENCH, ramp=[1000, 2000, 4000], step_seconds=0.8, on_event=events.append)
    assert fake.last.rates == [2000, 4000] and b"\nrate = 1000\n" in fake.last.written
    steps = [e for e in events if isinstance(e, flood.StepEnded)]
    assert steps == r.steps and [s.rate for s in steps] == [1000, 2000, 4000]
    assert steps[0].reached == pytest.approx(1000, rel=0.1) and steps[1].reached == pytest.approx(2000, rel=0.1)
    assert steps[2].reached == pytest.approx(3000, rel=0.1) and steps[2].skipped > 500    # the bus's limit
    assert steps[0].skipped == 0 and steps[0].sent == pytest.approx(800, rel=0.15)


def test_a_new_rate_while_it_runs(fake):
    stop = Stop()
    f = flood.Flood("x", Plan(0x18FF0001, lead=b"\x21", rate=500), stop=stop)
    import threading
    threading.Timer(0.3, lambda: f.set_rate(1500)).start()
    threading.Timer(1.0, stop.request).start()
    r = f.run()
    assert fake.last.rates == [1500] and r.why == "Stopped" and not r.failed
    assert r.reached == pytest.approx(1500, rel=0.1)                   # at the last rate set, not the average
    with pytest.raises(flood.Invalid):
        f.set_rate(0)


@pytest.mark.parametrize("why, says", [("ecu", "the ECU's traffic is on the bus"), ("quiet", "went offline by itself"),
                                       ("refused", "no flood on 0x0CBE1101")])
def test_the_board_going_offline_stops_it(fake, why, says):
    FakeFlood.offline_after = (2, why)
    r = flood.flood("x", BENCH, seconds=10)
    assert r.failed and says in r.why and r.state["offline"] == why


def test_nothing_acknowledging_stops_it(fake):
    FakeFlood.acked = False
    r = flood.flood("x", Plan(0x18FF0001, lead=b"\x21", rate=1000), seconds=10, no_ack=0.8)
    assert r.failed and "acknowledged a frame for 0.8 s" in r.why and r.elapsed < 3


def test_the_guard_flag_reaches_the_board(fake):
    flood.flood("x", BENCH, seconds=0.2, guard=True)
    assert b"\nguard = True\n" in fake.last.written


# The command line.

import canpico_flood  # noqa: E402


def test_the_cli_refuses_without_bench(monkeypatch, capsys):
    opened = []
    monkeypatch.setattr(canpico_flood, "find_port", lambda: opened.append("find") or "/dev/x")
    with pytest.raises(SystemExit) as e:
        canpico_flood.main(["--id", "18FF0001", "--max", "--seconds", "1"])
    assert "--bench" in str(e.value) and opened == []


@pytest.mark.parametrize("args, says", [
    (["--id", "0CBE1101", "--max"], "No flood on 0x0CBE1101"),
    (["--id", "123", "--data", "zz", "--max"], "Not hex"),
    (["--id", "123", "--rate", "10", "--max"], "not allowed with"),
    (["--id", "123", "--ramp", "100:50:10"], "A ramp"),
    (["--ids", "200-100", "--max"], "A range"),
    (["--id", "123"], "one of the arguments"),
    (["--id", "123", "--burst", "40", "--every", "10"], "1 to 32"),
])
def test_the_cli_refuses_bad_settings(fake, capsys, args, says):
    with pytest.raises(SystemExit) as e:
        canpico_flood.main(["--bench", "--port", "x", *args])
    assert says in str(e.value) or says in capsys.readouterr().err
    assert FakeFlood.last is None


def test_the_cli_floods_and_says_what_it_reached(fake, capsys):
    canpico_flood.main(["--bench", "--port", "x", "--id", "18FF0001", "--data", "21", "--fill", "counter",
                        "--rate", "2000", "--seconds", "1.2"])
    out = capsys.readouterr().out
    assert "BENCH ONLY" in out and "18FF0001, 8 bytes: 21, then a counter, 2,000 a second" in out
    assert re.search(r"reached about 2,0\d\d a second", out) or re.search(r"reached about 1,9\d\d a second", out)
    assert "The CANPico is offline." in out
    w = FakeFlood.last.written
    assert b"\nFILL = 1\n" in w and b"\nLEAD = b'!'\n" in w and b"\nrate = 2000\n" in w
    assert b"\nguard = True\n" in w                                  # the car guard on the board


def test_the_cli_ramp(fake, capsys):
    canpico_flood.main(["--bench", "--port", "x", "--id", "18FF0001", "--data", "21", "--ramp", "1000:3000:1000",
                        "--step-seconds", "0.6"])
    out = capsys.readouterr().out
    assert re.search(r"1,000 a second: reached about \S+", out) and "3,000 a second: reached about" in out


def test_the_cli_load_and_max(fake, capsys):
    for args, rate in ((["--load", "50"], flood.rate_for_load(50, BENCH)), (["--max"], 0)):
        canpico_flood.main(["--bench", "--port", "x", "--id", "18FF0001", "--data", "21", "--seconds", "0.3", *args])
        assert b"\nrate = %d\n" % rate in FakeFlood.last.written


def test_the_cli_says_when_it_failed(fake, capsys):
    FakeFlood.offline_after = (1, "ecu")
    with pytest.raises(SystemExit) as e:
        canpico_flood.main(["--bench", "--port", "x", "--id", "18FF0001", "--max", "--seconds", "5"])
    assert e.value.code == 1 and "the ECU's traffic" in capsys.readouterr().out


def test_the_launcher_shows_help():
    import subprocess
    r = subprocess.run([str(ROOT / "flood"), "--help"], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "--bench" in r.stdout
