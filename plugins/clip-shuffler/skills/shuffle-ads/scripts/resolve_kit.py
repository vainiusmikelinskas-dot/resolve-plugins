"""Shared DaVinci Resolve helpers: connect, read sources, transcribe, build one new timeline.

The same file ships in every plugin of this repo. Source frames are 0-based offsets into the media and out
frames are exclusive. Timeline positions are absolute record frames. Times in the JSON files are seconds
into the media file.
"""
from __future__ import annotations

import argparse
import gc
import glob
import hashlib
import importlib.util
import json
import math
import os
import re
import shutil
import site
import subprocess
import sys
from pathlib import Path

BIN = "Claude Edits"  # media pool bin that holds the timelines and sounds these tools add


class KitError(RuntimeError):
    """A problem to show the user as plain text. exit_code is what the script exits with."""
    exit_code = 1


class ResolveNotReachable(KitError):
    exit_code = 2


# ---------------------------------------------------------------- files and command line

def read_json(path, missing: str) -> dict:
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise KitError(f"{path} does not exist. {missing}") from None
    except ValueError as exc:
        raise KitError(f"{path} is not valid JSON: {exc}. Fix the file and try again.") from exc
    if not isinstance(data, dict):
        raise KitError(f"{path} must hold one JSON object ({{...}}).")
    return data


def write_text(path, text: str) -> None:
    """Write through a temporary file, so an interrupted run never leaves half a file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def write_json(path, data) -> None:
    write_text(path, json.dumps(data, ensure_ascii=False, indent=1))


def load_job(job) -> tuple[dict, dict]:
    """(sources.json, transcript.json) of a job folder. Refuses a transcript made for other sources."""
    sources = read_json(Path(job) / "sources.json", "Run `read` first.")
    transcript = read_json(Path(job) / "transcript.json", "Run `transcribe` first.")
    if transcript.get("sources") != sources["sources"]:
        raise KitError("The sources changed after the transcript was made. Run `transcribe` again "
                       "(files that were already transcribed are not done twice).")
    return sources, transcript


def add_command(sub, name: str, func, help: str) -> argparse.ArgumentParser:
    p = sub.add_parser(name, help=help)
    p.add_argument("--job", required=name != "doctor", metavar="DIR", help="job folder that holds the JSON files")
    p.set_defaults(func=func)
    return p


def run(description: str, add_commands, argv=None) -> int:
    """Command line of a tool: doctor, read and transcribe plus what add_commands(subparsers) adds.
    A command returns its exit code, or None for success."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", line_buffering=True)  # Windows consoles default to a legacy code page
    parser = argparse.ArgumentParser(description=description)
    sub = parser.add_subparsers(dest="command", required=True)
    add_command(sub, "doctor", cmd_doctor, "check that Resolve, ffmpeg and faster-whisper can be used")
    p = add_command(sub, "read", cmd_read, "list the source clips of a timeline or bin in sources.json")
    where = p.add_mutually_exclusive_group()
    where.add_argument("--timeline", metavar="NAME", help="timeline to read (default: the open one)")
    where.add_argument("--bin", metavar="PATH", help="media pool bin to read instead, e.g. Master/Interviews")
    p.add_argument("--track", type=int, default=1, help="video track to read (default 1)")
    p = add_command(sub, "transcribe", cmd_transcribe, "transcribe the sources (does not need Resolve)")
    p.add_argument("--model", default="large-v3", help="faster-whisper model name or folder (default large-v3)")
    p.add_argument("--lang", help="language code such as en or sv (default: detect per file)")
    add_commands(sub)
    args = parser.parse_args(argv)
    try:
        return args.func(args) or 0
    except KitError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return exc.exit_code


# ---------------------------------------------------------------- frame math

COMMON_FPS = (23.976, 24.0, 25.0, 29.97, 30.0, 47.952, 48.0, 50.0, 59.94, 60.0, 119.88, 120.0)


def normalise_fps(value) -> float:
    try:
        fps = float(str(value).split()[0])  # Resolve also writes "29.97 DF"
    except (ValueError, IndexError) as exc:
        raise ValueError(f"not a frame rate: {value!r}") from exc
    if not fps > 0:
        raise ValueError(f"not a frame rate: {value!r}")
    return next((c for c in COMMON_FPS if abs(fps - c) < 0.01), round(fps, 3))


