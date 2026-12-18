"""End to end over Wi-Fi (CAP-20, #38): the board's count, the board's clock on the laptop's, the
node's stream received and judged, a run, and ./endtoend."""
import json
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import canpico_endtoend as ce  # noqa: E402
from canpico import board, ecu, endtoend, nodetools, simulator  # noqa: E402
from canpico.stopping import Stop  # noqa: E402
from test_replay_board import Board  # noqa: E402
from test_simulator import FakeSim, keepalives, sent, setup_lines  # noqa: E402

NODE = nodetools.repo()
needs_node = pytest.mark.skipif(not (NODE / "tools" / "c7ns.py").is_file(),
                                reason="caterham-can-node's clone isn't beside this one")
HOST_NODE = NODE / "build" / "host-node"
BID = 0x18FF0002


def counting(monkeypatch, end_ms=1000, first=None, **kw):
    """The simulator counting under the stand-ins for end_ms: the board and its lines as the laptop
    reads them (all at once: no arrival times). first: the board's first count, in place of 1."""
    lines = setup_lines() + keepalives(end_ms) + [(end_ms, "END")]
    b = Board(sorted(lines, key=lambda x: x[0]), **kw)
    code = simulator.code(ecu.PROFILE_420R, broadcast_id=(BID, True), count=True)
    if first is not None:
        assert code.count("\ncnt = 1\n") == 1
        code = code.replace("\ncnt = 1\n", f"\ncnt = {first}\n")
    b.run(monkeypatch, code)
    return b


def rpm(data):
    return data[2] | data[3] << 8


# On the board.

def test_the_board_counts_row_1s_engine_speed(monkeypatch):
    b = counting(monkeypatch)
    rows = [(t, f[3]) for t, f in sent(b, BID)]
    row1 = [(t, d) for t, d in rows if d[0] == 1]
    assert [rpm(d) for _, d in row1] == list(range(1, len(row1) + 1)) and len(row1) >= 11
    held = simulator.scene(ecu.PROFILE_420R, simulator.HELD)[0][1]
    assert all(d[:2] == held[:2] and d[4:] == held[4:] for _, d in row1)          # only the speed changed
    assert [d for _, d in rows if d[0] != 1] == [simulator.scene(ecu.PROFILE_420R, simulator.HELD)[0][d[0]]
                                                  for _, d in rows if d[0] != 1]  # the other rows as they were
    v = [tuple(map(int, ln.split()[1:])) for ln in b.out.splitlines() if ln.startswith("V ")]
    assert v == [(i + 1, t * 1000) for i, (t, _) in enumerate(row1)]               # each, when it was sent


def test_each_status_write_starts_with_the_boards_time(monkeypatch):
    b = counting(monkeypatch, write_ms=0)
    lines = b.out.splitlines()
    starts = [i for i, ln in enumerate(lines) if ln.startswith("Q ")]
    assert len(starts) >= 2 and all(lines[i + 1].startswith("S ") for i in starts)
    assert all(ln[:2] in ("Q ", "S ", "V ", "H ", "X ") or ln in ("READY", "OFFLINE end") for ln in lines)
    assert b.out.endswith("OFFLINE end\n")


def test_without_counting_nothing_changes(monkeypatch):
    lines = setup_lines() + keepalives(1000) + [(1000, "END")]
    b = Board(sorted(lines, key=lambda x: x[0]))
    b.run(monkeypatch, simulator.code(ecu.PROFILE_420R, broadcast_id=(BID, True)))
    assert not any(ln[:2] in ("Q ", "V ") for ln in b.out.splitlines())
    held = simulator.scene(ecu.PROFILE_420R, simulator.HELD)[0][1]
    assert {f[3] for _, f in sent(b, BID) if f[3][0] == 1} == {held}


def test_a_row_without_room_isnt_counted(monkeypatch):
    b = counting(monkeypatch, room=0)
    assert not sent(b, BID) and not any(ln.startswith("V ") for ln in b.out.splitlines())


