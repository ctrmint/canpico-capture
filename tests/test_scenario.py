"""Scenarios (CAP-19, #28): the format, the runner against the fake CANPico, the reports, the
command line and the starter set."""
import json
import os
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
import canpico_scenario  # noqa: E402
from canpico import board, ecu, faults, scenario  # noqa: E402
from canpico.stopping import Stop  # noqa: E402
from conftest import FakeBoard  # noqa: E402
from test_capture import FakeCANPico, frame_record  # noqa: E402
from test_replay import FakeReplayer  # noqa: E402
from test_simulator import FakeSim  # noqa: E402
from test_flood import FakeFlood  # noqa: E402

ROOT = Path(__file__).parents[1]


def sc(body, head="Title: T\n"):
    return scenario.parse(head + body, "t.scenario")


@pytest.fixture
def quick(monkeypatch):
    """The car guard's 2 s of listening, shortened for the tests, and a quiet bus (the fake's own
    made-up frames include the ECU's broadcast)."""
    monkeypatch.setattr(scenario, "LISTEN", 0.2)
    FakeCANPico.records = []


# The format.

def test_a_scenario_is_read():
    s = scenario.parse("""# A comment
Title: Made-up frames
About: A test.
Needs: a node acknowledging

listen 2 s            # a comment here too
  expect heard = 0
  expect heard 18FF0001 >= 3
send for 500 ms
  frame 18FF0001 21 00 01 every 10 ms
  frame 0x123 A5 every 0.1 s
  expect sent = all
simulate 620r for 1.5s held delay 20 ms unanswered 10 % broadcast 18FF0002
  expect answered >= 1
simulate 420R for 1 s broadcast off
acknowledge 3s
wait 1 s
""", "x.scenario")
    assert (s.title, s.about, s.needs, s.name) == ("Made-up frames", "A test.", "a node acknowledging", "x.scenario")
    assert [st.kind for st in s.steps] == ["listen", "send", "simulate", "simulate", "acknowledge", "wait"]
    assert [st.seconds for st in s.steps] == [2, 0.5, 1.5, 1, 3, 1]
    assert [st.line for st in s.steps] == [6, 9, 13, 15, 16, 17]
    listen, send, sim, quiet = s.steps[:4]
    assert [c.text() for c in listen.checks] == ["heard = 0", "heard 18FF0001 >= 3"]
    assert listen.checks[1].cid == (0x18FF0001, True)
    assert [(f.cid, f.ext, f.datas, f.period) for f in send.frames] == [
        (0x18FF0001, True, [bytes([0x21, 0, 1])], 0.01), (0x123, False, [b"\xa5"], 0.1)]
    assert send.checks[0].value == "all"
    assert (sim.car, sim.held, sim.delay_ms, sim.unanswered, sim.broadcast) == ("620R", True, 20, 10, (0x18FF0002, True))
    assert quiet.broadcast == "off" and not quiet.held
    assert s.transmits and [st.transmits for st in s.steps] == [False, True, True, True, False, False]
    assert s.seconds == pytest.approx(2 + 0.5 + 1.5 + 1 + 3 + 1 + 3 * scenario.LISTEN)
    assert s.steps[1].describe() == "Send 18FF0001 every 10 ms and 123 every 100 ms for 500 ms"
    assert sim.describe() == ("Simulate the 620R for 1.5 s, held values, answers after 20 ms, 10% unanswered, "
                              "broadcast on 18FF0002")
    assert len(s.digest) == 64


def test_listening_only_doesnt_transmit():
    s = sc("listen 1 s\nacknowledge 1 s\nwait 1 s\n")
    assert not s.transmits and s.seconds == 3


