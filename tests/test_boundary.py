"""The device's transmit boundary (CAP-20, #34): the CANPico's programs sort what they hear from
other nodes, the laptop sorts a recorder's frames the same way, and a scenario's Mode fails a run
on any frame outside it, marking it."""
import json
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import canpico_simulate as cs  # noqa: E402
from canpico import boundary, ecu, flood, replayer, scenario, simulator  # noqa: E402
from test_capture import FakeCANPico, frame_record  # noqa: E402
from test_flood import BENCH, Bus, FakeFlood  # noqa: E402
from test_replay import FakeReplayer  # noqa: E402
from test_replay_board import Board  # noqa: E402
from test_simulator import FakeSim, heard, keepalives, node_request_frames, setup_lines  # noqa: E402

REQ = ecu.REQUEST_ID
SF = bytes([7, 1, 0, 0, 0, 0, 0xF8, 0x7C])          # a read request in one frame: one address
IDENTIFY = bytes([3]) + ecu.IDENTIFY + bytes(4)       # not a read request


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(scenario, "LISTEN", 0.2)
    FakeCANPico.records = []


def on_board(monkeypatch, frames, program="simulator", end_ms=1500, guard=True, start_ms=100):
    """Run a program under the stand-ins, hearing frames ((id, ext, data), one every 5 ms from
    start_ms); the state its lines give, and the board."""
    recs = [(start_ms + 5 * i, heard(cid, ext, data, (start_ms + 5 * i) * 1000))
            for i, (cid, ext, data) in enumerate(frames)]
    lines = keepalives(end_ms) + [(end_ms, "END")]
    if program == "simulator":
        b = Board(sorted(setup_lines() + lines, key=lambda x: x[0]), heard=recs)
        b.run(monkeypatch, simulator.code(ecu.PROFILE_420R, broadcast_id=(0x18FF0002, True)))
    elif program == "replayer":
        b = Board(lines, heard=recs, guard=guard).run(monkeypatch)
    else:
        b = Bus(lines, heard=recs).run(monkeypatch, flood.code(BENCH, "BITRATE_500K_75", guard))
    state = {}
    for ln in b.out.splitlines():
        boundary.parse_line(ln, state)
    return state, b


def on_laptop(frames):
    h = boundary.Listener()
    for i, (cid, ext, data) in enumerate(frames):
        h.frame(0.1 + 0.005 * i, cid, ext, data)
    return h


def kept(marked):
    return [(h.cid, h.ext, h.data, h.request) for h in marked]


MIXED = ([(REQ, True, SF)] + [(REQ, True, f) for f in node_request_frames(0xF8, list(range(20)))]
         + [(REQ, True, IDENTIFY), (REQ, True, bytes([0x25]) + bytes(7)), (0x123, False, b"\xa5"),
            (0x18FF0001, True, bytes([0x21]) + bytes(7)), (0x456, False, b"")])


# On the board.

def test_the_simulator_sorts_what_it_hears(monkeypatch):
    state, b = on_board(monkeypatch, MIXED)
    assert len(node_request_frames(0xF8, list(range(20)))) == 4
    assert state["requests"] == 5 and state["others"] == 5
    marked = state["marked"]
    assert kept(marked) == ([(REQ, True, SF, True)] + [(REQ, True, f, True) for f in node_request_frames(0xF8, list(range(20)))[:3]]
                            + [(c, e, d, False) for c, e, d in MIXED[5:]])
    assert [round(h.t * 1000) for h in marked][:2] == [100, 105]        # when it heard them, from its start
    assert b.out.endswith("OFFLINE end\n")
    assert any(f[0] == ecu.REPLY_ID for f in b.sent)                     # and the requests were answered


def test_it_marks_only_the_first_few(monkeypatch):
    frames = [(REQ, True, SF)] * 7 + [(0x100 + i, False, bytes([i])) for i in range(12)]
    state, b = on_board(monkeypatch, frames)
    assert state["requests"] == 7 and state["others"] == 12
    assert sum(h.request for h in state["marked"]) == boundary.MARK_REQUESTS == 4
    assert sum(not h.request for h in state["marked"]) == boundary.MARK_OTHERS == 8
    assert b.out.count("\nX ") == 12


