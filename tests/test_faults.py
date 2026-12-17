"""Faults (#32, CAP-18): what the CAN controller can make, injected into the simulated ECU. The
board's program under the stand-in for the board, with each fault's effect on what it sends and
answers and the controller put back afterwards; the laptop side and ./simulate against the fake
port; the faults as people write them.

The frames and values are made up.
"""
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
import canpico_simulate as cs  # noqa: E402
from canpico import board, ecu, faults, simulator  # noqa: E402
from canpico.faults import Fault  # noqa: E402
from test_simulator import (FakeSim, heard, keepalives, node_reassemble, page_addresses,  # noqa: E402
                            request_records, run, sent, setup_lines)

BID = ecu.BROADCAST_ID
ROWS = simulator.rows_for(ecu.PROFILE_420R, simulator.HELD)


@pytest.fixture
def fake(monkeypatch):
    """test_simulator's fake port."""
    monkeypatch.setattr(board.serial, "Serial", FakeSim)
    monkeypatch.setattr(board.time, "sleep", lambda s: None)
    monkeypatch.setattr(board, "END_WAIT", 0.2)
    FakeSim.stuck, FakeSim.offline_after, FakeSim.last = False, None, None
    yield FakeSim
    FakeSim.offline_after = None


def statuses(b):
    return [ln.split(None, 11) for ln in b.out.splitlines() if ln.startswith("S ")]


def rows_between(b, t0, t1):
    """(ms, data) of the broadcast's frames queued from t0 up to t1. A fault line due at 200 ms is
    read just after row 4 goes out at 200 ms, so a fault's windows start at 201."""
    return [(at, f[3]) for at, f in sent(b, BID) if t0 <= at < t1]


def fault_run(monkeypatch, line, at=200, until=1500, more=(), heard_records=()):
    return run(monkeypatch, setup_lines() + keepalives(until) + [(at, line), (until, "END")] + list(more),
               heard_records)


# The board.

def test_silent_sends_nothing_but_still_acknowledges(monkeypatch):
    b = fault_run(monkeypatch, "F silent 600")
    assert [(m, t) for t, _, m in b.now_modes] == [("NORMAL", 0), ("ACK_ONLY", 200), ("NORMAL", 800), ("OFFLINE", 1500)]
    assert not rows_between(b, 201, 800) and rows_between(b, 800, 900)        # rows again at once
    during = [s for s in statuses(b) if s[10] == "silent"]
    assert during and "ACK_ONLY" in during[0][11]
    last = statuses(b)[-1]
    assert (int(last[8]), int(last[9]), last[10]) == (28, 1, "-")             # 7 cycles of rows held; one fault


def test_acknowledging_stops(monkeypatch):
    b = fault_run(monkeypatch, "F noack 400")
    assert [(m, t) for t, _, m in b.now_modes][1:3] == [("LISTEN_ONLY", 200), ("NORMAL", 600)]
    assert not rows_between(b, 201, 600) and rows_between(b, 600, 700)


def test_the_wrong_bitrate(monkeypatch):
    b = fault_run(monkeypatch, "F bitrate 300 BITRATE_250K_75")
    assert [(p, m, t) for t, p, m in b.now_modes][1:3] == [("250K_75", "NORMAL", 200), ("500K_75", "NORMAL", 500)]
    during = [p for at, f, p in zip(b.sent_at, b.sent, b.sent_profile) if 201 <= at < 500]
    after = [p for at, f, p in zip(b.sent_at, b.sent, b.sent_profile) if at >= 500]
    assert len(during) == 13 and set(during) == {"250K_75"} and set(after) == {"500K_75"}


def test_unknown_ids_in_the_gap(monkeypatch):
    b = fault_run(monkeypatch, "F unknown 410 18ff0003 1 2100000000000000")
    odd = sent(b, 0x18FF0003)
    assert len(odd) == 20 and all(200 <= at < 610 for at, _ in odd)          # 4 a cycle, 50 a second
    assert {f[1:] for _, f in odd} == {(True, False, bytes([0x21]) + bytes(7))}
    rows = [at % 80 for at, _ in sent(b, BID)]
    assert all(at % 80 not in rows for at, _ in odd)                         # never in a row's slot
    assert len(rows_between(b, 201, 610)) == 20                              # the rows go on


