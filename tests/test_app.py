"""The desktop app's window (#22, #24) against the fake CANPico, under a display: the board's state,
Stop, the bench switch and its confirmation, the car guard, closing, a lost port, recording,
replaying and made-up frames.

These need GTK 4, libadwaita and a display (a real one, Xvfb, or a headless compositor). Without
them they're skipped, unless CANPICO_APP_TESTS=1, as in CI, which makes that a failure.
"""
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from time import sleep as real_sleep

import pytest
import serial

REQUIRED = os.environ.get("CANPICO_APP_TESTS") == "1"
try:
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import GLib, Gtk
    HAVE = Gtk.init_check()
    WHY = "no display"
except (ImportError, ValueError) as e:
    HAVE, WHY = False, f"no GTK 4 or libadwaita: {e}"
if not HAVE:
    if REQUIRED:
        raise RuntimeError(f"CANPICO_APP_TESTS=1 but {WHY}")
    pytest.skip(WHY, allow_module_level=True)

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))
import canpico_app.record_page as record_page  # noqa: E402
import canpico_app.simulate_page as simulate_page  # noqa: E402
from canpico import board, compare, create, ecu, faults, safety, scenario  # noqa: E402
from canpico.files import Frame, load_frames  # noqa: E402
from canpico_app.app import App  # noqa: E402
from test_app_core import quiet_records  # noqa: E402
from test_capture import FakeCANPico, frame_record, frames_in  # noqa: E402
from test_replay import FakeReplayer  # noqa: E402
from test_simulator import FakeSim  # noqa: E402
from test_flood import FakeFlood  # noqa: E402


def spin(cond=lambda: False, timeout=5.0):
    """Run the main loop until cond() or timeout; True if cond() held."""
    ctx = GLib.MainContext.default()
    end = time.time() + timeout
    while time.time() < end:
        while ctx.pending():
            ctx.iteration(False)
        if cond():
            return True
        real_sleep(0.01)
    return cond()


_app = []


def the_app():
    """One application for the module: a second one in the process would clash on D-Bus."""
    if not _app:
        app = App(signals=False, app_id=None)
        app.register(None)
        _app.append(app)
    return _app[0]


@pytest.fixture
def win(fake, monkeypatch, tmp_path):
    monkeypatch.setattr(safety, "LISTEN", 0.2)
    by_id = tmp_path / "by-id"
    by_id.mkdir()
    (by_id / "usb-MicroPython_Board_in_FS_mode_test0001-if00").touch()
    monkeypatch.setattr(board, "BY_ID", str(by_id / "*MicroPython*-if00"))
    monkeypatch.setattr(record_page, "default_folder", lambda: str(tmp_path / "recordings"))
    app = the_app()
    app.window = None                                  # a new window for every test
    app.activate()
    w = app.window
    spin(lambda: not w.connect_page._probing, 5)
    yield w
    if w.get_visible():
        w.close()
        spin(lambda: not w.get_visible(), 15)
    if w.conn is not None:
        w.conn.close(5)


def connect(w):
    w.connect_page.toggle()
    assert spin(lambda: w.badge.get_label() == "Listen only")


def send_later(records):
    """Make the fake CANPico send records at its next read: frames after something started."""
    def more(port, n):
        FakeCANPico.on_read = None
        port.out += b"B %d " % port.total + b"".join(records).hex().encode() + b"\n"
        port.total += len(records)
    FakeCANPico.on_read = more


def answer(w, response):
    d = w.arm_dialog
    assert d is not None
    d.emit("response", response)
    d.force_close()
    spin(timeout=0.1)


def test_it_opens_offline_with_transmitting_greyed_out(win):
    assert win.badge.get_label() == "Offline" and win.badge.has_css_class("offline")
    assert not win.stop_button.get_sensitive() and not win.bench.get_sensitive()
    page = win.connect_page
    assert page.port.endswith("test0001-if00") and page.button.get_sensitive()
    assert not page.beacon.get_sensitive() and not page.mode.get_sensitive()
    assert page.beacon.get_visible() and page.mode.get_visible()          # greyed, not hidden
    assert not win.record_page.button.get_sensitive()


def test_the_apps_icon(win):
    """#40: the icon comes from the clone, installed or not, for the window and the About dialog."""
    from canpico_app import desktop
    theme = Gtk.IconTheme.get_for_display(win.get_display())
    assert theme.has_icon(desktop.APP_ID) and theme.has_icon(desktop.APP_ID + "-symbolic")
    assert Gtk.Window.get_default_icon_name() == desktop.APP_ID
    icon = theme.lookup_icon(desktop.APP_ID, None, 128, 1, Gtk.TextDirection.NONE, 0)
    assert icon.get_file().get_path() == str(desktop.ICONS / desktop.ICON_FILES[0])


def test_every_icon_the_app_names_is_in_the_theme(win):
    """#40: an icon theme can lack a name (Adwaita 50 has no utilities-system-monitor-symbolic, which
    left Watch with the missing-icon picture): each symbolic icon the app names must be there."""
    import re
    from pathlib import Path
    names = set()
    for f in (Path(__file__).parents[1] / "canpico_app").glob("*.py"):
        names |= set(re.findall(r'"([a-z0-9.-]+-symbolic)"', f.read_text()))
    theme = Gtk.IconTheme.get_for_display(win.get_display())
    assert len(names) > 10 and [n for n in sorted(names) if not theme.has_icon(n)] == []


def test_connecting_listens_only_and_watch_shows_the_bus(win):
    connect(win)
    assert b"mode=CAN.LISTEN_ONLY" in FakeCANPico.last.written and b"beacon = True" not in FakeCANPico.last.written
    assert win.stop_button.get_sensitive() and win.bench.get_sensitive()
    assert win.connect_page.mode.get_selected() == 0 and not win.connect_page.bitrate.get_sensitive()
    assert spin(lambda: "0CBB0001" in win.watch_page.ids.get_label())
    assert win.watch_page.values_head.get_label() == "420R broadcast"
    assert spin(lambda: win.watch_page.stats["errors"].get_label() == "2")
    assert spin(lambda: win.counters.get_label().startswith("TEC 0  REC 8"))
    buf = win.watch_page.buffer
    assert spin(lambda: "CBB0001" in buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False))


def test_stop_takes_it_offline(win):
    connect(win)
    win.activate_action("win.stop", None)
    assert spin(lambda: win.badge.get_label() == "Offline")
    assert FakeCANPico.last.closed and b"\nEND\n" in FakeCANPico.last.written
    assert win.status.get_label() == "Stopped." and not win.stop_button.get_sensitive()


def test_acknowledging_shows_in_the_header(win):
    connect(win)
    win.connect_page.mode.set_selected(1)
    assert spin(lambda: win.badge.get_label() == "Acknowledging" and win.badge.has_css_class("ack"))
    assert b"mode=CAN.ACK_ONLY" in FakeCANPico.last.written