def test_it_says_its_counts_only_when_they_change(monkeypatch):
    state, b = on_board(monkeypatch, [])
    assert [ln for ln in b.out.splitlines() if ln[:2] in ("H ", "X ")] == ["H 0 0"]
    state, b = on_board(monkeypatch, [(0x123, False, b"\x01")])      # heard before its first status
    assert [ln for ln in b.out.splitlines() if ln.startswith("H ")] == ["H 0 1"]
    assert b.out.count("\nS ") >= 3
    state, b = on_board(monkeypatch, [(0x123, False, b"\x01")], start_ms=1200, end_ms=2500)   # and after it
    assert [ln for ln in b.out.splitlines() if ln.startswith("H ")] == ["H 0 0", "H 0 1"]


def test_h_and_x_lines_go_with_the_status_in_one_write(monkeypatch):
    """Writing to USB costs the board per call: the simulator writes only in the broadcast's gap."""
    b = Board(sorted(setup_lines() + keepalives(1500) + [(1500, "END")], key=lambda x: x[0]),
              heard=[(100, heard(0x123, False, b"\x01", 100_000))])
    calls = []
    write = b.stdout.write
    b.stdout.write = lambda s: (calls.append(s), write(s))[1]
    b.run(monkeypatch, simulator.code(ecu.PROFILE_420R, broadcast_id=(0x18FF0002, True)))
    with_h = [c for c in calls if "\nH " in c or c.startswith("H ")]
    assert with_h and all(c.startswith("S ") for c in with_h)
    assert any(c.startswith("S ") and c.endswith("\nH 0 1\nX o 100 123 0 01\n") for c in calls)


def test_a_continuation_out_of_sequence_is_another_frame(monkeypatch):
    ff, c1, c2, c3 = node_request_frames(0xF8, list(range(20)))
    frames = [(REQ, True, f) for f in (ff, c1, c3, c2)]       # 3 before 2: the request is broken there
    state, _ = on_board(monkeypatch, frames)
    lap = on_laptop(frames)
    assert (state["requests"], state["others"]) == (lap.requests, lap.others) == (2, 2)


@pytest.mark.parametrize("seed", range(6))
def test_the_laptop_sorts_as_the_board_does(monkeypatch, seed):
    """Random traffic on the request ID and others, as ecu.RequestRule sorts it."""
    rng = random.Random(seed)
    frames = []
    for _ in range(60):
        k = rng.random()
        if k < 0.3:
            frames += [(REQ, True, f) for f in node_request_frames(rng.choice([0xF8, 0xF9, 0xFA]),
                                                                    rng.sample(range(256), rng.randint(1, 30)))]
        elif k < 0.6:
            first = rng.choice([0x07, 0x03, 0x10, 0x11, 0x21, 0x22, 0x2F, 0x30, 0x00, 0x08])
            frames.append((REQ, True, bytes([first]) + bytes(rng.choice([[1, 0, 0, 0, 0, 0xF8, 1], [4, 0, 0x0D, 0, 0, 0, 0],
                                                                         list(rng.randbytes(7))]))[:rng.choice([7, 7, 3, 0])]))
        elif k < 0.8:
            frames.append((rng.randrange(0x800), False, rng.randbytes(rng.randint(0, 8))))
        else:
            frames.append((rng.choice([0x18FF0001, REQ + 1, 0x0CBE1100]), True, rng.randbytes(8)))
    rule = ecu.RequestRule()
    want = sum(1 for c, e, d in frames if c == REQ and e and rule.allows(c, e, d))
    state, _ = on_board(monkeypatch, frames, end_ms=2000)
    lap = on_laptop(frames)
    assert state["requests"] == lap.requests == want
    assert state["others"] == lap.others == len(frames) - want
    assert kept(state["marked"]) == kept(lap.marked)


@pytest.mark.parametrize("program", ["replayer", "flood"])
def test_the_replayer_and_the_flood_sort_when_they_guard(monkeypatch, program):
    state, b = on_board(monkeypatch, MIXED[:1] + MIXED[5:], program)
    assert state["requests"] == 1 and state["others"] == 5
    assert kept(state["marked"]) == [(REQ, True, SF, True)] + [(c, e, d, False) for c, e, d in MIXED[5:]]
    assert b.out.endswith("OFFLINE end\n")