def fps_equal(a, b) -> bool:
    return abs(normalise_fps(a) - normalise_fps(b)) < 0.001


def to_src_frames(a_s: float, b_s: float, fps: float) -> tuple[int, int]:
    return math.floor(a_s * fps + 1e-6), math.ceil(b_s * fps - 1e-6)


def src_to_tl(n_src: int, src_fps, tl_fps) -> int:
    if fps_equal(src_fps, tl_fps):
        return int(n_src)
    return round(n_src * normalise_fps(tl_fps) / normalise_fps(src_fps))


def layout(cuts: list[dict], tl_fps, start_frame: int = 0) -> list[tuple[int, int]]:
    """Planned (start, end) timeline frames of cuts placed back to back."""
    out, rec = [], int(start_frame)
    for c in cuts:
        n = src_to_tl(c["out"] - c["in"], c["fps"], tl_fps)
        out.append((rec, rec + n))
        rec += n
    return out


# ---------------------------------------------------------------- connect

SCRIPT_PATHS = {  # platform: (RESOLVE_SCRIPT_API, RESOLVE_SCRIPT_LIB)
    "win32": (r"C:\ProgramData\Blackmagic Design\DaVinci Resolve\Support\Developer\Scripting",
              r"C:\Program Files\Blackmagic Design\DaVinci Resolve\fusionscript.dll"),
    "darwin": ("/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting",
               "/Applications/DaVinci Resolve/DaVinci Resolve.app/Contents/Libraries/Fusion/fusionscript.so"),
    "linux": ("/opt/resolve/Developer/Scripting", "/opt/resolve/libs/Fusion/fusionscript.so"),
}


def _scriptapp():
    api, lib = SCRIPT_PATHS.get(sys.platform, SCRIPT_PATHS["linux"])
    api = os.environ.setdefault("RESOLVE_SCRIPT_API", api)
    os.environ.setdefault("RESOLVE_SCRIPT_LIB", lib)
    modules = os.path.join(api, "Modules")
    if modules not in sys.path:
        sys.path.append(modules)
    import DaVinciResolveScript as dvr  # only importable on a machine with Resolve
    return dvr.scriptapp("Resolve")


def connect():
    """The running Resolve. Never launches it."""
    detail = ""
    try:
        resolve = _scriptapp()
        if resolve and resolve.GetProjectManager():
            return resolve
    except Exception as exc:  # noqa: BLE001 - any failure means the same thing to the user
        detail = f" Details: {exc!r}."
    raise ResolveNotReachable(
        "DaVinci Resolve cannot be reached. Either it is not running (start it and open your project), or "
        "scripting is off: in Resolve Studio set Preferences > System > General > External scripting using to "
        "Local, then restart Resolve. The free version does not allow external scripting." + detail)


def current_project(resolve):
    project = resolve.GetProjectManager().GetCurrentProject()
    if not project:
        raise KitError("No project is open in DaVinci Resolve. Open the project and try again.")
    return project


def project_fps(project) -> float:
    raw = project.GetSetting("timelineFrameRate")
    if not raw:  # a dead Resolve handle answers None
        raise KitError("DaVinci Resolve stopped responding. Check that it is still open, then try again.")
    return normalise_fps(raw)


def cmd_doctor(_args) -> int:
    code = 0
    try:
        resolve = connect()
        project = resolve.GetProjectManager().GetCurrentProject()
        name = f'project "{project.GetName()}"' if project else "no project open"
        print(f"OK       DaVinci Resolve {resolve.GetVersionString()}, {name}")
    except ResolveNotReachable as exc:
        print(f"MISSING  {exc}")
        code = exc.exit_code
    tools = [t for t in ("ffmpeg", "ffprobe") if not shutil.which(t)]
    if tools:
        print(f"MISSING  {' and '.join(tools)} not found on PATH. The plugin README explains the setup.")
    else:
        print("OK       ffmpeg")
    whisper = importlib.util.find_spec("faster_whisper")
    if whisper:
        print(f"OK       faster-whisper in {sys.executable}")
    else:
        print(f"MISSING  faster-whisper is not installed in {sys.executable}. If another Python has it, use that "
              "one for `transcribe`. Otherwise the plugin README explains the setup.")
    return code or (0 if whisper and not tools else 1)


