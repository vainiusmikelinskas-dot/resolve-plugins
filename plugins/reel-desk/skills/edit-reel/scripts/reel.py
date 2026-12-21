"""reel-desk: turn plan.json into a captioned reel on a new DaVinci Resolve timeline.

Commands: doctor, read, transcribe (resolve_kit.py), check and build. Times are seconds, frames are whole frames,
out points are exclusive.
"""
from __future__ import annotations

import math
import os
import re
import sys
import unicodedata
from pathlib import Path

import resolve_kit as kit
from resolve_kit import KitError

FILLERS = ["um", "umm", "uh", "uhm", "erm", "eh", "ehm", "öh", "öhm", "mm", "mmm", "hm", "hmm"]
PAD_IN, PAD_OUT = 0.08, 0.20  # seconds kept around the words; whisper ends words a little early
EDGE = 0.03                   # never closer than this to a word that is not in the cut
MIN_FRAGMENT = 0.5            # a shorter shot looks like a camera flash
REJOIN_PAUSE = 1.0            # a short fragment may bring back a pause up to this long
CAPTION_PAUSE = 0.6           # a longer pause starts a new caption
CAPTION_HOLD = 1.2            # a caption stays at most this long after its last word
SFX_UNDER_VOICE = 16          # LU


# ---------------------------------------------------------------- plan.json

def _number(low, high):
    return lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and low <= v <= high


def _whole(low, high):
    return lambda v: isinstance(v, int) and not isinstance(v, bool) and low <= v <= high


def _text(v) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _list_of(test, minimum=0):
    return lambda v: isinstance(v, list) and len(v) >= minimum and all(test(x) for x in v)


PLAN_FIELDS = {  # field: (test, what it must be)
    "name": (_text, "a name for the timeline"),
    "size": (lambda v: v is None or _list_of(_whole(16, 16384))(v) and len(v) == 2,
             "[width, height] in pixels, or null for the project size"),
    "cuts": (_list_of(lambda _c: True, 1), "a list with at least one cut"),
    "tail": (_number(0, 5), "seconds, 0 to 5"),
    "gap": (_number(0, 10), "seconds, 0 to 10"),
    "fillers": (_list_of(_text), "a list of words"),
    "captions": (lambda v: isinstance(v, dict), "an object"),
    "sfx": (_list_of(lambda _s: True), "a list"),
}
LOOK_FIELDS = {"zoom": (_number(0.1, 10), "a number, 1.0 is unchanged"),
               "pan": (_number(-16384, 16384), "a number of pixels"),
               "tilt": (_number(-16384, 16384), "a number of pixels")}
SENTENCE_FIELDS = {"sentence": (_text, "a sentence id"),
                   "drop_words": (_list_of(_whole(0, 999)), "a list of word indexes, the first word is 0"),
                   **LOOK_FIELDS}
RANGE_FIELDS = {"source": (_text, "a source id"), "in": (_number(0, 1e6), "seconds"),
                "out": (_number(0, 1e6), "seconds"), **LOOK_FIELDS}
CAPTION_FIELDS = {
    "template": (lambda v: v is None or _text(v), "the name of a Fusion Title in the media pool, or null"),
    "max_chars": (_whole(5, 200), "a whole number, 5 to 200"),
    "track": (_whole(2, 50), "a video track number, 2 or higher"),
    "fix": (lambda v: isinstance(v, dict) and all(map(_text, v.values())), 'an object: "original text": "new text"'),
}
SFX_FIELDS = {"file": (_text, "the path of a sound file"), "at": (_number(0, 1e6), "seconds")}


def _check(errors: list, where: str, item, fields: dict, required=()) -> bool:
    if not isinstance(item, dict):
        errors.append(f"{where} must be an object ({{...}}).")
        return False
    before = len(errors)
    errors += [f'{where}: "{k}" is missing.' for k in required if k not in item]
    for k, v in item.items():
        if k not in fields:
            errors.append(f'{where}: "{k}" is not a known field. Known fields: {", ".join(fields)}.')
        elif not fields[k][0](v):
            errors.append(f'{where}: "{k}" must be {fields[k][1]}.')
    return len(errors) == before


