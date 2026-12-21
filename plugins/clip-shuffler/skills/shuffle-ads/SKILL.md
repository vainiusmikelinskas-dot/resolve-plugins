---
name: shuffle-ads
description: Turn many takes of one ad or script on a DaVinci Resolve timeline into several ad variants, each on its own new timeline. Use when the user has multiple takes of the same lines and wants ad variants, hook tests, A/B versions or different combinations of takes from footage in Resolve.
---

# Shuffle ad takes into variants in DaVinci Resolve

You decide which part of the script each take is and which takes are usable. The script picks the combinations and builds
one NEW timeline per variant.

Script: `${CLAUDE_SKILL_DIR}/scripts/shuffle.py`. Run it with `py -3` on Windows, `python3` elsewhere. Every command
takes `--job DIR`, a folder for this ad's files. Use `shuffle-jobs/<name>` in the user's working folder.

## Workflow

1. `shuffle.py doctor`. Fix what is MISSING first. Exit code 2 means Resolve cannot be reached: pass on the message, do
   not try to work around it. The plugin README has the setup steps.
2. `shuffle.py read --job DIR` reads the open timeline. Or `--timeline NAME`, or `--bin Master/Takes`; `--track N` for
   another video track. Each clip becomes one source (c001, c002, ...). Tell the user about anything listed as skipped.
3. `shuffle.py transcribe --job DIR`. Pass `--lang en` (or `sv`, ...) when you know the language. This step does not need
   Resolve, so if faster-whisper lives in another Python, run this command with that one. Long footage takes minutes:
   run it in the background. `--model small` is quicker on a CPU.
4. Read `DIR/transcript.txt`. Each line is `c001_s003 [12.40-15.10] text`; the part before `_s` is the source. Sort the
   takes (see below) and write `DIR/beats.json`.
5. `shuffle.py plan --job DIR`. Options: `--count N` (default 6), `--max-seconds S`, `--seed K` for another mix. It
   prints every usable take per beat and the variants, without touching Resolve.
6. Show the user the beats in order with their takes, the takes you rejected and why, and the variant table. Say so if
   fewer variants are possible than they asked for. Wait for their OK.
7. `shuffle.py build --job DIR`. Options: `--only 1,3`, `--size 1080x1920` (default: the project size; clips fill the
   frame). Report the timeline names it prints. Ask the user not to switch timelines while it runs. More than 20 at once
   needs `--yes-many`: use it only after the user agreed to that number.

To change something, edit `beats.json`, then plan and build again. Do not edit `variants.json`. A new build gets the next
version number and the old timelines stay. If a variant fails, its timeline ends in `_FAILED` and the others are still
built. Nothing is deleted, so tell the user they can remove it.

## One clip is one take

- A clip that starts with chatter or a restart and then has one good take is fine: trim to the good take.
- If a clip holds several good takes, or the whole script in one go, stop and say so. Name the clips and the times, and
  ask the user to cut them into one clip per take in Resolve, then run `read` and `transcribe` again. Do not pick one
  silently.
- Clips without speech are not in the transcript, but they are in the `read` list. Reject them, or ask the user which
  beat they belong to.

## beats.json

```json
{"name": "my_ad", "order": ["hook", "offer", "proof", "cta"], "optional": ["proof"],
 "takes": {"c001": {"beat": "hook", "line": "are you still doing this by hand", "trim_start": 0.8},
           "c002": {"beat": "hook", "line": "this took me five minutes"},
           "c003": {"beat": null, "why": "restart"},
           "c004": {"beat": "offer", "line": "we do it for you", "trim_end": 1.1},
           "c005": {"beat": "cta", "line": "try it for free"}}}
```

- `order`: the beats as they are said in the ad. Name them after this script; these names are only an example.
- `optional`: beats an ad can do without. Every other beat needs at least one take.
- `takes`: every source must be in it. `"beat": null` rejects a take, with `why`.
- `line`: use exactly the same text for takes that say the same thing, even if a word differs. Hooks are spread evenly
  over lines first, then over the takes of a line.
- `trim_start`, `trim_end`: seconds to cut off the start and the end of the clip. Transcript times count from the start of
  the media file, so subtract. `read` prints the range of every clip, for example `c001 12.00-18.50s`. If the good line
  runs from 12.90 to 17.20, then `trim_start` is 12.90 - 12.00 - 0.1 = 0.8 and `trim_end` is 18.50 - 17.20 - 0.2 = 1.1.
  Keep about 0.1 s before the first word and 0.2 s after the last. Never go below 0.

## Editing rules

Beats
- Order is meaning. A payoff never comes before its setup, and an answer never before its question. Take the order from
  the script or from the order the takes were shot in. Ask when unsure.
- Any take of a beat must work before any take of the next one. If a line only makes sense after one particular line,
  they are not separate beats: tell the user.
- Make a beat optional only if the ad still makes sense and is still true without it. Prices, terms and disclaimers are
  not optional.

Takes
- Reject restarts, slates, flubs, half sentences and talk to the crew. Give a short `why`.
- Trim "ok, rolling" and other chatter from the start, and "was that good?" from the end, instead of rejecting a good
  take.
- The transcript does not show delivery, focus or eye line. Say that you chose by words only, and ask the user for takes
  they already like or dislike.
- Odd words in one take of a line are often a mishearing. Compare it with the other takes before you reject it.

Testing
- Suggest testing hooks first. The opening decides whether the rest is seen. For a clean hook test, keep one take in
  every other beat, make nothing optional and set `--count` to the number of hooks, so that only the hook differs.
- Six variants someone will really run are better than fifty nobody looks at.

## Limits

- Never render or export unless the user asks. This plugin has no command for it.
- Never edit or delete the user's own timelines, not even to clean up.
- No captions, music, B-roll, stills or clips with changed speed.