# ---------------------------------------------------------------- read sources

def walk_folders(folder, prefix: str = ""):
    path = f"{prefix}/{folder.GetName()}" if prefix else folder.GetName()
    yield path, folder
    for sub in folder.GetSubFolderList() or []:
        yield from walk_folders(sub, path)


def list_timelines(project) -> list:
    return [project.GetTimelineByIndex(i) for i in range(1, project.GetTimelineCount() + 1)]


def _source(clip) -> tuple[dict | None, str]:
    """(source, "") for a usable video clip, else (None, why it is skipped)."""
    props = clip.GetClipProperty() or {}
    kind, path = props.get("Type") or "unknown item", props.get("File Path") or ""
    if "Video" not in kind:
        return None, f"it is a {kind}, not a video clip"
    if not os.path.isfile(path):
        return None, f"the media is offline or missing ({path or 'no file path'}); relink it in Resolve"
    try:
        fps, frames = normalise_fps(props.get("FPS")), int(float(props.get("Frames") or 0))
    except ValueError:
        fps, frames = 0, 0
    if not fps or frames < 2:
        return None, "Resolve reports no usable frame rate or length for it"
    return {"name": clip.GetName(), "path": path, "pool_id": clip.GetUniqueId(), "fps": fps, "frames": frames,
            "window": [0.0, frames / fps]}, ""


def item_source_range(item, src_fps, tl_fps) -> tuple[int, int]:
    """Source in/out frames of a timeline item: GetSourceStartFrame (source frames) plus the timeline duration
    converted to source frames. Without it, GetLeftOffset (timeline frames) is converted the same way."""
    ratio = 1 if fps_equal(src_fps, tl_fps) else normalise_fps(src_fps) / normalise_fps(tl_fps)
    getter = getattr(item, "GetSourceStartFrame", None)
    start = int(getter()) if getter else round(int(item.GetLeftOffset()) * ratio)
    return start, start + round(int(item.GetDuration()) * ratio)


def _timeline_source(item, tl_fps) -> tuple[dict | None, str]:
    clip = item.GetMediaPoolItem()
    if not clip:
        return None, "it is a title, generator or other item without media"
    src, why = _source(clip)
    if not src:
        return None, why
    get_speed = getattr(item, "GetSpeed", None)  # missing on older versions: treated as normal speed
    speed = ((get_speed() if get_speed else None) or {}).get("Percentage", 100.0)
    if abs(speed - 100.0) > 0.01:
        return None, f"its speed is changed ({speed:g}%), so words cannot be matched to frames"
    a, b = item_source_range(item, src["fps"], tl_fps)
    src["window"] = [a / src["fps"], b / src["fps"]]
    return src, ""


def read_sources(project, timeline: str | None = None, bin_path: str | None = None, track: int = 1) -> dict:
    """The content of sources.json: usable clips with ids c001.. in order, and what was skipped and why."""
    out = {"project": project.GetName(), "project_fps": project_fps(project)}
    if bin_path:
        folders = dict(walk_folders(project.GetMediaPool().GetRootFolder()))
        if bin_path not in folders:
            raise KitError(f'There is no bin "{bin_path}". Bins in this project: {", ".join(folders)}.')
        out["from"] = f"bin {bin_path}"
        found = [(c.GetName(), *_source(c)) for c in folders[bin_path].GetClipList() or []]
    else:
        if timeline:
            tl = next((t for t in list_timelines(project) if t.GetName() == timeline), None)
            if not tl:
                names = ", ".join(t.GetName() for t in list_timelines(project)) or "none"
                raise KitError(f'There is no timeline "{timeline}". Timelines in this project: {names}.')
        else:
            tl = project.GetCurrentTimeline()
            if not tl:
                raise KitError("No timeline is open. Open one in Resolve, or use --timeline NAME or --bin PATH.")
        out["from"] = f"timeline {tl.GetName()}, track V{track}"
        tl_fps = normalise_fps(tl.GetSetting("timelineFrameRate"))
        out["timeline_fps"] = tl_fps
        out["timeline_size"] = [int(tl.GetSetting(f"timelineResolution{side}")) for side in ("Width", "Height")]
        items = sorted(tl.GetItemListInTrack("video", track) or [], key=lambda it: it.GetStart())
        found = [(it.GetName(), *_timeline_source(it, tl_fps)) for it in items]
    usable = [src for _name, src, _why in found if src]
    out["sources"] = [{"id": f"c{i:03d}", **src} for i, src in enumerate(usable, 1)]
    out["skipped"] = [{"name": name, "reason": why} for name, src, why in found if not src]
    return out


