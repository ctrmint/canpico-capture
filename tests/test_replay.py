"""canpico_replay.py, through a fake CANPico running the replayer.

The recordings are built here from made-up frames, with writers written from the pcap,
pcapng and LINKTYPE_CAN_SOCKETCAN layouts, independent of the code under test. No
recording of a real car is used or committed (TEST-01).
"""
import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
import canpico_replay as cr  # noqa: E402

EFF, RTR, ERR = 0x80000000, 0x40000000, 0x20000000

# (seconds, id, extended, remote, data): a broadcast row every 10 ms, a request/reply
# pair, an 11-bit frame and a remote frame, over about 0.3 s.
MADE_UP = []
for i in range(24):
    MADE_UP.append((1000.0 + i * 0.010, 0x0CBB0001, True, False, bytes([4 - i % 4, i, 0, 0, 0x39, 0, 0x90, 0x47])))
MADE_UP += [
    (1000.0125, 0x0CBE1101, True, False, bytes([0x10, 0x0B, 1, 0, 0, 0, 0, 0xF9])),
    (1000.0131, 0x0CBE0111, True, False, bytes([0x06, 0x81, 1, 2, 3, 4, 5, 0])),
    (1000.2000, 0x7DF, False, False, bytes([2, 1, 0])),
    (1000.2100, 0x123, False, True, b""),
]
MADE_UP.sort(key=lambda f: f[0])


def socketcan(cid, ext, rtr, data):
    word = cid | (EFF if ext else 0) | (RTR if rtr else 0)
    return struct.pack(">IB3x", word, len(data)) + data.ljust(8, b"\0")


def pcap_bytes(frames, nano=False, big=False):
    e = ">" if big else "<"
    magic = 0xA1B23C4D if nano else 0xA1B2C3D4
    out = struct.pack(e + "IHHiIII", magic, 2, 4, 0, 0, 65535, 227)
    for t, cid, ext, rtr, data in frames:
        rec = socketcan(cid, ext, rtr, data)
        sec = int(t)
        frac = round((t - sec) * (1e9 if nano else 1e6))
        out += struct.pack(e + "IIII", sec, frac, len(rec), len(rec)) + rec
    # an error frame, which the reader drops
    rec = struct.pack(">IB3x", ERR | 0x4, 8) + bytes(8)
    out += struct.pack(e + "IIII", 1001, 0, len(rec), len(rec)) + rec
    return out


def block(btype, body):
    body += b"\0" * (-len(body) % 4)
    n = 12 + len(body)
    return struct.pack("<II", btype, n) + body + struct.pack("<I", n)


def pcapng_bytes(frames):
    shb = block(0x0A0D0D0A, struct.pack("<IHHq", 0x1A2B3C4D, 1, 0, -1))
    other = block(1, struct.pack("<HHI", 1, 0, 65535))                     # an Ethernet interface: ignored
    tsresol = struct.pack("<HHB3x", 9, 1, 9) + struct.pack("<HH", 0, 0)     # nanoseconds
    can = block(1, struct.pack("<HHI", 227, 0, 65535) + tsresol)
    out = shb + other + can
    out += block(6, struct.pack("<IIIII", 0, 0, 0, 4, 4) + b"\xde\xad\xbe\xef")  # on the Ethernet interface
    for t, cid, ext, rtr, data in frames:
        rec = socketcan(cid, ext, rtr, data)
        ns = round(t * 1e9)
        out += block(6, struct.pack("<IIIII", 1, ns >> 32, ns & 0xFFFFFFFF, len(rec), len(rec)) + rec)
    return out


def candump_text(frames):
    lines = []
    for t, cid, ext, rtr, data in frames:
        idtxt = f"{cid:08X}" if ext else f"{cid:03X}"
        lines.append(f"({t:.6f}) can0 {idtxt}#{'R' if rtr else data.hex().upper()}")
    return "\n".join(lines) + "\n"


def csv_text(frames):
    lines = ["timestamp,id,format,b0,b1,b2,b3,b4,b5,b6,b7"]
    for t, cid, ext, rtr, data in frames:
        if rtr:
            continue
        cells = [f"{b:02X}" for b in data] + [""] * (8 - len(data))
        lines.append(f"{t:.6f},0x{cid:X},{'29-bit' if ext else '11-bit'}," + ",".join(cells))
    return "\n".join(lines) + "\n"


def as_tuples(frames):
    return [(round(f.t, 6), f.id, f.ext, f.rtr, f.data) for f in frames]


EXPECTED = [(round(t, 6), cid, ext, rtr, data) for t, cid, ext, rtr, data in MADE_UP]


@pytest.mark.parametrize("nano,big", [(False, False), (True, False), (False, True)])
def test_pcap(tmp_path, nano, big):
    p = tmp_path / "r.pcap"
    p.write_bytes(pcap_bytes(MADE_UP, nano, big))
    assert as_tuples(cr.load_frames(p)) == EXPECTED


def test_pcapng(tmp_path):
    p = tmp_path / "r.pcapng"
    p.write_bytes(pcapng_bytes(MADE_UP))
    assert as_tuples(cr.load_frames(p)) == EXPECTED


def test_candump_log(tmp_path):
    p = tmp_path / "r.log"
    p.write_text(candump_text(MADE_UP) + "(1001.000000) can0 123##1AABB\n")   # a CAN FD line: left out
    assert as_tuples(cr.load_frames(p)) == EXPECTED


def test_mbetool_csv(tmp_path):
    p = tmp_path / "r.csv"
    p.write_text(csv_text(MADE_UP))
    assert as_tuples(cr.load_frames(p)) == [e for e in EXPECTED if not e[3]]


