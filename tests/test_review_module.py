"""箱庭复盘模块测试（MVP：一日复盘 + 录音复盘，2026-11-14 年轮 ref / ref）：
1. 04:00 切日窗口、确定性聚块成场（<=12m 直连合并 / 同停留点 <=30m 说话人重叠合并）、场型分级与杂音碎块禁调模型；
2. 原话锚点硬校验（>=0.88 滑窗相似度防幻觉门禁）、四维参谋剖析、日语先提示后展开（#974）、跨期前后矛盾核验与 mail 权限隔离；
3. 一日复盘 24h 光谱、未同步指标诚实态、个人账（owner='个人'）与煤炉公司账物理隔离、清醒导师零鸡汤过滤；
4. 单事务可撤销入库（apply-item / undo-item 幂等与回滚）、Sealer 密文落盘与只读旁观（hk_view）防写保护；
5. 真无头 Chrome 浏览器双栏对齐、高亮跳转与响应式交互验证。
"""

from __future__ import annotations

import asyncio
import base64
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import subprocess
from zoneinfo import ZoneInfo

import httpx
import pytest
from starlette.testclient import TestClient

from fakes import FakeHub, FakeNenrin
from hakoniwa import (
    auth,
    domains,
    gcal,
    insight,
    life_recall,
    loop,
    nenrin,
    presence,
    review_hub,
    server,
    viewer,
)
from hakoniwa import confirm_cards as butler_items
from hakoniwa.brain import llm as brain_llm
from hakoniwa.seal import Sealer

JST = ZoneInfo("Asia/Tokyo")
OWNER_HEADERS = {"Cf-Access-Authenticated-User-Email": "owner@example.com"}

_PLATITUDE_WORDS = (
    "今天辛苦了",
    "辛苦啦",
    "已经很棒了",
    "不要太勉强自己",
    "给自己一点掌声",
)


def _setup_external_mocks(monkeypatch):
    fake = FakeNenrin()
    hub = FakeHub()
    real_nenrin = nenrin.NenrinClient
    real_loop = loop.LoopClient
    real_insight = insight.client
    monkeypatch.setattr(server, "NenrinClient", lambda s: real_nenrin(s, transport=httpx.MockTransport(fake.handler)))
    monkeypatch.setattr(loop, "LoopClient", lambda s: real_loop(s, transport=httpx.MockTransport(hub.handler)))
    monkeypatch.setattr(
        insight,
        "client",
        lambda st_cfg, transport=None, timeout=60.0: real_insight(
            st_cfg,
            transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"items": [], "results": [], "content": ""})),
            timeout=timeout,
        ),
    )


async def _insert_recording_chunk(
    conn,
    sealer: Sealer,
    *,
    client_id: str,
    started_at: datetime,
    ended_at: datetime,
    on_date: date,
    transcript: str,
    lang: str = "ja",
    flagged: bool = False,
    device: str = "watch",
) -> None:
    await conn.execute(
        """INSERT INTO day_recordings (client_id, device, started_at, ended_at, on_date, lang, transcript, flagged, created_by)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, 'owner')""",
        client_id,
        device,
        started_at,
        ended_at,
        on_date,
        lang,
        sealer.seal(transcript),
        flagged,
    )


