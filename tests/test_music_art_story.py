"""生成式音乐叙事后端单测与端到端隔离 PG16 生命周期测试。"""

from __future__ import annotations

import base64
from collections import Counter
import io
import json
import random

import httpx
from PIL import Image
import pytest
from starlette.testclient import TestClient

from hakoniwa import atelier, music_art_catalog as mac, music_art_story as mas, music_song_art, nenrin, server
from fakes import FakeNenrin
from test_image_model import SECRET_MARK, _Gateway


def _png(size: tuple[int, int], color: tuple[int, int, int] = (40, 120, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()

pytestmark = pytest.mark.filterwarnings("ignore:The HMAC key is")


def test_compose_story_segments_enforces_stage1_rules_and_orientation():
    base_scene = {
        "scene_no": 1,
        "summary": "拾起弹珠",
        "is_detail_shot": False,
        "dialogue_bubble": "别碰那个！",
        "prompt_fields": {
            "subject": "高松燈穿立绘原版校服拾起弹珠，右上角对白框写「别碰那个！」。",
            "scene": "傍晚下北沢矮墙旁，光线柔和。",
            "camera": "平视中远景，16:10 暖橘光色。",
        },
    }
    segs_none, prm_none = mas.compose_story_segments(
        scene=base_scene, style_key="editorial", orientation="landscape",
        cast_names=["高松燈"], has_anchor=False, dialogue_mode="none",
    )
    assert prm_none["size"] == mac.SIZE
    assert "16:10 横幅插画，单幅完整画面完全铺满无边框" in segs_none["scene"]
    assert "多格分镜、拼图、边框、暗角框" in segs_none["avoid"]
    assert mac.ANIME_PROPORTION_ZH in segs_none["subject"]
    assert "别碰那个" not in segs_none["subject"]
    assert "文字" in segs_none["avoid"]

    segs_min, prm_min = mas.compose_story_segments(
        scene={**base_scene, "scene_no": 2}, style_key="mineral", orientation="portrait",
        cast_names=["高松燈", "篠澤広"], has_anchor=True, dialogue_mode="minimal",
    )
    assert prm_min["size"] == mac.PORTRAIT_SIZE
    assert "9:19.5 竖屏全幅插画，单幅完整画面完全铺满无边框" in segs_min["scene"]
    assert "第 3 张是本故事第 1 幕的视觉锚点" in segs_min["subject"]
    assert "手绘白色漫画对白气泡，里面清晰写着「别碰那个！」" in segs_min["subject"]
    assert "文字" not in segs_min["avoid"]
    assert "多格分镜、拼图、边框、暗角框" in segs_min["avoid"]
    assert "人物双手自然清晰露在身前或道具上" in segs_min["subject"]

    # 局部特写不加全身头身比，0 人物但带锚点时精确排成第 1 张锚点
    detail_segs, _ = mas.compose_story_segments(
        scene={
            "scene_no": 3, "summary": "指尖递盘", "is_detail_shot": True,
            "dialogue_bubble": "", "prompt_fields": {"subject": "两只手托着铁盘极近景。", "scene": "夜桥木凳边。", "camera": "特写。"},
        },
        style_key="bonnard", orientation="landscape",
        cast_names=[], has_anchor=True, dialogue_mode="minimal",
    )
    assert mac.ANIME_PROPORTION_ZH not in detail_segs["subject"]
    assert "第 1 张是本故事第 1 幕的视觉锚点" in detail_segs["subject"]
    assert "文字" in detail_segs["avoid"]


    # 原创人物故事（cast_names 为空且非特写）第 2~N 幕锚点应同时锁定原创主角外貌与穿搭
    orig_segs, _ = mas.compose_story_segments(
        scene={
            "scene_no": 2, "summary": "穿行暴风", "is_detail_shot": False,
            "dialogue_bubble": "", "prompt_fields": {"subject": "黑发短裙少女逆风奔跑。", "scene": "黄昏港口。", "camera": "中景。"},
        },
        style_key="film", orientation="portrait",
        cast_names=[], has_anchor=True, dialogue_mode="none",
    )
    assert "同一原创人物的五官发色发型" in orig_segs["subject"]


def test_select_fair_cast_never_injects_random_unrelated_anime_characters():
    rng = random.Random(20261206)
    # 1) 按歌模式未命中任何内置作品/角色时，严禁从全库随机抽无关动漫角色塞进故事
    for _ in range(30):
        picked = mas.select_fair_cast(artist="Unknown Indie", album="No Match", req_subject="song", count=2, rng=rng)
        assert picked == [], f"按歌未命中时不应随机塞无关角色，实际返回：{picked}"

    # 2) 带空格的日文角色名（如 YouTube Music 常见的「篠澤 広、初星学園、虻瀬犬」）必须精准命中原作角色，绝不随机抽陌生角色
    hiro = mas.select_fair_cast(artist="篠澤 広、初星学園、虻瀬犬", album="め", req_subject="song", rng=rng)
    assert [c["name"] for c in hiro] == ["篠澤広"]
    assert hiro[0]["team"] == "gakumas"
    assert hiro[0]["work"] == "学園アイドルマスター"

    # 3) 若歌手字段模糊但歌曲背景 lore 明确标注角色名，可从 lore 命中对应角色
    from_lore = mas.select_fair_cast(
        artist="初星学園 / 虻瀬犬",
        album="め",
        lore="- 条目：艺术家 篠澤広(CV:川村玲奈)；厂牌 ASOBINOTES",
        req_subject="song",
        rng=rng,
    )
    assert [c["name"] for c in from_lore] == ["篠澤広"]

    # 4) 虹夏同框模式：本曲有原作角色则同框原作角色；未命中时只画虹夏一人，不乱抽全库陌生角色
    nijika_with_song = mas.select_fair_cast(
        artist="篠澤 広、初星学園", req_subject="nijika_cast", count=2, rng=rng,
    )
    assert [c["name"] for c in nijika_with_song] == ["伊地知虹夏", "篠澤広"]
    nijika_solo = mas.select_fair_cast(
        artist="Unknown Indie", req_subject="nijika_cast", count=2, rng=rng,
    )
    assert [c["name"] for c in nijika_solo] == ["伊地知虹夏"]


def test_format_timed_lyrics_parses_cache_t_d_schema_and_grounds_director_prompt():
    raw_lines = [
        {"t": 0, "d": 20020, "text": "め - 初星学園/虻瀬犬/篠澤 広", "sub": "以下歌词翻译由文曲大模型提供"},
        {"t": 20020, "d": 6500, "text": "光の中でさえ 嵐は止まないな", "sub": "即便身处光芒之中 暴风雨也未曾停歇"},
        {"t": 95000, "d": 8000, "text": "わたしは 風 風 風 風 風さ", "sub": "我便是 风 风 风 风 风啊"},
    ]
    text, max_ms, has_lyrics = mas._format_timed_lyrics(raw_lines)  # noqa: SLF001
    assert has_lyrics is True
    assert max_ms == 103000
    assert "光の中でさえ 嵐は止まないな" in text
    assert "わたしは 風 風 風 風 風さ" in text
    assert "[20020ms]" not in text
    assert "文曲大模型" not in text

    prompt = mas._build_director_prompt(  # noqa: SLF001
        title="め",
        artist="Unknown Indie",
        album="Storm EP",
        material={"lyrics": text, "audio_profile": "BPM 132", "lore": "", "mv": "Official MV（YouTube abc）", "duration_ms": 180000},
        cast_spec=[],
        subject_mode="song",
        narrative_mode="film",
        dialogue_mode="none",
        style_key="film",
        scene_count=4,
        orientation="portrait",
    )
    assert "Storm EP" in prompt
    assert "Official MV" in prompt
    assert "紧扣歌曲铁律" in prompt
    assert "song_connection" in prompt
    assert "严禁擅自拉其他动漫作品角色客串" in prompt


class _FakeStoryGateway:
    def __init__(self, gw: _Gateway, *, img_bytes: bytes) -> None:
        self.gw = gw
        self.img_bytes = img_bytes
        self.prompts: list[str] = []
        self.edit_calls: list[bytes] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/images/edits"):
            self.edit_calls.append(req.content)
            return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(self.img_bytes).decode()}]})
        if req.url.path.endswith("/chat/completions"):
            body = json.loads(req.content)
            ask = next(str(m.get("content") or "") for m in body["messages"] if m.get("role") == "user")
            self.prompts.append(ask)
            is_branch = "既定剧情" in ask
            if is_branch:
                scenes = [
                    {
                        "scene_no": 3, "summary": "屋顶转晴", "section_id": "chorus",
                        "start_ms": 60000, "end_ms": 90000, "transition": "cut",
                        "shot_type": "仰角中景", "is_detail_shot": False,
                        "characters": ["千早愛音", "若菜四季"], "dialogue_bubble": "成功啦",
                        "subject": "千早愛音穿着官方立绘原版春装制服站在屋顶水塔阴影边缘张开双臂爽朗大笑，左手紧握银色便携话筒、右手指向放晴云层后洒下的日光；身侧若菜四季稳稳用双手捧着贴满贴纸的小纸箱遥控开关站在水塔阶梯边，两人全身动作与双手五指完全清晰舒展。",
                        "scene": "一场春雨刚停下的教学楼屋顶天台，水泥地面仍留有倒映天色的浅浅水洼，远方洗净的浅蓝晴空与错落城市屋脊沐浴在清亮温和的午后光线里，风向标缓缓转动。",
                        "camera": "低角度仰拍双人中景构图，人物偏左预留大片晴空留白，轻快明澈的新鲜晴日胶片色调，单幅完整无分格。",
                    },
                    {
                        "scene_no": 4, "summary": "击掌谢幕", "section_id": "outro",
                        "start_ms": 90000, "end_ms": 120000, "transition": "breath",
                        "shot_type": "全景", "is_detail_shot": False,
                        "characters": ["千早愛音", "若菜四季"], "dialogue_bubble": "",
                        "subject": "千早愛音与若菜四季穿着官方立绘原版校园制服并肩站在屋顶金属栏杆前侧身对视轻笑，两人各伸出右手在身前空中轻轻击掌定格，另一只手分别自然拿着折叠活动册与黄色发条小鸭摆件，姿态轻松愉悦且全身比例与手指清晰可见。",
                        "scene": "午后柔和暖光洒在天台粗糙水泥围墙、银色通风管道与远处零星飘过的洁白积云之上，微风轻轻吹起两人发梢与百褶裙摆边缘，阳光在栏杆金属面上泛起细腻微光。",
                        "camera": "微广角全景收尾构图，画面右侧与上方预留充足澄澈天空留白，胶片柔和暖白日影与通透空气感，单幅满屏。",
                    },
                ]
            else:
                scenes = [
                    {
                        "scene_no": no, "summary": f"喜剧第{no}幕", "section_id": f"s{no}",
                        "start_ms": (no - 1) * 30000, "end_ms": no * 30000, "transition": "cut" if no == 2 else "dissolve",
                        "shot_type": ["平视中景", "近景", "斜俯中景", "全景"][no - 1], "is_detail_shot": False,
                        "characters": ["千早愛音", "若菜四季"], "dialogue_bubble": "我来！" if no == 2 else "",
                        "subject": f"第{no}幕静止瞬间：千早愛音与若菜四季穿着官方立绘原版校园制服并肩站在春日礼堂红砖长廊台阶外，爱音右手轻扶木制方向标一侧、左手自然拎着节目单垂于身旁，若菜四季双手稳定托着一只黄色发条小鸭摆件站在门框侧边，全身双手清晰自然。",
                        "scene": f"春日中午学校红砖礼堂门前砖道光影斑驳，第{no}幕完全敞开的厚重木门里透出整齐排布的室内木椅，廊下石阶落满被微风吹散的淡粉樱花瓣与温暖日影。",
                        "camera": f"{['平视双人中远景', '斜切构图近景', '高机位轻俯角', '全景留白收束'][no - 1]}，清透柔和的白昼自然日光与轻喜剧日系插画质感，构图舒展无分格。",
                    }
                    for no in range(1, 5)
                ]
            payload = {
                "story_title": "屋顶晴空" if is_branch else "鞠躬小鸭",
                "logline": "平行屋顶结局" if is_branch else "礼堂迎宾闹剧",
                "story_bible": {"outfit_lock": "全员穿立绘原版服装", "key_props": ["木牌"]},
                "scenes": scenes,
            }
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": json.dumps(payload, ensure_ascii=False)}, "finish_reason": "stop"}]})
        return self.gw.handler(req)


