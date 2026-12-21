import json
import os
import subprocess
import sys
import time
from collections import Counter
from itertools import product

import pytest
import resolve_kit as kit
import shuffle
from fakes import FakeClip, FakeProject, FakeResolve

FPS = 25.0
BEATS = {"hook": [("stop scrolling", 2.0), ("stop scrolling", 2.4), ("one question", 1.6)],
         "offer": [("we do it for you", 4.0), ("we do it for you", 5.0)],
         "proof": [("a thousand customers", 3.0)],
         "cta": [("try it", 1.0), ("try it", 1.2)]}


def write_job(folder, beats=BEATS, optional=("proof",), **fields):
    """A job folder where every take is its own clip, one second into its media file. Plus one rejected take."""
    sources, takes = [], {}
    rows = [(b, line, sec) for b, options in beats.items() for line, sec in options] + [(None, None, 2.0)]
    for i, (beat, line, sec) in enumerate(rows, 1):
        sid = f"c{i:03d}"
        sources.append({"id": sid, "name": f"{sid}.mov", "path": str(folder / f"{sid}.mov"), "pool_id": f"u{i}",
                        "fps": FPS, "frames": 500, "window": [1.0, 1.0 + sec]})
        takes[sid] = {"beat": beat, "line": line} if beat else {"beat": None, "why": "slate"}
    kit.write_json(folder / "sources.json", {"project_fps": FPS, "sources": sources})
    kit.write_json(folder / "transcript.json", {"sources": sources, "sentences": [], "words": {}})
    kit.write_json(folder / "beats.json", {"name": "ad", "order": list(beats), "optional": list(optional),
                                           "takes": takes, **fields})
    return folder


def edit(path, change):
    data = json.loads(path.read_text("utf-8"))
    change(data)
    kit.write_json(path, data)


@pytest.fixture
def job(tmp_path):
    return write_job(tmp_path)


def run(job, *argv):
    return kit.run("t", shuffle.add_commands, [argv[0], "--job", str(job), *argv[1:]])


def planned(job):
    return [tuple(v["takes"]) for v in json.loads((job / "variants.json").read_text("utf-8"))["variants"]]


def error(job):
    with pytest.raises(kit.KitError) as err:
        shuffle.load_beats(job)
    return str(err.value)


# --- beats.json

def test_trims_become_frames_inside_window_and_media():
    src = {"window": [1.0, 5.0], "fps": 25.0, "frames": 120}
    assert shuffle.cut_of(src) == (25, 120)  # the window runs past the end of the media
    assert shuffle.cut_of(src, 0.8, 1.0) == (45, 100)
    assert shuffle.cut_of({"window": [1.01, 3.99], "fps": 25.0, "frames": 120}) == (26, 99)  # never a frame outside
    assert shuffle.cut_of({"window": [30 / 29.97, 90 / 29.97], "fps": 29.97, "frames": 900}) == (30, 90)


def test_beats_errors_are_reported_together(job):
    def spoil(d):
        t = d["takes"]
        del t["c002"]
        del t["c004"]["line"]
        t["c009"] = {"beat": "nope", "line": "x"}
        t["c099"] = {"beat": "hook", "line": "x"}
        t["c001"]["trim_start"] = 1.8
        t["c003"]["trim_end"] = -1
        t["c005"]["trimstart"] = 1
        t["c006"] = 7
        t["c007"] = t["c008"] = {"why": "no beat"}
        d["optional"] = ["extra"]
    edit(job / "beats.json", spoil)
    text = error(job)
    for part in ("missing from \"takes\": c002", 'c004: "line" is missing', "c009: the beat nope", "no source c099",
                 "c001: 0.20 s is left", 'c003: "trim_end" must be', '"trimstart" is not a known field',
                 "c006 must be an object", 'c007: "beat" is missing', "extra, which is not", "beat cta has no takes",
                 "beat proof has no takes"):
        assert part in text


