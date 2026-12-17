"""caterham-can-node's own Python, loaded from its clone (CAP-20): its log reader (clog.py) for
./compare and its stream's (c7ns.py) for ./endtoend. One copy of each format, the node's; both
need only Python's standard library. The clone is CATERHAM_CAN_NODE, or beside this one."""
from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = {"clog": "tools/caterham_logger/clog.py", "c7ns": "tools/c7ns.py"}
WHAT = {"clog": "log reader", "c7ns": "stream reader"}


class Unavailable(Exception):
    """The node's file isn't there, or can't be read; the message says what to do."""


def repo():
    return Path(os.environ.get("CATERHAM_CAN_NODE", ROOT.parent / "caterham-can-node"))


def load(which, where=None):
    """The node's module (clog or c7ns), loaded from its file under its own name here."""
    path = Path(where or repo()) / FILES[which]
    if not path.is_file():
        raise Unavailable(f"The node's {WHAT[which]} isn't there: clone caterham-can-node beside this one, "
                          "or set CATERHAM_CAN_NODE to its folder")
    name = f"canpico_node_{which}"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod                # dataclasses look themselves up there
    try:
        spec.loader.exec_module(mod)
    except Exception:
        del sys.modules[name]
        raise
    return mod
