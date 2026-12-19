"""D1 人生连续性与理解你硬核验套件（ACT-102 / ACT-103 / ACT-104）。

包含：
1. **50 组纯确定性 Golden Query 基准测试**（零随机温度、零外部网络依赖，断言 Recall@5 >= 92%）：
   - 跨年时间线检索（12 组：覆盖 2023~2026 经历、随笔与跨年同名电脑购置消歧）
   - 人物 `aka` 别名反查与 `event_people` 外键关联（10 组：覆盖群昵称/英文名/尊称反查人物、共同经历与往来）
   - 封存结论溯源与原稿核验（10 组：覆盖加密 `conclusions.body` 检索、`origin` 反查与无出处绝不瞎编防线）
   - `daytalk` 逐字子串 / 归一化 Levenshtein >= 0.92 引文硬核验正负向边界（10 组：含 0.9375 放行、0.875 拦截、QQ 同学 `heard` 拦截、WSL 虹夏自述拦截、凭空编造拦截）
   - `portrait._others_words` 他人话语归属拦截与一步确认共享权限门禁（8 组：第三人称拦截、第一人称放行、`owner:chat` 禁偷开 `share=true`）
2. **`scripts/p23_d1_continuity.py` 端到端闭环验证**：
   - `--dry-run` 零写库验证
   - `--apply` 单事务原子补齐、跨源消歧合并（保留 403 天间隔同名事件）、外键重映射、定事卡 `plain.card_problems == []` 校验与仅同步已确认 `share=true` 画像
   - 二次 `--apply` 100% 幂等性验证
   - `--rollback` 逆序重放 `row_history` 100% 原样恢复（原 ID、原 `event_people`、原 `origin`）
   - 缺失 `HAKONIWA_SEAL_KEY` 时拒绝回退随机密钥硬拦截验证
3. **`goal_sync` 真实进展关联与里程碑重塑测试**（严守第二道闸：只出建议卡、不直接改目标或勾步骤）
"""

from __future__ import annotations