def cmd_read(args) -> None:
    data = read_sources(current_project(connect()), args.timeline, args.bin, args.track)
    print(f"{data['project']}: {data['from']}")
    if "timeline_size" in data:
        print("Timeline size {}x{} at {:g} fps".format(*data["timeline_size"], data["timeline_fps"]))
    for s in data["sources"]:
        print(f"{s['id']}  {s['window'][0]:8.2f}-{s['window'][1]:.2f}s  {s['fps']:g} fps  {s['name']}")
    for s in data["skipped"]:
        print(f"SKIPPED  {s['name']}: {s['reason']}")
    if data.get("timeline_fps", data["project_fps"]) != data["project_fps"]:
        print(f"NOTE     New timelines take the project frame rate, {data['project_fps']:g} fps, not the "
              f"{data['timeline_fps']:g} fps of this timeline.")
    if not data["sources"]:
        raise KitError("No usable video clips were found. Nothing was written.")
    write_json(Path(args.job) / "sources.json", data)
    print(f"Wrote {Path(args.job) / 'sources.json'} ({len(data['sources'])} sources)")


# ---------------------------------------------------------------- transcribe

DEVICE_CHAIN = (("cuda", "float16"), ("cuda", "int8_float16"), ("cpu", "int8"))
_DEVICE_ERRORS = ("cuda", "cublas", "cudnn", "out of memory", "gpu", "float16", "compute type")
END_PUNCT = (".", "?", "!", "…")
CLOSERS = "\"»”’)]'"


def run_tool(cmd: list[str], stdin: bytes = b"") -> subprocess.CompletedProcess:
    """Run ffmpeg or ffprobe. stdout is bytes, stderr is text."""
    try:
        proc = subprocess.run(cmd, input=stdin, capture_output=True)
    except FileNotFoundError:
        raise KitError(f"{cmd[0]} was not found. The plugin README explains the setup.") from None
    proc.stderr = proc.stderr.decode("utf-8", "replace")
    return proc