@pytest.mark.parametrize("body, wanted", [
    ("", "No steps"),
    ("listen 1 s\n", None),
    ("fly 1 s\n", "Line 2: no step fly"),
    ("listen\n", "Line 2: a time is missing"),
    ("listen 1\n", "Line 2: a time needs s or ms"),
    ("listen 1 h\n", "Line 2: a time needs s or ms"),
    ("listen x s\n", "Line 2: not a time"),
    ("listen 0 s\n", "Line 2: a step lasts more than 0 s"),
    ("listen 3601 s\n", "at most 3600 s"),
    ("listen 1 s now\n", "Line 2: not understood: now"),
    ("  expect heard = 0\n", "Line 2: an indented line belongs under a step"),
    ("listen 1 s\n  expect sent = 0\n", "Line 3: a listen step counts heard"),
    ("listen 1 s\n  expect heard 0\n", "Line 3: expect <count>"),
    ("listen 1 s\n  expect heard == 0\n", "Line 3: expect <count>"),
    ("listen 1 s\n  expect heard = -1\n", "Line 3: not a whole number"),
    ("listen 1 s\n  expect heard = all\n", "Line 3: 'all' is a send step's"),
    ("listen 1 s\n  expect heard 3FFFFFFF = 1\n", "Line 3: Not an ID"),
    ("listen 1 s\n  expect heard zz = 1\n", "Line 3: expect <count>"),
    ("listen 1 s\n  expect\n", "Line 3: expect what?"),
    ("listen 1 s\n  frame 123 00 every 10 ms\n", "Line 3: frame lines belong under a send step"),
    ("listen 1 s\n  bark\n", "Line 3: under a step"),
    ("wait 1 s\n  expect heard = 0\n", "Line 3: a wait has nothing to check"),
    ("send 1 s\n", "Line 2: send for <time>"),
    ("send for 1 s\n", "Line 2: a send step needs a frame line"),
    ("send for 1 s\n  frame 123 00\n", "Line 3: frame <ID> <bytes> every <time>"),
    ("send for 1 s\n  frame every 10 ms\n", "Line 3: frame <ID> <bytes> every <time>"),
    ("send for 1 s\n  frame 123 0g every 10 ms\n", "Line 3: Not hex bytes"),
    ("send for 1 s\n  frame 123 00 00 00 00 00 00 00 00 00 every 10 ms\n", "Line 3: At most 8 bytes"),
    ("send for 1 s\n  frame 123 00 every 0.5 ms\n", "Line 3: A period of 1 ms at least"),
    ("send for 1 s\n  frame 123 00 every 0 ms\n", "Line 3: a period of 1 ms at least"),
    ("send for 1 s\n  frame 123 00 every 10 ms soon\n", "Line 3: not understood: soon"),
    ("send for 1 s\n  frame 0CBE1101 02 00 every 10 ms\n", "Line 3: Only read requests on 0x0CBE1101"),
    ("simulate 420R 1 s\n", "Line 2: simulate <car> for <time>"),
    ("simulate 999R for 1 s\n", "Line 2: no car 999R"),
    ("simulate 420R for 1 s delay 2 s\n", "Line 2: a delay of 0 to 1000 ms"),
    ("simulate 420R for 1 s unanswered 101 %\n", "Line 2: unanswered <0 to 100> %"),
    ("simulate 420R for 1 s unanswered\n", "Line 2: unanswered <0 to 100> %"),
    ("simulate 420R for 1 s broadcast\n", "Line 2: broadcast <ID> or broadcast off"),
    ("simulate 420R for 1 s fast\n", "Line 2: not understood: fast"),
    ("simulate 420R for 1 s\n  expect heard = 0\n", "Line 3: a simulate step counts sent"),
    ("listen 1 s\n  fault silent for 1 s\n", "Line 3: fault lines belong under a simulate step"),
    ("simulate 420R for 5 s\n  fault quiet for 1 s\n", "Line 3: No fault quiet"),
    ("simulate 420R for 5 s\n  fault silent\n", "Line 3: How long?"),
    ("simulate 420R for 5 s\n  fault silent at 4 s for 2 s\n", "Line 3: Silent for 2 s at 4 s ends after the step"),
    ("simulate 420R for 5 s\n  fault silent at 1 s for 2 s\n  fault order at 2 s for 1 s\n",
     "Line 4: faults come one at a time"),
    ("simulate 420R for 5 s\n  fault unknown 0CBB0001 for 1 s\n", "Line 3: 0CBB0001 is one of the ECU's IDs"),
    ("simulate 420R for 5 s broadcast 18FF0002\n  fault unknown 18FF0002 for 1 s\n",
     "Line 3: 18FF0002 is the broadcast's own ID"),
    ("simulate 420R for 5 s\n  fault late for 1 s\n", "Line 3: Late answers needs a value"),
    ("simulate 420R for 5 s\n  bark\n", "or fault under simulate"),
    ("flood 1 s at max\n  ids 123\n", "Line 2: flood for <time> at"),
    ("flood for 1 s at\n  ids 123\n", "Line 2: flood for <time> at"),
    ("flood for 1 s at fast\n  ids 123\n", "Line 2: flood for <time> at"),
    ("flood for 1 s at 0 fps\n  ids 123\n", "Line 2: a rate of 1 to 20000 fps"),
    ("flood for 1 s at 20001 fps\n  ids 123\n", "Line 2: a rate of 1 to 20000 fps"),
    ("flood for 1 s at 101 %\n  ids 123\n", "Line 2: a load of more than 0"),
    ("flood for 1 s at max\n", "Line 2: a flood step needs an ids line"),
    ("flood for 1 s\n  ids 123\n", "Line 2: flood for <time> at"),
    ("flood for 1 s at max\n  ids\n", "Line 3: ids <ID>"),
    ("flood for 1 s at max\n  ids 123 random\n", "Line 3: random IDs need a range"),
    ("flood for 1 s at max\n  ids 100-1FF often\n", "Line 3: ids <ID>"),
    ("flood for 1 s at max\n  ids 100-18FF0000\n", "Line 3: both ends 11-bit"),
    ("flood for 1 s at max\n  ids 1FF-100\n", "Line 2: A range from a lower ID"),
    ("flood for 1 s at max\n  ids 0CBE1101\n", "Line 2: No flood on 0x0CBE1101"),
    ("flood for 1 s at max\n  ids 123\n  data zz\n", "Line 4: Not hex bytes"),
    ("flood for 1 s at max\n  ids 123\n  data 21 counter length\n", "Line 4: length <0 to 8>"),
    ("flood for 1 s at max\n  ids 123\n  data 21 counter length 9\n", "Line 4: length <0 to 8>"),
    ("flood for 1 s at max\n  ids 123\n  data 21 counter soon\n", "Line 4: not understood: soon"),
    ("flood for 1 s at max\n  ids 123\n  data 00 00 00 00 00 00 00 00 counter\n", "Line 2: No bytes left"),
    ("flood for 1 s at max\n  ids 123\n  burst 5 every 10 ms\n", "Line 4: a burst line, or a pace"),
    ("flood for 1 s\n  ids 123\n  burst 5\n", "Line 4: burst <n> every <time>"),
    ("flood for 1 s\n  ids 123\n  burst 33 every 10 ms\n", "Line 2: Bursts of 1 to 32"),
    ("flood for 1 s at max\n  ids 123\n  frame 123 00 every 10 ms\n", "Line 4: frame lines belong under a send"),
    ("flood for 1 s at max\n  ids 123\n  bark\n", "Line 4: under a flood step"),
    ("flood for 1 s at max\n  ids 123\n  expect heard = 0\n", "Line 4: a flood step counts made"),
    ("listen 1 s\n  ids 123\n", "Line 3: under a step"),
])
def test_what_isnt_read(body, wanted):
    if wanted is None:
        sc(body)
        return
    with pytest.raises(scenario.Invalid) as e:
        sc(body)
    assert wanted in str(e.value)