def test_without_the_guard_the_replayer_hears_nothing(monkeypatch):
    state, b = on_board(monkeypatch, MIXED, "replayer", guard=False)
    assert state == {"requests": 0, "others": 0} and b.recv_calls == 0


@pytest.mark.parametrize("program", ["simulator", "replayer", "flood"])
def test_the_ecus_own_frames_stop_it_uncounted(monkeypatch, program):
    state, b = on_board(monkeypatch, [(0x123, False, b"\x01"), (ecu.BROADCAST_ID, True, bytes(8))], program)
    assert b.out.endswith("OFFLINE ecu\n") and state["others"] == 1 and state["requests"] == 0


# On the laptop.

def test_the_board_lines():
    st = {}
    assert boundary.parse_line("H 3 1", st) and st == {"requests": 3, "others": 1}
    assert boundary.parse_line("X r 120 cbe1101 1 070100000000f87c", st)
    assert boundary.parse_line("X o 300 123 0 -", st)
    assert st["marked"] == [boundary.Heard(0.12, REQ, True, SF, True), boundary.Heard(0.3, 0x123, False, b"", False)]
    for bad in ("H 3", "H x 1", "X q 1 2 1 00", "X o 1 zz 0 00", "X o 1 123 0 0", "S 1 2 3", ""):
        assert not boundary.parse_line(bad, st)
    assert st["requests"] == 3 and len(st["marked"]) == 2


def test_a_marked_frame_for_people():
    h = boundary.Heard(1.234, 0x123, False, b"\x01\xa5", False)
    assert h.text() == "123 [2] 01 A5 at 1.23 s"
    assert boundary.Heard(0.5, REQ, True, b"", True).text() == "0CBE1101 [0] at 0.50 s"
    assert h.to_dict() == {"t": 1.234, "id": "123", "data": "01a5", "read_request": False}


@pytest.mark.parametrize("text, mode", [("LISTEN", "LISTEN"), ("listen ack", "LISTEN ACK"), ("LISTEN+ACK", "LISTEN ACK"),
                                        ("  Poll ", "POLL"), ("listen   ACK", "LISTEN ACK")])
def test_modes_as_people_write_them(text, mode):
    assert boundary.mode(text) == mode


@pytest.mark.parametrize("text", ["", "ACK", "LISTENACK", "POLLING", "listen only"])
def test_what_isnt_a_mode(text):
    with pytest.raises(boundary.Invalid, match="LISTEN, LISTEN ACK or POLL"):
        boundary.mode(text)


def test_what_each_mode_allows():
    r = boundary.Heard(0, REQ, True, SF, True)
    o = boundary.Heard(0, 0x123, False, b"", False)
    assert boundary.outside("POLL", 5, 2, [r, o]) == (2, [o])
    assert boundary.outside("LISTEN ACK", 5, 2, [r, o]) == (7, [r, o])
    assert boundary.outside("LISTEN", 0, 0, []) == (0, [])
    assert boundary.checks("POLL") == [("others", "=", 0)]
    assert boundary.checks("LISTEN") == boundary.checks("LISTEN ACK") == [("others", "=", 0), ("requests", "=", 0)]
    assert boundary.allowed("POLL") == "read requests on 0CBE1101"


def test_the_listener_leaves_out_the_ecus_frames():
    lap = on_laptop([(ecu.BROADCAST_ID, True, bytes(8)), (ecu.REPLY_ID, True, bytes(8)), (0x32E, False, bytes(8)),
                     (0x123, False, b"")])
    assert (lap.requests, lap.others) == (0, 1)


# Scenarios.

def sc(body, head="Title: T\n"):
    return scenario.parse(head + body, "t.scenario")


def test_the_mode_heading():
    s = sc("listen 1 s\n  expect heard = 0\nwait 1 s\nacknowledge 1 s\n", "Title: T\nMode: listen ack\n")
    assert s.mode == "LISTEN ACK"
    assert [[(c.text(), c.boundary, c.line) for c in st.checks] for st in s.steps] == [
        [("heard = 0", False, 4), ("others = 0", True, 2), ("requests = 0", True, 2)], [],
        [("others = 0", True, 2), ("requests = 0", True, 2)]]
    p = sc("simulate 420R for 1 s\n", "Title: T\nMode: POLL\n")
    assert [c.text() for c in p.steps[0].checks] == ["others = 0"]
    assert sc("listen 1 s\n").mode is None and sc("listen 1 s\n").steps[0].checks == []
    assert sc("listen 1 s\n", "Title: T\nMode: LISTEN\n").mode == "LISTEN"


