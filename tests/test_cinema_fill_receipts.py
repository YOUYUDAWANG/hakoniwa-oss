"""补番只用合成的自有片库，走真实 MCP 路由、记单摘要与审计，不接数据库或媒体服务。"""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from hakoniwa import cinema_media, mcp_tools
from hakoniwa.auth import Principal


def _show(title="纸船", tmdb_id=11, season=1, episodes=(2,)):
    return {"title": title, "tmdb_id": tmdb_id, "season": season, "missing_episodes": list(episodes)}


@pytest.fixture
def cinema_fill(monkeypatch):
    saves, audits = [], []

    async def fetchval(sql, *args):
        if "INSERT INTO cinema_media_jobs" in sql:
            return len(saves)
        assert "butler_runs" in sql
        return None

    async def fetch(sql, keys):
        assert "pg_try_advisory_lock" in sql
        return [{"k": key} for key in keys]

    async def execute(sql, *args):
        if "pg_advisory_unlock" in sql:
            return
        assert "INSERT INTO audit_log" in sql
        audits.append(args[-1])

    @asynccontextmanager
    async def acquire():
        yield SimpleNamespace(fetch=fetch, fetchval=fetchval, execute=execute)

    async def fill(audit, replies=(), **scope):
        async def transport(op, payload):
            if op == "library_audit":
                return audit
            assert op == "save_source"
            saves.append(payload["title"])
            reply = replies[len(saves) - 1]
            if isinstance(reply, Exception):
                raise reply
            return reply

        st = SimpleNamespace(
            pool=SimpleNamespace(acquire=acquire), settings=SimpleNamespace(), sealer=None,
            brain=SimpleNamespace(now_fn=lambda: datetime(2026, 1, 1, tzinfo=timezone.utc)),
            cinema_media_transport=transport,
        )
        monkeypatch.setattr(mcp_tools, "_state", st)
        who = Principal(kind="owner", name="synthetic", scopes=frozenset())
        req = Request({"type": "http", "state": {"principal": who}})
        ctx = SimpleNamespace(request_context=SimpleNamespace(request=req))
        out = await mcp_tools.hakoniwa_nijika_cinema("maintain", ctx, action="fill_missing", **scope)
        assert audits == [out["ok"]]
        return out, saves

    return fill


@pytest.mark.parametrize("audit", [{"ok": False, "error": "片库暂不可用"}, {"ok": True}, {"ok": True, "missing_episodes": None}])
async def test_missing_audit_is_not_no_gaps(cinema_fill, audit):
    out, saves = await cinema_fill(audit)
    assert not out["ok"] and out["error"] and not saves


async def test_verified_empty_audit_does_not_trigger_work(cinema_fill):
    out, saves = await cinema_fill({"ok": True, "missing_episodes": []})
    assert out["ok"] and not out["submitted"] and not saves


async def test_no_cross_title_or_wrong_id(cinema_fill):
    rows = [_show("纸船续篇", 12), _show()]
    out, saves = await cinema_fill({"ok": True, "missing_episodes": rows}, [{"ok": True}] * 2, title="纸船", tmdb_id=11)
    assert saves == ["纸船 第2集"]
    assert out["ok"] and out["submitted"][0]["status"] == "submitted"
    assert out["verified"] is False


@pytest.mark.parametrize("scope", [{"title": "纸船", "tmdb_id": 12}, {"title": "纸船", "season": 2}])
async def test_no_wrong_season_or_conflicting_target(cinema_fill, scope):
    out, saves = await cinema_fill({"ok": True, "missing_episodes": [_show()]}, [{"ok": True}], **scope)
    assert not saves and not out["ok"]


async def test_ambiguous_same_title_cannot_be_submitted_by_title_only(cinema_fill):
    rows = [_show(), _show(tmdb_id=12)]
    out, saves = await cinema_fill({"ok": True, "missing_episodes": rows}, [{"ok": True}] * 2, title="纸船")
    assert not saves and not out["ok"]


async def test_failed_receipts_do_not_count_as_submissions_or_trigger_replacement(cinema_fill):
    rows = [_show(episodes=(2, 3, 4))]
    replies = [{"ok": True}, {"ok": False, "error": "没有许可"}, {"ok": True}]
    out, saves = await cinema_fill({"ok": True, "missing_episodes": rows}, replies, title="纸船", limit=2)
    assert not out["ok"] and len(saves) == 2
    assert [row["job_id"] for row in out["submitted"]] == [1]
    assert out["failed"][0]["message"] == "没有许可"
    assert out["verified"] is False


async def test_duplicate_not_new_and_timeout_preserves_old_receipt(cinema_fill):
    rows = [_show(episodes=(2, 3, 4, 5))]
    replies = [{"ok": True}, {"duplicate": True}, cinema_media.CinemaMediaError("超时")]
    out, saves = await cinema_fill({"ok": True, "missing_episodes": rows}, replies, title="纸船")
    assert not out["ok"] and len(saves) == 3
    assert [row["job_id"] for row in out["submitted"]] == [1]
    assert [row["job_id"] for row in out["duplicates"]] == [2]
    assert out["unconfirmed"]["title"] == "纸船 第4集"