@pytest.mark.parametrize("line, check", [
    ("F short 410 3", lambda d, r: d == r[:3]),
    ("F short 410 0", lambda d, r: d == b""),
    ("F zeros 410", lambda d, r: len(d) == 8 and d[0] == r[0] and d[1:] == bytes(7)),
    ("F ones 410", lambda d, r: len(d) == 8 and d[0] == r[0] and d[1:] == b"\xff" * 7),
])
def test_malformed_rows(monkeypatch, line, check):
    b = fault_run(monkeypatch, line)
    during, after = rows_between(b, 201, 610), rows_between(b, 610, 1500)
    assert len(during) == 20 and all(check(d, ROWS[i % 4 + 1]) for i, (_, d) in enumerate(during))
    assert after and all(d == ROWS[d[0]] for _, d in after)                   # whole rows again


def test_rows_out_of_order(monkeypatch):
    b = fault_run(monkeypatch, "F order 330")
    assert [d[0] for _, d in rows_between(b, 201, 531)] == [4, 3, 2, 1] * 4
    assert [d[0] for _, d in rows_between(b, 531, 851)] == [1, 2, 3, 4] * 4
    assert all(d == ROWS[d[0]] for _, d in rows_between(b, 201, 531))       # each row whole


def test_late_answers(monkeypatch):
    reqs = request_records(0xF9, [0x8E, 0x8F], 400) + request_records(0xF9, [0x8E, 0x8F], 1300)
    b = fault_run(monkeypatch, "F late 600 120", at=100, more=[(0, "C 5 0")], heard_records=reqs)
    assert [at for at, _ in sent(b, ecu.REPLY_ID)] == [520, 1305]            # 120 ms in the fault, 5 after


def test_missing_answers(monkeypatch):
    reqs = request_records(0xF9, [0x8E, 0x8F], 400) + request_records(0xF9, [0x8E, 0x8F], 1300)
    b = fault_run(monkeypatch, "F missing 600", at=100, heard_records=reqs)
    assert [at for at, _ in sent(b, ecu.REPLY_ID)] == [1300]
    s = statuses(b)[-1]
    assert (s[3], s[4], s[8]) == ("1", "0", "1")                              # answered, unanswered, held


def test_short_answers(monkeypatch):
    addrs = page_addresses(0xF8)
    reqs = request_records(0xF8, addrs, 400) + request_records(0xF8, addrs, 1300)
    b = fault_run(monkeypatch, "F cut 600 2", at=100, heard_records=reqs)
    mem = simulator.memory_for(simulator.polled(simulator.HELD))
    whole = bytes([0x81]) + bytes(mem.get(0xF800 | a, 0) for a in addrs)
    replies = sent(b, ecu.REPLY_ID)
    cut = node_reassemble([f[3] for at, f in replies if at < 1000])
    assert cut == whole[:-2] and node_reassemble([f[3] for at, f in replies if at >= 1000]) == whole


def test_reply_frames_never_lose_the_0x81():
    shared = {}
    exec(simulator.SHARED, shared)
    msg = bytes([1, 0, 0, 0, 0, 0xF9, 0x8E])
    assert shared["reply_frames"]({}, msg, 7) == [bytes([1, 0x81]) + bytes(6)]


def test_silent_holds_answers_one_off_frames_and_answers_already_due(monkeypatch):
    reqs = request_records(0xF9, [0x8E, 0x8F], 100) + request_records(0xF9, [0x8E, 0x8F], 600)
    b = fault_run(monkeypatch, "F silent 1000", at=200, more=[(0, "C 500 0"), (700, "T 123 0 a501")],
                  heard_records=reqs)
    assert not sent(b, ecu.REPLY_ID) and not sent(b, 0x123)
    assert statuses(b)[-1][8] == str(3 + 48)            # the answer due at 600, the one at 600, the frame; 12 cycles


