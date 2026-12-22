from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
import yaml
from pydantic import ValidationError

from shorts import cli, db
from shorts.cleanup import prune
from shorts.config import RetentionConfig
from shorts.lock import FileLock
from shorts.records import group_videos
from shorts.run import run_once
from shorts.stages.upload import upload_video
from shorts.state import State, transition, transition_group
from tests.conftest import make_group

NOW = datetime(2026, 5, 1, 13, 0, tzinfo=timezone.utc)


def _age(ctx, vid, days):
    """Make the video's latest state change `days` old."""
    ctx.conn.execute("UPDATE video_events SET at = ? WHERE id = (SELECT MAX(id) FROM video_events WHERE video_id = ?)",
                     ((NOW - timedelta(days=days)).isoformat(timespec="seconds"), vid))


def _video(ctx, state: str, days: float, *, dry_run=False) -> int:
    before = {"uploaded": "approved", "failed": "scripted"}.get(state, "awaiting_approval")
    gid = make_group(ctx, before if state in ("uploaded", "failed", "rejected", "expired", "superseded") else state)
    [v] = group_videos(ctx.conn, gid)
    if state == "uploaded":
        transition(ctx.conn, v["id"], State.UPLOADED, dry_run=int(dry_run))
    elif state == "failed":
        transition(ctx.conn, v["id"], State.FAILED, attempts=ctx.config.limits.max_attempts)
    elif state in ("rejected", "expired", "superseded"):
        transition_group(ctx.conn, gid, state)
    _age(ctx, v["id"], days)
    return v["id"]


def _dir(ctx, vid):
    return ctx.data_dir / "videos" / str(vid)


@pytest.mark.parametrize("state,dry,keep_days", [
    ("uploaded", False, 7), ("uploaded", True, 30), ("rejected", False, 3), ("expired", False, 3),
    ("superseded", False, 3), ("failed", False, 14),
])
def test_finished_videos_pruned_only_after_their_window(ctx, state, dry, keep_days):
    young = _video(ctx, state, keep_days - 0.1, dry_run=dry)
    old = _video(ctx, state, keep_days + 0.1, dry_run=dry)
    res = prune(ctx, NOW)
    assert res.video_ids == [old] and res.bytes_freed == 1024 and not res.errors
    assert _dir(ctx, young).exists() and not _dir(ctx, old).exists()
    row = db.get(ctx.conn, "videos", old)
    assert row["state"] == state and row["video_path"] is None and row["title"]
    assert db.get(ctx.conn, "videos", young)["video_path"]
    assert prune(ctx, NOW).video_ids == []  # idempotent


@pytest.mark.parametrize("state", ["candidate", "scripted", "rendered", "awaiting_approval", "approved"])
def test_active_videos_are_never_pruned(ctx, state):
    vid = _video(ctx, state, 1000)
    assert prune(ctx, NOW).video_ids == []
    assert _dir(ctx, vid).exists()


def test_failure_that_will_be_retried_is_kept(ctx):
    vid = _video(ctx, "failed", 1000)
    ctx.conn.execute("UPDATE videos SET attempts = ? WHERE id = ?", (ctx.config.limits.max_attempts - 1, vid))
    assert prune(ctx, NOW).video_ids == []


def test_failed_upload_is_kept(ctx):
    vid = _video(ctx, "approved", 0)
    transition(ctx.conn, vid, State.FAILED, "upload: boom", attempts=ctx.config.limits.max_attempts)
    _age(ctx, vid, 1000)
    assert prune(ctx, NOW).video_ids == []
    assert _dir(ctx, vid).exists()


def test_null_window_keeps_files_forever(ctx):
    ctx.config.retention.uploaded_days = None
    _video(ctx, "uploaded", 1000)
    assert prune(ctx, NOW).video_ids == []


def test_dry_run_request_file_is_removed_with_its_video(ctx):
    vid = _video(ctx, "approved", 0)
    upload_video(ctx, vid, dry_run=True, now=NOW)
    body = ctx.data_dir / "dry_run" / f"video_{vid}.json"
    assert body.exists()
    _age(ctx, vid, 31)
    prune(ctx, NOW)
    assert not body.exists() and not _dir(ctx, vid).exists()


def test_preview_deletes_nothing(ctx):
    vid = _video(ctx, "rejected", 10)
    res = prune(ctx, NOW, dry_run=True)
    assert res.video_ids == [vid] and res.bytes_freed == 1024
    assert _dir(ctx, vid).exists() and db.get(ctx.conn, "videos", vid)["video_path"]


def test_files_outside_the_work_dir_are_untouched(ctx, tmp_path):
    outside = tmp_path / "mine.mp4"
    outside.write_bytes(b"x")
    vid = _video(ctx, "rejected", 10)
    ctx.conn.execute("UPDATE videos SET video_path = ? WHERE id = ?", (str(outside), vid))
    (_dir(ctx, vid) / "link.mp4").symlink_to(outside)
    orphan = ctx.work_dir("videos", 9999)
    prune(ctx, NOW)
    assert outside.exists() and orphan.exists() and not _dir(ctx, vid).exists()


def test_one_undeletable_dir_does_not_stop_the_rest(ctx, monkeypatch):
    import shutil
    bad, good = _video(ctx, "rejected", 10), _video(ctx, "rejected", 10)
    real = shutil.rmtree

    def rmtree(p, *a, **k):
        if p == _dir(ctx, bad):
            raise PermissionError("nope")
        return real(p, *a, **k)

    monkeypatch.setattr("shorts.cleanup.shutil.rmtree", rmtree)
    res = prune(ctx, NOW)
    assert res.video_ids == [good] and len(res.errors) == 1
    assert db.get(ctx.conn, "videos", bad)["video_path"]  # still recorded, retried next run


@pytest.mark.parametrize("paused", ["0", "1"])
def test_run_prunes_even_when_paused(ctx, paused):
    vid = _video(ctx, "rejected", 10)
    db.set_setting(ctx.conn, "paused", paused)
    run_once(ctx, generate=False, now=NOW)
    assert not _dir(ctx, vid).exists()


def test_run_respects_disabled_retention(ctx):
    ctx.config.retention.enabled = False
    vid = _video(ctx, "rejected", 10)
    run_once(ctx, generate=False, now=NOW)
    assert _dir(ctx, vid).exists()


def test_cli_cleanup(ctx, raw_config, tmp_path, capsys):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(raw_config))
    vid = _video(ctx, "rejected", 10)
    # The CLI uses the real clock, so date the event far enough back for any "today".
    ctx.conn.execute("UPDATE video_events SET at = '2000-01-01T00:00:00+00:00'")
    argv = ["--config", str(path), "cleanup"]
    with FileLock(ctx.data_dir / "run.lock"):
        assert cli.main(argv) == 1
    assert cli.main([*argv, "--dry-run"]) == 0
    assert "would free" in capsys.readouterr().out and _dir(ctx, vid).exists()
    assert cli.main(argv) == 0
    assert f"({vid})" in capsys.readouterr().out and not _dir(ctx, vid).exists()


def test_negative_window_is_rejected():
    with pytest.raises(ValidationError):
        RetentionConfig(uploaded_days=-1)
