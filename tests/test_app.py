"""The desktop app's window (#22) against the fake CANPico, under a display: the board's state,
Stop, the bench switch and its confirmation, the car guard, closing, a lost port, recording.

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
from canpico import board, ecu, safety  # noqa: E402
from canpico_app.app import App  # noqa: E402
from test_app_core import quiet_records  # noqa: E402
from test_capture import FakeCANPico, frame_record, frames_in  # noqa: E402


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
    assert spin(lambda: page.button.get_label() == "Stop recording")
    assert not win.connect_page.mode.get_sensitive()                 # no switching while recording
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
