"""P0 一次性情境器物全生命周期、记忆底片只读聚合、P1 事项中枢与灵感琥珀协同回归测试。"""

from __future__ import annotations

import json
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest
from starlette.testclient import TestClient

from hakoniwa import domains, music_lore, server
from hakoniwa.auth import create_key
from hakoniwa.seal import Sealer


@pytest.mark.asyncio(loop_scope="session")
async def test_ephemeral_full_lifecycle_fold_into_day_page_and_readonly_revisit(pool, clean, settings):
    """覆盖完整 6 阶段生命周期：生成 → 使用(KV) → 调整与回退保数据 → 归档折入日页不删数据 → 只读回看防改写 → 分叉开新一章。"""
    async with pool.acquire() as conn:
        read_key = await create_key(conn, "ephem-readonly", ["read"])

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": False})), client=("127.0.0.1", 5000)) as tc:
        assert tc.get("/api/sanctuary/ephemeral").status_code == 401
        assert tc.post(
            "/api/sanctuary/ephemeral/spawn",
            json={"title": "越权", "code_html": "<p>x</p>"},
            headers={"Authorization": f"Bearer {read_key}"},
        ).status_code == 403

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        # 1. 生成（绑定事项锚点与自然止期）
        spawn_res = tc.post(
            "/api/sanctuary/ephemeral/spawn",
            json={
                "title": "及川研 15 分钟发表彩排弦",
                "template_kind": "ribbon",
                "situation": "周五组会 15 分钟声学实验发表",
                "expires_on": "2026-12-01",
                "matter_anchor": {"kind": "goal", "id": "42", "title": "声学实验发表"},
                "code_html": "<div id='v1'>第一版光弦</div>",
                "initial_kv": {"ribbon_state": {"pins": [{"pct": 35, "note": "消融表别跳太快"}]}},
            },
        )
        assert spawn_res.status_code == 201, spawn_res.text
        body = spawn_res.json()
        slug = body["creation"]["slug"]
        assert body["lifecycle"]["status"] == "active"
        assert body["lifecycle"]["template_kind"] == "ribbon"
        assert body["lifecycle"]["matter_anchor"]["title"] == "声学实验发表"

        # 2. 使用阶段写入封存 KV + 列表识别到期提醒（绝不自动删）
        put_kv = tc.put(
            f"/api/sanctuary/creations/{slug}/kv/ribbon_state",
            json={"value": json.dumps({"pins": [{"pct": 35, "note": "消融表别跳太快"}, {"pct": 78, "note": "结论留 2 分钟"}]}, ensure_ascii=False)},
        )
        assert put_kv.status_code == 200, put_kv.text

        listed = tc.get("/api/sanctuary/ephemeral")
        assert listed.status_code == 200
        ld = listed.json()
        active_item = next(x for x in ld["active"] if x["slug"] == slug)
        assert active_item["lifecycle"]["expired_hint"] is True
        assert ld["expired_active_count"] >= 1

        # 3. 调整与退回上一版：版本递增后回退，且 KV 用户数据完好不丢
        upd = tc.patch(
            f"/api/sanctuary/creations/{slug}",
            json={"code_html": "<div id='v2'>第二版光弦</div>", "nijika_words": "把结论段加宽了一点"},
        )
        assert upd.status_code == 200 and upd.json()["version"] == 2
        rev = tc.post(f"/api/sanctuary/creations/{slug}/revert", json={})
        assert rev.status_code == 200 and rev.json()["reverted_to"] == 1
        kv_after_rev = tc.get(f"/api/sanctuary/creations/{slug}/kv/ribbon_state")
        assert kv_after_rev.status_code == 200
        assert "结论留 2 分钟" in kv_after_rev.json()["value"]

        # 4. 归档折入日页（不删任何数据，拒绝后续改写，并进入当日日页）
        fold_day = "2026-12-06"
        folded = tc.post(
            f"/api/sanctuary/ephemeral/{slug}/fold",
            json={
                "folded_day": fold_day,
                "chapter_note": "组会顺利讲完，消融对比表被导师点名认可",
                "state_summary": "记录 2 枚卡壳钉，总排练 14 分半",
            },
        )
        assert folded.status_code == 200, folded.text
        assert folded.json()["data_preserved"] is True
        assert folded.json()["folded_into_day_page"] == fold_day

        listed2 = tc.get("/api/sanctuary/ephemeral").json()
        assert not any(x["slug"] == slug for x in listed2["active"])
        arch_item = next(x for x in listed2["archived"] if x["slug"] == slug)
        assert arch_item["lifecycle"]["chapter_note"] == "组会顺利讲完，消融对比表被导师点名认可"
        assert tc.get(f"/api/sanctuary/creations/{slug}/kv/ribbon_state").status_code == 200
        blocked = tc.put(f"/api/sanctuary/creations/{slug}/kv/ribbon_state", json={"value": "tamper"})
        assert blocked.status_code == 409 and blocked.json()["error"] == "archived_readonly"
        assert tc.put(f"/api/sanctuary/creations/{slug}/kv/_ephemeral_lifecycle", json={"value": "{}"}).status_code == 403
        assert tc.delete(f"/api/sanctuary/creations/{slug}/kv/ribbon_state").status_code == 409
        assert tc.patch(f"/api/sanctuary/creations/{slug}", json={"title": "篡改归档"}).status_code == 409
        assert tc.post(f"/api/sanctuary/creations/{slug}/revert", json={}).status_code == 409
        # /static/lab/<name> 规范化跳转与目录首页直出
        r_redir = tc.get("/static/lab/ephemeral?date=2026-12-06", follow_redirects=False)
        assert r_redir.status_code == 307 and r_redir.headers["location"] == "/static/lab/ephemeral/?date=2026-12-06"
        assert tc.get("/static/lab/ephemeral/").status_code == 200
        assert tc.get("/static/lab/memory-film/").status_code == 200

        # 5. 日页 collect() 自动带入折档印记
        dp = tc.get(f"/api/day-page?date={fold_day}")
        assert dp.status_code == 200, dp.text
        creations = dp.json().get("page", {}).get("creations", [])
        folded_entry = next((x for x in creations if x["slug"] == slug), None)
        assert folded_entry is not None
        assert folded_entry["lifecycle"] == "folded"
        assert "导师点名认可" in folded_entry["chapter_note"]

        # 6. 再次使用：从归档分叉开新一章，旧归档原封不动
        reopened = tc.post(
            f"/api/sanctuary/ephemeral/{slug}/reopen",
            json={"title": "春季学会 20 分钟发表弦", "situation": "准备春季学会终稿答辩", "expires_on": "2027-03-10"},
        )
        assert reopened.status_code == 201, reopened.text
        rd = reopened.json()
        new_slug = rd["creation"]["slug"]
        assert new_slug != slug
        assert rd["lifecycle"]["forked_from"] == slug
        assert rd["lifecycle"]["status"] == "active"
        assert rd["preserved_archive_slug"] == slug
        assert "结论留 2 分钟" in tc.get(f"/api/sanctuary/creations/{slug}/kv/ribbon_state").json()["value"]
        assert tc.put(f"/api/sanctuary/creations/{slug}/kv/ribbon_state", json={"value": "still-locked"}).status_code == 409