def load_plan(job, sources: list[dict], sentences: list[dict]) -> dict:
    """plan.json with defaults filled in. Every problem is reported at once."""
    plan = kit.read_json(Path(job) / "plan.json", "Write the plan first; the skill describes its format.")
    errors: list[str] = []
    if _check(errors, "plan.json", plan, PLAN_FIELDS, ("name", "cuts")):
        by_source, by_sentence = {s["id"]: s for s in sources}, {s["id"]: s for s in sentences}
        for i, c in enumerate(plan["cuts"], 1):
            where = f"Cut {i}"
            if isinstance(c, dict) and "sentence" in c:
                if _check(errors, where, c, SENTENCE_FIELDS):
                    sentence = by_sentence.get(c["sentence"])
                    if not sentence:
                        errors.append(f"{where}: there is no sentence {c['sentence']} in transcript.txt.")
                    elif max(c.get("drop_words") or [0]) >= sentence["count"]:
                        errors.append(f"{where}: {c['sentence']} has {sentence['count']} words, so drop_words goes "
                                      f"from 0 to {sentence['count'] - 1}.")
            elif _check(errors, where, c, RANGE_FIELDS, ("source", "in", "out")):
                src = by_source.get(c["source"])
                if not src:
                    errors.append(f"{where}: there is no source {c['source']} in sources.json.")
                elif not c["in"] < c["out"] <= src["frames"] / src["fps"] + 0.05:
                    errors.append(f"{where}: in must come before out, and {src['name']} is "
                                  f"{src['frames'] / src['fps']:.2f} seconds long.")
        _check(errors, "captions", plan.get("captions", {}), CAPTION_FIELDS)
        for i, s in enumerate(plan.get("sfx", []), 1):
            if _check(errors, f"Sound {i}", s, SFX_FIELDS, ("file", "at")) and not (Path(job) / s["file"]).is_file():
                errors.append(f"Sound {i}: the file {s['file']} does not exist.")
    if errors:
        raise KitError("plan.json needs fixing:\n  " + "\n  ".join(errors))
    return {"size": None, "tail": 0.5, "gap": 0.35, "fillers": FILLERS, "sfx": [], **plan,
            "captions": {"template": None, "max_chars": 22, "track": 2, "fix": {}, **plan.get("captions", {})}}


# ---------------------------------------------------------------- cuts

def _norm(word: str) -> str:
    return re.sub(r"[^\w]+", "", unicodedata.normalize("NFC", word).lower())