def _boot_story_app(monkeypatch, settings, story_gw: _FakeStoryGateway, ref_png: bytes):
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(story_gw.handler), raising=False)
    monkeypatch.setattr(
        atelier, "_fetch_transport",
        httpx.MockTransport(lambda req: httpx.Response(200, content=ref_png, headers={"content-type": "image/png"})),
    )
    return server.build_app(settings.model_copy(update={"dev_owner": True}))


def _setup_gw(tc: TestClient, settings, secret: str) -> dict[str, str]:
    h = {"Origin": settings.origin}
    r = tc.post("/api/butler/config", json={
        "api_key": secret, "base_url": "https://gw.test/v1", "model_deep": "gpt-4o",
        "model_fast": "gpt-4o", "model_image": "gpt-image-2.6", "enabled": True,
    }, headers=h)
    assert r.status_code == 200, r.text
    return h


def _poll_story_until(tc: TestClient, story_id: int, headers: dict[str, str], target_statuses: tuple[str, ...], timeout: float = 12.0) -> dict:
    import time
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = tc.get(f"/api/music/song-art/stories/{story_id}", headers=headers)
        assert r.status_code == 200, r.text
        st = r.json()["story"]
        if st["status"] in target_statuses:
            return st
        time.sleep(0.05)
    raise AssertionError(f"story {story_id} 超时未达到 {target_statuses}")