def test_no_count_while_a_fault_changes_the_rows(monkeypatch):
    lines = setup_lines() + keepalives(1500) + [(300, "F order 600"), (1500, "END")]
    b = Board(sorted(lines, key=lambda x: x[0]))
    b.run(monkeypatch, simulator.code(ecu.PROFILE_420R, broadcast_id=(BID, True), count=True))
    held = simulator.scene(ecu.PROFILE_420R, simulator.HELD)[0][1]
    during = [f[3] for t, f in sent(b, BID) if 310 <= t < 890 and f[3][0] == 1]
    assert during and all(d == held for d in during)                     # the laptop's row, uncounted
    counts = [rpm(f[3]) for t, f in sent(b, BID) if f[3][0] == 1 and f[3] != held]
    assert counts == list(range(1, len(counts) + 1))                     # and it carries on after


def test_the_count_wraps_and_so_do_the_boards_micro_seconds(monkeypatch):
    b = counting(monkeypatch, us0=(1 << 30) - 300_000, first=65533)
    v = [tuple(map(int, ln.split()[1:])) for ln in b.out.splitlines() if ln.startswith("V ")]
    assert any(t < 300_000 for _, t in v) and any(t > (1 << 30) - 300_000 for _, t in v)
    assert [k for k, _ in v][:5] == [65533, 65534, 65535, 1, 2]                    # never 0, never past 65535
    assert [rpm(f[3]) for _, f in sent(b, BID) if f[3][0] == 1][:5] == [65533, 65534, 65535, 1, 2]


# The laptop: the lines and the clock.

def test_q_and_v_lines_read(monkeypatch):
    state = {}
    simulator.parse_status("V 1 5\nQ 1000\nS 1 0 0 0 0 0 0 0 0 - CAN()\nV 1 900\nV 2 980\n", state, 7.5)
    simulator.parse_status("Q 2000\nV 3 1990\nQ x\nV 4\n", state, 8.0)
    assert state["clock"] == [(1000, 7.5), (2000, 8.0)]
    assert state["counted"] == [(1, 900, 0), (2, 980, 0), (3, 1990, 1)]          # a V before any Q: dropped
    assert state["sent"] == 1


def test_the_boards_clock_on_the_laptops():
    """Arrivals 1-9 ms late at random: the offset is the least; the drift within the window."""
    import random
    rng = random.Random(4)
    clock = []
    for i in range(200):                                    # 100 s, a write every 0.5 s, 50 ppm fast
        board_us = (123_456_789 + i * 500_000) % (1 << 30)
        clock.append((board_us, 1000.0 + i * 0.5 * (1 + 50e-6) + rng.uniform(0.001, 0.009)))
    at = endtoend.board_times(clock)
    true = [1000.0 + i * 0.5 * (1 + 50e-6) + 0.001 for i in range(200)]     # the least delay can't be known
    assert max(abs(a - t) for a, t in zip(at, true)) < 0.0008


def test_the_clock_across_a_wrap():
    start = (1 << 30) - 2_000_000                            # 2 s before the wrap
    clock = [((start + i * 500_000) % (1 << 30), 50.0 + i * 0.5 + 0.002) for i in range(10)]
    at = endtoend.board_times(clock)
    assert [round(a - at[0], 6) for a in at] == [round(i * 0.5, 6) for i in range(10)]
    state = {"clock": clock, "counted": [(7, (start + 4_480_000) % (1 << 30), 8), (6, (1 << 30) - 1, 3),
                                         (5, (1 << 30) - 100_000, 4)]}       # sent before the wrap, its Q after
    got = endtoend.count_times(state)
    assert got[0] == (7, pytest.approx(at[0] + 4.48, abs=1e-6)) and got[1] == (6, pytest.approx(at[0] + 2.0, abs=2e-6))
    assert got[2] == (5, pytest.approx(at[0] + 1.9, abs=1e-6))


def test_counts_need_arrival_times():
    with pytest.raises(ValueError):
        endtoend.count_times({"clock": [(1, None)], "counted": []})


