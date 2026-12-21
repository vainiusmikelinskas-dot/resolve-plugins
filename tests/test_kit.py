import json
import sys
import types

import pytest
import resolve_kit as kit
from fakes import FakeClip, FakeFolder, FakeProject, FakeResolve


@pytest.fixture
def media(tmp_path):
    path = tmp_path / "interview.mov"
    path.write_bytes(b"x")
    return path


@pytest.fixture
def project(media):
    p = FakeProject([FakeClip("u1", "interview.mov", media), FakeClip("u30", "phone.mov", media, fps="30")])
    p.user_timeline()
    return p


CUTS = [{"pool_id": "u1", "fps": 25.0, "in": 10, "out": 60}, {"pool_id": "u1", "fps": 25.0, "in": 100, "out": 150}]


def names(p):
    return [t.name for t in p.timelines]


# --- frame math

def test_frame_math():
    assert kit.normalise_fps("29.97 DF") == 29.97 and kit.normalise_fps("23.98") == 23.976
    for bad in ("", "0", "n/a", None):
        with pytest.raises(ValueError):
            kit.normalise_fps(bad)
    assert kit.to_src_frames(1.0, 2.0, 25.0) == (25, 50)  # exact seconds gain no extra frame
    assert kit.to_src_frames(1.01, 2.01, 25.0) == (25, 51)
    assert kit.src_to_tl(60, 30, 25) == 50
    assert kit.layout([{"in": 0, "out": 60, "fps": 30.0}, {"in": 5, "out": 15, "fps": 25.0}], 25.0, 100) == [
        (100, 150), (150, 160)]


def test_next_version():
    assert kit.next_version(["reel_v1", "reel_v7_FAILED", "reel_v9 copy", "other_v20"], "reel") == "reel_v8"
    assert kit.next_version([], "a.b") == "a.b_v1"


# --- build

def test_build_places_cuts_and_restores_the_view(project):
    mine, folder = project.current, project.pool.folder
    res = kit.build_timeline(project, "reel", CUTS, [1080, 1920])
    assert res == {"name": "reel_v1", "fps": 25.0, "spans": [(0, 50), (50, 100)]}
    name, infos = project.appended[0]
    assert name == "reel_v1"
    assert [(i["startFrame"], i["endFrame"], i["recordFrame"]) for i in infos] == [(10, 60, 108000),
                                                                                  (100, 150, 108050)]
    tl = project.timelines[-1]
    assert (tl.GetSetting("timelineResolutionWidth"), tl.GetSetting("timelineResolutionHeight"),
            tl.GetSetting("timelineInputResMismatchBehavior")) == ("1080", "1920", "scaleToCrop")
    assert project.current is mine and project.pool.folder is folder
    assert mine.tracks["video"][1] == [] and mine.name == "My edit"
    assert kit.build_timeline(project, "reel", CUTS)["name"] == "reel_v2"
    assert project.timelines[-1].settings == {"useCustomSettings": "0"}  # no size: the project size


def test_mixed_fps_follows_the_real_end_of_each_clip(project):
    project.floor_durations = True
    lengths = 49, 42, 47  # 40.83, 35 and 39.17 timeline frames: we round the first up, this Resolve cuts it down
    cuts = [{"pool_id": "u30", "fps": 30.0, "in": 0, "out": n} for n in lengths]
    assert kit.build_timeline(project, "reel", cuts)["spans"] == [(0, 40), (40, 75), (75, 114)]
    assert len(project.appended) == 3


@pytest.mark.parametrize("change, message", [
    ({"pool_id": "gone"}, "not in the media pool"),
    ({"out": 501}, "has 500 frames"),
    ({"in": 60}, "Cut 1 asks for frames"),
])
def test_bad_cuts_are_refused_before_anything_is_created(project, change, message):
    with pytest.raises(kit.KitError, match=message):
        kit.build_timeline(project, "reel", [{**CUTS[0], **change}, CUTS[1]])
    assert names(project) == ["My edit"] and project.pool.root.subs == [] and project.appended == []