@pytest.mark.asyncio(loop_scope="session")
async def test_migration_217_tables_exist(pool):
    async with pool.acquire() as conn:
        t1 = await conn.fetchval("SELECT to_regclass('public.music_art_stories')::text")
        t2 = await conn.fetchval("SELECT to_regclass('public.music_art_story_scenes')::text")
    assert t1 == "music_art_stories"
    assert t2 == "music_art_story_scenes"


@pytest.mark.asyncio(loop_scope="session")
async def test_a2_story_lifecycle_branch_redraw_and_delete(pool, clean, settings, monkeypatch):
    secret = f"sk-story-{SECRET_MARK}"
    ref_png = _png((120, 180))   # 竖幅非方图立绘
    res_png = _png((120, 80))    # 横幅非方图结果（w > h）
    gw = _Gateway(secret, res_png)
    gw.set_png(res_png)
    story_gw = _FakeStoryGateway(gw, img_bytes=res_png)

    with TestClient(_boot_story_app(monkeypatch, settings, story_gw, ref_png), client=("127.0.0.1", 5000)) as tc:
        h = _setup_gw(tc, settings, secret)

        # 1) 创建 4 幕轻喜剧故事，验证端到端 A2 首幕锚点 + 第2~4幕并发成图
        r = tc.post("/api/music/song-art/stories", json={
            "song_id": "song-story-1", "title": "ムリムリ進化論", "artist": "Test Artist",
            "orientation": "landscape", "narrative_mode": "comic4", "dialogue_mode": "minimal",
            "style_key": "editorial", "duration_ms": 120000,
            "cast": [{"team": "mygo", "name": "千早愛音"}, {"team": "liella", "name": "若菜四季"}],
        }, headers=h)
        assert r.status_code == 200, r.text
        sid = int(r.json()["story"]["id"])
        tc.portal.call(mas.wait_for_story, sid)

        ready_story = _poll_story_until(tc, sid, h, ("ready", "failed"))
        assert ready_story["status"] == "ready", ready_story
        assert ready_story["ready_count"] == 4
        assert ready_story["anchor_image_id"] == ready_story["scenes"][0]["image_id"]
        assert len(story_gw.edit_calls) == 4

        # 核对第 2~4 幕 atelier_versions.refs 都明确挂有 anchor_image_id
        anchor_id = int(ready_story["anchor_image_id"])

        async def _check_refs_and_idempotency():
            async with server.state.pool.acquire() as conn:
                rows = await conn.fetch(
                    """SELECT s.scene_no, s.atelier_version_id, v.refs
                         FROM music_art_story_scenes s
                         JOIN atelier_versions v ON v.id = s.atelier_version_id
                        WHERE s.story_id = $1 ORDER BY s.scene_no""",
                    sid,
                )
                s1_ver = int(rows[0]["atelier_version_id"])
                for rrow in rows[1:]:
                    refs_list = json.loads(rrow["refs"]) if isinstance(rrow["refs"], str) else list(rrow["refs"])
                    assert any(int(x["image_id"]) == anchor_id for x in refs_list), f"第{rrow['scene_no']}幕缺少首幕锚点"
                before_jobs = await conn.fetchval("SELECT count(*) FROM atelier_jobs")
            # 重复触发第 1 幕完成回调：必须幂等，绝不重复入队第 2~4 幕
            assert await music_song_art.on_atelier_job_finished(server.state, version_id=s1_ver, image_id=anchor_id) is None
            async with server.state.pool.acquire() as conn:
                after_jobs = await conn.fetchval("SELECT count(*) FROM atelier_jobs")
            assert after_jobs == before_jobs

        tc.portal.call(_check_refs_and_idempotency)

        # 2) 从第 2 幕分叉：仅画第 3~4 幕，第 1~2 幕零重画复用母故事图片与母锚点
        br = tc.post(f"/api/music/song-art/stories/{sid}/branch", json={"from_scene": 2, "note": "改成屋顶放晴"}, headers=h)
        assert br.status_code == 200, br.text
        bid = int(br.json()["story"]["id"])
        tc.portal.call(mas.wait_for_story, bid)
        branch_done = _poll_story_until(tc, bid, h, ("ready", "failed"))
        assert branch_done["status"] == "ready", branch_done
        assert branch_done["parent_story_id"] == sid
        assert branch_done["branch_from_scene"] == 2
        assert branch_done["anchor_image_id"] == anchor_id
        assert branch_done["scenes"][0]["image_id"] == ready_story["scenes"][0]["image_id"]
        assert branch_done["scenes"][1]["image_id"] == ready_story["scenes"][1]["image_id"]
        assert branch_done["scenes"][2]["scene_no"] == 3
        assert len(story_gw.edit_calls) == 6  # 4 + 2，第 1~2 幕完全复用

        # 3) 单幕重画（第 2 幕）
        rd = tc.post(f"/api/music/song-art/stories/{sid}/scenes/2/redraw", json={"note": "笑得更开心"}, headers=h)
        assert rd.status_code == 200, rd.text
        redrawn = _poll_story_until(tc, sid, h, ("ready", "failed"))
        assert redrawn["status"] == "ready"
        assert len(story_gw.edit_calls) == 7

        # 4) 列表检索与删除清理
        listed = tc.get("/api/music/song-art/stories?song_id=song-story-1&orientation=landscape", headers=h)
        assert listed.status_code == 200
        assert {x["id"] for x in listed.json()["stories"]} >= {sid, bid}

        del_r = tc.delete(f"/api/music/song-art/stories/{bid}", headers=h)
        assert del_r.status_code == 200
        assert tc.get(f"/api/music/song-art/stories/{bid}", headers=h).status_code == 404