# The laptop: the stream judged.

def values(t, seq, rpm_value, age=2, valid=True, session=7):
    return (t, {"type": 1, "session": session, "sequence": seq, "node_ms": 0, "flags": 0,
                "entries": [{"channel": 2, "flags": 1, "age": 0, "value": 85.0},
                            {"channel": 1, "flags": 1 if valid else 0, "age": age, "value": float(rpm_value)}]})


def status(t, seq, session=7, mode=2, flags=0b110):
    return (t, {"type": 2, "session": session, "sequence": seq, "node_ms": 0, "firmware": "0.14.1", "mode": mode,
                "flags": flags, "broadcast_id": 0x8CBB0001})


def a_stream(n=50, delay=0.03, skip=(), stall=None):
    """Counts every 80 ms from t 10.0; VALUES every 50 ms showing the newest count delay s old.
    stall (start, length): datagrams built then arrive together at its end, as after a Wi-Fi stall."""
    counted = [(k, 10.0 + (k - 1) * 0.08) for k in range(1, n + 1)]
    got, seq, t = [status(9.9, 0)], 1, 10.0
    while t < 10.0 + n * 0.08 + 0.1:
        k = max([c for c, ct in counted if ct + delay <= t], default=None)
        arrives = stall[0] + stall[1] if stall and stall[0] <= t < stall[0] + stall[1] else t
        if k is None:
            got.append(values(arrives, seq, 0, age=255, valid=False))       # nothing to show yet
        elif k not in skip:                                                 # skipped: the datagram lost
            got.append(values(arrives, seq, k, age=int((t - counted[k - 1][1]) * 100)))
        seq += 1
        t += 0.05
    return counted, got


def test_a_whole_stream():
    counted, got = a_stream()
    c = endtoend.analyse(counted, got)
    assert c.counted == 50 and c.seen == 50 and c.before == 0 and not c.lost and c.backwards == 0 and c.whole
    d = c.delay()
    assert 30 <= d["min"] <= d["p5"] <= d["median"] <= d["p95"] <= d["max"] <= 80
    assert c.statuses == 1 and c.values > 70 and c.missing_seq == 0 and c.duplicates == 0 and c.sessions == 1
    assert c.node["firmware"] == "0.14.1"
    assert all(d - 10 < a <= d + 1e-6 for d, a in zip(c.delays_ms, c.ages_ms))    # the node's age in ms, 10 ms steps


def test_lost_counts_and_the_ones_before_the_first():
    """The datagrams showing counts 1, 2, 10, 11 and 30 lost: 1 and 2 came before the first shown."""
    counted, full = a_stream()
    gone = [g for g in full if g[1]["type"] == 1 and g[1]["entries"][1]["value"] in (1.0, 2.0, 10.0, 11.0, 30.0)
            and g[1]["entries"][1]["flags"] & 1]
    c = endtoend.analyse(counted, [g for g in full if g not in gone])
    assert c.before == 2 and c.lost == [10, 11, 30] and c.seen == 45 and not c.whole
    assert c.missing_seq == len(gone) and c.duplicates == 0


def test_an_older_count_after_a_newer_one():
    counted, got = a_stream()
    got.insert(30, values(got[29][0] + 0.001, 999, 3))
    c = endtoend.analyse(counted, got)
    assert c.backwards == 1 and not c.lost and not c.whole


def test_datagrams_missing_twice_and_from_another_session():
    counted, got = a_stream()
    del got[20]
    got.insert(10, got[10])
    got.append(status(99.0, 0, session=8))
    got.append(values(99.1, 1, 12345, session=8))
    c = endtoend.analyse(counted, got)
    assert c.missing_seq == 1 and c.duplicates == 1 and c.sessions == 2 and c.not_counted == 1 and not c.whole


