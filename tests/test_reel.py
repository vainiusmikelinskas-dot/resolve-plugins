import json
import re

import pytest
import reel
import resolve_kit as kit
from fakes import FakeClip, FakeProject, FakeResolve

FPS = 25.0


def W(text, *times):
    """W("a b", 0, 1, 1.2, 2) -> words a [0-1] and b [1.2-2]."""
    return [{"w": w, "s": times[2 * i], "e": times[2 * i + 1]} for i, w in enumerate(text.split())]


# s001 plain, s002 opens with a filler, s003 has a long pause inside, s004 is a very short answer
WORDS = (W("We build small houses.", 1.0, 1.3, 1.35, 1.7, 1.75, 2.1, 2.15, 2.6)
         + W("Um, they are cheap.", 3.0, 3.3, 3.5, 3.7, 3.75, 3.9, 3.95, 4.4)
         + W("You can live there forever.", 5.0, 5.2, 5.25, 5.5, 5.55, 5.9, 6.5, 6.8, 6.85, 7.4)
         + W("Yes!", 9.0, 9.15))


@pytest.fixture
def job(tmp_path):
    """A job folder with one 10 second source (c001) and a second untrimmed copy of the same words (c002)."""
    media = tmp_path / "a.mov"
    media.write_bytes(b"x")
    sources = [{"id": cid, "name": f"{cid}.mov", "path": str(path), "pool_id": uid, "fps": FPS, "frames": 250,
                "window": [0.0, 10.0]} for cid, uid, path in (("c001", "u1", media), ("c002", "u2", tmp_path / "b.mov"))]
    words = {s["path"]: WORDS for s in sources}
    kit.write_json(tmp_path / "sources.json", {"project_fps": FPS, "sources": sources})
    kit.write_json(tmp_path / "transcript.json", {
        "sources": sources, "words": words,
        "sentences": [x for s in sources for x in kit.split_sentences(s["id"], WORDS, s["window"])]})
    (tmp_path / "hit.wav").write_bytes(b"x")
    return tmp_path


def plan(job, *cuts, **fields):
    cuts = [{"sentence": c} if isinstance(c, str) else c for c in cuts]
    kit.write_json(job / "plan.json", {"name": "reel", "cuts": cuts, **fields})


def cuts_of(job, *cuts, **fields):
    """[(in s, out s, text)] and the warnings."""
    plan(job, *cuts, **fields)
    _plan, got, warnings, _fps = reel.prepare(job)
    return [(c["in"] / FPS, c["out"] / FPS, reel._join(c["words"])) for c in got], warnings


# --- cuts

def test_filler_is_cut_and_tail_added(job):
    got, warnings = cuts_of(job, "c001_s002")
    # in: 0.08 s before "they"; out: 0.5 s after "cheap."
    assert got == [(3.4, 4.92, "they are cheap.")] and warnings == []


def test_padding_never_reaches_a_removed_word(job):
    got, _ = cuts_of(job, {"sentence": "c001_s001", "drop_words": [0]}, "c002_s003")
    assert got[0][0] == pytest.approx(1.32)  # "build" is at 1.35 and "We" ends at 1.3: kept off it, on a frame edge


def test_long_pause_becomes_a_jump_cut(job):
    got, _ = cuts_of(job, "c001_s003")
    assert [t for *_x, t in got] == ["You can live", "there forever."]
    assert got[0][1] == pytest.approx(6.12) and got[1][0] == pytest.approx(6.4)
    got, _ = cuts_of(job, "c001_s003", gap=1.2)
    assert [t for *_x, t in got] == ["You can live there forever."]


def test_dropped_word_splits_and_a_sentence_can_repeat_or_go_backwards(job):
    got, _ = cuts_of(job, {"sentence": "c001_s001", "drop_words": [2]}, "c001_s001", fillers=[], tail=0.4)
    assert [t for *_x, t in got] == ["We build", "houses.", "We build small houses."]
    got, _ = cuts_of(job, "c001_s002", "c001_s001")
    assert [t for *_x, t in got] == ["they are cheap.", "We build small houses."]


def test_neighbouring_sentences_with_a_short_pause_become_one_shot(job):
    got, _ = cuts_of(job, "c001_s001", "c001_s002", fillers=[], gap=0.45)
    assert [t for *_x, t in got] == ["We build small houses. Um, they are cheap."]
    got, _ = cuts_of(job, "c001_s001", {"sentence": "c001_s002", "zoom": 1.2}, fillers=[], gap=0.45)
    assert len(got) == 2  # another framing is another shot


