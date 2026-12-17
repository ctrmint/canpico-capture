"""A node's log against a recording (CAP-20, #36): the alignment, the matching, what's missing on
each side, the node's own reader, and ./compare."""
import json
import random
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import canpico_compare  # noqa: E402
from canpico import compare, create  # noqa: E402
from canpico.files import Frame  # noqa: E402

NODE = compare.node_repo()
needs_node = pytest.mark.skipif(not (NODE / "tools" / "caterham_logger" / "clog.py").is_file(),
                                reason="caterham-can-node's clone isn't beside this one")


def run_frames(n=500, period=0.01, seed=1):
    """A bench run: 0x18FF0001 with byte 0 0x21 and a counter, and 0x123 every fifth frame."""
    rng = random.Random(seed)
    out = []
    for i in range(n):
        t = 10.0 + i * period + rng.uniform(-0.0002, 0.0002)
        if i % 5 == 4:
            out.append(Frame(t, 0x123, False, False, bytes([0xA5, i & 0xFF])))
        else:
            out.append(Frame(t, 0x18FF0001, True, False, bytes([0x21, i & 0xFF, i >> 8, 0, 0, 0, 0, 0])))
    return out


def on_node(frames, offset=1234.5, ppm=0.0, jitter=0.0003, seed=2):
    """The same frames as the node would log them: its own clock, a drift, its own jitter."""
    rng = random.Random(seed)
    t0 = frames[0].t
    return [Frame(offset + (f.t - t0) * (1 + ppm / 1e6) + rng.uniform(-jitter, jitter), f.id, f.ext, f.rtr, f.data)
            for f in frames]


def test_the_same_run_matches_whole():
    rec = run_frames()
    c = compare.compare(on_node(rec, ppm=50), rec)
    assert c.matched == 500 and c.late == 0 and c.complete and c.outside == (0, 0)
    assert c.offset == pytest.approx(1234.5, abs=0.001) and c.drift_ppm == pytest.approx(50, abs=30)
    t = c.timing()
    assert -1.0 < t["min"] <= t["p5"] <= t["median"] <= t["p95"] <= t["max"] < 1.0 and abs(t["median"]) < 0.1
    assert c.span[0] == pytest.approx(0, abs=0.001) and c.span[1] == pytest.approx(4.99, abs=0.01)


def test_a_large_drift_is_found():
    rec = run_frames(3000)                                      # 30 s
    c = compare.compare(on_node(rec, ppm=-800, jitter=0.0001), rec)
    assert c.complete and c.drift_ppm == pytest.approx(-800, abs=10) and c.timing()["max"] < 0.5


def test_frames_missing_from_either_side():
    rec = run_frames()
    node = on_node(rec)
    gone = [node.pop(i) for i in (300, 200, 100)]
    node += [Frame(1234.5 + 2.0, 0x456, False, False, b"\x01"), Frame(1234.5 + 3.0, 0x18FF0001, True, False, b"\x21\xff")]
    node.sort(key=lambda f: f.t)
    c = compare.compare(node, rec)
    assert c.matched == 497 and c.missing_from_node == 3 and c.missing_from_recording == 2 and not c.complete
    assert [round(f.t, 2) for f in c.first_missing_from_node] == [1.0, 2.0, 3.0]
    assert {(g.id, bytes(g.data)) for g in gone} == {(f.id, bytes(f.data)) for f in c.first_missing_from_node}
    assert [(f.id, round(f.t, 2)) for f in c.first_missing_from_recording] == [(0x456, 2.0), (0x18FF0001, 3.0)]


def test_only_what_both_cover_counts_as_missing():
    rec = run_frames(1000)
    node = on_node(rec)[200:700]                                # the node's log starts late and ends early
    c = compare.compare(node, rec)
    assert c.matched == 500 and c.complete and c.outside == (500, 0)
    assert c.span[0] == pytest.approx(2.0, abs=0.01) and c.span[1] == pytest.approx(6.99, abs=0.01)
    c = compare.compare(on_node(rec), rec[300:600])            # and the other way round
    assert c.matched == 300 and c.complete and c.outside == (0, 700)


def test_a_late_frame_is_late_not_missing():
    rec = run_frames(1000)
    node = on_node(rec, jitter=0)
    for i, delay in ((250, 0.02), (300, 1.5), (350, 2.5)):
        node[i] = Frame(node[i].t + delay, node[i].id, node[i].ext, False, node[i].data)
    node.sort(key=lambda f: f.t)
    c = compare.compare(node, rec)
    assert (c.matched, c.late, c.missing_from_node, c.missing_from_recording) == (997, 2, 1, 1)  # 2.5 s: missing
    assert c.timing()["max"] == pytest.approx(1500, abs=0.5)
    assert [round(f.t, 2) for f in c.first_missing_from_node] == [3.5]
    assert [round(f.t, 2) for f in c.first_missing_from_recording] == [6.0]
    c = compare.compare(node, rec, tolerance=0.03)
    assert (c.matched, c.late) == (998, 1)


