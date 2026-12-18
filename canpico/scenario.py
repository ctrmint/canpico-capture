"""Test scenarios in text files (CAP-19, #28): steps that listen, acknowledge, send made-up frames,
simulate the ECU, with faults (CAP-18, #32), or flood the bus (CAP-17, #30), with checks on what each step
counts, and a Markdown and a JSON report of every run.

A scenario (docs/scenarios.md):

    Title: Made-up frames acknowledged
    About: 1,000 frames on a bench ID, 100 a second: all sent, none skipped.
    Needs: a CAN node acknowledging (LISTEN ACK)
    Mode: LISTEN ACK

    listen 3 s
      expect heard = 0
    send for 10 s
      frame 18FF0001 21 00 00 00 00 00 00 00 every 10 ms
      expect sent = all
      expect skipped = 0

Mode, the device's, adds its transmit boundary (CAP-20, #34; canpico/boundary.py) to every step
that listens or transmits: frames heard from it outside what that mode allows fail the run, and
are marked in the report.

Made-up data only: no step reads a recording. Each step uses the core's own recorder, replayer,
simulator or flood, with their guards on the board, and before each step that transmits the runner
listens for 2 s and stops the run if any of the ECU's traffic is heard. The board is left offline
after every step.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field, replace

from . import boundary, create, ecu, faults, flood, recorder, replayer, simulator
from .board import BoardError
from .monitor import Monitor, parse_status
from .safety import ECU_SEEN, LISTEN
from .stopping import Stop

SUFFIX = ".scenario"
FORMAT = 1                 # the JSON report's format
MAX_SECONDS = 3600.0       # a step longer than an hour is a mistake
NO_ACK = LISTEN            # seconds with nothing acknowledged before a transmitting step stops
HEADER = ("title", "about", "needs", "mode")
COUNTS = {                 # what each kind of step counts, for its checks, in report order
    "listen": ("heard", "ids", "errors", "missed", "ecu", "requests", "others", "tec", "rec"),
    "acknowledge": ("heard", "ids", "errors", "missed", "ecu", "requests", "others", "tec", "rec"),
    "send": ("planned", "handed", "sent", "skipped", "late", "refused", "requests", "others", "tec", "rec"),
    "simulate": ("sent", "skipped", "answered", "unanswered", "dropped", "gap", "held", "faults", "requests", "others",
                 "tec", "rec"),
    "flood": ("made", "sent", "skipped", "rate", "requests", "others", "tec", "rec"),
    "wait": (),
}
TRANSMITTING = ("send", "simulate", "flood")
OPS = {"=": lambda a, b: a == b, "!=": lambda a, b: a != b, "<": lambda a, b: a < b,
       "<=": lambda a, b: a <= b, ">": lambda a, b: a > b, ">=": lambda a, b: a >= b}
WORDS = {"heard": "frames heard", "ids": "IDs heard", "errors": "error events", "missed": "frames missed",
         "ecu": "the ECU's frames", "tec": "TEC", "rec": "REC", "planned": "frames planned",
         "handed": "handed over", "sent": "sent", "skipped": "skipped", "late": "late",
         "refused": "refused", "answered": "answered", "unanswered": "unanswered", "dropped": "dropped",
         "gap": "longest gap in a request, µs", "made": "frames made", "rate": "frames a second reached",
         "held": "held back by faults", "faults": "faults made", "requests": "frames of read requests heard",
         "others": "other frames heard"}


class Invalid(ValueError):
    """A scenario that can't be read: the message names the line."""


@dataclass
class Check:
    name: str                  # one of the step's COUNTS
    op: str                    # one of OPS
    value: int | str           # a number, or "all" (a send step's planned frames)
    cid: tuple | None = None   # (id, extended): heard on this ID only
    line: int = 0
    boundary: bool = False     # added by the Mode line: the device's transmit boundary (#34)

    def text(self):
        who = f" {id_text(self.cid)}" if self.cid else ""
        return f"{self.name}{who} {self.op} {self.value}"

    def wanted(self, counts):
        return counts.get("planned") if self.value == "all" else self.value

    def got(self, counts):
        if self.cid is not None:
            return counts.get("by_id", {}).get(id_text(self.cid), 0)
        return counts.get(self.name)


