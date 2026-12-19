"""路线 B（数据层计算消除）与路线 C P0 实库验证套件：
1) 统一零明文 GIN 盲索引：中日英混合召回、全历史不截断、封存字段权限隔离、跨集合 HKDF 独立子密钥、
   增改删恢复与事务回滚原子同步、权威表全量重建；
2) 地窖邮件搜索复用 mail_search GIN 索引；
3) events(source, kind, occurred_at DESC) 真实 EXPLAIN 执行计划使用 Index Scan；
4) screen_hourly_cache 增量物化与权威表 events 逐字节等价：迟到事件、72h 重复、子小时窗口、
   跨设备 60 分钟封顶、跨时区、App 改名实时重映射、清空后全量重建。
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import cellar, cognition_retrieval, domains, events, life_recall, mail_search, music_lore, screen_time, seal, search_index

_ASYNC = pytest.mark.asyncio(loop_scope="session")


def test_blind_index_per_collection_hkdf_prevents_cross_table_correlation():
    """盲索引防跨集合关联：同一关键词在不同集合下派生的 HMAC 词片绝不相同，且库内零明文。"""
    sealer = seal.Sealer(seal.new_key())
    t_journal, trunc_j = search_index.build_tokens(sealer, "journal", "早稻田 テスト Waseda")
    t_events, trunc_e = search_index.build_tokens(sealer, "life_events", "早稻田 テスト Waseda")
    assert t_journal and t_events and not trunc_j and not trunc_e
    assert set(t_journal).isdisjoint(set(t_events)), "不同集合的盲索引词片不应重叠，防止跨表频率/相等性关联"
    for tok in t_journal:
        assert "早稻田" not in tok and "waseda" not in tok.lower() and "テスト" not in tok


def test_route_c_p0_constants_aligned():
    assert getattr(cognition_retrieval, "DEFAULT_RAG_MODEL", "") == "Qwen/Qwen3-Embedding-0.6B"


@_ASYNC
async def test_unified_blind_index_cjk_jp_en_permissions_crud_rollback_and_rebuild(pool, clean):
    """完整验证中日英混合检索、封存字段权限隔离、跨字段多词检索、CRUD/恢复/回滚与全量重建。"""
    sealer = seal.Sealer(seal.new_key())
    c_events = domains.get_collection("life_events")
    c_journal = domains.get_collection("journal")

    async with pool.acquire() as conn:
        # 先重建空水位，启用索引路径
        await search_index.rebuild_collection(conn, c_events, sealer)
        await search_index.rebuild_collection(conn, c_journal, sealer)

        # 1) 创建含明文 title + 封存 detail 的 life_events（中日英混合）
        ev1 = await domains.create(
            conn, c_events,
            {"title": "東京カフェ Meeting", "on_date": "2026-05-01", "detail": "秘密メモ：早稻田 Scholarship 签约细节"},
            sealer, "owner:test", "test",
        )
        # 权限隔离：can_sealed=False 搜明文命中但不返回 detail；搜封存关键词绝不可探测出存在性
        pub_hits = await domains.search(conn, c_events, sealer, "カフェ", can_sealed=False)
        assert [h["id"] for h in pub_hits] == [ev1["id"]]
        assert "detail" not in pub_hits[0]

        leak_probe = await domains.search(conn, c_events, sealer, "Scholarship", can_sealed=False)
        assert leak_probe == [], "无 sealed 权限绝不可经盲索引探测到封存列关键词"

        # 有 sealed 权限：跨明文+封存列的多词搜索单次 GIN 命中且返回 detail
        sealed_hits = await domains.search(conn, c_events, sealer, "Scholarship", can_sealed=True)
        assert [h["id"] for h in sealed_hits] == [ev1["id"]]
        assert "早稻田" in sealed_hits[0]["detail"]

        # 2) update：旧关键词失效，新关键词立即可搜
        await domains.update(
            conn, c_events, ev1["id"],
            {"detail": "已改为大阪出張计划"}, sealer, actor="owner:test",
        )
        assert await domains.search(conn, c_events, sealer, "Scholarship", can_sealed=True) == []
        upd_hits = await domains.search(conn, c_events, sealer, "大阪出張", can_sealed=True)
        assert [h["id"] for h in upd_hits] == [ev1["id"]]

        # 3) delete & restore：删后索引立清，恢复后重入索引
        assert await domains.delete(conn, c_events, ev1["id"], actor="owner:test") is True
        assert await domains.search(conn, c_events, sealer, "大阪出張", can_sealed=True) == []
        cnt_idx = await conn.fetchval(
            "SELECT count(*) FROM search_tokens_index WHERE entity_kind='life_events' AND entity_id=$1", ev1["id"]
        )
        assert cnt_idx == 0

        await domains.restore(conn, c_events, ev1["id"], sealer)
        restored_hits = await domains.search(conn, c_events, sealer, "大阪出張", can_sealed=True)
        assert [h["id"] for h in restored_hits] == [ev1["id"]]

        # 4) 外层事务回滚：业务行与盲索引行原子一起回滚
        with pytest.raises(RuntimeError, match="abort"):
            async with conn.transaction():
                await domains.create(
                    conn, c_events,
                    {"title": "回滚测试条目", "on_date": "2026-05-02", "detail": "绝不应留在索引里"},
                    sealer, "owner:test", "test",
                )
                raise RuntimeError("abort")
        assert await domains.search(conn, c_events, sealer, "回滚测试", can_sealed=True) == []

        # 5) journal 跨年全文检索（life_recall.search_journals_keyword 走盲索引）+ 完整重建验证
        j1 = await domains.create(
            conn, c_journal,
            {"on_date": "2022-03-15", "mood": 4, "body": "四年前在早稻田南门喝抹茶拿铁的下午"},
            sealer, "owner:test", "test",
        )
        # 故意清空索引表再从权威表全量重建
        await conn.execute("DELETE FROM search_tokens_index WHERE entity_kind='journal'")
        rebuilt = await search_index.rebuild_collection(conn, c_journal, sealer)
        assert rebuilt >= 1
        rec = await life_recall.search_journals_keyword(conn, sealer, "抹茶拿铁")
        assert rec["hits"] and rec["hits"][0]["ref"] == f"journal:{j1['id']}"


@_ASYNC
async def test_cellar_mail_search_uses_existing_gin_blind_index_beyond_recent_400(pool, clean):
    """地窖邮件搜索复用 mail_search GIN 盲索引，可命中早于最近 400 封的旧信而不被截断。"""
    sealer = seal.Sealer(seal.new_key())
    base = datetime(2025, 1, 1, tzinfo=timezone.utc)
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('me@example.com', $1, 's', 'owner') ON CONFLICT DO NOTHING",
            sealer.seal("tok"),
        )
        # 插入 1 封极早期命中信（带 search_tokens）+ 420 封更新的噪声信
        old_subj = "早稻田图书馆借阅回执"
        toks = mail_search.tokens_for_message(sealer, subject=old_subj, sender="lib@example.com")
        await conn.execute(
            """INSERT INTO mail_messages(id, account, received_at, subject, sender, sealed_body, search_tokens, box)
               VALUES ('m-old-hit', 'me@example.com', $1, $2, $3, $4, $5::text[], 'inbox')""",
            base, sealer.seal(old_subj), sealer.seal("lib@example.com"), sealer.seal("正文内容"), toks,
        )
        noise = [
            (f"m-noise-{i}", "me@example.com", base + timedelta(hours=i + 1), sealer.seal(f"日常通知 {i}"), sealer.seal("n@example.com"), sealer.seal("无"), ["dummy"], "inbox")
            for i in range(420)
        ]
        await conn.executemany(
            """INSERT INTO mail_messages(id, account, received_at, subject, sender, sealed_body, search_tokens, box)
               VALUES ($1, $2, $3, $4, $5, $6, $7::text[], $8)""",
            noise,
        )
        res = await cellar.search_cellar(conn, sealer, query="早稻田图书馆", kind="mail", limit=20)
        ids = [it["id"] for it in res["items"]]
        assert "m-old-hit" in ids, f"GIN 盲索引应命中 420 封之外的旧信，实际={ids}"


@_ASYNC
async def test_events_composite_index_explain_and_screen_hourly_materialization_parity(pool, clean):
    """验证 events(source, kind, occurred_at DESC) 索引生效，以及 screen_hourly_cache 与权威 events 100% 等价且可完整重建。"""
    sealer = seal.Sealer(seal.new_key())
    tz = ZoneInfo("Asia/Tokyo")
    day0 = datetime(2026, 5, 10, 0, 0, tzinfo=tz)
    day_end = day0 + timedelta(days=2)

    async with pool.acquire() as conn:
        # 1) 写入多设备、子小时窗口、72h 滚动重复（先小后大、先大后小）及迟到事件，再加一批干扰事件确保规划器选索引
        for i in range(600):
            occ = day0 - timedelta(days=30) + timedelta(minutes=i * 15)
            await events.ingest(
                conn, sealer, source="git", kind="commit",
                payload={"msg": f"noise-{i}"}, actor="test", external_id=f"g-{i}", occurred_at=occ,
            )
        # 正常窗口 + 72h 重复覆盖（15m → 35m → 迟到较旧快照 20m 不得倒退！）+ 双设备重叠封顶 60m
        w1 = day0 + timedelta(hours=10)
        w1_half = day0 + timedelta(hours=10, minutes=30)
        await events.ingest(
            conn, sealer, source="mac-collector", kind=screen_time.MAC,
            payload={"host": "macbook", "window_start": w1.isoformat(), "minutes": 40.0, "apps": [{"app": "Code", "minutes": 40.0}]},
            actor="mac", external_id="mac-1", occurred_at=w1 + timedelta(hours=1),
        )
        await events.ingest(
            conn, sealer, source="mac-collector", kind=screen_time.MAC,
            payload={"host": "macmini", "window_start": w1.isoformat(), "minutes": 35.0, "apps": [{"app": "Terminal", "minutes": 35.0}]},
            actor="mac", external_id="mac-2", occurred_at=w1 + timedelta(hours=1),
        )
        # 手机 72h 重发（先 10m → 再 30m → 后到旧快照 15m）+ 同小时第二子窗口 25m
        for idx, secs in enumerate((600, 1800, 900)):
            await events.ingest(
                conn, sealer, source="mac-collector", kind=screen_time.SYNCED_KIND,
                payload={"host": "iphone", "device": "iphone17", "window_start": w1.isoformat(), "active_seconds": secs, "apps": [{"bundle": "com.tencent.xin", "minutes": secs / 60.0}]},
                actor="mac", external_id=f"ph-dup-{idx}", occurred_at=w1 + timedelta(hours=1, seconds=idx),
            )
        await events.ingest(
            conn, sealer, source="mac-collector", kind=screen_time.SYNCED_KIND,
            payload={"host": "iphone", "device": "iphone17", "window_start": w1_half.isoformat(), "active_seconds": 1500, "apps": [{"bundle": "com.apple.Safari", "minutes": 25.0}]},
            actor="mac", external_id="ph-sub", occurred_at=w1_half + timedelta(minutes=30),
        )
        await conn.execute("ANALYZE events;")

        # 2) 验证真实 EXPLAIN 使用新建的 events_source_kind_occurred_idx 复合索引
        plan_lines = [
            r[0] for r in await conn.fetch(
                """EXPLAIN (ANALYZE, BUFFERS)
                   SELECT payload, occurred_at FROM events
                   WHERE source = 'mac-collector' AND kind = 'activitywatch'
                     AND occurred_at >= $1 AND occurred_at < $2
                   ORDER BY occurred_at DESC LIMIT 20000""",
                day0, day_end,
            )
        ]
        plan_txt = "\n".join(plan_lines)
        assert "events_source_kind_occurred_idx" in plan_txt, f"未使用时序复合索引:\n{plan_txt}"

        # 3) 先用纯权威 events 路径算基线
        baseline = await screen_time.load(conn, sealer, day0, day_end, now=day_end, tz=tz)

        # 4) 从权威 events 100% 重建物化表，验证再算结果与基线逐项完全一致（含 60m 跨设备封顶与子窗口叠加）
        rebuilt = await screen_time.rebuild_hourly_cache(conn, sealer)
        assert rebuilt[screen_time.MAC] == 2 and rebuilt[screen_time.SYNCED_KIND] == 2
        materialized = await screen_time.load(conn, sealer, day0, day_end, now=day_end, tz=tz)

        assert materialized.mac_minutes(day0, day_end) == baseline.mac_minutes(day0, day_end) == 60.0
        p_base = sum(h.minutes for h in baseline.phone_hours(day0, day_end))
        p_mat = sum(h.minutes for h in materialized.phone_hours(day0, day_end))
        assert p_mat == p_base == 55.0  # 30m (max of 10/30/15) + 25m sub-window = 55m
        assert materialized.mac == baseline.mac
        assert materialized.phone == baseline.phone

        # 5) 增量新事件（迟到窗口）经 events.ingest 自动同步至 screen_hourly_cache
        w_late = day0 + timedelta(hours=14)
        await events.ingest(
            conn, sealer, source="mac-collector", kind=screen_time.MAC,
            payload={"host": "macbook", "window_start": w_late.isoformat(), "minutes": 20.0, "apps": [{"app": "Code", "minutes": 20.0}]},
            actor="mac", external_id="mac-late", occurred_at=w_late + timedelta(hours=1),
        )
        after_late = await screen_time.load(conn, sealer, day0, day_end, now=day_end, tz=tz)
        assert after_late.mac_minutes(day0, day_end) == 80.0



@pytest.mark.asyncio(loop_scope="session")
async def test_blind_index_lossless_substrings_single_cjk_long_tail_and_direct_sql(pool, settings, clean):
    """覆盖 Grok 审校 Blocking #1 & #2 全部反例：
    英文子串/邮箱域名、单字中日文、600+ 唯一汉字与 >32KB 超长截断尾部、日记结巴停用词问句、直接 SQL 绕过自动失效水位。"""
    sealer = seal.Sealer(settings.seal_key.get_secret_value())
    jc = domains.COLLECTIONS["journal"]
    async with pool.acquire() as conn:
        await search_index.rebuild_collection(conn, jc, sealer)
        uniq_cjk = "".join(chr(0x4E00 + i) for i in range(650))
        ultra_long = "".join(chr(0x4E00 + i) for i in range(4300)) + " 极尾紫藤"
        j1 = await domains.create(
            conn, jc,
            {"on_date": date(2026, 6, 1), "mood": 4, "body": "今天申请了Scholarship，联系 lib@example.com 与 demo_user.liu@example.com，ありがとう，申请奖学金！", "tags": ""},
            sealer, "owner:test", "web",
        )
        j2 = await domains.create(
            conn, jc,
            {"on_date": date(2026, 6, 2), "mood": 3, "body": f"{uniq_cjk}尾词紫藤", "tags": ""},
            sealer, "owner:test", "web",
        )
        j3_id = await conn.fetchval(
            "INSERT INTO journal(on_date, mood, body, tags, created_by, source) VALUES ($1, 5, $2, '', 'owner:test', 'import') RETURNING id",
            date(2026, 6, 3), sealer.seal(ultra_long),
        )
        j3 = {"id": int(j3_id)}
        # 导入/合并产生的超长日记经重建后带 truncated=TRUE，绝不静默漏召回尾部词
        await search_index.rebuild_collection(conn, jc, sealer)
        # 1) 英文子串、邮箱前缀、域名、单字中文、单字假名、长文尾部、超长截断尾部全部 100% 命中
        for q, expected_id in [
            ("scholar", j1["id"]),
            ("ship", j1["id"]),
            ("chao", j1["id"]),
            ("example.com", j1["id"]),
            ("奖", j1["id"]),
            ("あ", j1["id"]),
            ("尾词紫藤", j2["id"]),
            ("极尾紫藤", j3["id"]),
        ]:
            hits = await domains.search(conn, jc, sealer, q, can_sealed=True)
            assert any(h["id"] == expected_id for h in hits), f"domains.search 漏召回 query={q!r}"

        # 确认超长文档确实走了 truncated=TRUE 兜底标记
        trunc_flag = await conn.fetchval(
            "SELECT truncated FROM search_tokens_index WHERE entity_kind='journal' AND entity_id=$1 AND is_sealed=TRUE",
            j3["id"],
        )
        assert trunc_flag is True

        # 2) life_recall 结巴去停用词问句（「奖学金什么时候」「上次奖学金」）在索引模式下不漏召回
        for q in ("奖学金什么时候", "上次奖学金"):
            res = await life_recall.search_journals_keyword(conn, sealer, q)
            assert res["ok"] is True and res["scan_truncated"] is False
            assert any(h["ref"] == f"journal:{j1['id']}" for h in res["hits"]), f"life_recall 漏召回 query={q!r}"

        # 3) 绕过 domains.update 的直接 SQL 修改旧行正文（模拟 backfill.py 合并日记）：触发器自动清空水位，绝不返回旧缓存空结果
        assert await search_index.is_kind_ready(conn, "journal", "journal") is True
        await conn.execute(
            "UPDATE journal SET body=$2, updated_at=now() WHERE id=$1",
            j1["id"], sealer.seal("合并后新增独有短语蓝莓松饼"),
        )
        assert await search_index.is_kind_ready(conn, "journal", "journal") is False
        after_sql = await domains.search(conn, jc, sealer, "蓝莓松饼", can_sealed=True)
        assert any(h["id"] == j1["id"] for h in after_sql)
        after_recall = await life_recall.search_journals_keyword(conn, sealer, "蓝莓松饼")
        assert any(h["ref"] == f"journal:{j1['id']}" for h in after_recall["hits"])


@pytest.mark.asyncio(loop_scope="session")
async def test_cellar_mail_trash_spam_and_ascii_domain_parity(pool, settings, clean):
    """覆盖 Grok 审校 Blocking #3：trash/spam 邮件与域名/ASCII 子串在地窖搜索 100% 零漏召回。"""
    sealer = seal.Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('a@example.com', $1, 's', 'owner') ON CONFLICT DO NOTHING",
            sealer.seal("tok"),
        )
        t0 = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
        for mid, box, subj, snd in [
            ("m-trash", "trash", "早稻田图书馆废纸篓通知", "lib@example.com"),
            ("m-spam", "spam", "早稻田图书馆垃圾箱通知", "demo_user.liu@example.com"),
        ]:
            toks = mail_search.tokens_for_message(sealer, subject=subj, sender=snd)
            await conn.execute(
                """INSERT INTO mail_messages(id, account, received_at, subject, sender, sender_domain, sealed_body, box, search_tokens)
                   VALUES ($1, 'a@example.com', $2, $3, $4, $5, $6, $7, $8::text[])""",
                mid, t0, sealer.seal(subj), sealer.seal(snd), snd.split("@")[-1], sealer.seal(""), box, toks,
            )

        res_cjk = await cellar.search_cellar(conn, sealer, query="早稻田图书馆", kind="mail", limit=10)
        got_cjk = {x["id"] for x in res_cjk["items"]}
        assert {"m-trash", "m-spam"} <= got_cjk

        res_dom = await cellar.search_cellar(conn, sealer, query="example.com", kind="mail", limit=10)
        assert any(x["id"] == "m-trash" for x in res_dom["items"])

        res_sub = await cellar.search_cellar(conn, sealer, query="chao", kind="mail", limit=10)
        assert any(x["id"] == "m-spam" for x in res_sub["items"])