def test_bench_mode_asks_first_and_names_what_will_transmit(win):
    FakeCANPico.records = quiet_records()
    connect(win)
    win.bench.set_active(True)
    spin(timeout=0.2)
    d = win.arm_dialog
    assert "0x0CBB0001" in d.get_body() and "Never on a car" in d.get_body()
    answer(win, "cancel")
    assert not win.conn.armed and not win.bench.get_active() and not win.connect_page.beacon.get_sensitive()
    win.bench.set_active(True)
    spin(timeout=0.2)
    answer(win, "arm")
    assert spin(lambda: win.conn.armed and win.bench.get_active() and win.connect_page.beacon.get_sensitive())
    real_sleep(0.25)
    win.connect_page.beacon.set_active(True)
    assert spin(lambda: win.badge.get_label() == "Transmitting" and win.badge.has_css_class("transmitting"))
    assert b"beacon = True" in FakeCANPico.last.written
    win.connect_page.toggle()                                         # disconnect
    assert spin(lambda: win.badge.get_label() == "Offline")
    assert not win.bench.get_active() and not win.connect_page.beacon.get_active()
    connect(win)                                                      # a new connection isn't armed
    assert not win.conn.armed and not win.bench.get_active() and not win.connect_page.beacon.get_sensitive()


def test_the_car_guard_refuses_the_beacon(win):
    connect(win)                                                      # the made-up frames have the broadcast
    win.bench.set_active(True)
    spin(timeout=0.2)
    answer(win, "arm")
    real_sleep(0.25)
    spin(lambda: win.conn.monitor.snapshot()["ecu_frames"] > 0)
    win.connect_page.beacon.set_active(True)
    spin(timeout=0.2)
    assert "ECU" in win.last_refusal and not win.connect_page.beacon.get_active()
    assert win.badge.get_label() == "Listen only" and b"beacon = True" not in FakeCANPico.last.written


def test_the_car_guard_stops_the_beacon(win):
    FakeCANPico.records = quiet_records()
    connect(win)
    win.bench.set_active(True)
    spin(timeout=0.2)
    answer(win, "arm")
    real_sleep(0.25)
    FakeCANPico.records = quiet_records(20) + [frame_record(300_000, ecu.BROADCAST_ID, True, False, bytes(8))]
    win.connect_page.beacon.set_active(True)
    assert spin(lambda: win.status.get_label() == safety.ECU_SEEN)
    assert spin(lambda: win.badge.get_label() == "Listen only")
    assert not win.bench.get_active() and not win.connect_page.beacon.get_active()


def test_closing_the_window_waits_for_offline(win):
    connect(win)
    port = FakeCANPico.last
    win.close()
    assert spin(lambda: not win.get_visible(), 10)
    assert port.closed and b"\nEND\n" in port.written and win.conn.state == "offline"


def test_a_lost_port_goes_offline_and_says_so(win):
    FakeCANPico.records = quiet_records()
    connect(win)
    win.bench.set_active(True)
    spin(timeout=0.2)
    answer(win, "arm")

    def on_read(port, n):
        raise serial.SerialException("device disconnected")
    FakeCANPico.on_read = on_read
    assert spin(lambda: win.badge.get_label() == "Offline")
    assert "lost the CANPico" in win.status.get_label() and not win.bench.get_active()


def test_recording_with_a_marker_then_the_counts(win, tmp_path):
    connect(win)
    page = win.record_page
    page.name.set_text("bench")
    page.log.set_active(True)
    page.toggle()
    assert not win.connect_page.mode.get_sensitive()                 # no switching from the moment it's pressed
    assert spin(lambda: page.button.get_label() == "Stop recording")
    assert not win.connect_page.mode.get_sensitive()                 # nor while recording
    send_later(quiet_records(40) + [frame_record(500_000, ecu.BROADCAST_ID, True, False, bytes(8))])
    assert spin(lambda: page.current.stats()["frames"] == 41)
    page.note.set_text("first")
    page.mark()
    spin(timeout=0.3)
    page.toggle()
    assert spin(lambda: page.button.get_label() == "Record")
    folder = tmp_path / "recordings"
    assert len(frames_in(folder / "bench.pcap")) == 41
    assert (folder / "bench.log").exists() and "first" in (folder / "bench.markers.txt").read_text()
    assert "0CBB0001" in page.done_counts.get_label() and page.open_folder.get_sensitive()
    assert page.name.get_text() != "bench" and win.connect_page.mode.get_sensitive()


def test_recordings_stay_out_of_the_repository(win):
    connect(win)
    page = win.record_page
    page.folder = str(ROOT / "captures")
    page.toggle()
    spin(timeout=0.2)
    assert "outside the repository" in win.last_refusal and page.current is None


def test_a_trigger_waits_then_records(win, tmp_path):
    connect(win)
    page = win.record_page
    page.name.set_text("trig")
    page.trigger.set_selected(1)
    page.trig_id.set_text("0x7DF")
    page.before.set_value(0)
    page.toggle()
    assert spin(lambda: page.current is not None and page.current.waiting)
    send_later([frame_record(9_000_000 + i * 1000, 0x123 if i < 3 else 0x7DF, False, False, b"\x01")
                for i in range(5)])
    assert spin(lambda: page.current is not None and page.current.triggered is not None)
    page.toggle()
    assert spin(lambda: page.button.get_label() == "Record")
    got = frames_in(tmp_path / "recordings" / "trig.pcap")
    assert [f[1] for f in got] == [0x7DF, 0x7DF]


SIGNALLED = textwrap.dedent("""
    import os, sys, time
    sys.path[:0] = [{root!r}, {tests!r}]
    from canpico import board
    from test_capture import FakeCANPico
    board.serial.Serial = FakeCANPico
    board.time.sleep = lambda s: None
    board.END_WAIT = 0.2
    board.BY_ID = {by_id!r}
    from gi.repository import GLib
    from canpico_app.app import App
    app = App(app_id=None)
    def go():
        w = app.window
        if w.connect_page._probing:
            return True
        if w.conn is None:
            w.connect_page.toggle()
        if w.badge.get_label() != "Listen only":
            return True
        print("READY", flush=True)
        return False
    app.connect("activate", lambda a: GLib.timeout_add(100, go))
    code = app.run([])
    port = FakeCANPico.last
    print("EXIT", code, app.window.conn.state, port.closed, b"END" in port.written, flush=True)
""")


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP])
def test_a_signal_closes_it_offline(tmp_path, sig):
    by_id = tmp_path / "by-id"
    by_id.mkdir()
    (by_id / "usb-MicroPython_Board_in_FS_mode_test0001-if00").touch()
    code = SIGNALLED.format(root=str(ROOT), tests=str(Path(__file__).parent),
                            by_id=str(by_id / "*MicroPython*-if00"))
    p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline().strip() == "READY"
        p.send_signal(sig)
        out = p.stdout.read()
        assert p.wait(15) == 0
    finally:
        p.kill()
    assert "EXIT 0 offline True True" in out