@dataclass
class Step:
    kind: str                  # one of COUNTS
    seconds: float
    line: int = 0
    frames: list = field(default_factory=list)    # send: create.Periodic
    car: str | None = None                        # simulate: a key of ecu.PROFILES
    held: bool = False
    delay_ms: int = 0
    unanswered: int = 0
    broadcast: object = None                      # simulate: None (the car's ID), "off", or (id, extended)
    plan: flood.Plan | None = None                # flood: what to send; its rate is 0 for max or a load
    pace: str | None = None                       # flood: rate, max, load or burst
    load: float | None = None                     # flood: percent of the bus, made a rate at the run's bitrate
    ids_line: int = 0                             # flood: its ids line
    faults: list = field(default_factory=list)    # simulate: faults.Fault (CAP-18, #32)
    fault_lines: list = field(default_factory=list)
    checks: list = field(default_factory=list)

    @property
    def transmits(self):
        return self.kind in TRANSMITTING

    def describe(self):
        s = seconds_text(self.seconds)
        if self.kind == "send":
            each = " and ".join(f"{id_text((f.cid, f.ext))} every {seconds_text(f.period)}" for f in self.frames)
            return f"Send {each} for {s}"
        if self.kind == "simulate":
            extra = [k for k in ("held values" if self.held else None,
                                 f"answers after {self.delay_ms} ms" if self.delay_ms else None,
                                 f"{self.unanswered}% unanswered" if self.unanswered else None,
                                 "no broadcast" if self.broadcast == "off" else
                                 f"broadcast on {id_text(self.broadcast)}" if self.broadcast else None) if k]
            text = f"Simulate the {self.car} for {s}" + (", " + ", ".join(extra) if extra else "")
            return text + ("; " + "; ".join(f.describe() for f in self.faults) if self.faults else "")
        if self.kind == "flood":
            p = self.plan
            if p is None:
                return f"Flood for {s}"
            pace = f"{self.load:g}% of the bus" if self.load else p.pace_text()
            return f"Flood {p.ids_text()} for {s}, {p.data_text()}, {pace}"
        return {"listen": "Listen", "acknowledge": "Acknowledge", "wait": "Wait"}[self.kind] + f" for {s}"


@dataclass
class Scenario:
    title: str
    about: str
    needs: str
    steps: list
    text: str
    name: str = ""             # the file's name, without its folder
    mode: str | None = None    # the device's: one of boundary.MODES (#34)

    @property
    def transmits(self):
        return any(s.transmits for s in self.steps)

    @property
    def digest(self):
        return hashlib.sha256(self.text.encode()).hexdigest()

    @property
    def seconds(self):
        """The steps' time, and 2 s of listening before each that transmits."""
        return sum(s.seconds + (LISTEN if s.transmits else 0) for s in self.steps)


def id_text(cid):
    n, ext = cid
    return f"{n:08X}" if ext else f"{n:03X}"


def seconds_text(s):
    return f"{s:g} s" if s >= 1 or s == 0 else f"{s * 1000:g} ms"


def parse_duration(words, line):
    """A duration from the start of words: '5 s', '5s', '500 ms', '500ms'. Returns (seconds, rest)."""
    if not words:
        raise Invalid(f"Line {line}: a time is missing")
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(s|ms)?", words[0])
    if not m:
        raise Invalid(f"Line {line}: not a time: {words[0]}")
    unit, rest = m.group(2), words[1:]
    if unit is None:
        if not rest or rest[0] not in ("s", "ms"):
            raise Invalid(f"Line {line}: a time needs s or ms: {words[0]}")
        unit, rest = rest[0], rest[1:]
    v = float(m.group(1)) / (1000 if unit == "ms" else 1)
    return v, rest


def step_seconds(words, line):
    s, rest = parse_duration(words, line)
    if not 0 < s <= MAX_SECONDS:
        raise Invalid(f"Line {line}: a step lasts more than 0 s and at most {MAX_SECONDS:g} s")
    return s, rest


def no_more(rest, line):
    if rest:
        raise Invalid(f"Line {line}: not understood: {' '.join(rest)}")


def parse_id(text, line):
    try:
        return create.parse_id(text)
    except create.Invalid as e:
        raise Invalid(f"Line {line}: {e}") from None


def parse_check(words, step, line):
    if step.kind == "wait":
        raise Invalid(f"Line {line}: a wait has nothing to check")
    if not words:
        raise Invalid(f"Line {line}: expect what?")
    name, rest, cid = words[0], words[1:], None
    if name not in COUNTS[step.kind]:
        raise Invalid(f"Line {line}: a {step.kind} step counts {', '.join(COUNTS[step.kind])}, not {name}")
    if name == "heard" and rest and re.fullmatch(r"(0[xX])?[0-9a-fA-F]+", rest[0]):
        cid, rest = parse_id(rest[0], line), rest[1:]
    if len(rest) != 2 or rest[0] not in OPS:
        raise Invalid(f"Line {line}: expect <count> <{' '.join(OPS)}> <number>")
    op, v = rest
    if v == "all":
        if step.kind != "send":
            raise Invalid(f"Line {line}: 'all' is a send step's planned frames")
        value = "all"
    elif re.fullmatch(r"\d+", v):
        value = int(v)
    else:
        raise Invalid(f"Line {line}: not a whole number: {v}")
    return Check(name, op, value, cid, line)