@pytest.mark.asyncio(loop_scope="session")
async def test_atomic_two_phase_anchoring_and_restart_recovery(pool, clean, settings, monkeypatch):
    """独立验证未到首幕前绝不入队第2~N幕，以及重启恢复 anchoring/planning/generating 孤儿任务。"""
    secret = f"sk-story2-{SECRET_MARK}"
    ref_png = _png((120, 180))
    res_png = _png((120, 80))
    gw = _Gateway(secret, res_png)
    story_gw = _FakeStoryGateway(gw, img_bytes=res_png)

    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(story_gw.handler), raising=False)
    monkeypatch.setattr(atelier, "_fetch_transport", httpx.MockTransport(lambda req: httpx.Response(200, content=ref_png, headers={"content-type": "image/png"})))
    monkeypatch.setattr(atelier, "kick", lambda st: None)  # 冻结画桌执行，精确检验首幕锚点交接前队列状态

    with TestClient(_boot_story_app(monkeypatch, settings, story_gw, ref_png), client=("127.0.0.1", 5000)) as tc:
        h = _setup_gw(tc, settings, secret)
        r = tc.post("/api/music/song-art/stories", json={
            "song_id": "song-atomic-1", "title": "星座になれたら", "narrative_mode": "film", "scene_count": 4,
            "duration_ms": 120000, "cast": [{"team": "mygo", "name": "高松燈"}],
        }, headers=h)
        sid = int(r.json()["story"]["id"])
        tc.portal.call(mas.wait_for_story, sid)

        async def _verify_atomic_and_recovery():
            async with server.state.pool.acquire() as conn:
                st_row = await conn.fetchrow("SELECT status, anchor_image_id, atelier_work_id FROM music_art_stories WHERE id = $1", sid)
                assert st_row["status"] == "anchoring" and st_row["anchor_image_id"] is None
                sc_rows = await conn.fetch("SELECT scene_no, atelier_version_id, status FROM music_art_story_scenes WHERE story_id = $1 ORDER BY scene_no", sid)
                assert sc_rows[0]["atelier_version_id"] is not None
                assert all(x["atelier_version_id"] is None for x in sc_rows[1:])

                # 模拟首幕出图完成并故意只改 scene 1 表停在崩溃窗口，交给 resume_pending_stories 接力恢复
                stored1 = await atelier.store_image(conn, res_png, actor="test", role="result", sealer=server.state.sealer)
                await conn.execute(
                    "UPDATE music_art_story_scenes SET status = 'ready', atelier_image_id = $2 WHERE story_id = $1 AND scene_no = 1",
                    sid, int(stored1["id"]),
                )
                # 同时插一条中断的 planning 故事与一条孤儿 generating 故事
                await conn.execute(
                    "INSERT INTO music_art_stories (song_id, title, status) VALUES ('s-dead', '中断曲', 'planning')"
                )
            recovered = await music_song_art.resume_pending(server.state)
            assert recovered >= 2
            async with server.state.pool.acquire() as conn:
                st_after = await conn.fetchrow("SELECT status, anchor_image_id FROM music_art_stories WHERE id = $1", sid)
                assert st_after["status"] == "generating" and int(st_after["anchor_image_id"]) == int(stored1["id"])
                sc_after = await conn.fetch("SELECT atelier_version_id FROM music_art_story_scenes WHERE story_id = $1 ORDER BY scene_no", sid)
                assert all(x["atelier_version_id"] is not None for x in sc_after)
                dead_status = await conn.fetchval("SELECT status FROM music_art_stories WHERE song_id = 's-dead'")
                assert dead_status == "failed"

        tc.portal.call(_verify_atomic_and_recovery)


