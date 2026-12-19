"""ref：相同卡号和版号下，用户的操作只跟随展示时的原件，而不是标题。"""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from starlette.testclient import TestClient

from hakoniwa import living_desk as desk, server
from hakoniwa.seal import Sealer
from tests.test_desk_rollover_identity import _clock


def _request(view, verdict):
    card = view["manifest"]["lead_compass"]
    body = {"card_id": card["id"], "verdict": verdict,
            "expected_version": view["version"], "expected_updated_at": view["updated_at"]}
    if card.get("mark_token"):
        body["expected_mark_token"] = card["mark_token"]
    return body


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("case,shown,current,accept", [
    ("rename", "A", "A", True),
    ("reorder", "AB", "BAB", True),
    ("shrink", "AB", "B", False),
    ("same_name", "A", "B", False),
    ("other_card", "A", "A", False),
    ("lost", "A", "", False),
    ("gained", "", "B", False),
    ("renew", "A", "D", False),
    ("overnight", "B", "C", False),
])
async def test_mark_the_displayed_occurrences_only(pool, clean, settings, monkeypatch, case, shown, current, accept):
    now = datetime(2026, 12, 12, 23, 40, tzinfo=ZoneInfo("Asia/Tokyo"))
    _clock(monkeypatch, lambda: now)
    monkeypatch.setattr(desk, "_renewal_cache", {"day": None, "at": 0.0, "items": []})
    sealer = Sealer(settings.seal_key.get_secret_value())
    app = server.build_app(settings.model_copy(update={"dev_owner": True, "background_loops": False}))
    path = "/api/space/desk"
    with TestClient(app, client=("127.0.0.1", 5000), headers={"Origin": settings.origin}) as client:
        async with pool.acquire() as conn:
            async def due():
                return [row["key"] for row in (await desk.read_due_present(conn, sealer, now.date(), now_dt=now))["items"]]

            await conn.execute(
                """INSERT INTO manual_subscriptions(service, plan, amount, currency, period, next_renewal)
                   SELECT '同牌', '同方案', 1, 'JPY', 'month', $1 FROM generate_series(1, 3)""",
                now.date() + timedelta(days=1),
            )
            # 三笔服务、方案、日期完全相同；正式读取按 next_renewal、id 排序。
            keys = dict(zip("ABC", await due(), strict=True))

            def refs(group, label):
                return [{"kind": "due", "id": keys[k], "label": label} for k in group]

            if case == "overnight":
                await desk.upsert_dossier(conn, sealer, slug="night", title="夜间甲", priority=10)
                card = {"id": "dossier:sample", "title": "夜间甲", "dossier_slug": "night", "evidence_refs": refs("A", "昨夜")}
                await desk.update_desk_manifest(conn, sealer, today_d=now.date(), mode="evening",
                                                manifest={"lead_compass": card})
                await conn.execute("UPDATE desk_state SET created_at=$1 WHERE is_current", now)
                night = client.get(path).json()
                assert client.post(path + "/mark", json=_request(night, "done")).status_code == 200
                now += timedelta(hours=8)
                assert await due() == [keys["B"], keys["C"]]

            if case == "other_card":
                await desk.upsert_dossier(conn, sealer, slug="peer", title="跟进", priority=10,
                                          evidence_refs=refs(shown, "原件"))
            await desk.upsert_dossier(conn, sealer, slug="sample", title="跟进", evidence_refs=refs(shown, "原件"))
            old = client.get(path).json()
            assert old["overnight_replaced"] == (case == "overnight")
            original = await desk.recent_marks(conn, sealer)
            if case == "renew":
                await conn.execute(
                    "UPDATE manual_subscriptions SET next_renewal=next_renewal+1 "
                    "WHERE id=(SELECT min(id) FROM manual_subscriptions)"
                )
                (keys["D"],) = set(await due()) - set(keys.values())
            title = "改名后的跟进" if case == "rename" else "跟进"
            # 缺依据时仅保留一条非到期引用；不能因编号字符串看似相同就推定同一期。
            evidence = refs(current, "改过文案") or [{"kind": "note", "id": keys["A"]}]
            await desk.upsert_dossier(conn, sealer, slug="sample", title=title, evidence_refs=evidence)
            fresh = client.get(path).json()
            verdict = "hide" if case in {"reorder", "lost", "renew", "overnight"} else "done"
            request = _request(old, verdict)
            updated = _request(fresh, verdict)
            for field in ("card_id", "expected_version", "expected_updated_at"):
                assert request[field] == updated[field]
            if case == "other_card":
                # 同名、同一笔到期，但另一卷宗的副卡凭据不能用于主卡。
                (peer,) = old["manifest"]["curated_cards"]
                assert peer["id"] == "dossier:peer"
                request["expected_mark_token"] = peer.get("mark_token")
            before = set(await due())
            res = client.post(path + "/mark", json=request)
            assert res.status_code == (200 if accept else 409), case
            if not accept:
                assert await desk.recent_marks(conn, sealer) == original
                assert set(await due()) == before
                assert (await desk.get_dossier(conn, sealer, "sample"))["status"] == "active"
                assert client.post(path + "/mark", json=updated).status_code == 200
            marks = await desk.recent_marks(conn, sealer)
            done = verdict == "done"
            assert marks[1:] == original and (marks[0]["title"], marks[0]["he"]) == (title, "做完了" if done else "收起了")
            assert (await desk.get_dossier(conn, sealer, "sample"))["status"] == ("resolved" if done else "active")
            assert set(await due()) == before - {keys[k] for k in current}
            if case == "other_card":
                assert (await desk.get_dossier(conn, sealer, "peer"))["status"] == "active"