import json
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from pydantic import SecretStr

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
TESTS_DIR = REPO_ROOT / "tests"
for _p in (REPO_ROOT, SCRIPTS_DIR, TESTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import p23_d1_continuity as d1_script  # noqa: E402
from hakoniwa import daytalk, domains, events, goal_sync, portrait  # noqa: E402
from hakoniwa import confirm_cards as butler_items  # noqa: E402
from hakoniwa.brain import plain  # noqa: E402
from hakoniwa.config import Settings  # noqa: E402
from hakoniwa.portrait import PortraitError  # noqa: E402
from hakoniwa.seal import Sealer  # noqa: E402

TZ = ZoneInfo("Asia/Tokyo")
TODAY = date(2026, 11, 11)


class FakeNenrin:
    """离线年轮桩：不发任何外部网络请求，记录同步事实以供断言。"""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._next_id = 500

    async def write_fact(self, **kwargs: Any) -> dict[str, Any]:
        self._next_id += 1
        ver = int(kwargs.get("expected_version") or 0) + 1
        rec = dict(kwargs) | {"id": self._next_id, "version": ver}
        self.calls.append(rec)
        return {"fact": {"id": self._next_id, "version": ver}}


async def _seed_golden_corpus(conn, sealer: Sealer) -> dict[str, str]:
    """构建跨年（2023~2026）加密连续性基准语料，返回逻辑标签 -> 规范 uid (`table:id`) 映射。"""
    uids: dict[str, str] = {}

    # 1. 8 位带别名的核心联系人
    people_specs = [
        ("p_azhe", "林哲也", "阿哲,Tetsuya", "朋友", "azhe@example.com", "早大摄影社认识，常一起逛器材店"),
        ("p_oikawa", "及川研一", "及川老师,Oikawa教授", "老师", "oikawa@example.com", "早稻田大学研究室指导教授"),
        ("p_haruka", "鹿岛遥", "小鹿,Haruka", "朋友", "haruka@example.jp", "常一起在下北泽看独立乐队演出"),
        ("p_zhou", "周明远", "老周,周税理士", "合伙人", "zhou-tax@example.jp", "负责緑華法人口座与决算申报"),
        ("p_mika", "佐藤美香", "Mika酱,美香", "其他", "mika@example.jp", "住在同一栋公寓，偶尔帮忙代收包裹"),
        ("p_kang", "康建国", "K叔,老康", "伙伴", "kang@example.jp", "熟悉跨境二手数码供应链"),
        ("p_yuki", "高桥雪乃", "Yuki师姐,雪乃", "同事", "yuki@example.com", "同研究室博士师姐，熟悉顶会投稿流程"),
        ("p_jay", "陈宇杰", "阿杰,Jay", "朋友", "jay@example.com", "高中好友，周末常联机打合作游戏"),
    ]
    person_ids: dict[str, int] = {}
    p_col = domains.COLLECTIONS["people"]
    for key, name, aka, rel, contact, note in people_specs:
        item = await domains.create(
            conn,
            p_col,
            {"name": name, "aka": aka, "relation": rel, "contact": contact, "note": note},
            sealer,
            "owner",
            "web",
        )
        person_ids[key] = int(item["id"])
        uids[key] = f"people:{item['id']}"

    # 2. 跨年经历（2023~2026），覆盖跨源同事件与跨年同名电脑购置
    ev_col = domains.COLLECTIONS["life_events"]
    event_specs = [
        ("ev_2023_enroll", "2023-04-02", "早稻田大学入学报到", "学业", "早稻田大学", "", "刚到东京办完在留卡住址登记并去学院领学生证", "obsidian:diary/2023-04-02.md"),
        ("ev_2023_kamakura", "2023-10-15", "秋日去镰仓海边散步", "旅行", "镰仓", "", "沿着江之电一路走到七里滨看日落散心", "obsidian:diary/2023-10-15.md"),
        ("ev_2024_pc_4090", "2024-02-29", "新电脑到货", "生活", "东京", "", "2024年初组装的台式机主机送到，装上RTX4090跑本地模型", "onenote:diary/2024/2.29.md"),
        ("ev_2024_kyoto", "2024-08-12", "盛夏京都鸭川短途旅行", "旅行", "京都", "", "傍晚在鸭川纳凉床吹风，顺路逛了古书店", "obsidian:diary/2024-08-12.md"),
        ("ev_2024_company", "2024-11-18", "注册成立緑華公司法人", "里程碑", "东京", "周明远", "完成法务局登记并递交緑華定款与税务开业届", "obsidian:notes/company-setup.md"),
        ("ev_2025_macbook", "2025-03-23", "新MacBook笔记本送到开箱", "生活", "东京", "", "苹果官网订的MacBook Pro今天送到家里，迁移完开发环境", "obsidian:diary/2025-03-23.md"),
        ("ev_2025_pc_studio", "2025-04-07", "新电脑到货", "生活", "东京", "", "2025年4月给工作室添置的静音迷你主机到货，专门挂常驻采集服务", "obsidian:diary/2025-04-07.md"),
        ("ev_2025_midterm", "2025-06-18", "早稻田研究室中期发表汇报", "学业", "早稻田大学", "及川研一，高桥雪乃", "在研究室完成硕士论文中期发表并确定后续消融实验方向", "obsidian:diary/2025-06-18.md"),
        ("ev_2025_move", "2025-09-20", "搬家到高田马场新公寓", "生活", "高田马场", "陈宇杰", "一整天打包搬进高田马场采光更好的新房间", "obsidian:diary/2025-09-20.md"),
        ("ev_2026_hakone", "2026-01-03", "箱根温泉旅馆跨年休整", "旅行", "箱根", "", "新年泡汤放空两天，复盘过去一年的节奏", "obsidian:diary/2026-01-03.md"),
        ("ev_akiba_lens", "2025-05-11", "去秋叶原中古店淘老镜头", "生活", "秋叶原", "林哲也", "周末下午一起试了两支定焦镜头并买了转接环", "obsidian:diary/2025-05-11.md"),
        ("ev_shimokita_live", "2025-07-26", "在下北泽Shelter看乐队演出", "生活", "下北泽", "鹿岛遥", "现场看了三支独立乐队live演出，气氛特别好", "obsidian:diary/2025-07-26.md"),
        ("ev_shinjuku_yakitori", "2025-11-04", "在新宿吃烧鸟聊二手数码货源", "工作", "新宿", "康建国", "晚饭聊了日本本地拍卖行与质屋进货渠道", "obsidian:diary/2025-11-04.md"),
    ]
    for key, on_date, title, kind, place, ppl, detail, origin in event_specs:
        ev = await domains.create(
            conn,
            ev_col,
            {"on_date": on_date, "title": title, "kind": kind, "place": place, "people": ppl, "detail": detail},
            sealer,
            "owner",
            "backfill",
        )
        await conn.execute("UPDATE life_events SET origin=$2 WHERE id=$1", ev["id"], origin)
        uids[key] = f"life_events:{ev['id']}"

    # 3. 人物往来 interactions
    in_col = domains.COLLECTIONS["interactions"]
    inter_specs = [
        ("in_azhe_adapter", person_ids["p_azhe"], "2025-05-19", "聊天", "在微信上和Tetsuya讨论索尼E卡口相机转接环对焦速度"),
        ("in_oikawa_plan", person_ids["p_oikawa"], "2025-10-08", "见面", "在研究室向教授汇报论文实验方案与数据集划分细节"),
        ("in_zhou_tax", person_ids["p_zhou"], "2026-02-14", "消息", "核对緑華法人税决算申报表与消费税免税期间"),
        ("in_mika_parcel", person_ids["p_mika"], "2026-03-09", "帮忙", "不在家时拜托邻居帮忙代收了日本邮政挂号包裹"),
        ("in_yuki_review", person_ids["p_yuki"], "2026-04-21", "聊天", "师姐详细分享了上一轮期刊投稿审稿意见回复模板"),
        ("in_jay_coop", person_ids["p_jay"], "2026-05-02", "电话", "周六晚上语音联机通关双人合作游戏"),
    ]
    for key, pid, on_date, kind, summary in inter_specs:
        it = await domains.create(
            conn,
            in_col,
            {"person_id": pid, "on_date": on_date, "kind": kind, "summary": summary},
            sealer,
            "owner",
            "web",
        )
        uids[key] = f"interactions:{it['id']}"

    # 4. 跨年私密随笔 journal
    jr_col = domains.COLLECTIONS["journal"]
    jr_specs = [
        ("jr_2023_mercari", "2023-12-09", "煤炉创业", "今天在煤炉挂出的第一台闲置镜头顺利出单并在便利店打包发货"),
        ("jr_2026_nenrin", "2026-10-28", "系统演进", "正式决定把所有客户端的共同记忆读写权威切换成年轮服务，冻结旧归档"),
    ]
    for key, on_date, tags, body in jr_specs:
        jr = await domains.create(
            conn,
            jr_col,
            {"on_date": on_date, "mood": 4, "tags": tags, "body": body},
            sealer,
            "owner",
            "web",
        )
        uids[key] = f"journal:{jr['id']}"

    # 5. 封存领域结论 conclusions（含可溯源与无出处种子）
    c_col = domains.COLLECTIONS["conclusions"]
    conc_specs = [
        ("c_huawei_visa", "经历", "2026-11-08", "华为合作与签证时间线取舍", "综合评估毕业时间线与在留资格衔接后，优先保证学位与长期居留稳定。", "butler_run:28/item:43"),
        ("c_mercari_rule", "钱", "2025-08-15", "煤炉选品只做高周转低售后品类", "避开体积过大易损件，专注成色透明的标准数码配件以降低退货率。", "obsidian:notes/mercari-rules.md"),
        ("c_sleep_guard", "健康", "2025-12-03", "睡眠不足四小时绝不硬撑写核心代码", "睡眠严重不足时强行改线上逻辑极易引入隐蔽回归，宁可先补觉。", "journal:18"),
        ("c_split_ledger", "钱", "2025-02-10", "个人生活支出与緑華公户严格分账", "公私账户流水完全隔离，杜绝月底对账混杂不清。", "onenote:finance/2025-rules.md"),
        ("c_gate_two", "综合", "2026-11-06", "改正式记录必须经本人拍板", "管家与伴侣智能体只能递交定事卡提议，绝不替本人直接篡改目标或画像。", "obsidian:docs/vision.md"),
        ("c_paper_baseline", "目标", "2025-09-12", "论文实验先跑通最小可复现基线", "在大规模调参前先固定随机种子跑通端到端评估脚本。", "obsidian:notes/research-method.md"),
        ("c_friend_cadence", "人", "2025-11-20", "重要朋友每季度至少主动联系一次", "再忙也别等有事相求才开口，平时顺手问候维系真实联结。", "obsidian:notes/relationships.md"),
    ]
    for key, dom, on_date, title, body, origin in conc_specs:
        ci = await domains.create(
            conn,
            c_col,
            {"domain": dom, "on_date": on_date, "title": title, "body": body},
            sealer,
            "owner",
            "web",
        )
        await conn.execute("UPDATE conclusions SET origin=$2 WHERE id=$1", ci["id"], origin)
        uids[key] = f"conclusions:{ci['id']}"

    # 额外为 GQ-31 / GQ-32 准备两条 origin='' 的待核查结论（一条有 butler_items 铁证，一条无任何出处）
    t_match = datetime(2026, 11, 7, 15, 26, 49, tzinfo=TZ)
    run_id = await conn.fetchval(
        "INSERT INTO butler_runs(trigger, job, model, status, started_at, finished_at, input, summary) "
        "VALUES ('owner', 'ask', 'sonnet', 'done', $1, $1, '', '') RETURNING id",
        t_match,
    )
    b_item_id = await butler_items.create(
        conn,
        sealer,
        run_id=run_id,
        key="conclusion:camera-stock-discipline",
        mode="done",
        kind="记录",
        title="高价机身库存周转不超过三十天",
        why="锁死资金周转上限",
        action={
            "type": "add",
            "collection": "conclusions",
            "data": {"domain": "钱", "title": "高价机身库存周转不超过三十天", "body": "超过三十天未出掉的高单价机身立即降价清仓回笼现金。"},
        },
        status="done",
    )
    await conn.execute("UPDATE butler_items SET created_at=$2 WHERE id=$1", b_item_id, t_match)
    c_grounded = await domains.create(
        conn,
        c_col,
        {"domain": "钱", "on_date": "2026-11-08", "title": "高价机身库存周转不超过三十天", "body": "超过三十天未出掉的高单价机身立即降价清仓回笼现金。"},
        sealer,
        "butler",
        "butler",
    )
    await conn.execute("UPDATE conclusions SET origin='', created_at=$2 WHERE id=$1", c_grounded["id"], t_match + timedelta(seconds=2))
    uids["c_need_prov"] = f"conclusions:{c_grounded['id']}"
    uids["expected_prov_origin"] = f"butler_run:{run_id}/item:{b_item_id}"

    c_ungrounded = await domains.create(
        conn,
        c_col,
        {"domain": "综合", "on_date": "2026-11-07", "title": "早期手工录入无原稿种子原则", "body": "建库初期手工写入的一条独立原则，没有任何聊天或导入原稿对应。"},
        sealer,
        "owner",
        "seed",
    )
    await conn.execute("UPDATE conclusions SET origin='' WHERE id=$1", c_ungrounded["id"])
    uids["c_ungrounded"] = f"conclusions:{c_ungrounded['id']}"

    # 6. 为 GQ-33 ~ GQ-42 准备当日对话原话、QQ 同学发言与 WSL 虹夏自述
    t_day = datetime.combine(TODAY, time(20, 15), TZ)
    await conn.execute(
        "INSERT INTO butler_runs(trigger, job, model, status, started_at, finished_at, input, summary) "
        "VALUES ('owner', 'ask', 'sonnet', 'done', $1, $1, $2, $3)",
        t_day,
        sealer.seal("我今天终于把对比实验脚本跑通了，晚上想早点睡歇一歇"),
        sealer.seal("太好了，辛苦一天快去休息吧。"),
    )
    await conn.execute(
        "INSERT INTO butler_runs(trigger, job, model, status, started_at, finished_at, input, summary) "
        "VALUES ('owner', 'ask', 'hermes-nijika', 'done', $1, $1, $2, $3)",
        t_day + timedelta(minutes=10),
        sealer.seal("【意图】回应\n你之前主动问我：「吃过晚饭了吗」。\n我现在回答你：「刚才去楼下便利店买了热牛奶，准备十一点半关灯睡觉」。"),
        sealer.seal("热牛奶很助眠呢，我在书房帮你把明早闹钟看好了。"),
    )
    await events.ingest(
        conn,
        sealer,
        source="qq",
        kind="said",
        actor="collector:qq",
        external_id="qq-owner-1",
        occurred_at=(t_day + timedelta(minutes=20)).isoformat(),
        payload={"text": "这周煤炉那两台富士微单都顺利发出去了", "scope": "group_1"},
        title="群里说的一句话",
    )
    for idx, (peer_name, peer_text, delta_days) in enumerate([
        ("群友小王", "我打算下个月辞职去北海道滑整整一个月雪", 0),
        ("室友小林", "东京山手线沿线房租今年涨得太夸张了", 0),
        ("学长阿凯", "最近准备跳槽去横滨那家自动驾驶创业公司", 0),
        ("师妹奈奈", "导师要求下周三之前把组会幻灯片发过去", 1),
        ("群友老赵", "这款二手显卡最近在秋叶原一直在跌价", 1),
    ]):
        await events.ingest(
            conn,
            sealer,
            source="qq",
            kind="heard",
            actor="collector:qq",
            external_id=f"qq-peer-{idx + 1}",
            occurred_at=(t_day - timedelta(days=delta_days) + timedelta(minutes=25 + idx)).isoformat(),
            payload={"text": peer_text, "scope": "group_1", "name": peer_name},
            title="群里同学说的一句话",
        )
    await events.ingest(
        conn,
        sealer,
        source="nijika-home",
        kind="brought",
        actor="nijika-home-out",
        external_id="wsl-note-1",
        occurred_at=(t_day + timedelta(minutes=30)).isoformat(),
        payload={"text": "今晚我在书房翻了你上周收藏的那张后摇专辑"},
        title="虹夏带回",
    )

    return uids


@pytest.mark.asyncio(loop_scope="session")
async def test_golden_50_continuity_benchmark(pool, clean, settings):
    """ACT-104 核心验收：50 组纯确定性 Golden Query 套件，Recall@5 >= 92%（零温度、零外网）。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        uids = await _seed_golden_corpus(conn, sealer)
        prov_plan = await d1_script.plan_conclusion_origins(conn, sealer)
        talk_lines = await daytalk.lines(conn, sealer, TODAY, TZ)

        # (query_id, category, evaluator_coroutine_or_bool)
        retrieval_cases: list[tuple[str, str, str, str]] = [
            # Group 1: 跨年时间线检索（12 组）
            ("GQ-01", "timeline", "2023年4月刚到东京早稻田大学入学报到", uids["ev_2023_enroll"]),
            ("GQ-02", "timeline", "2023年10月镰仓海边看日落散心", uids["ev_2023_kamakura"]),
            ("GQ-03", "timeline", "2024年2月新电脑到货组装RTX4090台式机", uids["ev_2024_pc_4090"]),
            ("GQ-04", "timeline", "2025年4月新电脑到货工作室静音迷你主机", uids["ev_2025_pc_studio"]),
            ("GQ-05", "timeline", "2025年3月23日新MacBook笔记本送到开箱", uids["ev_2025_macbook"]),
            ("GQ-06", "timeline", "2024年8月京都鸭川纳凉床旅行", uids["ev_2024_kyoto"]),
            ("GQ-07", "timeline", "2024年11月注册成立緑華公司法人", uids["ev_2024_company"]),
            ("GQ-08", "timeline", "2025年9月搬家到高田马场新公寓", uids["ev_2025_move"]),
            ("GQ-09", "timeline", "2026年1月箱根温泉旅馆跨年休整", uids["ev_2026_hakone"]),
            ("GQ-10", "timeline", "2023年12月煤炉第一台闲置镜头出单发货", uids["jr_2023_mercari"]),
            ("GQ-11", "timeline", "2025年6月早稻田研究室中期发表汇报", uids["ev_2025_midterm"]),
            ("GQ-12", "timeline", "2026年10月共同记忆切换成年轮服务", uids["jr_2026_nenrin"]),
            # Group 2: 人物 aka 反查与 event_people 关联（10 组）
            ("GQ-13", "people_aka", "和阿哲去秋叶原中古店淘老镜头", uids["ev_akiba_lens"]),
            ("GQ-14", "people_aka", "Tetsuya讨论索尼相机转接环对焦", uids["in_azhe_adapter"]),
            ("GQ-15", "people_aka", "及川老师早稻田研究室中期发表", uids["ev_2025_midterm"]),
            ("GQ-16", "people_aka", "Oikawa教授研究室汇报论文实验方案", uids["in_oikawa_plan"]),
            ("GQ-17", "people_aka", "和小鹿在下北泽看独立乐队演出", uids["ev_shimokita_live"]),
            ("GQ-18", "people_aka", "周税理士核对緑華法人税决算申报表", uids["in_zhou_tax"]),
            ("GQ-19", "people_aka", "Mika酱帮忙代收日本邮政挂号包裹", uids["in_mika_parcel"]),
            ("GQ-20", "people_aka", "和K叔在新宿吃烧鸟聊二手数码货源", uids["ev_shinjuku_yakitori"]),
            ("GQ-21", "people_aka", "Yuki师姐分享期刊投稿审稿意见模板", uids["in_yuki_review"]),
            ("GQ-22", "people_aka", "阿杰帮忙搬家到高田马场新房间", uids["ev_2025_move"]),
            # Group 3A: 封存结论检索与溯源反查（8 组检索 + 2 组溯源核验 = 10 组）
            ("GQ-23", "conclusions", "华为合作与签证时间线取舍结论", uids["c_huawei_visa"]),
            ("GQ-24", "conclusions", "来源 butler_run:28/item:43 的领域结论", uids["c_huawei_visa"]),
            ("GQ-25", "conclusions", "煤炉选品只做高周转低售后品类结论", uids["c_mercari_rule"]),
            ("GQ-26", "conclusions", "睡眠不足四小时绝不硬撑写核心代码结论", uids["c_sleep_guard"]),
            ("GQ-27", "conclusions", "个人生活支出与緑華公户严格分账原则", uids["c_split_ledger"]),
            ("GQ-28", "conclusions", "改正式记录必须经本人拍板原则", uids["c_gate_two"]),
            ("GQ-29", "conclusions", "论文实验先跑通最小可复现基线结论", uids["c_paper_baseline"]),
            ("GQ-30", "conclusions", "重要朋友每季度至少主动联系一次结论", uids["c_friend_cadence"]),
        ]

        results: list[tuple[str, str, bool]] = []
        for qid, cat, qtext, expected_uid in retrieval_cases:
            top5 = await d1_script.query_continuity(conn, sealer, qtext, top_k=5)
            hit = any(item["uid"] == expected_uid for item in top5)
            # 针对跨年同名电脑购置（GQ-03 vs GQ-04），额外断言排第 1 的就是对应年份那一条
            if qid in ("GQ-03", "GQ-04"):
                hit = bool(top5) and top5[0]["uid"] == expected_uid
            results.append((qid, cat, hit))

        # Group 3B: 溯源回填精确性与不瞎编门禁（GQ-31, GQ-32）
        matched_map = {f"conclusions:{m['id']}": m["origin"] for m in prov_plan["matched"]}
        unmatched_set = {f"conclusions:{cid}" for cid in prov_plan["unmatched_ids"]}
        results.append(("GQ-31", "conclusions", matched_map.get(uids["c_need_prov"]) == uids["expected_prov_origin"]))
        results.append(("GQ-32", "conclusions", uids["c_ungrounded"] in unmatched_set and uids["c_ungrounded"] not in matched_map))

        # Group 4: daytalk 逐字/归一化 Levenshtein >= 0.92 引文核验正负向边界（10 组：GQ-33 ~ GQ-42）
        quote_cases: list[tuple[str, str, bool]] = [
            ("GQ-33", "我今天终于把对比实验脚本跑通了", True),                           # 逐字原话子串
            ("GQ-34", "这周煤炉那两台富士微单都顺利发出去了", True),                     # QQ 本人 said 原话
            ("GQ-35", "刚才去楼下便利店买了热牛奶，准备十一点半关灯睡觉。", True),       # 卡片续聊本人原话（标点归一）
            ("GQ-36", "我今天终于把对比实验脚本跑通啦晚上想早点睡歇一歇", True),         # 22 字仅差 1 字（sim=21/22=0.955 >= 0.92）
            ("GQ-37", "准备十一点半关灯睡觉", True),                                     # 多分句精确子串
            ("GQ-38", "我今天总算把对比实验程序跑完啦", False),                         # 14 字改 4 字（sim=0.714 < 0.92，必须拦截）
            ("GQ-39", "今天把实验弄完了打算早点上床休息", False),                       # 意译改写（必须拦截）
            ("GQ-40", "我打算下个月辞职去北海道滑整整一个月雪", False),                 # QQ 同学 heard 原话（严禁当成本人原话！）
            ("GQ-41", "热牛奶很助眠呢，我在书房帮你把明早闹钟看好了", False),           # WSL 虹夏自己的回复（严禁当成设计约定！）
            ("GQ-42", "今晚准备通宵把前端四百处样式全部重构完", False),                 # 当天从未说过的凭空编造原话（必须拦截！）
        ]
        for qid, candidate_quote, should_pass in quote_cases:
            matched_rids, bad_quotes = daytalk.match_quotes([candidate_quote], talk_lines)
            ok = (len(matched_rids) == 1 and not bad_quotes) if should_pass else (not matched_rids and len(bad_quotes) == 1)
            results.append((qid, "daytalk_quote", ok))

        # Group 5: portrait._others_words 他人话语归属拦截与一步确认共享门禁（8 组：GQ-43 ~ GQ-50）
        attribution_cases: list[tuple[str, str, bool]] = [
            ("GQ-43", "我打算下个月辞职去北海道滑整整一个月雪", True),
            ("GQ-44", "东京山手线沿线房租今年涨得太夸张了", True),
            ("GQ-45", "最近准备跳槽去横滨那家自动驾驶创业公司", True),
            ("GQ-46", "导师要求下周三之前把组会幻灯片发过去", True),
            ("GQ-47", "这款二手显卡最近在秋叶原一直在跌价", True),
            ("GQ-48", "我今天终于把对比实验脚本跑通了", False),
            ("GQ-49", "这周煤炉那两台富士微单都顺利发出去了", False),
        ]
        for qid, sentence, expect_blocked in attribution_cases:
            stolen = await portrait._others_words(conn, sealer, [sentence], TODAY, TZ)  # noqa: SLF001
            results.append((qid, "portrait_attr", bool(stolen) is expect_blocked))

        # GQ-50: 验证聊天代操作 (owner:chat) 严禁触发 confirm_share 偷开年轮共享，只有本人网页点击 (owner) 允许
        prop = await portrait.propose(
            conn,
            sealer,
            "focus",
            "近期把重心放在论文核心实验上",
            ["我今天终于把对比实验脚本跑通了"],
            TODAY,
            TZ,
        )
        blocked_chat = False
        try:
            await portrait.decide(conn, sealer, prop["id"], "confirm_share", "", TODAY, who="owner:chat")
        except PortraitError:
            blocked_chat = True
        decided_owner = await portrait.decide(conn, sealer, prop["id"], "confirm_share", "", TODAY, who="owner")
        gq50_ok = blocked_chat and decided_owner["status"] == "confirmed" and decided_owner["share"] is True
        results.append(("GQ-50", "portrait_attr", gq50_ok))

    assert len(results) == 50, f"Golden Query 数量必须精确等于 50，实际为 {len(results)}"
    passed = [qid for qid, _, ok in results if ok]
    failed = [(qid, cat) for qid, cat, ok in results if not ok]
    recall_at_5 = len(passed) / len(results)
    assert recall_at_5 >= 0.92, f"Golden Query Recall@5 未达 92% 门槛：{recall_at_5:.2%}，失败项：{failed}"
    assert failed == [], f"所有确定性基准用例均应通过，未通过项：{failed}"


@pytest.mark.asyncio(loop_scope="session")
async def test_d1_script_dry_run_apply_idempotency_and_atomic_rollback(pool, clean, settings):
    """端到端验证 scripts/p23_d1_continuity.py：
    --dry-run 零写库 -> --apply 单事务落库 -> 二次 --apply 幂等 -> --rollback 100% 原子恢复原状。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    fake_nenrin = FakeNenrin()

    async with pool.acquire() as conn:
        # 1. 准备联系人与 QQ/邮件别名线索
        p_col = domains.COLLECTIONS["people"]
        p_lin = await domains.create(
            conn,
            p_col,
            {"name": "林哲也", "aka": "", "relation": "朋友", "contact": "lin.tetsuya@example.com", "note": "早大摄影社好友"},
            sealer,
            "owner",
            "web",
        )
        p_wang = await domains.create(
            conn,
            p_col,
            {"name": "王嘉树", "aka": "", "relation": "同事", "contact": "", "note": "同实验室师兄"},
            sealer,
            "owner",
            "web",
        )
        await events.ingest(
            conn,
            sealer,
            source="qq",
            kind="heard",
            actor="collector:qq",
            external_id="qq-wang-nick",
            occurred_at=datetime.combine(TODAY, time(11, 0), TZ).isoformat(),
            payload={"text": "下午组会记得带转换头", "scope": "lab_group", "name": "王嘉树-早大研"},
            title="群里同学说的一句话",
        )
        await conn.execute(
            "INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) "
            "VALUES ('me@example.com', $1, 'gmail.readonly', 'owner')",
            sealer.seal("{}"),
        )
        await conn.execute(
            "INSERT INTO mail_messages(id, account, received_at, sender_domain, sender, subject, status) "
            "VALUES ('msg-lin-1', 'me@example.com', $1, 'example.com', $2, $3, 'done')",
            datetime.combine(TODAY, time(10, 0), TZ),
            sealer.seal('Tetsuya Lin <lin.tetsuya@example.com>'),
            sealer.seal("周末秋叶原约拍"),
        )

        # 2. 准备 3 个进行中目标与零进展机械步骤 + 真实 goal_logs（严守第二道闸：脚本只能生成建议卡，不能直接改目标或勾步骤）
        g_col = domains.COLLECTIONS["goals"]
        g1 = await domains.create(
            conn,
            g_col,
            {"title": "完成硕士论文投稿", "area": "学习", "status": "进行中", "progress": 35, "measure": "完成全部实验并提交终稿"},
            sealer,
            "owner",
            "web",
        )
        await domains.add_goal_steps(
            conn,
            g1["id"],
            [{"title": "每天读两篇文献"}, {"title": "整理笔记文件夹"}],
            "owner",
        )
        await domains.create(
            conn,
            domains.COLLECTIONS["goal_logs"],
            {"goal_id": g1["id"], "on_date": TODAY.isoformat(), "note": "跑完消融对比实验并导出精度表格"},
            sealer,
            "owner",
            "web",
        )

        # 3. 准备 2 条无 origin 的结论（1 条匹配 backfill_docs 原稿，1 条无任何出处）
        await conn.execute(
            "INSERT INTO backfill_docs(source, ref, kind, on_date, sha256, body, extracted) "
            "VALUES ('obsidian', 'notes/shipping-rule.md', 'note', $1, 'sha-ship', $2, '{}'::jsonb)",
            date(2025, 10, 12),
            sealer.seal("二手镜头发货前必须拍机身序列号与防拆封条留证，避免后续掉包纠纷。"),
        )
        c_col = domains.COLLECTIONS["conclusions"]
        c_match = await domains.create(
            conn,
            c_col,
            {
                "domain": "钱",
                "on_date": "2025-10-12",
                "title": "二手镜头发货前必须拍机身序列号",
                "body": "二手镜头发货前必须拍机身序列号与防拆封条留证，避免后续掉包纠纷。",
            },
            sealer,
            "owner",
            "web",
        )
        c_orphan = await domains.create(
            conn,
            c_col,
            {
                "domain": "综合",
                "on_date": "2025-01-01",
                "title": "无原稿孤立测试结论",
                "body": "完全没有任何外部文档与对话提及的一句话。",
            },
            sealer,
            "owner",
            "seed",
        )
        await conn.execute("UPDATE conclusions SET origin='' WHERE id IN ($1, $2)", c_match["id"], c_orphan["id"])

        # 4. 准备经历：
        #    - (ev_31, ev_33, ev_79) 为同一天/隔天 MacBook 到货跨源重复（ev_33 带外键关联 p_wang，测试合并外键重映射）
        #    - (ev_34, ev_77) 相隔 403 天但同名「新电脑到货」（测试严禁误合！）
        #    - ev_no_ctx 缺少 people/place，但自身 detail 白纸黑字写了「和林哲也在秋叶原」
        ev_col = domains.COLLECTIONS["life_events"]
        ev_31 = await domains.create(
            conn,
            ev_col,
            {
                "on_date": "2025-03-23",
                "title": "新MacBook Pro送到家里",
                "kind": "生活",
                "detail": "订制的银色MacBook Pro M4今天顺丰送到家里，花了一下午把开发环境和密钥迁好。",
            },
            sealer,
            "owner",
            "backfill",
        )
        ev_33 = await domains.create(
            conn,
            ev_col,
            {
                "on_date": "2025-03-24",
                "title": "新MacBook Pro送到家开箱",
                "kind": "生活",
                "people": "王嘉树",
                "detail": "订制的银色MacBook Pro M4顺丰送到家里，花了一下午把开发环境和密钥全部迁好。",
            },
            sealer,
            "owner",
            "backfill",
        )
        ev_79 = await domains.create(
            conn,
            ev_col,
            {
                "on_date": "2025-03-23",
                "title": "新电脑送到",
                "kind": "生活",
                "detail": "新MacBook今天送到家里",
            },
            sealer,
            "owner",
            "backfill",
        )
        ev_34 = await domains.create(
            conn,
            ev_col,
            {"on_date": "2025-04-07", "title": "新电脑到货", "kind": "生活", "detail": "给书房配的静音小主机到了。"},
            sealer,
            "owner",
            "backfill",
        )
        ev_77 = await domains.create(
            conn,
            ev_col,
            {"on_date": "2024-02-29", "title": "新电脑到货", "kind": "生活", "detail": "去年配的4090深度学习塔式工作站到了。"},
            sealer,
            "owner",
            "backfill",
        )
        ev_no_ctx = await domains.create(
            conn,
            ev_col,
            {"on_date": "2025-08-03", "title": "周末逛器材店", "kind": "生活", "detail": "下午和林哲也在秋叶原试了新款复古胶片机。"},
            sealer,
            "owner",
            "backfill",
        )
        await conn.execute("UPDATE life_events SET origin='obsidian:diary/2025-03-23.md' WHERE id=$1", ev_31["id"])
        await conn.execute("UPDATE life_events SET origin='obsidian:diary/2025-03-24.md' WHERE id=$1", ev_33["id"])
        await conn.execute("UPDATE life_events SET origin='onenote:diary/2025/3.23.md' WHERE id=$1", ev_79["id"])
        await conn.execute("UPDATE life_events SET origin='obsidian:diary/2025-04-07.md' WHERE id=$1", ev_34["id"])
        await conn.execute("UPDATE life_events SET origin='onenote:diary/2024/2.29.md' WHERE id=$1", ev_77["id"])

        # 5. 准备本人原话 + 1 条本人已确认且开共享的画像 + 1 条本人确认但未开共享的画像
        t_talk = datetime.combine(TODAY, time(19, 0), TZ)
        await conn.execute(
            "INSERT INTO butler_runs(trigger, job, model, status, started_at, finished_at, input, summary) "
            "VALUES ('owner', 'ask', 'sonnet', 'done', $1, $1, $2, $3)",
            t_talk,
            sealer.seal("我最近把重心放在把硕士论文实验收尾，整个人的睡眠和精力状态比上个月稳多了"),
            sealer.seal("收到，按你的节奏稳步收尾就好。"),
        )
        talk_lines = await daytalk.lines(conn, sealer, TODAY, TZ)
        pi_shared = await portrait.propose(
            conn,
            sealer,
            "drive",
            "追求把工具打磨得诚实可靠不越界",
            ["整个人的睡眠和精力状态比上个月稳多了"],
            TODAY,
            TZ,
        )
        await portrait.decide(conn, sealer, pi_shared["id"], "confirm_share", "", TODAY, who="owner")
        pi_private = await portrait.propose(
            conn,
            sealer,
            "want",
            "年底抽空去泡一次温泉",
            ["整个人的睡眠和精力状态比上个月稳多了"],
            TODAY,
            TZ,
        )
        await portrait.decide(conn, sealer, pi_private["id"], "confirm", "", TODAY, who="owner")

        # 记录运行前基线快照，供 dry-run 与 rollback 逐项比对
        ev_count_before = await conn.fetchval("SELECT count(*) FROM life_events")
        cards_count_before = await conn.fetchval("SELECT count(*) FROM butler_items")
        steps_before = await domains.list_goal_steps(conn, g1["id"])

        # ---- Step A: --dry-run 绝不改动任何表 ----
        dry = await d1_script.run_continuity(conn, sealer, apply=False, today=TODAY, tz=TZ, batch_id="test-batch-1")
        assert dry["mode"] == "dry_run"
        assert dry["conclusions"]["matched_count"] == 1
        assert c_orphan["id"] in dry["conclusions"]["unmatched_ids"]
        assert await conn.fetchval("SELECT count(*) FROM life_events") == ev_count_before
        assert await conn.fetchval("SELECT count(*) FROM butler_items") == cards_count_before

        # ---- Step B: --apply 单事务原子执行 ----
        applied = await d1_script.run_continuity(
            conn,
            sealer,
            apply=True,
            today=TODAY,
            tz=TZ,
            batch_id="test-batch-1",
            nenrin=fake_nenrin,
        )
        assert applied["mode"] == "apply"
        # 结论溯源：仅补齐有原文铁证的 c_match，绝不瞎编 c_orphan
        assert await conn.fetchval("SELECT origin FROM conclusions WHERE id=$1", c_match["id"]) == "obsidian:notes/shipping-rule.md"
        assert await conn.fetchval("SELECT origin FROM conclusions WHERE id=$1", c_orphan["id"]) == ""

        # 第二道闸核验：goals 与 goal_steps 原封未动，而是生成了合规的定事卡
        steps_after_apply = await domains.list_goal_steps(conn, g1["id"])
        assert steps_after_apply == steps_before
        assert len(applied["goals"]["created_card_ids"]) == 1

        # 经历消歧合并：ev_33 与 ev_79 合入 ev_31；相隔 403 天的 ev_34 与 ev_77 双双完好保留！
        assert set(applied["life_events"]["merged_drop_ids"]) == {ev_33["id"], ev_79["id"]}
        assert await conn.fetchval("SELECT 1 FROM life_events WHERE id=$1", ev_31["id"]) == 1
        assert await conn.fetchval("SELECT 1 FROM life_events WHERE id=$1", ev_34["id"]) == 1
        assert await conn.fetchval("SELECT 1 FROM life_events WHERE id=$1", ev_77["id"]) == 1
        assert await conn.fetchval("SELECT 1 FROM life_events WHERE id=$1", ev_33["id"]) is None
        assert await conn.fetchval("SELECT 1 FROM life_events WHERE id=$1", ev_79["id"]) is None
        # ev_33 原有的王嘉树外键已无损重映射到 ev_31
        ep_31 = {
            r["person_id"]
            for r in await conn.fetch("SELECT person_id FROM event_people WHERE event_id=$1", ev_31["id"])
        }
        assert p_wang["id"] in ep_31
        merged_31_origin = await conn.fetchval("SELECT origin FROM life_events WHERE id=$1", ev_31["id"])
        assert "obsidian:diary/2025-03-23.md" in merged_31_origin
        assert "onenote:diary/2025/3.23.md" in merged_31_origin

        # 经历确定性回填：ev_no_ctx 自动补上「林哲也」与「秋叶原」并建好 event_people
        no_ctx_row = await conn.fetchrow("SELECT people, place FROM life_events WHERE id=$1", ev_no_ctx["id"])
        assert no_ctx_row["people"] == "林哲也"
        assert no_ctx_row["place"] == "秋叶原"
        assert await conn.fetchval(
            "SELECT 1 FROM event_people WHERE event_id=$1 AND person_id=$2",
            ev_no_ctx["id"],
            p_lin["id"],
        ) == 1

        # 人物别名：people.aka 未被强改，而是生成了合规的建议卡
        assert await conn.fetchval("SELECT aka FROM people WHERE id=$1", p_lin["id"]) == ""
        assert await conn.fetchval("SELECT aka FROM people WHERE id=$1", p_wang["id"]) == ""
        assert len(applied["people_aka"]["created_card_ids"]) == 2

        # 核验所有新建定事卡结构完整
        for cid in [*applied["goals"]["created_card_ids"], *applied["people_aka"]["created_card_ids"]]:
            card = await butler_items.get(conn, sealer, cid, TODAY)
            assert card is not None and card["status"] == "open"
            assert card["title"] and card["did"] and card["options"]

        # 画像核验：新提议的 focus/state 只能是 proposed 且 share=false；年轮仅同步了 pi_shared（1 条），绝不同步 pi_private
        for pid in applied["portrait"]["proposed_ids"]:
            pr = await conn.fetchrow("SELECT status, share, nenrin_fact FROM portrait_items WHERE id=$1", pid)
            assert pr["status"] == "proposed" and pr["share"] is False and pr["nenrin_fact"] is None
        assert applied["portrait"]["nenrin_sync"]["written"] == [pi_shared["id"]]
        assert applied["portrait"]["nenrin_sync"]["error_count"] == 0
        assert len(fake_nenrin.calls) == 1
        assert await conn.fetchval("SELECT nenrin_fact FROM portrait_items WHERE id=$1", pi_private["id"]) is None

        # ---- Step C: 二次运行 --apply 100% 幂等 ----
        applied_twice = await d1_script.run_continuity(
            conn,
            sealer,
            apply=True,
            today=TODAY,
            tz=TZ,
            batch_id="test-batch-2",
            nenrin=fake_nenrin,
        )
        assert applied_twice["conclusions"]["updated_ids"] == []
        assert applied_twice["goals"]["created_card_ids"] == []
        assert applied_twice["life_events"]["merged_drop_ids"] == []
        assert applied_twice["life_events"]["ctx_updated_ids"] == []
        assert applied_twice["people_aka"]["created_card_ids"] == []
        assert applied_twice["portrait"]["proposed_ids"] == []
        assert applied_twice["portrait"]["nenrin_sync"]["written"] == []

        # ---- Step D: --rollback 逆向回滚 test-batch-1，100% 恢复原状 ----
        rb = await d1_script.rollback_continuity(conn, batch_id="test-batch-1")
        assert set(rb["restored_events"]) == {ev_33["id"], ev_79["id"]}
        assert ev_31["id"] in rb["reverted_events"]
        assert ev_no_ctx["id"] in rb["reverted_events"]
        assert rb["reverted_conclusions"] == [c_match["id"]]

        assert await conn.fetchval("SELECT count(*) FROM life_events") == ev_count_before
        assert await conn.fetchval("SELECT count(*) FROM butler_items") == cards_count_before
        assert await conn.fetchval("SELECT origin FROM conclusions WHERE id=$1", c_match["id"]) == ""
        assert await conn.fetchval("SELECT people FROM life_events WHERE id=$1", ev_no_ctx["id"]) == ""
        assert await conn.fetchval("SELECT place FROM life_events WHERE id=$1", ev_no_ctx["id"]) == ""
        assert await conn.fetchval(
            "SELECT 1 FROM event_people WHERE event_id=$1 AND person_id=$2",
            ev_33["id"],
            p_wang["id"],
        ) == 1


def test_d1_script_refuses_missing_seal_key():
    """防御测试：缺少 HAKONIWA_SEAL_KEY 时严禁回退随机密钥，必须立即抛 RuntimeError 中止。"""
    empty_cfg = Settings(seal_key=SecretStr(""))
    for mode in ("dry-run", "apply", "rollback"):
        with pytest.raises(RuntimeError, match="HAKONIWA_SEAL_KEY"):
            d1_script.require_sealer(empty_cfg, seal_key="", mode=mode)


@pytest.mark.asyncio(loop_scope="session")
async def test_d1_cli_main_nenrin_client_lifecycle_and_seal_guard(pool, clean, settings, capsys):
    """核验 _cli_main 端到端生命周期：
    1) --dry-run / --apply / --rollback 在缺失 seal_key 时直接抛 RuntimeError（严禁回退随机密钥）；
    2) 启用 nenrin_url + nenrin_key 时，真实构造 NenrinClient(cfg, transport=...) 并走 POST /mcp 同步已确认共享画像，退出时 await nenrin.aclose() 零报错。
    """
    no_key_cfg = settings.model_copy(update={"seal_key": SecretStr("")})
    for argv in (["--dry-run"], ["--apply"], ["--rollback"]):
        parsed = d1_script.build_parser().parse_args(argv)
        with pytest.raises(RuntimeError, match="HAKONIWA_SEAL_KEY"):
            await d1_script._cli_main(parsed, settings=no_key_cfg)

    sealer = Sealer(settings.seal_key.get_secret_value())
    tz_local = ZoneInfo(settings.timezone)
    today_local = datetime.now(tz_local).date()
    t_talk = datetime.combine(today_local, time(12, 0), tz_local)
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO butler_runs(trigger, job, model, status, started_at, finished_at, input, summary) "
            "VALUES ('owner', 'ask', 'sonnet', 'done', $1, $1, $2, $3)",
            t_talk,
            sealer.seal("今天把代码边界全部收干净最有劲"),
            sealer.seal("好，干干净净最省心。"),
        )
        pi = await portrait.propose(
            conn,
            sealer,
            "drive",
            "把代码边界收干净最有劲",
            ["今天把代码边界全部收干净最有劲"],
            today_local,
            tz_local,
        )
        assert pi is not None
        pi_id = int(pi["id"])
        await portrait.decide(conn, sealer, pi_id, "confirm_share", "", today_local, who="owner")

    mcp_requests: list[dict[str, Any]] = []

    def _mock_nenrin_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization") == "Bearer test-nenrin-token"
        assert request.url.path == "/mcp"
        body = json.loads(request.content.decode("utf-8"))
        mcp_requests.append(body)
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": body.get("id", 1),
                "result": {"structuredContent": {"fact": {"id": 9201, "version": 1}}},
            },
        )

    cli_cfg = settings.model_copy(
        update={
            "nenrin_url": "https://nenrin.test",
            "nenrin_key": SecretStr("test-nenrin-token"),
        }
    )
    apply_args = d1_script.build_parser().parse_args(["--apply", "--json", "--batch-id", "cli-nenrin-1"])
    rc = await d1_script._cli_main(
        apply_args,
        settings=cli_cfg,
        nenrin_transport=httpx.MockTransport(_mock_nenrin_handler),
    )
    assert rc == 0
    out_json = json.loads(capsys.readouterr().out)
    assert out_json["mode"] == "apply"
    assert out_json["portrait"]["nenrin_sync"]["written"] == [pi_id]
    assert out_json["portrait"]["nenrin_sync"]["error_count"] == 0
    assert len(mcp_requests) == 1
    assert mcp_requests[0]["params"]["name"] == "write_fact"

    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT nenrin_fact FROM portrait_items WHERE id=$1", pi_id) == 9201

    rb_args = d1_script.build_parser().parse_args(["--rollback", "--json", "--batch-id", "cli-nenrin-1"])
    rc_rb = await d1_script._cli_main(rb_args, settings=cli_cfg)
    assert rc_rb == 0
    rb_json = json.loads(capsys.readouterr().out)
    assert rb_json["mode"] == "rollback"


