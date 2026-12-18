"""What the program knows about the MBE ECUs' CAN traffic, from caterham-can-node's
docs/ecu-data.md and docs/can-safety.md: the IDs, the broadcast's rows for the 420R (measured)
and the 620R (configured, inferred until a capture of the car exists), and Easimap's read
requests and replies over ISO-TP.

The ECU's ID string, in the reply to Easimap's identify request, is private: it's never kept
or shown (NODE-13).
"""
from __future__ import annotations

BROADCAST_ID = 0x0CBB0001      # the 420R's broadcast, 29-bit (measured)
BROADCAST_620R_ID = 0x32E      # the 620R's, as its calibration configures it; 11- or 29-bit unsettled
REQUEST_ID = 0x0CBE1101        # read requests, Easimap's and the node's, 29-bit
REPLY_ID = 0x0CBE0111          # the ECU's replies, 29-bit
READ_REQUEST = bytes([1, 0, 0, 0, 0])   # a read request's payload: these, the page, then the addresses
IDENTIFY = bytes([4, 0, 0x0D])          # Easimap's identify request; a request payload starting 04 is one
IDENTITY_REPLY = 0xE4                   # its reply's first byte: the reply holds the ECU's ID string
ROWS = (1, 2, 3, 4)                     # the rows the 420R sends; 0xFF marks an unused row


def is_ecu_traffic(cid, ext):
    """The ECU's own frames, which the car guard looks for: the 420R's broadcast, the replies to
    read requests, or the 620R's broadcast ID in either format."""
    return (ext and cid in (BROADCAST_ID, REPLY_ID)) or cid == BROADCAST_620R_ID


def _byte(x):
    return max(0, min(255, int(round(x))))


class Value:
    """One value in a broadcast row: decode(data) from the frame's 8 bytes, encode(value, data)
    into them (the nearest the slot can carry)."""

    def __init__(self, name, units, row, slots, decode, encode, evidence):
        self.name, self.units, self.row, self.slots = name, units, row, slots
        self._decode, self._encode, self.evidence = decode, encode, evidence

    def decode(self, data):
        return self._decode(data)

    def encode(self, value, data):
        self._encode(value, data)

    def __repr__(self):
        return f"Value({self.name!r}, row {self.row}, bytes {self.slots})"


def _high(name, units, row, slot, scale, offset=0.0, evidence=""):
    """A high-byte slot: value = offset + scale·b."""
    def dec(d):
        return offset + scale * d[slot]

    def enc(v, d):
        d[slot] = _byte((v - offset) / scale)
    return Value(name, units, row, (slot,), dec, enc, evidence)


def _word(name, units, row, slot, scale=1.0, evidence=""):
    """A whole two-byte slot, low byte first: value = scale·(b + 256·b+1)."""
    def dec(d):
        return scale * (d[slot] | d[slot + 1] << 8)

    def enc(v, d):
        raw = max(0, min(0xFFFF, int(round(v / scale))))
        d[slot], d[slot + 1] = raw & 0xFF, raw >> 8
    return Value(name, units, row, (slot, slot + 1), dec, enc, evidence)


MEASURED, REFERENCE, CONFIGURED = "measured", "reference car", "configured"
TEMP = 0.3125                  # the node reports a temperature's step at its middle: half of 0.625


def _row1(evidence):
    return [
        _high("Coolant temperature", "°C", 1, 1, 0.625, -30 + TEMP, evidence),
        _word("Engine speed", "rpm", 1, 2, evidence=evidence),
        _high("Throttle sensor", "V", 1, 4, 0.01953, evidence=evidence),
        _high("Throttle site", "", 1, 5, 16 / 255, evidence=evidence),
        _high("Supply voltage", "V", 1, 6, 0.0781, evidence=evidence),
        _high("Air temperature", "°C", 1, 7, 0.625, -30 + TEMP, evidence),
    ]