def test_tail_stops_at_the_next_word_and_the_media_end(job):
    assert cuts_of(job, "c001_s001", tail=2)[0][0][1] == pytest.approx(3.0, abs=0.041)  # "Um," starts at 3.0
    assert cuts_of(job, "c001_s004", tail=5)[0][0][1] == 10.0


def test_tail_may_pass_the_trim_of_the_timeline_item(job):
    for name in ("sources.json", "transcript.json"):
        data = json.loads((job / name).read_text("utf-8"))
        data["sources"][0]["window"] = [0.0, 7.4]
        kit.write_json(job / name, data)
    assert cuts_of(job, "c001_s003")[0][-1][1] == pytest.approx(7.92)
    assert cuts_of(job, "c001_s003", "c002_s001")[0][1][1] == pytest.approx(7.4)  # not the last clip


def test_short_fragment_rejoins_its_neighbour_or_warns(job):
    got, warnings = cuts_of(job, {"sentence": "c001_s001", "drop_words": [0, 1, 3]}, "c002_s001")
    assert got[0][2] == "small" and "Very short shot kept" in warnings[0]
    got, warnings = cuts_of(job, "c001_s003", {"sentence": "c001_s004"}, gap=0.01)
    # every word is its own shot with this gap; the ones under half a second go back to their neighbour
    assert [t for *_x, t in got] == ["You can", "live", "there forever.", "Yes!"] and warnings == []


def test_a_new_framing_in_running_speech_repeats_no_frames(job):
    got, _ = cuts_of(job, {"sentence": "c001_s001", "drop_words": [2, 3]},
                     {"sentence": "c001_s001", "drop_words": [0, 1], "zoom": 1.3})
    assert got[0][1] == got[1][0] == pytest.approx(1.72)


def test_fixed_ranges(job):
    got, warnings = cuts_of(job, {"source": "c001", "in": 1.0, "out": 2.0}, {"source": "c002", "in": 8.0, "out": 8.2},
                            {"source": "c002", "in": 7.9, "out": 9.96})
    assert got == [(1.0, 2.0, "We build small"), (7.88, 9.96, "Yes!")]  # no tail on a range the plan fixed
    assert "without words left out" in warnings[0]


def test_nothing_left(job):
    with pytest.raises(kit.KitError, match="Nothing is left"):
        cuts_of(job, {"sentence": "c001_s004", "drop_words": [0]})


def test_plan_errors_are_reported_together(job):
    plan(job, "c009_s001", {"sentence": "c001_s004", "drop_words": [1]}, {"source": "c001", "in": 5, "out": 4},
         {"source": "c001", "in": 5, "out": 60}, {"source": "c001", "in": 5}, {"sentence": "c001_s001", "zom": 2}, 7,
         name=" ", size=[1080], tail="long", speed=2)
    with pytest.raises(kit.KitError) as err:
        reel.prepare(job)
    for part in ('"name" must be', '"size" must be', '"tail" must be', '"speed" is not a known field'):
        assert part in str(err.value)
    plan(job, "c009_s001", {"sentence": "c001_s004", "drop_words": [1]}, {"source": "c001", "in": 5, "out": 4},
         {"source": "c001", "in": 5, "out": 60}, {"source": "c001", "in": 5}, {"sentence": "c001_s001", "zom": 2}, 7,
         captions={"track": 1}, sfx=[{"file": "nope.wav", "at": 0}])
    with pytest.raises(kit.KitError) as err:
        reel.prepare(job)
    for part in ("no sentence c009_s001", "drop_words goes from 0 to 0", "Cut 3: in must", "10.00 seconds long",
                 'Cut 5: "out" is missing', '"zom" is not', "Cut 7 must be an object", '"track" must be',
                 "nope.wav does not exist"):
        assert part in str(err.value)


def test_sound_after_the_end_is_refused(job):
    plan(job, "c001_s001", sfx=[{"file": "hit.wav", "at": 60}])
    with pytest.raises(kit.KitError, match="after the end"):
        reel.prepare(job)


# --- captions

def T(text, step=0.3, start=0.0, source=0.0, path="a"):
    return [{"w": w, "t0": start + i * step, "t1": start + (i + 1) * step, "path": path,
             "s0": source + i * step, "s1": source + (i + 1) * step} for i, w in enumerate(text.split())]


def grouped(words, max_chars=22):
    return [reel._join(g) for g in reel.group_words(words, max_chars)]


def test_captions_break_on_length_punctuation_and_pause():
    assert grouped(T("we never thought this would work. So we tried again")) == [
        "we never thought this", "would work.", "So we tried again"]
    assert grouped(T("one two") + T("three four", start=2, source=2)) == ["one two", "three four"]