def parse_frame(words, line):
    """frame <ID> <bytes…> every <time>"""
    if "every" not in words:
        raise Invalid(f"Line {line}: frame <ID> <bytes> every <time>")
    i = words.index("every")
    if i < 1:
        raise Invalid(f"Line {line}: frame <ID> <bytes> every <time>")
    cid, ext = parse_id(words[0], line)
    try:
        data = create.parse_data(" ".join(words[1:i]))
    except create.Invalid as e:
        raise Invalid(f"Line {line}: {e}") from None
    period, rest = parse_duration(words[i + 1:], line)
    no_more(rest, line)
    item = create.Periodic(cid, ext, [data], period)
    try:
        item.check()
    except create.Invalid as e:
        raise Invalid(f"Line {line}: {e}") from None
    if period == 0:
        raise Invalid(f"Line {line}: a period of 1 ms at least")
    return item


FLOOD_USE = ("flood for <time> at <n> fps|max|<n> %, then an ids line, and a data or burst line if wanted; "
             "or flood for <time> with a burst line")


def parse_flood(words, line):
    """flood for <time> [at <n> fps | at max | at <n> %]"""
    if words[:1] != ["for"]:
        raise Invalid(f"Line {line}: {FLOOD_USE}")
    s, rest = step_seconds(words[1:], line)
    st = Step("flood", s, line, plan=flood.Plan(0))
    if not rest:
        return st                                 # a burst line must follow
    if rest[0] != "at" or len(rest) < 2:
        raise Invalid(f"Line {line}: {FLOOD_USE}")
    pace = " ".join(rest[1:]).replace(" ", "")
    m = re.fullmatch(r"(\d+)fps|max|(\d+(?:\.\d+)?)%", pace)
    if not m:
        raise Invalid(f"Line {line}: {FLOOD_USE}")
    if m.group(1):
        st.pace, st.plan.rate = "rate", int(m.group(1))
        if not 1 <= st.plan.rate <= flood.MAX_RATE:
            raise Invalid(f"Line {line}: a rate of 1 to {flood.MAX_RATE} fps")
    elif m.group(2):
        st.pace, st.load = "load", float(m.group(2))
        if not 0 < st.load <= 100:
            raise Invalid(f"Line {line}: a load of more than 0 and at most 100 %")
    else:
        st.pace = "max"
    return st


def parse_flood_line(words, st, line):
    """Under a flood step: ids <ID>[-<ID>] [random]; data [<bytes>] [counter|random] [length <n>];
    burst <n> every <time>."""
    p, key, rest = st.plan, words[0], words[1:]
    if key == "ids":
        if not rest or len(rest) > 2 or (len(rest) == 2 and rest[1] != "random"):
            raise Invalid(f"Line {line}: ids <ID>, ids <ID>-<ID>, or ids <ID>-<ID> random")
        lo, sep, hi = rest[0].partition("-")
        p.lo, p.ext = parse_id(lo, line)
        if sep:
            hi_id, hi_ext = parse_id(hi, line)
            if hi_ext != p.ext:
                raise Invalid(f"Line {line}: both ends 11-bit (up to 3 hex digits) or both 29-bit")
            p.hi, p.pick = hi_id, "random" if len(rest) == 2 else "range"
        elif len(rest) == 2:
            raise Invalid(f"Line {line}: random IDs need a range: ids <ID>-<ID> random")
        st.ids_line = line
    elif key == "data":
        lead = []
        while rest and rest[0] not in ("counter", "random", "length"):
            lead.append(rest.pop(0))
        try:
            p.lead = create.parse_data(" ".join(lead))
        except create.Invalid as e:
            raise Invalid(f"Line {line}: {e}") from None
        if rest and rest[0] in ("counter", "random"):
            p.fill = rest.pop(0)
        if rest[:1] == ["length"]:
            if len(rest) < 2 or not re.fullmatch(r"[0-8]", rest[1]):
                raise Invalid(f"Line {line}: length <0 to 8>")
            p.dlc = int(rest[1])
            rest = rest[2:]
        no_more(rest, line)
    elif key == "burst":
        if len(rest) < 3 or not re.fullmatch(r"\d+", rest[0]) or rest[1] != "every":
            raise Invalid(f"Line {line}: burst <n> every <time>")
        every, more = parse_duration(rest[2:], line)
        no_more(more, line)
        if st.pace is not None:
            raise Invalid(f"Line {line}: a burst line, or a pace after at: not both")
        st.pace, p.burst, p.every = "burst", int(rest[0]), round(every * 1000)
    else:
        raise Invalid(f"Line {line}: under a flood step: ids, data, burst or expect")


