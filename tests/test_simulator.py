"""The simulated ECU (#26, CAP-15): its program under a stand-in for the board, as the node polls
it; its variables against the node's table; the laptop side against a fake port; ./simulate.

The frames and values are made up.
"""
import os
import re
import sys
import time
from pathlib import Path

import pytest
import serial

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
import canpico_simulate as cs  # noqa: E402
from canpico import board, ecu, simulator  # noqa: E402
from test_replay_board import Board  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
NODE = Path(os.environ.get("CATERHAM_CAN_NODE", ROOT.parent / "caterham-can-node"))
SHARED = {}
exec(simulator.SHARED, SHARED)            # the code the CANPico runs


# The node's side, as caterham-can-node's firmware does it (its tests/test_ecu_sim.py).

def node_request_frames(page, addrs):
    """mbe_request_frames(): a read request as the node frames it."""
    p = bytes([1, 0, 0, 0, 0, page]) + bytes(addrs)
    if len(p) <= 7:
        return [bytes([len(p)]) + p + bytes(7 - len(p))]
    frames, off, sn = [bytes([0x10 | (len(p) >> 8), len(p) & 0xFF]) + p[:6]], 6, 1
    while off < len(p):
        c = p[off:off + 7]
        frames.append(bytes([0x20 | sn]) + c + bytes(7 - len(c)))
        off, sn = off + 7, (sn + 1) & 15
    return frames


def node_reassemble(frames):
    """isotp_rx_feed(): the reply as the node reassembles it."""
    buf, want, sn = b"", 0, 1
    for d in frames:
        k = d[0] >> 4
        if k == 0:
            return d[1:1 + (d[0] & 15)]
        if k == 1:
            want, buf, sn = ((d[0] & 15) << 8) | d[1], d[2:8], 1
        elif k == 2:
            assert d[0] & 15 == sn
            buf += d[1:1 + min(7, want - len(buf))]
            sn = (sn + 1) & 15
            if len(buf) >= want:
                return buf
    raise AssertionError("incomplete")


def page_addresses(page):
    return sorted({lsb + b for _, p, lsb, n, _, _ in simulator.VARS if p == page for b in range(n)})


@pytest.mark.skipif(not (NODE / "firmware/esp32/main/mbe_poll.c").exists(),
                    reason="caterham-can-node isn't beside this repository")
def test_the_variables_are_the_nodes():
    """ADR 0003: one copy, kept to the node's poll table (MBE_9A4_VARS in mbe_poll.c)."""
    src = (NODE / "firmware/esp32/main/mbe_poll.c").read_text()
    node = [(name, int(page, 16), int(lsb, 16), int(n), float(lo), float(hi)) for name, page, lsb, n, lo, hi in
            re.findall(r'\{ DV_\w+, "([^"]+)", 0x([0-9A-F]+), 0x([0-9A-F]+), (\d), (-?[\d.]+)f?, (-?[\d.]+)f?,', src)]
    assert [(n, p, a, b, float(lo), float(hi)) for n, p, a, b, lo, hi in simulator.VARS] == node


def test_requests_are_answered_as_the_node_expects():
    """Through the made-up drive: every page's request reassembled on the board, answered, and the
    answer reassembled by the node, each variable within a step of its value."""
    drive, pages, checked = simulator.Drive(), sorted({p for _, p, *_ in simulator.VARS}), 0
    for t in [i * 1.7 for i in range(60)]:
        vals = simulator.polled(drive.values(t))
        mem = simulator.memory_for(vals)
        for page in pages:
            addrs = page_addresses(page)
            st, msg = [bytearray(), 0, 0, False], None
            for f in node_request_frames(page, addrs):
                msg = SHARED["isotp_feed"](st, f)
            assert msg == bytes([1, 0, 0, 0, 0, page]) + bytes(addrs)
            frames = SHARED["reply_frames"](mem, msg)
            assert all(len(f) == 8 for f in frames)
            reply = node_reassemble(frames)
            assert reply[0] == 0x81 and len(reply) == 1 + len(addrs)
            for name, p, lsb, n, lo, hi in simulator.VARS:
                if p != page or name not in vals:
                    continue
                raw = sum(reply[1 + addrs.index(lsb + b)] << (8 * b) for b in range(n))
                if name in simulator.RAW_VARS:
                    assert raw == vals[name]
                else:
                    step = abs(hi - lo) / (2 ** (8 * n) - 1)
                    assert lo + raw * (hi - lo) / (2 ** (8 * n) - 1) == pytest.approx(vals[name], abs=step), name
            checked += 1
    assert checked == 60 * len(pages)