@pytest.mark.parametrize("head, wanted", [
    ("", "No Title: line"),
    ("Title:\n", "No Title: line"),
    ("Title: a\nTitle: b\n", "Line 2: Title twice"),
    ("Title: a\nAuthor: me\n", "Line 2: no heading Author"),
])
def test_the_heading(head, wanted):
    with pytest.raises(scenario.Invalid) as e:
        scenario.parse(head + "listen 1 s\n")
    assert wanted in str(e.value)


def test_a_heading_after_the_steps_is_a_step():
    with pytest.raises(scenario.Invalid) as e:
        scenario.parse("Title: a\nlisten 1 s\nAbout: late\n")
    assert "Line 3: no step About:" in str(e.value)


def test_flood_steps_are_read():
    s = sc("flood for 10 s at max\n  ids 18FF0001\n  data 21 counter\n"
           "flood for 5 s at 2000 fps\n  ids 100-1FF\n  data 21 00 random length 6\n"
           "flood for 5 s at 50%\n  ids 0CBE1100-0CBE1102 random\n"
           "flood for 5 s\n  ids 123\n  burst 20 every 50 ms\n")
    assert s.transmits and s.seconds == 25 + 4 * 2
    a, b, c, d = s.steps
    assert (a.pace, a.plan.lo, a.plan.ext, a.plan.lead, a.plan.fill, a.plan.rate) == ("max", 0x18FF0001, True,
                                                                                     b"\x21", "counter", 0)
    assert (b.pace, b.plan.pick, b.plan.lo, b.plan.hi, b.plan.ext, b.plan.dlc) == ("rate", "range", 0x100, 0x1FF,
                                                                                    False, 6)
    assert (c.pace, c.load, c.plan.pick, c.plan.rate) == ("load", 50, "random", 0)
    assert (d.pace, d.plan.burst, d.plan.every) == ("burst", 20, 50)
    assert a.describe() == "Flood 18FF0001 for 10 s, 8 bytes: 21, then a counter, as fast as the bus takes them"
    assert b.describe() == "Flood 100 to 1FF in turn for 5 s, 6 bytes: 21 00, then random bytes, 2,000 a second"
    assert c.describe() == ("Flood 0CBE1100 to 0CBE1102 at random, skipping 0CBE1101 for 5 s, 8 bytes of zeros, "
                            "50% of the bus")
    assert d.describe() == "Flood 123 for 5 s, 8 bytes of zeros, bursts of 20 every 50 ms"


def test_unanswered_with_the_percent_sign_attached():
    assert sc("simulate 420R for 1 s unanswered 25%\n").steps[0].unanswered == 25


