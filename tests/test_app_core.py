"""The core under the app's pages (#22, #24): the ECU's IDs and decoding, the bus monitor, the
app's recording, arming and the car guard, the listening session, the connection, made-up frames
(Create) and the connection's replays.

The frames are made up. The fake CANPico is conftest.py's: test_capture.py's recorder, which
becomes test_replay.py's replayer when that program is uploaded.
"""
import struct
import sys
import time
import types
from pathlib import Path
from time import sleep as real_sleep  # the fake's fixture makes time.sleep a no-op

import pytest
import serial

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
from canpico import (board, connection, create, ecu, faults, flood, monitor, recorder, recording, safety,  # noqa: E402
                     scenario, simulator)
from canpico.files import CAN_EFF_FLAG, Frame, load_frames, read_pcap  # noqa: E402
from test_replay import FakeReplayer  # noqa: E402
from test_simulator import FakeSim  # noqa: E402
from test_flood import FakeFlood  # noqa: E402
from test_capture import (ACK_ERROR, CRC_ERROR, FRAMES, FakeCANPico, error_record,  # noqa: E402
                          frame_record, frames_in)


def quiet_records(n=50, cid=0x123, ext=False):
    """A bench bus with none of the ECU's traffic: one made-up ID every 10 ms."""
    return [frame_record(i * 10_000, cid, ext, False, bytes([i & 0xFF, 1, 2, 3])) for i in range(n)]


def wait_for(cond, timeout=5.0):
    end = time.time() + timeout
    while not cond():
        if time.time() > end:
            raise AssertionError("timed out")
        real_sleep(0.01)


# The ECU.

def test_the_420r_row_1_decodes_as_the_node_does():
    """docs/ecu-data.md in caterham-can-node: the measured 420R's row 1, made-up values."""
    got = {v.name: x for v, x in ecu.PROFILE_420R.decode(bytes([1, 184, 0xC4, 0x09, 30, 16, 176, 80]))}
    assert got["Coolant temperature"] == pytest.approx(-30 + 0.625 * 184 + 0.3125)
    assert got["Engine speed"] == 2500
    assert got["Throttle sensor"] == pytest.approx(30 * 0.01953)
    assert got["Throttle site"] == pytest.approx(16 * 16 / 255)
    assert got["Supply voltage"] == pytest.approx(176 * 0.0781)
    assert got["Air temperature"] == pytest.approx(-30 + 0.625 * 80 + 0.3125)
    assert ecu.PROFILE_420R.decode(bytes([0xFF] * 8)) == []           # an unused row
    assert ecu.PROFILE_420R.decode(bytes([1, 2])) == []                # too short


def test_rows_encode_to_the_nearest_step_and_back():
    for p in ecu.PROFILES.values():
        for row in p.rows:
            values = {v.name: v.decode(bytes([row] + [77] * 7)) for v in p.values if v.row == row}
            data = p.row(row, values)
            assert data[0] == row
            for v, x in p.decode(data):
                assert x == pytest.approx(values[v.name])


def test_the_620r_is_labelled_inferred_and_found_in_either_format():
    assert ecu.PROFILE_620R.inferred and not ecu.PROFILE_420R.inferred
    assert ecu.profile_for(0x32E, False) is ecu.PROFILE_620R
    assert ecu.profile_for(0x32E, True) is ecu.PROFILE_620R
    assert ecu.profile_for(ecu.BROADCAST_ID, True) is ecu.PROFILE_420R
    assert ecu.profile_for(ecu.BROADCAST_ID, False) is None
    assert {v.evidence for v in ecu.PROFILE_620R.values} == {ecu.CONFIGURED}


def test_the_ecu_traffic_the_car_guard_looks_for():
    assert ecu.is_ecu_traffic(0x0CBB0001, True) and ecu.is_ecu_traffic(0x0CBE0111, True)
    assert ecu.is_ecu_traffic(0x32E, False) and ecu.is_ecu_traffic(0x32E, True)
    assert not ecu.is_ecu_traffic(0x0CBE1101, True)          # requests are Easimap's or the node's
    assert not ecu.is_ecu_traffic(0x0CBB0001, False) and not ecu.is_ecu_traffic(0x123, False)


def test_iso_tp_reassembles_the_nodes_f8_request():
    t = ecu.IsoTp()
    assert t.feed(bytes.fromhex("1012010000000" "0F8")) is None
    assert t.feed(bytes.fromhex("2136374445606164")) is None
    p = t.feed(bytes.fromhex("227C7D9E9FA40000"))
    assert ecu.read_request(p) == (0xF8, [0x36, 0x37, 0x44, 0x45, 0x60, 0x61, 0x64, 0x7C, 0x7D, 0x9E, 0x9F, 0xA4])
    assert t.feed(bytes.fromhex("2300")) is None                    # a stray continuation
    assert t.feed(bytes.fromhex("0781010203040506")) == bytes.fromhex("81010203040506")
    t.feed(bytes.fromhex("100A010000000000"))
    assert t.feed(bytes.fromhex("2301020304")) is None              # out of sequence: dropped
    assert t.feed(bytes.fromhex("2101020304")) is None


def test_polls_pair_with_replies_and_identify_replies_are_never_kept():
    p = ecu.Polls()
    p.frame(0.0, ecu.REQUEST_ID, True, bytes.fromhex("0701000000 00F8A4".replace(" ", "")))
    p.frame(0.0003, ecu.REPLY_ID, True, bytes.fromhex("02815A"))
    assert p.recent[-1]["page"] == 0xF8 and p.recent[-1]["addresses"] == [0xA4]
    assert p.recent[-1]["reply"] == bytes([0x5A]) and p.recent[-1]["delay_ms"] == pytest.approx(0.3)
    p.frame(1.0, ecu.REQUEST_ID, True, bytes.fromhex("0304000D"))
    p.frame(1.001, ecu.REPLY_ID, True, bytes.fromhex("1014E4000023414243"))
    p.frame(1.002, ecu.REPLY_ID, True, bytes.fromhex("2144454647484950"))
    p.frame(1.003, ecu.REPLY_ID, True, bytes.fromhex("2251525354555657"))
    assert p.count_identify == 1 and p.recent[-1]["reply"] == "masked"
    assert "ABC" not in repr(p.recent) and "414243" not in repr(p.recent)
    p.frame(2.0, ecu.REQUEST_ID, True, bytes.fromhex("0701000000 00F8A4".replace(" ", "")))
    p.frame(3.0, ecu.REQUEST_ID, True, bytes.fromhex("0701000000 00F8A4".replace(" ", "")))
    assert p.unanswered == 1 and p.recent[-1]["reply"] is None


def test_the_masker_hides_every_frame_of_an_identify_reply():
    m = ecu.Masker()
    m.request(bytes.fromhex("0304000D"))
    assert m.reply(bytes.fromhex("1014E4000023414243"))
    assert m.reply(bytes.fromhex("2144454647484950")) and m.reply(bytes.fromhex("2251525354555657"))
    assert not m.reply(bytes.fromhex("02815A"))                       # the next reply isn't
    assert m.reply(bytes.fromhex("06E40000234142"))                    # unasked, but an identify reply


# The monitor.

def feed(mon, frames, t0=100.0):
    for t, cid, ext, data in frames:
        mon.frame(t0 + t, cid, ext, False, len(data), data)