def test_a_new_fault_ends_the_last(monkeypatch):
    b = fault_run(monkeypatch, "F silent 1000", more=[(500, "F bitrate 300 BITRATE_125K_75")])
    assert [(p, m) for _, p, m in b.now_modes] == [
        ("500K_75", "NORMAL"), ("500K_75", "ACK_ONLY"), ("500K_75", "NORMAL"), ("125K_75", "NORMAL"),
        ("500K_75", "NORMAL"), (None, "OFFLINE")]
    assert statuses(b)[-1][9] == "2"


@pytest.mark.parametrize("line", ["F silent 1000", "F noack 1000"])
def test_the_guard_still_hears_another_ecu(monkeypatch, line):
    b = fault_run(monkeypatch, line, heard_records=[(400, heard(BID, True, bytes(8), 0))])
    assert b.out.rstrip().endswith("OFFLINE ecu") and b.now < 420 and b.modes[-1][1] == "OFFLINE"


def test_offline_when_stopped_during_a_fault(monkeypatch):
    b = run(monkeypatch, setup_lines() + [(200, "F silent 5000"), (400, "!")])
    assert b.out.rstrip().endswith("OFFLINE end") and b.modes[-1] == (None, "OFFLINE")
    b = run(monkeypatch, setup_lines() + [(200, "F noack 5000")])
    assert b.out.rstrip().endswith("OFFLINE quiet") and b.modes[-1] == (None, "OFFLINE")


# The faults as people write them.

@pytest.mark.parametrize("text, want", [
    ("silent for 3 s", Fault("silent", 3.0)),
    ("silent at 5 s for 3 s", Fault("silent", 3.0, 5.0)),
    ("noack for 500ms at 1s", Fault("noack", 0.5, 1.0)),
    ("bitrate 250k for 2 s", Fault("bitrate", 2.0, 0.0, 250000)),
    ("bitrate 1M for 2 s", Fault("bitrate", 2.0, 0.0, 1000000)),
    ("bitrate 125000 for 2 s", Fault("bitrate", 2.0, 0.0, 125000)),
    ("unknown 18FF0003 for 5 s", Fault("unknown", 5.0, 0.0, (0x18FF0003, True))),
    ("unknown 123 for 5 s", Fault("unknown", 5.0, 0.0, (0x123, False))),
    ("short 3 bytes for 1 s", Fault("short", 1.0, 0.0, 3)),
    ("short 0 for 1 s", Fault("short", 1.0, 0.0, 0)),
    ("zeros for 1 s", Fault("zeros", 1.0)),
    ("ones for 1 s", Fault("ones", 1.0)),
    ("order for 1 s", Fault("order", 1.0)),
    ("late 300 ms for 10 s", Fault("late", 10.0, 0.0, 300)),
    ("late 1 s for 10 s", Fault("late", 10.0, 0.0, 1000)),
    ("missing for 2 s", Fault("missing", 2.0)),
    ("cut 1 byte for 2 s", Fault("cut", 2.0, 0.0, 1)),
    ("SILENT for 1 s", Fault("silent", 1.0)),
])
def test_faults_are_read(text, want):
    assert faults.parse(text) == want


