"""The fake CANPico as a fixture for the app's tests (test_app_core.py, test_app.py): the recorder's
fake (test_capture.py), which becomes the replayer's (test_replay.py) when the replayer's program
is uploaded. test_capture.py and test_replay.py have their own fixtures of the same name, which
take precedence there."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
from canpico import board  # noqa: E402
from test_capture import FakeCANPico  # noqa: E402
from test_replay import FakeReplayer  # noqa: E402


class FakeBoard:
    """One port: the recorder's fake until the replayer's program arrives, then the replayer's."""
    last = None

    def __init__(self, *args, **kwargs):
        self.dev = FakeCANPico(*args, **kwargs)
        self._args = (args, kwargs)
        FakeBoard.last = self

    def write(self, b):
        if isinstance(self.dev, FakeCANPico) and b.endswith(b"\x04") and b"CANFrame.from_bytes" in b:
            old, (args, kwargs) = self.dev, self._args
            old.close()
            self.dev = FakeReplayer(*args, **kwargs)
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
    yield FakeCANPico
    FakeCANPico.on_read = FakeReplayer.on_line = FakeReplayer.offline_after = None
