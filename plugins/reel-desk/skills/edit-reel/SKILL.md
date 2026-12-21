---
name: edit-reel
description: Cut talking-head or interview footage into short captioned reels or shorts inside DaVinci Resolve. Use when the user wants a reel, short, clip or rough cut from footage in Resolve, wants filler words and pauses removed, or wants captions or sound effects on such a cut.
---

# Edit a reel in DaVinci Resolve

You make the editorial choices. The script does the exact work and builds a NEW timeline.

Script: `${CLAUDE_SKILL_DIR}/scripts/reel.py`. Run it with `py -3` on Windows, `python3` elsewhere. Every command takes
`--job DIR`, a folder for this reel's files. Use `reel-jobs/<name>` in the user's working folder.

## Workflow

1. `reel.py doctor`. Fix what is MISSING first. Exit code 2 means Resolve cannot be reached: pass on the message, do not
   try to work around it. The plugin README has the setup steps.
2. `reel.py read --job DIR` reads the open timeline. Or `--timeline NAME`, or `--bin Master/Interviews`; `--track N` for
   another video track. Tell the user about anything listed as skipped.
3. `reel.py transcribe --job DIR`. Pass `--lang en` (or `sv`, ...) when you know the language. This step does not need
   Resolve, so if faster-whisper lives in another Python, run this command with that one. Long footage takes minutes:
   run it in the background. `--model small` is quicker on a CPU.
4. Read `DIR/transcript.txt`. Each line is `c001_s003 [12.40-15.10] text`.
5. Choose the lines and write `DIR/plan.json`.
6. `reel.py check --job DIR` prints the cuts, captions, length and warnings without touching Resolve. Read the captions
   as a viewer would, fix the plan and check again.
7. Show the user the chosen lines in order, the running time and any warnings. Wait for their OK.
8. `reel.py build --job DIR`. Report the timeline name it prints. Ask the user not to switch timelines while it runs.

To change a reel, edit the plan and build again: you get the next version, the old one stays. If a build fails, the
timeline ends in `_FAILED`. Nothing is deleted, so tell the user they can remove it.

## plan.json

```json
{"name": "my_reel", "size": [1080, 1920],
 "cuts": [{"sentence": "c001_s003", "drop_words": [0], "zoom": 1.15, "pan": 0, "tilt": 120},
          {"source": "c002", "in": 4.2, "out": 7.9}],
 "tail": 0.5,
 "captions": {"template": null, "max_chars": 22, "track": 2, "fix": {"we bild houses": "we build houses"}},
 "sfx": [{"file": "C:/sounds/whoosh.wav", "at": 1.2}]}
```

Only `name` and `cuts` are required.

- `size`: null means the project size. Clips fill the frame.
- `cuts`: play in this order. A sentence is cleaned for you: pauses longer than `gap` (default 0.35 s) and hesitation
  sounds are cut out. `drop_words` are word positions in that sentence, the first word is 0. `fillers` (top level)
  replaces the default list of hesitation sounds. Do not add real words such as "like" to it: it applies everywhere.
- A `source` cut with `in` and `out` in seconds is used exactly as given, for reactions or pictures without speech.
- `zoom`, `pan`, `tilt`: pixels of the new timeline. Positive tilt moves the picture up. Tilt needs room: at zoom 1.0 a
  16:9 clip in a 9:16 frame has none and shows a black edge. The most you can tilt is `(zoom - 1) * height / 2`.
- `tail`: seconds after the last word, 0.4 to 0.7 feels natural.
- `captions.fix`: the key is a caption exactly as `check` prints it. Changing cuts or `max_chars` can change the
  captions, so look for the warning about unused fixes. Captions are always written to `DIR/captions.srt`.
- `captions.template`: the name of a Fusion Title in the media pool, to also place Text+ captions on video track
  `track`. Ask the user if they have one; otherwise leave it null.
- `sfx`: `at` is seconds on the finished reel. The level is measured and set under the voice, so do not adjust it.

## Editing rules

Choosing lines
- Open on the strongest line: the claim, the surprise or the question. Not the greeting, not the setup.
- One idea per reel. Each line must make sense to someone who has seen nothing else.
- End on a line that leads back to the hook, so the reel loops. Leave out outros and calls to action unless asked.
- Never put lines together so that the speaker says something they did not mean.

Cleaning lines
- Cut greetings, names and small starters ("So,", "Well,", "Yeah,", "And") at the start of a line with `drop_words`.
- If a filler shows up as a caption, cut its sound too. Do not only hide the text.
- Avoid shots under half a second. They look like a flash. `check` warns about them.

Captions
- Keep the speaker's real words, grammar and dialect. Fix only what the transcription misheard, and ask when unsure.
- Use ".." when someone trails off.
- Keep a title or a name in one caption. Raise `max_chars` a little if it is split.
- No one-word captions. The script merges them where it can.

Framing (when you punch in on wide footage)
- Heads sit high in the frame, with the eyes around the upper third. Use tilt together with zoom.
- Never frame the back of a head. Pick another moment or another clip.
- You cannot see the picture from the transcript. If framing matters, look at a still from the clip (ffmpeg can save one
  into the job folder) or ask the user.

## Limits

- Never render or export unless the user asks. This plugin has no command for it.
- Never edit or delete the user's own timelines, not even to clean up.
- No grading, music beds, stills or clips with changed speed.