@pytest.mark.parametrize("change, message", [
    ({"order": ["hook", "hook"]}, '"order" must be'), ({"order": []}, '"order" must be'),
    ({"name": " "}, '"name" must be'), ({"takes": []}, '"takes" must be'), ({"beats": 1}, "not a known field"),
    ({"optional": ["hook", "offer", "proof", "cta"]}, "Every beat is optional")])
def test_bad_beats_fields(job, change, message):
    edit(job / "beats.json", lambda d: d.update(change))
    assert message in error(job)


def test_the_same_footage_twice_is_no_variation(job):
    for name in ("sources.json", "transcript.json"):
        edit(job / name, lambda d: d["sources"][1].update(d["sources"][0], id="c002"))
    assert "c002 is exactly the same footage as c001" in error(job)


# --- choosing variants

def options_of(beats, optional=()):
    ids = iter(range(1, 1000))
    return [[{"id": next(ids), "line": line, "frames": round(sec * FPS)} for line, sec in opts]
            + ([{"id": None, "line": None, "frames": 0}] if b in optional else []) for b, opts in beats.items()]


@pytest.mark.parametrize("seconds", [0.5, 6.6, 7.0, 8.0, 9.5, 11.0, 60])
def test_maximum_is_true_and_reached(seconds):
    options, limit = options_of(BEATS, ("proof",)), int(seconds * FPS)
    real = {tuple(o["id"] for o in v) for v in product(*options) if sum(o["frames"] for o in v) <= limit}
    for seed in range(5):
        got, possible = shuffle.choose(options, 999, limit, seed)
        assert possible == len(real) == len(got) and set(got) == real


def test_hooks_spread_over_lines_then_takes_and_the_rest_is_balanced():
    options = options_of(BEATS, ("proof",))
    line = {o["id"]: o["line"] for o in options[0]}
    for seed in range(20):
        got, possible = shuffle.choose(options, 8, 10 ** 6, seed)
        assert possible == 3 * 2 * 2 * 2
        hooks = Counter(v[0] for v in got)
        assert Counter(line[v[0]] for v in got) == {"stop scrolling": 4, "one question": 4}
        assert hooks[1] == hooks[2] == 2  # the two takes of the same line
        for k in (1, 2, 3):
            assert set(Counter(v[k] for v in got).values()) == {4}
        assert len({line[v[0]] for v in got[:2]}) == 2  # building only the first ones is already a hook test


def test_huge_scripts_are_counted_exactly_and_fast():
    options = [[{"id": (k, i), "line": f"{k}{i}", "frames": 50 + 7 * i + k} for i in range(10)] for k in range(11)]
    started = time.perf_counter()
    got, possible = shuffle.choose(options, 999, 11 * 60 * 25, 1)
    assert possible == 10 ** 11 and len(set(got)) == 999
    got, possible = shuffle.choose(options, 50, 900, 1)
    assert 0 < possible < 10 ** 11 and len(set(got)) == 50
    length = {o["id"]: o["frames"] for beat in options for o in beat}
    assert all(sum(length[i] for i in v) <= 900 for v in got)
    assert time.perf_counter() - started < 5


def test_a_tight_limit_does_not_starve_the_last_beats():
    options = [[{"id": (k, i), "line": f"{k}{i}", "frames": 50 + 5 * i} for i in range(5)] for k in range(6)]
    got, _possible = shuffle.choose(options, 40, 6 * 55, 1)  # room for about the second shortest take everywhere
    for k in range(1, 6):
        assert max(Counter(v[k] for v in got).values()) <= 24  # filling beat by beat gives the last one 40


def test_plan_is_the_same_in_another_python_process(job):
    def in_new_process(seed, hashseed):
        subprocess.run([sys.executable, shuffle.__file__, "plan", "--job", str(job), "--seed", seed], check=True,
                       capture_output=True, env={**os.environ, "PYTHONHASHSEED": hashseed})
        return (job / "variants.json").read_bytes()
    assert in_new_process("3", "1") == in_new_process("3", "2")
    assert in_new_process("3", "1") != in_new_process("4", "1")