def test_not_a_read_request_is_not_answered():
    assert SHARED["reply_frames"]({}, bytes([2, 0, 0, 0, 0, 0xF8, 0x7C])) == []
    assert SHARED["reply_frames"]({}, bytes([1, 0, 0, 0, 1, 0xF8, 0x7C])) == []
    assert SHARED["reply_frames"]({}, bytes([1, 0, 0, 0, 0, 0xF8])) == []
    f = SHARED["reply_frames"]({0xF98E: 115, 0xF98F: 0x02}, bytes([1, 0, 0, 0, 0, 0xF9, 0x8E, 0x8F]))
    assert f == [bytes([3, 0x81, 115, 0x02, 0, 0, 0, 0])]


def test_the_drive_and_held_values():
    d = simulator.Drive()
    rpm = [d.values(t)["Engine speed"] for t in range(0, 60)]
    assert min(rpm) < 1000 and max(rpm) > 6000
    assert d.values(0)["Coolant temperature"] == 60 and d.values(300)["Coolant temperature"] == 88
    rows, mem = simulator.scene(ecu.PROFILE_420R, simulator.HELD)
    assert sorted(rows) == [1, 2, 3, 4]
    got = {v.name: x for r in rows.values() for v, x in ecu.PROFILE_420R.decode(r)}
    assert got["Engine speed"] == 900 and abs(got["Coolant temperature"] - 85) <= 0.32
    rows620, _ = simulator.scene(ecu.PROFILE_620R, simulator.HELD)
    assert {v.name for r in rows620.values() for v, _ in ecu.PROFILE_620R.decode(r)} >= {"Engine speed"}


# The program on the board, under the stand-in.

def heard(cid, ext, data, t_us):
    """A received frame as recv(as_bytes=True) gives it: type, timestamp, DLC, filter, ID word, data."""
    word = (1 << 29 | cid) if ext else cid << 18
    return (bytes([1]) + t_us.to_bytes(4, "big") + bytes([len(data), 0]) + word.to_bytes(4, "big")
            + bytes(data).ljust(8, b"\0"))


def request_records(page, addrs, at_ms, gap_us=200):
    out = []
    for i, f in enumerate(node_request_frames(page, addrs)):
        out.append((at_ms, heard(ecu.REQUEST_ID, True, f, at_ms * 1000 + i * gap_us)))
    return out


def setup_lines(profile=ecu.PROFILE_420R, values=simulator.HELD):
    rows, mem = simulator.scene(profile, values)
    return [(0, ln) for ln in simulator.lines_for(rows, mem, {}, {}).decode().splitlines()]


def keepalives(until_ms, every=400):
    return [(t, "K") for t in range(every, until_ms, every)]


def run(monkeypatch, lines, heard_records=(), profile=ecu.PROFILE_420R, line_ms=0, write_ms=0, **kw):
    b = Board(sorted(lines, key=lambda x: x[0]), heard=list(heard_records), line_ms=line_ms, write_ms=write_ms)
    return b.run(monkeypatch, simulator.code(profile, **kw))


def sent(b, cid):
    return [(t, f) for t, f in zip(b.sent_at, b.sent) if f[0] == cid]


def test_the_board_keeps_the_broadcasts_timing(monkeypatch):
    b = run(monkeypatch, setup_lines() + keepalives(1000) + [(1000, "END")])
    rows = sent(b, ecu.BROADCAST_ID)
    assert all(f[1] for _, f in rows) and len(rows) in (47, 48, 49)   # 50 a second, 29-bit; the rows
    assert rows[0][0] <= 90                                            # arrive in the first gap
    assert [f[3][0] for _, f in rows[:8]] == [1, 2, 3, 4, 1, 2, 3, 4]
    t = [at for at, _ in rows]
    assert [t[i + 1] - t[i] for i in range(7)] == [10, 10, 10, 50, 10, 10, 10]  # rows 10 ms apart, then the gap
    assert b.collected in (12, 13)                       # once a cycle, in the gap    assert b.out.rstrip().endswith("OFFLINE end") and b.modes[-1][1] == "OFFLINE"