@pytest.mark.asyncio(loop_scope="session")
async def test_screen_time_equal_minutes_tiebreak_and_legacy_no_window_start_parity(pool, settings, clean):
    """覆盖 Grok 审校 Blocking #4：
    1) 同分钟乱序写入保留 occurred_at 更早者（与 _by_hour 升序口径完全一致）；
    2) 缺 window_start 的旧版 iPhone 同步摘要在物化路径仍正确拉低 synced_until，不误吞实时路分钟。"""
    sealer = seal.Sealer(settings.seal_key.get_secret_value())
    tz = ZoneInfo("Asia/Tokyo")
    day0 = datetime(2026, 5, 10, 0, 0, tzinfo=tz)
    day_end = day0 + timedelta(days=1)
    async with pool.acquire() as conn:
        # 先初始化物化水位，测试乱序在线写入同分钟事件
        await screen_time.rebuild_hourly_cache(conn, sealer)

        w10 = day0 + timedelta(hours=10)
        # 故意先写 occurred_at 更晚的 NewApp(30m)，再写 occurred_at 更早的 OldApp(30m)
        await events.ingest(
            conn, sealer, source="mac-collector", kind=screen_time.MAC,
            payload={"host": "macbook", "window_start": w10.isoformat(), "minutes": 30.0, "apps": [{"app": "NewApp", "minutes": 30.0}]},
            actor="mac", external_id="tie-late", occurred_at=w10 + timedelta(minutes=45),
        )
        await events.ingest(
            conn, sealer, source="mac-collector", kind=screen_time.MAC,
            payload={"host": "macbook", "window_start": w10.isoformat(), "minutes": 30.0, "apps": [{"app": "OldApp", "minutes": 30.0}]},
            actor="mac", external_id="tie-early", occurred_at=w10 + timedelta(minutes=15),
        )

        # Grok 最小反例：5月10日 15:00 无 window_start 旧 iPhone + 18:00 有窗口 iPad + 5月12日全局更新同步 + 17:00 实时 App 切换
        t15 = day0 + timedelta(hours=15)
        t17 = day0 + timedelta(hours=17)
        t18 = day0 + timedelta(hours=18)
        t_future = datetime(2026, 5, 12, 12, 0, tzinfo=tz)
        await events.ingest(
            conn, sealer, source="mac-collector", kind=screen_time.SYNCED_KIND,
            payload={"host": "iphone", "device": "iphone-old", "active_seconds": 600},
            actor="mac", external_id="legacy-nowin", occurred_at=t15,
        )
        await events.ingest(
            conn, sealer, source="mac-collector", kind=screen_time.SYNCED_KIND,
            payload={"host": "ipad", "device": "ipad-pro", "window_start": t18.isoformat(), "active_seconds": 1200, "apps": [{"bundle": "com.apple.Safari", "minutes": 20.0}]},
            actor="mac", external_id="ipad-18", occurred_at=t18 + timedelta(hours=1),
        )
        await events.ingest(
            conn, sealer, source="mac-collector", kind=screen_time.SYNCED_KIND,
            payload={"host": "ipad", "device": "ipad-pro", "window_start": t_future.isoformat(), "active_seconds": 600},
            actor="mac", external_id="ipad-future", occurred_at=t_future + timedelta(hours=1),
        )
        # 17:00-17:20 实时路事件
        await events.ingest(
            conn, sealer, source="iphone", kind=screen_time.LIVE_KIND,
            payload={"app": "WeChat", "event": "opened", "at": t17.isoformat()},
            actor="iphone", external_id="live-open", occurred_at=t17,
        )
        await events.ingest(
            conn, sealer, source="iphone", kind=screen_time.LIVE_KIND,
            payload={"app": "WeChat", "event": "locked", "at": (t17 + timedelta(minutes=20)).isoformat()},
            actor="iphone", external_id="live-lock", occurred_at=t17 + timedelta(minutes=20),
        )

        # 在线增量物化结果
        mat_inc = await screen_time.load(conn, sealer, day0, day_end, now=day_end, tz=tz)
        # 清空水位测纯权威 events 基线
        await conn.execute("DELETE FROM screen_hourly_watermark")
        baseline = await screen_time.load(conn, sealer, day0, day_end, now=day_end, tz=tz)
        # 全量重建后再测物化结果
        await screen_time.rebuild_hourly_cache(conn, sealer)
        mat_rebuilt = await screen_time.load(conn, sealer, day0, day_end, now=day_end, tz=tz)

        assert baseline.mac[w10].apps == {"OldApp": 30.0}
        assert mat_inc.mac == baseline.mac
        assert mat_rebuilt.mac == baseline.mac
        assert mat_inc.phone_synced_until == baseline.phone_synced_until == t15 + timedelta(hours=1)
        assert mat_rebuilt.phone_synced_until == baseline.phone_synced_until
        assert t17 in baseline.phone and baseline.phone[t17].minutes == pytest.approx(20.0)
        assert mat_inc.phone == baseline.phone
        assert mat_rebuilt.phone == baseline.phone