# --- plan

def test_plan_keeps_the_beat_order_and_says_the_maximum(job, capsys, monkeypatch):
    monkeypatch.setattr(kit, "_scriptapp", lambda: pytest.fail("plan must not touch Resolve"))
    assert run(job, "plan") == 0
    out = capsys.readouterr().out
    assert "6 of 24 possible variants." in out and "NOTE" not in out and "c009" not in out
    assert all(list(v) == sorted(v) for v in planned(job))  # the ids of write_job follow the order of the beats
    assert run(job, "plan", "--count", "50") == 0
    assert "You asked for 50, but only 24" in capsys.readouterr().out and len(set(planned(job))) == 24


def test_max_seconds(job, capsys):
    assert run(job, "plan", "--count", "99", "--max-seconds", "7") == 0
    rows = json.loads((job / "variants.json").read_text("utf-8"))["variants"]
    assert rows and max(r["seconds"] for r in rows) <= 7 and all("c006" not in r["takes"] for r in rows)
    assert run(job, "plan", "--max-seconds", "3") == 1
    assert "shortest possible one is 6.60 s" in capsys.readouterr().err
    for bad in (["--count", "0"], ["--max-seconds", "nan"], ["--max-seconds", "-1"]):
        assert run(job, "plan", *bad) == 1


def test_optional_beat_without_takes(tmp_path, capsys):
    write_job(tmp_path, {**BEATS, "proof": []})
    assert run(tmp_path, "plan") == 0
    out = capsys.readouterr().out
    assert "optional beat proof has no takes" in out and "of 12 possible" in out


# --- build

@pytest.fixture
def project(job, monkeypatch):
    p = FakeProject([FakeClip(f"u{i}", f"c{i:03d}.mov", job / f"c{i:03d}.mov") for i in range(1, 10)])
    p.user_timeline()
    monkeypatch.setattr(kit, "_scriptapp", lambda: FakeResolve(p))
    return p


def names(p):
    return [t.name for t in p.timelines]


def test_build_makes_one_timeline_per_variant(job, project, capsys):
    mine = project.current
    edit(job / "beats.json", lambda d: d["takes"]["c001"].update(trim_start=0.4, trim_end=0.2))
    assert run(job, "plan", "--count", "3") == 0 and run(job, "build", "--size", "1080x1920") == 0
    assert names(project) == ["My edit", "ad_A01_v1", "ad_A02_v1", "ad_A03_v1"]
    assert project.current is mine and project.deleted == [] and not mine.tracks["video"][1]
    cuts = {f"u{int(t[1:])}": shuffle.load_beats(job)["takes"][t] for v in planned(job) for t in v}
    assert cuts["u1"]["in"] == 35 and cuts["u1"]["out"] == 70
    for tl, takes in zip(project.timelines[1:], planned(job)):
        items = tl.GetItemListInTrack("video", 1)
        assert [i.info["mediaPoolItem"].uid for i in items] == [f"u{int(t[1:])}" for t in takes]
        assert all((i.info["startFrame"], i.info["endFrame"]) == (cuts[i.info["mediaPoolItem"].uid]["in"],
                                                                  cuts[i.info["mediaPoolItem"].uid]["out"])
                   for i in items)
        assert tl.GetSetting("timelineResolutionWidth") == "1080"
    assert "Built 3 of 3" in capsys.readouterr().out
    assert run(job, "build", "--only", "3, 1") == 0
    assert names(project)[4:] == ["ad_A01_v2", "ad_A03_v2"]