@pytest.mark.asyncio(loop_scope="session")
async def test_session_merging_0400_cutoff_sealer_and_noise_gate(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    review_day = date(2026, 11, 14)

    async with pool.acquire() as conn:
        assert "review" in presence.VALID_POSTURES
        assert presence.POSTURE_LABELS["review"] == "复盘"

        # 停留点：14:55 - 17:00 在早大西早稻田 63 号馆
        await conn.execute(
            """INSERT INTO place_visits (client_id, arrived_at, departed_at, on_date, name, area, created_by)
               VALUES ('pv-waseda-63', $1, $2, $3, $4, $5, 'owner')""",
            datetime(2026, 11, 14, 14, 55, tzinfo=JST),
            datetime(2026, 11, 14, 17, 0, tzinfo=JST),
            review_day,
            sealer.seal("早大西早稻田 63 号馆"),
            sealer.seal("新宿区"),
        )

        # 1) 杂音碎块（<40 有效字符，未标重点）-> 必须归为 noise，且禁调大模型
        await _insert_recording_chunk(
            conn,
            sealer,
            client_id="rec-noise-1",
            started_at=datetime(2026, 11, 14, 12, 5, tzinfo=JST),
            ended_at=datetime(2026, 11, 14, 12, 6, tzinfo=JST),
            on_date=review_day,
            transcript="ありがとうございます、以上です。",
            flagged=False,
        )

        # 2) 三段同场正事对话：
        #    - chunk 1 (15:10-15:25) 与 chunk 2 (15:33-15:45) 间隔 8 分钟 (<=12m) 直连合并；
        #    - chunk 2 (15:45) 与 chunk 3 (16:07-16:18) 间隔 22 分钟 (>12m, <=30m)，但同在 63 号馆且共享「说话人A」-> 继续合并为同一场！
        await _insert_recording_chunk(
            conn,
            sealer,
            client_id="rec-zemi-1",
            started_at=datetime(2026, 11, 14, 15, 10, tzinfo=JST),
            ended_at=datetime(2026, 11, 14, 15, 25, tzinfo=JST),
            on_date=review_day,
            transcript=(
                "说话人A：来週のゼミ発表だけど、実験データの比較グラフを先に結論スライドへ入れた方がいいよ。\n"
                "我：あの、これちょっと厳しいかもしれないんですけど、来週までに頑張ります。"
            ),
            flagged=True,
        )
        await _insert_recording_chunk(
            conn,
            sealer,
            client_id="rec-zemi-2",
            started_at=datetime(2026, 11, 14, 15, 33, tzinfo=JST),
            ended_at=datetime(2026, 11, 14, 15, 45, tzinfo=JST),
            on_date=review_day,
            transcript=(
                "说话人A：サンプリング周波数は最初からずっと48kHzステレオ必須って言ってたよね。\n"
                "我：わかりました、私が水曜の夜までに48kHzで再測定して結果を送ります。"
            ),
            flagged=False,
        )
        await _insert_recording_chunk(
            conn,
            sealer,
            client_id="rec-zemi-3",
            started_at=datetime(2026, 11, 14, 16, 7, tzinfo=JST),
            ended_at=datetime(2026, 11, 14, 16, 18, tzinfo=JST),
            on_date=review_day,
            transcript="说话人A：じゃあ水曜にデータを見てから、発表順を最終決定しよう。",
            flagged=False,
        )

        # 3) 当日凌晨 01:30 的独白闪念（按自然日 00:00–24:00 归入 2026-11-14，不会串进 2026-11-15）
        await _insert_recording_chunk(
            conn,
            sealer,
            client_id="rec-late-monologue",
            started_at=datetime(2026, 11, 14, 1, 30, tzinfo=JST),
            ended_at=datetime(2026, 11, 14, 1, 36, tzinfo=JST),
            on_date=date(2026, 11, 14),
            lang="zh",
            transcript=(
                "我：今晚把箱庭复盘模块的切日边界理清楚了，凌晨一点半录下的这段随口复盘想法必须算在周六这一天里，"
                "明天起来再把音频锚点跟人物档案串联起来。"
            ),
            flagged=False,
        )

        # 先用两个独立数据库连接并发触发首次 sync_recording_sessions，验证事务级 advisory lock 绝不抛 UniqueViolationError
        async with pool.acquire() as c1, pool.acquire() as c2:
            s14_a, s14_b = await asyncio.gather(
                review_hub.sync_recording_sessions(c1, sealer, settings, review_day),
                review_hub.sync_recording_sessions(c2, sealer, settings, review_day),
            )
        assert len(s14_a) == 3
        assert [x["session_key"] for x in s14_a] == [x["session_key"] for x in s14_b]

        sessions_14 = await review_hub.sync_recording_sessions(conn, sealer, settings, review_day)
        sessions_15 = await review_hub.sync_recording_sessions(conn, sealer, settings, date(2026, 11, 15))

        assert sessions_15 == []
        assert len(sessions_14) == 3

        by_kind = {s["session_kind"]: s for s in sessions_14}
        assert set(by_kind.keys()) == {"noise", "substantive", "monologue"}

        zemi = by_kind["substantive"]
        assert zemi["chunk_count"] == 3
        assert zemi["start_time"] == "15:10"
        assert zemi["end_time"] == "16:18"
        assert zemi["place"] == "早大西早稻田 63 号馆"
        assert zemi["flagged"] is True
        assert zemi["ja_active"] is True

        mono = by_kind["monologue"]
        assert mono["start_time"] == "01:30"
        assert mono["on_date"] == "2026-11-14"

        # W2-4：解除程序初判 noise 对手动深度剖析的 400 硬拒，交由强模型按真实原话判断
        noise_id = by_kind["noise"]["id"]
        noise_detail = await review_hub.analyze_recording_session(conn, sealer, settings, noise_id)
        assert noise_detail["session"]["id"] == noise_id

        # 验证数据库内敏感列全部以 Sealer 密文存储（enc:v1:），绝不明文裸奔
        raw_db_row = await conn.fetchrow("SELECT title, place_label, analysis_sealed FROM recording_sessions WHERE id = $1", zemi["id"])
        assert str(raw_db_row["title"]).startswith("enc:v1:")
        assert str(raw_db_row["place_label"]).startswith("enc:v1:")
        assert str(raw_db_row["analysis_sealed"]).startswith("enc:v1:")

        # 验证 life_recall.search_recordings 能检索到聚块成场的对话摘要与结论
        recall_res = await life_recall.search_recordings(conn, sealer, "比較グラフ", limit=10)
        assert recall_res["ok"] is True
        session_refs = [h["ref"] for h in recall_res["hits"]]
        assert f"recording_session:{zemi['id']}" in session_refs
        # 程序初筛不再猜约定（11-15）：「48kHz 重测」只在模型剖析后才成为约定，剖析前靠原始切片找得到
        recall_48 = await life_recall.search_recordings(conn, sealer, "48kHz", limit=10)
        assert any(h["ref"].startswith("recording:rec-zemi-2") for h in recall_48["hits"])

        # 4) 补传更早切片时的合并保状态回归：先入库 10:15 切片并绑定说话人 + applied_items，再补传 10:08 前序切片（<=12m），
        #    重新 sync 后必须吸收合并为同一场（2 段切片），且完整保留原有 speaker_map 与 applied_items
        remerge_day = date(2026, 11, 12)
        await _insert_recording_chunk(
            conn,
            sealer,
            client_id="rec-late-b",
            started_at=datetime(2026, 11, 12, 10, 15, tzinfo=JST),
            ended_at=datetime(2026, 11, 12, 10, 25, tzinfo=JST),
            on_date=remerge_day,
            transcript="说话人B：那我们把排练定在周四晚上八点吧，记得带琴谱。\n我：没问题，周四晚上八点见。",
            lang="zh",
            flagged=True,
        )
        initial_12 = await review_hub.sync_recording_sessions(conn, sealer, settings, remerge_day)
        assert len(initial_12) == 1
        b_sid = initial_12[0]["id"]
        # 「已记下」只看还有效的入库（11-15 起），这里放一条真实存在、状态为 done 的入库记录
        keep_bid = await butler_items.create(
            conn, sealer, run_id=None, key="review:promise:keep", mode="done", kind="待办", title="补传合并保状态",
            why="测试", action={"type": "none"}, undo={"op": "noop"}, status="done",
        )
        await conn.execute(
            """UPDATE recording_sessions
               SET speaker_map = $2::jsonb,
                   applied_items = $3::jsonb,
                   review_state = 'reviewed'
               WHERE id = $1""",
            b_sid,
            {"说话人B": {"name": "喜多郁代", "person_id": None, "is_self": False}},
            {"promise:keep": {"butler_item_id": keep_bid, "applied_at": "2026-11-12T10:30:00Z"}},
        )
        await _insert_recording_chunk(
            conn,
            sealer,
            client_id="rec-early-a",
            started_at=datetime(2026, 11, 12, 10, 5, tzinfo=JST),
            ended_at=datetime(2026, 11, 12, 10, 11, tzinfo=JST),
            on_date=remerge_day,
            transcript="说话人B：这周新曲副歌的和弦走向我想再确认一下。",
            lang="zh",
            flagged=False,
        )
        remerged_12 = await review_hub.sync_recording_sessions(conn, sealer, settings, remerge_day)
        assert len(remerged_12) == 1
        assert remerged_12[0]["id"] == b_sid
        assert remerged_12[0]["chunk_count"] == 2
        assert remerged_12[0]["session_key"] == "2026-11-12:rec-early-a"
        assert remerged_12[0]["speaker_map"]["说话人B"]["name"] == "喜多郁代"
        assert remerged_12[0]["review_state"] == "reviewed"


@pytest.mark.asyncio(loop_scope="session")
async def test_anti_hallucination_anchor_gate_4d_critique_ja_hint_and_mail_scope(pool, clean, settings, monkeypatch):
    _setup_external_mocks(monkeypatch)
    sealer = Sealer(settings.seal_key.get_secret_value())
    review_day = date(2026, 11, 14)

    async with pool.acquire() as conn:
        await brain_llm.save_config(
            conn,
            sealer,
            {
                "kind": "openai",
                "base_url": "https://cpa.example.org/v1",
                "api_key": "sk-test-first-party",
                "model_deep": "gemini-4-carbon-high",
                "model_fast": "gemini-3.8-flash-high",
                "enabled": True,
            },
            "owner",
        )

        prof = await domains.create(
            conn,
            domains.COLLECTIONS["people"],
            {
                "name": "及川先生",
                "aka": "Oikawa",
                "relation": "老师",
                "contact": "oikawa@example.com",
                "note": "声学研究室指导教授",
            },
            sealer,
            "owner",
            "test",
        )
        prof_id = int(prof["id"])

        inter = await domains.create(
            conn,
            domains.COLLECTIONS["interactions"],
            {
                "person_id": prof_id,
                "on_date": "2026-10-28",
                "kind": "见面",
                "summary": "组会确认基线实验只需 16kHz 单声道即可，不必重采立体声。",
            },
            sealer,
            "owner",
            "test",
        )
        inter_ref = f"interaction:{inter['id']}"

        # 种入一封及川先生来信，验证 can_mail=False 与 can_mail=True 的权限边界隔离
        await conn.execute(
            """INSERT INTO mail_accounts (email, refresh_token, scope, connected_by)
               VALUES ('me@example.com', $1, 'gmail.readonly', 'owner')""",
            sealer.seal("rt-test"),
        )
        await conn.execute(
            """INSERT INTO mail_messages (id, account, received_at, sender_domain, subject, sender, status)
               VALUES ('msg-oikawa-01', 'me@example.com', $1, 'example.com', $2, $3, 'done')""",
            datetime(2026, 11, 10, 10, 0, tzinfo=JST),
            sealer.seal("ゼミ資料確認"),
            sealer.seal("及川先生 <oikawa@example.com>"),
        )
        await conn.execute(
            """INSERT INTO mail_info (message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action)
               VALUES ('msg-oikawa-01', 'me@example.com', $1, $2, 'example.com', 'work', $3, $4, true)""",
            datetime(2026, 11, 10, 10, 0, tzinfo=JST),
            sealer.seal("及川先生 <oikawa@example.com>"),
            sealer.seal("确认下周发表只需提交 16kHz 对照表"),
            sealer.seal("周三前发邮件"),
        )

        people_by_id, _, _, _ = await review_hub._load_people_maps(conn, sealer)  # noqa: SLF001
        ctx_no_mail = await review_hub.load_counterparty_context(conn, sealer, [prof_id], people_by_id, can_mail=False)
        ctx_with_mail = await review_hub.load_counterparty_context(conn, sealer, [prof_id], people_by_id, can_mail=True)
        assert inter_ref in ctx_no_mail
        assert "mail:msg-oikawa-01" not in ctx_no_mail
        assert "mail:msg-oikawa-01" in ctx_with_mail

        await _insert_recording_chunk(
            conn,
            sealer,
            client_id="rec-seminar-main",
            started_at=datetime(2026, 11, 14, 15, 10, tzinfo=JST),
            ended_at=datetime(2026, 11, 14, 15, 35, tzinfo=JST),
            on_date=review_day,
            lang="ja",
            flagged=True,
            transcript=(
                "说话人A：来週のゼミ発表だけど、実験データの比較グラフを先に結論スライドへ入れた方がいいよ。\n"
                "我：あの、これちょっと厳しいかもしれないんですけど、来週までに頑張ります。\n"
                "说话人A：サンプリング周波数は最初からずっと48kHzステレオ必須って言ってたよね。\n"
                "我：わかりました、私が水曜の夜までに48kHzで再測定して結果を送ります。"
            ),
        )
        # 第二场用非通用称呼「及川教授」，验证跨场记忆 speaker_aliases
        await _insert_recording_chunk(
            conn,
            sealer,
            client_id="rec-alias-check",
            started_at=datetime(2026, 11, 14, 18, 10, tzinfo=JST),
            ended_at=datetime(2026, 11, 14, 18, 20, tzinfo=JST),
            on_date=review_day,
            lang="zh",
            flagged=True,
            transcript=(
                "及川教授：下周五之前把补充附录也发到研究室群里吧。\n"
                "我：好的，我周四晚上核对完格式就发。"
            ),
        )
        # 创建一把只有 read + sealed（无 mail）作用域的 API Key，核验 GET 详情绝不泄露 mail:* 摘要
        nomail_api_key = await auth.create_key(conn, "review-sealed-nomail", ["read", "sealed"])

    # 单测原话锚点硬门禁：仅抄说话人前缀或超短口头禅（<8 有效字撞长句）必须返回 None
    sample_turns = [
        {"idx": 0, "text": "来週のゼミ発表だけど、実験データの比較グラフを先に結論スライドへ入れた方がいいよ。", "rendered": "说话人A：来週のゼミ発表だけど、実験データの比較グラフを先に結論スライドへ入れた方がいいよ。"},
        {"idx": 1, "text": "わかりました、私が水曜の夜までに48kHzで再測定して結果を送ります。", "rendered": "我：わかりました、私が水曜の夜までに48kHzで再測定して結果を送ります。"},
    ]
    assert review_hub.locate_quote_anchor("说话人A：うん", sample_turns, "") is None
    assert review_hub.locate_quote_anchor("わかりました", sample_turns, "") is None
    exact_loc = review_hub.locate_quote_anchor("水曜の夜までに48kHzで再測定", sample_turns, "")
    assert exact_loc is not None and exact_loc["turn_idx"] == 1
    assert exact_loc["matched_quote"] == "水曜の夜までに48kHzで再測定"

    # 模拟模型返回：故意混入多条编造原话（幻觉锚点）与不存在的 history_ref，验证 >=0.88 门禁精准剔除幻觉
    mock_llm_payload = {
        "title": "63号馆组会：48kHz重测与结论前置",
        "conclusions": [
            {
                "text": "发表需把实验对比图提至首页结论页，并在周三晚前补交 48kHz 立体声重测结果。",
                "quote_anchor": "実験データの比較グラフを先に結論スライドへ入れた方がいいよ",
            },
            {
                "text": "【幻觉结论】双方决定下个月向国际声学顶会投递三篇长文并开源硬件图纸。",
                "quote_anchor": "来月までに国際学会へ三本の論文を投稿してハードウェア図面も公開しよう",
            },
        ],
        "four_dimensions": {
            "my_expression": {
                "conclusion_first": {
                    "verdict": "开头先用『あの、ちょっと厳しいかも』铺垫退路，气势偏弱且未先给可交付节点。",
                    "opening_rewrite": "結論から申し上げますと、水曜夜までに再測定データを揃えて提出いたします。",
                    "quote_anchor": "あの、これちょっと厳しいかもしれないんですけど、来週までに頑張ります。",
                },
                "hedging_and_fillers": [
                    {
                        "issue": "『ちょっと厳しいかもしれないんですけど』属于典型试探软化前缀",
                        "better": "直接陈述水曜夜交付以及需要的算力条件",
                        "quote_anchor": "あの、これちょっと厳しいかもしれないんですけど、来週までに頑張ります。",
                    }
                ],
                "ja_corrections": [
                    {
                        "hint": "对导师汇报进度时，避免『ちょっと厳しいかも＋頑張ります』口语组合；试着用『〜までに目処をつけます』表达具体把握。",
                        "natural_ja": "スケジュールはタイトですが、水曜の夜までに再測定の目処をつけて共有いたします。",
                        "why": "『目処をつける』比单纯喊『頑張ります』更显研究推进的掌控感。",
                        "quote_anchor": "あの、これちょっと厳しいかもしれないんですけど、来週までに頑張ります。",
                    },
                    {
                        "hint": "【幻觉日语订正】剧本里根本没说过这句话",
                        "natural_ja": "御社の見積書を拝見いたしました。",
                        "why": "商务敬语",
                        "quote_anchor": "会社の見積もりをさっき見ましたよ。",
                    },
                ],
            },
            "my_gaps": {
                "items": [
                    {
                        "category": "漏追问",
                        "point": "对方临时将采样标准拔高到 48kHz 立体声，我方直接全盘接下重测，未当场核对旧基线是否作废。",
                        "remedy": "补发消息确认仅主实验重采 48kHz、消融实验沿用 16kHz。",
                        "followup_draft": "及川先生、念のため確認させてください。48kHzステレオでの再測定はメイン実験のみでよろしいでしょうか？",
                        "quote_anchor": "わかりました、私が水曜の夜までに48kHzで再測定して結果を送ります。",
                    },
                    {
                        "category": "过度承诺",
                        "point": "【幻觉漏洞】不该答应自费购买十台麦克风阵列",
                        "remedy": "撤回采购",
                        "followup_draft": "买不起",
                        "quote_anchor": "自腹でマイクアレイを十台買ってきます。",
                    },
                ]
            },
            "counterparty_gaps": {
                "items": [
                    {
                        "category": "跨期前后矛盾",
                        "speaker": "及川先生",
                        "point": "今天声称『从一开始就要求 48kHz 立体声』，但 10-28 组会明确说过 16kHz 单声道即可。",
                        "history_ref": inter_ref,
                        "quote_anchor": "サンプリング周波数は最初からずっと48kHzステレオ必須って言ってたよね。",
                    },
                    {
                        "category": "跨期前后矛盾",
                        "speaker": "及川先生",
                        "point": "引用了编造的旧记录编号，应剥离假 history_ref 但保留真实原话指摘",
                        "history_ref": "interaction:999999",
                        "quote_anchor": "実験データの比較グラフを先に結論スライドへ入れた方がいいよ。",
                    },
                    {
                        "category": "跨期前后矛盾",
                        "speaker": "及川先生",
                        "point": "与 11-10 邮件里说的 16kHz 对照表口径不一致",
                        "history_ref": "mail:msg-oikawa-01",
                        "quote_anchor": "サンプリング周波数は最初からずっと48kHzステレオ必須って言ってたよね。",
                    },
                    {
                        "category": "说话人张冠李戴",
                        "speaker": "及川先生",
                        "point": "【幻觉归属】把本人的台词塞进对方的漏洞里，必须拦截丢弃",
                        "quote_anchor": "わかりました、私が水曜の夜までに48kHzで再測定して結果を送ります。",
                    },
                ]
            },
            "info_analysis": {
                "facts": [
                    {
                        "text": "下周组会发表需要把对比图放到结论页最前面",
                        "domain": "目标",
                        "quote_anchor": "実験データの比較グラフを先に結論スライドへ入れた方がいいよ。",
                    }
                ],
                "verify": [
                    {
                        "text": "核实 48kHz 立体声是否真为全组硬性规定",
                        "quote_anchor": "サンプリング周波数は最初からずっと48kHzステレオ必須って言ってたよね。",
                    }
                ],
                "subtext": [
                    {
                        "text": "导师希望在正式发表前用更高规格数据堵住审稿质疑",
                        "quote_anchor": "実験データの比較グラフを先に結論スライドへ入れた方がいいよ。",
                    }
                ],
                "delta": {
                    "score": "high",
                    "summary": "今天辛苦了！明确了周三晚重测 48kHz 与首页放对比图两项硬动作。",
                },
            },
        },
        "promises": [
            {
                "direction": "我答应的",
                "what": "周三晚前完成 48kHz 立体声重测并发送结果",
                "due": "2026-11-18",
                "speaker": "我",
                "quote_anchor": "わかりました、私が水曜の夜までに48kHzで再測定して結果を送ります。",
            },
            {
                "direction": "对方答应的",
                "what": "【幻觉承诺】答应给一百万日元研究奖金",
                "due": "2026-11-20",
                "speaker": "及川先生",
                "quote_anchor": "百万円の研究ボーナスを来週振り込みます。",
            },
        ],
        "people_increments": [
            {
                "person_name": "及川先生",
                "kind": "见面",
                "summary": "讨论下周发表结构，要求补测 48kHz 立体声对比图",
                "note_append": "关注结论先行与 48kHz 采样规格",
                "quote_anchor": "サンプリング周波数は最初からずっと48kHzステレオ必須って言ってたよね。",
            }
        ],
    }

    def _llm_handler(req: httpx.Request) -> httpx.Response:
        # 校验发送给模型的 prompt 已包含绑定后的历史核对底册（含 10-28 往来与来信）
        req_body = json.loads(req.content.decode("utf-8"))
        all_msgs = "\n".join(str(m.get("content") or "") for m in req_body.get("messages") or [])
        assert inter_ref in all_msgs
        assert "mail:msg-oikawa-01" in all_msgs
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": json.dumps(mock_llm_payload, ensure_ascii=False)},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 320, "completion_tokens": 480},
            },
        )

    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(_llm_handler), raising=False)

    s = settings.model_copy(update={"dev_owner": True})
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        hdrs = {**OWNER_HEADERS, "Origin": s.origin}

        r_list = tc.get("/api/space/review/sessions?date=2026-11-14", headers=OWNER_HEADERS)
        assert r_list.status_code == 200
        sessions = r_list.json()["sessions"]
        assert len(sessions) == 2
        main_sess = sessions[0]
        second_sess = sessions[1]

        # 1) 通用代号「说话人A」绑定到及川先生 -> 本场生效、立即刷新左栏人物增量 person_id，且不污染全局 speaker_aliases
        r_bind_generic = tc.post(
            "/api/space/review/bind-speaker",
            headers=hdrs,
            json={"session_id": main_sess["id"], "raw_speaker": "说话人A", "person_id": prof_id},
        )
        assert r_bind_generic.status_code == 200
        bound_sess = r_bind_generic.json()["session"]
        bound_turns = bound_sess["turns"]
        assert bound_turns[0]["speaker_label"] == "及川先生"
        assert bound_turns[0]["person_id"] == prof_id
        assert bound_sess["analysis"]["people_increments"][0]["person_id"] == prof_id
        assert bound_sess["analysis"]["people_increments"][0]["person_name"] == "及川先生"

        # 2) 非通用称呼「及川教授」绑定到及川先生 -> 写入 speaker_aliases 供后续场次自动对号入座
        r_bind_alias = tc.post(
            "/api/space/review/bind-speaker",
            headers=hdrs,
            json={"session_id": second_sess["id"], "raw_speaker": "及川教授", "person_id": prof_id},
        )
        assert r_bind_alias.status_code == 200

        # 3) 触发四维深度参谋剖析：校验反幻觉锚点门禁 + 历史交叉核验 + 日语先提示后展开
        r_an = tc.post(f"/api/space/review/sessions/{main_sess['id']}/analyze", headers=hdrs, json={})
        assert r_an.status_code == 200
        an_sess = r_an.json()["session"]
        assert an_sess["title"] == "63号馆组会：48kHz重测与结论前置"
        assert an_sess["review_state"] == "ready"

        analysis = an_sess["analysis"]
        assert analysis["source"] == "llm_verified"
        assert analysis["dropped_hallucinated_anchors"] == 5

        # 编造锚点与说话人颠倒项全部被拦下，真原话锚点精确对齐 turn_idx
        assert len(analysis["conclusions"]) == 1
        assert analysis["conclusions"][0]["turn_idx"] == 0
        assert analysis["conclusions"][0]["similarity"] >= 0.88

        ja_list = analysis["four_dimensions"]["my_expression"]["ja_corrections"]
        assert len(ja_list) == 1
        assert "目処" in ja_list[0]["hint"]
        assert ja_list[0]["hint"] != ja_list[0]["natural_ja"]
        assert ja_list[0]["turn_idx"] == 1

        my_gaps = analysis["four_dimensions"]["my_gaps"]["items"]
        assert len(my_gaps) == 1
        assert "48kHzステレオでの再測定" in my_gaps[0]["followup_draft"]
        assert my_gaps[0]["turn_idx"] == 3

        cp_gaps = analysis["four_dimensions"]["counterparty_gaps"]["items"]
        assert len(cp_gaps) == 3
        assert cp_gaps[0]["history_ref"] == inter_ref
        assert "16kHz" in cp_gaps[0]["history_excerpt"]
        # 假造的 interaction:999999 被剥离为空串，绝不冒充已核实历史
        assert cp_gaps[1]["history_ref"] == ""
        assert cp_gaps[1]["history_excerpt"] == ""
        # Owner 具备 mail 作用域时可见 mail:msg-oikawa-01 对照
        assert cp_gaps[2]["history_ref"] == "mail:msg-oikawa-01"
        assert "16kHz" in cp_gaps[2]["history_excerpt"]

        # 4) 不具备 mail 作用域的 API Key 读取同一场详情 -> mail:* 引用摘要必须被干净剥除
        r_nomail = tc.get(
            f"/api/space/review/sessions/{main_sess['id']}",
            headers={"Authorization": f"Bearer {nomail_api_key}"},
        )
        assert r_nomail.status_code == 200
        nm_cp_gaps = r_nomail.json()["session"]["analysis"]["four_dimensions"]["counterparty_gaps"]["items"]
        assert nm_cp_gaps[0]["history_ref"] == inter_ref
        assert nm_cp_gaps[2]["history_ref"] == ""
        assert nm_cp_gaps[2]["history_label"] == ""
        assert nm_cp_gaps[2]["history_excerpt"] == ""

        # W2-5：不再用 _PLATITUDE_RE 正则擅自删改模型正文，完整保留模型输出的 delta 结论
        assert "周三晚重测 48kHz" in analysis["four_dimensions"]["info_analysis"]["delta"]["summary"]

        # W2-3 & W2-4 回归：修正 ASR 错字 + 原生 turn_idx 直接精准回锚，且 casual 场次不再静默清空 my_gaps / counterparty_gaps
        w2_turns = [
            {"idx": 0, "is_self": True, "speaker_label": "我", "person_id": None, "text": "克劳德考德把接口改完之后我们再跑一次"},
            {"idx": 1, "is_self": False, "speaker_label": "及川教授", "person_id": prof_id, "text": "阿帕奇那边的日志下周一确认一下"},
        ]
        w2_raw = {
            "conclusions": [{"text": "确认先用 Claude Code 改接口", "turn_idx": 0, "quote_anchor": "Claude Code 把接口改完之后再跑一次"}],
            "four_dimensions": {
                "my_gaps": {"items": [{"category": "逻辑断层", "point": "没约定回归验收标准", "remedy": "补一句测试范围", "turn_idx": 0, "quote_anchor": "Claude Code 把接口改完"}]},
                "counterparty_gaps": {"items": [{"category": "回避焦点", "speaker": "及川教授", "point": "Apache 日志具体负责人未明", "turn_idx": 1, "quote_anchor": "Apache 那边日志下周一确认"}]},
                "info_analysis": {"facts": [], "verify": [], "subtext": [], "delta": {"score": "high", "summary": "有推进"}},
            },
            "promises": [],
            "people_increments": [],
        }
        w2_out = review_hub.validate_and_anchor_analysis(
            w2_raw, turns=w2_turns, full_text="", session_kind="casual", ja_active=False, history_catalog={},
        )
        assert len(w2_out["conclusions"]) == 1 and w2_out["conclusions"][0]["turn_idx"] == 0
        assert len(w2_out["four_dimensions"]["my_gaps"]["items"]) == 1
        assert len(w2_out["four_dimensions"]["counterparty_gaps"]["items"]) == 1

        assert len(analysis["promises"]) == 1
        assert analysis["promises"][0]["due"] == "2026-11-18"
        assert analysis["promises"][0]["turn_idx"] == 3

    async with pool.acquire() as conn:
        alias_rows = await conn.fetch("SELECT alias_name, person_id FROM speaker_aliases")
        alias_map = {r["alias_name"]: int(r["person_id"]) for r in alias_rows}
        assert "说话人A" not in alias_map
        assert alias_map.get("及川教授") == prof_id