def test_a_listing(tmp_path):
    (tmp_path / "b.scenario").write_text("Title: B\nlisten 1 s\n")
    (tmp_path / "a.scenario").write_text("Title: A\nnonsense\n")
    (tmp_path / "c.txt").write_text("Title: C\nlisten 1 s\n")
    found = scenario.listing(str(tmp_path))
    assert [os.path.basename(p) for p, _ in found] == ["a.scenario", "b.scenario"]
    assert isinstance(found[0][1], scenario.Invalid) and found[1][1].title == "B"
    assert scenario.listing(str(tmp_path / "none")) == []


# The starter set.

STARTER = sorted((ROOT / "scenarios").glob("*.scenario"))


def test_the_starter_set_is_there():
    assert [p.name for p in STARTER] == ["acknowledged.scenario", "busy-bus.scenario", "flood.scenario",
                                         "node-faults.scenario", "node-polling.scenario", "quiet-bus.scenario"]
    assert scenario.starter_folder() == str(ROOT / "scenarios")


@pytest.mark.parametrize("path", STARTER, ids=lambda p: p.name)
def test_the_starter_set_is_made_up_and_safe_on_the_bench(path):
    """Every starter scenario reads, says what it needs and checks something; its frames are on
    bench IDs, never the ECU's, with byte 0 outside the broadcast's row numbers, so a CAN node
    can't take them for an ECU's broadcast. Only node-polling and node-faults simulate the ECU, on
    its own IDs, and say a display shows it; node-faults's unknown ID isn't one of the ECU's."""
    s = scenario.load(str(path))
    assert s.title and s.about and s.needs
    assert all(st.checks for st in s.steps if st.kind != "wait")
    for st in s.steps:
        for f in st.frames:
            assert f.cid not in (ecu.BROADCAST_ID, ecu.REQUEST_ID, ecu.REPLY_ID, 0x32E)
            assert all(d[:1] and d[0] not in (*range(1, 9), 0xFF) for d in f.datas)
        if st.kind == "flood":
            p = st.plan
            assert not ({p.lo, p.last} & {ecu.BROADCAST_ID, ecu.REQUEST_ID, ecu.REPLY_ID, 0x32E})
            assert not (p.lo <= ecu.BROADCAST_ID <= p.last or p.lo <= 0x32E <= p.last)
            assert p.lead[:1] and p.lead[0] not in (*range(1, 9), 0xFF)
        if st.kind == "simulate":
            assert path.name in ("node-faults.scenario", "node-polling.scenario") and "display" in s.needs
            assert path.name != "node-polling.scenario" or "POLL" in s.needs
            for f in st.faults:
                assert f.value is None or f.kind != "unknown" or f.value not in faults.ECU_IDS


# Running, against the fake CANPico.

def run(s, **kw):
    events = []
    r = scenario.run(s, "/dev/fake", on_event=events.append, firmware="MicroPython v1.16-canpico", version="9.9",
                     **kw)
    return r, events


def test_a_listen_step_counts_what_it_hears(fake, quick):
    FakeCANPico.records = [frame_record(i * 10_000, 0x18FF0001, True, False, bytes([0x21, i])) for i in range(30)] + [
        frame_record(400_000, 0x123, False, False, b"\xa5")]
    s = sc("listen 0.3 s\n  expect heard = 31\n  expect heard 18FF0001 = 30\n  expect heard 123 >= 1\n"
           "  expect ids = 2\n  expect errors = 0\n  expect ecu = 0\n  expect heard 456 = 0\n")
    r, events = run(s)
    o = r.outcomes[0]
    assert r.result == "passed" and o.passed and not o.failed and o.why is None
    assert o.counts["heard"] == 31 and o.counts["by_id"] == {"18FF0001": 30, "123": 1}
    assert [(c.text(), g, p) for c, w, g, p in o.checks][-1] == ("heard 456 = 0", 0, True)
    assert [type(e).__name__ for e in events if not isinstance(e, scenario.StepProgress)] == [
        "RunStarted", "StepStarted", "StepEnded", "RunEnded"]
    assert b"LISTEN_ONLY" in FakeCANPico.last.written       # listen-only
    assert FakeCANPico.last.closed                          # and finished


def test_a_failed_check_fails_the_run_but_it_carries_on(fake, quick):
    s = sc("listen 0.2 s\n  expect heard >= 5\nlisten 0.2 s\n  expect heard = 0\n")
    r, _ = run(s)
    assert r.result == "failed" and r.why is None
    assert [o.passed for o in r.outcomes] == [False, True]
    c, wanted, got, passed = r.outcomes[0].checks[0]
    assert (wanted, got, passed) == (5, 0, False)


def test_acknowledging(fake, quick):
    r, _ = run(sc("acknowledge 0.2 s\n  expect heard = 0\n"))
    assert r.result == "passed" and b"ACK_ONLY" in FakeCANPico.last.written