def test_the_monitor_counts_ids_rates_periods_and_changed_bytes():
    mon = monitor.Monitor(500000, clock=lambda: 101.0)
    feed(mon, [(i * 0.02, 0x123, False, bytes([1, i & 0xFF, 3])) for i in range(51)])
    snap = mon.snapshot()
    (row,) = snap["ids"]
    assert row["count"] == 51 and row["rate"] == pytest.approx(50)
    assert row["period_ms"] == pytest.approx(20) and row["jitter_ms"] == pytest.approx(0, abs=1e-6)
    assert row["changed"] == 0b010 and row["data"] == bytes([1, 50, 3])
    assert snap["fps"] == 50 and 0 < snap["load"] < 0.1 and snap["total"] == 51


def test_the_monitor_decodes_the_broadcast_and_times_its_rows():
    mon = monitor.Monitor(clock=lambda: 101.0)
    t = 0.0
    frames = []
    for cycle in range(5):
        for row in (1, 2, 3, 4):
            frames.append((t, ecu.BROADCAST_ID, True, ecu.PROFILE_420R.row(row, {"Engine speed": 3000})))
            t += 0.010
        t += 0.040 if cycle != 2 else 0.060                     # 80 ms a cycle; one 20 ms late
    feed(mon, frames)
    snap = mon.snapshot()
    assert snap["values"][("420R", "Engine speed")][0] == 3000
    timing = snap["timing"]
    assert set(timing["rows"]) == {1, 2, 3, 4} and timing["late"] == 4 and timing["gaps"] == 0
    assert snap["ecu_frames"] == 20


def test_the_monitor_masks_the_identify_reply_in_the_table_and_trace():
    mon = monitor.Monitor(clock=lambda: 101.0)
    feed(mon, [(0.0, ecu.REQUEST_ID, True, bytes.fromhex("0304000D")),
               (0.001, ecu.REPLY_ID, True, bytes.fromhex("1014E4000023414243")),
               (0.002, ecu.REPLY_ID, True, bytes.fromhex("2144454647484950"))])
    snap = mon.snapshot()
    reply = [r for r in snap["ids"] if r["id"] == ecu.REPLY_ID][0]
    assert reply["masked"] and reply["data"] is None
    assert [e[6] for e in snap["trace"]][1:] == [None, None]
    assert "4142" not in repr(snap)


def test_status_lines_errors_and_their_likely_cause():
    s = monitor.parse_status("CAN(mode=CAN_MODE_NORMAL, recv_errors=True, TEC=128, REC=0, Error Passive)")
    assert (s["mode"], s["tec"], s["rec"], s["state"]) == ("NORMAL", 128, 0, "Error Passive")
    assert monitor.parse_status("CAN(mode=CAN_MODE_LISTEN_ONLY, TEC=0, REC=8)")["state"] == "Error active"
    assert monitor.parse_status("CAN(mode=CAN_MODE_NORMAL, time=5, TEC=136, REC=0)")["state"] == "Error passive"
    assert monitor.parse_status("CAN(mode=CAN_MODE_NORMAL, TEC=0, REC=128)")["state"] == "Error passive"
    assert monitor.parse_status("CAN(mode=CAN_MODE_NORMAL, TEC=256, REC=0)")["state"] == "Bus off"
    assert monitor.cause({}) is None
    assert monitor.cause({"ack": 9, "bit1": 1}) == "Nothing acknowledging"
    assert monitor.cause({"crc": 5, "form": 2}) == "Wiring, termination or bitrate"
    assert monitor.cause({"bus-off": 1, "ack": 3}) == "Bus off"


def test_the_monitor_hears_the_recorder(tmp_path, fake):
    mon = monitor.Monitor()
    recorder.Listening("fake", monitor=mon).run(seconds=0.5)
    snap = mon.snapshot()
    assert snap["total"] == len(FRAMES)
    assert snap["errors"] == {"ack": 2, "crc": 1} and snap["error_total"] == 2
    assert snap["status"]["rec"] == 8 and snap["status"]["mode"] == "LISTEN_ONLY"
    assert snap["polls"]["requests"] == 0                      # the fake's requests aren't complete


# The app's recording.

def pcap(path):
    return read_pcap(Path(path).read_bytes())


def test_a_recording_splits_by_size(tmp_path):
    r = recording.Recording(str(tmp_path / "s.pcap"), split_bytes=200)
    r.open()
    for i in range(20):
        r.write(i * 0.01, 0x123, 8, bytes(8), "")
    r.close()
    files = r.stats()["files"]
    assert len(files) > 2 and files[0].endswith("s-001.pcap")
    assert sum(len(pcap(f)) for f in files) == 20
    assert r.stats()["frames"] == 20 and r.stats()["ids"] == {(0x123, False): 20}


def test_a_recording_splits_by_time_with_a_log(tmp_path):
    r = recording.Recording(str(tmp_path / "s.pcap"), log=True, split_seconds=1.0)
    r.open()
    for i in range(30):
        r.write(i * 0.1, 0x123, 1, b"\x01", f"({i * 0.1:.6f}) can0 123#01\n")
    r.close()
    files = r.stats()["files"]
    assert [Path(f).name for f in files] == ["s-001.pcap", "s-002.pcap", "s-003.pcap"]
    assert [len(pcap(f)) for f in files] == [10, 10, 10]
    assert (tmp_path / "s-003.log").read_text().count("can0") == 10


def test_a_trigger_on_an_id_keeps_the_seconds_before_it(tmp_path):
    r = recording.Recording(str(tmp_path / "t.pcap"), trigger=recording.Trigger(cid=0x7DF), before=0.505)
    r.open()
    assert r.waiting and r.stats()["files"] == []
    for i in range(100):
        r.write(i * 0.01, 0x7DF if i == 80 else 0x123, 0, b"", "")
    r.close()
    times = [f.t for f in pcap(r.stats()["files"][0])]
    assert r.stats()["triggered"] == pytest.approx(0.8) and not r.waiting
    assert times[0] == pytest.approx(0.3) and len(times) == 70


def test_a_trigger_on_a_value_crossing_a_level(tmp_path):
    trig = recording.Trigger(value="Engine speed", level=3000)
    r = recording.Recording(str(tmp_path / "v.pcap"), trigger=trig, before=0.0)
    r.open()
    for i, rpm in enumerate((2500, 2900, 3100, 2800, 3200)):
        r.write(i * 0.08, ecu.BROADCAST_ID | CAN_EFF_FLAG, 8, ecu.PROFILE_420R.row(1, {"Engine speed": rpm}), "")
    r.close()
    assert r.stats()["triggered"] == pytest.approx(0.16) and r.stats()["frames"] == 3
    falling = recording.Trigger(value="Engine speed", level=3000, rising=False)
    data = [ecu.PROFILE_420R.row(1, {"Engine speed": rpm}) for rpm in (3100, 2900)]
    assert not falling.check(ecu.BROADCAST_ID | CAN_EFF_FLAG, data[0])
    assert falling.check(ecu.BROADCAST_ID | CAN_EFF_FLAG, data[1])
    with pytest.raises(ValueError):
        recording.Trigger(value="Boost", level=1)


def test_markers_go_beside_the_recording_and_in_its_log(tmp_path):
    r = recording.Recording(str(tmp_path / "m.pcap"), log=True)
    r.open()
    r.write(0.0, 0x123, 0, b"", "x\n")
    r.marker(1.5, "throttle\nblip")
    r.close()
    assert "throttle blip" in (tmp_path / "m.markers.txt").read_text()
    assert "# (1.500000) marker: throttle blip" in (tmp_path / "m.log").read_text()
    assert r.stats()["markers"] == 1


