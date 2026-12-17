"""The core (canpico/, #20) on its own, as the app will use it: events instead of printing, a stop
requested from another thread instead of a signal, and one session per port.

The fake boards are the ones test_capture.py and test_replay.py use; the frames are made up.
"""
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
from canpico import board, recorder, replayer  # noqa: E402
from canpico.stopping import Stop, on_signals  # noqa: E402
from test_capture import FRAMES, FakeCANPico, frames_in  # noqa: E402
from test_replay import FakeReplayer, frames  # noqa: E402


@pytest.fixture
def fake_recorder(monkeypatch):
    monkeypatch.setattr(board.serial, "Serial", FakeCANPico)
    monkeypatch.setattr(board.time, "sleep", lambda s: None)
    monkeypatch.setattr(board, "END_WAIT", 0.2)
    FakeCANPico.records, FakeCANPico.drop, FakeCANPico.damage = None, (), ()
    FakeCANPico.answer_end, FakeCANPico.deaf, FakeCANPico.offline_by_itself = True, False, None
    FakeCANPico.on_read = None
    yield FakeCANPico
    FakeCANPico.on_read = None


@pytest.fixture
def fake_replayer(monkeypatch):
    monkeypatch.setattr(board.serial, "Serial", FakeReplayer)
    monkeypatch.setattr(board.time, "sleep", lambda s: None)
    monkeypatch.setattr(board, "END_WAIT", 0.2)
    FakeReplayer.skipped, FakeReplayer.acked, FakeReplayer.answer_end = 0, True, True
    FakeReplayer.deaf, FakeReplayer.on_line = False, None
    yield FakeReplayer
    FakeReplayer.on_line = None


def test_a_recording_reports_through_events_and_prints_nothing(tmp_path, fake_recorder, capsys):
    events = []
    r = recorder.record("fake", str(tmp_path / "x.pcap"), log=True, seconds=1.2, on_event=events.append)
    assert capsys.readouterr().out == ""
    started = events[0]
    assert isinstance(started, recorder.Started)
    assert (started.bitrate, started.mode, started.pcap, started.log) == (
        500000, "LISTEN_ONLY", str(tmp_path / "x.pcap"), str(tmp_path / "x.log"))
    progress = [e for e in events[1:] if isinstance(e, recorder.Progress)]
    assert len(progress) == len(events) - 1 >= 1
    assert progress[-1].frames == len(FRAMES) and progress[-1].missed == 0
    assert progress[-1].busiest[0] == ("0xCBB0001", 500) and len(progress[-1].busiest) == 4
    assert r.recorder.frames == len(FRAMES) and r.offline and not r.failed and r.reason is None
    assert len(frames_in(tmp_path / "x.pcap")) == len(FRAMES)


def test_a_stop_from_another_thread_ends_a_recording_cleanly(tmp_path, fake_recorder):
    """As the app's Stop button will: the session runs off the main thread, with no signal handler."""
    stop, result = Stop(), {}
    handler = signal.getsignal(signal.SIGINT)
    t = threading.Thread(target=lambda: result.update(r=recorder.record("fake", str(tmp_path / "x.pcap"), stop=stop)), daemon=True)
    t.start()
    end = time.time() + 5
    while (FakeCANPico.last is None or FakeCANPico.last.reads < 20) and time.time() < end:
        time.sleep(0.01)
    stop.request()
    t.join(5)
    assert not t.is_alive()
    r = result["r"]
    assert r.reason == "Stopped." and r.offline and not r.failed
    assert b"\nEND\n" in FakeCANPico.last.written and FakeCANPico.last.closed
    assert signal.getsignal(signal.SIGINT) is handler            # the core never touches signals


def test_a_stop_from_another_thread_ends_a_replay_cleanly(fake_replayer):
    stop, result, events = Stop(), {}, []
    chosen, _ = replayer.select(frames())
    t = threading.Thread(target=lambda: result.update(r=replayer.replay("x", chosen, loop=True, stop=stop,
                                                                        on_event=events.append)), daemon=True)
    t.start()
    end = time.time() + 5
    while (FakeReplayer.last is None or len(FakeReplayer.last.frames) < 30) and time.time() < end:
        time.sleep(0.01)
    stop.request("Stopped from the app")
    t.join(5)
    assert not t.is_alive()
    r = result["r"]
    assert r.why == "Stopped from the app" and not r.failed and r.offline
    assert r.state["handed"] >= 30 and r.state["rounds"] >= 1
    assert FakeReplayer.last.written.endswith(b"\x02") and FakeReplayer.last.closed
    assert all(isinstance(e, replayer.Progress) for e in events)


def test_one_session_per_port(tmp_path, fake_recorder):
    port = tmp_path / "ttyACM9"
    port.touch()
    link = tmp_path / "usb-MicroPython_Board-if00"
    link.symlink_to(port)
    b = board.Board(str(port))
    with pytest.raises(board.Busy):
        board.Board(str(port))
    with pytest.raises(board.Busy):                               # the by-id link is the same board
        board.Board(str(link))
    with pytest.raises(board.Busy):
        recorder.record(str(link), str(tmp_path / "x.pcap"), seconds=0.1)
    assert not (tmp_path / "x.pcap").exists()
    b.close()
    board.Board(str(link)).close()                                # free again once closed


def test_a_board_that_doesnt_start_is_stopped_and_its_port_freed(tmp_path, fake_recorder, monkeypatch):
    monkeypatch.setattr(board, "START_WAIT", 0.1)
    FakeCANPico.deaf = True                                       # and no answer to Ctrl-C

    class Silent(FakeCANPico):
        def _start(self):
            self.out += b"Traceback (most recent call last):\nSyntaxError: invalid syntax\n"
    monkeypatch.setattr(board.serial, "Serial", Silent)
    with pytest.raises(board.BoardError) as e:
        recorder.record("fake", str(tmp_path / "x.pcap"))
    assert "didn't start the recorder" in str(e.value) and "SyntaxError" in str(e.value)
    assert Silent.last.written.endswith(b"\x03\x02") and Silent.last.closed   # Ctrl-C, back to the REPL
    assert not (tmp_path / "x.pcap").exists()
    board.Board("fake").close()


def test_a_file_that_cant_be_written_stops_the_board_first(tmp_path, fake_recorder):
    with pytest.raises(OSError):
        recorder.record("fake", str(tmp_path / "no" / "x.pcap"))
    assert FakeCANPico.last.written.endswith(b"\x03\x02") and FakeCANPico.last.closed
    board.Board("fake").close()


def test_signals_request_a_stop_and_are_put_back():
    stop = Stop()
    before = signal.getsignal(signal.SIGTERM)
    with on_signals(stop):
        os.kill(os.getpid(), signal.SIGTERM)
        os.kill(os.getpid(), signal.SIGINT)                       # a second one changes nothing
        assert stop.requested and stop.reason == "Stopped by SIGTERM"
    assert signal.getsignal(signal.SIGTERM) is before


def test_the_core_needs_no_gtk():
    """CAP-11: the command line never needs GTK."""
    code = ("import sys, canpico.board, canpico.files, canpico.recorder, canpico.replayer, canpico.stopping, "
            "canpico.simulator, canpico.faults, canpico.flood, canpico.scenario, canpico.connection, canpico_capture, canpico_replay, "
            "canpico_simulate, canpico_flood, canpico_scenario; assert not [m for m in sys.modules if m == 'gi' or m.startswith('gi.')]")
    subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parents[1], check=True)