def test_no_one_word_captions():
    assert grouped(T("Yes, we can do it")) == ["Yes, we can do it"]
    assert grouped(T("they really do like it here"), 23) == ["they really do like", "it here"]  # borrowed
    assert grouped(T("I am. Extraordinarily")) == ["I am. Extraordinarily"]
    assert grouped(T("unbelievable circumstances"), 14) == ["unbelievable", "circumstances"]  # nothing fits


def test_captions_never_cross_a_source_jump():
    a = T("one two")
    for b in (T("three", start=0.6, source=5), T("three", start=0.6, source=0.6, path="b"),
              T("three", start=0.6, source=-3)):
        assert grouped(a + b) == ["one two", "three"]
    # a removed filler is no jump for the reader
    assert grouped(a + T("three", start=0.6, source=0.9)) == ["one two three"]


def test_caption_times_text_and_fix(job):
    plan(job, "c001_s001", "c001_s003", captions={"max_chars": 14, "fix": {"We build": "We bild..", "gone": "x"}})
    p, cuts, _w, fps = reel.prepare(job)
    got, warnings = reel.make_captions(cuts, kit.layout(cuts, fps), fps, p["captions"])
    assert [c["text"] for c in got] == ["We bild..", "small houses.", "You can live", "there forever."]
    assert all(a["end"] <= b["start"] for a, b in zip(got, got[1:]))
    assert got[-1]["end"] <= kit.layout(cuts, fps)[-1][1]
    assert len(warnings) == 1 and '"gone"' in warnings[0]


def test_srt():
    assert reel.srt([{"text": "Å..", "start": 0, "end": 30}], 25.0) == "1\n00:00:00,000 --> 00:00:01,200\nÅ..\n\n"
    assert "01:01:01,040" in reel.srt([{"text": "x", "start": (3661 * 25) + 1, "end": 10 ** 6}], 25.0)


def test_check_writes_srt_without_resolve(job, capsys, monkeypatch):
    monkeypatch.setattr(kit, "_scriptapp", lambda: pytest.fail("check must not touch Resolve"))
    plan(job, "c001_s001", {"sentence": "c001_s003", "zoom": 1.2, "tilt": 90}, size=[1080, 1920])
    assert kit.run("t", reel.add_commands, ["check", "--job", str(job)]) == 0
    out = capsys.readouterr().out
    assert "zoom 1.2 pan 0 tilt 90" in out and "1080x1920" in out and "3 clips" in out
    assert "We build small houses." in (job / "captions.srt").read_text("utf-8")


# --- build