@pytest.mark.parametrize("text, says", [
    ("", "A fault:"),
    ("quiet for 1 s", "No fault quiet"),
    ("silent", "How long?"),
    ("silent for", "a time is missing"),
    ("silent for 3", "needs s or ms"),
    ("silent for x", "not a time"),
    ("silent for 0 s", "more than 0 s"),
    ("silent for 601 s", "at most 600 s"),
    ("silent 5 for 1 s", "Not understood: 5"),
    ("bitrate for 1 s", "needs a value"),
    ("bitrate 300k for 1 s", "A bitrate the CANPico has"),
    ("bitrate 500k for 1 s", "the simulation's own bitrate"),
    ("bitrate fast for 1 s", "Not a bitrate"),
    ("unknown 0CBB0001 for 1 s", "one of the ECU's IDs"),
    ("unknown 0CBE1101 for 1 s", "one of the ECU's IDs"),
    ("unknown 0CBE0111 for 1 s", "one of the ECU's IDs"),
    ("unknown 32E for 1 s", "one of the ECU's IDs"),
    ("unknown xyz for 1 s", "Not an ID"),
    ("short 8 for 1 s", "0 to 7 bytes"),
    ("short x for 1 s", "not a number of bytes"),
    ("late 0 ms for 1 s", "1 to 2000 ms"),
    ("late 3 s for 1 s", "1 to 2000 ms"),
    ("cut 0 for 1 s", "1 to 7 bytes"),
    ("cut 8 for 1 s", "1 to 7 bytes"),
])
def test_what_isnt_a_fault(text, says):
    with pytest.raises(faults.Invalid, match=says):
        faults.parse(text)


def test_checks_against_the_simulation():
    with pytest.raises(faults.Invalid, match="broadcast's own ID"):
        faults.parse("unknown 18FF0002 for 1 s", broadcast=(0x18FF0002, True))
    assert faults.parse("bitrate 500k for 1 s", bitrate=250000).value == 500000
    with pytest.raises(faults.Invalid, match="takes no value"):
        Fault("silent", 1.0, 0.0, 3).check()
    with pytest.raises(faults.Invalid, match="can't start before"):
        Fault("silent", 1.0, -1.0).check()


@pytest.mark.parametrize("fault, line", [
    (Fault("silent", 3.0), b"F silent 3000\n"),
    (Fault("noack", 0.25), b"F noack 250\n"),
    (Fault("bitrate", 2.0, 0.0, 250000), b"F bitrate 2000 BITRATE_250K_75\n"),
    (Fault("unknown", 1.0, 0.0, (0x18FF0003, True)), b"F unknown 1000 18ff0003 1 2100000000000000\n"),
    (Fault("unknown", 1.0, 0.0, (0x123, False)), b"F unknown 1000 123 0 2100000000000000\n"),
    (Fault("short", 1.0, 0.0, 3), b"F short 1000 3\n"),
    (Fault("late", 1.0, 0.0, 300), b"F late 1000 300\n"),
    (Fault("cut", 1.0, 0.0, 2), b"F cut 1000 2\n"),
    (Fault("order", 1.0), b"F order 1000\n"),
])
def test_the_boards_lines(fault, line):
    assert fault.line() == line


def test_descriptions():
    assert faults.parse("late 300 ms at 5 s for 10 s").describe() == "Late answers, 300 ms, for 10 s at 5 s"
    assert faults.parse("silent for 500 ms").describe() == "Silent for 500 ms"
    assert faults.parse("bitrate 250k at 2 s for 2 s").describe(when=False) == "Wrong bitrate, 250 kbit/s, for 2 s"
    assert faults.parse("cut 1 for 2 s").describe() == "Short answers, 1 byte, for 2 s"
    assert faults.parse("unknown 123 for 2 s").describe() == "Unknown IDs, 123, for 2 s"
    assert all(k.title and k.does and k.tests for k in faults.KINDS.values())


def test_overlapping():
    a, b, c = Fault("silent", 3.0, 1.0), Fault("order", 1.0, 4.0), Fault("late", 1.0, 4.5, 100)
    assert faults.overlapping([a, b]) is None
    assert faults.overlapping([c, b, a]) == (b, c)


# The laptop side.

def held_scene(t):
    return simulator.scene(ecu.PROFILE_420R, simulator.HELD)


def test_faults_go_to_the_board_at_their_times(fake):
    events = []
    r = simulator.simulate("x", held_scene, seconds=1.3, on_event=events.append,
                           faults=[Fault("order", 0.3, 0.6), Fault("silent", 0.2, 0.2)])
    assert not r.failed and r.state["faults"] == 2 and r.state.get("fault") is None
    sent_at = fake.last.faults
    assert [ln for _, ln in sent_at] == ["F silent 200", "F order 300"]
    assert 0.2 <= sent_at[0][0] < 0.35 and 0.6 <= sent_at[1][0] < 0.75
    inj = [e for e in events if isinstance(e, simulator.Injected)]
    assert [e.fault.kind for e in inj] == ["silent", "order"] and 0.2 <= inj[0].elapsed < 0.3