# Replay and Create (#24).

def armed_and_listening(w):
    FakeCANPico.records = quiet_records()
    connect(w)
    w.bench.set_active(True)
    spin(timeout=0.2)
    answer(w, "arm")
    assert spin(lambda: w.conn.armed)
    real_sleep(0.25)


def a_recording(tmp_path):
    frames = [Frame(1000 + i * 0.01, 0x456 if i % 2 else 0x7DF, False, False, bytes([i])) for i in range(40)]
    frames.append(Frame(1000.205, ecu.REQUEST_ID, True, False, bytes.fromhex("0702000000f8a400")))   # a write
    path = str(tmp_path / "bench.pcap")
    create.write(frames, path)
    return path


def test_replay_waits_for_bench_mode_then_transmits_and_listens_again(win, tmp_path):
    page = win.replay_page
    page.load(a_recording(tmp_path))
    assert spin(lambda: page.frames is not None)
    assert "41 frames" in page.summary.get_subtitle() and len(page.checks) == 3
    assert not page.button.get_sensitive()                             # offline
    FakeCANPico.records = quiet_records()
    connect(win)
    assert not page.button.get_sensitive() and page.button.get_visible()   # not armed: greyed, not hidden
    win.bench.set_active(True)
    spin(timeout=0.2)
    answer(win, "arm")
    assert spin(lambda: page.button.get_sensitive())
    real_sleep(0.25)
    page.speed.set_value(4)
    page.toggle()
    assert spin(lambda: win.badge.get_label() == "Transmitting")
    assert spin(lambda: page.state_row.get_title() == "Done", 10)
    assert spin(lambda: win.badge.get_label() == "Listen only")
    assert page.counts.rows["Handed over"].get_label() == "40" and page.counts.rows["Left out"].get_label() == "1"
    assert len(FakeReplayer.last.frames) == 40 and all(c != ecu.REQUEST_ID for c, _, _ in FakeReplayer.last.frames)
    assert win.conn.armed and page.button.get_label() == "Replay"


def test_replay_sends_only_the_chosen_ids(win, tmp_path):
    page = win.replay_page
    page.load(a_recording(tmp_path))
    assert spin(lambda: page.frames is not None)
    armed_and_listening(win)
    page.all_ids.set_active(False)
    assert page.id_list.get_sensitive()
    page.checks[(0x456, False)].set_active(True)
    page.speed.set_value(4)
    page.toggle()
    assert spin(lambda: page.state_row.get_title() == "Done", 10)
    assert {c for c, _, _ in FakeReplayer.last.frames} == {0x456} and len(FakeReplayer.last.frames) == 20


def test_stop_ends_a_replay_offline_and_disarmed(win, tmp_path):
    page = win.replay_page
    page.load(a_recording(tmp_path))
    assert spin(lambda: page.frames is not None)
    armed_and_listening(win)
    page.loop.set_active(True)
    page.toggle()
    assert spin(lambda: page.running and page.button.get_label() == "Stop replay")
    assert spin(lambda: page.counts.rows["Rounds"].get_label() not in ("–", "0"), 4)   # 0.2 s a round
    assert page.counts.rows["Left out"].get_label() == "1"
    assert not win.connect_page.mode.get_sensitive() and not win.connect_page.beacon.get_sensitive()
    assert not win.record_page.button.get_sensitive()
    win.activate_action("win.record", None)
    assert win.last_refusal == "Replaying" and win.record_page.current is None
    win.activate_action("win.stop", None)
    assert spin(lambda: win.badge.get_label() == "Offline")
    assert not page.running and page.button.get_label() == "Replay" and not page.button.get_sensitive()
    assert not win.conn.armed and FakeReplayer.last.closed


def test_the_guard_on_the_board_ends_a_replay_in_the_app(win, tmp_path):
    page = win.replay_page
    page.load(a_recording(tmp_path))
    assert spin(lambda: page.frames is not None)
    armed_and_listening(win)
    FakeReplayer.offline_after = (1, "ecu")
    page.loop.set_active(True)
    page.toggle()
    assert spin(lambda: win.status.get_label() == safety.ECU_SEEN and win.badge.get_label() == "Listen only")
    assert page.state_row.get_title().startswith("Stopped: the ECU") and not win.conn.armed
    assert not win.bench.get_active()


def test_create_writes_a_made_up_recording(win, tmp_path):
    page = win.create_page
    page.car.set_selected(1)                                           # 420R
    a, b = page.value_spins["Engine speed"]
    a.set_value(1000)
    b.set_value(5000)
    page.length.set_value(2)
    page.fid.set_text("7DF")
    page.fdata.set_text("02 01 0c, 02 01 05")
    page.fperiod.set_value(100)
    page.add_frames()
    assert len(page.items) == 1 and page.fdata.get_text() == ""
    assert page.summary.get_subtitle() == "120 frames on 2 IDs"           # 25 cycles × 4 rows + 20
    files = page.write_to(str(tmp_path / "made"))
    assert files == [str(tmp_path / "made.pcap"), str(tmp_path / "made.log")]
    frames = load_frames(files[0])
    rpm = [x for f in frames if f.id == ecu.BROADCAST_ID
           for v, x in ecu.PROFILE_420R.decode(f.data) if v.name == "Engine speed"]
    assert rpm[0] == 1000 and 4800 < rpm[-1] <= 5000 and rpm == sorted(rpm)
    assert [f.data for f in frames if f.id == 0x7DF][:3] == [b"\x02\x01\x0c", b"\x02\x01\x05", b"\x02\x01\x0c"]


def test_create_refuses_writes_to_the_ecu(win):
    page = win.create_page
    page.fid.set_text("0CBE1101")
    page.fdata.set_text("07 02 00 00 00 00 F8 A4")
    page.add_frames()
    assert page.items == [] and win.last_refusal == "Only read requests on 0x0CBE1101"
    page.fdata.set_text("07 01 00 00 00 00 F8 A4")
    page.add_frames()
    assert len(page.items) == 1


def test_create_sends_once_armed(win):
    page = win.create_page
    page.fid.set_text("456")
    page.fdata.set_text("01 02")
    page.fperiod.set_value(10)
    page.add_frames()
    page.length.set_value(0.3)
    assert not page.send.get_sensitive()                              # offline
    FakeCANPico.records = quiet_records()
    connect(win)
    real_sleep(0.25)
    spin(timeout=0.1)
    assert not page.send.get_sensitive() and page.send.get_visible()   # not armed: greyed, not hidden
    win.bench.set_active(True)
    spin(timeout=0.2)
    answer(win, "arm")
    assert spin(lambda: page.send.get_sensitive())
    page.toggle()
    assert spin(lambda: page.state_row.get_title() == "Done", 10)
    assert FakeReplayer.last.frames == [(0x456, False, b"\x01\x02")] * 30
    assert spin(lambda: win.badge.get_label() == "Listen only")