def test_a_send_step_listens_first_then_sends_everything(fake, quick):
    s = sc("send for 0.3 s\n  frame 18FF0001 21 01 every 10 ms\n  frame 123 A5 every 100 ms\n"
           "  expect sent = all\n  expect planned = 33\n  expect skipped = 0\n  expect tec = 0\n")
    r, events = run(s)
    o = r.outcomes[0]
    assert r.result == "passed", (o.why, o.checks)
    assert o.counts["planned"] == 33 and o.counts["sent"] == 33 and o.counts["handed"] == 33
    assert o.guard == {"heard": 0, "ecu": 0}
    kinds = [type(e).__name__ for e in events if not isinstance(e, scenario.StepProgress)]
    assert kinds == ["RunStarted", "Guarding", "StepStarted", "StepEnded", "RunEnded"]
    sent = FakeReplayer.last.frames
    assert len(sent) == 33 and {f[0] for f in sent} == {0x18FF0001, 0x123}
    assert b"\nguard = True\n" in FakeReplayer.last.written     # the car guard on the board


def test_the_ecus_traffic_stops_the_run_before_it_transmits(fake, quick):
    """The car guard: the ECU's broadcast in the 2 s of listening, and the run stops there; the
    send step's replayer is never started."""
    FakeCANPico.records = [frame_record(100_000, ecu.BROADCAST_ID, True, False, bytes([1, 0, 0, 0, 0, 0, 0, 0]))]
    FakeReplayer.last = None
    s = sc("listen 0.2 s\nsend for 0.3 s\n  frame 18FF0001 21 every 10 ms\n  expect sent = all\nlisten 0.2 s\n")
    r, events = run(s)
    assert r.result == "failed" and r.why == scenario.ECU_SEEN
    assert r.outcomes[1].failed and r.outcomes[1].guard == {"heard": 1, "ecu": 1} and r.outcomes[2] is None
    assert FakeReplayer.last is None                         # nothing was sent
    assert not any(isinstance(e, scenario.StepStarted) and e.index == 1 for e in events)


def test_the_620rs_broadcast_counts_too(fake, quick):
    FakeCANPico.records = [frame_record(100_000, 0x32E, False, False, bytes(8))]
    FakeSim.last = None
    r, _ = run(sc("simulate 420R for 0.3 s broadcast 18FF0002\n"))
    assert r.result == "failed" and r.why == scenario.ECU_SEEN and FakeSim.last is None


def test_nothing_acknowledging_stops_the_run(fake, quick, monkeypatch):
    monkeypatch.setattr(scenario, "NO_ACK", 0.3)
    FakeReplayer.acked = False
    s = sc("send for 3 s\n  frame 18FF0001 21 every 10 ms\nlisten 0.2 s\n")
    r, _ = run(s)
    assert r.result == "failed" and "nothing" in (r.why or "").lower() and r.outcomes[1] is None
    assert r.outcomes[0].failed


def test_a_simulate_step(fake, quick):
    s = sc("simulate 620R for 0.6 s delay 15 ms unanswered 20 broadcast 18FF0002\n  expect sent >= 1\n"
           "  expect skipped = 0\n  expect answered = 0\n  expect tec = 0\n")
    r, _ = run(s)
    o = r.outcomes[0]
    assert r.result == "passed", (o.why, o.checks)
    assert FakeSim.last.rows and FakeSim.last.mem
    code = FakeSim.last.written
    assert b"BID = 0x18FF0002" in code and b"BEXT = True" in code
    assert o.counts["sent"] >= 1 and o.counts["gap"] == 0


def test_fault_lines_are_read():
    s = sc("simulate 420R for 10 s\n  fault silent at 2 s for 3 s  # staleness\n"
           "  fault late 300 ms at 6 s for 2 s\n  expect held > 0\n  expect faults = 2\n")
    st = s.steps[0]
    assert st.faults == [faults.Fault("silent", 3.0, 2.0), faults.Fault("late", 2.0, 6.0, 300)]
    assert st.fault_lines == [3, 4] and [c.name for c in st.checks] == ["held", "faults"]
    assert st.describe() == ("Simulate the 420R for 10 s; Silent for 3 s at 2 s; Late answers, 300 ms, for 2 s at 6 s")
    assert sc("simulate 420R for 5 s broadcast off\n  fault unknown 0CBB0002 for 1 s\n").steps[0].faults


def test_faults_in_a_simulate_step(fake, quick):
    s = sc("simulate 420R for 1.2 s broadcast 18FF0002\n  fault silent at 0.2 s for 0.3 s\n"
           "  fault bitrate 250k at 0.6 s for 0.3 s\n  expect faults = 2\n  expect skipped = 0\n")
    r, events = run(s)
    o = r.outcomes[0]
    assert r.result == "passed", (o.why, o.checks)
    assert [ln for _, ln in FakeSim.last.faults] == ["F silent 300", "F bitrate 300 BITRATE_250K_75"]
    assert o.counts["faults"] == 2 and "held" in o.counts
    md = r.to_markdown()
    assert "Silent for 300 ms at 200 ms" in md and "faults made" in md


