from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from shorts import db, digest, records
from shorts.approval.bot import ApprovalBot
from shorts.approval.service import ApprovalService
from shorts.cli import main
from shorts.config import DigestConfig
from shorts.state import State, transition, transition_group
from tests.conftest import make_group
from tests.test_approval import CHAT, FakeBot

T = datetime(2026, 12, 29, 21, 0, tzinfo=timezone.utc)  # a digest slot, in UTC


@pytest.fixture
def dctx(ctx):
    ctx.config.timezone = "UTC"
    ctx.config.digest = DigestConfig(enabled=True, time="21:00")
    return ctx


def _activity(ctx) -> str:
    now = db.utcnow() + timedelta(seconds=5)
    return "\n".join(digest.activity_lines(ctx, now - timedelta(hours=1), now))


def _vid(ctx, gid):
    return records.group_videos(ctx.conn, gid)[0]["id"]


# ------------------------------------------------------------ schedule
def test_off_by_default(ctx):
    assert DigestConfig().enabled is False
    assert ctx.config.digest.enabled is False  # shipped config.yaml
    assert digest.due_since(ctx, T) is None


@pytest.mark.parametrize("bad", ["24:00", "9:00", "evening"])
def test_bad_time_rejected(bad):
    with pytest.raises(ValidationError):
        DigestConfig(time=bad)


def test_due_once_per_day(dctx):
    assert digest.due_since(dctx, T - timedelta(minutes=1)) is None
    assert digest.due_since(dctx, T) == T - timedelta(hours=24)  # first one covers a day
    digest.mark_sent(dctx, T)
    assert digest.due_since(dctx, T + timedelta(hours=2)) is None
    assert digest.due_since(dctx, T + timedelta(hours=23)) is None
    assert digest.due_since(dctx, T + timedelta(hours=24)) == T


def test_missed_days_are_covered_up_to_a_week(dctx):
    digest.mark_sent(dctx, T)
    assert digest.due_since(dctx, T + timedelta(days=3)) == T
    late = T + timedelta(days=30)
    assert digest.due_since(dctx, late) == late - timedelta(days=7)


def test_time_is_local_across_dst(dctx):
    dctx.config.timezone = "America/New_York"
    tz = ZoneInfo("America/New_York")
    digest.mark_sent(dctx, datetime(2026, 10, 31, 21, 0, tzinfo=tz))
    # Clocks go back on 1 Nov 2026: 21:00 is 25 hours after the previous 21:00.
    assert digest.due_since(dctx, datetime(2026, 11, 1, 20, 59, tzinfo=tz)) is None
    assert digest.due_since(dctx, datetime(2026, 11, 1, 21, 0, tzinfo=tz)) is not None


# ------------------------------------------------------------ content
def test_quiet_period(ctx):
    assert _activity(ctx) == "Nothing happened in this period."


def test_live_and_dry_run_uploads_are_separate(ctx):
    for dry, yt in ((0, "abc123"), (1, "dryrun-2")):
        transition(ctx.conn, _vid(ctx, make_group(ctx, "approved")), State.UPLOADED, youtube_id=yt, dry_run=dry)
    text = _activity(ctx)
    assert "Uploaded: 1" in text and "https://youtube.com/shorts/abc123" in text
    assert "Dry-run uploads (not published): 1" in text and "dryrun-2" not in text


def test_reviews_count_stories_not_parts(ctx):
    svc = ApprovalService(ctx)
    svc.approve(make_group(ctx, parts=3))
    gid = make_group(ctx, parts=2)
    svc.reject(gid)
    svc.set_reject_reason(gid, "too\nboring")
    transition_group(ctx.conn, make_group(ctx), State.EXPIRED)
    transition_group(ctx.conn, make_group(ctx), State.SUPERSEDED)
    lines = _activity(ctx).splitlines()
    assert "🎬 Sent for review: 4" in lines
    assert "✅ Approved: 1" in lines
    assert "❌ Rejected: 1" in lines and f"  • #{gid}: too boring" in lines
    assert "⌛ Expired without review: 1" in lines
    assert "🔄 Regenerated: 1" in lines