def test_slots_stay_on_time_while_lines_arrive(monkeypatch):
    """Reading a line or writing the status costs the board time over USB (on the bench, up to 11
    and 13 ms): with bursts of lines due at once, each costing 5 ms, and every write 12 ms, both wait
    for the gap, so every row is on time, and the lines and the status still get through."""
    burst = [(t, "M " + "f87c00" * simulator.M_PER_LINE) for t in range(5, 1600, 50) for _ in range(3)]
    b = run(monkeypatch, setup_lines() + burst + [(1700, "END")], line_ms=5, write_ms=12)
    t = [at for at, _ in sent(b, ecu.BROADCAST_ID)]
    assert len(t) >= 70
    gaps = [t[i + 1] - t[i] for i in range(4, len(t) - 1)]     # the rows' lines take the first two gaps
    assert all(g in (10, 11) or g in (49, 50, 51) for g in gaps), gaps
    assert b.out.count("S ") >= 3 and b.out.rstrip().endswith("OFFLINE end") and not b.lines


def test_the_620r_and_a_bench_id(monkeypatch):
    b = run(monkeypatch, setup_lines(ecu.PROFILE_620R) + [(300, "END")], profile=ecu.PROFILE_620R)
    assert sent(b, 0x32E) and all(f[1] for _, f in sent(b, 0x32E))
    b = run(monkeypatch, setup_lines() + [(300, "END")], broadcast_id=(0x18FF0002, True))
    assert sent(b, 0x18FF0002) and not sent(b, ecu.BROADCAST_ID)


def test_the_board_answers_as_the_node_expects(monkeypatch):
    mem_lines = setup_lines()
    reqs = request_records(0xF8, page_addresses(0xF8), 200)
    b = run(monkeypatch, mem_lines + keepalives(600) + [(600, "END")], reqs)
    replies = sent(b, ecu.REPLY_ID)
    assert replies and all(at == 200 for at, _ in replies)                    # at once
    reply = node_reassemble([f[3] for _, f in replies])
    mem = simulator.memory_for(simulator.polled(simulator.HELD))
    assert reply == bytes([0x81]) + bytes(mem.get(0xF800 | a, 0) for a in page_addresses(0xF8))
    s = [ln for ln in b.out.splitlines() if ln.startswith("S ")][-1].split()
    assert s[3] == "1" and int(s[6]) == 200                                    # answered; the gap within it, µs


def test_a_reply_waits_the_delay(monkeypatch):
    reqs = request_records(0xF9, [0x8E, 0x8F], 200)
    b = run(monkeypatch, setup_lines() + [(0, "C 25 0"), (600, "END")], reqs)
    assert [at for at, _ in sent(b, ecu.REPLY_ID)] == [225]


def test_a_share_is_left_unanswered(monkeypatch):
    reqs = [r for i in range(10) for r in request_records(0xF9, [0x8E, 0x8F], 100 + i * 50)]
    b = run(monkeypatch, setup_lines() + [(0, "C 0 30"), (400, "K"), (800, "END")], reqs)
    s = [ln for ln in b.out.splitlines() if ln.startswith("S ")][-1].split()
    assert (int(s[3]), int(s[4])) == (7, 3) and len(sent(b, ecu.REPLY_ID)) == 7


@pytest.mark.parametrize("cid, ext", [(ecu.BROADCAST_ID, True), (ecu.REPLY_ID, True), (0x32E, False)])
def test_another_ecu_takes_it_offline(monkeypatch, cid, ext):
    """The car guard: another ECU's traffic, never the simulator's own (which doesn't come back)."""
    b = run(monkeypatch, setup_lines() + keepalives(1000) + [(1000, "END")], [(300, heard(cid, ext, bytes(8), 0))])
    assert b.out.rstrip().endswith("OFFLINE ecu") and b.now < 320 and b.modes[-1][1] == "OFFLINE"


def test_the_guard_reads_past_a_busy_bus(monkeypatch):
    """recv gives 13 records a call: 30 other frames then the broadcast, all due at once, are read
    within one pass, before the next line."""
    others = [(300, heard(0x123 + i, False, bytes(8), 0)) for i in range(30)]
    b = run(monkeypatch, setup_lines() + [(301, "K"), (1000, "END")],
            others + [(300, heard(ecu.BROADCAST_ID, True, bytes(8), 0))])
    assert b.out.rstrip().endswith("OFFLINE ecu") and [ln for _, ln in b.lines] == ["K", "END"]