def test_a_datagram_received_twice_is_taken_once():
    """Received again much later (a resend): counted twice, not taken for an older count; and the
    run isn't whole."""
    counted, got = a_stream()
    again = next(g for g in got if g[1]["type"] == 1 and g[1]["entries"][1]["value"] == 3.0)
    c = endtoend.analyse(counted, got + [(again[0] + 5.0, again[1])])
    whole = endtoend.analyse(counted, got)
    assert c.duplicates == 1 and c.backwards == 0 and c.values == whole.values and not c.lost
    assert whole.whole and not c.whole


def test_invalid_speeds_and_fractions_arent_counts():
    counted, got = a_stream(n=5)
    got += [values(20.0, 900, 3, valid=False), values(20.1, 901, 2.5)]
    c = endtoend.analyse(counted, got)
    assert c.not_counted == 1 and c.backwards == 0


def test_counts_held_up_by_a_stall_are_late_not_lost():
    counted, got = a_stream(stall=(11.5, 0.3))
    c = endtoend.analyse(counted, got)
    assert c.whole and not c.lost and max(c.delays_ms) > 250 and c.delay()["median"] < 80


def test_nothing_shown():
    counted, got = a_stream(n=5)
    c = endtoend.analyse(counted, [g for g in got if g[1]["type"] == 2])
    assert c.seen == 0 and c.before == 5 and not c.lost and not c.whole and c.delay() is None


def test_the_result_as_json():
    counted, got = a_stream(skip=(10,))
    d = endtoend.analyse(counted, got).to_dict()
    assert d["lost"] == 1 and d["first_lost"] == [10] and set(d["delay_ms"]) == {"min", "p5", "median", "p95", "max"}
    assert d["node"] == {"firmware": "0.14.1", "mode": "LISTEN ACK", "flags": 6, "broadcast_id": 0x8CBB0001}
    assert json.loads(json.dumps(d)) == d


def test_the_node_as_its_status_says():
    assert endtoend.node_text(status(0, 0)[1]) == "0.14.1, LISTEN ACK, broadcast locked, by multicast on a hosted network"
    assert endtoend.node_text(status(0, 0, mode=1, flags=1 << 10 | 1 << 11)[1]) == (
        "0.14.1, POLL, broadcast not locked, by unicast on a joined network")
    assert endtoend.node_text(None) == "no STATUS heard"


# The stream on UDP, read with the node's own c7ns.py.

def udp_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


@needs_node
def test_the_receiver_reads_the_nodes_datagrams():
    c7ns = nodetools.load("c7ns")
    port = udp_port()
    rx = endtoend.Receiver(port, group=None).start()
    try:
        out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        for dg in (c7ns.build_status(5, 0, 10, firmware="0.14.1", mode=2, flags=6),
                   c7ns.build_values(5, 1, 20, [(1, 1, 3, 1234.0), (2, 1, 0, 85.0)]),
                   b"C7NS rubbish", c7ns.build_frames(5, 2, 30, []),
                   c7ns.build_command(bytes(32), 5, 9, c7ns.SET_MODE, 1)):      # a made-up key: another device's
            out.sendto(dg, ("127.0.0.1", port))
        end = time.monotonic() + 2
        while len(rx.received()) < 3 and time.monotonic() < end:
            time.sleep(0.01)
        time.sleep(0.1)
    finally:
        rx.close()
    got = rx.received()
    assert [d["type"] for _, d in got] == [2, 1, 3]                     # the COMMAND left out
    assert rx.status()["firmware"] == "0.14.1" and rx.last_rpm == 1234.0 and sum(rx.bad.values()) == 1
    assert got[1][1]["entries"][0] == {"channel": 1, "flags": 1, "age": 3, "value": 1234.0}