# Simulate (#26).

def test_simulate_waits_for_bench_mode_and_runs_until_ended(win, tmp_path):
    page = win.simulate_page
    win.replay_page.load(a_recording(tmp_path))                       # so only simulating greys Replay out
    assert spin(lambda: win.replay_page.frames is not None)
    assert page.bid.get_text() == "0CBB0001" and not page.button.get_sensitive()      # offline
    page.car.set_selected(1)
    assert page.bid.get_text() == "0000032E"                                           # the 620R's
    page.car.set_selected(0)
    FakeCANPico.records = quiet_records()
    connect(win)
    real_sleep(0.25)
    spin(timeout=0.1)
    assert not page.button.get_sensitive() and page.button.get_visible()   # not armed: greyed, not hidden
    win.bench.set_active(True)
    spin(timeout=0.2)
    answer(win, "arm")
    assert spin(lambda: page.button.get_sensitive()) and win.replay_page.button.get_sensitive()
    page.bid.set_text("zz")
    assert not page.button.get_sensitive() and page.bid.has_css_class("error")
    page.bid.set_text("18FF0002")
    assert page.button.get_sensitive() and not page.bid.has_css_class("error")
    page.delay.set_value(5)
    page.toggle()
    assert spin(lambda: page.running and page.button.get_label() == "Stop simulating")
    assert page.state_row.get_subtitle() == "The 420R, broadcast on 18FF0002"
    assert not page.car.get_sensitive() and not page.bid.get_sensitive() and page.delay.get_sensitive()
    assert spin(lambda: page.counts.labels["Broadcast sent"].get_label() not in ("–", "0"), 3)
    assert page.shown.labels["Engine speed, rpm"].get_label() not in ("–", "")
    assert page.counts.labels["Other frames heard"].get_label() == "0"          # what the board heard (#34)
    page.unanswered.set_value(25)                                     # changed while it runs
    assert spin(lambda: FakeSim.last.settings and FakeSim.last.settings[-1] == (5, 25))
    assert not win.connect_page.mode.get_sensitive() and not win.record_page.button.get_sensitive()
    assert not win.replay_page.button.get_sensitive() and not win.create_page.send.get_sensitive()
    win.activate_action("win.record", None)
    assert win.last_refusal == "Simulating"
    page.toggle()
    assert spin(lambda: not page.running and win.badge.get_label() == "Listen only")
    assert page.state_row.get_title() == "Stopped" and win.conn.armed
    w = FakeSim.last.written
    assert b"BID = 0x18FF0002" in w and b"BEXT = True" in w and b"delay = 5\n" in w and FakeSim.last.closed


def test_the_guard_on_the_board_ends_the_simulator_in_the_app(win):
    page = win.simulate_page
    armed_and_listening(win)
    FakeSim.offline_after = (3, "ecu")
    page.toggle()
    assert spin(lambda: win.status.get_label() == safety.ECU_SEEN and win.badge.get_label() == "Listen only")
    assert page.state_row.get_title().startswith("Stopped: the ECU") and not win.conn.armed
    assert not win.bench.get_active() and not page.running


def test_stop_ends_the_simulator_offline(win):
    page = win.simulate_page
    armed_and_listening(win)
    page.values.set_selected(1)                                       # held
    page.toggle()
    assert spin(lambda: page.running)
    assert page.shown.labels["Engine speed, rpm"].get_label() == "900"
    win.activate_action("win.stop", None)
    assert spin(lambda: win.badge.get_label() == "Offline")
    assert not page.running and page.button.get_label() == "Simulate" and not page.button.get_sensitive()
    assert not win.conn.armed and FakeSim.last.closed


def test_a_fault_from_the_simulate_page(win):
    """CAP-18, #32: the fault's value greyed out when it takes none, an ID that isn't one marked,
    Inject greyed out, not hidden, until simulating; the fault under way and the frames it held."""
    page = win.simulate_page
    kinds = simulate_page.KINDS
    assert page.fault_kind.get_subtitle() == faults.KINDS[kinds[0]].tests and not page.fault_value.get_sensitive()
    page.fault_kind.set_selected(kinds.index("unknown"))
    assert page.fault_value.get_sensitive() and page.fault_value.get_title() == "ID, hex"
    page.fault_value.set_text("0CBB0001")
    assert page.fault_value.has_css_class("error")
    page.fault_value.set_text("18FF0003")
    assert not page.fault_value.has_css_class("error")
    assert not page.inject_button.get_sensitive() and page.inject_button.get_visible()
    armed_and_listening(win)
    page.bid.set_text("18FF0002")
    page.toggle()
    assert spin(lambda: page.running and page.inject_button.get_sensitive())
    page.fault_kind.set_selected(kinds.index("silent"))
    page.fault_seconds.set_value(1.5)
    page.inject()
    assert spin(lambda: FakeSim.last.faults and FakeSim.last.faults[-1][1] == "F silent 1500")
    assert spin(lambda: page.counts.labels["Fault"].get_label() == "Silent")
    page.fault_kind.set_selected(kinds.index("bitrate"))
    page.fault_value.set_text("500000")
    assert not page.inject_button.get_sensitive() and page.fault_value.has_css_class("error")   # its own
    page.fault_value.set_text("250k")
    page.inject()
    assert spin(lambda: FakeSim.last.faults[-1][1] == "F bitrate 1500 BITRATE_250K_75")
    page.toggle()
    assert spin(lambda: not page.running and not page.inject_button.get_sensitive())
    assert page.counts.labels["Fault"].get_label() == "None" and win.conn.armed
    page.inject()
    assert win.last_refusal == "Not simulating"


# Flood (CAP-17, #30).