@pytest.fixture
def project(job, monkeypatch):
    p = FakeProject([FakeClip("u1", "a.mov", job / "a.mov", frames=250), FakeClip("u2", "b.mov", job / "b.mov"),
                     FakeClip("t1", "Caption", "", fps="", kind="Fusion Title")])
    p.user_timeline()
    monkeypatch.setattr(kit, "_scriptapp", lambda: FakeResolve(p))
    monkeypatch.setattr(reel, "_pcm", lambda path, *seek: bytes(192000 // 2))  # half a second
    monkeypatch.setattr(reel, "loudness", lambda pcm: (-20.0, -10.0))
    return p


def build(job):
    return kit.run("t", reel.add_commands, ["build", "--job", str(job)])


def layout_of(tl, kind, track):
    return [(i.GetStart() - tl.start_frame, i.GetDuration()) for i in tl.GetItemListInTrack(kind, track)]


def test_build_with_framing_captions_and_sounds(job, project, capsys):
    mine = project.current
    plan(job, "c001_s001", {"sentence": "c001_s003", "zoom": 1.3, "pan": -40, "tilt": 120}, size=[1080, 1920],
         captions={"template": "Caption"}, sfx=[{"file": "hit.wav", "at": 1.2}, {"file": "hit.wav", "at": 0.8}])
    assert build(job) == 0
    tl = project.timelines[-1]
    assert tl.name == "reel_v1" and project.current is mine and project.deleted == []
    shots = tl.GetItemListInTrack("video", 1)
    assert "ZoomX" not in shots[0].props
    assert [shots[1].props[k] for k in ("ZoomX", "ZoomY", "Pan", "Tilt")] == [1.3, 1.3, -40, 120]
    texts = [i.comp.tools[0].text for i in tl.GetItemListInTrack("video", 2)]
    assert texts == re.findall(r"^\d\d:.*\n(.*)$", (job / "captions.srt").read_text("utf-8"), re.M)
    # the second sound starts while the first still plays, so it goes one track up
    assert layout_of(tl, "audio", 2) == [(20, 13)] and layout_of(tl, "audio", 3) == [(30, 13)]
    sound = tl.GetItemListInTrack("audio", 2)[0]
    assert sound.props["AudioVolume"] == -26.0 and sound.fades == {"FadeIn": 1, "FadeOut": 1}
    assert len(project.pool.root.subs[0].clips) == 1  # imported once, into our bin
    assert "Built the timeline reel_v1" in capsys.readouterr().out


def test_sound_is_cut_at_the_end_of_the_reel(job, project):
    plan(job, "c001_s001", sfx=[{"file": "hit.wav", "at": 2.0}])
    assert build(job) == 0
    end = project.timelines[-1].GetItemListInTrack("video", 1)[-1].GetEnd() - 108000
    assert layout_of(project.timelines[-1], "audio", 2) == [(50, end - 50)] and end < 63


def test_short_template_probe_is_the_only_thing_deleted(job, project):
    project.short_titles, project.drop_first_text = 1, True
    plan(job, "c001_s001", "c001_s003", captions={"template": "Caption", "track": 3})
    assert build(job) == 0
    tl = project.timelines[-1]
    items = tl.GetItemListInTrack("video", 3)
    assert len(project.deleted) == 1 and project.deleted[0] not in items
    assert all(i.comp.tools[0].text != "TEMPLATE" for i in items)
    assert layout_of(tl, "video", 3)[0][0] == 2  # "We" starts 0.08 s into the first shot


def test_probe_is_not_deleted_after_the_user_switched_timelines(job, project, monkeypatch, capsys):
    project.short_titles, mine = 1, project.current
    real = reel._append_title

    def append_then_switch(*args):
        item = real(*args)
        project.current = mine
        return item
    monkeypatch.setattr(reel, "_append_title", append_then_switch)
    plan(job, "c001_s001", captions={"template": "Caption"})
    assert build(job) == 1
    assert "not the open one" in capsys.readouterr().err and project.deleted == []


@pytest.mark.parametrize("switch, value, message", [
    ("title_offset", 1, 'caption "We build small houses." is at frame'),
    ("text_tools", 2, "has 2 Text+ tools"),
    ("refuse_property", "AudioVolume", "did not take AudioVolume"),
    ("refuse_property", "Tilt", "did not take Tilt"),
])
def test_failed_extras_mark_the_timeline_failed(job, project, capsys, switch, value, message):
    setattr(project, switch, value)
    plan(job, {"sentence": "c001_s001", "tilt": 50, "zoom": 1.1}, captions={"template": "Caption"},
         sfx=[{"file": "hit.wav", "at": 0}])
    assert build(job) == 1
    assert message in capsys.readouterr().err
    assert [t.name for t in project.timelines] == ["My edit", "reel_v1_FAILED"]


def test_missing_template_or_silent_sound_builds_nothing(job, project, capsys, monkeypatch):
    plan(job, "c001_s001", captions={"template": "Nope"})
    assert build(job) == 1
    assert '"Caption"' in capsys.readouterr().err
    monkeypatch.setattr(reel, "loudness", lambda pcm: (-20.0, -120.7))
    plan(job, "c001_s001", sfx=[{"file": "hit.wav", "at": 0}])
    assert build(job) == 1
    assert "silent" in capsys.readouterr().err
    assert [t.name for t in project.timelines] == ["My edit"] and project.pool.root.subs == []


# --- loudness

def test_sfx_gain_puts_the_sound_under_the_voice():
    assert reel.sfx_gain(-20.0, -10.0) == -26.0
    assert reel.sfx_gain(-14.0, -45.5) == 15.5
    assert reel.sfx_gain(-14.0, -80.0) == 30.0  # Resolve allows no more


def test_loudness_reads_the_ffmpeg_report(monkeypatch):
    report = ("t: 0.4 TARGET:-23 LUFS    M: -31.2 S:-120.7     I: -31.2 LUFS\n"
              "t: 0.5 TARGET:-23 LUFS    M: -18.4 S:-120.7     I: -20.0 LUFS\n"
              "Summary:\n  Integrated loudness:\n    I:         -19.6 LUFS\n    Threshold: -29.6 LUFS\n")
    done = kit.subprocess.CompletedProcess([], 0, b"", report)
    monkeypatch.setattr(kit, "run_tool", lambda cmd, stdin: done)
    assert reel.loudness(b"") == (-19.6, -18.4)
    done.stderr = "no such filter"
    with pytest.raises(kit.KitError, match="no such filter"):
        reel.loudness(b"")
