"""Daily digest: what the pipeline did since the last digest, plus the current queue and health.

The bot sends it once a day after `digest.time` when `digest.enabled` is set. `/digest` and
`shorts digest` show the last 24 hours on demand and don't affect the schedule.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, time, timedelta, timezone

from . import db
from .approval.service import ApprovalService
from .context import Ctx
from .health import health_text

LAST_KEY = "digest_last_at"
_DAY = timedelta(hours=24)
_MAX_PERIOD = timedelta(days=7)  # after a long outage (or being switched off), don't replay everything
_MAX_ITEMS = 5


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def _short(text: str | None, limit: int = 100) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def due_since(ctx: Ctx, now: datetime | None = None) -> datetime | None:
    """Start of the period the scheduled digest should cover, or None if none is due.

    Continues from the last digest sent, so a day when the bot was down isn't lost.
    """
    cfg = ctx.config
    if not cfg.digest.enabled:
        return None
    now = (now or db.utcnow()).astimezone(timezone.utc)
    hh, mm = map(int, cfg.digest.time.split(":"))
    slot = datetime.combine(now.astimezone(cfg.tz).date(), time(hh, mm), tzinfo=cfg.tz).astimezone(timezone.utc)
    if now < slot:
        return None
    saved = db.get_setting(ctx.conn, LAST_KEY)
    if not saved:
        return now - _DAY
    last = db.parse_iso(saved)
    if last >= slot:
        return None
    return max(last, now - _MAX_PERIOD)


def mark_sent(ctx: Ctx, until: datetime) -> None:
    db.set_setting(ctx.conn, LAST_KEY, _iso(until))


def _events(ctx: Ctx, to_state: str, since: datetime, until: datetime) -> list[sqlite3.Row]:
    # Half-open [since, until), so an event is in exactly one of two consecutive digests.
    return ctx.conn.execute(
        "SELECT e.video_id, e.from_state, e.reason, v.group_id, v.title, v.youtube_id, v.dry_run, g.reject_reason"
        " FROM video_events e JOIN videos v ON v.id = e.video_id JOIN groups g ON g.id = v.group_id"
        " WHERE e.to_state = ? AND e.at >= ? AND e.at < ? ORDER BY e.id",
        (to_state, _iso(since), _iso(until))).fetchall()


def _by_group(rows: list[sqlite3.Row]) -> dict[int, sqlite3.Row]:
    """Latest event per group: reviewer actions apply to every part of a story at once."""
    return {r["group_id"]: r for r in rows}


def _items(lines: list[str]) -> list[str]:
    extra = len(lines) - _MAX_ITEMS
    return lines[:_MAX_ITEMS] + ([f"  …and {extra} more"] if extra > 0 else [])


def activity_lines(ctx: Ctx, since: datetime, until: datetime) -> list[str]:
    def events(state: str) -> list[sqlite3.Row]:
        return _events(ctx, state, since, until)

    lines = []
    uploads = events("uploaded")
    for label, rows in (("📤 Uploaded", [r for r in uploads if not r["dry_run"]]),
                        ("📝 Dry-run uploads (not published)", [r for r in uploads if r["dry_run"]])):
        if rows:
            lines.append(f"{label}: {len(rows)}")
            lines += _items([f"  • {_short(r['title'])}"
                             + ("" if r["dry_run"] else f" https://youtube.com/shorts/{r['youtube_id']}") for r in rows])

    sent = _by_group(events("awaiting_approval"))
    if sent:
        lines.append(f"🎬 Sent for review: {len(sent)}")
    # Retrying a failed upload also moves a video to `approved`; only count the reviewer's approvals.
    approved = _by_group([r for r in events("approved") if r["from_state"] == "awaiting_approval"])
    if approved:
        lines.append(f"✅ Approved: {len(approved)}")
    rejected = _by_group(events("rejected"))
    if rejected:
        lines.append(f"❌ Rejected: {len(rejected)}")
        lines += _items([f"  • #{gid}: {_short(r['reject_reason'])}" for gid, r in rejected.items() if r["reject_reason"]])
    regenerated = _by_group(events("superseded"))
    if regenerated:
        lines.append(f"🔄 Regenerated: {len(regenerated)}")
    expired = _by_group(events("expired"))
    if expired:
        lines.append(f"⌛ Expired without review: {len(expired)}")
    failures = events("failed")
    if failures:
        lines.append(f"⚠️ Failures: {len(failures)}")
        lines += _items([f"  • #{gid}: {_short((r['reason'] or 'no reason recorded').splitlines()[0])}"
                         for gid, r in _by_group(failures).items()])
    return lines or ["Nothing happened in this period."]


def digest_text(ctx: Ctx, since: datetime | None = None, now: datetime | None = None) -> str:
    now = now or db.utcnow()
    since = since or now - _DAY
    tz = ctx.config.tz
    return "\n".join([
        f"📊 Digest · {since.astimezone(tz):%a %d %b %H:%M} to {now.astimezone(tz):%a %d %b %H:%M}",
        *activity_lines(ctx, since, now),
        "", "Now", ApprovalService(ctx).status_text(now),
        "", "Health", health_text(ctx, now),
    ])[:4000]