def plan_cuts(plan: dict, sources: list[dict], transcript: dict) -> tuple[list[dict], list[str]]:
    """The cuts of the plan as source frames, plus warnings.

    A "run" is a stretch of words without a cut in it (first/last index into the words of the file), or the fixed
    in/out range the plan gave.
    """
    by_source = {s["id"]: s for s in sources}
    by_sentence = {s["id"]: s for s in transcript["sentences"]}
    fillers = {_norm(f) for f in plan["fillers"]}
    runs, warnings = [], []

    def words_of(run) -> list[dict]:
        return transcript["words"][by_source[run["source"]]["path"]]

    def joins(a: dict, b: dict, pause: float) -> bool:
        """b continues a in the source: no word was left out between them and the pause is short."""
        if "first" not in a or "first" not in b or (a["source"], a["look"]) != (b["source"], b["look"]):
            return False
        words = words_of(a)
        return a["last"] + 1 == b["first"] and words[b["first"]]["s"] - words[a["last"]]["e"] <= pause

    def seconds(k: int) -> tuple[float, float]:
        """Source in/out of runs[k]. Whole words are always kept; padding never reaches a word that was cut."""
        run = runs[k]
        if "first" not in run:
            return run["in"], run["out"]
        src, words = by_source[run["source"]], words_of(run)
        first, last = words[run["first"]], words[run["last"]]
        a, b = first["s"] - PAD_IN, last["e"] + PAD_OUT
        window_in, limit = src["window"]
        if k == len(runs) - 1:  # the last clip breathes out, also past the trim of the timeline item
            b, limit = last["e"] + plan["tail"], src["frames"] / src["fps"]
        if run["first"] > 0:
            a = min(max(a, words[run["first"] - 1]["e"] + EDGE), first["s"])
        if run["last"] + 1 < len(words):
            b = max(min(b, words[run["last"] + 1]["s"] - EDGE), last["e"])
        return max(a, window_in, 0.0), min(b, limit)

    for c in plan["cuts"]:
        look = (c.get("zoom", 1.0), c.get("pan", 0), c.get("tilt", 0))
        if "sentence" not in c:
            runs.append({"source": c["source"], "look": look, "in": c["in"], "out": c["out"]})
            continue
        sentence = by_sentence[c["sentence"]]
        first, words = sentence["first"], words_of(sentence)
        dropped = {first + i for i in c.get("drop_words", [])}
        keep = [i for i in range(first, first + sentence["count"])
                if i not in dropped and _norm(words[i]["w"]) not in fillers]
        if not keep:
            warnings.append(f"{c['sentence']} has no words left, so it was skipped.")
        for i in keep:
            run = {"source": sentence["source"], "look": look, "first": i, "last": i}
            if runs and joins(runs[-1], run, plan["gap"]):
                runs[-1]["last"] = i
            else:
                runs.append(run)

    k = 0
    while k < len(runs):
        a, b = seconds(k)
        if b - a >= MIN_FRAGMENT:
            k += 1
            continue
        pairs = [j for j in (k - 1, k) if 0 <= j < len(runs) - 1 and joins(runs[j], runs[j + 1], REJOIN_PAUSE)]
        if pairs:  # across the shorter pause
            pair = min(pairs, key=lambda j: words_of(runs[j])[runs[j + 1]["first"]]["s"]
                       - words_of(runs[j])[runs[j]["last"]]["e"])
            runs[pair:pair + 2] = [{**runs[pair], "last": runs[pair + 1]["last"]}]
            k = pair
            continue
        text = " ".join(w["w"] for w in _run_words(runs[k], words_of(runs[k])))
        where = f"{b - a:.2f} s from {runs[k]['source']} at {a:.2f} s"
        if text:
            warnings.append(f'Very short shot kept: {where}, "{text}". It may look like a flash.')
            k += 1
        else:
            warnings.append(f"Very short shot without words left out: {where}.")
            del runs[k]
    if not runs:
        raise KitError("Nothing is left to cut. " + " ".join(warnings))

    cuts = []
    for k, run in enumerate(runs):
        src = by_source[run["source"]]
        a, b = kit.to_src_frames(*seconds(k), src["fps"])
        b = min(b, src["frames"])
        before = runs[k - 1] if k else run
        if before["source"] == run["source"] and before.get("last", -9) + 1 == run.get("first"):
            a = max(a, cuts[-1]["out"])  # speech runs on over the cut: the padding must not repeat frames
        cuts.append({"source": src["id"], "path": src["path"], "pool_id": src["pool_id"], "fps": src["fps"],
                     "in": min(a, b - 1), "out": b, "look": run["look"], "words": _run_words(run, words_of(run))})
    return cuts, warnings


def _run_words(run: dict, words: list[dict]) -> list[dict]:
    if "first" in run:
        return words[run["first"]:run["last"] + 1]
    return [w for w in words if run["in"] <= (w["s"] + w["e"]) / 2 <= run["out"]]


# ---------------------------------------------------------------- captions

def _timeline_words(cuts: list[dict], spans: list[tuple], fps: float) -> list[dict]:
    """Every word with its place on the timeline (t0, t1), clipped to its cut, and in the source (s0, s1)."""
    out = []
    for cut, (a, b) in zip(cuts, spans):
        shift = a / fps - cut["in"] / cut["fps"]
        for w in cut["words"]:
            t0, t1 = max(a / fps, w["s"] + shift), min(b / fps, w["e"] + shift)
            if t1 > t0:
                out.append({"w": unicodedata.normalize("NFC", w["w"]), "t0": t0, "t1": t1,
                            "path": cut["path"], "s0": w["s"], "s1": w["e"]})
    return out


def _jump(a: dict, b: dict) -> bool:
    """b does not follow a in the source: another file, backwards, or a longer stretch was cut out."""
    return a["path"] != b["path"] or not -0.1 < b["s0"] - a["s1"] < CAPTION_PAUSE