def parse_fault(words, st, line):
    """A fault line under a simulate step: fault <kind> [<value>] [at <time>] for <time>."""
    profile = ecu.PROFILES[st.car]
    broadcast = None if st.broadcast == "off" else st.broadcast or (profile.id, profile.ext)
    try:
        f = faults.parse(" ".join(words), bitrate=0, broadcast=broadcast)   # the bitrate is checked when it runs
    except faults.Invalid as e:
        raise Invalid(f"Line {line}: {e}") from None
    if f.at + f.seconds > st.seconds:
        raise Invalid(f"Line {line}: {f.describe()} ends after the step ({seconds_text(st.seconds)})")
    return f


def parse_step(words, line):
    kind = words[0]
    if kind in ("listen", "acknowledge", "wait"):
        s, rest = step_seconds(words[1:], line)
        no_more(rest, line)
        return Step(kind, s, line)
    if kind == "send":
        if words[1:2] != ["for"]:
            raise Invalid(f"Line {line}: send for <time>, then a frame line or more")
        s, rest = step_seconds(words[2:], line)
        no_more(rest, line)
        return Step(kind, s, line)
    if kind == "simulate":
        if len(words) < 3 or words[2] != "for":
            raise Invalid(f"Line {line}: simulate <car> for <time> [held] [delay <time>] [unanswered <n> %] "
                          "[broadcast <ID>|off]")
        car = words[1].upper()
        if car not in ecu.PROFILES:
            raise Invalid(f"Line {line}: no car {words[1]}: {', '.join(ecu.PROFILES)}")
        s, rest = step_seconds(words[3:], line)
        st = Step(kind, s, line, car=car)
        while rest:
            w = rest.pop(0)
            if w == "held":
                st.held = True
            elif w == "delay":
                d, rest = parse_duration(rest, line)
                if not 0 <= d <= 1:
                    raise Invalid(f"Line {line}: a delay of 0 to 1000 ms")
                st.delay_ms = round(d * 1000)
            elif w == "unanswered":
                m = re.fullmatch(r"(\d+)%?", rest[0]) if rest else None
                if not m or not 0 <= int(m.group(1)) <= 100:
                    raise Invalid(f"Line {line}: unanswered <0 to 100> %")
                st.unanswered = int(m.group(1))
                rest = rest[1:]
                if rest[:1] == ["%"]:
                    rest = rest[1:]
            elif w == "broadcast":
                if not rest:
                    raise Invalid(f"Line {line}: broadcast <ID> or broadcast off")
                st.broadcast = "off" if rest[0] == "off" else parse_id(rest[0], line)
                rest = rest[1:]
            else:
                raise Invalid(f"Line {line}: not understood: {w}")
        return st
    if kind == "flood":
        return parse_flood(words[1:], line)
    raise Invalid(f"Line {line}: no step {kind}: {', '.join(COUNTS)}")


def parse(text, name=""):
    """A Scenario from a scenario file's text. Raises Invalid, naming the line, for anything it
    can't read."""
    head, steps, mode_line = {}, [], 0
    for n, raw in enumerate(text.splitlines(), 1):
        body = raw.split("#", 1)[0].rstrip()
        if not body.strip():
            continue
        indented = body[0] in " \t"
        words = body.split()
        m = re.fullmatch(r"\s*([A-Za-z]+):\s*(.*)", body)
        if m and not steps and not indented:
            key = m.group(1).lower()
            if key not in HEADER:
                raise Invalid(f"Line {n}: no heading {m.group(1)}: Title, About, Needs, Mode")
            if key in head:
                raise Invalid(f"Line {n}: {m.group(1)} twice")
            head[key] = m.group(2).strip()
            if key == "mode":
                try:
                    head[key] = boundary.mode(head[key])
                except boundary.Invalid as e:
                    raise Invalid(f"Line {n}: the Mode is the device's: {e}") from None
                mode_line = n
            continue
        if indented:
            if not steps:
                raise Invalid(f"Line {n}: an indented line belongs under a step")
            st = steps[-1]
            if words[0] == "expect":
                st.checks.append(parse_check(words[1:], st, n))
            elif words[0] == "frame":
                if st.kind != "send":
                    raise Invalid(f"Line {n}: frame lines belong under a send step")
                st.frames.append(parse_frame(words[1:], n))
            elif st.kind == "flood":
                parse_flood_line(words, st, n)
            elif words[0] == "fault":
                if st.kind != "simulate":
                    raise Invalid(f"Line {n}: fault lines belong under a simulate step")
                st.faults.append(parse_fault(words[1:], st, n))
                st.fault_lines.append(n)
            else:
                raise Invalid(f"Line {n}: under a step: expect, frame under send, ids, data and burst under "
                              "flood, or fault under simulate")
            continue
        steps.append(parse_step(words, n))
    if not head.get("title"):
        raise Invalid("No Title: line")
    if not steps:
        raise Invalid("No steps")
    mode = head.get("mode")
    for st in steps if mode else ():
        if mode == "LISTEN" and st.transmits:
            raise Invalid(f"Line {st.line}: a device in LISTEN acknowledges nothing: nothing can be sent to it")
        if st.kind != "wait":
            st.checks += [Check(name, op, v, line=mode_line, boundary=True) for name, op, v in boundary.checks(mode)]
    for st in steps:
        if st.kind == "send" and not st.frames:
            raise Invalid(f"Line {st.line}: a send step needs a frame line")
        if st.kind == "send":
            try:
                n = len(create.build(st.frames, st.seconds))
            except create.Invalid as e:
                raise Invalid(f"Line {st.line}: {e}") from None
            if n == 0:
                raise Invalid(f"Line {st.line}: nothing to send in {seconds_text(st.seconds)}")
        if st.faults:
            both = faults.overlapping(st.faults)
            if both:
                raise Invalid(f"Line {st.fault_lines[st.faults.index(both[1])]}: faults come one at a time: "
                              f"{both[1].describe()} starts during {both[0].describe()}")
        if st.kind == "flood":
            if not st.ids_line:
                raise Invalid(f"Line {st.line}: a flood step needs an ids line")
            if st.pace is None:
                raise Invalid(f"Line {st.line}: {FLOOD_USE}")
            try:
                st.plan.check()
            except flood.Invalid as e:
                raise Invalid(f"Line {st.line}: {e}") from None
    return Scenario(head["title"], head.get("about", ""), head.get("needs", ""), steps, text, name, mode)