class Profile:
    """A car's broadcast: its ID and format, the rows it sends, and the values in them."""

    def __init__(self, name, cid, ext, rows, values, inferred, unused_rows=False):
        self.name, self.id, self.ext, self.rows, self.values = name, cid, ext, rows, values
        self.inferred, self.unused_rows = inferred, unused_rows
        self.by_name = {v.name: v for v in values}

    def is_broadcast(self, cid, ext):
        return cid == self.id and (ext == self.ext or self.id == BROADCAST_620R_ID)

    def decode(self, data):
        """[(Value, number)] for one broadcast frame's 8 bytes; [] for a row it doesn't carry."""
        if len(data) < 8 or data[0] not in self.rows:
            return []
        return [(v, v.decode(data)) for v in self.values if v.row == data[0]]

    def row(self, number, values):
        """The 8 bytes of row number, with values (name: number) encoded and the other slots 0."""
        d = bytearray(8)
        d[0] = number
        for v in self.values:
            if v.row == number and v.name in values:
                v.encode(values[v.name], d)
        return bytes(d)


PROFILE_420R = Profile("420R", BROADCAST_ID, True, ROWS, _row1(MEASURED) + [
    _high("Ignition advance", "°", 2, 1, -0.469, 80.0, REFERENCE),
    _high("Injection time", "ms", 3, 3, 0.410, evidence=REFERENCE),
], inferred=False)

PROFILE_620R = Profile("620R", BROADCAST_620R_ID, True, ROWS, _row1(CONFIGURED) + [
    _high("Ignition advance", "°", 2, 1, -0.469, 80.0, CONFIGURED),
    _high("Oil pressure", "bar", 2, 3, 0.256, evidence=CONFIGURED),
    _high("Oil temperature", "°C", 2, 4, 1.25, -30.0, CONFIGURED),
    _high("MAP site", "", 2, 5, 16 / 255, evidence=CONFIGURED),
    _high("Barometric pressure", "bar", 3, 1, 0.0256, -1.0, CONFIGURED),
    _high("Injection time, upper A", "ms", 3, 2, 0.410, evidence=CONFIGURED),
    _high("Injection time", "ms", 3, 3, 0.410, evidence=CONFIGURED),
    _high("Injection time, upper B", "ms", 3, 4, 0.410, evidence=CONFIGURED),
    _high("Injection time, bank B", "ms", 3, 5, 0.410, evidence=CONFIGURED),
    _word("Wheel speed", "mph", 3, 6, 326 / 65535, CONFIGURED),
    _high("Supply voltage, row 4", "V", 4, 1, 0.0781, evidence=CONFIGURED),
    _high("Gear sensor", "V", 4, 2, 5 / 255, evidence=CONFIGURED),
    _high("Gear code", "", 4, 3, 1.0, evidence=CONFIGURED),
], inferred=True, unused_rows=True)

PROFILES = {p.name: p for p in (PROFILE_420R, PROFILE_620R)}


def profile_for(cid, ext):
    """The car whose broadcast this ID is, or None."""
    for p in PROFILES.values():
        if p.is_broadcast(cid, ext):
            return p
    return None


class IsoTp:
    """Reassembles ISO-TP payloads on one ID: normal addressing, no flow control, as the ECU and
    Easimap use it. feed() returns a payload once complete, else None."""

    def __init__(self):
        self.buf, self.need, self.seq = None, 0, 0

    def feed(self, data):
        if not data:
            return None
        kind, low = data[0] >> 4, data[0] & 0x0F
        if kind == 0:                                     # single frame
            self.buf = None
            return bytes(data[1:1 + low]) if 0 < low <= len(data) - 1 else None
        if kind == 1 and len(data) >= 2:                  # first frame
            self.need, self.seq = low << 8 | data[1], 1
            self.buf = bytearray(data[2:])
            return self._done()
        if kind == 2 and self.buf is not None and low == self.seq & 0x0F:
            self.buf += data[1:]
            self.seq += 1
            return self._done()
        self.buf = None                                   # out of sequence, or flow control
        return None

    def _done(self):
        if self.buf is not None and len(self.buf) >= self.need:
            out, self.buf = bytes(self.buf[:self.need]), None
            return out
        return None


def read_request(payload):
    """(page, [addresses]) if payload is a read request, else None."""
    if len(payload) >= 7 and payload[:5] == READ_REQUEST:
        return payload[5], list(payload[6:])
    return None