@pytest.mark.asyncio(loop_scope="session")
async def test_daily_review_personal_finance_isolation_honest_kpis_and_sober_mentor(pool, clean, settings, monkeypatch):
    _setup_external_mocks(monkeypatch)
    sealer = Sealer(settings.seal_key.get_secret_value())

    async with pool.acquire() as conn:
        await brain_llm.save_config(
            conn,
            sealer,
            {
                "kind": "openai",
                "base_url": "https://cpa.example.org/v1",
                "api_key": "sk-test-daily",
                "model_deep": "gemini-4-carbon-high",
                "model_fast": "gemini-3.8-flash-high",
                "enabled": True,
            },
            "owner",
        )

        await gcal.write_local(
            conn,
            sealer,
            {"title": "声学论文实验复核", "date": "2026-11-14", "time": "14:00", "end": "16:00", "location": "63号馆"},
        )

        # 挂账 3 天未兑现的约定（due = 2026-11-11）
        overdue_p = await domains.create(
            conn,
            domains.COLLECTIONS["promises"],
            {"direction": "我答应的", "what": "补交声学实验误差分析表", "due": "2026-11-11"},
            sealer,
            "owner",
            "test",
        )

        # 个人花销 vs 煤炉公司经营账（必须严格物理隔离）
        await domains.create(
            conn,
            domains.COLLECTIONS["transactions"],
            {
                "on_date": "2026-11-14",
                "direction": "支出",
                "amount": 1580,
                "currency": "JPY",
                "category": "餐饮",
                "merchant": "松屋",
                "owner": "个人",
                "note": "晚饭牛丼",
            },
            sealer,
            "owner",
            "test",
        )
        usd_tx = await domains.create(
            conn,
            domains.COLLECTIONS["transactions"],
            {
                "on_date": "2026-11-14",
                "direction": "收入",
                "amount": 50,
                "currency": "USD",
                "category": "其他",
                "merchant": "稿费分账",
                "owner": "个人",
                "note": "美元个人进账",
            },
            sealer,
            "owner",
            "test",
        )
        await domains.create(
            conn,
            domains.COLLECTIONS["transactions"],
            {
                "on_date": "2026-11-14",
                "direction": "支出",
                "amount": 48000,
                "currency": "JPY",
                "category": "公司经营",
                "merchant": "駿河屋",
                "owner": "公司",
                "note": "煤炉进货严禁混进个人复盘",
            },
            sealer,
            "owner",
            "test",
        )

        await _insert_recording_chunk(
            conn,
            sealer,
            client_id="rec-daily-1",
            started_at=datetime(2026, 11, 14, 15, 0, tzinfo=JST),
            ended_at=datetime(2026, 11, 14, 15, 20, tzinfo=JST),
            on_date=date(2026, 11, 14),
            lang="zh",
            flagged=True,
            transcript=(
                "导师：下周把实验误差表跟主图一起发出来吧。\n"
                "我：好，我明天晚上整理完误差表发给您。"
            ),
        )

        # 先直接用固定 today_d=2026-11-14 验证确定性日复盘与逾期天数计算
        snap = await review_hub.build_daily_review(
            conn,
            sealer,
            settings,
            on_d=date(2026, 11, 14),
            today_d=date(2026, 11, 14),
            now_dt=datetime(2026, 11, 14, 22, 30, tzinfo=JST),
            refresh_mentor=False,
        )

        assert snap["ok"] is True
        assert snap["kpis"]["mac_screen"]["synced"] is False
        assert snap["kpis"]["mac_screen"]["display"] == "未同步"
        assert snap["kpis"]["phone_screen"]["synced"] is False
        assert snap["kpis"]["phone_screen"]["display"] == "未同步"
        assert snap["kpis"]["sleep"]["synced"] is False
        assert snap["kpis"]["sleep"]["display"] == "未同步"

        # 个人账只算 ¥1,580 支出与个人美元进账（按公开汇率折算 JPY 或离线保留原币），煤炉 ¥48,000 绝不混入
        assert snap["kpis"]["personal_spend"]["expense_jpy"] == 1580
        if usd_tx["currency"] == "JPY":
            assert snap["kpis"]["personal_spend"]["income_jpy"] == int(round(float(usd_tx["amount"])))
            assert "+¥" in snap["finance"]["income_text"]
        else:
            assert snap["kpis"]["personal_spend"]["other_income_currencies"] == {"USD": 50.0}
            assert "+50 USD" in snap["finance"]["income_text"]
        assert len(snap["finance"]["items"]) == 2
        assert {it["title"] for it in snap["finance"]["items"]} == {"松屋", "稿费分账"}
        assert "駿河屋" not in json.dumps(snap, ensure_ascii=False)

        # 2026-11-26：用户明确要求去掉自动提取的「顺延」挂账（多为不重要琐事）
        assert snap["reconcile"]["carryovers"] == []
        assert not any(a["payload"]["kind"] == "postpone_promise" for a in snap["wrapup_actions"])

        mentor_blob = " ".join(str(snap["mentor"].get(k) or "") for k in ("headline", "body", "calibration"))
        for pw in _PLATITUDE_WORDS:
            assert pw not in mentor_blob

        # W2-5：验证每日导师升级为 deep=True、入参补齐 Mac 软件/交付/足迹/日记事实，且正文不被正则删词或 60 字截断
        seen_mentor_req: dict[str, Any] = {}

        def _daily_llm_handler(req: httpx.Request) -> httpx.Response:
            body_json = json.loads(req.content.decode("utf-8"))
            seen_mentor_req["model"] = body_json.get("model")
            seen_mentor_req["facts"] = json.loads(body_json["messages"][-1]["content"])
            payload = {
                "headline": "「补交声学实验误差分析表」已连续挂账 3 天未动，今天在 63 号馆讨论后仍未把最终版本发出，需要立刻收口避免继续拖延到下周组会。",
                "body": "下午虽按计划进了 63 号馆讨论，个人餐饮支出 ¥1,580，但误差分析表依然没有闭环；Mac 活跃与手机使用节奏也偏碎片化。",
                "calibration": "明天 10:00 先锁死 45 分钟把误差分析表发掉，再开别的窗口。",
            }
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"role": "assistant", "content": json.dumps(payload, ensure_ascii=False)}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 200, "completion_tokens": 120},
                },
            )

        snap_llm = await review_hub.build_daily_review(
            conn,
            sealer,
            settings,
            on_d=date(2026, 11, 14),
            today_d=date(2026, 11, 14),
            now_dt=datetime(2026, 11, 14, 22, 35, tzinfo=JST),
            refresh_mentor=True,
            llm_transport=httpx.MockTransport(_daily_llm_handler),
        )
        assert snap_llm["mentor"]["source"] == "llm"
        assert "连续挂账 3 天" in snap_llm["mentor"]["headline"]
        assert "需要立刻收口避免继续拖延到下周组会" in snap_llm["mentor"]["headline"]
        assert seen_mentor_req["model"] == "gemini-4-carbon-high"
        for k in ("places", "deliverables", "journals", "talk_highlights"):
            assert k in seen_mentor_req["facts"], k
        assert "top_apps" in seen_mentor_req["facts"]["mac_screen"]