def test_the_session_records_while_it_runs_and_marks(tmp_path, fake):
    events = []
    s = recorder.Listening("fake", on_event=events.append)
    rec = recording.Recording(str(tmp_path / "live.pcap"))
    s.record_to(rec)
    s.mark("start")
    s.run(seconds=0.4)
    assert len(frames_in(tmp_path / "live.pcap")) == len(FRAMES)
    assert rec.closed and rec.stats()["markers"] == 1
    kinds = [type(e).__name__ for e in events]
    assert kinds[:2] == ["Started", "RecordingStarted"] and "RecordingStopped" in kinds
    bad = recording.Recording(str(tmp_path / "x" / "y.pcap"))
    bad.base = "/proc/no/such/folder/y"
    events.clear()
    s2 = recorder.Listening("fake", on_event=events.append)
    s2.record_to(bad)
    s2.run(seconds=0.2)
    assert any(isinstance(e, recorder.RecordingFailed) for e in events)


def test_the_session_is_recording_from_the_moment_it_is_asked(tmp_path, fake):
    """recording is set as soon as record_to() returns, before the loop has opened it, and stays set
    until the loop has closed it: nothing may switch the session in between (#42)."""
    events = []
    s = recorder.Listening("fake", on_event=events.append)
    loop = types.SimpleNamespace(out=None)              # what run() hands the requests: rec.out
    first = recording.Recording(str(tmp_path / "a.pcap"))
    assert s.recording is None
    s.record_to(first)
    assert s.recording is first and not events          # asked for: the loop hasn't run yet
    s._apply_requests(loop)
    assert s.recording is first and loop.out is first and isinstance(events[-1], recorder.RecordingStarted)
    s.stop_recording()
    assert s.recording is first                         # still writing until the loop closes it
    s._apply_requests(loop)
    assert s.recording is None and first.closed and loop.out is None
    bad = recording.Recording(str(tmp_path / "x" / "y.pcap"))
    bad.base = "/proc/no/such/folder/y"
    s.record_to(bad)
    assert s.recording is bad
    s._apply_requests(loop)
    assert s.recording is None and isinstance(events[-1], recorder.RecordingFailed)
    never = recording.Recording(str(tmp_path / "never.pcap"))
    s.stop.request("Stopped")
    s.record_to(never)
    s.run(seconds=1)                                    # stopped before the loop got to it
    assert s.recording is None and not never.closed


def test_a_halt_ends_the_session_offline(tmp_path, fake):
    r = recorder.Listening("fake", halt=lambda: "Stopped: because.").run(seconds=2)
    assert r.reason == "Stopped: because." and r.failed and r.offline


# Arming and the car guard.

def test_arming_is_for_one_connection_and_never_kept():
    a = safety.Arming()
    with pytest.raises(safety.Refused):
        a.check(1)
    a.arm(1)
    a.check(1)
    with pytest.raises(safety.Refused):
        a.check(2)
    a.disarm()
    assert not a.armed(1)
    with pytest.raises(safety.Refused):
        a.arm(None)
    assert not safety.Arming().armed(1)


def test_the_car_guard_wants_2_s_of_listening_without_the_ecu():
    now = [100.0]
    mon = monitor.Monitor(clock=lambda: now[0])
    guard = safety.CarGuard(mon, clock=lambda: now[0])
    with pytest.raises(safety.Refused, match="Not listening"):
        guard.check_start()
    mon.listening(100.0)
    now[0] = 101.0
    with pytest.raises(safety.Refused, match="Listening first"):
        guard.check_start()
    now[0] = 102.0
    guard.check_start()
    mon.frame(101.5, ecu.REPLY_ID, True, False, 2, b"\x01\x81")
    with pytest.raises(safety.Refused, match="ECU"):
        guard.check_start()
    now[0] = 103.6
    guard.check_start()                                        # gone for 2 s


def test_the_car_guard_stops_a_run_once_the_ecu_appears_or_nothing_acknowledges():
    mon = monitor.Monitor()
    halt = safety.CarGuard(mon).halt()
    assert halt() is None
    mon.frame(1.0, 0x32E, False, False, 8, bytes(8))
    assert halt() == safety.ECU_SEEN
    halt = safety.CarGuard(mon).halt()
    for i in range(safety.NO_ACK):
        assert halt() is None
        mon.error(1.0, ["ack"])
    assert halt() == safety.NOT_ACKED


# The connection.

class Recorded(connection.Listener):
    def __init__(self):
        self.states, self.events, self.arms = [], [], []

    def state(self, state, reason):
        self.states.append((state, reason))

    def event(self, event):
        self.events.append(event)

    def armed(self, armed):
        self.arms.append(armed)


@pytest.fixture
def conn(fake, monkeypatch):
    monkeypatch.setattr(safety, "LISTEN", 0.2)
    lis = Recorded()
    c = connection.Connection("fake", listener=lis)
    c.lis = lis
    yield c
    c.close(5)


def code_of(port):
    return port.written.split(b"\x01", 1)[1]


def test_it_connects_listen_only_and_stops_offline(conn):
    conn.connect()
    wait_for(lambda: conn.state == "listen")
    assert b"mode=CAN.LISTEN_ONLY" in code_of(FakeCANPico.last) and b"beacon = False" in code_of(FakeCANPico.last)
    wait_for(lambda: conn.monitor.snapshot()["total"] == len(FRAMES))
    conn.stop()
    assert conn.wait(5) and conn.state == "offline"
    assert conn.lis.states[-1] == ("offline", "Stopped.") and FakeCANPico.last.closed
    assert b"\nEND\n" in FakeCANPico.last.written


def test_acknowledging_restarts_the_session(conn):
    conn.connect()
    wait_for(lambda: conn.state == "listen")
    first = FakeCANPico.last
    conn.set_mode("ack")
    wait_for(lambda: conn.state == "ack")
    assert first.closed and b"\nEND\n" in first.written
    assert b"mode=CAN.ACK_ONLY" in code_of(FakeCANPico.last) and b"beacon = False" in code_of(FakeCANPico.last)
    conn.set_mode("listen")
    wait_for(lambda: conn.state == "listen" and FakeCANPico.last is not None
             and b"LISTEN_ONLY" in code_of(FakeCANPico.last))


def test_the_beacon_needs_arming(conn):
    FakeCANPico.records = quiet_records()
    with pytest.raises(safety.Refused):
        conn.arm()                                             # not connected
    conn.connect()
    wait_for(lambda: conn.state == "listen")
    real_sleep(0.25)
    with pytest.raises(safety.Refused, match="armed"):
        conn.beacon(True)
    assert b"beacon = True" not in FakeCANPico.last.written
    conn.arm()
    conn.beacon(True)
    wait_for(lambda: conn.state == "transmitting")
    assert b"mode=CAN.NORMAL" in code_of(FakeCANPico.last) and b"beacon = True" in code_of(FakeCANPico.last)
    conn.beacon(False)
    wait_for(lambda: conn.state == "listen")
    assert b"beacon = False" in code_of(FakeCANPico.last) and conn.armed
    conn.stop()
    conn.wait(5)
    assert not conn.armed and conn.lis.arms == [True, False]