def test_flood_waits_for_bench_mode_and_takes_a_new_rate(win):
    page = win.flood_page
    assert not page.button.get_sensitive() and page.button.get_visible()                 # offline
    assert page.state_row.get_subtitle() == "18FF0001, 8 bytes: 21, as fast as the bus takes them"
    assert page.limit_label.get_label() == "3,816" and not page.last.get_sensitive()      # one ID: greyed
    page.first.set_text("0CBE1101")
    assert page.state_row.get_subtitle() == "No flood on 0x0CBE1101: only read requests go there"
    page.first.set_text("zz")
    assert page.first.has_css_class("error") and page.limit_label.get_label() == "–"
    page.first.set_text("18FF0001")
    assert not page.first.has_css_class("error")
    page.pick.set_selected(1)
    assert page.last.get_sensitive()
    page.pick.set_selected(0)
    page.pace.set_selected(1)                                                            # frames a second
    page.rate.set_value(500)
    assert page.rate.get_sensitive() and not page.load.get_sensitive() and not page.burst.get_sensitive()
    assert page.state_row.get_subtitle().endswith("500 a second")
    FakeCANPico.records = quiet_records()
    connect(win)
    real_sleep(0.25)
    spin(timeout=0.1)
    assert not page.button.get_sensitive() and page.button.get_visible()   # not armed: greyed, not hidden
    win.bench.set_active(True)
    spin(timeout=0.2)
    answer(win, "arm")
    assert spin(lambda: page.button.get_sensitive())
    page.toggle()
    assert spin(lambda: page.running and page.button.get_label() == "Stop flood")
    assert win.badge.get_label() == "Transmitting" and not page.first.get_sensitive() and page.rate.get_sensitive()
    assert spin(lambda: page.counts.labels["Sent"].get_label() not in ("–", "0"), 3)
    assert page.counts.labels["Set, a second"].get_label() == "500"
    page.rate.set_value(1500)                                         # changed while it runs
    assert spin(lambda: FakeFlood.last.rates == [1500])
    assert spin(lambda: page.counts.labels["Set, a second"].get_label() == "1,500", 3)
    assert page.state_row.get_subtitle().endswith("1,500 a second")
    assert not win.replay_page.button.get_sensitive() and not win.simulate_page.button.get_sensitive()
    win.activate_action("win.record", None)
    assert win.last_refusal == "Flooding"
    page.toggle()
    assert spin(lambda: not page.running and win.badge.get_label() == "Listen only")
    assert page.state_row.get_title() == "Stopped" and win.conn.armed and page.first.get_sensitive()
    w = FakeFlood.last.written
    assert b"\nrate = 500\n" in w and b"\nguard = True\n" in w and FakeFlood.last.closed


def test_a_flood_ramp_lists_its_steps(win):
    page = win.flood_page
    page.pace.set_selected(4)
    page.ramp_from.set_value(1000)
    page.ramp_to.set_value(2000)
    page.ramp_step.set_value(1000)
    page.step_seconds.set_value(1)
    assert not page.seconds.get_sensitive() and page.ramp_from.get_sensitive() and not page.rate.get_sensitive()
    assert page.no_steps.get_visible() and not page.no_steps.get_sensitive()
    armed_and_listening(win)
    page.toggle()
    assert spin(lambda: page.running)
    assert page.state_row.get_subtitle() == "18FF0001, 8 bytes: 21, a ramp from 1,000 to 2,000 a second"
    assert spin(lambda: not page.running, 8)
    assert [r.get_title() for r in page.ramp_rows] == ["1,000 a second", "2,000 a second"]
    assert not page.no_steps.get_visible()
    assert FakeFlood.last.rates == [2000] and spin(lambda: win.badge.get_label() == "Listen only")
    real_sleep(0.3)                                                   # the car guard's listening first
    spin(timeout=0.1)
    page.toggle()                                                     # a second run starts a new list
    assert spin(lambda: page.running)
    assert page.ramp_rows == [] and page.no_steps.get_visible()
    page.toggle()
    assert spin(lambda: not page.running and win.badge.get_label() == "Listen only")


def test_the_guard_on_the_board_ends_a_flood_in_the_app(win):
    page = win.flood_page
    armed_and_listening(win)
    FakeFlood.offline_after = (1, "ecu")
    page.toggle()
    assert spin(lambda: win.status.get_label() == safety.ECU_SEEN and win.badge.get_label() == "Listen only")
    assert page.state_row.get_title().startswith("Stopped: the ECU") and not win.conn.armed
    assert not win.bench.get_active() and not page.running


def test_stop_ends_a_flood_offline(win):
    page = win.flood_page
    armed_and_listening(win)
    page.pace.set_selected(3)                                         # bursts
    page.toggle()
    assert spin(lambda: page.running)
    assert page.counts.labels["Set, a second"].get_label() == "–"
    win.activate_action("win.stop", None)
    assert spin(lambda: win.badge.get_label() == "Offline")
    assert not page.running and page.button.get_label() == "Flood" and not page.button.get_sensitive()
    assert not win.conn.armed and FakeFlood.last.closed and b"\nBURST = 20\n" in FakeFlood.last.written


# Scenarios (CAP-19, #28).

def a_scenario(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text)
    return str(p)


def test_scenarios_lists_the_starter_set_and_runs_one_that_listens(win, tmp_path, monkeypatch):
    page = win.scenarios_page
    assert page.folder == str(tmp_path / "recordings" / "reports")
    names = [os.path.basename(p) for p, _ in page.items]
    assert names == ["acknowledged.scenario", "busy-bus.scenario", "flood.scenario", "node-faults.scenario",
                     "node-polling.scenario", "quiet-bus.scenario"]
    assert page.current().title == "Made-up frames acknowledged" and page.kind_row.get_title() == "Bench only"
    page.select(names.index("quiet-bus.scenario"))
    assert page.kind_row.get_title() == "Listens only" and page.needs_row.get_subtitle().startswith("a CAN node")
    assert [r.get_title() for r in page.step_rows] == ["1. Listen for 10 s"]
    assert not page.button.get_sensitive() and page.button.get_visible()            # offline: greyed
    page.add_file(a_scenario(tmp_path, "short.scenario",
                             "Title: Short\nNeeds: a quiet bus\nlisten 0.3 s\n  expect heard = 0\nwait 0.2 s\n"))
    assert page.current().title == "Short" and len(page.step_rows) == 2
    FakeCANPico.records = []
    connect(win)
    assert spin(lambda: page.button.get_sensitive()) and not win.conn.armed      # no arming to listen
    page.toggle()
    assert spin(lambda: page.running and page.button.get_label() == "Stop scenario")
    assert not page.list.get_sensitive() and not win.replay_page.button.get_sensitive()
    seen = []
    assert spin(lambda: seen.append(win.badge.get_label()) or (not page.running and seen[-1] == "Listen only"), 10)
    assert "Idle" in seen                                                         # the wait: offline between steps
    assert page.state_row.get_title() == "Passed"
    assert [r.result.get_label() for r in page.step_rows] == ["Passed", "Passed"]
    assert page.step_rows[0].get_subtitle() == "heard = 0: got 0"
    md = page.last_paths[0]
    assert os.path.exists(md) and page.report_row.get_subtitle() == os.path.basename(md)
    assert page.open_report.get_sensitive() and "# Short: passed" in open(md).read()


