"""The fake CANPico as a fixture for the app's tests (test_app_core.py, test_app.py). test_capture.py
has its own fixture of the same name, which takes precedence there."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
from canpico import board  # noqa: E402
from test_capture import FakeCANPico  # noqa: E402


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(board.serial, "Serial", FakeCANPico)
    monkeypatch.setattr(board.time, "sleep", lambda s: None)
    monkeypatch.setattr(board, "END_WAIT", 0.2)
    FakeCANPico.records, FakeCANPico.drop, FakeCANPico.damage = None, (), ()
    FakeCANPico.answer_end, FakeCANPico.deaf, FakeCANPico.offline_by_itself = True, False, None
    FakeCANPico.on_read = None
    FakeCANPico.last = None
    yield FakeCANPico
    FakeCANPico.on_read = None