def test_it_goes_offline_by_itself(monkeypatch):
    b = run(monkeypatch, setup_lines())
    assert b.out.rstrip().endswith("OFFLINE quiet") and 2000 <= b.now <= 2100


def test_a_one_off_frame(monkeypatch):
    b = run(monkeypatch, [(0, "T 123 0 a50102"), (100, "END")])
    [(at, frame)] = sent(b, 0x123)
    assert frame == (0x123, False, False, b"\xa5\x01\x02") and 30 <= at < 65       # read in the gap


def test_ctrl_c_still_leaves_it_offline(monkeypatch):
    b = run(monkeypatch, setup_lines() + [(200, "!")])
    assert b.out.rstrip().endswith("OFFLINE end") and b.modes[-1][1] == "OFFLINE"


# The laptop side, against a fake port.

class FakeSim:
    """A serial port that behaves like the CANPico running the simulator: it keeps the rows,
    memory and settings it's sent, counts broadcast frames (stuck: none sent, all skipped), and
    goes offline by itself after offline_after lines."""
    last = None
    stuck = False
    offline_after = None
    heard = b""            # H and X lines (canpico/boundary.py) it says once it's running

    def __init__(self, *args, **kwargs):
        self.written, self.out, self.partial = b"", b"", b""
        self.running = self.closed = False
        self.rows, self.mem, self.settings, self.frames, self.lines = {}, {}, [], [], 0
        self.faults, self.fault = [], None     # F lines; (kind, until) under way
        self.r, self.w = os.pipe()
        os.set_blocking(self.r, False)
        self.t0 = time.monotonic()
        self.out_waiting = 0
        FakeSim.last = self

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

    def _status(self):
        n = int((time.monotonic() - self.t0) * 50) if self.rows else 0
        sent, skipped = (0, n) if FakeSim.stuck else (n, 0)
        fault = "-"
        if self.fault and time.monotonic() < self.fault[1]:
            fault = self.fault[0]
        return (f"S {sent} {skipped} 0 0 0 0 0 0 {len(self.faults)} {fault} "
                "CAN(mode=CAN_MODE_NORMAL, TEC=0, REC=0)\n").encode()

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
                self.running = True
                self.out += b"READY\n" + FakeSim.heard
            return
        if b in (b"\x03", b"\x02"):
            return
        self.partial += b
        *lines, self.partial = self.partial.split(b"\n")
        for line in lines:
            text = line.decode()
            self.lines += 1
            if text.startswith("R "):
                _, r, h = text.split()
                self.rows[int(r)] = bytes.fromhex(h)
            elif text.startswith("M "):
                m = bytes.fromhex(text[2:])
                for i in range(0, len(m), 3):
                    self.mem[m[i] << 8 | m[i + 1]] = m[i + 2]
            elif text.startswith("C "):
                self.settings.append(tuple(int(x) for x in text.split()[1:]))
            elif text.startswith("T "):
                self.frames.append(text)
            elif text.startswith("F "):
                q = text.split()
                self.faults.append((round(time.monotonic() - self.t0, 2), text))
                self.fault = (q[1], time.monotonic() + int(q[2]) / 1000)
            elif text == "END":
                self.out += self._status() + b"OFFLINE end\n"
                self.running = False
            if FakeSim.offline_after and self.lines == FakeSim.offline_after[0]:
                self.out += self._status() + b"OFFLINE %s\n" % FakeSim.offline_after[1].encode()
                self.running = False

    def close(self):
        if not self.closed:
            os.close(self.r)
            os.close(self.w)
        self.closed = True


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(board.serial, "Serial", FakeSim)
    monkeypatch.setattr(board.time, "sleep", lambda s: None)
    monkeypatch.setattr(board, "END_WAIT", 0.2)
    FakeSim.stuck, FakeSim.offline_after, FakeSim.last = False, None, None
    yield FakeSim
    FakeSim.offline_after = None


def test_a_simulation_sends_values_then_goes_offline(fake):
    events, drive = [], simulator.Drive()
    r = simulator.simulate("x", lambda t: simulator.scene(ecu.PROFILE_420R, drive.values(t)), seconds=1.3,
                           on_event=events.append)
    assert r.offline and not r.failed and r.why is None
    assert isinstance(events[0], simulator.Started) and events[0].broadcast_id == ecu.BROADCAST_ID
    assert any(isinstance(e, simulator.Progress) and e.sent > 0 for e in events)
    port = fake.last
    assert sorted(port.rows) == [1, 2, 3, 4] and port.closed and b"\nEND\n" in port.written
    want = simulator.memory_for(simulator.polled(drive.values(1.25)))
    assert set(port.mem) == set(want)
    assert b"BID = 0xCBB0001" in port.written and b"BEXT = True" in port.written


