"""计划阶段 3.2：她读得到 GitHub 上的动静（上下文的 github_7d）。和「今天」页同一个出处 events.github_activity。"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from hakoniwa import events
from hakoniwa.seal import Sealer


@pytest.mark.asyncio(loop_scope="session")
async def test_github_activity_over_a_range_and_today_unchanged(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime.now(timezone.utc)
    async with pool.acquire() as c:
        for i, (kind, payload, at) in enumerate((
                ("push", {"event": "push", "repo": "example-owner/alife", "commit_count": 3, "branch": "main"}, now - timedelta(days=2)),
                ("workflow_run.failure", {"event": "workflow_run", "repo": "example-owner/alife", "bad": True, "branch": "main"}, now - timedelta(days=1)),
                ("push", {"event": "push", "repo": "example-owner/nenrin", "commit_count": 1, "branch": "main"}, now - timedelta(days=10)))):
            await events.ingest(c, sealer, source="github", kind=kind, actor="test", payload=payload, external_id=f"gh-{i}", occurred_at=at)
        week = await events.github_activity(c, sealer, now - timedelta(days=7), now)
        today = await events.github_today(c, sealer, date.today(), "Asia/Tokyo")
    assert [r["repo"] for r in week["repos"]] == ["example-owner/alife"]                     # 10 天前那次不在 7 天里
    alife = week["repos"][0]
    assert alife["commits"] == 3 and alife["ci_failed"] == 1 and alife["last_ci_failed"]["branch"] == "main"
    assert all("last_ci_failed" not in r for r in today["repos"]) and today["on_date"] == date.today().isoformat()