def test_a_scenario_that_transmits_waits_for_bench_mode(win, tmp_path, monkeypatch):
    monkeypatch.setattr(scenario, "LISTEN", 0.2)
    page = win.scenarios_page
    page.add_file(a_scenario(tmp_path, "send.scenario", "Title: Send\nsend for 1.5 s\n  frame 18FF0001 21 every 10 ms\n"
                                                         "  expect sent = all\nlisten 0.2 s\n"))
    FakeCANPico.records = quiet_records()
    connect(win)
    real_sleep(0.25)
    spin(timeout=0.1)
    assert page.kind_row.get_title() == "Bench only" and not page.button.get_sensitive()    # not armed
    win.bench.set_active(True)
    spin(timeout=0.2)
    answer(win, "arm")
    assert spin(lambda: page.button.get_sensitive())
    page.toggle()
    assert spin(lambda: win.badge.get_label() == "Transmitting", 5)
    assert spin(lambda: page.state_row.get_subtitle().startswith("handed over"), 3)        # the counts as it sends
    assert not win.simulate_page.button.get_sensitive() and not win.create_page.send.get_sensitive()
    win.activate_action("win.record", None)
    assert win.last_refusal == "Running a scenario"
    assert spin(lambda: not page.running, 10) and page.state_row.get_title() == "Passed"
    assert spin(lambda: win.badge.get_label() == "Listen only") and win.conn.armed
    assert len(FakeReplayer.last.frames) == 150


def test_a_scenarios_device_mode(win, tmp_path, monkeypatch):
    """The Mode heading's boundary (#34): shown with the scenario, summed up in each step's result."""
    page = win.scenarios_page
    names = [os.path.basename(p) for p, _ in page.items]
    page.select(names.index("acknowledged.scenario"))
    assert page.mode_row.get_subtitle() == "LISTEN ACK: may send nothing but acknowledgements"
    assert page.step_rows[0].get_subtitle() == "Expect sent = all, skipped = 0, late = 0, tec = 0"   # the Mode's aren't listed
    page.select(names.index("node-polling.scenario"))
    assert page.mode_row.get_subtitle() == "POLL: may send read requests on 0CBE1101"
    page.select(names.index("quiet-bus.scenario"))
    assert page.mode_row.get_subtitle() == "–" and page.mode_row.get_visible()
    page.add_file(a_scenario(tmp_path, "mode.scenario", "Title: Mode\nMode: LISTEN ACK\nlisten 0.3 s\n"
                                                         "  expect heard >= 0\nlisten 0.3 s\n"))
    FakeCANPico.records = [frame_record(10_000, 0x123, False, False, b"\xa5")]
    connect(win)
    assert spin(lambda: page.button.get_sensitive())
    page.toggle()
    assert spin(lambda: page.running)
    assert spin(lambda: not page.running, 10) and page.state_row.get_title() == "Failed"
    assert page.step_rows[0].result.get_label() == "Failed"
    assert page.step_rows[0].get_subtitle() == "heard &gt;= 0: got 1, 1 frame outside LISTEN ACK"   # markup
    assert "- 123 [1] A5 at " in open(page.last_paths[0]).read()


def test_compare_a_nodes_log(win, tmp_path, monkeypatch):
    """Compare (#36): both files before Compare; the counts, the frames missing, bytes only when
    asked; and a pair it can't compare. It needs no CANPico."""
    page = win.compare_page
    win.stack.set_visible_child_name("compare")
    assert not page.button.get_sensitive() and page.state_row.get_title() == "Ready"
    rec = [Frame(i * 0.01, 0x18FF0001, True, False, bytes([0x21, i, 0, 0, 0, 0, 0, 0])) for i in range(200)]
    node = [Frame(f.t + 50.0, f.id, f.ext, False, f.data) for f in rec]
    del node[42]
    create.write(rec, str(tmp_path / "run.pcap"))
    create.write(node, str(tmp_path / "node.pcap"))
    monkeypatch.setattr(compare, "load_node_log", lambda path, repo=None: compare.load_recording(path))
    page.set_node_log(str(tmp_path / "node.pcap"))
    assert not page.button.get_sensitive()                              # the recording too
    page.set_recording(str(tmp_path / "run.pcap"))
    assert page.button.get_sensitive() and page.rec_row.get_subtitle() == "run.pcap"
    page.run()
    assert spin(lambda: not page.comparing) and page.state_row.get_title() == "Frames missing"
    labels = {name: label.get_label() for name, label in page.counts.labels.items()}
    assert labels["Node's log"] == "199" and labels["Matched"] == "199" and labels["Missing from the node's log"] == "1"
    assert labels["Missing from the recording"] == "0" and labels["Late"] == "0"
    assert labels["Drift, ppm"].startswith(("+", "-")) and labels["Latest, ms"].startswith("+")
    row = page.missing.get_row_at_index(0)
    assert row.get_subtitle() == "Not in the node's log" and row.get_title().endswith("18FF0001 [8]")
    assert page.missing.get_row_at_index(1) is None
    page.data.set_active(True)
    assert page.missing.get_row_at_index(0).get_title().endswith("18FF0001 [8]  21 2A 00 00 00 00 00 00")
    page.set_recording(str(tmp_path / "missing.pcap"))
    page.run()
    assert spin(lambda: not page.comparing) and page.state_row.get_title() == "Can't compare"
    assert "missing.pcap: No such file" in page.state_row.get_subtitle()
    assert page.counts.labels["Matched"].get_label() == "–" and page.missing.get_row_at_index(0) is None
    assert win.conn is None or not win.conn.connected                    # nothing was connected


def test_end_to_end(win):
    """End to end (#38): Run greyed out until armed and with a multicast group; waiting for the
    stream, counting, then the result; with no stream, why, and listening again."""
    from test_endtoend import FakeStream
    page = win.endtoend_page
    page.receiver = FakeStream
    page.seconds.set_value(5)
    assert not page.button.get_sensitive() and page.button.get_visible()            # offline
    FakeCANPico.records = quiet_records()
    connect(win)
    real_sleep(0.25)
    spin(timeout=0.1)
    assert not page.button.get_sensitive() and page.button.get_visible()            # not armed: greyed
    win.bench.set_active(True)
    spin(timeout=0.2)
    answer(win, "arm")
    assert spin(lambda: page.button.get_sensitive())
    page.group.set_text("10.0.0.1")
    assert not page.button.get_sensitive()                                          # not a multicast group
    page.group.set_text("239.10.10.10")
    assert page.button.get_sensitive()
    page.toggle()
    assert spin(lambda: page.running and page.button.get_label() == "Stop run")
    assert not page.seconds.get_sensitive() and not win.simulate_page.button.get_sensitive()
    win.activate_action("win.record", None)
    assert win.last_refusal == "Running end to end"
    assert spin(lambda: page.state_row.get_title() == "Counting", 5) and win.badge.get_label() == "Transmitting"
    assert spin(lambda: page.now.labels["Engine speed"].get_label() not in ("–", "0"), 3)
    assert spin(lambda: not page.running, 10), page.state_row.get_title()
    assert page.state_row.get_title() == "Every count arrived"
    labels = {n: lab.get_label() for n, lab in page.result.labels.items()}
    assert int(labels["Counted"]) >= 50 and labels["Lost"] == "0" and labels["Older after newer"] == "0"
    assert labels["Sequence gaps"] == "0" and labels["Twice"] == "0"
    assert float(page.delay.labels["Median"].get_label()) > 0 and page.node_row.get_subtitle().startswith("0.14.1, LISTEN ACK")
    assert spin(lambda: win.badge.get_label() == "Listen only" and win.conn.armed, 5)   # listening again
    FakeStream.quiet = True
    real_sleep(0.25)                                                   # the car guard's listening again
    spin(timeout=0.1)
    page.toggle()
    assert spin(lambda: page.state_row.get_title() == "No stream heard", 10), win.last_refusal
    assert page.state_row.get_subtitle() == "UDP port 5010"
    assert page.result.labels["Counted"].get_label() == "–" and page.delay.labels["Median"].get_label() == "–"
    assert "No stream from a node heard on UDP port 5010" in page.state_row.get_tooltip_text()
    assert spin(lambda: win.badge.get_label() == "Listen only", 5) and not page.running