@pytest.mark.parametrize("kind", ["Audio", "Still", "Timeline"])
def test_only_video_clips_are_built(media, kind):
    p = FakeProject([FakeClip("u1", "x", media, kind=kind)])
    with pytest.raises(kit.KitError, match="not a video clip"):
        kit.build_timeline(p, "reel", CUTS)
    assert p.timelines == []


@pytest.mark.parametrize("switch, value, message", [
    ("fail_append", True, "placed 0 of 2"),
    ("fail_size", True, "1920x1080 instead of 1080x1920"),
    ("new_timeline_fps", "24", "24 fps"),
    ("ignore_switch", True, "not the open one"),
])
def test_failures_rename_the_timeline_and_delete_nothing(project, switch, value, message):
    mine, folder = project.current, project.pool.folder
    setattr(project, switch, value)
    with pytest.raises(kit.KitError, match=message):
        kit.build_timeline(project, "reel", CUTS, [1080, 1920])
    assert names(project) == ["My edit", "reel_v1_FAILED"]
    assert project.current is mine and project.pool.folder is folder
    assert mine.tracks["video"][1] == [] and project.deleted == []
    setattr(project, switch, None)
    assert kit.build_timeline(project, "reel", CUTS)["name"] == "reel_v2"


def test_readback_catches_a_wrong_length(project):
    clip = project.pool.root.clips[0]
    clip.props["FPS"] = "30"  # Resolve now converts the clip, so it is not as long as planned
    with pytest.raises(kit.KitError, match="clip 1 is 42 frames long, expected 50"):
        kit.build_timeline(project, "reel", CUTS)
    assert names(project)[-1] == "reel_v1_FAILED"


@pytest.mark.parametrize("error", [ValueError("boom"), KeyboardInterrupt()])
def test_failure_in_after_also_renames(project, error):
    def after(tl, spans, fps):
        raise error
    with pytest.raises(kit.KitError, match="boom|KeyboardInterrupt"):
        kit.build_timeline(project, "reel", CUTS, after=after)
    assert names(project)[-1] == "reel_v1_FAILED"


def test_refused_rename_is_reported(project):
    project.fail_append = project.fail_rename = True
    with pytest.raises(kit.KitError, match="could not be renamed"):
        kit.build_timeline(project, "reel", CUTS)


def test_user_switching_timelines_mid_build_never_writes_into_theirs(project):
    mine = project.current
    project.switch_after_append = mine
    cuts = [{"pool_id": "u30", "fps": 30.0, "in": 0, "out": 30}] * 2  # mixed: two separate appends
    with pytest.raises(kit.KitError, match="do not switch"):
        kit.build_timeline(project, "reel", cuts)
    assert mine.tracks["video"][1] == [] and [name for name, _ in project.appended] == ["reel_v1"]


# --- read

def test_read_timeline(project, media):
    clip30 = project.pool.root.clips[1]
    tl = project.current
    tl.add(clip30, 60, 120, 108050)  # out of order on purpose; 60 source frames are 50 timeline frames
    tl.add(project.pool.root.clips[0], 25, 75, 108000)
    tl.add(project.pool.root.clips[0], 0, 50, 108100, speed=50.0)
    tl.add(FakeClip("u9", "gone.mov", media.with_name("gone.mov")), 0, 50, 108150)
    tl.add(FakeClip("u8", "logo.png", media, kind="Still"), 0, 50, 108200)
    tl.add(None, 0, 50, 108250)
    data = kit.read_sources(project)
    assert [(s["id"], s["name"], s["window"], s["fps"]) for s in data["sources"]] == [
        ("c001", "interview.mov", [1.0, 3.0], 25.0), ("c002", "phone.mov", [2.0, 4.0], 30.0)]
    assert (data["project_fps"], data["timeline_fps"], data["timeline_size"]) == (25.0, 25.0, [1920, 1080])
    reasons = [s["reason"] for s in data["skipped"]]
    for reason, word in zip(reasons, ["speed is changed (50%)", "offline", "Still", "without media"], strict=True):
        assert word in reason