def test_select_fair_cast_library_match_draws_all_members_uniformly():
    from hakoniwa import music_cast_catalog as mcc
    lib = mcc.library_cast("結束バンド", "")
    assert lib is not None and len(lib.roles_ja) >= 4
    rng = random.Random(42)
    seen: Counter[str] = Counter()
    for _ in range(160):
        picked = mas.select_fair_cast(artist="結束バンド", req_subject="song", count=2, rng=rng)
        assert len(picked) == 2 and picked[0]["name"] != picked[1]["name"]
        for c in picked:
            seen[c["name"]] += 1
    assert set(seen.keys()) == set(lib.roles_ja), f"曲库匹配作品应对全部成员等权抽样，实际仅抽到：{dict(seen)}"
    assert min(seen.values()) >= 25, f"各成员命中分布不应失衡：{dict(seen)}"


@pytest.mark.asyncio(loop_scope="session")
async def test_plan_scenes_rejects_invalid_retry_without_truncation():
    bad_payload = {
        "story_title": "太短",
        "logline": "太短",
        "scenes": [
            {
                "scene_no": 1, "summary": "过短", "section_id": "s1",
                "start_ms": 0, "end_ms": 30000, "transition": "dissolve",
                "shot_type": "中景", "is_detail_shot": False, "characters": [], "dialogue_bubble": "",
                "subject": "太短", "scene": "太短", "camera": "太短",
            },
            {
                "scene_no": 2, "summary": "过短", "section_id": "s2",
                "start_ms": 30000, "end_ms": 60000, "transition": "cut",
                "shot_type": "近景", "is_detail_shot": False, "characters": [], "dialogue_bubble": "",
                "subject": "太短", "scene": "太短", "camera": "太短",
            },
        ],
    }

    from hakoniwa.brain.llm import Config
    cfg = Config(kind="openai", base_url="https://gw.test/v1", api_key="k", model_deep="gpt-4o", model_fast="gpt-4o", enabled=True)

    class _St:
        llm_transport = httpx.MockTransport(
            lambda req: httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": json.dumps(bad_payload, ensure_ascii=False)}, "finish_reason": "stop"}]})
        )

    with pytest.raises(mas.BoardError, match="180~260"):
        await mas._plan_scenes_with_llm(  # noqa: SLF001
            _St(), cfg, "test",
            expected_count=2, start_ms=0, duration_ms=60000, start_scene_no=1,
            dialogue_mode="none", allowed_names=set(),
        )