def test_stop_scenario_and_stop(win, tmp_path):
    page = win.scenarios_page
    page.add_file(a_scenario(tmp_path, "long.scenario", "Title: Long\nlisten 30 s\nlisten 1 s\n"))
    page.add_file(a_scenario(tmp_path, "bad.scenario", "Title: Bad\nlisten\n"))
    bad = [os.path.basename(p) for p, _ in page.items].index("bad.scenario")
    row = page.list.get_row_at_index(bad)
    assert not row.get_sensitive() and "Line 2: a time is missing" in row.get_subtitle()
    assert page.current() is None and not page.button.get_sensitive()        # the unreadable one: nothing to run
    page.select([os.path.basename(p) for p, _ in page.items].index("long.scenario"))
    FakeCANPico.records = []
    connect(win)
    page.toggle()
    assert spin(lambda: page.step_rows[0].result.get_label() == "Running")
    page.toggle()                                                        # Stop scenario: listening again
    assert spin(lambda: not page.running and win.badge.get_label() == "Listen only", 5)
    assert page.state_row.get_title() == "Stopped" and page.step_rows[1].result.get_label() == "Not run"
    assert page.step_rows[0].result.get_label() == "Stopped"                    # cut short, not failed
    page.toggle()
    assert spin(lambda: page.running)
    win.activate_action("win.stop", None)                                # Stop: offline
    assert spin(lambda: win.badge.get_label() == "Offline", 5)
    assert not page.running and page.state_row.get_title() == "Stopped" and not page.button.get_sensitive()


def test_reports_stay_out_of_the_clone(win):
    page = win.scenarios_page
    page.set_folder(str(ROOT / "reports"))
    assert win.last_refusal == "Choose a folder outside the repository" and "recordings" in page.folder



# The instrument (#46, CAP-23): screens, readouts, lamps, the bench interlock.

RUNS = ("record", "replay", "create", "simulate", "flood", "scenarios", "endtoend")
TRANSMITTING = ("replay", "create", "simulate", "flood", "scenarios", "endtoend")


def locks(win):
    """What each page's interlock line says under its run control."""
    return {n: getattr(win, f"{n}_page").interlock.get_label() for n in RUNS + ("connect", "compare")}


def test_every_run_control_says_why_it_cant_start(win):
    """#46: Replay greyed out with no reason given. Every run control now says why, in a line kept
    under it: not connected, bench mode off, recording, the beacon, another run, or its own reason."""
    got = locks(win)
    assert got["connect"] == "" and got["compare"] == "Open the node's log"
    assert {got[n] for n in RUNS} == {"Not connected"}
    FakeCANPico.records = quiet_records()
    connect(win)
    real_sleep(0.25)
    spin(timeout=0.1)
    got = locks(win)
    assert got["record"] == "" and {got[n] for n in TRANSMITTING} == {"Bench mode is off"}
    assert not win.replay_page.button.get_sensitive()
    win.bench.set_active(True)
    spin(timeout=0.2)
    answer(win, "arm")
    assert spin(lambda: locks(win)["simulate"] == "")
    got = locks(win)
    assert got["replay"] == "No recording" and {got[n] for n in ("create", "flood", "scenarios", "endtoend")} == {""}

    for page, entry, bad, why in (
            (win.simulate_page, win.simulate_page.bid, "zz", "The broadcast ID isn't hex"),
            (win.flood_page, win.flood_page.first, "zz", "Check the settings"),
            (win.endtoend_page, win.endtoend_page.group, "10.0.0.1", "The group isn't a multicast address")):
        good = entry.get_text()
        entry.set_text(bad)
        assert page.interlock.get_label() == why and not page.button.get_sensitive()
        entry.set_text(good)
        assert page.interlock.get_label() == "" and page.button.get_sensitive()

    win.conn.beacon(True)
    assert spin(lambda: win.conn.beaconing)
    win._update_controls()
    assert {locks(win)[n] for n in TRANSMITTING} == {"Bench beacon is on"}
    win.conn.beacon(False)
    win._update_controls()
    assert spin(lambda: locks(win)["simulate"] == "")

    win.record_page.toggle()
    assert spin(lambda: win.record_page.current is not None)
    got = locks(win)
    assert got["record"] == "" and {got[n] for n in TRANSMITTING} == {"Recording"}
    assert spin(lambda: win.record_page.frames.value.get_label() != "–")      # the recording's figures
    win.record_page.toggle()
    assert spin(lambda: win.record_page.current is None and locks(win)["simulate"] == "")
    assert win.record_page.frames.value.get_label() == "–"

    real_sleep(0.25)                                    # the new session listens first (the car guard)
    spin(timeout=0.1)
    win.simulate_page.toggle()
    assert spin(lambda: win.simulate_page.running), (win.last_refusal, win.simulate_page.state_row.get_title(),
                                                     win.simulate_page.state_row.get_subtitle(), win.conn.state)
    got = locks(win)
    assert got["simulate"] == "" and {got[n] for n in RUNS if n != "simulate"} == {"Simulating"}
    win.simulate_page.toggle()
    assert spin(lambda: not win.simulate_page.running and win.badge.get_label() == "Listen only")
    win.activate_action("win.stop", None)
    assert spin(lambda: win.badge.get_label() == "Offline")
    assert {locks(win)[n] for n in RUNS} == {"Not connected"}


def test_bench_mode_armed_shows_in_the_header_and_on_every_page_that_transmits(win):
    FakeCANPico.records = quiet_records()
    connect(win)
    assert set(win.tx_tags) == set(TRANSMITTING)
    assert win.bench_word.get_label() == "Bench" and not win.bench_box.has_css_class("armed")
    assert not any(t.has_css_class("armed") for t in win.tx_tags.values())
    assert win.mode_lamp.state == "good"
    win.bench.set_active(True)
    spin(timeout=0.2)
    answer(win, "arm")
    assert spin(lambda: win.bench_word.get_label() == "Armed")
    assert win.bench_box.has_css_class("armed") and all(t.has_css_class("armed") for t in win.tx_tags.values())
    win.bench.set_active(False)
    assert spin(lambda: win.bench_word.get_label() == "Bench") and not win.conn.armed
    assert not any(t.has_css_class("armed") for t in win.tx_tags.values())
    win.activate_action("win.stop", None)
    assert spin(lambda: win.badge.get_label() == "Offline") and win.mode_lamp.state == "off"


