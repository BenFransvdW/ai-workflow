"""Retention: delete the local working files of finished videos so the SD card doesn't fill up.

Only `data/videos/<id>/` and `data/dry_run/video_<id>.json` are ever touched, and only for videos
that can't move again. Database rows (script, metadata, history, dedupe) are always kept.

Files that may be the only copy of an approved video get extra care: dry-run "uploads" have their
own, longer window, and videos whose upload failed are never pruned.
"""

from __future__ import annotations

import logging
import shutil
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .context import Ctx
from .db import parse_iso, update
from .state import State

log = logging.getLogger("shorts.cleanup")

_DISCARDED = frozenset({State.REJECTED, State.EXPIRED, State.SUPERSEDED})


@dataclass
class CleanupResult:
    video_ids: list[int] = field(default_factory=list)
    bytes_freed: int = 0
    errors: list[str] = field(default_factory=list)


def _keep_days(ctx: Ctx, v: sqlite3.Row) -> float | None:
    """Days to keep this video's files after its last state change; None means never delete them."""
    r = ctx.config.retention
    state = State(v["state"])
    if state == State.UPLOADED:
        return r.dry_run_days if v["dry_run"] else r.uploaded_days
    if state in _DISCARDED:
        return r.discarded_days
    if state == State.FAILED and v["attempts"] >= ctx.config.limits.max_attempts and v["prev"] != State.APPROVED:
        return r.failed_days
    return None


def _size(path: Path) -> int:
    if path.is_dir():
        return sum(p.lstat().st_size for p in path.rglob("*") if p.is_symlink() or p.is_file())
    return path.lstat().st_size


def prune(ctx: Ctx, now: datetime | None = None, *, dry_run: bool = False) -> CleanupResult:
    """Delete expired files (or, with `dry_run`, only report them). Callers must hold the run lock."""
    now = now or datetime.now(timezone.utc)
    result = CleanupResult()
    rows = ctx.conn.execute(
        "SELECT v.id, v.state, v.dry_run, v.attempts, e.at, e.from_state AS prev FROM videos v JOIN video_events e"
        " ON e.id = (SELECT MAX(id) FROM video_events WHERE video_id = v.id) ORDER BY v.id").fetchall()
    for v in rows:
        days = _keep_days(ctx, v)
        if days is None or now - parse_iso(v["at"]) < timedelta(days=days):
            continue
        # Built from the id, never from paths stored in the DB, so nothing outside data/ can be hit.
        work = ctx.data_dir / "videos" / str(v["id"])
        targets = [p for p in (work, ctx.data_dir / "dry_run" / f"video_{v['id']}.json") if p.exists()]
        if not targets:
            continue
        try:
            size = sum(_size(p) for p in targets)
            if not dry_run:
                for p in targets:
                    shutil.rmtree(p) if p.is_dir() else p.unlink()
                update(ctx.conn, "videos", v["id"], audio_path=None, ass_path=None, video_path=None, preview_path=None)
        except OSError as e:  # keep going; the next run tries again
            log.warning("could not clean up video %s: %s", v["id"], e)
            result.errors.append(f"video {v['id']}: {e}")
            continue
        result.video_ids.append(v["id"])
        result.bytes_freed += size
    if result.video_ids and not dry_run:
        log.info("cleanup: removed files of %d video(s), freed %.1f MB", len(result.video_ids), result.bytes_freed / 1e6)
    return result
