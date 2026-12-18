"""The fake CANPico as a fixture for the app's tests (test_app_core.py, test_app.py): the recorder's
fake (test_capture.py), which becomes the replayer's (test_replay.py) when the replayer's program
is uploaded. test_capture.py and test_replay.py have their own fixtures of the same name, which
take precedence there.

no_real_ports keeps every test away from a real CANPico (#26): a test that reached one would
transmit on the bench bus."""
import sys
from pathlib import Path

import pytest
import serial

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
from canpico import board  # noqa: E402
from test_capture import FakeCANPico  # noqa: E402
from test_replay import FakeReplayer  # noqa: E402
from test_simulator import FakeSim  # noqa: E402
from test_flood import FakeFlood  # noqa: E402
from test_endtoend import FakeCounting, FakeStream  # noqa: E402


class NoRealPort(serial.SerialException):
    pass


@pytest.fixture(autouse=True)
def no_real_ports(monkeypatch, tmp_path):
    """No test opens a real port: serial.Serial refuses unless a test's fake replaces it, and
    find_port finds nothing unless a test points it at its own folder."""
    def refuse(port=None, *args, **kwargs):
        raise NoRealPort(f"a test tried to open {port}: tests never open a real port")
    monkeypatch.setattr(serial, "Serial", refuse)
    monkeypatch.setattr(board, "BY_ID", str(tmp_path / "no-real-ports" / "*MicroPython*-if00"))


class FakeBoard:
    """One port: the recorder's fake until the replayer's, the simulator's (counting: #38's) or the
    flood's program arrives, then that one's."""
    last = None

    def __init__(self, *args, **kwargs):
        self.dev = FakeCANPico(*args, **kwargs)
        self._args = (args, kwargs)
        FakeBoard.last = self

    def write(self, b):
        if isinstance(self.dev, FakeCANPico) and b.endswith(b"\x04") and b"CANFrame.from_bytes" in b:
            old, (args, kwargs) = self.dev, self._args
            old.close()
            self.dev = (FakeFlood if b"\nFILL = " in b else FakeCounting if b"\ncq = 1" in b
                        else FakeSim if b"REQ = 0x0CBE1101" in b else FakeReplayer)(*args, **kwargs)
            self.dev.written = old.written
        return self.dev.write(b)

    def __getattr__(self, name):
        return getattr(self.dev, name)


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(board.serial, "Serial", FakeBoard)
    monkeypatch.setattr(board.time, "sleep", lambda s: None)
    monkeypatch.setattr(board, "END_WAIT", 0.2)
    FakeCANPico.records, FakeCANPico.drop, FakeCANPico.damage = None, (), ()
    FakeCANPico.answer_end, FakeCANPico.deaf, FakeCANPico.offline_by_itself = True, False, None
    FakeCANPico.on_read = None
    FakeCANPico.last = None
    FakeReplayer.skipped, FakeReplayer.acked, FakeReplayer.answer_end = 0, True, True
    FakeReplayer.deaf, FakeReplayer.on_line, FakeReplayer.offline_after = False, None, None
    FakeReplayer.last = None
    FakeSim.stuck, FakeSim.offline_after, FakeSim.last = False, None, None
    FakeStream.quiet, FakeStream.drop = False, ()
    FakeFlood.acked, FakeFlood.offline_after, FakeFlood.last, FakeFlood.bus_fps = True, None, None, 3000
    yield FakeCANPico
    FakeCANPico.on_read = FakeReplayer.on_line = FakeReplayer.offline_after = FakeSim.offline_after = None
    FakeFlood.offline_after = None