def test_a_fault_at_the_runs_own_bitrate_runs_nothing(fake, quick):
    s = sc("listen 0.2 s\n  expect heard = 0\nsimulate 420R for 2 s broadcast 18FF0002\n"
           "  fault bitrate 250k for 1 s\n  expect faults = 1\n")
    r, _ = run(s, bitrate=250000)
    assert r.result == "failed" and r.why == "Line 5: 250 kbit/s is the simulation's own bitrate."
    assert r.outcomes == [None, None] and FakeSim.last is None


def test_a_simulator_with_no_broadcast_sends_only_the_memory(fake, quick):
    r, _ = run(sc("simulate 420R for 0.3 s broadcast off\n  expect sent = 0\n"))
    assert r.result == "passed" and FakeSim.last.rows == {} and FakeSim.last.mem


def test_a_flood_step(fake, quick):
    s = sc("flood for 1.3 s at 1000 fps\n  ids 18FF0001\n  data 21 counter\n  expect sent > 900\n"
           "  expect skipped = 0\n  expect rate > 900\n  expect rate < 1100\n  expect tec = 0\n")
    r, events = run(s)
    o = r.outcomes[0]
    assert r.result == "passed", (o.why, o.checks)
    assert o.guard == {"heard": 0, "ecu": 0}
    w = FakeFlood.last.written
    assert b"\nguard = True\n" in w and b"\nrate = 1000\n" in w and b"\nFILL = 1\n" in w
    assert set(o.counts) == {"made", "sent", "skipped", "rate", "requests", "others", "tec", "rec"}
    assert any(isinstance(e, scenario.StepProgress) and e.counts.get("sent") for e in events)


def test_a_flood_at_a_load_takes_the_runs_bitrate(fake, quick):
    r, _ = run(sc("flood for 0.3 s at 50 %\n  ids 18FF0001\n  data 21\n  expect tec = 0\n"), bitrate=250000)
    want = round(0.5 * 250000 / 131)
    assert r.result == "passed" and b"\nrate = %d\n" % want in FakeFlood.last.written
    assert b"BITRATE_250K" in FakeFlood.last.written


def test_a_flood_at_max_that_reaches_too_little_fails_its_check(fake, quick):
    FakeFlood.bus_fps = 1000
    r, _ = run(sc("flood for 0.8 s at max\n  ids 18FF0001\n  data 21\n  expect rate > 2000\n"))
    assert r.result == "failed" and not r.outcomes[0].failed and r.why is None
    (c, wanted, got, ok), = r.outcomes[0].checks
    assert c.name == "rate" and not ok and 900 <= got <= 1100


def test_the_board_ending_a_flood_step(fake, quick):
    FakeFlood.offline_after = (1, "ecu")
    r, _ = run(sc("flood for 5 s at max\n  ids 18FF0001\n  data 21\n  expect tec = 0\nlisten 1 s\n"))
    assert r.result == "failed" and r.why == scenario.ECU_SEEN and r.outcomes[1] is None


def test_a_wait(fake, quick):
    r, _ = run(sc("wait 0.1 s\n"))
    assert r.result == "passed" and r.outcomes[0].counts == {} and r.outcomes[0].elapsed >= 0.09


def test_stop_ends_the_run_with_the_board_offline(fake, quick):
    stop = Stop()
    s = sc("listen 30 s\nlisten 1 s\n")
    threading.Timer(0.3, stop.request).start()
    r, _ = run(s, stop=stop)
    assert r.result == "stopped" and r.why == "Stopped." and r.outcomes[1] is None
    assert r.ended - r.started < 5
    assert FakeCANPico.last.closed and FakeCANPico.last.ended   # END, and its OFFLINE


def test_stop_in_the_last_step_is_a_stop(fake, quick):
    """A Stop during the last step still makes the run stopped, not passed."""
    stop = Stop()
    threading.Timer(0.3, stop.request).start()
    r, _ = run(sc("listen 30 s\n  expect heard = 1\n"), stop=stop)
    assert r.result == "stopped" and r.why == "Stopped." and r.outcomes[0] is not None
    assert r.ended - r.started < 5
    o = r.outcomes[0]                    # its check failed, but it was cut short: stopped, not failed
    assert o.stopped and o.state == "stopped" and not o.passed and not o.failed
    assert "## 1. Listen for 30 s: stopped" in r.to_markdown()
    assert r.to_dict()["steps"][0]["stopped"] is True


def test_stop_during_the_guard(fake, quick, monkeypatch):
    monkeypatch.setattr(scenario, "LISTEN", 30)
    stop = Stop()
    FakeReplayer.last = None
    threading.Timer(0.3, stop.request).start()
    r, _ = run(sc("send for 1 s\n  frame 123 00 every 10 ms\n"), stop=stop)
    assert r.result == "stopped" and FakeReplayer.last is None