@pytest.mark.asyncio(loop_scope="session")
async def test_atomic_apply_idempotency_undo_and_viewer_readonly(pool, clean, settings, monkeypatch):
    _setup_external_mocks(monkeypatch)
    sealer = Sealer(settings.seal_key.get_secret_value())

    async with pool.acquire() as conn:
        prof = await domains.create(
            conn,
            domains.COLLECTIONS["people"],
            {"name": "山田凉", "relation": "伙伴", "note": "原本备注：喜欢逛下北泽古董贝斯店"},
            sealer,
            "owner",
            "test",
        )
        prof_id = int(prof["id"])

        overdue_p = await domains.create(
            conn,
            domains.COLLECTIONS["promises"],
            {"direction": "我答应的", "what": "把新曲贝斯分轨发给凉", "due": "2026-11-12", "person_id": prof_id},
            sealer,
            "owner",
            "test",
        )
        prom_id = int(overdue_p["id"])

        # 2026-11-14 的对话场次（用于测试一键入库与一键撤销）
        await _insert_recording_chunk(
            conn,
            sealer,
            client_id="rec-apply-session",
            started_at=datetime(2026, 11, 14, 17, 0, tzinfo=JST),
            ended_at=datetime(2026, 11, 14, 17, 18, tzinfo=JST),
            on_date=date(2026, 11, 14),
            lang="ja",
            flagged=True,
            transcript=(
                "山田凉：新曲のベースライン、明日の夜までに送ってもらえると助かるんだけど。\n"
                "我：わかった、明日の21時までにミックスして送るよ。"
            ),
        )
        # 2026-11-13 的未同步切片（专门留给 hk_view 只读旁观首次打开测试，验证绝不触发只读事务写库报错）
        await _insert_recording_chunk(
            conn,
            sealer,
            client_id="rec-viewer-unmerged",
            started_at=datetime(2026, 11, 13, 19, 0, tzinfo=JST),
            ended_at=datetime(2026, 11, 13, 19, 15, tzinfo=JST),
            on_date=date(2026, 11, 13),
            lang="zh",
            flagged=True,
            transcript="山田凉：排练室定在下周二晚上八点，记得带效果器电源线。\n我：好，我已经放进包里了。",
        )

        view_token = await viewer.create(conn, "nijika-review-readonly")
        # 插入一条非复盘模块创建的普通 butler_items，验证复盘 undo-item 拒绝越界撤销
        non_review_bid = await butler_items.create(
            conn,
            sealer,
            run_id=None,
            key="butler:manual_unrelated_01",
            mode="done",
            kind="记录",
            title="与复盘无关的管家条目",
            why="用于越权撤销拦截测试",
            action={"type": "none"},
            undo={"op": "noop"},
            status="done",
            result="ok",
        )

    llm_calls = 0

    def _forbid_viewer_llm(req: httpx.Request) -> httpx.Response:
        nonlocal llm_calls
        llm_calls += 1
        return httpx.Response(500, json={"error": "viewer must not trigger llm"})

    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(_forbid_viewer_llm), raising=False)

    s = settings.model_copy(update={"dev_owner": True})
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        hdrs = {**OWNER_HEADERS, "Origin": s.origin}
        view_hdrs = {"Cookie": f"hk_view={view_token}"}

        # 1) 只读旁观（hk_view -> default_transaction_read_only = on）访问尚未落盘的 11-13 日复盘、录音列表与负临时 ID 详情 -> 全部 200 OK 且零调模型
        r_view_daily = tc.get("/api/space/review/daily?date=2026-11-13&refresh=1", headers=view_hdrs)
        assert r_view_daily.status_code == 200
        assert r_view_daily.json()["ok"] is True
        assert len(r_view_daily.json()["sessions"]["items"]) == 1
        assert llm_calls == 0

        r_view_sess = tc.get("/api/space/review/sessions?date=2026-11-13", headers=view_hdrs)
        assert r_view_sess.status_code == 200
        v_sessions = r_view_sess.json()["sessions"]
        assert len(v_sessions) == 1
        assert v_sessions[0]["id"] == -1

        r_view_detail = tc.get(
            f"/api/space/review/sessions/{v_sessions[0]['id']}?date=2026-11-13&session_key={v_sessions[0]['session_key']}",
            headers=view_hdrs,
        )
        assert r_view_detail.status_code == 200
        assert len(r_view_detail.json()["session"]["turns"]) == 2
        assert "效果器电源线" in r_view_detail.json()["session"]["turns"][0]["text"]

        # 只读旁观调用写接口必须 403 拦截
        r_view_write = tc.post(
            "/api/space/review/apply-item",
            headers={**view_hdrs, "Origin": s.origin},
            json={"scope": "daily", "on_date": "2026-11-13", "item_key": "x", "kind": "journal", "body": "hack"},
        )
        assert r_view_write.status_code == 403

        # 2) Owner 拉取 11-14 场次并执行多种入库 + 幂等防重 + 一键撤销
        r_sess = tc.get("/api/space/review/sessions?date=2026-11-14", headers=OWNER_HEADERS)
        assert r_sess.status_code == 200
        sid = r_sess.json()["sessions"][0]["id"]

        # 2a) 日语表达收藏进 sealed 集合 journal(tags='日语表达') + 重复点击幂等保护 + 撤销删除
        ja_payload = {
            "scope": "session",
            "session_id": sid,
            "on_date": "2026-11-14",
            "item_key": "ja_expr:test01",
            "kind": "ja_excerpt",
            "natural_ja": "明日の21時までにミックスを仕上げてお送りします。",
            "original": "わかった、明日の21時までにミックスして送るよ。",
            "why": "对外协作时使用『仕上げてお送りします』更稳妥。",
        }
        r_ja_1 = tc.post("/api/space/review/apply-item", headers=hdrs, json=ja_payload)
        assert r_ja_1.status_code == 200
        ja_bid = r_ja_1.json()["butler_item_id"]
        assert r_ja_1.json()["can_undo"] is True

        # 重复点击同一 item_key：返回 already_applied=True，绝不重复插入第二条
        r_ja_dup = tc.post("/api/space/review/apply-item", headers=hdrs, json=ja_payload)
        assert r_ja_dup.status_code == 200
        assert r_ja_dup.json()["already_applied"] is True
        assert r_ja_dup.json()["butler_item_id"] == ja_bid

        # 2b) 情报硬事实沉淀进 conclusions（title 无私密原话，body 全密文）
        conc_payload = {
            "scope": "session",
            "session_id": sid,
            "on_date": "2026-11-14",
            "item_key": "fact:conc01",
            "kind": "conclusion",
            "domain": "目标",
            "text": "明晚九点前必须完成新曲贝斯分轨混音交付",
            "quote_anchor": "明日の21時までにミックスして送るよ",
        }
        r_conc = tc.post("/api/space/review/apply-item", headers=hdrs, json=conc_payload)
        assert r_conc.status_code == 200
        conc_bid = r_conc.json()["butler_item_id"]

        # 2c) 人物档案追加备注（FOR UPDATE 保全原备注）+ 一键撤销完整恢复旧备注
        note_payload = {
            "scope": "session",
            "session_id": sid,
            "on_date": "2026-11-14",
            "item_key": "pnote:ryo01",
            "kind": "person_note",
            "person_id": prof_id,
            "note_append": "催收新曲贝斯分轨，偏好晚九点前收文件",
            "quote_anchor": "新曲のベースライン、明日の夜までに送ってもらえると助かるんだけど。",
        }
        r_note = tc.post("/api/space/review/apply-item", headers=hdrs, json=note_payload)
        assert r_note.status_code == 200
        note_bid = r_note.json()["butler_item_id"]

        # 2d) 一日复盘顺延逾期约定（postpone_promise）
        postpone_payload = {
            "scope": "daily",
            "on_date": "2026-11-14",
            "item_key": f"daily_postpone:{prom_id}",
            "kind": "postpone_promise",
            "promise_id": prom_id,
            "due": "2026-11-15",
            "title": "顺延贝斯分轨约定",
        }
        r_postpone = tc.post("/api/space/review/apply-item", headers=hdrs, json=postpone_payload)
        assert r_postpone.status_code == 200
        postpone_bid = r_postpone.json()["butler_item_id"]

        # 尝试用复盘 undo-item 撤销非复盘模块创建的条目 -> 403 forbidden_item
        r_forbid_undo = tc.post("/api/space/review/undo-item", headers=hdrs, json={"butler_item_id": non_review_bid})
        assert r_forbid_undo.status_code == 403
        assert r_forbid_undo.json()["error"] == "forbidden_item"

    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM excerpts") == 0
        j_rows = await conn.fetch("SELECT id, tags, body FROM journal WHERE tags = '日语表达'")
        assert len(j_rows) == 1
        assert str(j_rows[0]["body"]).startswith("enc:v1:")
        assert "仕上げてお送りします" in sealer.open(j_rows[0]["body"])

        c_rows = await conn.fetch("SELECT id, title, body FROM conclusions")
        assert len(c_rows) == 1
        assert c_rows[0]["title"] == "目标复盘核准事实（2026-11-14）"
        assert "贝斯" not in c_rows[0]["title"]
        assert str(c_rows[0]["body"]).startswith("enc:v1:")
        assert "明晚九点前必须完成新曲贝斯分轨混音交付" in sealer.open(c_rows[0]["body"])

        updated_prof = await domains.get(conn, domains.COLLECTIONS["people"], prof_id, sealer)
        assert "原本备注：喜欢逛下北泽古董贝斯店" in updated_prof["note"]
        assert "[2026-11-14 复盘] 催收新曲贝斯分轨" in updated_prof["note"]

        updated_prom = await conn.fetchval("SELECT due FROM promises WHERE id = $1", prom_id)
        assert updated_prom == date(2026, 11, 15)

    # 3) 逐项执行一键撤销，验证全部精准回滚到操作前状态，且会话 review_state 从 reviewed 退回 pending
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        hdrs = {**OWNER_HEADERS, "Origin": s.origin}
        for bid in (ja_bid, conc_bid, note_bid, postpone_bid):
            r_undo = tc.post("/api/space/review/undo-item", headers=hdrs, json={"butler_item_id": bid})
            assert r_undo.status_code == 200
            assert r_undo.json()["status"] == "undone"

        r_det = tc.get(f"/api/space/review/sessions/{sid}", headers=OWNER_HEADERS)
        assert r_det.status_code == 200
        det_sess = r_det.json()["session"]
        assert det_sess["review_state"] == "pending"
        applied_live = det_sess["applied_items"]
        assert applied_live["ja_expr:test01"]["active"] is False
        assert applied_live["fact:conc01"]["active"] is False
        assert applied_live["pnote:ryo01"]["active"] is False

    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM journal WHERE tags = '日语表达'") == 0
        assert await conn.fetchval("SELECT count(*) FROM conclusions") == 0
        reverted_prof = await domains.get(conn, domains.COLLECTIONS["people"], prof_id, sealer)
        assert reverted_prof["note"] == "原本备注：喜欢逛下北泽古董贝斯店"
        reverted_due = await conn.fetchval("SELECT due FROM promises WHERE id = $1", prom_id)
        assert reverted_due == date(2026, 11, 12)