def test_wrong_link_type(tmp_path):
    b = bytearray(pcap_bytes(MADE_UP))
    b[20:24] = struct.pack("<I", 1)
    p = tmp_path / "eth.pcap"
    p.write_bytes(bytes(b))
    with pytest.raises(ValueError, match="link type 1"):
        cr.load_frames(p)


def frames():
    return [cr.Frame(*f) for f in MADE_UP]


def test_select_window_ids_and_remote():
    chosen, remote = cr.select(frames())
    assert remote == 1 and len(chosen) == len(MADE_UP) - 1
    chosen, remote = cr.select(frames(), ids={0x0CBB0001})
    assert remote == 0 and {f.id for f in chosen} == {0x0CBB0001} and len(chosen) == 24
    chosen, _ = cr.select(frames(), start=0.045, seconds=0.1)     # edges between frames, clear of rounding
    assert all(0.045 <= f.t - 1000.0 < 0.145 for f in chosen) and len(chosen) == 10


def test_play_keeps_the_recorded_timing():
    """Each line goes out no earlier than its time, scaled by --speed."""
    now = [0.0]
    writes = []

    class Port:
        in_waiting = 0

        def read(self, n=1):
            return b""

        def write(self, b):
            writes.append((now[0], b.decode()))

    def sleep(dt):
        now[0] += 0.001

    chosen, _ = cr.select(frames())
    handed, rounds, _, _ = cr.play(Port(), chosen, speed=2.0, loop=False, clock=lambda: now[0], sleep=sleep, show=False)
    assert handed == len(chosen) and rounds == 1
    sent = [(t, line) for t, b in writes for line in b.splitlines()]
    assert len(sent) == len(chosen)
    for (t, line), f in zip(sent, chosen):
        assert line == cr.line_for(f).strip()
        assert t * 2.0 >= (f.t - chosen[0].t) - 1e-9          # never early
        assert t * 2.0 <= (f.t - chosen[0].t) + 0.004          # and not late beyond a step


class FakeReplayer:
    """A serial port that behaves like the CANPico running the replayer."""
    last = None
    skipped = 0

    def __init__(self, *args, **kwargs):
        self.written = b""
        self.out = b""
        self.running = False
        self.lines = []
        self.closed = False
        FakeReplayer.last = self

    @property
    def in_waiting(self):
        return len(self.out)

    def read(self, n=1):
        b, self.out = self.out[:n], self.out[n:]
        return b

    def write(self, b):
        self.written += b
        if b.endswith(b"\x04") and not self.running:
            self.running = True
            self.out += b"READY\n"
        elif self.running and b == b"\x03":
            self.out += b"OFFLINE\n"
        elif self.running:
            for line in b.decode().splitlines():
                if line.startswith("T "):
                    self.lines.append(line)
                elif line == "END":
                    sent = len(self.lines) - FakeReplayer.skipped
                    self.out += (f"S {sent} {FakeReplayer.skipped} CAN(mode=CAN_MODE_NORMAL, TEC=0, REC=0)\n"
                                 "OFFLINE\n").encode()
        return len(b)

    def close(self):
        self.closed = True


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(cr.serial, "Serial", FakeReplayer)
    monkeypatch.setattr(cr.time, "sleep", lambda s: None)
    FakeReplayer.skipped = 0
    return FakeReplayer


def test_refuses_without_bench(tmp_path, fake, capsys):
    p = tmp_path / "r.log"
    p.write_text(candump_text(MADE_UP))
    FakeReplayer.last = None
    with pytest.raises(SystemExit) as e:
        cr.main([str(p), "--port", "x"])
    assert "--bench" in str(e.value) and "never to a car" in str(e.value)
    assert FakeReplayer.last is None                      # the port was never opened


def test_replay_end_to_end(tmp_path, fake, capsys):
    p = tmp_path / "r.log"
    p.write_text(candump_text(MADE_UP))
    cr.main(["--bench", "--speed", "20", "--port", "x", str(p)])
    port = FakeReplayer.last
    code = port.written.split(b"\x01", 1)[1]
    assert b"mode=CAN.NORMAL" in code and b"BITRATE_500K_75" in code
    assert b"CAN(mode=CAN.OFFLINE)" in code               # the replayer always goes offline
    assert b"if c.get_send_space() > 0:" in code and b"skipped += 1" in code   # never waits on a full queue
    data = [f for f in frames() if not f.rtr]
    assert port.lines == [cr.line_for(f).strip() for f in data]
    assert b"END\n" in port.written and port.written.endswith(b"\x02") and port.closed
    out = capsys.readouterr().out
    assert cr.WARNING in out
    assert "1 remote frames left out" in out
    assert f"sent {len(data)}, skipped 0" in out and "The CANPico is offline." in out


def test_id_filter_and_bitrate(tmp_path, fake):
    p = tmp_path / "r.pcap"
    p.write_bytes(pcap_bytes(MADE_UP))
    cr.main(["--bench", "--speed", "20", "--id", "0CBE1101", "--id", "0x7DF", "--bitrate", "250000", "--port", "x", str(p)])
    port = FakeReplayer.last
    assert b"BITRATE_250K_75" in port.written
    assert port.lines == ["T cbe1101 1 100b0100000000f9", "T 7df 0 020100"]


def test_skips_are_explained(tmp_path, fake, capsys):
    p = tmp_path / "r.log"
    p.write_text(candump_text(MADE_UP))
    FakeReplayer.skipped = 5
    cr.main(["--bench", "--speed", "20", "--port", "x", str(p)])
    out = capsys.readouterr().out
    assert "skipped 5" in out and "nothing on the bus acknowledged them" in out