def test_no_board_fails_the_step(fake, quick, monkeypatch):
    def fails(*a, **k):
        raise board.BoardError("No CANPico")
    monkeypatch.setattr(scenario.recorder.Listening, "run", fails)
    r, _ = run(sc("listen 1 s\nlisten 1 s\n"))
    assert r.result == "failed" and r.why == "No CANPico" and r.outcomes[1] is None


def test_the_board_not_saying_offline_is_a_fault(fake, quick):
    FakeCANPico.answer_end = False
    FakeCANPico.deaf = True
    r, _ = run(sc("listen 0.2 s\nlisten 0.2 s\n"))
    assert r.result == "failed" and "didn't say it was offline" in r.why and r.outcomes[1] is None


# The reports.

def a_report(fake):
    FakeCANPico.records = [frame_record(10_000, 0x123, False, False, b"\xa5")]
    s = scenario.parse("Title: Made up / test!\nAbout: About it.\nNeeds: a node\n\nlisten 0.2 s\n"
                       "  expect heard = 1\n  expect errors = 1\nwait 0.1 s\n", "made.scenario")
    return run(s)[0]


def test_the_json_report(fake, quick, tmp_path):
    r = a_report(fake)
    md, js = scenario.write_report(r, str(tmp_path / "out"))
    assert os.path.basename(md).startswith("made-up-test-") and md.endswith(".md") and js == md[:-3] + ".json"
    d = json.loads(Path(js).read_text())
    assert d["format"] == 1 and d["result"] == "failed" and d["why"] is None
    assert d["scenario"] == {"title": "Made up / test!", "about": "About it.", "needs": "a node", "mode": None,
                             "file": "made.scenario", "sha256": r.scenario.digest}
    assert d["firmware"] == "MicroPython v1.16-canpico" and d["canpico_capture"] == "9.9" and d["bitrate"] == 500000
    assert d["started"].endswith("Z") and d["seconds"] > 0
    step = d["steps"][0]
    assert step["what"] == "Listen for 200 ms" and step["ran"] and not step["passed"]
    assert step["counts"]["heard"] == 1 and step["counts"]["by_id"] == {"123": 1}
    assert [(c["check"], c["got"], c["passed"]) for c in step["checks"]] == [("heard = 1", 1, True),
                                                                              ("errors = 1", 0, False)]
    assert d["steps"][1]["passed"] and d["steps"][1]["counts"] == {}


def test_the_markdown_report(fake, quick, tmp_path):
    r = a_report(fake)
    md, _ = scenario.write_report(r, str(tmp_path))
    text = Path(md).read_text()
    assert text.startswith("# Made up / test!: failed\n")
    assert "- **Needs:** a node" in text and "- **CANPico:** MicroPython v1.16-canpico" in text
    assert "## 1. Listen for 200 ms: failed" in text and "## 2. Wait for 100 ms: passed" in text
    assert "| frames heard | = 1 | 1 | pass |" in text and "| error events | = 1 | 0 | FAIL |" in text
    assert "Heard by ID: 123 1." in text


def test_a_report_never_names_the_port(fake, quick, tmp_path):
    s = sc("listen 0.1 s\n")
    r = scenario.run(s, "/dev/serial/by-id/usb-MicroPython_Board_in_FS_mode_0123456789abcdef-if00", firmware=None)
    md, js = scenario.write_report(r, str(tmp_path))
    for p in (md, js):
        text = Path(p).read_text()
        assert "0123456789abcdef" not in text and "/dev/" not in text


def test_steps_not_run_are_in_the_report(fake, quick, tmp_path):
    FakeCANPico.records = [frame_record(100_000, ecu.BROADCAST_ID, True, False, bytes(8))]
    r, _ = run(sc("send for 0.3 s\n  frame 123 00 every 10 ms\nwait 1 s\n"))
    text = r.to_markdown()
    assert "**Stopped: the ECU's traffic is on the bus.**" in text
    assert "Listened for 0.2 s first: 1 frames heard, 1 of them the ECU's." in text
    assert "## 2. Wait for 1 s: not run" in text
    assert r.to_dict()["steps"][1] == {"n": 2, "what": "Wait for 1 s", "line": 4, "transmits": False, "ran": False}


def test_the_version_names_the_clone():
    """The commit when git reads this clone; nothing more, and no failure, when it won't (CI's
    container runs as another user than the checkout's owner, so git refuses it)."""
    import subprocess
    v = scenario.version()
    r = subprocess.run(["git", "-C", str(ROOT), "describe", "--always", "--dirty"], capture_output=True, text=True)
    if r.returncode == 0 and r.stdout.strip():
        assert v.endswith(f"({r.stdout.strip()})")
    else:
        assert v and "(" not in v