@pytest.mark.asyncio(loop_scope="session")
async def test_review_regressions_redraw_guard_reconcile_quota_and_delete(pool, clean, settings, monkeypatch):
    """覆盖 Grok 审查 P0/P1 回归：锚点前禁重画后幕、故事恢复不占曲绘配额、已出图断窗补收与删除清理。"""
    secret = f"sk-reg-{SECRET_MARK}"
    ref_png = _png((120, 180))
    res_png = _png((120, 80))
    gw = _Gateway(secret, res_png)
    story_gw = _FakeStoryGateway(gw, img_bytes=res_png)
    monkeypatch.setattr(atelier, "kick", lambda st: None)

    with TestClient(_boot_story_app(monkeypatch, settings, story_gw, ref_png), client=("127.0.0.1", 5000)) as tc:
        h = _setup_gw(tc, settings, secret)

        # 1) 创建故事停在 anchoring：此时重画第 2 幕必须被 400 拒绝且不写入第 2 幕 atelier_version_id
        r = tc.post("/api/music/song-art/stories", json={
            "song_id": "song-reg-1", "title": "reg", "narrative_mode": "comic4", "scene_count": 4,
            "duration_ms": 120000, "cast": [{"team": "mygo", "name": "高松燈"}],
        }, headers=h)
        sid = int(r.json()["story"]["id"])
        tc.portal.call(mas.wait_for_story, sid)

        bad_rd = tc.post(f"/api/music/song-art/stories/{sid}/scenes/2/redraw", json={"note": "提前重画"}, headers=h)
        assert bad_rd.status_code == 400
        assert "首幕锚点" in bad_rd.json()["error"]

        r2 = tc.post("/api/music/song-art/stories", json={
            "song_id": "song-reg-2", "title": "reg2", "narrative_mode": "comic4", "scene_count": 4,
            "duration_ms": 120000, "cast": [{"team": "mygo", "name": "高松燈"}],
        }, headers=h)
        sid2 = int(r2.json()["story"]["id"])
        tc.portal.call(mas.wait_for_story, sid2)

        async def _verify_reconcile_quota_and_cleanup():
            async with server.state.pool.acquire() as conn:
                s2_ver = await conn.fetchval(
                    "SELECT atelier_version_id FROM music_art_story_scenes WHERE story_id = $1 AND scene_no = 2", sid,
                )
                assert s2_ver is None

                # 2) 造出「atelier_jobs 已 done 有 last_image_id，但 scene 1 仍 pending」崩溃窗口 + anchoring 任务已 failed 的故事 sid2
                s1_ver = await conn.fetchval(
                    "SELECT atelier_version_id FROM music_art_story_scenes WHERE story_id = $1 AND scene_no = 1", sid,
                )
                stored_img = await atelier.store_image(conn, res_png, actor="test", role="result", version_id=int(s1_ver), sealer=server.state.sealer)
                await conn.execute(
                    "UPDATE atelier_jobs SET state = 'done', done = 1, last_image_id = $2, finished_at = now() WHERE version_id = $1",
                    int(s1_ver), int(stored_img["id"]),
                )
                s2_1_ver = await conn.fetchval(
                    "SELECT atelier_version_id FROM music_art_story_scenes WHERE story_id = $1 AND scene_no = 1", sid2,
                )
                await conn.execute(
                    "UPDATE atelier_jobs SET state = 'failed', finished_at = now(), error = '重启前已失败' WHERE version_id = $1",
                    int(s2_1_ver),
                )

                # 造 7 条卡住的 planning 故事（超过单张曲绘 RESUME_MAX = 6）+ 1 条新鲜 pending 单张曲绘
                for idx in range(7):
                    await conn.execute(
                        "INSERT INTO music_art_stories (song_id, title, status) VALUES ($1, 'plan-dead', 'planning')",
                        f"dead-s-{idx}",
                    )
                await conn.execute(
                    "INSERT INTO music_song_art (song_id, variant, title, artist, album, status, cast_plan) VALUES ('song-single-fresh', 'song-auto', 't', 'Test', 'al', 'pending', '{}'::jsonb)"
                )

            await music_song_art.resume_pending(server.state)

            async with server.state.pool.acquire() as conn:
                # 故事首幕未回调但已成图的场景被补收并推进到 generating；anchoring 已失败故事不再永久卡死
                st_done = await conn.fetchrow("SELECT status, anchor_image_id, atelier_work_id FROM music_art_stories WHERE id = $1", sid)
                assert st_done["status"] == "generating" and int(st_done["anchor_image_id"]) == int(stored_img["id"])
                wid = int(st_done["atelier_work_id"])
                st2_after = await conn.fetchval("SELECT status FROM music_art_stories WHERE id = $1", sid2)
                assert st2_after == "failed"
                # 单张曲绘没有因为 7 条故事恢复而撞 RESUME_MAX 上限被误标失败
                single_row = await conn.fetchrow("SELECT status, COALESCE(error, '') AS err FROM music_song_art WHERE song_id = 'song-single-fresh'")
                assert single_row["err"] != "服务重启时打断了，再点一次"

            # 3) 验证 delete_story 删除无共享分支的独立故事时会同步取消任务并级联清理 atelier_works
            assert await mas.delete_story(server.state, story_id=sid) is True
            async with server.state.pool.acquire() as conn:
                assert await conn.fetchval("SELECT 1 FROM atelier_works WHERE id = $1", wid) is None

            await music_song_art.wait_for("song-single-fresh", "song-auto", timeout=5.0)

        tc.portal.call(_verify_reconcile_quota_and_cleanup)