def test_a_tail_of_late_frames_doesnt_pull_the_alignment():
    """One frame in ten 3-9 ms late, as a replay or a busy node gives: the median stays on the rest."""
    rec = run_frames(2000)
    rng = random.Random(5)
    node = [Frame(f.t + 7.0 + (rng.uniform(0.003, 0.009) if i % 10 == 0 else 0), f.id, f.ext, False, f.data)
            for i, f in enumerate(on_node(rec, offset=0, ppm=100, jitter=0.0001))]
    node.sort(key=lambda f: f.t)
    c = compare.compare(node, rec)
    t = c.timing()
    assert c.complete and c.matched == 2000 and c.drift_ppm == pytest.approx(100, abs=10)
    assert abs(t["median"]) < 0.05 and t["min"] > -0.2 and 8.0 < t["max"] < 9.2


def test_repeats_are_matched_in_order():
    """The same frame twice in a row (a resend) on one side only."""
    rec = run_frames()
    node = on_node(rec, jitter=0)
    node.insert(51, Frame(node[50].t + 0.0003, node[50].id, node[50].ext, False, node[50].data))
    c = compare.compare(node, rec)
    assert c.matched == 500 and c.missing_from_node == 0 and c.missing_from_recording == 1


def test_frames_that_all_repeat_still_align_from_a_sample():
    """No rare frame: each row's bytes the same every cycle but one counter frame a second."""
    rec = []
    for i in range(400):
        rec += [Frame(i * 0.08 + r * 0.01, 0x18FF0002, True, False, bytes([0x20 + r, 7])) for r in (1, 2, 3, 4)]
    c = compare.compare(on_node(rec, offset=50.0, jitter=0), rec)
    assert c.complete and c.matched == 1600


def test_the_same_id_and_bytes_in_the_other_format_dont_match():
    """0x123 as an 11-bit frame in the recording, as a 29-bit one in the node's log: two frames."""
    rec = run_frames()
    node = on_node(rec, jitter=0)
    i = next(i for i, f in enumerate(node) if f.id == 0x123 and f.t > 1235.5)
    node[i] = Frame(node[i].t, 0x123, True, False, node[i].data)
    c = compare.compare(node, rec)
    assert (c.matched, c.missing_from_node, c.missing_from_recording) == (499, 1, 1)
    assert [compare.id_text(f) for f in c.first_missing_from_node + c.first_missing_from_recording] == ["123", "00000123"]


def test_a_log_with_an_earlier_run_of_the_same_frames():
    """The node's log holds the first 100 frames of an earlier run too, 100 s before: it aligns on
    the run that matches most, and counts the earlier one as outside."""
    rec = run_frames()
    node = on_node(rec, offset=900.0)[:100] + on_node(rec, offset=1000.0)
    c = compare.compare(node, rec)
    assert c.offset == pytest.approx(1000.0, abs=0.001) and c.matched == 500 and c.complete
    assert c.outside == (0, 100)


def test_nothing_in_common():
    with pytest.raises(compare.Unavailable, match="No frame is in both"):
        compare.compare([Frame(1, 0x123, False, False, b"\x01")], [Frame(1, 0x124, False, False, b"\x01")])
    with pytest.raises(compare.Unavailable, match="The node's log has no frames"):
        compare.compare([], run_frames(5))
    with pytest.raises(compare.Unavailable, match="The recording has no frames"):
        compare.compare(run_frames(5), [])


def test_the_result_as_json():
    rec = run_frames()
    node = on_node(rec)
    del node[10]
    d = compare.compare(node, rec).to_dict()
    assert d["matched"] == 499 and d["late"] == 0 and d["missing_from_node"] == 1
    assert set(d["timing_ms"]) == {"min", "p5", "median", "p95", "max"}
    assert d["first_missing_from_node"] == [{"t": pytest.approx(0.1, abs=0.001), "id": "18FF0001", "len": 8}]
    d = compare.compare(node, rec).to_dict(data=True)
    assert d["first_missing_from_node"][0]["data"] == "210a000000000000"
    assert json.loads(json.dumps(d)) == d


def test_without_the_nodes_clone(monkeypatch, tmp_path):
    monkeypatch.setenv("CATERHAM_CAN_NODE", str(tmp_path / "nowhere"))
    with pytest.raises(compare.Unavailable, match="clone caterham-can-node beside this one, or set CATERHAM_CAN_NODE"):
        compare.load_node_log(tmp_path / "x.clog")