def test_settings_and_one_off_frames_while_it_runs(fake):
    sim = simulator.Simulation("x", delay_ms=5, unanswered=0)
    sim.set(20, 25)
    extra = iter([[(0x123, False, b"\xa5\x00")], []])
    r = sim.run(lambda t: simulator.scene(ecu.PROFILE_420R, simulator.HELD), seconds=0.3,
                extra=lambda t: next(extra, []))
    assert not r.failed and fake.last.settings == [(20, 25)] and fake.last.frames == ["T 123 0 a500"]
    assert b"delay = 5\n" in fake.last.written


@pytest.mark.parametrize("why, says", [("ecu", "the ECU's traffic is on the bus"), ("quiet", "went offline by itself")])
def test_the_board_going_offline_stops_it(fake, why, says):
    fake.offline_after = (3, why)
    t0 = time.monotonic()
    r = simulator.simulate("x", lambda t: simulator.scene(ecu.PROFILE_420R, simulator.HELD), seconds=5)
    assert time.monotonic() - t0 < 2 and r.failed and r.offline and says in r.why


def test_nothing_acknowledging_stops_it(fake, monkeypatch):
    monkeypatch.setattr(simulator, "NO_ROOM_LIMIT", 1.2)
    fake.stuck = True
    r = simulator.simulate("x", lambda t: simulator.scene(ecu.PROFILE_420R, simulator.HELD), seconds=6)
    assert r.failed and "acknowledged a frame for 1.2 s" in r.why and r.elapsed < 3


def test_a_stop_from_elsewhere(fake):
    from canpico.stopping import Stop
    stop = Stop()
    import threading
    threading.Timer(0.3, stop.request, ("Stopped",)).start()
    r = simulator.simulate("x", lambda t: simulator.scene(ecu.PROFILE_420R, simulator.HELD), stop=stop)
    assert r.why == "Stopped" and not r.failed and r.offline and fake.last.closed


# ./simulate.

def test_the_cli_refuses_without_bench(fake, capsys):
    with pytest.raises(SystemExit) as e:
        cs.main([])
    assert "--bench" in str(e.value) and "never to a car" in str(e.value) and fake.last is None


def test_no_test_can_open_a_real_port():
    """conftest.py's no_real_ports: without a fake, nothing is found and nothing opens."""
    with pytest.raises(board.BoardError, match="No CANPico found"):
        board.find_port()
    with pytest.raises(serial.SerialException, match="tests never open a real port"):
        serial.Serial("/dev/ttyACM0")
    with pytest.raises(SystemExit, match="No CANPico found"):
        cs.main(["--bench", "--seconds", "1"])


def test_the_cli_runs_the_drive(fake, capsys):
    cs.main(["--bench", "--port", "x", "--seconds", "1.2", "--car", "620R", "--delay-ms", "10", "--unanswered", "20",
             "--broadcast-id", "18FF0002"])
    out = capsys.readouterr().out
    assert simulator.WARNING in out and "620R" in out and "inferred" in out and "The CANPico is offline." in out
    assert b"BID = 0x18FF0002" in fake.last.written and b"delay = 10\n" in fake.last.written
    assert b"share = 20\n" in fake.last.written


def test_the_cli_says_when_it_failed(fake, capsys):
    fake.offline_after = (3, "ecu")
    with pytest.raises(SystemExit) as e:
        cs.main(["--bench", "--port", "x", "--seconds", "5"])
    assert e.value.code == 1 and "the ECU's traffic is on the bus" in capsys.readouterr().out


def test_a_first_frame_of_one_byte_doesnt_stop_it(monkeypatch):
    """Found by #34's random traffic: the board's ISO-TP read d[1] of a one-byte first frame."""
    b = run(monkeypatch, setup_lines() + keepalives(1000) + [(1000, "END")],
            heard_records=[(100, heard(ecu.REQUEST_ID, True, b"\x10", 100_000))]
            + request_records(0xF8, [0x7C, 0x7D], 200))
    assert b.out.endswith("OFFLINE end\n") and len(sent(b, ecu.REPLY_ID)) == 1