@pytest.mark.parametrize("row", [
    _show(season=2), _show(season=0), _show(season=None), _show(episodes=()),
    _show(episodes=[2, "02"]), _show(episodes=[2, None]),
])
async def test_no_submission_when_target_cannot_be_represented(cinema_fill, row):
    out, saves = await cinema_fill({"ok": True, "missing_episodes": [row]}, [{"ok": True}] * 2, title="纸船")
    assert not out["ok"] and not saves


async def test_item_id_cannot_fall_back_to_unrelated_bulk_work(cinema_fill):
    out, saves = await cinema_fill({"ok": True, "missing_episodes": [_show()]}, [{"ok": True}], item_id="ep123")
    assert not out["ok"] and not saves


async def test_failed_only_no_submissions(cinema_fill):
    out, saves = await cinema_fill({"ok": True, "missing_episodes": [_show()]}, [{"ok": False, "error": "无可用来源"}])
    assert not out["ok"] and not out["submitted"] and len(saves) == 1
    assert out["failed"][0]["message"] == "无可用来源"


@pytest.mark.parametrize("scope", [
    {"q": "第3集"}, {"year": "2022"}, {"genre": "历史"}, {"action_json": '{"episodes":[3]}'},
    {"pick": 2}, {"view": "owned"}, {"title": "纸" * 100 + "续篇"}, {"title": "   "},
])
async def test_unsupported_fill_scope_stays_blocked(cinema_fill, scope):
    scope = {"title": "纸船", **scope}
    audit = {"ok": True, "missing_episodes": [_show(), _show("纸" * 100, tmdb_id=12)]}
    out, saves = await cinema_fill(audit, [{"ok": True}] * 2, **scope)
    assert not out["ok"] and "未提交" in out["error"] and not saves


@pytest.mark.parametrize("title", ["🛶" * 95, "e\u0301" * 48])
async def test_trim_but_never_shorten_unicode_target(cinema_fill, title):
    result, saves = await cinema_fill({"ok": True, "missing_episodes": [_show(title)]}, [{"ok": True}], title=f"　{title}  ")
    assert result["ok"] and saves == [f"{title} 第2集"]


@pytest.mark.parametrize("limit", [1, 2])
async def test_complete_capped_plan_checked_before_any_save(cinema_fill, limit):
    title = "e\u0301" * 48
    audit = {"ok": True, "missing_episodes": [_show(title, episodes=(9, 10))]}
    result, saves = await cinema_fill(audit, [{"ok": True}] * 2, title=title, limit=limit)
    if limit == 1:
        assert result["ok"] and saves == [f"{title} 第9集"]
    else:
        assert not result["ok"] and "未提交" in result["error"] and not saves and not result["submitted"]


async def test_long_later_show_does_not_leave_a_partial_submission(cinema_fill):
    audit = {"ok": True, "missing_episodes": [_show(), _show("🛶" * 100, tmdb_id=12)]}
    result, saves = await cinema_fill(audit, [{"ok": True}] * 2)
    assert not result["ok"] and not saves


async def test_batch_scope_counts_all_matching_rows_not_only_the_preview(cinema_fill):
    rows = [_show(f"合成片{i}", tmdb_id=100+i, episodes=(2,)) for i in range(7)]
    out, saves = await cinema_fill({"ok": True, "missing_episodes": rows}, [{"ok": True}] * 7, limit=99)
    assert out["batch_scope"] == {"matched_entries": 7, "planned_entries": 5, "outside_batch": 2}
    assert len(out["missing_shows"]) == len(saves) == 5
    assert "2 条" in out["note"] and not out["verified"]
    assert saves == [f"合成片{i} 第2集" for i in range(5)]


async def test_scope_does_not_include_a_sequel_or_claim_unattempted_work_outside_plan(cinema_fill):
    rows = [_show(episodes=(2, 3, 5, 7, 9)), _show("纸船归航", 12, episodes=(3, 5))]
    replies = [{"ok": True}, cinema_media.CinemaMediaError("超时")]
    out, saves = await cinema_fill({"ok": True, "missing_episodes": rows}, replies, title="纸船", limit=4)
    assert out["batch_scope"] == {"matched_entries": 5, "planned_entries": 4, "outside_batch": 1}
    assert not out["ok"] and saves == ["纸船 第2集", "纸船 第3集"]
    assert out["unconfirmed"] == {"title": "纸船 第3集"}
    assert out["not_attempted"] == [{"title": "纸船 第5集"}, {"title": "纸船 第7集"}]


async def test_full_batch_has_no_implied_remaining_scope(cinema_fill):
    rows = [_show(episodes=(2, 3)), _show("纸船归航", 12)]
    out, saves = await cinema_fill({"ok": True, "missing_episodes": rows}, [{"ok": True}] * 2, tmdb_id=11, limit=2)
    assert out["batch_scope"] == {"matched_entries": 2, "planned_entries": 2, "outside_batch": 0}
    assert len(saves) == 2 and not out["verified"]