@pytest.mark.asyncio(loop_scope="session")
async def test_v2_quiet_chunk_split_fanear_cleaning_timeline_and_rhythm_history(pool, clean, settings, monkeypatch):
    _setup_external_mocks(monkeypatch)
    monkeypatch.setattr(server, "today", lambda: date(2026, 11, 15))
    monkeypatch.setattr(server, "now", lambda: datetime(2026, 11, 15, 10, 0, tzinfo=JST))
    sealer = Sealer(settings.seal_key.get_secret_value())
    review_day = date(2026, 11, 14)

    async with pool.acquire() as conn:
        view_token = await viewer.create(conn, "v2-rhythm-viewer")

        # 1) 模拟 15 分钟切片中夹杂空白/杂音段 + 超 75 分钟长链：
        #    先预埋一条旧版把全部切片揉成一坨的 monolith 行，验证重同步后能干净拆开且不残留脏聚合
        await _insert_recording_chunk(
            conn,
            sealer,
            client_id="fe-slice-1",
            started_at=datetime(2026, 11, 14, 13, 0, tzinfo=JST),
            ended_at=datetime(2026, 11, 14, 13, 15, tzinfo=JST),
            on_date=review_day,
            lang="zh",
            flagged=False,
            transcript=(
                "说话人A：先把今天下午实验台的麦克风阵列标定流程过一遍，增益统一锁在负十二分贝。\n"
                "我：明白，我先把通道一和通道二的校准曲线存下来。"
            ),
        )
        # 中间夹一段 15 分钟安静环境碎块（模拟 FanEar id=109 空白切片）：绝不能把前后两场硬桥接成同一场
        await _insert_recording_chunk(
            conn,
            sealer,
            client_id="fe-slice-quiet",
            started_at=datetime(2026, 11, 14, 13, 15, tzinfo=JST),
            ended_at=datetime(2026, 11, 14, 13, 30, tzinfo=JST),
            on_date=review_day,
            lang="zh",
            flagged=False,
            transcript="嗯……好，谢谢。",
        )
        # 后半段连续 6 段 15 分钟切片（合计 90 分钟 > MAX_SESSION_SPAN 75m）：必须按 75 分钟上限自动切段
        base_long = datetime(2026, 11, 14, 13, 30, tzinfo=JST)
        for i in range(6):
            st = base_long + timedelta(minutes=i * 15)
            ed = base_long + timedelta(minutes=(i + 1) * 15)
            await _insert_recording_chunk(
                conn,
                sealer,
                client_id=f"fe-long-{i}",
                started_at=st,
                ended_at=ed,
                on_date=review_day,
                lang="zh",
                flagged=(i == 0),
                transcript=(
                    f"说话人B：第 {i + 1} 阶段我们来核对声学特征提取窗口的帧移参数与信噪比曲线变化。\n"
                    f"我：好的，第 {i + 1} 组帧移实验数据我已经同步到记录表里了。"
                ),
            )

        raw_ids = [r["client_id"] for r in await conn.fetch("SELECT client_id FROM day_recordings ORDER BY started_at ASC")]
        await conn.execute(
            """INSERT INTO recording_sessions (
                   session_key, on_date, started_at, ended_at, session_kind,
                   chunk_ids, chunk_digest, flagged, char_count, lang_hint,
                   title, analysis_sealed
               ) VALUES ($1, $2, $3, $4, 'substantive', $5, 'old-v1-digest', true, 900, 'zh', $6, $7)""",
            "2026-11-14:fe-slice-1",
            review_day,
            datetime(2026, 11, 14, 13, 0, tzinfo=JST),
            datetime(2026, 11, 14, 15, 0, tzinfo=JST),
            raw_ids,
            sealer.seal("旧版三小时大锅炖会话"),
            sealer.seal(json.dumps({"source": "deterministic", "summary": "old"}, ensure_ascii=False)),
        )

        resynced = await review_hub.sync_recording_sessions(conn, sealer, settings, review_day)
        noise_list = [s for s in resynced if s["session_kind"] == "noise"]
        active_list = [s for s in resynced if s["session_kind"] != "noise"]
        assert len(noise_list) == 1
        assert noise_list[0]["start_time"] == "13:15"
        # 13:00-13:15 独立一场；13:30-14:45（75m 封顶）一场；14:45-15:00 一场 -> 共 3 场有效对话，旧 120m monolith 被彻底拆净
        assert len(active_list) == 3
        assert [s["duration_minutes"] for s in active_list] == [15, 75, 15]
        mid_detail = await review_hub.get_session_detail(conn, sealer, settings, active_list[1]["id"])
        assert len(mid_detail["session"]["chapters"]) == 5
        assert len(mid_detail["session"]["speaker_stats"]) >= 2

        # 2) 种入带字段包装壳的 fanear_notes、跨 04:00 边界事件、加密 ActivityWatch 与多日 Apple Health 历史数据
        await conn.execute(
            """INSERT INTO fanear_notes (note_key, kind, title, on_date, body, updated_at)
               VALUES ('fn-20261114-1', 'daily_summary', $1, $2, $3, $4)""",
            sealer.seal("title：早大声学实验复盘小结"),
            review_day,
            sealer.seal(
                "content：今天完成了麦克风阵列负十二分贝增益标定，并拆解了六组帧移对比实验。\n"
                "summary：核心参数已对齐，下周三前输出正式图表。\n"
                "todos：\n- 导出 48kHz 标定曲线图\n- 发研究室群同步帧移表"
            ),
            datetime(2026, 11, 14, 19, 10, tzinfo=JST),
        )

        # 种入加密 ActivityWatch 事件（14:00 时段）与次日凌晨 01:20 对话（验证 04:00 切日时间线排序）
        await conn.execute(
            """INSERT INTO events (source, kind, actor, hash, occurred_at, title, payload)
               VALUES ('mac-collector', 'activitywatch', 'collector', 'aw-v2-14', $1, $2, $3)""",
            datetime(2026, 11, 14, 14, 12, tzinfo=JST),
            sealer.seal("Cursor — review_hub.py · hakoniwa"),
            sealer.seal(json.dumps({
                "active_seconds": 2520,
                "apps": [{"app": "Cursor", "active_seconds": 1800}, {"app": "Ghostty", "active_seconds": 720}],
            }, ensure_ascii=False)),
        )
        await conn.execute(
            """INSERT INTO butler_runs (job, trigger, model, input, started_at, status)
               VALUES ('ask', 'owner', 'hermes-nijika', $1, $2, 'done')""",
            sealer.seal("凌晨一点二十把身心节律历史趋势接进了复盘页"),
            datetime(2026, 11, 14, 1, 20, tzinfo=JST),
        )

        # 种入 10 天历史 Apple Health 指标（注意：11-14 当天故意不同步睡眠，仅同步步数与静息心率，核验智能 KPI 不再整卡空白）
        for offset in range(10):
            d_cur = date(2026, 11, 5 + offset)
            await conn.execute(
                """INSERT INTO health_metrics (kind, on_date, value, unit, source, created_by)
                   VALUES ('步数', $1, $2, '步', 'apple_health', 'test'),
                          ('resting_heart_rate', $1, $3, 'bpm', 'apple_health', 'test'),
                          ('heart_rate_variability', $1, $4, 'ms', 'apple_health', 'test'),
                          ('headphone_audio_exposure', $1, $5, 'dBASPL', 'apple_health', 'test')""",
                d_cur,
                float(6200 + offset * 350),
                float(61 - (offset % 4)),
                float(46 + offset * 1.5),
                float(64 + (offset % 5)),
            )
            if d_cur < review_day:
                await conn.execute(
                    """INSERT INTO health_metrics (kind, on_date, value, unit, source, created_by)
                       VALUES ('睡眠', $1, $2, '小时', 'apple_health', 'test')""",
                    d_cur,
                    float(6.8 + (offset % 3) * 0.4),
                )

    s = settings.model_copy(update={"dev_owner": True})
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        view_hdrs = {"Cookie": f"hk_view={view_token}"}

        # A. 验证一日总览：饭耳整理弃用（day_notes 空）、智能步数兜底 KPI、04:00 跨凌晨时间线顺序与 14 天速览条
        r_daily = tc.get("/api/space/review/daily?date=2026-11-14", headers=OWNER_HEADERS)
        assert r_daily.status_code == 200
        d_body = r_daily.json()
        assert len(d_body["ribbon_14d"]) == 14
        assert d_body["day_notes"] == []
        assert "早大声学实验复盘小结" not in json.dumps(d_body, ensure_ascii=False)

        # 睡眠未记录但步数已同步：KPI 主值必须展示步数，诚实标注无睡眠记录而非整张卡只写「未同步」
        sleep_kpi = d_body["kpis"]["sleep"]
        assert "步" in sleep_kpi["display"]
        assert "无睡眠记录" in sleep_kpi["sub"]

        # 全天时间线中，当日凌晨 01:20 事件按自然日 00:00–24:00 单调递增排在 13:00 录音之前
        tl_times = [item["time"] for item in d_body["timeline"]]
        assert "13:00" in tl_times and "01:20" in tl_times
        assert tl_times.index("01:20") < tl_times.index("13:00")

        # B. 验证身心节律历史趋势 API（14d / 30d + 指定历史日 2026-11-10 + hk_view 只读安全）
        r_rhy_14 = tc.get("/api/space/review/rhythm?date=2026-11-14&days=14", headers=OWNER_HEADERS)
        assert r_rhy_14.status_code == 200
        rhy14 = r_rhy_14.json()
        assert rhy14["ok"] is True
        assert rhy14["history"]["days"] == 14
        assert len(rhy14["history"]["series"]) == 14
        assert len(rhy14["history"]["health_groups"]) >= 2
        # 回归（2026-11-15）：健康矩阵调 _m_val 时参数顺序反了，每天的值全是 None，只剩「最新值」兜底。
        # 种了 10 天静息心率：矩阵里这一项每天都要有数，选中那天也算「当天测了」。
        cards = [c for g in rhy14["history"]["health_groups"] for c in (g.get("cards") or g.get("items") or [])]
        rhr = next(c for c in cards if c["metric"] == "resting_heart_rate")
        assert rhr["day_measured"] is True and rhr["day_value"] is not None
        assert sum(1 for p in rhr["points"] if p["value"] is not None) >= 9
        raw_rhy_json = json.dumps(rhy14, ensure_ascii=False)
        assert "enc:v1:" not in raw_rhy_json

        r_rhy_hist = tc.get("/api/space/review/rhythm?date=2026-11-10&days=30", headers=view_hdrs)
        assert r_rhy_hist.status_code == 200
        rhy30 = r_rhy_hist.json()
        assert rhy30["date"] == "2026-11-10"
        assert rhy30["history"]["days"] == 30
        assert len(rhy30["history"]["series"]) == 30
        # 2026-11-10 当天有睡眠记录，三环睡眠指标必须显示真实小时数
        sleep_ring_10 = rhy30["selected_day"]["rings"]["sleep"]
        assert sleep_ring_10["measured"] is True and "h" in sleep_ring_10["value_display"]

        # C. 验证点击 Mac 小时柱触发的原件地窖钻取（YYYY-MM-DD@hour:HH）完整解密窗口标题与应用分布
        r_sheet = tc.get("/api/cellar/sheet?kind=rhythm&id=2026-11-14@hour:14", headers=OWNER_HEADERS)
        assert r_sheet.status_code == 200
        sheet = r_sheet.json()
        sheet_dump = json.dumps(sheet, ensure_ascii=False)
        assert "enc:v1:" not in sheet_dump
        assert "Cursor" in sheet_dump