def test_read_by_name_track_and_bin(media):
    clip = FakeClip("u1", "a.mov", media, frames=100)
    p = FakeProject(subs=[FakeFolder("Interviews", [clip, FakeClip("u2", "a.wav", media, kind="Audio")])])
    p.user_timeline("Selects").add(clip, 0, 25, 108000, track=2)
    p.user_timeline("Other")
    assert kit.read_sources(p, "Selects", track=2)["sources"][0]["window"] == [0.0, 1.0]
    data = kit.read_sources(p, bin_path="Master/Interviews")
    assert data["sources"][0]["window"] == [0.0, 4.0] and len(data["skipped"]) == 1
    with pytest.raises(kit.KitError, match="Selects, Other"):
        kit.read_sources(p, "Nope")
    with pytest.raises(kit.KitError, match="Master/Interviews"):
        kit.read_sources(p, bin_path="Interviews")


def test_missing_get_speed_means_normal_speed(project, monkeypatch):
    monkeypatch.setattr("fakes.FakeItem.GetSpeed", None)
    project.current.add(project.pool.root.clips[0], 0, 50, 108000)
    assert len(kit.read_sources(project)["sources"]) == 1


# --- command line

def test_resolve_not_reachable_exits_2(monkeypatch, capsys, tmp_path):
    for broken in (lambda: None, lambda: 1 / 0):
        monkeypatch.setattr(kit, "_scriptapp", broken)
        assert kit.run("t", lambda sub: None, ["read", "--job", str(tmp_path)]) == 2
        err = capsys.readouterr().err
        assert "not running" in err and "External scripting using" in err


def test_doctor(monkeypatch, capsys, project):
    monkeypatch.setattr(kit, "_scriptapp", lambda: FakeResolve(project))
    monkeypatch.setattr(kit.shutil, "which", lambda name: "x")
    monkeypatch.setattr(kit.importlib.util, "find_spec", lambda name: None)
    assert kit.run("t", lambda sub: None, ["doctor"]) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[0] == 'OK       DaVinci Resolve 21.1.0, project "Demo"' and out[2].startswith("MISSING  faster-whisper")
    monkeypatch.setattr(kit, "_scriptapp", lambda: None)
    assert kit.run("t", lambda sub: None, ["doctor"]) == 2


def test_read_writes_sources(monkeypatch, tmp_path, project):
    monkeypatch.setattr(kit, "_scriptapp", lambda: FakeResolve(project))
    job = tmp_path / "job"
    assert kit.run("t", lambda sub: None, ["read", "--job", str(job)]) == 1  # the open timeline is empty
    assert not job.exists()
    project.current.add(project.pool.root.clips[0], 0, 50, 108000)
    assert kit.run("t", lambda sub: None, ["read", "--job", str(job)]) == 0
    assert json.loads((job / "sources.json").read_text("utf-8"))["sources"][0]["id"] == "c001"


# --- transcribe

def word(w, s, e):
    return types.SimpleNamespace(word=f" {w}", start=s, end=e)


@pytest.fixture
def whisper(monkeypatch):
    """A fake faster_whisper; log collects loads and transcribed files. fail maps a device to an error text."""
    state = {"log": [], "load_fail": {}, "run_fail": {}}

    class WhisperModel:
        def __init__(self, name, device, compute_type):
            self.device = (device, compute_type)
            state["log"].append(self.device)
            if self.device in state["load_fail"]:
                raise RuntimeError(state["load_fail"][self.device])

        def transcribe(self, wav, **options):
            assert options["word_timestamps"]
            if self.device in state["run_fail"]:
                raise RuntimeError(state["run_fail"][self.device])
            state["log"].append("run")
            return [types.SimpleNamespace(words=[word("Räksmörgås", 0.0, 0.5), word("är", 0.6, 0.8),
                                                 word("gott.", 0.8, 1.2), word("Eller?", 3.0, 3.4)])], None

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=WhisperModel))
    monkeypatch.setattr(kit, "extract_wav", lambda media, wav: wav.write_bytes(b"wav") and True)
    return state


