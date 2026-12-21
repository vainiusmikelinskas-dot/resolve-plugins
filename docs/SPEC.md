# Spec

## Idea
Claude makes the editorial decisions (which lines, which order, which beat a take is). Scripts do the
exact work: read Resolve, transcribe, compute frames, build a NEW timeline, read it back. The contract
between them is JSON files in a job folder the user can open.

Two plugins, each self-contained: `plugins/reel-desk`, `plugins/clip-shuffler`.
Layout of each: `.claude-plugin/plugin.json`, `README.md`, `LICENSE` (MIT, VinnyFilms),
`skills/<skill>/SKILL.md`, `skills/<skill>/scripts/{resolve_kit.py,<tool>.py}`.
Skill names: `edit-reel`, `shuffle-ads`. Version 0.1.0. No hooks, MCP servers, agents or bin/.

## Non-goals (v0.1)
GUI, rendering/export, grading, music beds, word-by-word highlight, template export, resumable plan state,
non-video sources.

## Safety rules (tests must cover them)
- Only write into a timeline created in this run. Always a new name `<name>_v<N>`, above any existing N.
- Any failure after creation renames it `<name>_v<N>_FAILED`; nothing is ever deleted.
- The previously current timeline and media pool folder are restored.
- Validate the whole plan and all sources BEFORE creating anything.
- After building, read back positions and lengths; mismatch = failure.

## resolve_kit.py (shared)
Shared mechanics for both plugins:
connect, read, transcribe, build. Left out: presets, plan state, GUI hooks, envelope snapping.
- `connect()`: default script API/lib paths for Windows, macOS and Linux, env vars win. Resolve not running: clear
  message, exit 2. It does not launch Resolve. The message names both causes: not running, or
  Preferences > System > General > External scripting using is not Local (Studio only).
- `read`: sources from the current timeline (default), `--timeline NAME`, or `--bin PATH`. Timeline items on V1 by
  default, `--track N`. Each source: id c001.., name, path, pool_id, fps, window [in_s,out_s]. Writes `sources.json`.
  Offline or non-video items are listed as skipped, never silently dropped. Speed-changed items (GetSpeed Percentage
  other than 100) are skipped with a reason.
- `transcribe`: runs WITHOUT Resolve so it can use another Python. ffmpeg to 16 kHz mono wav, faster-whisper with word
  timestamps (`--model`, default large-v3; `--lang`, default auto), device chain cuda/float16, cuda/int8_float16,
  cpu/int8 with a notice when it falls to CPU. Cache by media identity + model + language in the job folder; each source
  FILE is transcribed once even when many timeline items use it, then words are windowed per item.
  Writes `transcript.json` (words) and `transcript.txt` (one sentence per line: `c001_s003 [12.40-15.10] text`) for Claude to read.
- `build_timeline(project, name, cuts, size, after)`: same-fps batch append and mixed-fps one-by-one append.
  New timelines take the project frame rate. `size` [w,h]: SetSetting useCustomSettings "1",
  timelineResolutionWidth/Height, timelineInputResMismatchBehavior "scaleToCrop", BEFORE placing clips, then read back
  and fail when the size did not take. Null = project size.
- `doctor`: Resolve reachable + version + project name, ffmpeg, faster-whisper importable. Prints OK/MISSING per line.

## reel-desk: reel.py
Commands: `doctor`, `read`, `transcribe`, `check`, `build`, all with `--job DIR`.
Claude writes `plan.json`:
```json
{"name": "my_reel", "size": [1080, 1920],
 "cuts": [{"sentence": "c001_s003", "drop_words": [0], "zoom": 1.0, "pan": 0, "tilt": 0},
          {"source": "c002", "in": 4.2, "out": 7.9}],
 "tail": 0.5,
 "captions": {"template": null, "max_chars": 22, "track": 2, "fix": {"original text": "corrected text"}},
 "sfx": [{"file": "C:/sounds/whoosh.wav", "at": 1.2}]}
```
- A sentence cut becomes jump cuts: pauses over `gap` (default 0.35 s) and the `fillers` list (default English + Swedish
  hesitation sounds only: um, uh, erm, eh, öh, mm...) are removed. `drop_words` are 0-based word indexes in the sentence.
- Last clip runs `tail` seconds past its last word (0.4-0.7), limited by the media end and the next spoken word.
- Fragments under 0.5 s: merged into a neighbour when contiguous in the source, otherwise kept only if they hold a
  word, with a warning.
- Captions: no one-word captions (merge into a neighbour if max_chars allows), never two lines
  crossing a source jump. `fix` keyed by the original caption text; an unmatched key is a warning, not silent.
  Always write `captions.srt`. If `template` names a Fusion Title in the media pool, also place Text+ captions
  (handles templates that come out one frame short; the probe items are the only
  thing ever deleted, and only on our own new timeline).
- SFX: gain is computed, not chosen: ffmpeg ebur128, voice integrated loudness over the used cuts, sound's
  maximum momentary loudness (padded so short hits measure), gain puts it 16 LU under the voice. Property is
  "AudioVolume", verified by reading it back. First audio track above every occupied one.
- `check` prints the resulting cut list, total length, captions and warnings without touching Resolve.
- zoom/pan/tilt use ZoomX/ZoomY/Pan/Tilt, verified by GetProperty.

Editorial rules for SKILL.md (written for any user, in our own words, no client examples):
open on the strongest line; cut greetings, names and fillers at line starts; keep the speaker's real words and dialect,
fix only mishearings; ".." for trailing off; keep titles and proper nouns in one caption; drop filler captions with their
audio; end on the hook line so it loops, drop outros/CTAs unless asked; punched-in wides need tilt so heads sit high; never frame
the back of a head; show the user the chosen lines and running time before building; never render/export unless asked.

## clip-shuffler: shuffle.py
Commands: `doctor`, `read`, `transcribe`, `plan`, `build`, all with `--job DIR`.
Claude reads the transcript and writes `beats.json`:
```json
{"name": "my_ad", "order": ["hook", "offer", "proof", "cta"], "optional": ["proof"],
 "takes": {"c001": {"beat": "hook", "line": "are you single", "trim_start": 0.8, "trim_end": 0.0},
           "c002": {"beat": null, "why": "restart, slate"}}}
```
- Every source must appear in `takes`; missing or unknown ids are errors. `line` groups takes that say the same thing.
- `plan --count N --max-seconds S --seed K`: beat order never changes; variation is which take fills each beat and which optional
  beats are in. No duplicate variants. Spread hooks evenly over distinct lines first, then takes; balance take usage.
  If fewer than N distinct variants exist, make what exists and say the maximum. Same input + seed = same output.
  Writes `variants.json` and prints a table (variant, hook, beats, seconds).
- `build [--only 1,3] [--size WxH]`: one new timeline per variant, `<name>_A01_v1`... More than 20 needs `--yes-many`.
  A failed variant is reported and the rest continue; exit code 1.
SKILL.md rules: order is meaning, so a payoff never precedes its setup; reject restarts, slates and flubs; trim "ok,
rolling" heads; show the beat table for approval before build; suggest testing hooks first.

## README of each plugin
What it does, requirements (Resolve Studio, Python 3.10+, ffmpeg, faster-whisper with install steps), three example
prompts, the safety promise, and Data: everything runs locally; transcripts are read by Claude in the conversation;
the first Whisper run downloads the model from Hugging Face; nothing else is sent. State: independent, not affiliated with Blackmagic Design.

## Tests
`tests/` at repo root, pytest, fake Resolve objects. Cover the safety rules,
frame math, mixed fps, caption merging, sfx gain math, variant rules, and identical resolve_kit copies.
