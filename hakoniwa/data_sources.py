"""数据源登记表（2026-11-16，计划 docs/plans/one-agent-20261115.md 阶段 3.1）。

箱庭采集的每一样数据在这里有一行：存在哪、多久更新一次、多久没新数据算旧了、虹夏用哪个工具读。
守门测试（tests/test_data_sources.py）要求每一样都有她读得到的路，或者写明不给她读的理由；
现在读不到的几样先进那边的白名单，补一样减一样，白名单只减不增。
同一张表给设置里「她连着什么」那一页用（GET /api/sources）：每样一行，写最近更新到什么时候、正常还是旧了。
旧桌面设置页「信息流」原来自己有一份（events.INPUTS，2026-11-09），11-16 并进这里，events.data_sources() 从这里派生。

「多久算旧」和「她怎么读」是 agent 按代码现状写的，不是用户定的，可以改。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import asyncpg
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import domain_registry


@dataclass(frozen=True)
class Source:
    key: str
    label: str             # 给人看的名字
    stored: str            # 存在哪
    cadence: str           # 多久更新一次（给人看的话）
    latest_sql: str        # 最近一条数据的时间（timestamptz 或 date）；空串时用 latest_fn
    stale_after: timedelta | None = None   # 多久没有新数据算旧了；None = 不按时间判（他自己记的东西）
    her: str = ""          # 她用哪个工具读；空串 = 读不到
    not_for_her: str = ""  # 有意不给她读的理由
    latest_fn: Callable[[asyncpg.Connection], Awaitable[Any]] | None = None   # 有自己出处的（屏幕时长）从出处取
    how: str = ""          # 没接上、断了的时候怎么接（给人看）


async def _computer_latest(conn: asyncpg.Connection) -> Any:
    from . import screen_time
    return (await screen_time.latest(conn))[0]


async def _phone_latest(conn: asyncpg.Connection) -> Any:
    from . import screen_time
    return (await screen_time.latest(conn))[1]


async def _books_latest(conn: asyncpg.Connection) -> Any:
    probe = domain_registry.get_source_probe("books")
    if probe is not None:
        return await probe(conn)
    return await conn.fetchval("SELECT max(occurred_at) FROM events WHERE source = 'books'")


async def _reading_latest(conn: asyncpg.Connection) -> Any:
    probe = domain_registry.get_source_probe("reading")
    if probe is not None:
        return await probe(conn)
    return await conn.fetchval("SELECT max(occurred_at) FROM events WHERE source = 'books'")


async def _reading_cognition_latest(conn: asyncpg.Connection) -> Any:
    probe = domain_registry.get_source_probe("reading_cognition")
    if probe is not None:
        return await probe(conn)
    return None


async def _music_latest(conn: asyncpg.Connection) -> Any:
    probe = domain_registry.get_source_probe("music")
    if probe is not None:
        return await probe(conn)
    return await conn.fetchval("SELECT max(occurred_at) FROM events WHERE source = 'music'")


async def _cinema_latest(conn: asyncpg.Connection) -> Any:
    probe = domain_registry.get_source_probe("cinema")
    if probe is not None:
        return await probe(conn)
    return await conn.fetchval("SELECT max(occurred_at) FROM events WHERE source = 'cinema'")


async def _mail_latest(conn: asyncpg.Connection) -> Any:
    probe = domain_registry.get_source_probe("mail")
    if probe is not None:
        return await probe(conn)
    return None


H = timedelta(hours=1)

SOURCES: tuple[Source, ...] = (
    Source("private_ai_letters", "私人助手留言", "private_ai_letters", "有留言时",
           "SELECT max(created_at) FROM private_ai_letters",
           not_for_her="点对点信箱。点名给小夏的留言单独投递到她的收件箱，其他通信不共享。"),
    Source("ai_resource_reviews", "工坊助手评价", "ai_resource_reviews", "本人评价会话时",
           "SELECT max(updated_at) FROM ai_resource_reviews", her='hakoniwa_digest(kind="quotas") 的工坊建议'),
    Source("personal_resources", "个人统一资源目录", "personal_resources", "增改资源或自动发现时",
           "SELECT max(updated_at) FROM personal_resources",
           her='小夏首包 resources:catalog 常驻速查 + hakoniwa_resources（list/search/get/upsert/discover）'),
    Source("mail", "邮箱", "mail_accounts、mail_messages、mail_info", "后台每几分钟同步一次",
           "", 3 * H, her="mail_search、mail_read、mail_info", latest_fn=_mail_latest, how="设置 → 邮箱连接"),
    Source("calendar", "日历", "calendar_events（Google 日历和本地日程）", "后台每十几分钟同步一次",
           "SELECT max(last_sync) FROM calendar_sync WHERE calendar_id <> '_'", 6 * H,
           her="hakoniwa_list(collection=\"calendar\")；脉搏头里有今天的", how="设置 → 邮箱连接，重新授权时勾上日历"),
    Source("computer", "电脑在用什么", "events：ActivityWatch 每小时一条摘要（screen_time.py 是出处）", "每小时",
           "", 3 * H, her="hakoniwa_nijika_context 的 rhythm.screen_today", latest_fn=_computer_latest, how="Mac 上的 ActivityWatch 和采集器"),
    Source("phone", "手机在用什么", "events：屏幕使用时间同步（晚 6–17 小时）、实时切换（只有勾选的 App）", "同步那一路一天几次",
           "", 30 * H, her="hakoniwa_nijika_context 的 rhythm.phone", latest_fn=_phone_latest, how="iPhone 快捷指令"),
    Source("health", "身体数据（Apple Health）", "health_samples", "iPhone 每天推",
           "SELECT max(created_at) FROM health_samples", 36 * H, her="hakoniwa_nijika_context 的 rhythm 健康；hakoniwa_nijika_recall 的健康",
           how="iPhone 快捷指令每天自动推"),
    Source("footprint", "去了哪（饭耳足迹）", "fanear_files", "手机有网时传上来",
           "SELECT max(updated_at) FROM fanear_files", 30 * H, her="hakoniwa_nijika_context 的 rhythm.places；day= 给那天的足迹", how="饭耳 App"),
    Source("visits", "到访地点（日々 Hibi）", "place_visits", "日々 Hibi 推过来",
           "SELECT max(created_at) FROM place_visits", 48 * H, her="hakoniwa_nijika_context 的 rhythm.places", how="日々 Hibi 推过来"),
    Source("recordings", "录音和转写（日々 Hibi）", "day_recordings", "录了才有",
           "SELECT max(created_at) FROM day_recordings", 48 * H,
           her="hakoniwa_nijika_recall 的录音；hakoniwa_nijika_context(day=…) 那天的录音原文", how="日々 Hibi 推过来"),
    Source("journal", "日记", "journal", "他写了才有",
           "SELECT max(updated_at) FROM journal", None, her="hakoniwa_nijika_recall 的日记；hakoniwa_list(collection=\"journal\")"),
    Source("ledger", "账本", "transactions", "记了才有",
           "SELECT max(created_at) FROM transactions", None, her="hakoniwa_digest(kind=\"finance\")；hakoniwa_list(collection=\"transactions\")"),
    Source("qq", "QQ 上说过的话", "events：qq / said、heard", "群里有人说话就有",
           "SELECT max(occurred_at) FROM events WHERE source='qq'", None, her="hakoniwa_nijika_context 的 qq_said_digest；hakoniwa_nijika_recall 的 QQ"),
    Source("music", "听歌", "music_plays（网页里放的）、music_moment（短期听腻与想继续听）", "放歌就有",
           "", None, her="hakoniwa_nijika_music；脉搏里近两小时听的歌", latest_fn=_music_latest),
    Source("cinema", "看片", "cinema_watches（放映厅里看的、交给 IINA / Infuse 的）", "看片就有",
           "", None,
           her="脉搏里正在看、近两小时看过的；hakoniwa_nijika_context(day=…) 的 watched；hakoniwa_nijika_recall 的 cinema",
           latest_fn=_cinema_latest),
    Source("nenrin", "年轮（大家的共同记忆）", "年轮服务；变更流进 events：nenrin", "有人写就有",
           "SELECT max(occurred_at) FROM events WHERE source='nenrin'", 24 * H, her="年轮 MCP（search_facts、context_for_task）"),
    Source("inventory", "机器和服务清单", "inventory_runs、inventory", "OCI 和 Mac 定时采集",
           "SELECT max(collected_at) FROM inventory_runs", 3 * H, her="hakoniwa_secrets（只给位置，不给值）", how="OCI 和 Mac 的定时采集"),
    Source("quotas", "模型额度", "quota_runs、quotas", "OCI 和 Mac 定时采集（含 HG / Cockpit / Magpie / T3 统一对账）",
           "SELECT max(collected_at) FROM quota_runs", 3 * H,
           her='hakoniwa_digest(kind="quotas")；hakoniwa_list(collection="quotas")', how="OCI、Mac mini（HG）与 MacBook（Cockpit/Magpie）只读采集"),
    Source("charges", "订阅扣费明细", "charges（从信里认出来的扣费）", "收信时认出来",
           "SELECT max(created_at) FROM charges", None,
           her="hakoniwa_digest(kind=\"finance\") 的 subscriptions：未来 30 天要扣的、近 30 天扣过的"),
    Source("photos", "照片", "photo_assets", "Mac 上的照片图库同步与手机相册上报",
           "SELECT max(created_at) FROM photo_assets", 72 * H, how="Mac 上的照片采集或手机端上报",
           her="hakoniwa_list(collection=\"photos\")：每天几张、在哪拍的，能按地名筛（没有图）"),
    Source("iphone_signals", "手机端设备信号与原生快照",
           "events：iphone / battery_state、audio_route、device_state、motion_activity、network_state、geofence_transition、calendar_events、reminders、photo_ocr、watch_bookmark",
           "手机状态变化或打开时上报",
           "SELECT max(occurred_at) FROM events WHERE source='iphone' AND kind IN ('battery_state','audio_route','device_state','motion_activity','network_state','geofence_transition','calendar_events','reminders','photo_ocr','watch_bookmark')",
           36 * H,
           her="统一生活态 /api/life/state 与 hakoniwa_nijika_context(sections='life')（作息锚点、外出收口、端侧OCR与手表书签）",
           how="手机端原生采集上报"),
    Source("machines", "电脑和服务器的状态", "machine_samples（Beszel）", "每分钟",
           "SELECT max(sampled_at) FROM machine_samples", 1 * H,
           her="hakoniwa_digest(kind=\"devices\") 的 machines：每台最新值和异常"),
    Source("github", "GitHub 动静", "events：github", "推代码、开合并请求时",
           "SELECT max(occurred_at) FROM events WHERE source='github'", None,
           her="hakoniwa_nijika_context 的 github_7d：近 7 天每个仓库提交、CI"),
    Source("obsidian", "Obsidian 笔记的改动", "events：mac / obsidian.changed、obsidian.deleted", "改了就有",
           "SELECT max(occurred_at) FROM events WHERE source='mac' AND kind LIKE 'obsidian.%'", None,
           not_for_her="只记了哪个文件改了、删了，没有正文；正文在他的 Obsidian 库里，箱庭没存"),
    Source("activity_detail", "电脑窗口主题与网页域名", "events：mac-collector / activity.detail", "每小时",
           "SELECT max(occurred_at) FROM events WHERE source='mac-collector' AND kind='activity.detail'", 3 * H,
           her="hakoniwa_nijika_context 的 rhythm.screen_today（复盘与上下文工作明细）",
           how="Mac 采集器每小时随 ActivityWatch 上报"),
    Source("git_commits", "本机代码提交摘要", "events：mac-collector / git.commits", "有提交时每小时上报",
           "SELECT max(occurred_at) FROM events WHERE source='mac-collector' AND kind='git.commits'", None,
           her="复盘时间块与上下文的本地开发产出",
           how="Mac 采集器带 --git 扫描本机仓库"),
    Source("overland", "连续 GPS 足迹（Overland）", "gps_points（source='overland'）", "移动时后台批量推",
           "SELECT max(recorded_at) FROM gps_points WHERE source='overland'", 36 * H,
           her="hakoniwa_nijika_context 的 rhythm.places；复盘足迹地图",
           how="iPhone 上 Overland 或移动轨迹采集推 /api/connectors/gps/overland"),
    Source("apple_pay", "刷卡与交通卡锚点（Apple Pay）", "transactions（source='connector:apple-pay'）、transit_taps", "刷卡即推",
           "SELECT GREATEST((SELECT max(created_at) FROM transactions WHERE source='connector:apple-pay'), (SELECT max(tapped_at) FROM transit_taps))", None,
           her="hakoniwa_digest(kind=\"finance\") 与复盘足迹/账本",
           how="iPhone 快捷指令「交易」自动化推 /api/connectors/apple-pay"),
    Source("moss_asr", "录音自动转写（手表直传与网盘，moss-asr）", "day_recordings（client_id 是 gdrive:、watch-、hk: 开头的）", "手表录完直传；网盘里的每小时随声纹任务补齐",
           "SELECT max(created_at) FROM day_recordings WHERE client_id LIKE 'gdrive:%' OR client_id LIKE 'watch-%' OR client_id LIKE 'hk:%'", 7 * 24 * H,
           her="hakoniwa_nijika_recall 的录音；复盘录音场次",
           how="手表或手机原音直传；hakoniwa-voice.timer 从云端录音目录拉取并经 moss-asr 转写"),
    Source("wechat", "微信历史聊天归档", "wechat_chats、wechat_sessions（封存）", "MacBook 每 6 小时增量同步",
           "SELECT max(last_at) FROM wechat_chats", None,
           her="hakoniwa_nijika_recall 的 wechat（按人/时间/关键词查封存原文，传 wechat_session_id 可读整段）",
           how="MacBook 的采集器每 6 小时离线解密并推 /api/wechat/import（要完全磁盘访问权限）"),
    Source("books", "电子书库（Z-Library / 微信读书）", "book_downloads", "搜书下载或推送微信读书时更新",
           "", None,
           her="hakoniwa_nijika_books",
           latest_fn=_books_latest,
           how="设置 → 电子书连接（登录 Z-Library / 微信读书）"),
    Source("reading", "读书（进度、阅读时长、划线、想法与书签）",
           "book_reading_state、book_reading_sessions、book_highlights、book_bookmarks、book_read_coverage",
           "在箱庭「阅读」里翻页、划线、折书签时更新",
           "", None,
           her='hakoniwa_nijika_books(op="reading" / "context" / "passage")；日页的 reading（那天读了哪几本、划了哪些句子）',
           latest_fn=_reading_latest,
           how="在箱庭「阅读」里打开书"),
    Source("reading_cognition", "阅读认知画像（跨语种词汇语义/读音、句法与概念边界）",
           "cognitive_lexicon_items、cognitive_grammar_items、cognitive_concepts、cognitive_observations",
           "阅读反馈、主动纠偏或概念讨论时更新",
           "", None,
           her='hakoniwa_nijika_books(op="cognition" / "context")',
           latest_fn=_reading_cognition_latest,
           how="在箱庭阅读里自然阅读或给解析反馈"),
    Source("atelier", "画桌与曲绘作品", "atelier_works、atelier_images、music_song_art、music_art_stories、music_art_story_scenes", "生成画作、曲绘或连续故事时更新",
           "SELECT max(updated_at) FROM atelier_works", None,
           her="hakoniwa_atelier；hakoniwa_nijika_music",
           how="在画桌或听歌页触发画图"),
    Source("sanctuary", "虹夏自留地作品", "sanctuary_creations", "新建或更新小工具时更新",
           "SELECT max(updated_at) FROM sanctuary_creations", None,
           her="hakoniwa_nijika_sanctuary"),
    Source("goals", "主线目标与进展", "goals、goal_logs、goal_steps", "记目标或更新进度时",
           "SELECT GREATEST((SELECT max(updated_at) FROM goals), (SELECT max(created_at) FROM goal_logs))", None,
           her="hakoniwa_list(collection=\"goals\")；hakoniwa_goal_steps"),
    Source("promises", "约定与承诺", "promises", "记下或结清约定时",
           "SELECT max(updated_at) FROM promises", None,      # 结清约定只改旧的那一条：要看修改时间，不能只看新建时间
           her="hakoniwa_list(collection=\"promises\")"),
    Source("wishes", "心愿与文化雷达", "wishes", "记心愿或巡检命中时",
           "SELECT max(updated_at) FROM wishes", None,
           her="hakoniwa_nijika_wish"),
    Source("people", "人脉档案与往来", "people、interactions", "记录人物或往来时",
           "SELECT max(created_at) FROM people", None,
           her="hakoniwa_person_dossier；hakoniwa_list(collection=\"people\")"),
    Source("escrow", "煤炉与经营在途单", "escrow_orders", "同步煤炉在途单时更新",
           "SELECT max(updated_at) FROM escrow_orders", None,
           her="hakoniwa_digest(kind=\"finance\")"),
    Source("deliverables", "工坊改动交付单", "dev_deliverables、t3_threads", "工坊派活与交付时更新",
           "SELECT max(updated_at) FROM dev_deliverables", None,
           her="hakoniwa_nijika_t3"),
    Source("workshop_artifacts", "工坊产物与版本", "workshop_artifacts、workshop_artifact_versions", "工坊交付新版本时更新",
           "SELECT max(updated_at) FROM workshop_artifacts", None,
           not_for_her="产物列表和原件仅本人可读，交付权限不含浏览与下载。"),
    Source("adhd_focus", "专注陪做与恢复断点", "adhd_sessions、energy_anchors", "开启专注、收尾或保存断点时",
           "SELECT max(started_at) FROM adhd_sessions", None,
           her="hakoniwa_nijika_context(sections=\"life\")"),
)

BY_KEY = {s.key: s for s in SOURCES}


def _as_dt(v: Any, tz: Any) -> datetime | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v
    return datetime.combine(v, datetime.min.time(), tz)   # date 列：按那天 0 点算


async def status(conn: asyncpg.Connection, now: datetime) -> list[dict[str, Any]]:
    """每个数据源一行：最近一条数据是什么时候、正常还是旧了、她怎么读。表不在、查不了的照实写「读不到」。"""
    out: list[dict[str, Any]] = []
    for s in SOURCES:
        try:
            raw = await s.latest_fn(conn) if s.latest_fn else await conn.fetchval(s.latest_sql)
            latest = _as_dt(raw, now.tzinfo)
            err = ""
        except asyncpg.PostgresError as exc:
            latest, err = None, f"读不到：{exc.__class__.__name__}"
        if err:
            state = "unknown"
        elif latest is None:
            state = "empty"
        elif s.stale_after is not None and now - latest > s.stale_after:
            state = "stale"
        else:
            state = "ok"
        out.append({"key": s.key, "label": s.label, "stored": s.stored, "cadence": s.cadence,
                    "latest_at": latest.isoformat() if latest else None, "state": state, "error": err,
                    "stale_after_hours": round(s.stale_after.total_seconds() / 3600, 1) if s.stale_after else None,
                    "her": s.her, "not_for_her": s.not_for_her, "how": s.how, "sampled_at": now.isoformat()})
    return out


async def api_sources(request: Request, who: Any) -> Response:
    """GET /api/sources → {sources: [...]}：设置里「她连着什么」那一页（计划阶段 3.1）。"""
    from . import clock, http_core
    async with http_core.state.pool.acquire() as c:
        rows = await status(c, clock.now())
    return http_core._json(200, {"sources": rows})


def routes() -> list[Route]:
    from . import http_core
    return [Route("/api/sources", http_core.api("read", owner_only=True)(api_sources), methods=["GET"])]