def extract_wav(media, out) -> bool:
    """16 kHz mono wav for whisper. False when the file has no audio."""
    proc = run_tool(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(media),
                     "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(out)])
    if proc.returncode == 0:
        return True
    if "does not contain any stream" in proc.stderr:
        return False
    raise KitError(f"ffmpeg could not read the audio of {media}: {proc.stderr.strip()}")


class Whisper:
    """faster-whisper with word timestamps. Falls down DEVICE_CHAIN when a device fails, also mid-run."""

    def __init__(self, model: str, lang: str | None):
        for sp in site.getsitepackages():  # the nvidia wheels keep their DLLs here, off the DLL path
            for d in glob.glob(os.path.join(sp, "nvidia", "*", "bin")):
                if hasattr(os, "add_dll_directory"):
                    os.add_dll_directory(d)
                os.environ["PATH"] = d + os.pathsep + os.environ["PATH"]
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise KitError(f"faster-whisper cannot be used from this Python ({sys.executable}): {exc}. Run "
                           "`transcribe` with the Python that has it. The plugin README explains the setup.") from None
        self._load, self._name, self._lang = WhisperModel, model, lang
        self._chain, self._model, self._failure = list(DEVICE_CHAIN), None, ""

    def _next_device(self) -> None:
        self._model = None
        gc.collect()  # free the GPU memory of the model that failed
        while self._chain:
            device, ctype = self._chain.pop(0)
            try:
                self._model = self._load(self._name, device=device, compute_type=ctype)
            except Exception as exc:  # noqa: BLE001 - keep only the text, a traceback would pin GPU memory
                self._failure = str(exc)
                continue
            print(f"Whisper {self._name} runs on {device} ({ctype})")
            if device == "cpu":
                print(f"NOTE     The GPU cannot be used ({self._failure}), so this runs on the CPU and is much "
                      "slower. A smaller model such as --model small helps.")
            return
        raise KitError(f"Whisper could not run the model {self._name} on any device: {self._failure}")

    def words(self, wav) -> list[dict]:
        if self._model is None:
            self._next_device()
        while True:
            try:
                # without the silence filter a word before a pause can be timed right through that pause
                segments, _ = self._model.transcribe(str(wav), language=self._lang, word_timestamps=True,
                                                     vad_filter=True, vad_parameters={"min_silence_duration_ms": 500},
                                                     condition_on_previous_text=False, beam_size=5)
                return [{"w": w.word.strip(), "s": round(float(w.start), 3), "e": round(float(w.end), 3)}
                        for seg in segments for w in (seg.words or []) if w.word.strip()]
            except Exception as exc:  # noqa: BLE001 - only the text, as above
                self._failure = f"{type(exc).__name__}: {exc}"
            if not any(m in self._failure.lower() for m in _DEVICE_ERRORS):
                raise KitError(f"Whisper failed: {self._failure}")
            if "cannot be loaded" in self._failure:  # a CUDA library is missing: a second CUDA model would hang
                self._chain = [c for c in self._chain if c[0] != "cuda"]
            self._next_device()


def split_sentences(source_id: str, words: list[dict], window, max_pause: float = 0.8,
                    max_words: int = 40) -> list[dict]:
    """Sentences with stable ids from the words inside the window. words[first:first + count] are its words."""
    groups: list[list[int]] = []
    done = True
    for i, w in enumerate(words):
        if not window[0] <= (w["s"] + w["e"]) / 2 <= window[1]:
            done = True
            continue
        if done or w["s"] - words[i - 1]["e"] > max_pause:
            groups.append([])
        groups[-1].append(i)
        done = w["w"].rstrip(CLOSERS).endswith(END_PUNCT) or len(groups[-1]) >= max_words
    return [{"id": f"{source_id}_s{n:03d}", "source": source_id, "start": words[g[0]]["s"], "end": words[g[-1]]["e"],
             "text": " ".join(words[i]["w"] for i in g), "first": g[0], "count": len(g)}
            for n, g in enumerate(groups, 1)]


def transcribe_files(paths: list[str], cache_dir, model: str, lang: str | None) -> dict:
    """{path: words}. Every file is transcribed once and cached by path, size, date, model and language."""
    cache, out, todo = Path(cache_dir), {}, []
    for path in dict.fromkeys(paths):
        try:
            st = os.stat(path)
        except OSError as exc:
            raise KitError(f"The media file {path} cannot be read ({exc.strerror}). Relink it, then run `read` "
                           "again.") from None
        ident = f"{path}|{st.st_size}|{st.st_mtime_ns}|{model}|{lang}"
        saved = cache / (hashlib.sha1(ident.encode("utf-8")).hexdigest()[:20] + ".json")
        if saved.is_file():
            out[path] = read_json(saved, "")["words"]
        else:
            todo.append((path, saved))
    print(f"{len(out)} files already transcribed, {len(todo)} to do")
    whisper = Whisper(model, lang) if todo else None
    cache.mkdir(parents=True, exist_ok=True)
    for path, saved in todo:
        wav = saved.with_suffix(".wav")
        try:
            has_audio = extract_wav(path, wav)
            out[path] = whisper.words(wav) if has_audio else []
        finally:
            wav.unlink(missing_ok=True)
        write_json(saved, {"path": path, "words": out[path]})
        print(f"{Path(path).name}: " + (f"{len(out[path])} words" if has_audio else "no audio, so no words"))
    return out


def cmd_transcribe(args) -> None:
    job = Path(args.job)
    sources = read_json(job / "sources.json", "Run `read` first.")["sources"]
    words = transcribe_files([s["path"] for s in sources], job / "cache", args.model, args.lang)
    sentences = []
    for s in sources:
        got = split_sentences(s["id"], words[s["path"]], s["window"])
        if not got:
            print(f"NOTE     No speech found in {s['id']} {s['name']}")
        sentences += got
    write_json(job / "transcript.json", {"model": args.model, "lang": args.lang or "auto", "sources": sources,
                                         "sentences": sentences, "words": words})
    write_text(job / "transcript.txt",
               "".join(f"{s['id']} [{s['start']:.2f}-{s['end']:.2f}] {s['text']}\n" for s in sentences))
    print(f"Wrote {job / 'transcript.txt'} ({len(sentences)} sentences)")


# ---------------------------------------------------------------- build

def next_version(existing: list[str], name: str) -> str:
    pat = re.compile(rf"{re.escape(name)}_v(\d+)(_FAILED)?", re.IGNORECASE)
    used = [int(m.group(1)) for m in map(pat.fullmatch, existing) if m]
    return f"{name}_v{max(used, default=0) + 1}"


def pool_clips(project) -> list:
    return [clip for _path, folder in walk_folders(project.GetMediaPool().GetRootFolder())
            for clip in folder.GetClipList() or []]


def _check_cuts(project, cuts: list[dict]) -> dict:
    """Everything that can be checked before a timeline exists. Returns the media pool clips by id."""
    if not cuts:
        raise KitError("There are no cuts to build. Nothing was built.")
    clips = {clip.GetUniqueId(): clip for clip in pool_clips(project)}
    for i, c in enumerate(cuts, 1):
        clip = clips.get(c["pool_id"])
        if not clip:
            raise KitError(f"Cut {i} uses a clip that is not in the media pool of the open project. Open the right "
                           "project, or run `read` again. Nothing was built.")
        kind = str(clip.GetClipProperty("Type") or "")
        if "Video" not in kind:  # stills too: AppendToTimeline ignores in/out points for them
            raise KitError(f"Cut {i} uses {clip.GetName()}, which is a {kind}, not a video clip. Nothing was built.")
        frames = int(float(clip.GetClipProperty("Frames") or 0))
        if not 0 <= c["in"] < c["out"] <= frames:
            raise KitError(f"Cut {i} asks for frames {c['in']}-{c['out']} of {clip.GetName()}, which has {frames} "
                           "frames. Nothing was built.")
    return clips


def _edits_bin(pool):
    root = pool.GetRootFolder()
    folder = next((f for f in root.GetSubFolderList() or [] if f.GetName() == BIN), None)
    folder = folder or pool.AddSubFolder(root, BIN)
    if not folder:
        raise KitError(f"Resolve would not create the media pool bin {BIN}. Nothing was built.")
    return folder


def _set_size(tl, size) -> None:
    width, height = size
    # useCustomSettings must come first, or the timeline keeps following the project
    for key, value in (("useCustomSettings", "1"), ("timelineResolutionWidth", str(width)),
                       ("timelineResolutionHeight", str(height)), ("timelineInputResMismatchBehavior", "scaleToCrop")):
        tl.SetSetting(key, value)
    got = [str(tl.GetSetting(f"timelineResolution{side}")) for side in ("Width", "Height")]
    if got != [str(width), str(height)]:
        raise KitError(f"the timeline is {got[0]}x{got[1]} instead of {width}x{height}")


def require_open(project, tl) -> None:
    """AppendToTimeline and DeleteClips act on the open timeline, so prove that it is still ours every time:
    the user can click another timeline while a build runs."""
    current = project.GetCurrentTimeline()
    if not current or current.GetName() != tl.GetName():
        raise KitError("the new timeline is not the open one in Resolve, so nothing more was placed "
                       "(do not switch timelines while it builds)")


def append(project, tl, infos: list[dict]) -> list:
    require_open(project, tl)
    return project.GetMediaPool().AppendToTimeline(infos) or []


def _readback(tl, plan: list[tuple], infos: list[dict], mixed: bool) -> list[tuple[int, int]]:
    """Check V1 against the plan. Same-fps builds must match exactly; mixed-fps builds may differ by one frame
    per clip length but must stay contiguous. Returns the real (start, end) frames from the timeline start."""
    items = sorted(tl.GetItemListInTrack("video", 1) or [], key=lambda it: it.GetStart())
    if len(items) != len(infos):
        raise KitError(f"there are {len(items)} clips on V1, expected {len(infos)}")
    base = prev_end = tl.GetStartFrame()
    out = []
    for i, (item, (want_a, want_b)) in enumerate(zip(items, plan), 1):
        start, end = item.GetStart(), item.GetEnd()
        if start != prev_end or (not mixed and start != want_a):
            raise KitError(f"clip {i} starts at frame {start}, expected {prev_end if mixed else want_a}")
        if abs((end - start) - (want_b - want_a)) > (1 if mixed else 0):
            raise KitError(f"clip {i} is {end - start} frames long, expected {want_b - want_a}")
        out.append((start - base, end - base))
        prev_end = end
    want_audio = sum("Audio" in str(i["mediaPoolItem"].GetClipProperty("Type")) for i in infos)
    audio = len(tl.GetItemListInTrack("audio", 1) or [])
    if audio != want_audio:
        raise KitError(f"there are {audio} clips on A1, expected {want_audio}")
    return out


def build_timeline(project, name: str, cuts: list[dict], size=None, after=None) -> dict:
    """Place cuts back to back on V1 of a NEW timeline <name>_v<N>. Never touches an existing timeline.

    cuts: [{"pool_id", "fps", "in", "out"}], source frames with out exclusive. size: [width, height], or None for
    the project size. after(tl, spans, fps) may add to the new timeline, with append(); spans are the real
    (start, end) frames of the cuts from the timeline start.
    Any failure renames the new timeline <name>_v<N>_FAILED. Returns {"name", "fps", "spans"}.
    """
    fps = project_fps(project)
    clips = _check_cuts(project, cuts)
    name = next_version([t.GetName() for t in list_timelines(project)], name)
    pool = project.GetMediaPool()
    previous, previous_folder = project.GetCurrentTimeline(), pool.GetCurrentFolder()
    try:
        if pool.SetCurrentFolder(_edits_bin(pool)) is False:
            raise KitError(f"Resolve would not open the media pool bin {BIN}. Nothing was built.")
        tl = pool.CreateEmptyTimeline(name)
        if not tl:
            raise KitError(f"Resolve would not create the timeline {name}. Nothing was built.")
        try:
            project.SetCurrentTimeline(tl)  # append() checks that it took
            if size:
                _set_size(tl, size)
            actual = normalise_fps(tl.GetSetting("timelineFrameRate"))
            if not fps_equal(actual, fps):
                raise KitError(f"the new timeline runs at {actual:g} fps but the project is set to {fps:g} fps")
            plan = layout(cuts, fps, tl.GetStartFrame())
            infos = [{"mediaPoolItem": clips[c["pool_id"]], "startFrame": c["in"], "endFrame": c["out"],
                      "recordFrame": rec, "trackIndex": 1} for c, (rec, _end) in zip(cuts, plan)]
            mixed = any(not fps_equal(c["fps"], fps) for c in cuts)
            if mixed:
                # Resolve may round converted lengths differently from us, so place one clip at a time,
                # each at the real end of the previous one
                prev_end = tl.GetStartFrame()
                for i, info in enumerate(infos, 1):
                    info["recordFrame"] = prev_end
                    got = append(project, tl, [info])
                    if len(got) != 1:
                        raise KitError(f"Resolve did not place clip {i}")
                    prev_end = got[0].GetEnd()
            else:
                got = append(project, tl, infos)
                if len(got) != len(infos):
                    raise KitError(f"Resolve placed {len(got)} of {len(infos)} clips")
            spans = _readback(tl, plan, infos, mixed)
            if after:
                after(tl, spans, fps)
        except BaseException as exc:  # also Ctrl+C: a half built timeline must never keep the good name
            why = str(exc) or type(exc).__name__
            try:
                renamed = tl.SetName(name + "_FAILED") is not False
            except Exception:  # noqa: BLE001
                renamed = False
            left = (f"The unfinished timeline was renamed {name}_FAILED." if renamed else
                    f"The unfinished timeline {name} could not be renamed. Rename or delete it by hand.")
            raise KitError(f"Building {name} failed: {why}. {left} Your other timelines were not touched.") from exc
    finally:
        for restore, value in ((pool.SetCurrentFolder, previous_folder), (project.SetCurrentTimeline, previous)):
            if value:
                try:
                    restore(value)
                except Exception:  # noqa: BLE001 - the build result matters more than the view
                    pass
    return {"name": name, "fps": fps, "spans": spans}