def test_bad_options_never_reach_resolve(job, capsys, monkeypatch):
    monkeypatch.setattr(kit, "_scriptapp", lambda: pytest.fail("must be refused before Resolve"))
    assert run(job, "build") == 1 and "Run `plan` first" in capsys.readouterr().err
    assert run(job, "plan", "--count", "24") == 0
    assert run(job, "build", "--size", "tall", "--only", "2,77") == 1
    err = capsys.readouterr().err
    assert "--size must be" in err and "no variant A77" in err
    assert run(job, "build") == 1 and "24 timelines" in capsys.readouterr().err
    for only in ("", "1-3", "0"):
        assert run(job, "build", "--only", only) == 1


def test_more_than_twenty_needs_consent(job, project):
    assert run(job, "plan", "--count", "21") == 0
    assert run(job, "build") == 1 and names(project) == ["My edit"]
    assert run(job, "build", "--yes-many") == 0 and len(names(project)) == 22


@pytest.mark.parametrize("name, change", [
    ("beats.json", lambda d: d["takes"]["c001"].update(trim_start=0.1)),
    ("sources.json", lambda d: d["sources"][0].update(name="other.mov"))])
def test_changes_after_the_plan_are_refused(job, project, capsys, name, change):
    assert run(job, "plan") == 0
    edit(job / name, change)
    assert run(job, "build") == 1
    err = capsys.readouterr().err
    assert f"{name} changed after" in err and "Run `plan` again" in err and names(project) == ["My edit"]


def test_edited_variants_are_refused(job, project, capsys):
    assert run(job, "plan") == 0
    edit(job / "variants.json", lambda d: d["variants"][0]["takes"].append("c009"))  # the rejected take
    assert run(job, "build") == 1 and "variants.json was edited" in capsys.readouterr().err
    assert names(project) == ["My edit"]


def test_a_missing_clip_stops_the_whole_batch_before_anything_is_built(job, project, capsys):
    assert run(job, "plan", "--count", "24") == 0
    project.pool.root.clips = [c for c in project.pool.root.clips if c.uid != "u8"]
    project.pool.root.clips[0].props["Frames"] = "30"
    assert run(job, "build", "--yes-many") == 1
    err = capsys.readouterr().err
    assert "c008 c008.mov is not in the media pool" in err and "c001 c001.mov is shorter" in err
    assert names(project) == ["My edit"] and project.pool.root.subs == []


def fail_on(project, monkeypatch, number, exc=None, dead=False):
    """Placing the clips of build `number` goes wrong."""
    real, calls = project.pool.AppendToTimeline, []

    def append(infos):
        calls.append(1)
        if len(calls) != number:
            return real(infos)
        if dead:
            project.GetSetting = lambda key: None
        if exc:
            raise exc
        return []
    monkeypatch.setattr(project.pool, "AppendToTimeline", append)


def test_a_failed_variant_does_not_stop_the_rest(job, project, capsys, monkeypatch):
    fail_on(project, monkeypatch, 2)
    assert run(job, "plan", "--count", "3") == 0 and run(job, "build") == 1
    assert names(project) == ["My edit", "ad_A01_v1", "ad_A02_v1_FAILED", "ad_A03_v1"]
    out, err = capsys.readouterr()
    assert "FAILED   A02: " in out and "Built 2 of 3" in out and "--only 2\n" in err


@pytest.mark.parametrize("how, message", [({"exc": TypeError("'NoneType' object is not callable"), "dead": True},
                                           "stopped responding"),
                                          ({"exc": KeyboardInterrupt()}, "interrupted")])
def test_a_dead_resolve_or_ctrl_c_stops_the_batch(job, project, capsys, monkeypatch, how, message):
    fail_on(project, monkeypatch, 2, **how)
    assert run(job, "plan", "--count", "4") == 0 and run(job, "build", "--size", "1080x1920") == 1
    assert names(project) == ["My edit", "ad_A01_v1", "ad_A02_v1_FAILED"]
    err = capsys.readouterr().err
    assert message in err and "Not tried: A03, A04" in err and "--only 2,3,4 --size 1080x1920" in err