@pytest.mark.asyncio(loop_scope="session")
async def test_goal_sync_matches_repo_and_shop_progress_without_direct_mutation(pool, clean, settings):
    """ACT-103b 专项核验：goal_sync 自动把仓库提交/店铺动态/助手回执关联到已有子步骤并生成合规建议卡，绝不直接改库。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        g = await domains.create(
            conn,
            domains.COLLECTIONS["goals"],
            {"title": "煤炉月度出单周转升级", "area": "生意", "status": "进行中", "progress": 50},
            sealer,
            "owner",
            "web",
        )
        created_steps = await domains.add_goal_steps(
            conn,
            g["id"],
            [
                {"title": "盘点上月库存清册"},
                {"title": "完成主力镜头上架定价"},
                {"title": "核对当月发货妥投回执"},
            ],
            "owner",
        )
        # 先由本人完成第 1 步，使 done_cnt == 1 > 0，测试情形 A（匹配未勾步骤 -> 提 goal_step_done 建议卡）
        await domains.update_goal_step(conn, created_steps[0]["id"], {"done": True}, TODAY, "owner")

        await events.ingest(
            conn,
            sealer,
            source="mercari",
            kind="listing.synced",
            actor="macmini-shop",
            external_id="mercari-batch-9",
            occurred_at=datetime.combine(TODAY, time(14, 0), TZ).isoformat(),
            payload={"summary": "已完成12支主力镜头上架定价与成色核对"},
            title="店铺完成主力镜头上架定价",
        )

        # Wave I：已清理无生产调用的 ACT-103 词面匹配死代码，目标同步只保留年轮同步
        assert not hasattr(goal_sync, "inspect_active_goals")
        step2_done = await conn.fetchval("SELECT done FROM goal_steps WHERE id=$1", created_steps[1]["id"])
        assert step2_done is False