@pytest.mark.parametrize("head, body, wanted", [
    ("Mode: ACK\n", "listen 1 s\n", "Line 2: the Mode is the device's: LISTEN, LISTEN ACK or POLL"),
    ("Mode: POLL\nMode: POLL\n", "listen 1 s\n", "Line 3: Mode twice"),
    ("Mode: LISTEN\n", "listen 1 s\nsend for 1 s\n  frame 123 00 every 10 ms\n",
     "Line 4: a device in LISTEN acknowledges nothing: nothing can be sent to it"),
    ("Mode: LISTEN\n", "simulate 420R for 1 s\n", "Line 3: a device in LISTEN acknowledges nothing"),
    ("Device: POLL\n", "listen 1 s\n", "Line 2: no heading Device: Title, About, Needs, Mode"),
])
def test_what_isnt_a_mode_heading(head, body, wanted):
    with pytest.raises(scenario.Invalid, match=wanted):
        sc(body, "Title: T\n" + head)


def run(s):
    return scenario.run(s, "/dev/fake", firmware="MicroPython v1.16-canpico", version="9.9")


def test_a_listen_step_inside_the_boundary(fake, quick):
    FakeCANPico.records = [frame_record(10_000 + i * 1000, REQ, True, False, f)
                           for i, f in enumerate([SF] + node_request_frames(0xF8, list(range(20))))]
    r = run(sc("listen 0.3 s\n", "Title: T\nMode: POLL\n"))
    o = r.outcomes[0]
    assert r.result == "passed" and o.counts["requests"] == 5 and o.counts["others"] == 0 and o.outside == []


def test_a_frame_outside_fails_the_run_and_is_marked(fake, quick, tmp_path):
    FakeCANPico.records = [frame_record(10_000, REQ, True, False, SF), frame_record(20_000, 0x123, False, False, b"\xa5"),
                           frame_record(30_000, ecu.BROADCAST_ID, True, False, bytes(8))]
    s = sc("listen 0.3 s\n  expect heard >= 3\n", "Title: T\nMode: LISTEN ACK\n")
    r = run(s)
    o = r.outcomes[0]
    assert r.result == "failed" and r.why is None and not o.failed           # a check failed: the run went on
    assert o.counts["requests"] == 1 and o.counts["others"] == 1 and o.counts["ecu"] == 1   # the ECU's isn't the device's
    assert [(h.cid, h.request) for h in o.outside] == [(REQ, True), (0x123, False)]
    md = r.to_markdown()
    assert "- **The device's mode:** LISTEN ACK, so it may send nothing but acknowledgements" in md
    assert "| other frames heard (in LISTEN ACK) | = 0 | 1 | FAIL |" in md
    assert "| frames of read requests heard (in LISTEN ACK) | = 0 | 1 | FAIL |" in md
    assert "Outside LISTEN ACK's boundary, the first heard:" in md and "- 123 [1] A5 at " in md
    d = r.to_dict()
    assert d["scenario"]["mode"] == "LISTEN ACK"
    st = d["steps"][0]
    assert [c["boundary"] for c in st["checks"]] == [False, True, True]
    assert [x["id"] for x in st["outside"]] == ["0CBE1101", "123"] and st["outside"][1]["data"] == "a5"
    assert json.loads(json.dumps(d)) == d


def test_poll_allows_read_requests_only(fake, quick):
    FakeCANPico.records = [frame_record(10_000, REQ, True, False, SF), frame_record(20_000, REQ, True, False, IDENTIFY)]
    r = run(sc("listen 0.3 s\n", "Title: T\nMode: POLL\n"))
    o = r.outcomes[0]
    assert r.result == "failed" and [(h.data, h.request) for h in o.outside] == [(IDENTIFY, False)]


def test_without_a_mode_nothing_is_judged(fake, quick):
    FakeCANPico.records = [frame_record(20_000, 0x123, False, False, b"\xa5")]
    r = run(sc("listen 0.3 s\n"))
    assert r.result == "passed" and r.outcomes[0].counts["others"] == 1 and r.outcomes[0].outside == []