def job_with(tmp_path, media, windows):
    kit.write_json(tmp_path / "sources.json", {"sources": [
        {"id": f"c{i:03d}", "name": "a", "path": str(media), "window": w} for i, w in enumerate(windows, 1)]})
    return ["transcribe", "--job", str(tmp_path)]


def test_transcribe_once_per_file_then_from_cache(tmp_path, media, whisper):
    argv = job_with(tmp_path, media, [[0, 2], [2, 9], [5, 9]])
    assert kit.run("t", lambda sub: None, argv) == 0
    assert (tmp_path / "transcript.txt").read_text("utf-8") == (
        "c001_s001 [0.00-1.20] Räksmörgås är gott.\nc002_s001 [3.00-3.40] Eller?\n")
    data = json.loads((tmp_path / "transcript.json").read_text("utf-8"))
    assert [(s["id"], s["first"], s["count"]) for s in data["sentences"]] == [("c001_s001", 0, 3), ("c002_s001", 3, 1)]
    assert whisper["log"] == [("cuda", "float16"), "run"]
    assert kit.run("t", lambda sub: None, argv) == 0
    assert whisper["log"] == [("cuda", "float16"), "run"]  # no second run
    assert kit.run("t", lambda sub: None, argv + ["--lang", "sv"]) == 0
    assert whisper["log"].count("run") == 2  # another language is another transcript
    assert list(tmp_path.rglob("*.wav")) == []


def test_transcribe_falls_down_the_device_chain(tmp_path, media, whisper, capsys):
    whisper["load_fail"][("cuda", "float16")] = "no float16"
    whisper["run_fail"][("cuda", "int8_float16")] = "CUDA out of memory"
    assert kit.run("t", lambda sub: None, job_with(tmp_path, media, [[0, 9]])) == 0
    assert whisper["log"] == [*kit.DEVICE_CHAIN, "run"]
    assert "runs on the CPU" in capsys.readouterr().out
    whisper["load_fail"] = {d: "nope" for d in kit.DEVICE_CHAIN}
    assert kit.run("t", lambda sub: None, job_with(tmp_path, media, [[0, 9]]) + ["--model", "small"]) == 1
    assert "on any device: nope" in capsys.readouterr().err


def test_missing_cuda_library_goes_straight_to_the_cpu(tmp_path, media, whisper, capsys):
    whisper["run_fail"][("cuda", "float16")] = "Library cublas64_12.dll is not found or cannot be loaded"
    assert kit.run("t", lambda sub: None, job_with(tmp_path, media, [[0, 9]])) == 0
    assert whisper["log"] == [("cuda", "float16"), ("cpu", "int8"), "run"]
    assert "cublas64_12.dll" in capsys.readouterr().out


def test_transcribe_without_whisper_explains(tmp_path, media, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    assert kit.run("t", lambda sub: None, job_with(tmp_path, media, [[0, 9]])) == 1
    assert "faster-whisper cannot be used from this Python" in capsys.readouterr().err


def test_split_sentences_on_punctuation_pause_and_window():
    words = [{"w": w, "s": s, "e": e} for w, s, e in [
        ("Out.", 0, 0.4), ("One", 1, 1.2), ("two.”", 1.3, 1.6), ("Three", 1.7, 2), ("four", 3, 3.3), ("out", 9, 9.5)]]
    got = kit.split_sentences("c001", words, [0.9, 5])
    assert [(s["id"], s["text"], s["first"], s["count"]) for s in got] == [
        ("c001_s001", "One two.”", 1, 2), ("c001_s002", "Three", 3, 1), ("c001_s003", "four", 4, 1)]


def test_transcript_of_other_sources_is_refused(tmp_path):
    kit.write_json(tmp_path / "sources.json", {"sources": [{"id": "c001"}]})
    with pytest.raises(kit.KitError, match="transcribe"):
        kit.load_job(tmp_path)
    kit.write_json(tmp_path / "transcript.json", {"sources": [{"id": "c002"}]})
    with pytest.raises(kit.KitError, match="sources changed"):
        kit.load_job(tmp_path)