def test_the_version_is_the_clones():
    """From the clone's pyproject.toml, which an editable install's metadata can lag behind."""
    import re
    want = re.search(r'(?m)^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text()).group(1)
    assert scenario.version().split(" ")[0] == want


def test_the_version_with_and_without_git(monkeypatch):
    class Ran:
        returncode, stdout = 0, "v1.0-19-gcd26643-dirty\n"
    monkeypatch.setattr(scenario.subprocess, "run", lambda *a, **k: Ran())
    assert scenario.version().endswith(" (v1.0-19-gcd26643-dirty)")

    def no_git(*a, **k):
        raise FileNotFoundError("git")
    monkeypatch.setattr(scenario.subprocess, "run", no_git)
    assert "(" not in scenario.version() and scenario.version()


# The command line.

def write(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text)
    return str(p)


def test_the_cli_lists_the_starter_set(capsys):
    assert canpico_scenario.main(["list"]) == 0
    out = capsys.readouterr().out
    assert "quiet-bus.scenario: A quiet bus (listens only" in out
    assert "acknowledged.scenario: Made-up frames acknowledged (transmits, --bench" in out
    assert "    needs a CAN node in POLL" in out


def test_the_cli_lists_a_folder(tmp_path, capsys):
    write(tmp_path, "x.scenario", "listen 1 s\n")
    assert canpico_scenario.main(["list", str(tmp_path)]) == 0
    assert "x.scenario: can't be read: No Title: line" in capsys.readouterr().out
    assert canpico_scenario.main(["list", str(tmp_path / "none")]) == 0


def test_the_cli_checks_files(tmp_path, capsys):
    good = write(tmp_path, "g.scenario", "Title: G\nlisten 1 s\n  expect heard = 0\n")
    bad = write(tmp_path, "b.scenario", "Title: B\nlisten\n")
    assert canpico_scenario.main(["check", good]) == 0
    assert "  1. Listen for 1 s: expect heard = 0" in capsys.readouterr().out
    assert canpico_scenario.main(["check", good, bad]) == 1
    assert "b.scenario: Line 2: a time is missing" in capsys.readouterr().err


def test_the_cli_refuses_a_transmitting_scenario_without_bench(tmp_path, monkeypatch):
    """Before anything is opened: no port is looked for or opened."""
    opened = []
    monkeypatch.setattr(canpico_scenario, "find_port", lambda: opened.append("find") or "/dev/x")
    monkeypatch.setattr(canpico_scenario, "info", lambda p: opened.append(p))
    p = write(tmp_path, "s.scenario", "Title: S\nsend for 1 s\n  frame 123 00 every 10 ms\n")
    with pytest.raises(SystemExit) as e:
        canpico_scenario.main(["run", p])
    assert "--bench" in str(e.value) and opened == []


def test_the_cli_runs_scenarios_and_writes_reports(fake, quick, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(canpico_scenario, "info", lambda p: "MicroPython v1.16-canpico")
    a = write(tmp_path, "a.scenario", "Title: Listen\nlisten 0.2 s\n  expect heard = 0\n")
    b = write(tmp_path, "b.scenario", "Title: Send\nsend for 0.2 s\n  frame 123 A5 every 10 ms\n  expect sent = all\n")
    rep = tmp_path / "reports"
    assert canpico_scenario.main(["run", "--bench", "--port", "/dev/fake", "--reports", str(rep), a, b]) == 0
    out = capsys.readouterr().out
    assert "*** BENCH ONLY" in out and "  pass: heard = 0 (got 0)" in out and "  pass: sent = all (got 20)" in out
    assert "2 of 2 passed. The CANPico is offline." in out
    assert len(list(rep.glob("*.md"))) == 2 and len(list(rep.glob("*.json"))) == 2


def test_the_cli_fails_when_a_check_fails(fake, quick, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(canpico_scenario, "info", lambda p: None)
    a = write(tmp_path, "a.scenario", "Title: Listen\nlisten 0.2 s\n  expect heard = 5\n")
    assert canpico_scenario.main(["run", "--port", "/dev/fake", "--reports", str(tmp_path / "r"), a]) == 1
    out = capsys.readouterr().out
    assert "FAIL: heard = 5 (got 0)" in out and "FAILED" in out and "0 of 1 passed" in out


def test_the_cli_reads_every_file_before_running(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(canpico_scenario, "find_port", lambda: pytest.fail("looked for a port"))
    good = write(tmp_path, "g.scenario", "Title: G\nlisten 1 s\n")
    bad = write(tmp_path, "b.scenario", "Title: B\n")
    assert canpico_scenario.main(["run", good, bad]) == 1
    assert "No steps" in capsys.readouterr().err


def test_the_launcher_runs_the_cli():
    import subprocess
    r = subprocess.run([str(ROOT / "scenario"), "check", str(ROOT / "scenarios" / "quiet-bus.scenario")],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "A quiet bus" in r.stdout


def test_fakeboard_is_used(fake):
    assert board.serial.Serial is FakeBoard