def load(path):
    with open(path, encoding="utf-8") as f:
        return parse(f.read(), os.path.basename(path))


def starter_folder():
    """The starter set beside the code (scenarios/ in the clone)."""
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scenarios")


def listing(folder):
    """The scenario files in folder, sorted: (path, Scenario or the Invalid it raised)."""
    out = []
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        if name.endswith(SUFFIX):
            p = os.path.join(folder, name)
            try:
                out.append((p, load(p)))
            except (Invalid, OSError, UnicodeDecodeError) as e:
                out.append((p, e))
    return out


# Running.

@dataclass
class Outcome:
    """What one step did: its counts, each check against them, and why it stopped early, if it did."""
    counts: dict
    checks: list               # (Check, wanted, got, passed)
    elapsed: float
    why: str | None = None
    failed: bool = False       # a fault: the run stops
    guard: dict | None = None  # the 2 s of listening before it: heard, ecu
    stopped: bool = False      # cut short by a stop: neither passed nor failed
    outside: list = field(default_factory=list)   # boundary.Heard: frames outside the Mode's boundary, marked

    @property
    def passed(self):
        return not self.failed and not self.stopped and all(c[3] for c in self.checks)

    @property
    def state(self):
        return "stopped" if self.stopped else "passed" if self.passed else "failed"


@dataclass
class RunStarted:
    scenario: Scenario


@dataclass
class Guarding:
    """Listening for 2 s before step index, which transmits."""
    index: int


@dataclass
class StepStarted:
    index: int
    step: Step


@dataclass
class StepProgress:
    index: int
    elapsed: float
    counts: dict


@dataclass
class StepEnded:
    index: int
    step: Step
    outcome: Outcome


@dataclass
class RunEnded:
    report: Report