@pytest.mark.asyncio(loop_scope="session")
async def test_v3_gps_footprints_trajectory_fusion_and_permissions(pool, clean, settings, monkeypatch):
    _setup_external_mocks(monkeypatch)
    sealer = Sealer(settings.seal_key.get_secret_value())
    review_day = date(2026, 11, 14)

    def _seal_fanear_json(obj: dict) -> tuple[str, int]:
        raw_bytes = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        b64_txt = base64.b64encode(raw_bytes).decode("ascii")
        return sealer.seal(b64_txt), len(raw_bytes)

    async with pool.acquire() as conn:
        view_token = await viewer.create(conn, "v3-gps-viewer")
        read_only_key = await auth.create_key(conn, "no-sealed-key", ["read"])

        # 1) 种入 2026-11-14 FanEar WGS-84 轨迹（含步行段 + 地下地铁断信号段 + 乘车段 + 1 个待补地名的停留点）
        gps_14 = {
            "coordinateSystem": "WGS-84",
            "date": "2026-11-14",
            "distanceMeters": 6130.7,
            "movingSeconds": 1710,
            "route": [
                {"latitude": 35.7089, "longitude": 139.7191, "speed": 1.3, "accuracyMeters": 8.0, "time": "2026-11-14T14:15:00+09:00"},
                {"latitude": 35.7075, "longitude": 139.7132, "speed": 1.4, "accuracyMeters": 7.5, "time": "2026-11-14T14:22:00+09:00"},
                {"latitude": 35.7061, "longitude": 139.7068, "speed": 1.1, "accuracyMeters": 6.0, "time": "2026-11-14T14:30:00+09:00"},
                # 16:20 从 63 号馆出发进入地下地铁（间隔 9 分钟 > 300s，距离 ~800m > 450m -> 识别为 gap 段）
                {"latitude": 35.7061, "longitude": 139.7068, "speed": 0.2, "accuracyMeters": 10.0, "time": "2026-11-14T16:20:00+09:00"},
                {"latitude": 35.7128, "longitude": 139.7039, "speed": 7.8, "accuracyMeters": 12.0, "time": "2026-11-14T16:29:00+09:00"},
                # 出站后乘车段（automotive）
                {"latitude": 35.7148, "longitude": 139.7088, "speed": 8.2, "accuracyMeters": 9.0, "time": "2026-11-14T16:33:00+09:00"},
            ],
            "stops": [
                {
                    "latitude": 35.7061,
                    "longitude": 139.7068,
                    "arrival": "2026-11-14T14:30:00+09:00",
                    "departure": "2026-11-14T16:20:00+09:00",
                    "name": "",
                },
            ],
            "motions": [
                {"start": "2026-11-14T14:14:00+09:00", "end": "2026-11-14T14:31:00+09:00", "kind": "walking"},
                {"start": "2026-11-14T16:28:00+09:00", "end": "2026-11-14T16:35:00+09:00", "kind": "automotive"},
            ],
        }
        c14, b14 = _seal_fanear_json(gps_14)
        await conn.execute(
            """INSERT INTO fanear_files (path, is_dir, content, bytes)
               VALUES ('记录/2026/11/14/足迹路线.json', false, $1, $2)""",
            c14,
            b14,
        )

        # 2) 种入 2026-11-10 GCJ-02 轨迹样本，验证多日叠印（days=7）与 GCJ-02 -> WGS-84 纠偏
        gps_10 = {
            "coordinateSystem": "GCJ-02",
            "date": "2026-11-10",
            "distanceMeters": 3240.0,
            "movingSeconds": 1120,
            "route": [
                {"latitude": 31.2304, "longitude": 121.4737, "speed": 1.3, "time": "2026-11-10T10:00:00+09:00"},
                {"latitude": 31.2352, "longitude": 121.4810, "speed": 1.4, "time": "2026-11-10T10:15:00+09:00"},
            ],
            "stops": [],
            "motions": [],
        }
        c10, b10 = _seal_fanear_json(gps_10)
        await conn.execute(
            """INSERT INTO fanear_files (path, is_dir, content, bytes)
               VALUES ('记录/2026/11/10/location.json', false, $1, $2)""",
            c10,
            b10,
        )

        # 3) 种入 place_visits：一条与 14:30–16:20 停留点重合（自动给匿名停留点补上地名），一条在无轨迹时段（归入 unlocated_places）
        await conn.execute(
            """INSERT INTO place_visits (client_id, arrived_at, departed_at, on_date, name, area, created_by)
               VALUES ('pv-63', $1, $2, $3, $4, $5, 'test'),
                      ('pv-night', $6, $7, $3, $8, $5, 'test')""",
            datetime(2026, 11, 14, 14, 32, tzinfo=JST),
            datetime(2026, 11, 14, 16, 18, tzinfo=JST),
            review_day,
            sealer.seal("西早稻田 63 号馆研究室"),
            sealer.seal("新宿区"),
            datetime(2026, 11, 14, 22, 10, tzinfo=JST),
            datetime(2026, 11, 14, 22, 40, tzinfo=JST),
            sealer.seal("夜间便利店"),
        )

        # 4) 种入加密坐标照片与一场 15:10 录音对话（验证照片锚点解密与录音自动吸附到停留点 #1）
        await conn.execute(
            """INSERT INTO photo_assets (uuid, library, kind, taken_at, on_date, latitude, longitude, place, place_detail, favorite)
               VALUES ('ph-gps-01', 'macbook', 'photo', $1, $2, $3, $4, $5, $6, true)""",
            datetime(2026, 11, 14, 15, 5, tzinfo=JST),
            review_day,
            sealer.seal("35.70615"),
            sealer.seal("139.70685"),
            sealer.seal("新宿区"),
            sealer.seal("63 号馆实验台"),
        )
        await _insert_recording_chunk(
            conn,
            sealer,
            client_id="rec-gps-zemi",
            started_at=datetime(2026, 11, 14, 15, 10, tzinfo=JST),
            ended_at=datetime(2026, 11, 14, 15, 32, tzinfo=JST),
            on_date=review_day,
            lang="zh",
            flagged=True,
            transcript="导师：先把今天这套声学标定曲线保存下来。\n我：好的，我已经把标定参数归档了。",
        )
        await review_hub.sync_recording_sessions(conn, sealer, settings, review_day)

    s = settings.model_copy(update={"dev_owner": True})
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        # 缺少 sealed 权限的 API Key 访问轨迹接口必须被 403 拒绝（严防泄露地理位置）
        r_denied = tc.get(
            "/api/space/review/footprints?date=2026-11-14",
            headers={"Authorization": f"Bearer {read_only_key}"},
        )
        assert r_denied.status_code == 403

        # 只读旁观（hk_view）与 Owner 访问 7 日叠印轨迹均 200 OK 且零写库报错
        view_hdrs = {"Cookie": f"hk_view={view_token}"}
        r_fp = tc.get("/api/space/review/footprints?date=2026-11-14&days=7", headers=view_hdrs)
        assert r_fp.status_code == 200
        fp = r_fp.json()
        assert fp["ok"] is True
        assert "enc:v1:" not in json.dumps(fp, ensure_ascii=False)

        sel = fp["selected_day"]
        assert sel["has_gps"] is True
        assert sel["distance_display"] == "6.13 km"
        assert sel["moving_minutes"] == 29
        modes = [seg["mode"] for seg in sel["segments"]]
        assert "walking" in modes and "gap" in modes and "transit" in modes
        assert any(seg["is_gap"] is True for seg in sel["segments"])

        assert len(sel["stops"]) == 1
        assert sel["stops"][0]["name"] == "西早稻田 63 号馆研究室"
        assert sel["stops"][0]["area"] == "新宿区"
        assert sel["stops"][0]["photo_count"] == 1
        assert len(sel["session_pins"]) == 1
        assert sel["session_pins"][0]["stop_index"] == 1
        assert len(sel["unlocated_places"]) == 1
        assert sel["unlocated_places"][0]["name"] == "夜间便利店"
        assert len(sel["replay_points"]) >= 4

        # 验证近 7 日叠印包含 2026-11-10 且 GCJ-02 坐标已被反算回 WGS-84（不再等于原始 31.2304, 121.4737）
        # 选中日离今天超过 7 天时，叠印窗口围着选中日居中：按 11-09 取，窗口固定是 11-06～11-12，不随跑测试的日期变
        # （选中日自己不进叠印，所以不能直接按 11-10 取；原来按 11-14 取，窗口以「今天」收尾，
        #  11-17 起 11-10 就掉出窗口，这条测试从那天起一直红）
        r_ov = tc.get("/api/space/review/footprints?date=2026-11-09&days=7", headers=view_hdrs)
        assert r_ov.status_code == 200
        trails = r_ov.json()["overlay"]["trails"]
        tr10 = next(t for t in trails if t["date"] == "2026-11-10")
        assert abs(tr10["points"][0][0] - 31.2304) > 0.001
        assert abs(tr10["points"][0][1] - 121.4737) > 0.001

        # 验证一日总览同步携带紧凑版 footprints 摘要供内嵌缩略轨迹图使用
        r_daily = tc.get("/api/space/review/daily?date=2026-11-14", headers=OWNER_HEADERS)
        assert r_daily.status_code == 200
        d_fp = r_daily.json()["footprints"]
        assert d_fp["has_gps"] is True
        assert d_fp["distance_display"] == "6.13 km"
        assert "replay_points" not in d_fp

        # 验证常用地点锚点接口权限边界（只读旁观拒绝写、缺 sealed 拒绝读）与保存/生效/删除闭环
        assert tc.get("/api/space/review/place-anchors", headers={"Authorization": f"Bearer {read_only_key}"}).status_code == 403
        assert tc.post("/api/space/review/place-anchors", headers=view_hdrs, json={"name": "实验室", "lat": 35.70615, "lon": 139.70685}).status_code == 403
        r_save = tc.post(
            "/api/space/review/place-anchors",
            headers=OWNER_HEADERS,
            json={"name": "63号馆锚点", "lat": 35.70615, "lon": 139.70685, "radius_m": 65, "is_home": False},
        )
        assert r_save.status_code == 200 and r_save.json()["ok"] is True
        aid = r_save.json()["anchor"]["id"]
        r_fp_after = tc.get("/api/space/review/footprints?date=2026-11-14", headers=OWNER_HEADERS)
        assert r_fp_after.status_code == 200
        assert r_fp_after.json()["selected_day"]["stops"][0]["name"] == "63号馆锚点"
        assert r_fp_after.json()["selected_day"]["stops"][0]["anchor_id"] == aid
        assert len(r_fp_after.json()["place_anchors"]) == 1
        r_del = tc.delete(f"/api/space/review/place-anchors/{aid}", headers=OWNER_HEADERS)
        assert r_del.status_code == 200 and r_del.json()["deleted"] is True and r_del.json()["anchors"] == []


def test_review_headless_browser_behavior_suite():
    repo_root = Path(__file__).resolve().parents[1]
    proc = subprocess.run(
        ["node", str(repo_root / "tests" / "space_review_behavior.mjs")],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert proc.returncode == 0, f"space_review_behavior.mjs 失败:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