def test_end_to_end_needs_arming_and_listens_again_without_a_stream(conn):
    """#38: refused unarmed, as the simulator is; with no stream from a node, the CANPico is never
    started as the simulator, and the connection listens again, still armed."""
    from test_endtoend import FakeStream
    FakeCANPico.records = quiet_records()
    conn.connect()
    wait_for(lambda: conn.state == "listen")
    real_sleep(0.25)
    job = connection.EndToEndJob(ecu.PROFILE_420R, seconds=2, receiver=FakeStream)
    with pytest.raises(safety.Refused, match="armed"):
        conn.end_to_end(job)
    conn.arm()
    conn.set_mode("ack")                                       # listening again from now
    wait_for(lambda: conn.state == "ack")
    with pytest.raises(safety.Refused, match="Listening first"):
        conn.end_to_end(job)
    real_sleep(0.25)
    FakeStream.quiet = True
    try:
        conn.end_to_end(job)
        wait_for(lambda: any(isinstance(e, connection.EndToEndEnded) for e in conn.lis.events), 10)
    finally:
        FakeStream.quiet = False
    ended = next(e for e in conn.lis.events if isinstance(e, connection.EndToEndEnded))
    assert ended.run is None and ended.no_stream and "No stream from a node heard" in ended.why
    wait_for(lambda: conn.state == "ack", 5)                  # back to the mode it was in
    assert conn.armed and FakeSim.last is None and "transmitting" not in [s for s, _ in conn.lis.states]


def test_arming_ends_with_the_connection(conn):
    FakeCANPico.records = quiet_records()
    conn.connect()
    wait_for(lambda: conn.state == "listen")
    conn.arm()
    conn.stop()
    conn.wait(5)
    conn.connect()
    wait_for(lambda: conn.state == "listen")
    assert not conn.armed
    real_sleep(0.25)
    with pytest.raises(safety.Refused):
        conn.beacon(True)


def test_the_car_guard_refuses_the_beacon_on_an_ecus_bus(conn):
    conn.connect()                                             # the made-up frames have the broadcast
    wait_for(lambda: conn.state == "listen" and conn.monitor.snapshot()["ecu_frames"] > 0)
    real_sleep(0.25)
    conn.arm()
    with pytest.raises(safety.Refused, match="ECU"):
        conn.beacon(True)
    assert b"beacon = True" not in FakeCANPico.last.written
    assert conn.state == "listen"


def test_the_car_guard_stops_the_beacon_and_goes_back_to_listen_only(conn):
    FakeCANPico.records = quiet_records()
    conn.connect()
    wait_for(lambda: conn.state == "listen")
    real_sleep(0.25)
    conn.arm()
    FakeCANPico.records = quiet_records(20) + [frame_record(300_000, ecu.BROADCAST_ID, True, False, bytes(8))]
    conn.beacon(True)
    wait_for(lambda: (safety.ECU_SEEN in [r for _, r in conn.lis.states]) and conn.state == "listen")
    assert not conn.armed and not conn.beaconing and conn.mode == "listen"
    assert b"beacon = False" in code_of(FakeCANPico.last) and b"LISTEN_ONLY" in code_of(FakeCANPico.last)


def test_the_car_guard_goes_back_to_listen_only_even_from_acknowledging(conn):
    FakeCANPico.records = quiet_records()
    conn.connect()
    wait_for(lambda: conn.state == "listen")
    conn.set_mode("ack")
    wait_for(lambda: conn.state == "ack")
    real_sleep(0.25)
    conn.arm()
    FakeCANPico.records = quiet_records(20) + [frame_record(300_000, 0x32E, False, False, bytes(8))]
    conn.beacon(True)
    wait_for(lambda: (safety.ECU_SEEN in [r for _, r in conn.lis.states]) and conn.state == "listen")
    assert conn.mode == "listen" and b"mode=CAN.LISTEN_ONLY" in code_of(FakeCANPico.last)


def test_nothing_acknowledging_takes_it_offline(conn):
    FakeCANPico.records = quiet_records()
    conn.connect()
    wait_for(lambda: conn.state == "listen")
    real_sleep(0.25)
    conn.arm()
    FakeCANPico.records = [error_record(i * 100, ACK_ERROR) for i in range(safety.NO_ACK + 50)]
    conn.beacon(True)
    assert conn.wait(5)
    assert conn.state == "offline" and conn.reason.startswith(safety.NOT_ACKED) and not conn.armed
    assert FakeCANPico.last.closed


def test_a_lost_port_leaves_it_offline_and_disarmed(conn):
    FakeCANPico.records = quiet_records()
    conn.connect()
    wait_for(lambda: conn.state == "listen")
    conn.arm()

    def on_read(port, n):
        raise serial.SerialException("device disconnected")
    FakeCANPico.on_read = on_read
    assert conn.wait(5)
    assert conn.state == "offline" and "lost the CANPico" in conn.reason and not conn.armed


def test_a_board_that_cant_be_opened_says_why(conn, monkeypatch):
    def refuse(*a, **k):
        raise serial.SerialException(13, "could not open port /dev/ttyACM0: [Errno 13] Permission denied")
    monkeypatch.setattr(board.serial, "Serial", refuse)
    conn.connect()
    assert conn.wait(5)
    assert conn.state == "offline" and "dialout" in conn.reason


def test_closing_waits_for_offline(conn):
    conn.connect()
    wait_for(lambda: conn.state == "listen")
    assert conn.close(5) and conn.state == "offline" and FakeCANPico.last.closed


def test_no_switching_while_recording(conn, tmp_path):
    conn.connect()
    wait_for(lambda: conn.state == "listen")
    conn.record_to(recording.Recording(str(tmp_path / "r.pcap")))
    with pytest.raises(safety.Refused, match="Recording"):      # at once, before the loop has opened it
        conn.set_mode("ack")
    wait_for(lambda: any(isinstance(e, recorder.RecordingStarted) for e in conn.lis.events))
    with pytest.raises(safety.Refused, match="Recording"):
        conn.set_mode("ack")
    conn.stop_recording()
    wait_for(lambda: any(isinstance(e, recorder.RecordingStopped) for e in conn.lis.events))
    conn.set_mode("ack")
    wait_for(lambda: conn.state == "ack")