@dataclass
class Report:
    scenario: Scenario
    started: float
    ended: float
    bitrate: int
    firmware: str | None
    outcomes: list             # an Outcome for each step run, None for those not run
    result: str                # passed, failed or stopped
    why: str | None = None
    version: str = ""

    def to_dict(self):
        sc = self.scenario
        steps = []
        for i, (st, o) in enumerate(zip(sc.steps, self.outcomes), 1):
            d = {"n": i, "what": st.describe(), "line": st.line, "transmits": st.transmits, "ran": o is not None}
            if o is not None:
                d.update(elapsed=round(o.elapsed, 3), passed=o.passed, failed=o.failed, stopped=o.stopped, why=o.why,
                         guard=o.guard,
                         counts={k: v for k, v in o.counts.items()},
                         checks=[{"check": c.text(), "count": c.name, "id": id_text(c.cid) if c.cid else None,
                                  "op": c.op, "wanted": w, "got": g, "passed": p, "boundary": c.boundary}
                                 for c, w, g, p in o.checks],
                         outside=[h.to_dict() for h in o.outside])
            steps.append(d)
        return {"format": FORMAT, "result": self.result, "why": self.why,
                "scenario": {"title": sc.title, "about": sc.about, "needs": sc.needs, "mode": sc.mode, "file": sc.name,
                             "sha256": sc.digest},
                "started": utc(self.started), "ended": utc(self.ended), "seconds": round(self.ended - self.started, 3),
                "bitrate": self.bitrate, "firmware": self.firmware, "canpico_capture": self.version, "steps": steps}

    def to_markdown(self):
        sc = self.scenario
        word = {"passed": "passed", "failed": "failed", "stopped": "stopped"}[self.result]
        out = [f"# {sc.title}: {word}", ""]
        if self.why:
            out += [f"**{self.why}**", ""]
        out += [f"- **Scenario:** `{sc.name or 'unnamed'}`, sha256 `{sc.digest[:16]}`"]
        if sc.about:
            out += [f"- **About:** {sc.about}"]
        if sc.needs:
            out += [f"- **Needs:** {sc.needs}"]
        if sc.mode:
            out += [f"- **The device's mode:** {sc.mode}, so it may send {boundary.allowed(sc.mode)}"]
        out += [f"- **Run:** {utc(self.started)} to {utc(self.ended)} ({self.ended - self.started:.1f} s), "
                f"at {self.bitrate // 1000} kbit/s",
                f"- **CANPico:** {self.firmware or 'not known'}",
                f"- **canpico-capture:** {self.version or 'not known'}", ""]
        for i, (st, o) in enumerate(zip(sc.steps, self.outcomes), 1):
            state = "not run" if o is None else o.state
            out += [f"## {i}. {st.describe()}: {state}", ""]
            if o is None:
                continue
            if o.guard is not None:
                out += [f"Listened for {LISTEN:g} s first: {o.guard['heard']} frames heard, "
                        f"{o.guard['ecu']} of them the ECU's.", ""]
            if o.why:
                out += [f"**{o.why}**", ""]
            if o.checks:
                out += ["| Check | Wanted | Got | |", "|---|---|---|---|"]
                for c, w, g, p in o.checks:
                    name = WORDS[c.name] + (f" on {id_text(c.cid)}" if c.cid else "") + (
                        f" (in {sc.mode})" if c.boundary else "")
                    out.append(f"| {name} | {c.op} {w} | {'–' if g is None else g} | {'pass' if p else 'FAIL'} |")
                out.append("")
            if o.outside:
                out += [f"Outside {sc.mode}'s boundary, the first heard:", ""] + [f"- {h.text()}" for h in o.outside]
                out.append("")
            shown = [f"{WORDS[k]} {o.counts[k]}" for k in COUNTS[st.kind] if o.counts.get(k) is not None]
            if shown:
                out += ["Counts: " + ", ".join(shown) + f"; in {o.elapsed:.1f} s.", ""]
            by_id = o.counts.get("by_id")
            if by_id:
                out += ["Heard by ID: " + ", ".join(f"{k} {v}" for k, v in sorted(by_id.items())) + ".", ""]
        return "\n".join(out)