def test_a_fault_injected_while_it_runs(fake):
    sim, events = simulator.Simulation("x", on_event=lambda e: events.append(e)), []
    threading.Timer(0.3, sim.inject, (Fault("missing", 1.5, 99.0),)).start()   # at is ignored: now
    r = sim.run(held_scene, seconds=1.6)
    assert not r.failed and [ln for _, ln in fake.last.faults] == ["F missing 1500"]
    assert 0.3 <= fake.last.faults[0][0] < 0.45
    assert "missing" in [e.fault for e in events if isinstance(e, simulator.Progress)]


def test_no_stop_for_nothing_acknowledging_during_a_fault(fake, monkeypatch):
    """At a wrong bitrate nothing acknowledges the rows, by design: the check waits for the fault
    to end, and 1 s more."""
    fake.stuck = True
    r = simulator.Simulation("x", no_ack=0.4, faults=[Fault("bitrate", 1.0, 0.0, 250000)]).run(held_scene, seconds=1.8)
    assert not r.failed and r.why is None
    r = simulator.Simulation("x", no_ack=0.4, faults=[Fault("bitrate", 0.2, 0.0, 250000)]).run(held_scene, seconds=5)
    assert r.failed and "acknowledged a frame" in r.why and 1.6 <= r.elapsed < 3


# ./simulate.

def test_the_cli_injects_faults(fake, capsys):
    cs.main(["--bench", "--port", "x", "--seconds", "1.2", "--fault", "silent at 0.2 s for 0.3 s",
             "--fault", "late 200 ms at 0.6 s for 0.4 s"])
    out = capsys.readouterr().out
    assert [ln for _, ln in fake.last.faults] == ["F silent 300", "F late 400 200"]
    assert "Silent for 300 ms" in out and "Late answers, 200 ms, for 400 ms" in out and "faults 2 of 2" in out
    assert "The CANPico is offline." in out


@pytest.mark.parametrize("args, says", [
    (["--fault", "silent for x"], "not a time"),
    (["--fault", "unknown 0CBB0001 for 1 s"], "one of the ECU's IDs"),
    (["--fault", "bitrate 500k for 1 s"], "own bitrate"),
    (["--fault", "silent at 1 s for 2 s", "--fault", "order at 2 s for 1 s"], "one at a time"),
    (["--fault", "silent at 1 s for 2 s", "--seconds", "2"], "ends after the simulation"),
    (["--broadcast-id", "18FF0002", "--fault", "unknown 18FF0002 for 1 s"], "broadcast's own ID"),
])
def test_the_cli_refuses_a_fault_before_opening_the_board(fake, args, says):
    """With --seconds, so a missing check ends in 3 s rather than running until stopped."""
    with pytest.raises(SystemExit) as e:
        cs.main(["--bench", "--port", "x", "--seconds", "3"] + args)
    assert says in str(e.value) and fake.last is None


def test_the_cli_still_needs_bench(fake):
    with pytest.raises(SystemExit) as e:
        cs.main(["--fault", "silent for 1 s"])
    assert "--bench" in str(e.value) and fake.last is None


def test_the_fakes_status_line_is_the_boards():
    """The fake port's S line has the fields the board's has (parse_status reads both)."""
    state = {}
    simulator.parse_status("S 1 2 3 4 5 6 7 8 9 silent CAN(mode=CAN_MODE_ACK_ONLY, TEC=0, REC=0)", state)
    assert (state["held"], state["faults"], state["fault"]) == (8, 9, "silent")
    assert state["status"].startswith("CAN(mode=CAN_MODE_ACK_ONLY")
    simulator.parse_status("S 1 2 3 4 5 6 7 8 9 - CAN(x)", state)
    assert state["fault"] is None and time.monotonic()
