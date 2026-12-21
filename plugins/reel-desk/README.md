# reel-desk

Cut interviews and talking-head footage into short captioned reels, inside your own DaVinci Resolve project.

Claude reads what was said, picks the lines and the order, and shows you the choice. A script then builds a new
timeline: pauses and hesitation sounds cut out, the framing set per clip, captions as an `.srt` file (and as Text+ in
your own style if you want), and sound effects set to sit under the voice.

## Install

```
/plugin install reel-desk --marketplace vainiusmikelinskas-dot/resolve-plugins
```

## Try it

- "Make a 30 second vertical reel from the interview timeline I have open in Resolve."
- "Read the bin Master/Interviews and give me three reel ideas. Build the best one."
- "Same reel, but open on the line about the price and drop the last sentence."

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

Ask Claude to "run the reel-desk doctor" to see what is missing.

## Text+ captions in your style

Style one Text+ caption in Resolve, drag it from the timeline into a media pool bin, rename it (for example
"Caption") and tell Claude the name. It must have exactly one Text+ tool.

## What it does to your project

- It only writes to a new timeline it creates in that run, named `<name>_v1`, `_v2` and so on, in a bin called
  "Claude Edits".
- It never changes or deletes your own timelines, clips or tracks. Afterwards your timeline and bin are open again.
- The whole plan is checked before anything is created. After building, every position and length is read back. If
  something is wrong, the new timeline is renamed `_FAILED` and left for you to look at.
- It never renders or exports. Do not switch timelines in Resolve while it builds.

## Data

The scripts run on your computer. Your footage and audio stay there. The transcript, file names and paths are read by
Claude in your conversation. The first transcription downloads the Whisper model from Hugging Face. Nothing else is
sent.

## Limits

Video clips only, at normal speed (stills, audio-only clips and speed changes are listed as skipped). No grading, music
beds or word-by-word highlighting.

Independent project, not affiliated with or endorsed by Blackmagic Design. DaVinci Resolve is their trademark.
MIT license.