@needs_node
@pytest.mark.skipif(not HOST_NODE.is_file(), reason="the node's host build isn't there (make build/host-node)")
def test_the_node_host_builds_stream_judged():
    """caterham-can-node's own C (can_decode.c, c7ns.c), built for this computer, decoding its made-up
    rows (the engine speed 1000, 1010, ... every 80 ms) and sending the stream: every speed shown,
    in order, no datagram missed."""
    port = udp_port()
    rx = endtoend.Receiver(port, group=None).start()
    try:
        subprocess.run([str(HOST_NODE), "--to", f"127.0.0.1:{port}", "--seconds", "3.5"], check=True, timeout=15,
                       capture_output=True)
        time.sleep(0.2)
    finally:
        rx.close()
    got = rx.received()
    speeds = sorted({round(e["value"]) for _, d in got if d["type"] == 1 for e in d["entries"]
                     if e["channel"] == 1 and e["flags"] & 1})
    assert len(speeds) >= 15 and speeds[0] >= 1000
    counted = [(k, 0.0) for k in range(speeds[0], speeds[-1] + 1, 10)]
    c = endtoend.analyse(counted, got)
    assert c.seen == len(counted) and not c.lost and c.backwards == 0 and c.missing_seq == 0 and c.duplicates == 0
    assert c.statuses >= 3 and c.values >= 60 and c.node["firmware"]


def test_a_port_that_cant_be_had(monkeypatch):
    class C7ns:
        ProtocolError = ValueError
    blocker = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    blocker.bind(("", 0))
    port = blocker.getsockname()[1]
    try:
        with pytest.raises(endtoend.Unavailable, match=f"on UDP port {port}"):
            endtoend.Receiver(port, group=None, c7ns=C7ns())          # bound without SO_REUSEADDR
    finally:
        blocker.close()


def test_without_the_nodes_clone(monkeypatch, tmp_path):
    monkeypatch.setenv("CATERHAM_CAN_NODE", str(tmp_path / "nowhere"))
    with pytest.raises(endtoend.Unavailable, match="stream reader isn't there: clone caterham-can-node"):
        endtoend.Receiver(udp_port(), group=None)


# A run: the fake simulator counting, and a fake node's stream.

class FakeCounting(FakeSim):
    """The simulator's fake, counting: a count every 80 ms once it has rows, a Q line first in each
    status write, and the V lines of the counts since."""
    def _status(self):
        now = time.monotonic()
        if self.rows and not hasattr(self, "t_rows"):
            self.t_rows, self.told = now, 0
        out = b"Q %d\n" % (int((now - self.t0) * 1e6) % (1 << 30)) + super()._status()
        if hasattr(self, "t_rows"):
            n = int((now - self.t_rows) / 0.08) + 1
            for k in range(self.told + 1, n + 1):
                out += b"V %d %d\n" % (k, int((self.t_rows + (k - 1) * 0.08 - self.t0) * 1e6) % (1 << 30))
            self.told = n
        return out


class FakeStream:
    """The node's stream as Receiver gives it: a STATUS once a second, and VALUES every 50 ms
    showing the newest count 20 ms after it was sent, from FakeCounting's times (not valid before
    the first, as the node's)."""
    quiet = False
    drop = ()                            # counts whose VALUES never arrive

    def __init__(self):
        self.t0, self.last_rpm, self.bad, self.closed = None, None, {}, False

    def start(self):
        self.t0 = time.monotonic()
        return self

    def received(self):
        now, out = time.monotonic(), []
        if FakeStream.quiet:
            return out
        b, seq, t = FakeSim.last, 0, self.t0
        while t <= now:
            if seq % 20 == 0:
                out.append(status(t, seq))
            elif b is not None and hasattr(b, "t_rows") and t >= b.t_rows + 0.02 and b.told:
                k = min(int((t - b.t_rows - 0.02) / 0.08) + 1, b.told)       # none the board hasn't sent
                if k not in FakeStream.drop:
                    out.append(values(t, seq, k))
                    self.last_rpm = float(k)
            else:
                out.append(values(t, seq, 0, age=255, valid=False))
            seq += 1
            t += 0.05
        return out

    def status(self):
        return next((d for _, d in reversed(self.received()) if d["type"] == 2), None)

    def close(self):
        self.closed = True