def test_the_bus_state_is_a_lamp_beside_its_word(win):
    connect(win)
    assert spin(lambda: win.bus.word.get_label() == "Error active")
    assert win.bus.state == "good" and win.counters.get_label().startswith("TEC 0  REC 8")
    from canpico_app.window import bus_lamp
    assert [bus_lamp(s) for s in ("Error Active", "Error Passive", "Bus Off", None)] == ["good", "warn", "bad", "off"]
    win.activate_action("win.stop", None)
    assert spin(lambda: win.badge.get_label() == "Offline")
    assert win.bus.state == "off" and win.bus.word.get_label() == "–"


def test_the_pages_are_grouped_by_what_they_do_to_the_bus(win):
    spin(timeout=0.1)
    heads = []
    for i, name in enumerate(win._page_names):
        head = win.page_list.get_row_at_index(i).get_header()
        heads.append((name, head.get_label() if head is not None else None))
    assert heads == [("connect", "Bus"), ("watch", None), ("record", None), ("replay", "Bench"), ("create", None),
                     ("simulate", None), ("flood", None), ("scenarios", None), ("compare", "Checks"),
                     ("endtoend", None)]
    win.page_list.select_row(win.page_list.get_row_at_index(win._page_names.index("flood")))
    assert win.stack.get_visible_child_name() == "flood"


def test_the_ecus_own_ids_wear_their_colours(win):
    from canpico_app import instrument
    assert instrument.identity(ecu.BROADCAST_ID, True) == instrument.BROADCAST
    assert instrument.identity(0x32E, False) == instrument.BROADCAST                    # the 620R's
    assert instrument.identity(ecu.REQUEST_ID, True) == instrument.REQUESTS
    assert instrument.identity(ecu.REPLY_ID, True) == instrument.REPLIES
    assert instrument.identity(ecu.REQUEST_ID, False) is None and instrument.identity(0x123, False) is None
    connect(win)
    assert spin(lambda: "0CBB0001" in win.watch_page.ids.get_label())
    lines = win.watch_page.ids.get_label().split("\n")
    assert instrument.BROADCAST in next(x for x in lines if "0CBB0001" in x)
    assert "span" not in next(x for x in lines if x.split()[0] == "123")          # no mark: the ink only
    buf = win.watch_page.buffer
    assert spin(lambda: "■" in buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False))


def test_a_readout_keeps_its_place_whatever_it_shows(win):
    from canpico_app import instrument
    r = instrument.Readout("Sent", "/s", 6)
    first = r.measure(Gtk.Orientation.HORIZONTAL, -1)[:2]
    for text in ("123456789012", "7", "–"):
        r.set(text)
        assert r.measure(Gtk.Orientation.HORIZONTAL, -1)[:2] == first
    r.set("1", stale=True)
    assert r.has_css_class("stale")
    assert instrument.split_unit("Longest gap, µs") == ("Longest gap", "µs")
    assert instrument.split_unit("Set, a second") == ("Set", "/s")
    assert instrument.split_unit("Missing from the node's log") == ("Missing from the node's log", "")
    grid = instrument.Readouts(("Sent", "Delay"), unit="ms")
    assert [r.unit.get_label() for r in grid.readouts.values()] == ["ms", "ms"]
    grid.show({"Sent": 1500, "Delay": "late"})
    assert grid.labels["Sent"].get_label() == "1,500" and grid.labels["Delay"].get_label() == "late"


def pixel(surface, x, y):
    data, stride = surface.get_data(), surface.get_stride()
    b, g, r = data[int(y) * stride + int(x) * 4:int(y) * stride + int(x) * 4 + 3]
    return r / 255, g / 255, b / 255


def near(a, b, tol=0.08):
    return all(abs(x - y) < tol for x, y in zip(a, b))


def test_the_wiring_plug_is_drawn_from_its_pins(win):
    """CLAUDE.md's lesson: the plug is the socket's mirror image. Seen from its pins with the wide row on
    top, CAN-H (6) is 3rd from the left and CAN-L (14) directly below it."""
    import cairo
    from canpico_app.connect_page import CAN_H, CAN_L, Plug
    plug, w, h = Plug(), 600, 176
    top = [plug.centre(p, w) for p in range(8, 0, -1)]
    assert [x for x, _ in top] == sorted(x for x, _ in top) and len({y for _, y in top}) == 1
    assert plug.centre(6, w) == top[2]
    x14, y14 = plug.centre(14, w)
    assert x14 == top[2][0] and y14 > top[2][1]
    surface = cairo.ImageSurface(cairo.FORMAT_RGB24, w, h)
    plug._draw(None, cairo.Context(surface), w, h)
    for pin, colour in ((6, CAN_H), (14, CAN_L)):
        x, y = plug.centre(pin, w)
        assert near(pixel(surface, x - 7, y), colour)
    x5, y5 = plug.centre(5, w)
    assert not near(pixel(surface, x5 - 7, y5), CAN_H)


def test_the_graph_draws_a_graticule_and_the_value(win):
    import cairo
    from canpico_app import instrument
    from canpico_app.graph import Graph, rgb
    g = Graph()
    surface = cairo.ImageSurface(cairo.FORMAT_RGB24, 600, 190)
    g.show([], 60.0)
    g._draw(None, cairo.Context(surface), 600, 190)                              # No data
    g.show([(t, 1000 + 10 * t) for t in range(61)], 60.0, "rpm", instrument.BROADCAST)
    g.hover = 300
    surface = cairo.ImageSurface(cairo.FORMAT_RGB24, 600, 190)
    g._draw(None, cairo.Context(surface), 600, 190)
    trace = sum(near(pixel(surface, x, y), rgb(instrument.BROADCAST), 0.06) for x in range(60, 590, 3)
                for y in range(4, 170, 2))
    assert trace > 20


def test_the_panel_follows_light_and_dark(win):
    from gi.repository import Adw
    app, style = win.get_application(), Adw.StyleManager.get_default()
    try:
        style.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        assert spin(lambda: app.css.get_property("prefers-color-scheme") == Gtk.InterfaceColorScheme.DARK, 2)
        style.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
        assert spin(lambda: app.css.get_property("prefers-color-scheme") == Gtk.InterfaceColorScheme.LIGHT, 2)
    finally:
        style.set_color_scheme(Adw.ColorScheme.DEFAULT)