@pytest.mark.asyncio(loop_scope="session")
async def test_memory_film_auth_honesty_and_multimodal_threads(pool, clean, settings):
    """记忆底片：强制 sealed 鉴权与 no-store、只用真实多模态原件、跳过 skipped 播放与废纸篓照片、不含录音音频且坐标脱敏。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    tz = ZoneInfo("Asia/Tokyo")
    d1 = date(2026, 11, 12)
    d2 = date(2026, 11, 20)

    async with pool.acquire() as conn:
        read_key = await create_key(conn, "film-no-seal", ["read"])
        t1 = datetime(2026, 11, 12, 22, 15, tzinfo=tz)
        t2 = datetime(2026, 11, 20, 21, 40, tzinfo=tz)
        await conn.execute(
            """INSERT INTO music_plays(owner, play_id, song_id, title, artist, album, duration, listened, position, reason, outcome, started_at)
               VALUES
               ('owner', 'mf-p1', 'song-nevermore', 'Nevermore', '理芽', 'NEW ROMANCER', 220, 215, 220, 'ended', 'finished', $1),
               ('owner', 'mf-p2', 'song-nevermore', 'Nevermore', '理芽', 'NEW ROMANCER', 220, 210, 220, 'ended', 'finished', $2),
               ('owner', 'mf-skip', 'song-skip', 'Skip Track', 'Nobody', '', 200, 3, 3, 'changed', 'skipped', $1)""",
            t1, t2,
        )
        await conn.execute(
            """INSERT INTO music_song_notes(owner, song_key, song_id, title, artist, quote)
               VALUES ('owner', $1, 'song-nevermore', 'Nevermore', '理芽', $2)""",
            music_lore.song_key("Nevermore", "理芽"),
            sealer.seal("雨夜走过下北泽南口时一直单曲循环"),
        )
        dp1 = {
            "journal": [{"body": "傍晚从西早稻田散步回高田马场，秋风很清爽。"}],
            "words": [{"at": "22:20", "text": "实验基线终于跑稳了。"}],
            "places": [{"name": "下北泽"}],
            "photos": {"count": 2, "favorites": 1, "places": [{"name": "下北泽"}]},
        }
        dp2 = {
            "journal": [{"body": "又回到下北泽唱片店取预订黑胶。"}],
            "places": [{"name": "下北泽"}],
        }
        await conn.execute(
            """INSERT INTO day_pages(on_date, version, payload, digest, counts)
               VALUES ($1, 1, $2, 'd1', '{}'::jsonb), ($3, 1, $4, 'd2', '{}'::jsonb)
               ON CONFLICT (on_date, version) DO UPDATE SET payload = EXCLUDED.payload""",
            d1, sealer.seal(json.dumps(dp1, ensure_ascii=False)),
            d2, sealer.seal(json.dumps(dp2, ensure_ascii=False)),
        )
        await conn.execute(
            """INSERT INTO photo_assets(uuid, library, kind, taken_at, on_date, latitude, longitude, place, favorite, trashed)
               VALUES
               ('ph-1', 'mac', 'photo', $1, $2, $3, $4, $5, true, false),
               ('ph-2', 'mac', 'photo', $6, $2, $7, $8, $5, false, false),
               ('ph-trash', 'mac', 'photo', $1, $2, $3, $4, $9, false, true)""",
            t1, d1, sealer.seal("35.66177"), sealer.seal("139.66820"), sealer.seal("下北泽"),
            datetime(2026, 11, 12, 22, 45, tzinfo=tz), sealer.seal("35.70910"), sealer.seal("139.71920"),
            sealer.seal("废纸篓地点"),
        )

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": False})), client=("127.0.0.1", 5000)) as tc:
        assert tc.get("/api/space/memory-film").status_code == 401
        assert tc.get("/api/space/memory-film", headers={"Authorization": f"Bearer {read_key}"}).status_code == 403

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        resp = tc.get("/api/space/memory-film?days=365&date=2026-11-12")
        assert resp.status_code == 200, resp.text
        assert "no-store" in resp.headers.get("cache-control", "")
        data = resp.json()
        assert data["has_real_memories"] is True
        n1 = next(x for x in data["nights"] if x["date"] == "2026-11-12")
        assert any(s["title"] == "Nevermore" for s in n1["songs"])
        assert not any(s["title"] == "Skip Track" for s in n1["songs"])
        assert n1["photos"]["count"] == 2
        assert "废纸篓地点" not in n1["photos"]["places"]
        assert len(n1["route_arc"]) == 2
        for pt in n1["route_arc"]:
            assert 0.0 <= pt[0] <= 1.0 and 0.0 <= pt[1] <= 1.0
        assert any("散步回高田马场" in q["text"] for q in n1["quotes"])
        song_th = next(s for s in data["song_threads"] if s["title"] == "Nevermore")
        assert song_th["dates"] == ["2026-11-20", "2026-11-12"]
        place_th = next(p for p in data["place_threads"] if p["name"] == "下北泽")
        assert place_th["dates"] == ["2026-11-20", "2026-11-12"]
        assert "recordings/audio" not in resp.text and "voices/clip" not in resp.text


@pytest.mark.asyncio(loop_scope="session")
async def test_p1_matter_hub_surfaces_amber_echoes_in_isolated_lane(pool, clean, settings):
    """P1 认知自然协同：事项中枢返回灵感琥珀独立分轨 amber_echoes，严禁与 verified_links 或 text_mentions 混淆。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        g = await domains.create(
            conn,
            domains.get_collection("goals"),
            {"title": "消融实验论文发表", "area": "学习", "status": "进行中", "target_date": "2026-12-18"},
            sealer,
            "owner",
            "test",
        )
        await domains.create(
            conn,
            domains.get_collection("excerpts"),
            {
                "on_date": "2026-12-01",
                "text": "【反直觉假设】消融实验图表先亮失败对照，再给最优配置，听众记忆更牢",
                "source_ref": "知识棱镜 · 待验假设",
                "tags": "灵感琥珀,待验假设,反事实倒置",
            },
            sealer,
            "owner",
            "test",
        )
        gid = g["id"]

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        resp = tc.get(f"/api/space/matter?kind=goal&id={gid}")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert len(body["amber_echoes"]) == 1
        amber = body["amber_echoes"][0]
        assert amber["relation_tier"] == "unverified_amber"
        assert "未验证" in amber["basis_label"]
        assert "消融实验" in amber["title"]
        assert all(x["relation_tier"] == "verified" for x in body["verified_links"])
        assert not any("反直觉假设" in x["title"] for x in body["verified_links"])
        assert not any("反直觉假设" in x["title"] for x in body["text_mentions"])