@pytest.fixture
def fake(monkeypatch):
    """The simulator's fake board, counting, as the CANPico; the fake stream speaking."""
    monkeypatch.setattr(board.serial, "Serial", FakeCounting)
    monkeypatch.setattr(board.time, "sleep", lambda s: None)
    monkeypatch.setattr(board, "END_WAIT", 0.2)
    FakeSim.stuck, FakeSim.offline_after, FakeSim.last = False, None, None
    FakeStream.quiet, FakeStream.drop = False, ()
    yield FakeCounting
    FakeStream.quiet, FakeStream.drop = False, ()


def test_a_run(fake, monkeypatch):
    events, rx = [], FakeStream()
    r = endtoend.run("/dev/fake", 1.5, receiver=rx, on_event=events.append)
    c = r.outcome
    assert r.node_before["firmware"] == "0.14.1" and rx.closed and r.sim.offline
    assert c.counted >= 15 and c.seen >= c.counted - 2 and not c.lost and c.backwards == 0
    assert 15 <= c.delay()["median"] <= 120
    assert "cq = 1" in FakeCounting.last.written.decode("latin-1")               # the board counts
    assert any(isinstance(e, endtoend.Live) and e.received > 0 for e in events)


def test_no_stream_no_run(fake, monkeypatch):
    FakeStream.quiet = True
    rx = FakeStream()
    with pytest.raises(endtoend.NoStream, match="No stream from a node heard on UDP port 5010 within 0.3 s"):
        endtoend.run("/dev/fake", 1.0, receiver=rx, wait=0.3)
    assert rx.closed and FakeSim.last is None                      # the CANPico never opened


def test_stopped_before_simulating(fake, monkeypatch):
    FakeStream.quiet = True
    stop = Stop()
    stop.request("test")
    r = endtoend.run("/dev/fake", 1.0, receiver=FakeStream(), stop=stop)
    assert r.sim is None and r.outcome is None and FakeSim.last is None


# ./endtoend

def test_the_cli_refuses_without_bench(capsys):
    assert ce.main([]) == 2
    assert "only runs on a bench" in capsys.readouterr().err


def test_the_cli(fake, monkeypatch, tmp_path, capsys):
    real = endtoend.run
    monkeypatch.setattr(endtoend, "run", lambda *a, **kw: real(*a, **{**kw, "receiver": FakeStream()}))
    code = ce.main(["--bench", "--port", "/dev/fake", "--seconds", "1.5", "--json", str(tmp_path / "r.json")])
    out = capsys.readouterr().out
    assert code == 0, out
    assert out.startswith(ce.WARNING)
    assert "the node before: 0.14.1, LISTEN ACK, broadcast locked, by multicast on a hosted network" in out
    assert "lost 0; older after newer 0" in out and "from the CAN frame to the first VALUES showing it, ms: earliest" in out
    assert out.rstrip().endswith("every count arrived, in order") and "The CANPico is offline." in out
    d = json.loads((tmp_path / "r.json").read_text())
    assert d["lost"] == 0 and d["counted"] >= 15 and d["node"]["mode"] == "LISTEN ACK"


def test_the_cli_with_counts_lost(fake, monkeypatch, capsys):
    FakeStream.drop = (5, 6)
    real = endtoend.run
    monkeypatch.setattr(endtoend, "run", lambda *a, **kw: real(*a, **{**kw, "receiver": FakeStream()}))
    code = ce.main(["--bench", "--port", "/dev/fake", "--seconds", "1.5"])
    out = capsys.readouterr().out
    assert code == 1, out
    assert "lost 2; older after newer 0" in out and "  lost: 5, 6\n" in out
    assert out.rstrip().endswith("counts were lost or out of order")


def test_the_cli_without_a_stream(fake, monkeypatch, capsys):
    FakeStream.quiet = True
    real = endtoend.run
    monkeypatch.setattr(endtoend, "run", lambda *a, **kw: real(*a, **{**kw, "receiver": FakeStream(), "wait": 0.2}))
    assert ce.main(["--bench", "--port", "/dev/fake", "--seconds", "1"]) == 2
    assert "No stream from a node heard" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        ce.main(["--bench", "--seconds", "0.5"])