def _join(words: list[dict]) -> str:
    return " ".join(w["w"] for w in words)


def group_words(words: list[dict], max_chars: int) -> list[list[dict]]:
    groups: list[list[dict]] = []
    for w in words:
        last = groups[-1][-1] if groups else None
        if (last is None or len(_join(groups[-1] + [w])) > max_chars or _jump(last, w)
                or w["t0"] - last["t1"] >= CAPTION_PAUSE or last["w"].endswith((".", "!", "?", ",", ":", ";"))):
            groups.append([])
        groups[-1].append(w)

    k = 0
    while k < len(groups):  # no one-word captions: merge into a neighbour, or borrow a word from the one before
        if len(groups[k]) == 1:
            fits = [j for j in (k - 1, k) if 0 <= j < len(groups) - 1 and not _jump(groups[j][-1], groups[j + 1][0])
                    and len(_join(groups[j] + groups[j + 1])) <= max_chars]
            if fits:  # rather not across the end of a sentence, then across the shortest pause
                j = min(fits, key=lambda j: (groups[j][-1]["w"].endswith((".", "!", "?")),
                                             groups[j + 1][0]["t0"] - groups[j][-1]["t1"]))
                groups[j:j + 2] = [groups[j] + groups[j + 1]]
                k = j
            elif k and len(groups[k - 1]) > 2:
                word = groups[k - 1][-1]
                if not _jump(word, groups[k][0]) and not word["w"].endswith((".", "!", "?")) \
                        and len(_join([word] + groups[k])) <= max_chars:
                    groups[k].insert(0, groups[k - 1].pop())
        k += 1
    return groups


def make_captions(cuts: list[dict], spans: list[tuple], fps: float, cfg: dict) -> tuple[list[dict], list[str]]:
    """[{"text", "start", "end"}] in timeline frames, never overlapping, plus warnings."""
    groups = group_words(_timeline_words(cuts, spans, fps), cfg["max_chars"])
    fix = {unicodedata.normalize("NFC", k): v for k, v in cfg["fix"].items()}
    end_frame, out, used = spans[-1][1], [], set()
    for k, g in enumerate(groups):
        limit = groups[k + 1][0]["t0"] if k + 1 < len(groups) else end_frame / fps
        start = max(round(g[0]["t0"] * fps), out[-1]["end"] if out else 0)
        end = min(max(round(min(limit, g[-1]["t1"] + CAPTION_HOLD) * fps), start + 1), end_frame)
        text = _join(g)
        used.add(text)
        if end > start:
            out.append({"text": fix.get(text, text), "start": start, "end": end})
    return out, [f'captions.fix: there is no caption "{k}", so that fix was not used.' for k in fix if k not in used]


def srt(captions: list[dict], fps: float) -> str:
    def stamp(frame: int) -> str:
        ms = round(frame / fps * 1000)
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
    return "".join(f"{i}\n{stamp(c['start'])} --> {stamp(c['end'])}\n{c['text']}\n\n"
                   for i, c in enumerate(captions, 1))


def find_template(project, name: str):
    titles = [c for c in kit.pool_clips(project) if c.GetClipProperty("Type") == "Fusion Title"]
    clip = next((c for c in titles if c.GetName() == name), None)
    if clip is None:
        found = ", ".join(sorted({f'"{c.GetName()}"' for c in titles})) or "none"
        raise KitError(f'There is no Fusion Title called "{name}" in the media pool (found: {found}). Style one Text+ '
                       f'caption in Resolve, drag it from the timeline into a bin and rename it "{name}", or set '
                       "captions.template to null to get only the .srt file. Nothing was built.")
    return clip


def _append_title(project, tl, template, start: int, frames: int, track: int):
    got = kit.append(project, tl, [{"mediaPoolItem": template, "startFrame": 0, "endFrame": frames,
                                    "recordFrame": start, "trackIndex": track}])
    if not got:
        raise KitError(f"Resolve did not place a caption at timeline frame {start}")
    return got[0]


def _textplus(item):
    comp = item.GetFusionCompByIndex(1)
    tools = list((comp.GetToolList(False, "TextPlus") or {}).values()) if comp else []
    if len(tools) != 1:
        raise KitError(f"the caption template has {len(tools)} Text+ tools, it must have exactly one")
    return tools[0]


