"""CAN frames and the files they're kept in. Classical CAN only.

Written: pcap (LINKTYPE_CAN_SOCKETCAN, the format of SocketCAN captures) and candump -L text.
Read: pcap, pcapng, candump -L logs and the CSV from mbetool's can-dump. Error frames, such as
the recorder's loss markers, are skipped when reading.
"""
import csv
import io
import struct

CAN_EFF_FLAG = 0x80000000
CAN_RTR_FLAG = 0x40000000
CAN_ERR_FLAG = 0x20000000
CAN_ERR_CRTL = 0x00000004            # SocketCAN: controller problems, in data[1]
CAN_ERR_CRTL_RX_OVERFLOW = 0x01
LINKTYPE_CAN_SOCKETCAN = 227
PCAP_HEADER = struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, LINKTYPE_CAN_SOCKETCAN)


class Frame:
    __slots__ = ("t", "id", "ext", "rtr", "data")

    def __init__(self, t, cid, ext, rtr, data):
        self.t, self.id, self.ext, self.rtr, self.data = t, cid, ext, rtr, bytes(data)

    def __repr__(self):
        return f"Frame({self.t:.6f}, {self.id:#x}, ext={self.ext}, rtr={self.rtr}, {self.data.hex()})"


def pcap_record(t, word, dlc, data):
    """One pcap record: the time, then the SocketCAN frame (a big-endian ID word with flags, the
    length, 3 bytes of padding, and the data padded to 8 bytes)."""
    rec = struct.pack(">IB3x", word, dlc) + data.ljust(8, b"\0")
    sec = int(t)
    return struct.pack("<IIII", sec, int((t - sec) * 1e6), len(rec), len(rec)) + rec


def candump_line(t, cid, ext, rtr, dlc, data):
    """A frame as candump -L writes it: 8 hex digits for a 29-bit ID, 3 for an 11-bit one, and a
    remote frame as #R, followed by its DLC when that isn't 0."""
    idtxt = f"{cid:08X}" if ext else f"{cid:03X}"
    body = ("R" + (str(dlc) if dlc else "")) if rtr else data.hex().upper()
    return f"({t:.6f}) can0 {idtxt}#{body}\n"


def socketcan_record(t, rec):
    """One LINKTYPE_CAN_SOCKETCAN record: a big-endian ID word with flags, the length, 3
    bytes of padding, then the data. Error frames are dropped (None)."""
    if len(rec) < 8:
        return None
    word, dlc = struct.unpack(">IB", rec[:5])
    if word & CAN_ERR_FLAG:
        return None
    ext = bool(word & CAN_EFF_FLAG)
    cid = word & (0x1FFFFFFF if ext else 0x7FF)
    return Frame(t, cid, ext, bool(word & CAN_RTR_FLAG), rec[8:8 + min(dlc, 8)])


def read_pcap(b):
    magic = b[:4]
    if magic in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1"):
        end, nano = "<", magic == b"\x4d\x3c\xb2\xa1"
    elif magic in (b"\xa1\xb2\xc3\xd4", b"\xa1\xb2\x3c\x4d"):
        end, nano = ">", magic == b"\xa1\xb2\x3c\x4d"
    else:
        raise ValueError("not a pcap file")
    linktype = struct.unpack(end + "I", b[20:24])[0] & 0x0FFFFFFF
    if linktype != LINKTYPE_CAN_SOCKETCAN:
        raise ValueError(f"pcap link type {linktype}, expected {LINKTYPE_CAN_SOCKETCAN} (SocketCAN)")
    frames, off, div = [], 24, 1e9 if nano else 1e6
    while off + 16 <= len(b):
        sec, frac, incl, _ = struct.unpack(end + "IIII", b[off:off + 16])
        off += 16
        f = socketcan_record(sec + frac / div, b[off:off + incl])
        off += incl
        if f:
            frames.append(f)
    return frames


def read_pcapng(b):
    frames, interfaces, end, off = [], [], "<", 0
    while off + 12 <= len(b):
        btype = struct.unpack(end + "I", b[off:off + 4])[0]
        if btype == 0x0A0D0D0A:                                   # section header: byte order
            end = "<" if b[off + 8:off + 12] == b"\x4d\x3c\x2b\x1a" else ">"
            interfaces = []
        blen = struct.unpack(end + "I", b[off + 4:off + 8])[0]
        if blen < 12 or off + blen > len(b):
            raise ValueError("damaged pcapng block")
        body = b[off + 8:off + blen - 4]
        if btype == 1:                                            # interface description
            linktype = struct.unpack(end + "H", body[:2])[0]
            res, o = 1e-6, 8
            while o + 4 <= len(body):
                code, olen = struct.unpack(end + "HH", body[o:o + 4])
                if code == 0:
                    break
                if code == 9 and olen >= 1:                       # if_tsresol
                    v = body[o + 4]
                    res = 2.0 ** -(v & 0x7F) if v & 0x80 else 10.0 ** -v
                o += 4 + olen + (-olen % 4)
            interfaces.append((linktype, res))
        elif btype == 6:                                          # enhanced packet
            iface, hi, lo, cap = struct.unpack(end + "IIII", body[:16])
            if iface < len(interfaces) and interfaces[iface][0] == LINKTYPE_CAN_SOCKETCAN:
                f = socketcan_record(((hi << 32) | lo) * interfaces[iface][1], body[20:20 + cap])
                if f:
                    frames.append(f)
        off += blen
    return frames


def read_candump(text):
    frames = []
    for line in text.splitlines():
        p = line.split()
        if len(p) < 3 or not p[0].startswith("(") or "#" not in p[2]:
            continue
        cid, _, data = p[2].partition("#")
        if data.startswith("#"):                                  # CAN FD: not classical CAN
            continue
        rtr = data.startswith("R")
        frames.append(Frame(float(p[0].strip("()")), int(cid, 16), len(cid) > 3, rtr,
                            b"" if rtr else bytes.fromhex(data)))
    return frames


def read_csv(text):
    frames = []
    for r in csv.DictReader(io.StringIO(text)):
        data = bytes(int(r[f"b{i}"], 16) for i in range(8) if (r.get(f"b{i}") or "").strip())
        frames.append(Frame(float(r["timestamp"]), int(r["id"], 16), r.get("format", "") == "29-bit", False, data))
    return frames


def load_frames(path):
    with open(path, "rb") as fh:
        b = fh.read()
    if b[:4] == b"\x0a\x0d\x0d\x0a":
        frames = read_pcapng(b)
    elif b[:4] in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1", b"\xa1\xb2\xc3\xd4", b"\xa1\xb2\x3c\x4d"):
        frames = read_pcap(b)
    else:
        text = b.decode("utf-8", "replace")
        frames = read_csv(text) if text.lstrip().startswith("timestamp,") else read_candump(text)
    if not frames:
        raise ValueError(f"no CAN frames found in {path}")
    frames.sort(key=lambda f: f.t)
    return frames