# The node's own reader and writer.

def write_clog(path, frames, extra=()):
    clog = compare.node_reader()
    with clog.CLogWriter.open(path) as w:
        for f in frames:
            flags = (clog.CanFlags.EXTENDED_ID if f.ext else 0) | (clog.CanFlags.REMOTE_FRAME if f.rtr else 0)
            w.add_can(clog.CanFrame(round(f.t * 1e6), 0, f.id, len(f.data), bytes(f.data), clog.CanFlags(flags)))
        for rec in extra:
            w.add_record(rec)
    return path


@needs_node
def test_the_nodes_log_read_with_its_own_reader(tmp_path):
    clog = compare.node_reader()
    frames = run_frames(50) + [Frame(20.0, 0x7FF, False, True, b"")]
    err = clog.CanFrame(15_000_000, 0, 0x123, 0, b"", clog.CanFlags.ERROR_FRAME)
    path = write_clog(tmp_path / "s.clog", frames, [err.to_record(), clog.metadata_record({"note": "x"}, 1)])
    got = compare.load_node_log(path)
    assert [(round(f.t, 6), f.id, f.ext, f.rtr, bytes(f.data)) for f in got] == sorted(
        (round(f.t, 6), f.id, f.ext, f.rtr, bytes(f.data)) for f in frames)        # the error frame left out


@needs_node
def test_what_the_reader_cant_read(tmp_path):
    bad = tmp_path / "bad.clog"
    bad.write_bytes(b"not a log at all")
    with pytest.raises(compare.Unavailable, match="bad.clog: not a log the node's reader can read"):
        compare.load_node_log(bad)
    with pytest.raises(compare.Unavailable, match="missing.clog: No such file"):
        compare.load_node_log(tmp_path / "missing.clog")


@needs_node
def test_a_log_against_a_pcap(tmp_path):
    rec = run_frames()
    create.write(rec, str(tmp_path / "run.pcap"))
    node = on_node(rec)
    del node[42]
    write_clog(tmp_path / "s.clog", node)
    c = compare.compare_files(tmp_path / "s.clog", tmp_path / "run.pcap")
    assert c.matched == 499 and c.missing_from_node == 1 and c.missing_from_recording == 0


def test_a_recording_that_isnt_one(tmp_path):
    bad = tmp_path / "x.pcap"
    bad.write_bytes(b"\xd4\xc3\xb2\xa1" + b"\x00" * 3)
    with pytest.raises(compare.Unavailable, match="x.pcap: "):
        compare.load_recording(bad)


# ./compare, with the node's log read from a recording in place of a .clog.

@pytest.fixture
def logs(monkeypatch, tmp_path):
    rec = run_frames()
    node = on_node(rec)
    del node[42]
    create.write(rec, str(tmp_path / "run.pcap"))
    create.write(node, str(tmp_path / "node.pcap"))
    monkeypatch.setattr(compare, "load_node_log", lambda path, repo=None: compare.load_recording(path))
    return tmp_path


def test_the_cli(logs, capsys):
    code = canpico_compare.main([str(logs / "node.pcap"), str(logs / "run.pcap"), "--json", str(logs / "r.json")])
    out = capsys.readouterr().out
    assert code == 1
    assert "node log: 499 frames; recording: 500 frames" in out
    assert "matched 499; late 0; missing from the node's log 1; missing from the recording 0" in out
    assert re.search(r"earliest -0\.\d+, 5 % [-+]0\.\d+, median [-+]0\.\d+, 95 % \+0\.\d+, latest \+0\.\d+\n", out)
    assert re.search(r"missing from the node's log \(s from the recording's first frame\):\n +0\.4[12]\d* s +18FF0001 \[8\]\n", out)
    assert "21 2A" not in out                                                  # no bytes unless asked
    assert out.rstrip().endswith("frames are missing")
    assert json.loads((logs / "r.json").read_text())["missing_from_node"] == 1


def test_the_cli_with_data_and_a_whole_match(logs, capsys):
    assert canpico_compare.main([str(logs / "node.pcap"), str(logs / "run.pcap"), "--data"]) == 1
    assert "18FF0001 [8]  21 2A 00 00 00 00 00 00" in capsys.readouterr().out
    assert canpico_compare.main([str(logs / "run.pcap"), str(logs / "run.pcap")]) == 0
    assert capsys.readouterr().out.rstrip().endswith("nothing missing on either side")


def test_the_cli_says_why_it_cant(logs, capsys):
    assert canpico_compare.main([str(logs / "nothing.pcap"), str(logs / "run.pcap")]) == 2
    assert "nothing.pcap: No such file" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        canpico_compare.main([str(logs / "node.pcap"), str(logs / "run.pcap"), "--tolerance-ms", "0"])