def _set_text(tool, text: str) -> None:
    for _ in range(2):  # a new comp can drop the first SetInput
        tool.SetInput("StyledText", text)
        if tool.GetInput("StyledText") == text:
            return
    raise KitError(f'Resolve did not take the caption text "{text}"')


def place_captions(project, tl, template, captions: list[dict], track: int) -> None:
    base, extra = tl.GetStartFrame(), 0
    while tl.GetTrackCount("video") < track:
        if not tl.AddTrack("video"):
            raise KitError(f"Resolve would not add video track {track}")
    for k, c in enumerate(captions):
        start, frames = base + c["start"], c["end"] - c["start"]
        item = _append_title(project, tl, template, start, frames + extra, track)
        if k == 0 and item.GetDuration() == frames - 1:
            # this template comes out a frame short: remove the probe, ask for one frame more from now on
            kit.require_open(project, tl)
            if not tl.DeleteClips([item]) or tl.GetItemListInTrack("video", track):
                raise KitError("Resolve would not remove the probe caption")
            extra = 1
            _append_title(project, tl, template, start, frames + extra, track)
    items = sorted(tl.GetItemListInTrack("video", track) or [], key=lambda it: it.GetStart())
    if len(items) != len(captions):
        raise KitError(f"there are {len(items)} captions on V{track}, expected {len(captions)}")
    for c, item in zip(captions, items):
        got = item.GetStart() - base, item.GetDuration()
        if got != (c["start"], c["end"] - c["start"]):
            raise KitError(f'caption "{c["text"]}" is at frame {got[0]} for {got[1]} frames, expected {c["start"]} '
                           f'for {c["end"] - c["start"]}')
        _set_text(_textplus(item), c["text"])


# ---------------------------------------------------------------- sound effects

def _pcm(path, *seek: str) -> bytes:
    """48 kHz stereo 16-bit samples of the file, empty when it has no audio."""
    proc = kit.run_tool(["ffmpeg", "-hide_banner", "-loglevel", "error", *seek, "-i", str(path), "-vn", "-ac", "2",
                         "-ar", "48000", "-f", "s16le", "-"])
    if proc.returncode and "does not contain any stream" not in proc.stderr:
        raise KitError(f"ffmpeg could not read the audio of {path}: {proc.stderr.strip()}")
    return proc.stdout