def test_upload_retry_is_not_an_approval(ctx):
    gid = make_group(ctx, "approved")
    transition(ctx.conn, _vid(ctx, gid), State.FAILED, "upload: quota exceeded\ntrace")
    transition(ctx.conn, _vid(ctx, gid), State.APPROVED, "retry upload")
    ctx.conn.execute("UPDATE video_events SET at = '2020-01-01T00:00:00+00:00' WHERE from_state = 'awaiting_approval'")
    text = _activity(ctx)
    assert "Approved" not in text
    assert "Failures: 1" in text and f"#{gid}: upload: quota exceeded" in text and "trace" not in text


def test_failure_with_blank_reason(ctx):
    transition(ctx.conn, _vid(ctx, make_group(ctx, "approved")), State.FAILED, "")
    assert "no reason recorded" in _activity(ctx)


def test_event_on_the_boundary_is_in_exactly_one_digest(ctx):
    transition(ctx.conn, _vid(ctx, make_group(ctx, "approved")), State.UPLOADED, youtube_id="x")
    ctx.conn.execute("UPDATE video_events SET at = ?", (T.isoformat(),))
    day = timedelta(days=1)
    before = digest.activity_lines(ctx, T - day, T)
    after = digest.activity_lines(ctx, T, T + day)
    assert before == ["Nothing happened in this period."]
    assert "📤 Uploaded: 1" in after


def test_long_lists_fit_in_one_message(ctx):
    for i in range(12):
        gid = make_group(ctx, "approved")
        transition(ctx.conn, _vid(ctx, gid), State.UPLOADED, youtube_id=f"id{i}", title="T" * 100)
    text = digest.digest_text(ctx, now=db.utcnow() + timedelta(seconds=5))
    assert "…and 7 more" in text
    assert len(text) <= 4000
    assert "Next upload slot" in text and "check(s) ok" in text  # queue and health weren't cut off


# ------------------------------------------------------------ bot and CLI
def _tick(ctx, fake):
    asyncio.run(ApprovalBot(ctx, CHAT).tick(SimpleNamespace(bot=fake)))


def _digests(fake):
    return [c for c in fake.send_message.call_args_list if c.kwargs["text"].startswith("📊")]


def test_bot_sends_once_and_retries_after_a_failed_send(dctx):
    dctx.config.digest.time = "00:00"  # always already past today
    fake = FakeBot()
    fake.send_message = AsyncMock(side_effect=ConnectionError("offline"))
    _tick(dctx, fake)
    assert db.get_setting(dctx.conn, digest.LAST_KEY) is None
    fake.send_message = AsyncMock()
    _tick(dctx, fake)
    assert len(_digests(fake)) == 1
    assert _digests(fake)[0].kwargs["chat_id"] == CHAT
    _tick(dctx, fake)
    assert len(_digests(fake)) == 1


def test_bot_sends_nothing_when_disabled(ctx):
    fake = FakeBot()
    fake.send_message = AsyncMock()
    _tick(ctx, fake)
    assert not _digests(fake)


def test_digest_command_is_private_and_keeps_schedule(dctx):
    def upd(chat):
        return SimpleNamespace(effective_chat=SimpleNamespace(id=chat),
                               effective_message=SimpleNamespace(reply_text=AsyncMock()))

    bot = ApprovalBot(dctx, CHAT)
    mine, other = upd(CHAT), upd(CHAT + 1)
    asyncio.run(bot.on_digest(mine, None))
    asyncio.run(bot.on_digest(other, None))
    assert mine.effective_message.reply_text.call_args.args[0].startswith("📊 Digest")
    other.effective_message.reply_text.assert_not_called()
    assert db.get_setting(dctx.conn, digest.LAST_KEY) is None


def test_digest_handler_registered(ctx):
    app = ApprovalBot(ctx, CHAT).build_application("123:fake")
    assert any("digest" in getattr(h, "commands", ()) for h in app.handlers[0])


def test_cli_digest(ctx, monkeypatch, capsys):
    monkeypatch.setattr("shorts.cli.Ctx.from_files", lambda *a: ctx)
    assert main(["digest"]) == 0
    assert "📊 Digest" in capsys.readouterr().out
