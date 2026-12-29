# Progress

## Done (see git log)
- Scaffold: config, SQLite schema, state machine, scheduling, lock, CLI
- Stages: fetch + filters, Claude script rewrite, TTS (ElevenLabs/OpenAI/Piper/espeak), captions, background (procedural/Pexels/local), music, compose, upload (dry-run default)
- Telegram approval bot, orchestrator `run`, systemd units, samples
- `shorts doctor`: offline preflight (ffmpeg, secrets, Piper models, YouTube token, dry-run state) — weekly/2026-11-03
- Telegram `/health` command + proactive failure alerts — weekly/2026-11-10 (PR #3, open)
- Stale-run / low-disk / rejected-token health checks, debounced condition alerts, `shorts health` CLI — weekly/2026-11-17 (PR #4, open, stacked on PR #3)
- Retention/cleanup of `data/videos/` and dry-run output, `shorts cleanup` CLI — weekly/2026-12-22 (PR #5, open, stacked on PR #4)
- Daily digest (opt-in), `/digest` command, `shorts digest` CLI — weekly/2026-12-29 (stacked on PR #5)

## Last session (2026-12-29)
- PRs #3, #4 and #5 were still unmerged, so this branch is stacked on `weekly/2026-12-22`.
  **Merge order: #3, #4, #5, then this one.** The base branch's `PROGRESS.md` is out of date until then;
  check open PRs before picking work.
- PR #3 targets `claude/lucid-pascal-nj5jg3`, not `main`. `main` stopped at PR #1 and doesn't have `shorts doctor` (PR #2) either,
  so that branch still has to be merged into `main` after the stack.
- `src/shorts/digest.py`: activity from `video_events`, followed by `status_text` and `health_text`.
  - The bot sends it on the first poll after `digest.time` (local). Off by default: `digest.enabled: false`.
  - The last send time is in `settings` (`digest_last_at`) and is only saved after a successful send.
    The next digest continues from there, capped at 7 days.
  - `/digest` and `shorts digest` show the last 24 h and don't affect the schedule.
- 19 new tests in `tests/test_digest.py`. Full suite: 307 passed.
- Dev-env note: in a fresh container run `python -m pip install -e '.[all,dev]'`, then
  `python -m pip install --ignore-installed cryptography Pillow cffi`; without the second step, telegram imports panic.
- Nothing half-done. Not tried against real Telegram.

## Next 3 priorities
1. A way to retry a video that gave up (e.g. a `/retry <group>` bot command). After fixing a bad YouTube token, an approved
   video that used all its attempts currently has to be reset by hand in the DB.
2. CI: a GitHub Actions workflow that runs the test suite on each PR. The repo has none, so results are only checked by hand.
3. Run on a real Raspberry Pi 5: check the performance estimates, the Piper/whisper installs, and that `doctor`/`/health` are accurate there.
   This needs the hardware.