def loudness(pcm: bytes) -> tuple[float, float]:
    """(integrated LUFS, highest momentary LUFS). ffmpeg reports silence as about -70 and -120."""
    silence = bytes(192000 // 2)  # half a second on both sides, so sounds shorter than the 0.4 s window measure
    proc = kit.run_tool(["ffmpeg", "-hide_banner", "-nostats", "-f", "s16le", "-ar", "48000", "-ac", "2", "-i", "-",
                         "-af", "ebur128", "-f", "null", "-"], silence + pcm + silence)
    integrated = re.findall(r"\bI:\s*(-?[\d.]+) LUFS", proc.stderr)
    momentary = re.findall(r"\bM:\s*(-?[\d.]+)", proc.stderr)
    if proc.returncode or not integrated or not momentary:
        raise KitError(f"ffmpeg could not measure the loudness: {proc.stderr.strip()[-300:]}")
    return float(integrated[-1]), max(map(float, momentary))


def sfx_gain(voice: float, sound: float) -> float:
    """dB that puts the loudest moment of a sound SFX_UNDER_VOICE LU under the voice. Resolve allows up to +30."""
    return round(min(voice - SFX_UNDER_VOICE - sound, 30.0), 1)


def measure_sfx(sfx: list[dict], cuts: list[dict], job) -> list[dict]:
    """[{"path", "at", "seconds", "gain"}] sorted by time."""
    if not sfx:
        return []
    voice, _ = loudness(b"".join(_pcm(c["path"], "-ss", str(c["in"] / c["fps"]), "-t",
                                      str((c["out"] - c["in"]) / c["fps"])) for c in cuts))
    if voice <= -70:
        raise KitError("The voice in these cuts is silent or too short to measure, so the sound effects cannot be "
                       "set under it. Remove sfx from the plan. Nothing was built.")
    out = []
    for s in sorted(sfx, key=lambda s: s["at"]):
        path = os.path.abspath(Path(job) / s["file"])
        pcm = _pcm(path)
        _, peak = loudness(pcm)
        if peak <= -70:
            raise KitError(f"The sound {path} is silent. Nothing was built.")
        out.append({"path": path, "at": s["at"], "seconds": len(pcm) / 192000, "gain": sfx_gain(voice, peak)})
    return out


def place_sfx(project, tl, sounds: list[dict], end_frame: int, fps: float) -> None:
    """Audio-only items on the first audio track above every occupied one; overlapping sounds go one track up."""
    occupied = [t for t in range(1, tl.GetTrackCount("audio") + 1) if tl.GetItemListInTrack("audio", t)]
    first_track, base = max(occupied, default=0) + 1, tl.GetStartFrame()
    paths = ((clip, clip.GetClipProperty("File Path")) for clip in kit.pool_clips(project))
    known = {os.path.normcase(os.path.abspath(path)): clip for clip, path in paths if path}
    busy_until: list[int] = []
    for s in sounds:
        start = min(math.floor(s["at"] * fps + 0.5), end_frame - 1)
        frames = min(max(1, math.ceil(s["seconds"] * fps - 1e-6)), end_frame - start)
        lane = next((j for j, until in enumerate(busy_until) if until <= start), len(busy_until))
        busy_until[lane:lane + 1] = [start + frames]
        while tl.GetTrackCount("audio") < first_track + lane:
            if not tl.AddTrack("audio", "stereo"):
                raise KitError("Resolve would not add an audio track for the sounds")
        name, key = os.path.basename(s["path"]), os.path.normcase(s["path"])
        if key not in known:  # goes into the current bin, which is ours during a build
            got = project.GetMediaPool().ImportMedia([s["path"]])
            if not got:
                raise KitError(f"Resolve did not import the sound {name}")
            known[key] = got[0]
        clip = known[key]
        clip_fps = kit.normalise_fps(clip.GetClipProperty("FPS") or fps)  # sounds normally report the project rate
        same = kit.fps_equal(clip_fps, fps)
        n_src = frames if same else max(1, math.floor(frames / fps * clip_fps + 1e-6))
        got = kit.append(project, tl, [{"mediaPoolItem": clip, "startFrame": 0, "endFrame": n_src, "mediaType": 2,
                                        "recordFrame": base + start, "trackIndex": first_track + lane}])
        if not got:
            raise KitError(f"Resolve did not place the sound {name}")
        item, want = got[0], frames if same else kit.src_to_tl(n_src, clip_fps, fps)
        if item.GetStart() != base + start or not want - (not same) <= item.GetDuration() <= want:
            raise KitError(f"the sound {name} is at frame {item.GetStart() - base} for {item.GetDuration()} frames, "
                           f"expected {start} for {want}")
        _set_property(item, "AudioVolume", s["gain"], f"the sound {name}")
        set_fades = getattr(item, "SetFades", None)  # one frame against clicks; missing on older versions
        if set_fades and not set_fades({"FadeIn": 1, "FadeOut": 1}):
            raise KitError(f"Resolve did not take the fades of the sound {name}")
    count = sum(len(tl.GetItemListInTrack("audio", first_track + j) or []) for j in range(len(busy_until)))
    if count != len(sounds):
        raise KitError(f"there are {count} sounds on the timeline, expected {len(sounds)}")


# ---------------------------------------------------------------- check and build

def _set_property(item, key: str, value: float, what: str) -> None:
    item.SetProperty(key, float(value))
    got = item.GetProperty(key)
    if not isinstance(got, (int, float)) or abs(got - value) > 0.01:
        raise KitError(f"Resolve did not take {key} {value} for {what} (it reports {got})")


def _frame_shots(tl, cuts: list[dict]) -> None:
    items = sorted(tl.GetItemListInTrack("video", 1), key=lambda it: it.GetStart())
    for i, (item, c) in enumerate(zip(items, cuts), 1):
        if c["look"] != (1.0, 0, 0):
            zoom, pan, tilt = c["look"]
            for key, value in (("ZoomX", zoom), ("ZoomY", zoom), ("Pan", pan), ("Tilt", tilt)):
                _set_property(item, key, value, f"clip {i}")


def prepare(job) -> tuple[dict, list[dict], list[str], float]:
    """(plan, cuts, warnings, project fps) from the job folder. Never touches Resolve."""
    sources, transcript = kit.load_job(job)
    plan = load_plan(job, sources["sources"], transcript["sentences"])
    cuts, warnings = plan_cuts(plan, sources["sources"], transcript)
    fps = sources["project_fps"]
    total = kit.layout(cuts, fps)[-1][1] / fps
    late = [s["file"] for s in plan["sfx"] if s["at"] >= total]
    if late:
        raise KitError(f"These sounds start after the end of the reel ({total:.2f} s): {', '.join(late)}.")
    return plan, cuts, warnings, fps


def cmd_check(args) -> None:
    plan, cuts, warnings, fps = prepare(args.job)
    spans = kit.layout(cuts, fps)
    captions, more = make_captions(cuts, spans, fps, plan["captions"])
    print("CUTS (timeline start, length, source, source in-out)")
    for i, (c, (a, b)) in enumerate(zip(cuts, spans), 1):
        look = "" if c["look"] == (1.0, 0, 0) else "  zoom {:g} pan {:g} tilt {:g}".format(*c["look"])
        print(f"{i:3d}  {a / fps:7.2f}  {(b - a) / fps:5.2f} s  {c['source']}  {c['in'] / c['fps']:.2f}-"
              f"{c['out'] / c['fps']:.2f}{look}  {_join(c['words'])}")
    print("\nCAPTIONS (start-end, text)")
    for c in captions:
        print(f"{c['start'] / fps:7.2f}-{c['end'] / fps:.2f}  {c['text']}")
    for s in plan["sfx"]:
        print(f"\nSOUND {s['at']:.2f}  {s['file']}")
    for w in warnings + more:
        print(f"\nWARNING  {w}")
    kit.write_text(Path(args.job) / "captions.srt", srt(captions, fps))
    size = "{}x{}".format(*plan["size"]) if plan["size"] else "project size"
    print(f"\nTotal {spans[-1][1] / fps:.2f} s, {len(cuts)} clips, {len(captions)} captions, {size}, {fps:g} fps. "
          f"Wrote {Path(args.job) / 'captions.srt'}")


def cmd_build(args) -> None:
    plan, cuts, warnings, _fps = prepare(args.job)
    project = kit.current_project(kit.connect())
    cfg = plan["captions"]
    template = find_template(project, cfg["template"]) if cfg["template"] else None
    sounds = measure_sfx(plan["sfx"], cuts, args.job)
    captions: list[dict] = []

    def after(tl, spans, fps):
        made, more = make_captions(cuts, spans, fps, cfg)
        captions.extend(made)
        warnings.extend(more)
        _frame_shots(tl, cuts)
        if template and captions:
            place_captions(project, tl, template, captions, cfg["track"])
        if sounds:
            place_sfx(project, tl, sounds, spans[-1][1], fps)

    done = kit.build_timeline(project, plan["name"].strip(), cuts, plan["size"], after)
    kit.write_text(Path(args.job) / "captions.srt", srt(captions, done["fps"]))
    for s in sounds:
        print(f"SOUND    {os.path.basename(s['path'])} at {s['at']:.2f} s, {s['gain']:+.1f} dB")
    for w in warnings:
        print(f"WARNING  {w}")
    print(f"Built the timeline {done['name']}: {done['spans'][-1][1] / done['fps']:.2f} s, {len(cuts)} clips, "
          f"{len(captions)} captions {'on the timeline and ' if template else ''}in "
          f"{Path(args.job) / 'captions.srt'}. It is in the media pool bin {kit.BIN}.")


def add_commands(sub) -> None:
    kit.add_command(sub, "check", cmd_check, "show the cuts, captions and warnings of plan.json (no Resolve)")
    kit.add_command(sub, "build", cmd_build, "build plan.json as a new timeline in the open Resolve project")


if __name__ == "__main__":
    sys.exit(kit.run("Cut talking-head footage into a captioned reel in DaVinci Resolve.", add_commands))