def version():
    """canpico-capture's version, and the clone's commit when it runs from one: for the reports and
    the app's About. From the clone's pyproject.toml when there is one (an editable install's
    metadata keeps the version it was installed at), else the installed package's."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        with open(os.path.join(here, "pyproject.toml"), encoding="utf-8") as f:
            m = re.search(r'(?m)^version = "([^"]+)"', f.read())
        v = m.group(1) if m else None
    except OSError:
        v = None
    if v is None:
        try:
            from importlib import metadata
            v = metadata.version("canpico-capture")
        except Exception:
            v = "unknown"
    try:
        r = subprocess.run(["git", "-C", here, "describe", "--always", "--dirty"], capture_output=True, text=True,
                           timeout=5)
        if r.returncode == 0 and r.stdout.strip():
            v += f" ({r.stdout.strip()})"
    except (OSError, subprocess.SubprocessError):
        pass
    return v


def utc(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def slug(text):
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:60] or "scenario"


def write_report(report, folder):
    """Write report as Markdown and JSON in folder (made if needed). Returns their paths."""
    os.makedirs(folder, exist_ok=True)
    base = os.path.join(folder, f"{slug(report.scenario.title)}-{time.strftime('%Y%m%d-%H%M%S', time.gmtime(report.started))}")
    md, js = base + ".md", base + ".json"
    with open(md, "w", encoding="utf-8") as f:
        f.write(report.to_markdown())
    with open(js, "w", encoding="utf-8") as f:
        json.dump(report.to_dict(), f, indent=2, ensure_ascii=False)
        f.write("\n")
    return md, js


def judge(step, counts):
    """Each check of step against counts: (Check, wanted, got, passed)."""
    out = []
    for c in step.checks:
        wanted, got = c.wanted(counts), c.got(counts)
        out.append((c, wanted, got, got is not None and wanted is not None and OPS[c.op](got, wanted)))
    return out


class Run:
    """One scenario on the CANPico at port. run() takes as long as the steps, in the calling thread;
    stop (a canpico.stopping.Stop) ends it from any thread, and the board is left offline."""

    def __init__(self, scenario, port, *, bitrate=500000, stop=None, on_event=None, firmware=None, version=""):
        self.scenario, self.port, self.bitrate = scenario, port, bitrate
        self.mode = scenario.mode
        self.stop = Stop() if stop is None else stop
        self.emit = on_event or (lambda event: None)
        self.firmware, self.version = firmware, version

    def run(self):
        sc = self.scenario
        outcomes = [None] * len(sc.steps)
        result, why = "passed", None
        started = time.time()
        self.emit(RunStarted(sc))
        for st in sc.steps:
            for f, n in zip(st.faults, st.fault_lines):
                try:
                    f.check(self.bitrate)
                except faults.Invalid as e:
                    result, why = "failed", f"Line {n}: {e}."
        for i, st in enumerate(sc.steps if why is None else ()):
            if self.stop.requested:
                result, why = "stopped", self.stop.reason + "."
                break
            guard = None
            if st.transmits:
                self.emit(Guarding(i))
                guard, fault = self._guard()
                if fault:
                    stopped = self.stop.requested
                    outcomes[i] = Outcome({}, [], 0.0, fault, not stopped, guard, stopped)
                    self.emit(StepEnded(i, st, outcomes[i]))
                    result, why = ("stopped" if self.stop.requested else "failed"), fault
                    break
            self.emit(StepStarted(i, st))
            try:
                o = self._step(i, st)
            except BoardError as e:
                o = Outcome({}, [], 0.0, str(e), True)
            o.guard = guard
            o.stopped = self.stop.requested and not o.failed
            outcomes[i] = o
            self.emit(StepEnded(i, st, o))
            if self.stop.requested:
                result, why = "stopped", self.stop.reason + "."
                break
            if o.failed:
                result, why = "failed", o.why
                break
            if not o.passed:
                result = "failed"
        report = Report(sc, started, time.time(), self.bitrate, self.firmware, outcomes, result, why, self.version)
        self.emit(RunEnded(report))
        return report

    def _guard(self):
        """2 s of listening before a transmitting step: (what was heard, a fault or None)."""
        mon = Monitor(self.bitrate)
        try:
            r = recorder.Listening(self.port, bitrate=self.bitrate, mode="listen", stop=self.stop,
                                   monitor=mon).run(seconds=LISTEN)
        except BoardError as e:
            return None, str(e)
        heard = {"heard": r.recorder.frames, "ecu": mon.ecu_frames}
        if self.stop.requested:
            return heard, self.stop.reason + "."
        if r.failed or not r.offline:
            return heard, r.reason or "Stopped: the CANPico didn't say it was offline."
        if mon.ecu_frames:
            return heard, ECU_SEEN
        return heard, None

    def _progress(self, i, t0, counts_of):
        def on_event(e):
            if isinstance(e, (recorder.Progress, replayer.Progress, simulator.Progress, flood.Progress)):
                self.emit(StepProgress(i, time.time() - t0, counts_of(e)))
        return on_event

    def _step(self, i, st):
        t0 = time.time()
        if st.kind == "wait":
            pause = threading.Event()          # never set: a pause that needs nothing patched in tests
            while not self.stop.requested and time.time() - t0 < st.seconds:
                pause.wait(min(0.05, max(0.0, st.seconds - (time.time() - t0))))
            return Outcome({}, [], time.time() - t0)
        if st.kind in ("listen", "acknowledge"):
            return self._listen(i, st, t0)
        if st.kind == "send":
            return self._send(i, st, t0)
        if st.kind == "flood":
            return self._flood(i, st, t0)
        return self._simulate(i, st, t0)

    def _outside(self, counts, marked):
        """The marked frames outside the Mode's boundary, if the scenario has one."""
        if not self.mode:
            return []
        return boundary.outside(self.mode, counts.get("requests", 0), counts.get("others", 0), marked)[1]

    def _listen(self, i, st, t0):
        mon = Monitor(self.bitrate)
        mon.heard = boundary.Listener(t0)
        r = recorder.Listening(self.port, bitrate=self.bitrate, mode="listen" if st.kind == "listen" else "ack",
                               stop=self.stop, monitor=mon,
                               on_event=self._progress(i, t0, lambda e: {"heard": e.frames, "errors": e.errors})
                               ).run(seconds=st.seconds)
        rec = r.recorder
        status = parse_status(rec.status)
        by_id = {id_text((s.cid, s.ext)): s.count for s in mon.ids.values()}
        counts = {"heard": rec.frames, "ids": len(by_id), "errors": rec.errors, "missed": rec.missed,
                  "ecu": mon.ecu_frames, "requests": mon.heard.requests, "others": mon.heard.others,
                  "tec": status["tec"], "rec": status["rec"], "by_id": by_id}
        failed = r.failed                     # the recorder's: a fault, or no OFFLINE from the board
        why = r.reason if failed or self.stop.requested else None
        if failed and not r.offline:
            why = (why or "Stopped.") + " The CANPico didn't say it was offline."
        return Outcome(counts, judge(st, counts), time.time() - t0, why, failed,
                       outside=self._outside(counts, mon.heard.marked))

    def _send(self, i, st, t0):
        frames = create.build(st.frames, st.seconds)
        r = replayer.replay(self.port, frames, bitrate=self.bitrate, stop=self.stop, guard=True, no_ack=NO_ACK,
                            on_event=self._progress(i, t0, lambda e: {"handed": e.handed, "sent": e.sent,
                                                                      "skipped": e.skipped, "late": e.late}))
        s = r.state
        status = parse_status(s.get("status", ""))
        counts = {"planned": len(frames), "handed": s.get("handed", 0), "sent": s.get("sent", 0),
                  "skipped": s.get("skipped", 0), "late": s.get("late", 0), "refused": s.get("refused", 0),
                  "requests": s.get("requests", 0), "others": s.get("others", 0),
                  "tec": status["tec"], "rec": status["rec"]}
        return self._ended(st, counts, r, t0)

    def _simulate(self, i, st, t0):
        profile = ecu.PROFILES[st.car]
        drive = simulator.Drive()

        def update(t):
            rows, mem = simulator.scene(profile, simulator.HELD if st.held else drive.values(t))
            return ({} if st.broadcast == "off" else rows), mem

        bid = st.broadcast if isinstance(st.broadcast, tuple) else None
        sim = simulator.Simulation(self.port, profile, bitrate=self.bitrate, delay_ms=st.delay_ms,
                                   unanswered=st.unanswered, stop=self.stop, broadcast_id=bid, no_ack=NO_ACK,
                                   faults=st.faults, on_event=self._progress(i, t0, lambda e: {
                                       "sent": e.sent, "skipped": e.skipped, "answered": e.answered,
                                       "unanswered": e.unanswered, "dropped": e.dropped, "held": e.held}))
        r = sim.run(update, seconds=st.seconds)
        s = r.state
        status = parse_status(s.get("status", ""))
        counts = {"sent": s.get("sent", 0), "skipped": s.get("skipped", 0), "answered": s.get("answered", 0),
                  "unanswered": s.get("unanswered", 0), "dropped": s.get("dropped", 0),
                  "gap": s.get("gap_max_us", 0), "held": s.get("held", 0), "faults": s.get("faults", 0),
                  "requests": s.get("requests", 0), "others": s.get("others", 0),
                  "tec": status["tec"], "rec": status["rec"]}
        return self._ended(st, counts, r, t0)

    def _flood(self, i, st, t0):
        plan = st.plan
        if st.load:
            plan = replace(plan, rate=flood.rate_for_load(st.load, plan, self.bitrate))
        r = flood.flood(self.port, plan, seconds=st.seconds, bitrate=self.bitrate, stop=self.stop, guard=True,
                        no_ack=NO_ACK, on_event=self._progress(i, t0, lambda e: {
                            "sent": e.sent, "skipped": e.skipped,
                            "rate": None if e.reached is None else round(e.reached)}))
        s = r.state
        status = parse_status(s.get("status", ""))
        counts = {"made": s.get("made", 0), "sent": s.get("sent", 0), "skipped": s.get("skipped", 0),
                  "rate": None if r.reached is None else round(r.reached), "requests": s.get("requests", 0),
                  "others": s.get("others", 0), "tec": status["tec"], "rec": status["rec"]}
        return self._ended(st, counts, r, t0)

    def _ended(self, st, counts, r, t0):
        failed = r.failed                     # the replayer's, simulator's or flood's: a fault, or no OFFLINE
        why = r.why
        if why and not why.endswith("."):
            why += "."
        if r.state.get("offline") == "ecu":
            why, failed = ECU_SEEN, True
        if failed and not r.offline:
            why = (why or "Stopped.") + " The CANPico didn't say it was offline."
        if not failed and not self.stop.requested:
            why = None
        return Outcome(counts, judge(st, counts), time.time() - t0, why, failed,
                       outside=self._outside(counts, r.state.get("marked", [])))


def run(scenario, port, **kw):
    """Run scenario on the CANPico at port (Run.run). Steps that send, simulate or flood TRANSMIT: BENCH ONLY."""
    return Run(scenario, port, **kw).run()
