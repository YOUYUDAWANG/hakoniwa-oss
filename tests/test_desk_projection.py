"""系统副卡的来源是生成它的卷宗，不能拿快捷动作的目标来结案。"""

from datetime import UTC, datetime, timedelta

import pytest

from hakoniwa import desk_pack, living_desk
from hakoniwa.seal import Sealer


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("action", ["butler_item", "open_dossier"])
@pytest.mark.parametrize("hide_first", [False, True])
async def test_system_dossier_card_closes_its_source_not_its_shortcut(pool, clean, settings, action, hide_first):
    now = datetime(2026, 12, 12, 2, tzinfo=UTC)
    today = now.date()
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        item_id = await conn.fetchval(
            "INSERT INTO butler_items (key, kind, mode, title, status) "
            "VALUES ('link', '叩问', 'suggested', $1, 'open') RETURNING id",
            sealer.seal("是否联络乙"),
        )
        shortcut = ({"kind": action, "item_id": item_id} if action == "butler_item"
                    else {"kind": action, "slug": "mail-a"})
        await living_desk.upsert_dossier(conn, sealer, slug="mail-a", title="寄件甲", priority=90, due_date=today)
        await living_desk.upsert_dossier(conn, sealer, slug="call-b", title="联络乙", priority=50, due_date=today,
                                         status="waiting", action_payload=shortcut)
        desk = await living_desk.get_desk_snapshot(conn, sealer, today_d=today)
        card = desk["manifest"]["curated_cards"][0]
        assert card["id"] == "dossier:call-b" and card["action_payload"] == shortcut

        async def mark(verdict):
            return await living_desk.mark_card(
                conn, sealer, card_id=card["id"], verdict=verdict, today_d=today,
                expected=(desk["version"], desk["updated_at"]), expected_mark_token=card.get("mark_token"),
            )

        if hide_first:
            await mark("hide")
            assert (await living_desk.get_dossier(conn, sealer, "call-b"))["status"] == "waiting"
        await mark("done")
        await mark("hide")
        assert (await living_desk.get_dossier(conn, sealer, "mail-a"))["status"] == "active"
        assert (await living_desk.get_dossier(conn, sealer, "call-b"))["status"] == "resolved"
        assert await conn.fetchval("SELECT status FROM butler_items WHERE id=$1", item_id) == "open"

    pack = await desk_pack.build(pool, sealer, now_dt=now, today_d=today)
    assert [(m["title"], m["he"]) for m in pack["he_marked"]] == [("联络乙", "做完了")]
    assert [d["dossier_slug"] for d in pack["deadlines"] if d["source"] == "卷宗"] == ["mail-a"]


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("explicit", [False, True])
async def test_handmade_secondary_card_uses_only_explicit_link_not_system_id(pool, clean, settings, explicit):
    today = datetime(2026, 12, 12, 2, tzinfo=UTC).date()
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await living_desk.upsert_dossier(conn, sealer, slug="mail-a", title="寄件甲")
        await living_desk.upsert_dossier(conn, sealer, slug="call-b", title="联络乙")
        card = {"id": "dossier:mail-a", "title": "联络乙", "dossier_slug": "mail-a"}
        if explicit:
            card["action_payload"] = {"kind": "open_dossier", "slug": "call-b"}
        desk = await living_desk.update_desk_manifest(
            conn, sealer, manifest={"lead_compass": {"title": "讨论丙"}, "curated_cards": [card]},
            reason_note="", actor="nijika", today_d=today,
        )
        await living_desk.mark_card(conn, sealer, card_id=card["id"], verdict="done", today_d=today,
                                    expected=(desk["version"], desk["updated_at"]))
        assert (await living_desk.get_dossier(conn, sealer, "mail-a"))["status"] == "active"
        expected = "resolved" if explicit else "active"
        assert (await living_desk.get_dossier(conn, sealer, "call-b"))["status"] == expected


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize(("state", "last_target"), [
    ("shown", "mail-a"), ("hidden", "mail-a"), ("displaced", "mail-a"), ("hidden", "call-b"),
    ("last_only", "call-b"),
])
async def test_overnight_dossier_conflict_requires_view_identity_only_when_ambiguous(
    pool, clean, settings, state, last_target,
):
    today = datetime(2026, 12, 12, 2, tzinfo=UTC).date()
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await living_desk.upsert_dossier(conn, sealer, slug="mail-a", title="寄件甲", priority=90)
        await living_desk.upsert_dossier(conn, sealer, slug="call-b", title="联络乙", priority=50)
        cid = "manual-last-night" if state == "last_only" else "dossier:call-b"
        prior = {"id": cid, "title": "昨晚的入口", "action_payload": {"kind": "open_dossier", "slug": last_target}}
        await living_desk.update_desk_manifest(
            conn, sealer, manifest={"lead_compass": {"title": "夜间"}, "curated_cards": [prior]},
            mode="evening", reason_note="", actor="nijika", today_d=today,
        )
        await conn.execute("UPDATE desk_state SET created_at=now()-interval '1 day' WHERE is_current")
        seen = await living_desk.get_desk_snapshot(conn, sealer, today_d=today)
        assert seen["overnight_replaced"] and seen["updated_at"] is None
        assert seen["manifest"]["curated_cards"][0]["id"] == "dossier:call-b"

        async def mark(verdict, expected=None):
            return await living_desk.mark_card(conn, sealer, card_id=cid, verdict=verdict, today_d=today, expected=expected)

        if state == "last_only":
            await mark("hide")
            history = await living_desk.recent_marks(conn, sealer)
            with pytest.raises(ValueError):
                await mark("done", (seen["version"], seen["updated_at"]))
            assert await living_desk.recent_marks(conn, sealer) == history
        elif state == "hidden":
            if last_target == "mail-a":
                with pytest.raises(ValueError):
                    await mark("hide")
                assert not await living_desk.recent_marks(conn, sealer)
                await mark("hide", (seen["version"], seen["updated_at"]))
            else:
                await mark("hide")
            assert (await living_desk.recent_marks(conn, sealer))[0]["he"] == "收起了"
        elif state == "displaced":
            for i in range(4):
                await living_desk.upsert_dossier(conn, sealer, slug=f"other-{i}", title=f"待看{i}", priority=99)
            current = (await living_desk.get_desk_snapshot(conn, sealer, today_d=today))["manifest"]
            assert cid not in [card["id"] for card in [current["lead_compass"], *current["curated_cards"]]]

        if last_target == "mail-a":
            before = await living_desk.recent_marks(conn, sealer)
            with pytest.raises(ValueError):
                await mark("done")
            assert await living_desk.recent_marks(conn, sealer) == before
            assert (await living_desk.get_dossier(conn, sealer, "call-b"))["status"] == "active"
            await mark("done", (seen["version"], seen["updated_at"]))
        else:
            await mark("done")
        assert (await living_desk.get_dossier(conn, sealer, "mail-a"))["status"] == "active"
        assert (await living_desk.get_dossier(conn, sealer, "call-b"))["status"] == "resolved"


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("kind", ["wish", "mail_outbox"])
@pytest.mark.parametrize("same", [True, False])
async def test_rollover_shortcut_must_point_to_the_same_object(pool, clean, settings, kind, same):
    """不同对象即便同卡号、同标题也不能继承收起；同一对象应当保留。"""
    today = datetime(2026, 12, 12, 2, tzinfo=UTC).date()
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        if kind == "wish":
            await living_desk.upsert_wish(conn, sealer, slug="book", title="待看")
            cid, action = "wish:book", {"kind": kind, "slug": "book" if same else "album"}
        else:
            draft = await conn.fetchval(
                """INSERT INTO mail_outbox(account, to_addrs, subject, body, status, created_by)
                   VALUES ('test@example.invalid', $1, $2, $3, 'pending', 'owner:web') RETURNING id""",
                ["nobody@example.invalid"], sealer.seal("待看"), sealer.seal("测试草稿"))
            cid, action = f"outbox:{draft}", {"kind": kind, "outbox_id": draft if same else draft + 1}
        raw = {"id": cid, "title": "待看", "action_payload": action}
        await living_desk.update_desk_manifest(
            conn, sealer, today_d=today, mode="evening",
            manifest={"lead_compass": {"title": "昨夜"}, "curated_cards": [raw]})
        await living_desk.mark_card(conn, sealer, card_id=cid, verdict="hide", today_d=today)
        # 固定原来的物理版戳，只推进读取时钟。
        tomorrow = await conn.fetchval("SELECT created_at FROM desk_state WHERE is_current") + timedelta(days=1)
        morning = await living_desk.get_desk_snapshot(conn, sealer, today_d=tomorrow.date(), now_dt=tomorrow)
        assert morning["overnight_replaced"]
        assert (cid in [c["id"] for c in morning["manifest"]["curated_cards"]]) is not same
        assert ("待看" in morning["marked_titles"]) is same