@pytest.mark.asyncio(loop_scope="session")
async def test_anchor_image_id_upscales_single_art_to_story_and_delete_preserves_anchor(pool, clean, settings, monkeypatch):
    """带 anchor_image_id 创建故事：第1幕直接锚定 ready（不占新 version），第2~N幕带锚点入队，删除故事不伤原图。"""
    secret = f"sk-anc-{SECRET_MARK}"
    ref_png = _png((120, 180))
    res_png = _png((1080, 1920))
    gw = _Gateway(secret, res_png)
    story_gw = _FakeStoryGateway(gw, img_bytes=res_png)
    monkeypatch.setattr(atelier, "kick", lambda st: None)

    with TestClient(_boot_story_app(monkeypatch, settings, story_gw, ref_png), client=("127.0.0.1", 5000)) as tc:
        h = _setup_gw(tc, settings, secret)

        async def _seed_single_art() -> tuple[int, int]:
            async with server.state.pool.acquire() as conn, conn.transaction():
                wid, vid = await atelier.enqueue_work_version(
                    conn, server.state.sealer,
                    title="单曲原画",
                    segments={"subject": "下北泽 Livehouse 门前拿着吉他袋的少女", "scene": "黄昏微暖霓虹下"},
                    params={"style_key": "nihonga", "size": "852x1846"},
                    refs=[],
                    actor="song_art",
                )
                img = await atelier.store_image(
                    conn, res_png, actor="song_art", role="result", version_id=vid, sealer=server.state.sealer,
                )
                return wid, int(img["id"])

        orig_work_id, anchor_img_id = tc.portal.call(_seed_single_art)

        r = tc.post("/api/music/song-art/stories", json={
            "song_id": "song-anc-1",
            "title": "青春",
            "artist": "結束バンド",
            "orientation": "portrait",
            "narrative_mode": "film",
            "dialogue_mode": "none",
            "scene_count": 4,
            "duration_ms": 120000,
            "anchor_image_id": anchor_img_id,
        }, headers=h)
        assert r.status_code == 200 and r.json()["ok"] is True
        sid = int(r.json()["story"]["id"])
        tc.portal.call(mas.wait_for_story, sid)

        async def _verify_and_delete():
            async with server.state.pool.acquire() as conn:
                st = await mas.get_story(conn, sid)
                assert st is not None
                assert st["status"] == "generating"
                assert st["anchor_image_id"] == anchor_img_id
                assert st["style_key"] == "nihonga"
                assert len(st["scenes"]) == 4
                assert st["scenes"][0]["status"] == "ready"
                assert st["scenes"][0]["image_id"] == anchor_img_id
                assert st["scenes"][1]["status"] == "pending"
                assert st["scenes"][2]["status"] == "pending"
                assert st["scenes"][3]["status"] == "pending"

                s1_ver = await conn.fetchval(
                    "SELECT atelier_version_id FROM music_art_story_scenes WHERE story_id = $1 AND scene_no = 1", sid,
                )
                assert s1_ver is None

            assert await mas.delete_story(server.state, story_id=sid) is True
            async with server.state.pool.acquire() as conn:
                assert await conn.fetchval("SELECT 1 FROM atelier_images WHERE id = $1", anchor_img_id) == 1
                assert await conn.fetchval("SELECT 1 FROM atelier_works WHERE id = $1", orig_work_id) == 1

        tc.portal.call(_verify_and_delete)