class Polls:
    """Read requests and their replies, paired in order. The reply to an identify request is
    counted but its bytes are never kept: they hold the ECU's ID string."""
    KEEP = 50

    def __init__(self):
        self.requests, self.replies, self.unanswered = IsoTp(), IsoTp(), 0
        self.count_requests = self.count_replies = self.count_identify = 0
        self.pending = None               # (t, page or "identify", addresses)
        self.recent = []                  # dicts: t, page, addresses, reply, delay_ms

    def frame(self, t, cid, ext, data):
        if not ext:
            return
        if cid == REQUEST_ID:
            p = self.requests.feed(data)
            if p is None:
                return
            if self.pending is not None:
                self.unanswered += 1
                self._keep(self.pending, None, None)
            if p[:1] == IDENTIFY[:1]:
                self.count_identify += 1
                self.pending = (t, "identify", [])
            else:
                req = read_request(p)
                self.count_requests += 1
                self.pending = (t, req[0] if req else None, req[1] if req else list(p))
        elif cid == REPLY_ID:
            p = self.replies.feed(data)
            if p is None:
                return
            self.count_replies += 1
            if self.pending is None:
                return
            req, self.pending = self.pending, None
            if req[1] == "identify" or p[:1] == bytes([IDENTITY_REPLY]):
                self._keep(req, "masked", t)
            else:
                self._keep(req, p[1:] if p[:1] == b"\x81" else p, t)

    def _keep(self, req, reply, t_reply):
        t, page, addresses = req
        self.recent.append({"t": t, "page": page, "addresses": addresses, "reply": reply,
                            "delay_ms": None if t_reply is None else (t_reply - t) * 1000})
        del self.recent[:-self.KEEP]


class Masker:
    """Which frames on the reply ID belong to an identify reply, so their bytes (the ECU's ID
    string) are never shown. Follows ISO-TP framing: a single or first frame whose payload starts
    E4, or answers an identify request, masks its whole message."""

    def __init__(self):
        self.left = 0                     # bytes of the masked message still to come
        self.identify_asked = False

    def request(self, data):
        """A frame on the request ID: an identify request (payload starting 04) masks the next reply."""
        if data and (data[0] >> 4 == 0 and len(data) > 1 and data[1] == IDENTIFY[0]
                     or data[0] >> 4 == 1 and len(data) > 2 and data[2] == IDENTIFY[0]):
            self.identify_asked = True

    def reply(self, data):
        """A frame on the reply ID: True if its bytes must be masked."""
        if not data:
            return False
        kind = data[0] >> 4
        if kind == 2 and self.left > 0:
            self.left -= 7
            return True
        if kind == 0:
            mask = self.identify_asked or (len(data) > 1 and data[1] == IDENTITY_REPLY)
            self.identify_asked, self.left = False, 0
            return mask
        if kind == 1 and len(data) >= 2:
            mask = self.identify_asked or (len(data) > 2 and data[2] == IDENTITY_REPLY)
            self.identify_asked = False
            self.left = ((data[0] & 0x0F) << 8 | data[1]) - 6 if mask else 0
            return mask
        self.left = 0
        return False


class RequestRule:
    """No ECU writes (ADR 0003): on REQUEST_ID, only Easimap's read-request form may be sent, as a
    single frame (01 00 00 00 00 <page> <address>) or a first frame starting it, followed by the
    continuations that belong to it, in sequence. allows(cid, ext, data) says whether one frame
    may go, in order; there is no override."""

    def __init__(self):
        self.left, self.seq = 0, 0

    def allows(self, cid, ext, data):
        if not (ext and cid == REQUEST_ID):
            return True
        data = bytes(data)
        kind = data[0] >> 4 if data else None
        if kind == 2 and self.left > 0 and data[0] & 0x0F == self.seq & 0x0F:
            self.left -= 7
            self.seq += 1
            return True
        self.left = 0
        if kind == 0:
            n = data[0] & 0x0F
            return n == 7 and len(data) >= 8 and data[1:6] == READ_REQUEST
        if kind == 1 and len(data) == 8:
            total = (data[0] & 0x0F) << 8 | data[1]
            if total >= 7 and data[2:7] == READ_REQUEST:
                self.left, self.seq = total - 6, 1
                return True
        return False


def only_read_requests(frames):
    """(the frames that may be sent, how many were left out): every frame on REQUEST_ID that isn't
    part of a read request is left out (RequestRule)."""
    rule, kept, out = RequestRule(), [], 0
    for f in frames:
        if rule.allows(f.id, f.ext, f.data):
            kept.append(f)
        else:
            out += 1
    return kept, out
