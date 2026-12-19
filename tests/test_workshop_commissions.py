from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from hakoniwa import workshop_delivery as flow


def watch(**changes):
    delivery = dict(phase="develop", engine="kettu", request="req", steps=[], goal="goal")
    delivery.update(changes)
    return dict(review_policy={"delivery": delivery}, env_id="kettu-studio",
                project="箱庭", title="验收", thread_id="root")


@pytest.mark.parametrize("signals,online,group", [
    ({}, True, "queue"), ({}, False, "issues"),
    (dict(claimed_at="now"), True, "active"),
    (dict(session="s", waiting=True), True, "decision"),
    (dict(phase="blocked"), True, "issues"),
    (dict(phase="done"), False, "results"),
])
def test_owner_commission(signals, online, group):
    item = flow.commission(watch(**signals), SimpleNamespace(open=str), online)
    assert item["group"] == group and item["session"] != "root"
    assert "key_id" not in item


@pytest.mark.asyncio
async def test_only_linked_sessions_and_no_duplicate_steps(monkeypatch):
    from datetime import datetime, timezone
    pool = MagicMock()
    conn = pool.acquire.return_value.__aenter__.return_value
    conn.fetch = AsyncMock(return_value=[dict(tid=t, project="箱庭", at=datetime.now(timezone.utc))
                                         for t in ["s1", "s2", "s3"]])
    step = dict(role="develop", thread="s1", run="r", head="abc", result="ready", evidence="checked")
    monkeypatch.setattr(flow.workshop_state, "_load_nijika_watches",
                        AsyncMock(return_value={"root": watch(steps=[step], session="s2", phase="review")}))
    st = SimpleNamespace(pool=pool, sealer=SimpleNamespace(open=str))
    items = await flow.commissions(st, dict(online=True, threads=[
        dict(thread_id="s3", status="completed"), dict(thread_id="private")]), "kettu-studio")
    assert {i["thread_id"] for i in items} == {"root", "s3"}
    assert "待复核" in next(i for i in items if i["thread_id"] == "s3")["status"]


@pytest.mark.asyncio
async def test_offline_snapshot_keeps_source_and_no_false_running():
    from datetime import datetime, timezone
    pool = MagicMock()
    conn = pool.acquire.return_value.__aenter__.return_value
    conn.fetchval = AsyncMock(return_value={})
    conn.fetch = AsyncMock(return_value=[dict(tid="s", project="箱庭", at=datetime.now(timezone.utc))])
    items = await flow.commissions(SimpleNamespace(pool=pool), dict(online=False, threads=[
        dict(thread_id="s", status="running")]), "kettu-studio")
    assert items[0]["group"] == "issues"
    assert "离线" in items[0]["status"]


@pytest.mark.asyncio
async def test_viewer_cannot_read_commissions():
    from hakoniwa import t3_workspace
    with pytest.raises(t3_workspace.T3ForbiddenError):
        await t3_workspace.api_commissions(None, SimpleNamespace(via="viewer"))