HEARD = b"H 3 1\nX r 120 cbe1101 1 070100000000f87c\nX o 300 123 0 a5\n"


@pytest.mark.parametrize("mode, result, outside", [("POLL", "failed", [0x123]), ("LISTEN ACK", "failed", [REQ, 0x123])])
def test_a_simulate_step_judged_by_what_the_board_heard(fake, quick, monkeypatch, mode, result, outside):
    monkeypatch.setattr(FakeSim, "heard", HEARD)
    r = run(sc("simulate 420R for 0.3 s broadcast 18FF0002\n", f"Title: T\nMode: {mode}\n"))
    o = r.outcomes[0]
    assert r.result == result and o.counts["requests"] == 3 and o.counts["others"] == 1
    assert [h.cid for h in o.outside] == outside


def test_a_simulate_step_inside_the_boundary(fake, quick, monkeypatch):
    monkeypatch.setattr(FakeSim, "heard", b"H 3 0\nX r 120 cbe1101 1 070100000000f87c\n")
    r = run(sc("simulate 420R for 0.3 s broadcast 18FF0002\n", "Title: T\nMode: POLL\n"))
    assert r.result == "passed" and r.outcomes[0].outside == []


def test_send_and_flood_steps_too(fake, quick, monkeypatch):
    monkeypatch.setattr(FakeReplayer, "heard", b"H 0 2\nX o 50 123 0 a5\nX o 60 18ff0003 1 21\n")
    monkeypatch.setattr(FakeFlood, "heard", b"H 1 0\nX r 50 cbe1101 1 070100000000f87c\n")
    s = sc("send for 0.2 s\n  frame 18FF0001 21 every 10 ms\nflood for 0.3 s at max\n  ids 18FF0001\n  data 21\n",
           "Title: T\nMode: LISTEN ACK\n")
    r = run(s)
    a, b = r.outcomes
    assert r.result == "failed"
    assert (a.counts["requests"], a.counts["others"]) == (0, 2) and [h.cid for h in a.outside] == [0x123, 0x18FF0003]
    assert (b.counts["requests"], b.counts["others"]) == (1, 0) and [h.cid for h in b.outside] == [REQ]


def test_the_starter_set_says_the_devices_mode():
    modes = {s.name: s.mode for s in (scenario.load(p) for p in sorted(Path(scenario.starter_folder()).glob("*.scenario")))}
    assert modes == {"acknowledged.scenario": "LISTEN ACK", "busy-bus.scenario": "LISTEN ACK",
                     "flood.scenario": "LISTEN ACK", "node-faults.scenario": "LISTEN ACK",
                     "node-polling.scenario": "POLL", "quiet-bus.scenario": None}


# ./simulate and the simulator's events.

def test_simulate_says_what_it_heard(fake, monkeypatch, capsys):
    monkeypatch.setattr(FakeSim, "heard", HEARD)
    events = []
    r = simulator.simulate("/dev/fake", lambda t: simulator.scene(ecu.PROFILE_420R, simulator.HELD),
                           seconds=1.2, broadcast_id=(0x18FF0002, True), on_event=events.append)
    assert r.state["requests"] == 3 and r.state["others"] == 1
    p = [e for e in events if isinstance(e, simulator.Progress)]
    assert p and p[-1].requests == 3 and p[-1].others == 1
    cs.main(["--bench", "--port", "/dev/fake", "--seconds", "1", "--broadcast-id", "18FF0002"])
    out = capsys.readouterr().out
    assert "heard from other nodes: 3 frames of read requests, 1 others" in out
    assert "not a read request: 123 [1] A5 at 0.30 s" in out and "not a read request: 0CBE1101" not in out


def test_replayer_and_flood_keep_what_they_heard():
    st = {}
    replayer.parse_status("S 1 1 0 0 CAN()\nH 0 1\nX o 5 123 0 a5\n", st)
    assert st["others"] == 1 and st["marked"][0].cid == 0x123
    st = {}
    flood.parse_status("S 1 2 3 3 0 99 0 CAN()\nH 2 0\n", st)
    assert st["requests"] == 2 and st["sent"] == 3
