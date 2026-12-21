# clip-shuffler

Turn one timeline full of ad takes into many ad variants, inside your own DaVinci Resolve project.

You shot the same script many times, with a few different hooks. Claude reads what is said in every take, throws out
the restarts and slates, and sorts the rest into the beats of the ad (hook, offer, proof, call to action). A script then
picks different combinations and builds one new timeline per variant. The beats always stay in the order of the script,
hooks are spread evenly, and no two variants are the same.

## Install

```
/plugin install clip-shuffler --marketplace vainiusmikelinskas-dot/resolve-plugins
```

## Try it

- "Make six variants of the ad from the takes on the timeline I have open in Resolve."
- "I want to test the hooks. Give me one vertical variant per hook, under 30 seconds."
- "Build only variants 1 and 4, and drop the take where she laughs."

## Before you start

Put the takes on one video track, one take per clip. If a clip holds several takes, cut it in Resolve first: each clip
counts as one take.

## Requirements

- DaVinci Resolve Studio. The free version does not allow external scripting. In Resolve, set
  Preferences > System > General > External scripting using to **Local**, then restart Resolve.
- Python 3.10 or newer, 64-bit.
- ffmpeg on your PATH. Windows: `winget install ffmpeg`. macOS: `brew install ffmpeg`. Linux: your package manager.
- faster-whisper, for the transcripts:

  ```
  py -3 -m pip install faster-whisper        (Windows)
  python3 -m pip install faster-whisper      (macOS, Linux)
  ```

  It can live in another Python or a virtual environment. Tell Claude where that is. An NVIDIA GPU makes it much
  faster. On Windows with an NVIDIA GPU, also install its libraries:
  `py -3 -m pip install nvidia-cublas-cu12 nvidia-cudnn-cu12`. Without a GPU it runs on the CPU; ask Claude to use a
  smaller model such as `small`.

Ask Claude to "run the clip-shuffler doctor" to see what is missing.

## What it does to your project

- It only writes to new timelines it creates in that run, one per variant, named `<name>_A01_v1`, `<name>_A02_v1` and so
  on, in a bin called "Claude Edits". Building again gives `_v2`.
- It never changes or deletes your own timelines, clips or tracks. Afterwards your timeline and bin are open again.
- The takes and the plan are checked before anything is created. After building, every position and length is read back.
  If something is wrong, that new timeline is renamed `_FAILED` and left for you to look at. The other variants are
  still built.
- It never renders or exports. Do not switch timelines in Resolve while it builds.

## Data

The scripts run on your computer. Your footage and audio stay there. The transcript, file names and paths are read by
Claude in your conversation. The first transcription downloads the Whisper model from Hugging Face. Nothing else is
sent.

## Limits

Video clips only, at normal speed (stills, audio-only clips and speed changes are listed as skipped). One take per clip.
Straight cuts from take to take: no captions, music, B-roll or grading.

Independent project, not affiliated with or endorsed by Blackmagic Design. DaVinci Resolve is their trademark.
MIT license.
