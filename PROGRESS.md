# Progress

## Done (see git log)
- Scaffold: config, SQLite schema, state machine, scheduling, lock, CLI
- Stages: fetch + filters, Claude script rewrite, TTS (ElevenLabs/OpenAI/Piper/espeak), captions, background (procedural/Pexels/local), music, compose, upload (dry-run default)
- Telegram approval bot, orchestrator `run`, systemd units, samples
- `shorts doctor`: offline preflight (ffmpeg, secrets, Piper models, YouTube token, dry-run state) — weekly/2026-11-03
- Telegram `/health` command + proactive failure alerts — weekly/2026-11-10 (PR #3, open)
- Stale-run / low-disk / rejected-token health checks, debounced condition alerts, `shorts health` CLI — weekly/2026-11-17 (PR #4, open, stacked on PR #3)
- Retention/cleanup of `data/videos/` and dry-run output, `shorts cleanup` CLI — weekly/2026-12-22 (stacked on PR #4)

## Last session (2026-12-22)
- PRs #3 and #4 were still unmerged, so this branch is stacked on `weekly/2026-11-17`. **Merge order: #3, #4, then this one.**
  The default branch's `PROGRESS.md` is out of date until then; check open PRs before picking work.
- `src/shorts/cleanup.py`: `prune` deletes `data/videos/<id>/` and `data/dry_run/video_<id>.json` for finished
  videos past their window. DB rows are kept; the four path columns are cleared.
- Windows are in the new `retention:` section of `config.yaml`: uploaded 7 days, dry-run uploads 30, rejected/expired/superseded 3,
  renders that gave up 14. `null` keeps files forever.
- Never pruned: anything in progress, retryable failures, and failed uploads (an approved video that was never published).
- `run_once` prunes on every pass, before uploads and rendering, and also when paused. `retention.enabled: false` turns it off.
- `shorts cleanup [--dry-run]` does the same by hand, under the run lock.
- 23 new tests in `tests/test_cleanup.py`. Full suite: 288 passed.
- Dev-env note: in a fresh container run `python -m pip install -e '.[all,dev]'`, then
  `python -m pip install --ignore-installed cryptography Pillow cffi`; without the second step, telegram imports panic.
- Nothing half-done. Directories in `data/videos/` with no DB row (e.g. after deleting the DB) are deliberately left alone.

## Next 3 priorities
1. Daily digest: an optional once-a-day Telegram message (uploads, rejections, failures) built from `health_text` + `status_text`.
2. A way to retry a video that gave up (e.g. a `/retry <group>` bot command). After fixing a bad YouTube token, an approved
   video that used all its attempts currently has to be reset by hand in the DB.
3. Run on a real Raspberry Pi 5: check the performance estimates, the Piper/whisper installs, and that `doctor`/`/health` are accurate there.
   This needs the hardware.
