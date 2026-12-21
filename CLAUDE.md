# resolve-plugins
Two Claude Code plugins for DaVinci Resolve Studio. Python 3.10+, stdlib only (faster-whisper is optional, user-installed).

- Spec: `docs/SPEC.md`. Read it before changing behavior.
- Test: `py -3 -m pytest -q` (no test may need Resolve, ffmpeg or Whisper)
- Validate: `claude plugin validate ./plugins/reel-desk` and `./plugins/clip-shuffler`

Rules
- `resolve_kit.py` exists in both plugins and must be byte-identical (a plugin installs alone). Edit the reel-desk copy, then copy it over; a test enforces it.
- Never modify or delete a timeline the plugin did not create. Never call DeleteTimelines, DeleteTrack or DeleteAllRenderJobs.
- Everything in this repo is public: no client names, media paths, transcripts or keys.
- No pip/npx/uvx install commands in skills or scripts. Setup lives in the README.