def test_a_bug_in_the_worker_still_ends_offline(conn, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("bug")
    conn._listening = broken
    conn.connect()
    assert conn.wait(5) and conn.state == "offline" and "bug" in conn.reason


def test_the_board_list_and_its_firmware(monkeypatch, tmp_path):
    monkeypatch.setattr(board, "BY_ID", str(tmp_path / "*MicroPython*-if00"))
    (tmp_path / "usb-MicroPython_Board_in_FS_mode_b-if00").touch()
    (tmp_path / "usb-MicroPython_Board_in_FS_mode_a-if00").touch()
    (tmp_path / "usb-Espressif-if00").touch()
    assert [Path(p).name[-6:] for p in board.list_boards()] == ["a-if00", "b-if00"]

    class Repl:
        def __init__(self, *a, **k):
            assert k.get("exclusive")
            self.out, self.written = b"", b""

        def write(self, b):
            self.written += b
            if b.endswith(b"\x02"):
                self.out += b"\r\nMicroPython v1.16 on 2021-09-01; Raspberry Pi Pico with RP2040\r\n>>> "

        def read(self, n):
            b, self.out = self.out, b""
            return b

        def close(self):
            pass
    monkeypatch.setattr(board.serial, "Serial", Repl)
    assert board.info("x", wait=0.5) == "MicroPython v1.16 on 2021-09-01; Raspberry Pi Pico with RP2040"
    assert "dialout" in board.opening_error("x", PermissionError(13, "Permission denied"))
    assert "dialout" not in board.opening_error("x", OSError(2, "No such file"))


def test_ports_are_opened_locked(fake, monkeypatch):
    seen = {}

    class Spy(FakeCANPico):
        def __init__(self, *a, **k):
            seen.update(k)
            super().__init__(*a, **k)
    monkeypatch.setattr(board.serial, "Serial", Spy)
    board.Board("fake").close()
    assert seen.get("exclusive") is True


def test_made_up_records_are_whole():
    assert len(quiet_records(3)[0]) == 19 and len(error_record(0, CRC_ERROR)) == 19
    assert struct.unpack(">I", quiet_records(1)[0][7:11])[0] == 0x123 << 18


# Create (#24).

def test_ids_and_bytes_as_people_type_them():
    assert create.parse_id("0x123") == (0x123, False) and create.parse_id("7df") == (0x7DF, False)
    assert create.parse_id("0CBB0001") == (0x0CBB0001, True) and create.parse_id("00000123") == (0x123, True)
    assert create.parse_data("01 02 0a") == b"\x01\x02\x0a" and create.parse_data("") == b""
    for bad in ("", "xyz", "20000000"):
        with pytest.raises(create.Invalid):
            create.parse_id(bad)
    for bad in ("0g", "123", "00 11 22 33 44 55 66 77 88"):
        with pytest.raises(create.Invalid):
            create.parse_data(bad)


def test_periodic_frames_and_a_sequence_in_turn():
    p = create.Periodic(0x123, False, [b"\x01", b"\x02"], period=0.1, start=0.05)
    assert [(round(t, 3), d) for t, d in p.times(0.4)] == [(0.05, b"\x01"), (0.15, b"\x02"), (0.25, b"\x01"),
                                                           (0.35, b"\x02")]
    once = create.Periodic(0x7DF, False, [b"\x02\x01\x00", b"\x02\x01\x0c"], period=0)
    assert [(round(t, 3), d) for t, d in once.times(1)] == [(0.0, b"\x02\x01\x00"), (0.01, b"\x02\x01\x0c")]


def test_the_broadcast_rows_with_values_held_and_ramped():
    b = create.Broadcast(ecu.PROFILE_420R, {"Engine speed": (1000, 5000), "Coolant temperature": (85, 85)})
    rows = b.times(0.8)
    assert len(rows) == 40 and [d[0] for _, d in rows[:5]] == [1, 2, 3, 4, 1]
    assert [round(t, 3) for t, _ in rows[:5]] == [0.0, 0.01, 0.02, 0.03, 0.08]       # 10 ms apart, 80 ms cycle
    first = dict((v.name, x) for v, x in ecu.PROFILE_420R.decode(rows[0][1]))
    last = dict((v.name, x) for v, x in ecu.PROFILE_420R.decode(rows[-4][1]))
    assert first["Engine speed"] == 1000 and 4500 < last["Engine speed"] <= 5000
    assert abs(first["Coolant temperature"] - 85) <= 0.32 and abs(last["Coolant temperature"] - 85) <= 0.32
    with pytest.raises(create.Invalid, match="no Oil pressure"):
        create.build([create.Broadcast(ecu.PROFILE_420R, {"Oil pressure": (1, 1)})], 1)


def test_build_orders_frames_and_writes_a_recording(tmp_path):
    items = [create.Broadcast(ecu.PROFILE_620R, {"Engine speed": (3000, 3000)}),
             create.Periodic(0x123, False, [b"\xaa"], period=0.08)]
    frames = create.build(items, 0.5, t0=1000.0)
    assert [f.t for f in frames] == sorted(f.t for f in frames)
    assert frames[0].id == ecu.BROADCAST_620R_ID and frames[1].id == 0x123 and frames[0].t == frames[1].t == 1000.0
    log = create.write(frames, str(tmp_path / "made.pcap"), log=True)
    for path in (tmp_path / "made.pcap", log):
        back = load_frames(str(path))
        assert [(f.id, f.ext, f.data) for f in back] == [(f.id, f.ext, f.data) for f in frames]
        assert all(abs(a.t - b.t) < 1e-5 for a, b in zip(back, frames))


def test_create_refuses_anything_but_read_requests_on_the_request_id():
    R = ecu.REQUEST_ID
    ok = create.Periodic(R, True, [bytes.fromhex("070100000000f8a4")], period=0.5)
    assert len(create.build([ok], 1)) == 2
    for data in ("0702000000f8a400", "0304000d", "2101"):
        with pytest.raises(create.Invalid, match="Only read requests"):
            create.build([create.Periodic(R, True, [bytes.fromhex(data)])], 1)
    assert create.build([create.Periodic(R, False, [b"\x02"])], 0.1)            # the 11-bit ID is another


def test_the_read_request_rule_follows_iso_tp():
    """ADR 0003: single frames of the read form; a first frame of it and its continuations in
    order; nothing else on 0x0CBE1101, 29-bit."""
    R = ecu.REQUEST_ID
    rule = ecu.RequestRule()
    seq = [("070100000000f8a4", True), ("10120100000000f8", True), ("2136374445606164", True),
           ("227c7d9e9fa40000", True), ("2300", False), ("2101", False), ("0702000000f8a400", False),
           ("100c0100000000f8", True), ("2201", False), ("2101", False), ("0601000000f8a4", False),
           ("", False), ("1006010000000000", False)]
    assert [rule.allows(R, True, bytes.fromhex(h)) for h, _ in seq] == [ok for _, ok in seq]
    assert rule.allows(R, False, b"\xff") and rule.allows(0x123, True, b"\xff")


# The connection's replays (#24).

def ready_to_send(conn, arm=True):
    FakeCANPico.records = quiet_records()
    conn.connect()
    wait_for(lambda: conn.state == "listen")
    real_sleep(0.25)
    if arm:
        conn.arm()


def made_up(n=20, cid=0x456):
    return [Frame(1000 + i * 0.005, cid, False, False, bytes([i & 0xFF])) for i in range(n)]


def test_a_replay_needs_arming_and_listening_first(conn):
    with pytest.raises(safety.Refused, match="Not connected"):
        conn.replay(connection.ReplayJob(made_up()))
    ready_to_send(conn, arm=False)
    with pytest.raises(safety.Refused, match="armed"):
        conn.replay(connection.ReplayJob(made_up()))
    conn.arm()
    conn.set_mode("ack")
    wait_for(lambda: conn.state == "ack")
    with pytest.raises(safety.Refused, match="Listening first"):
        conn.replay(connection.ReplayJob(made_up()))
    assert FakeReplayer.last is None


def test_a_replay_is_refused_on_an_ecus_bus(conn):
    conn.connect()                                             # the made-up frames have the broadcast
    wait_for(lambda: conn.state == "listen" and conn.monitor.snapshot()["ecu_frames"] > 0)
    real_sleep(0.25)
    conn.arm()
    with pytest.raises(safety.Refused, match="ECU"):
        conn.replay(connection.ReplayJob(made_up()))
    assert FakeReplayer.last is None


def test_a_replay_runs_guarded_then_listens_again(conn):
    ready_to_send(conn)
    writes = [Frame(1000.001, ecu.REQUEST_ID, True, False, bytes.fromhex("0702000000f8a400"))]
    conn.replay(connection.ReplayJob(made_up() + writes, speed=2))
    wait_for(lambda: any(isinstance(e, connection.ReplayEnded) for e in conn.lis.events))
    wait_for(lambda: conn.state == "listen")
    started = next(e for e in conn.lis.events if isinstance(e, connection.ReplayStarted))
    ended = next(e for e in conn.lis.events if isinstance(e, connection.ReplayEnded))
    assert started.refused == 1 and ended.result.why is None and not ended.result.failed
    assert "CAN_MODE_NORMAL" in ended.result.state["status"]
    assert ("transmitting", None) in conn.lis.states
    assert b"guard = True" in FakeReplayer.last.written and b"mode=CAN.NORMAL" in FakeReplayer.last.written
    assert [d for _, _, d in FakeReplayer.last.frames] == [bytes([i]) for i in range(20)]   # no write
    assert conn.armed and conn.mode == "listen" and b"LISTEN_ONLY" in code_of(FakeCANPico.last)
    with pytest.raises(safety.Refused, match="Listening first"):                 # 2 s again after it
        conn.replay(connection.ReplayJob(made_up()))


def test_the_guard_on_the_board_ends_a_replay_listen_only_and_disarmed(conn):
    ready_to_send(conn)
    conn.set_mode("ack")
    wait_for(lambda: conn.state == "ack")
    real_sleep(0.25)
    FakeReplayer.offline_after = (1, "ecu")
    conn.replay(connection.ReplayJob(made_up(400), loop=True))
    wait_for(lambda: (safety.ECU_SEEN in [r for _, r in conn.lis.states]) and conn.state == "listen")
    assert not conn.armed and conn.mode == "listen" and b"LISTEN_ONLY" in code_of(FakeCANPico.last)


def test_nothing_acknowledging_a_replay_takes_it_offline(conn, monkeypatch):
    assert connection.NO_ACK == 2.0                            # CAP-16: detected within 2 s
    monkeypatch.setattr(connection, "NO_ACK", 0.3)
    ready_to_send(conn)
    FakeReplayer.acked = False
    conn.replay(connection.ReplayJob(made_up(400), loop=True))
    assert conn.wait(5)
    assert conn.state == "offline" and "acknowledged a frame for 0.3 s" in conn.reason and not conn.armed
    assert conn.monitor.snapshot()["status"]["tec"] == 128              # the header showed it rising


def test_a_board_going_quiet_mid_replay_takes_it_offline(conn):
    ready_to_send(conn)
    FakeReplayer.offline_after = (1, "quiet")
    conn.replay(connection.ReplayJob(made_up(400), loop=True))
    assert conn.wait(5)
    assert conn.state == "offline" and "went offline by itself" in conn.reason


def test_ending_a_replay_listens_again_and_stop_goes_offline(conn):
    ready_to_send(conn)
    conn.replay(connection.ReplayJob(made_up(400), loop=True))
    wait_for(lambda: conn.replaying and FakeReplayer.last is not None and FakeReplayer.last.frames)
    with pytest.raises(safety.Refused, match="Replaying"):
        conn.set_mode("ack")
    conn.end_replay()
    wait_for(lambda: conn.state == "listen" and not conn.replaying)
    assert conn.connected and conn.armed
    real_sleep(0.25)
    conn.replay(connection.ReplayJob(made_up(400), loop=True))
    wait_for(lambda: conn.replaying)
    conn.stop()
    assert conn.wait(5) and conn.state == "offline" and not conn.armed
    assert b"\nEND\n" in FakeReplayer.last.written and FakeReplayer.last.closed


def test_disarming_after_stop_plans_nothing(conn):
    """The window's bench switch disarms again once Stop has disarmed: that mustn't bring
    listening back (found by test_app.py's Stop during a replay)."""
    ready_to_send(conn)
    conn.replay(connection.ReplayJob(made_up(400), loop=True))
    wait_for(lambda: conn.replaying)
    conn.stop()
    conn.disarm()
    assert conn.wait(5) and conn.state == "offline"


# The connection's simulator (#26).

def sim_job(**kw):
    return connection.SimJob(ecu.PROFILE_420R, **kw)


def test_the_simulator_needs_arming_and_listening_first(conn):
    with pytest.raises(safety.Refused, match="Not connected"):
        conn.simulate(sim_job())
    ready_to_send(conn, arm=False)
    with pytest.raises(safety.Refused, match="armed"):
        conn.simulate(sim_job())
    conn.arm()
    conn.set_mode("ack")
    wait_for(lambda: conn.state == "ack")
    with pytest.raises(safety.Refused, match="Listening first"):
        conn.simulate(sim_job())
    assert FakeSim.last is None


def test_the_simulator_is_refused_on_an_ecus_bus(conn):
    conn.connect()
    wait_for(lambda: conn.state == "listen" and conn.monitor.snapshot()["ecu_frames"] > 0)
    real_sleep(0.25)
    conn.arm()
    with pytest.raises(safety.Refused, match="ECU"):
        conn.simulate(sim_job())
    assert FakeSim.last is None


def test_the_simulator_runs_its_settings_change_and_it_listens_again(conn):
    ready_to_send(conn)
    conn.simulate(sim_job(delay_ms=5, unanswered=10, broadcast_id=(0x18FF0002, True)))
    wait_for(lambda: conn.simulating and FakeSim.last is not None and FakeSim.last.rows)
    assert conn.job_word == "Simulating" and conn.state == "transmitting"
    for refused in (lambda: conn.set_mode("ack"), lambda: conn.replay(connection.ReplayJob(made_up())),
                    lambda: conn.simulate(sim_job())):
        with pytest.raises(safety.Refused, match="Simulating"):
            refused()
    conn.sim_settings(30, 50)
    wait_for(lambda: FakeSim.last.settings == [(30, 50)])
    wait_for(lambda: any(isinstance(e, simulator.Progress) for e in conn.lis.events), 3)
    assert conn.monitor.snapshot()["status"]["mode"] == "NORMAL"          # the header sees it transmitting
    conn.end_replay()
    wait_for(lambda: conn.state == "listen" and not conn.simulating)
    ended = next(e for e in conn.lis.events if isinstance(e, connection.SimEnded))
    assert ended.result.why == "Switching" and not ended.result.failed and ended.result.offline
    w = FakeSim.last.written
    assert b"BID = 0x18FF0002" in w and b"delay = 5\n" in w and b"share = 10\n" in w and b"mode=CAN.NORMAL" in w
    assert sorted(FakeSim.last.rows) == [1, 2, 3, 4] and FakeSim.last.mem
    assert conn.armed and conn.mode == "listen" and b"LISTEN_ONLY" in code_of(FakeCANPico.last)


@pytest.mark.parametrize("why, reason", [("ecu", None), ("quiet", "went offline by itself")])
def test_the_board_ending_the_simulator(conn, why, reason):
    ready_to_send(conn)
    FakeSim.offline_after = (3, why)
    conn.simulate(sim_job())
    if why == "ecu":                                             # the car guard: listen-only, disarmed
        wait_for(lambda: (safety.ECU_SEEN in [r for _, r in conn.lis.states]) and conn.state == "listen")
        assert not conn.armed and conn.mode == "listen"
    else:
        assert conn.wait(5)
        assert conn.state == "offline" and reason in conn.reason and not conn.armed


def test_nothing_acknowledging_the_simulator_takes_it_offline(conn, monkeypatch):
    monkeypatch.setattr(connection, "NO_ACK", 0.8)
    ready_to_send(conn)
    FakeSim.stuck = True
    conn.simulate(sim_job())
    assert conn.wait(6)
    assert conn.state == "offline" and "acknowledged a frame for 0.8 s" in conn.reason and not conn.armed


def test_stop_takes_the_simulator_offline(conn):
    ready_to_send(conn)
    conn.simulate(sim_job(held=True))
    wait_for(lambda: conn.simulating)
    conn.stop()
    assert conn.wait(5) and conn.state == "offline" and not conn.armed
    assert b"\nEND\n" in FakeSim.last.written and FakeSim.last.closed


def test_a_fault_while_simulating(conn):
    """CAP-18, #32: injected into the simulator running, checked against its bitrate and broadcast."""
    with pytest.raises(safety.Refused, match="Not simulating"):
        conn.inject_fault(faults.Fault("silent", 1.0))
    ready_to_send(conn)
    conn.simulate(sim_job(broadcast_id=(0x18FF0002, True)))
    wait_for(lambda: conn.simulating and FakeSim.last is not None and FakeSim.last.rows)
    with pytest.raises(faults.Invalid, match="own bitrate"):
        conn.inject_fault(faults.Fault("bitrate", 1.0, 0.0, 500000))
    with pytest.raises(faults.Invalid, match="broadcast's own ID"):
        conn.inject_fault(faults.Fault("unknown", 1.0, 0.0, (0x18FF0002, True)))
    conn.inject_fault(faults.Fault("silent", 1.0, 0.0))
    wait_for(lambda: [ln for _, ln in FakeSim.last.faults] == ["F silent 1000"])
    wait_for(lambda: any(isinstance(e, simulator.Injected) for e in conn.lis.events))
    wait_for(lambda: any(isinstance(e, simulator.Progress) and e.fault == "silent" for e in conn.lis.events), 3)
    conn.end_replay()
    wait_for(lambda: conn.state == "listen" and not conn.simulating)
    with pytest.raises(safety.Refused, match="Not simulating"):
        conn.inject_fault(faults.Fault("silent", 1.0))
    assert conn.armed


# Floods (CAP-17, #30).

def flood_job(**kw):
    return connection.FloodJob(flood.Plan(0x18FF0001, lead=b"\x21", **kw.pop("plan", {})), **kw)


def test_a_flood_needs_arming_and_listening_first(conn):
    with pytest.raises(safety.Refused, match="Not connected"):
        conn.flood(flood_job())
    ready_to_send(conn, arm=False)
    with pytest.raises(safety.Refused, match="armed"):
        conn.flood(flood_job())
    conn.arm()
    with pytest.raises(flood.Invalid, match="No flood on 0x0CBE1101"):
        conn.flood(connection.FloodJob(flood.Plan(ecu.REQUEST_ID)))
    conn.set_mode("ack")
    wait_for(lambda: conn.state == "ack")
    with pytest.raises(safety.Refused, match="Listening first"):
        conn.flood(flood_job())
    assert FakeFlood.last is None


def test_a_flood_is_refused_on_an_ecus_bus(conn):
    conn.connect()
    wait_for(lambda: conn.state == "listen" and conn.monitor.snapshot()["ecu_frames"] > 0)
    real_sleep(0.25)
    conn.arm()
    with pytest.raises(safety.Refused, match="ECU"):
        conn.flood(flood_job())
    assert FakeFlood.last is None


def test_a_flood_runs_guarded_takes_a_new_rate_and_listens_again(conn):
    ready_to_send(conn)
    conn.flood(flood_job(plan={"rate": 500}))
    wait_for(lambda: conn.flooding and FakeFlood.last is not None and FakeFlood.last.running)
    assert conn.job_word == "Flooding" and conn.state == "transmitting"
    for refused in (lambda: conn.set_mode("ack"), lambda: conn.replay(connection.ReplayJob(made_up())),
                    lambda: conn.simulate(sim_job()), lambda: conn.flood(flood_job())):
        with pytest.raises(safety.Refused, match="Flooding"):
            refused()
    wait_for(lambda: conn.job is not None and conn.job.session is not None)
    conn.flood_rate(1500)
    wait_for(lambda: FakeFlood.last.rates == [1500])
    wait_for(lambda: any(isinstance(e, flood.Progress) for e in conn.lis.events), 3)
    assert conn.monitor.snapshot()["status"]["mode"] == "NORMAL"
    assert isinstance(next(e for e in conn.lis.events if isinstance(e, (connection.FloodStarted, flood.Started))),
                      connection.FloodStarted)
    conn.end_replay()
    wait_for(lambda: conn.state == "listen" and not conn.flooding)
    ended = next(e for e in conn.lis.events if isinstance(e, connection.FloodEnded))
    assert ended.result.why == "Switching" and not ended.result.failed and ended.result.offline
    w = FakeFlood.last.written
    assert b"\nguard = True\n" in w and b"mode=CAN.NORMAL" in w and b"\nrate = 500\n" in w
    assert conn.armed and conn.mode == "listen" and b"LISTEN_ONLY" in code_of(FakeCANPico.last)


def test_a_timed_flood_and_a_ramp_end_by_themselves(conn):
    ready_to_send(conn)
    conn.flood(flood_job(seconds=0.6))
    wait_for(lambda: any(isinstance(e, connection.FloodEnded) for e in conn.lis.events), 5)
    wait_for(lambda: conn.state == "listen" and not conn.flooding)
    assert conn.armed
    real_sleep(0.25)
    conn.flood(flood_job(ramp=[1000, 2000], step_seconds=0.4))
    wait_for(lambda: sum(isinstance(e, connection.FloodEnded) for e in conn.lis.events) == 2, 5)
    ended = [e for e in conn.lis.events if isinstance(e, connection.FloodEnded)][-1]
    assert [s.rate for s in ended.result.steps] == [1000, 2000] and FakeFlood.last.rates == [2000]
    wait_for(lambda: conn.state == "listen")


@pytest.mark.parametrize("why, reason", [("ecu", None), ("quiet", "went offline by itself")])
def test_the_board_ending_a_flood(conn, why, reason):
    ready_to_send(conn)
    FakeFlood.offline_after = (2, why)
    conn.flood(flood_job())
    if why == "ecu":                                             # the car guard: listen-only, disarmed
        wait_for(lambda: (safety.ECU_SEEN in [r for _, r in conn.lis.states]) and conn.state == "listen")
        assert not conn.armed and conn.mode == "listen"
    else:
        assert conn.wait(5)
        assert conn.state == "offline" and reason in conn.reason and not conn.armed


def test_nothing_acknowledging_a_flood_takes_it_offline(conn, monkeypatch):
    monkeypatch.setattr(connection, "NO_ACK", 0.8)
    ready_to_send(conn)
    FakeFlood.acked = False
    conn.flood(flood_job(plan={"rate": 1000}))
    assert conn.wait(6)
    assert conn.state == "offline" and "acknowledged a frame for 0.8 s" in conn.reason and not conn.armed


def test_stop_takes_a_flood_offline(conn):
    ready_to_send(conn)
    conn.flood(flood_job())
    wait_for(lambda: conn.flooding)
    conn.stop()
    assert conn.wait(5) and conn.state == "offline" and not conn.armed
    assert b"\nEND\n" in FakeFlood.last.written and FakeFlood.last.closed


# Scenarios (CAP-19, #28).

def scenario_job(tmp_path, text):
    return connection.ScenarioJob(scenario.parse("Title: T\n" + text, "t.scenario"), str(tmp_path / "reports"),
                                  "MicroPython v1.16-canpico")


def ended(conn):
    return next((e for e in conn.lis.events if isinstance(e, connection.ScenarioEnded)), None)


def test_a_listening_scenario_needs_no_arming_and_listens_again(conn, tmp_path):
    job = scenario_job(tmp_path, "listen 0.3 s\n  expect heard >= 1\nacknowledge 0.2 s\nwait 0.2 s\n")
    with pytest.raises(safety.Refused, match="Not connected"):
        conn.run_scenario(job)
    ready_to_send(conn, arm=False)
    conn.run_scenario(job)
    assert spin_until(lambda: ended(conn) is not None, 10)
    e = ended(conn)
    assert e.report.result == "passed" and e.error is None and e.report.firmware == "MicroPython v1.16-canpico"
    assert all(Path(p).exists() for p in e.paths) and str(tmp_path / "reports") in e.paths[0]
    wait_for(lambda: conn.state == "listen" and conn.job is None)
    states = [s for s, _ in conn.lis.states]
    assert "ack" in states and "idle" in states and "transmitting" not in states
    kinds = [type(x).__name__ for x in conn.lis.events if type(x).__module__ != "canpico.recorder"]
    assert kinds[0] == "ScenarioStarted" and "StepStarted" in kinds and kinds[-1] == "ScenarioEnded"
    assert not conn.armed


def spin_until(cond, timeout):
    try:
        wait_for(cond, timeout)
        return True
    except AssertionError:
        return False


def test_a_transmitting_scenario_needs_arming_and_listening_first(conn, tmp_path):
    job = scenario_job(tmp_path, "send for 0.2 s\n  frame 123 A5 every 10 ms\n")
    ready_to_send(conn, arm=False)
    with pytest.raises(safety.Refused, match="armed"):
        conn.run_scenario(job)
    conn.arm()
    conn.set_mode("ack")
    wait_for(lambda: conn.state == "ack")
    with pytest.raises(safety.Refused, match="Listening first"):
        conn.run_scenario(job)
    assert FakeReplayer.last is None


def test_a_transmitting_scenario_runs_guarded_and_others_wait(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(scenario, "LISTEN", 0.3)
    ready_to_send(conn)
    conn.run_scenario(scenario_job(tmp_path, "send for 1 s\n  frame 18FF0001 21 every 10 ms\n  expect sent = all\n"
                                             "  expect tec = 0\n"))
    wait_for(lambda: conn.scenario_running)
    assert conn.job_word == "Running a scenario"
    for refused in (lambda: conn.set_mode("ack"), lambda: conn.replay(connection.ReplayJob(made_up())),
                    lambda: conn.simulate(sim_job()), lambda: conn.run_scenario(scenario_job(tmp_path, "wait 1 s\n"))):
        with pytest.raises(safety.Refused, match="Running a scenario"):
            refused()
    assert spin_until(lambda: ended(conn) is not None, 10)
    e = ended(conn)
    assert e.report.result == "passed", e.report.to_markdown()
    assert e.report.outcomes[0].guard == {"heard": 50, "ecu": 0}
    wait_for(lambda: conn.state == "listen" and conn.job is None)
    states = [s for s, _ in conn.lis.states]
    assert states.index("transmitting") > states.index("listen")
    assert conn.monitor.snapshot()["status"]["tec"] == 0 and conn.armed
    assert len(FakeReplayer.last.frames) == 100 and b"\nguard = True\n" in FakeReplayer.last.written


def test_the_ecus_traffic_ends_a_scenario_listen_only_and_disarmed(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(scenario, "LISTEN", 0.3)
    ready_to_send(conn)
    FakeReplayer.last = None
    conn.run_scenario(scenario_job(tmp_path, "send for 1 s\n  frame 123 A5 every 10 ms\n"))
    FakeCANPico.records = quiet_records(20) + [frame_record(150_000, ecu.BROADCAST_ID, True, False, bytes(8))]
    assert spin_until(lambda: ended(conn) is not None, 10)
    assert ended(conn).report.why == safety.ECU_SEEN and ended(conn).report.outcomes[0].guard["ecu"] == 1
    wait_for(lambda: conn.state == "listen" and conn.job is None)
    assert not conn.armed and conn.mode == "listen" and FakeReplayer.last is None
    assert safety.ECU_SEEN in [r for _, r in conn.lis.states]


def test_stop_scenario_listens_again_and_stop_goes_offline(conn, tmp_path):
    ready_to_send(conn, arm=False)
    conn.run_scenario(scenario_job(tmp_path, "listen 30 s\nlisten 1 s\n"))
    wait_for(lambda: conn.scenario_running and conn.state == "listen")
    real_sleep(0.3)
    conn.end_replay()
    assert spin_until(lambda: ended(conn) is not None, 5)
    e = ended(conn)
    assert e.report.result == "stopped" and e.report.why == "Stopped." and e.report.outcomes[1] is None
    assert "Stopped." in Path(e.paths[0]).read_text()
    wait_for(lambda: conn.state == "listen" and conn.job is None)
    conn.lis.events.clear()
    conn.run_scenario(scenario_job(tmp_path, "listen 30 s\n"))
    wait_for(lambda: conn.scenario_running)
    real_sleep(0.3)
    conn.stop()
    assert conn.wait(5) and conn.state == "offline"
    assert ended(conn).report.result == "stopped" and FakeCANPico.last.closed


def test_a_fault_in_a_scenario_takes_it_offline(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(scenario, "LISTEN", 0.3)
    monkeypatch.setattr(scenario, "NO_ACK", 0.5)
    ready_to_send(conn)
    FakeReplayer.acked = False
    conn.run_scenario(scenario_job(tmp_path, "send for 3 s\n  frame 123 A5 every 10 ms\nlisten 1 s\n"))
    assert conn.wait(10)
    assert conn.state == "offline" and "acknowledg" in conn.reason and not conn.armed
    assert ended(conn).report.result == "failed" and ended(conn).report.outcomes[1] is None


def test_a_failed_check_isnt_a_fault(conn, tmp_path):
    ready_to_send(conn, arm=False)
    conn.run_scenario(scenario_job(tmp_path, "listen 0.2 s\n  expect heard = 0\n"))
    assert spin_until(lambda: ended(conn) is not None, 5)
    assert ended(conn).report.result == "failed" and ended(conn).report.why is None
    wait_for(lambda: conn.state == "listen" and conn.job is None)


def test_a_report_that_cant_be_written(conn, tmp_path):
    ready_to_send(conn, arm=False)
    (tmp_path / "file").write_text("")
    job = connection.ScenarioJob(scenario.parse("Title: T\nwait 0.1 s\n"), str(tmp_path / "file" / "reports"))
    conn.run_scenario(job)
    assert spin_until(lambda: ended(conn) is not None, 5)
    assert ended(conn).paths is None and ended(conn).error.startswith("The report couldn't be written")
    wait_for(lambda: conn.state == "listen" and conn.job is None)