def test_story_cast_and_style_strictly_respect_user_drawing_prefs():
    rng = random.Random(20261207)
    # 1. 指定整团（[] 表示全团）+ count="all"：严格只从该团挑，绝不混入别的作品角色
    prefs_band = {"subject": "cast", "cast": {"kessoku": []}, "count": "all"}
    picked_band = mas.select_fair_cast(artist="Unknown Indie", album="No Match", prefs=prefs_band, rng=rng)
    assert len(picked_band) == 4
    assert all(c["team"] == "kessoku" for c in picked_band)

    # 2. 指定单一角色：只画这一人，绝不硬塞随机路人
    prefs_solo = {"subject": "cast", "cast": {"kessoku": ["伊地知虹夏"]}, "count": "auto"}
    picked_solo = mas.select_fair_cast(artist="Unknown Indie", album="No Match", prefs=prefs_solo, rng=rng)
    assert [c["name"] for c in picked_solo] == ["伊地知虹夏"]

    # 3. 按歌未命中即使收藏了别的作品角色，也保持空阵容交由导演按歌原创，绝不串台塞无关动漫角色；指定阵容模式（cast/mix）空 cast 时才回落收藏角色
    prefs_fav = {"subject": "song", "cast": {}, "count": "few", "favorites": ["高松燈", "千早愛音"]}
    assert mas.select_fair_cast(artist="Unknown Indie", album="No Match", prefs=prefs_fav, rng=rng) == []
    picked_fav_cast = mas.select_fair_cast(
        artist="Unknown Indie", album="No Match",
        prefs={"subject": "cast", "cast": {}, "count": "few", "favorites": ["高松燈", "千早愛音"]},
        rng=rng,
    )
    assert set(c["name"] for c in picked_fav_cast) == {"高松燈", "千早愛音"}

    # 4. 单曲锁了角色底牌 Deck：未显式指定 cast 时严格走底牌
    picked_deck = mas.select_fair_cast(
        artist="Unknown Indie", album="No Match",
        prefs={"subject": "song", "cast": {}, "count": "auto"},
        locked_deck={"character_name": "伊地知虹夏", "image_ids": [777]},
        rng=rng,
    )
    assert len(picked_deck) == 1
    assert picked_deck[0]["name"] == "伊地知虹夏"
    assert picked_deck[0]["image_id"] == 777

    # 5. 画风优先级：显式 > 请求轮换池 > 专辑画风 > 全局固定 > 全局轮换池
    prefs_pool = {"style": "limited", "style_fixed": "film", "style_pool": ["pencil", "cel90s"]}
    assert mas._resolve_style_key("nihonga", prefs_pool, album_style_key="bonnard", rng=rng) == "nihonga"  # noqa: SLF001
    assert mas._resolve_style_key("", prefs_pool, req_pool=["editorial"], album_style_key="bonnard", rng=rng) == "editorial"  # noqa: SLF001
    assert mas._resolve_style_key("", prefs_pool, album_style_key="bonnard", rng=rng) == "bonnard"  # noqa: SLF001
    assert mas._resolve_style_key("", {"style": "preset", "style_fixed": "film", "style_pool": ["pencil"]}, rng=rng) == "film"  # noqa: SLF001
    for _ in range(30):
        assert mas._resolve_style_key("", prefs_pool, rng=rng) in {"pencil", "cel90s"}  # noqa: SLF001

    # 6. req_subject 为团键或单个角色名时严禁回落随机全库
    picked_team_subj = mas.select_fair_cast(
        artist="Unknown Indie", album="No Match", req_subject="kessoku",
        prefs={"subject": "song", "cast": {}, "count": "few"}, rng=rng,
    )
    assert len(picked_team_subj) >= 1
    assert all(c["team"] == "kessoku" for c in picked_team_subj)

    picked_role_subj = mas.select_fair_cast(
        artist="Unknown Indie", album="No Match", req_subject="伊地知虹夏",
        prefs={"subject": "song", "cast": {}, "count": "auto"}, rng=rng,
    )
    assert [c["name"] for c in picked_role_subj] == ["伊地知虹夏"]

    # 7. style="auto" 随随机种子正常产出合法目录画风且会随调用变化
    auto_picks = {
        mas._resolve_style_key("", {"style": "auto", "style_fixed": "film", "style_pool": []}, rng=random.Random(seed))  # noqa: SLF001
        for seed in range(1, 25)
    }
    assert len(auto_picks) >= 3


@pytest.mark.asyncio(loop_scope="session")
async def test_plan_scenes_budget_timeout_and_char_tolerance():
    assert mas.BOARD_TIMEOUT >= 240.0
    assert mas.BOARD_MAX_TOKENS >= 24000
    calls: list[dict] = []
    # 第 1 幕 150 字、第 2 幕 300 字：都在合理容差（100~420）内，不应触发第二轮重生成
    payload = {
        "story_title": "晨光车站",
        "logline": "早班电车前的一瞬回望",
        "story_bible": {"outfit_lock": "浅灰校服外套", "key_props": ["白色耳机"]},
        "scenes": [
            {
                "scene_no": 1, "summary": "站台等候", "section_id": "intro",
                "transition": "dissolve", "shot_type": "中景", "is_detail_shot": False,
                "characters": [], "dialogue_bubble": "",
                "subject": "少" * 60, "scene": "站" * 50, "camera": "光" * 40,
            },
            {
                "scene_no": 2, "summary": "风吹发梢", "section_id": "chorus",
                "transition": "cut", "shot_type": "近景", "is_detail_shot": False,
                "characters": [], "dialogue_bubble": "",
                "subject": "风" * 120, "scene": "光" * 100, "camera": "镜" * 80,
            },
        ],
    }

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(json.loads(req.content))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": json.dumps(payload, ensure_ascii=False)}, "finish_reason": "stop"}]},
        )

    from hakoniwa.brain.llm import Config
    cfg = Config(kind="openai", base_url="https://gw.test/v1", api_key="k", model_deep="gpt-4o", model_fast="gpt-4o", enabled=True)

    class _St:
        llm_transport = httpx.MockTransport(handler)

    doc, scenes = await mas._plan_scenes_with_llm(  # noqa: SLF001
        _St(), cfg, "test",
        expected_count=2, start_ms=0, duration_ms=60000, start_scene_no=1,
        dialogue_mode="none", allowed_names=set(),
    )
    assert doc["story_title"] == "晨光车站"
    assert len(scenes) == 2
    assert len(calls) == 1
    assert calls[0].get("max_tokens") == mas.BOARD_MAX_TOKENS



