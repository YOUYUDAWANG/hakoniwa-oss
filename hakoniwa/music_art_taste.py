"""曲绘正负向快标、畸形标注闭环与看实图进化的「私人美学 DNA」。

设计边界（最小充分工程）：
- 正负向快标存进 atelier_images.taste_tags（与既有 defect_tags 畸形标注并存，不破坏 iOS 兼容）；
- 私人美学 DNA 档案存进 settings['music.song_art.taste_dna']（JSON），严格区分模型看实图归纳与用户手动编辑；
- 生图时通过 build_taste_prompt 注入 ≤260 字软偏好与高频畸形防雷提醒，不微操四肢、不强迫换鞋袜。
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import re
from typing import Any

import asyncpg
from PIL import Image

from . import atelier, clock, music_art_catalog as mac
from .brain.llm import LLM, load_config
from .seal import Sealer

log = logging.getLogger("hakoniwa.music_art_taste")

TASTE_DNA_KEY = "music.song_art.taste_dna"
TASTE_PURPOSE = "music.song_art.taste_dna"
AUTO_EVOLVE_DELTA = 10

POSITIVE_TASTE_TAGS: tuple[str, ...] = (
    "画风绝",
    "穿搭可爱",
    "鞋袜戳",
    "脚好看",
    "关系性好",
    "情绪到位",
    "光影氛围佳",
)
NEGATIVE_TASTE_TAGS: tuple[str, ...] = (
    "头显大",
    "不够可爱",
    "画风油腻",
    "不像角色",
    "太腻太贴",
    "鞋袜违和",
)
# 盲选反馈先只记录，不参与偏好、避雷与画风权重。
OBSERVATIONS = ("瞬间抓得好", "纸感舒服", "贴歌", "人物太抢", "像摆拍", "画面太满")
ALL_TASTE_TAGS: tuple[str, ...] = (*POSITIVE_TASTE_TAGS, *NEGATIVE_TASTE_TAGS, *OBSERVATIONS)
_ALL_TASTE_TAG_SET = frozenset(ALL_TASTE_TAGS)

DEFAULT_TASTE_DNA_SUMMARY = (
    "光色与氛围：偏好通透干净的纸本手绘质感、冷暖局部光与生活抓拍呼吸感，雨夜/雪景也保持面部清澈不暗沉。\n"
    "穿搭与互动：偏好精致可爱的日系少女日常穿搭，双人画面以留有空气距离的鲜活日常照应为主。\n"
    "近期避雷：避免大头比例、油腻商业塑料高光、僵硬复杂动作。"
)

_GUARD_RULES: dict[str, str] = {
    "手/多指": "姿态保持自然稳妥的轻动作，避开复杂交错手指或双手同时精细悬空操作",
    "肢体错位": "采用稳妥落地的坐姿、靠栏或并肩轻步，避开跨跃、转步、骑车等高危动态",
    "道具穿模": "手持物与乐器贴合身体自然位置，不让远侧手跨身去够别处物品",
    "大头/比例": "严守精致小脸与约 6 头身轻盈少女比例，全身与坐姿不要放大头部",
    "头显大": "严守精致小脸与约 6 头身轻盈少女比例，不要画成大头短身",
    "脸/不像": "严格按参考立绘与原作设定保住发色、瞳色与标志小饰物，不画跑脸",
    "不像角色": "严格按原作设定保住发色、瞳色与角色固有气质，多人远景也保面部清秀",
    "不够可爱": "无论雨夜还是伤感氛围，都保持少女五官清澈柔软、发丝透亮与可爱穿搭细节",
    "画风油腻": "彻底去除商业塑料反光与油腻高光，保持干燥纸感与柔和哑光笔触",
    "太腻太贴": "双人互动留出自然空气距离，以日常小照应为主，不要连张贴贴",
    "鞋袜违和": "穿搭细节服从场景，避免生硬混搭",
}

_COLLAPSED_VISION_RE = re.compile(
    r"满幅[暖蜜]?橙|灰蓝|低饱和|三分之一|三分线|左侧留白|右侧留白|一侧留白|"
    r"荷叶领|泡泡袖|背带百褶裙|背带裙|白花边短袜|玛丽珍"
)
_DEFAULT_DNA_LINES: dict[str, str] = {
    ln.split("：", 1)[0]: ln for ln in DEFAULT_TASTE_DNA_SUMMARY.splitlines() if "：" in ln
}
_LEGACY_DNA_HEAD_ALIASES: dict[str, str] = {
    "色彩与光影偏好": "光色与氛围",
    "光影与色调": "光色与氛围",
    "构图与人物状态": "穿搭与互动",
    "穿搭与构图": "穿搭与互动",
    "避雷与质感": "近期避雷",
}


def sanitize_vision_summary(text: str) -> str:
    """拦截摘要把某几张样本的单一色调、固定站位或特定衣服单品错当成跨曲风死规矩（不动用户亲笔 user_note）。"""
    clean = str(text or "").strip()[:420]
    if not clean or not _COLLAPSED_VISION_RE.search(clean):
        return clean
    healed: list[str] = []
    seen_heads: set[str] = set()
    for raw_line in clean.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if _COLLAPSED_VISION_RE.search(line):
            raw_head = line.split("：", 1)[0].strip()
            canon_head = _LEGACY_DNA_HEAD_ALIASES.get(raw_head, raw_head)
            fallback = _DEFAULT_DNA_LINES.get(canon_head)
            if fallback and canon_head not in seen_heads:
                seen_heads.add(canon_head)
                healed.append(fallback)
            continue
        healed.append(line)
    return "\n".join(healed) if healed else DEFAULT_TASTE_DNA_SUMMARY


_VISION_SYSTEM = """你是帮助用户整理「私人曲绘美学 DNA」的视觉审美顾问。
你会亲眼看到用户近期打高分/标正向快标的曲绘实图，以及打低分/标负向或畸形标的踩雷实图。
请严格基于真实画面（笔触纸感、头身比例、五官通透度、整体穿搭与场景的协调度、互动呼吸感与常见失误），提炼一份极简洁、可读、可直接用于指导后续分镜的偏好档案。

硬要求：
1. 用中文输出，严格控制在 3 行以内、总计 120～210 字：
   光色与氛围：...
   穿搭与互动：...
   近期避雷：...
2. 只写跨曲风通用的审美质感规律，不臆造、不写空泛赞美词。
3. 严禁把样本里的单一冷暖色调（如灰蓝低饱和、排斥暖橘光）、固定景别和站位（如脸的大小、人物占比、左侧留白）、动作与道具举例或某件具体衣服单品（如荷叶领泡泡袖、背带裙、水手服）写成全局规则——色调冷暖、构图重心与具体服装款式必须随每首歌自由变化。
4. 直接输出这 3 行正文，不要标题、不要编号、不要 markdown 符号。"""


def normalize_taste_tags(raw: Any) -> list[str]:
    """清洗曲绘正负向快标：仅接受白名单标签并按固定顺序去重。"""
    if not isinstance(raw, (list, tuple, set)):
        return []
    picked = {str(x or "").strip() for x in raw if str(x or "").strip() in _ALL_TASTE_TAG_SET}
    return [tag for tag in ALL_TASTE_TAGS if tag in picked]


def default_taste_dna() -> dict[str, Any]:
    return {
        "enabled": True,
        "summary": DEFAULT_TASTE_DNA_SUMMARY,
        "user_note": "",
        "auto_evolve": True,
        "analyzed_at": "",
        "analyzed_count": 0,
        "sample_ids": [],
        "source": "seed",
    }


def _clean_dna_doc(raw: Any) -> dict[str, Any]:
    base = default_taste_dna()
    if not isinstance(raw, dict):
        return base
    out = dict(base)
    if isinstance(raw.get("enabled"), bool):
        out["enabled"] = raw["enabled"]
    if isinstance(raw.get("auto_evolve"), bool):
        out["auto_evolve"] = raw["auto_evolve"]
    if isinstance(raw.get("summary"), str):
        out["summary"] = raw["summary"].strip()[:420]
    if isinstance(raw.get("user_note"), str):
        out["user_note"] = raw["user_note"].strip()[:240]
    if isinstance(raw.get("analyzed_at"), str):
        out["analyzed_at"] = raw["analyzed_at"].strip()[:40]
    if isinstance(raw.get("analyzed_count"), int) and raw["analyzed_count"] >= 0:
        out["analyzed_count"] = raw["analyzed_count"]
    if isinstance(raw.get("sample_ids"), list):
        out["sample_ids"] = [int(x) for x in raw["sample_ids"] if isinstance(x, int) or str(x).isdigit()][:12]
    src = str(raw.get("source") or "").strip().lower()
    if src in ("seed", "vision", "manual"):
        out["source"] = src
    # 旧版默认摘要可能随开关设置一并保存。只消除系统模板里的重复强调。
    if out["source"] == "seed":
        out["summary"] = out["summary"].replace("日系少女日常穿搭与自然最优鞋袜", "日系少女日常穿搭").replace(
            "僵硬复杂动作及硬凑违和鞋袜", "僵硬复杂动作"
        )
    if out["summary"]:
        out["summary"] = sanitize_vision_summary(out["summary"])
    return out


async def load_taste_dna(conn: asyncpg.Connection) -> dict[str, Any]:
    raw = await conn.fetchval("SELECT value FROM settings WHERE key = $1", TASTE_DNA_KEY)
    if not raw:
        return default_taste_dna()
    try:
        return _clean_dna_doc(json.loads(str(raw)))
    except ValueError:
        return default_taste_dna()


async def save_taste_dna(conn: asyncpg.Connection, patch: dict[str, Any], *, who: str = "owner") -> dict[str, Any]:
    cur = await load_taste_dna(conn)
    if not isinstance(patch, dict):
        raise ValueError("参数无效")
    if "enabled" in patch:
        cur["enabled"] = bool(patch["enabled"])
    if "auto_evolve" in patch:
        cur["auto_evolve"] = bool(patch["auto_evolve"])
    if "summary" in patch:
        text = str(patch["summary"] or "").strip()[:420]
        changed = text != cur.get("summary", "")
        cur["summary"] = text
        if changed and text and "source" not in patch:
            cur["source"] = "manual"
    if "user_note" in patch:
        cur["user_note"] = str(patch["user_note"] or "").strip()[:240]
    if "source" in patch and str(patch["source"]) in ("seed", "vision", "manual"):
        cur["source"] = str(patch["source"])
    if "analyzed_at" in patch:
        cur["analyzed_at"] = str(patch["analyzed_at"] or "")[:40]
    if "analyzed_count" in patch and isinstance(patch["analyzed_count"], int):
        cur["analyzed_count"] = max(0, patch["analyzed_count"])
    if "sample_ids" in patch and isinstance(patch["sample_ids"], list):
        cur["sample_ids"] = [int(x) for x in raw_ids if isinstance(x, int) or str(x).isdigit()][:12] if (raw_ids := patch["sample_ids"]) else []
    clean = _clean_dna_doc(cur)
    actor = str(who or "owner").strip() or "owner"
    await conn.execute(
        """INSERT INTO settings (key, value, updated_at, updated_by) VALUES ($1, $2, now(), $3)
           ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now(), updated_by = EXCLUDED.updated_by""",
        TASTE_DNA_KEY,
        json.dumps(clean, ensure_ascii=False),
        actor,
    )
    return clean


async def recent_feedback_guard(conn: asyncpg.Connection, *, days: int = 30, min_hits: int = 2) -> str:
    """将最近 30 天内的畸形标注（defect_tags）与负向快标（taste_tags）汇聚为极短防雷提醒。"""
    try:
        rows = await conn.fetch(
            """SELECT tag, count(*) AS cnt
                 FROM (
                   SELECT unnest(i.defect_tags) AS tag
                     FROM atelier_images i
                     JOIN atelier_versions v ON v.id = i.version_id
                     JOIN atelier_works w ON w.id = v.work_id
                    WHERE w.author = 'song_art' AND i.role = 'result'
                      AND i.created_at > now() - ($1::int || ' days')::interval
                      AND cardinality(i.defect_tags) > 0
                   UNION ALL
                   SELECT unnest(i.taste_tags) AS tag
                     FROM atelier_images i
                     JOIN atelier_versions v ON v.id = i.version_id
                     JOIN atelier_works w ON w.id = v.work_id
                    WHERE w.author = 'song_art' AND i.role = 'result'
                      AND i.created_at > now() - ($1::int || ' days')::interval
                      AND cardinality(i.taste_tags) > 0
                 ) t
                WHERE tag = ANY($2::text[])
                GROUP BY tag
                HAVING count(*) >= $3
                ORDER BY cnt DESC, tag ASC
                LIMIT 3""",
            int(days),
            list(_GUARD_RULES.keys()),
            int(min_hits),
        )
    except Exception:  # noqa: BLE001 — 旧测试库未迁完列时不阻断出图
        return ""
    notes: list[str] = []
    seen_rules: set[str] = set()
    for r in rows:
        rule = _GUARD_RULES.get(str(r["tag"] or ""))
        if rule and rule not in seen_rules:
            seen_rules.add(rule)
            notes.append(rule)
    return "近期标记高频雷区（温和避开即可，不要过度微操）：" + "；".join(notes) + "。" if notes else ""


async def build_taste_prompt(conn: asyncpg.Connection, *, dna: dict[str, Any] | None = None) -> str:
    """合成注入分镜的个人审美偏好块（≤320字；关闭时不注入）。"""
    if dna is None:
        dna = await load_taste_dna(conn)
    if not dna.get("enabled"):
        return ""
    parts: list[str] = []
    summary = str(dna.get("summary") or "").strip()
    user_note = str(dna.get("user_note") or "").strip()
    if dna.get("source") == "vision":
        # 旧机器摘要曾把远景本身当成画坏。仅过滤这类构图判断，保留同一行的作画问题与手写意见。
        summary = "\n".join("；".join(
            part for part in line.split("；") if not re.search(r"人物被大场景吞没|脸部过小|人物占比过[大小]", part)
        ) for line in summary.splitlines()).strip()
    if summary:
        parts.append(summary[:220])
    if user_note:
        parts.append("用户亲笔补充（最高优先）：" + user_note[:140])
    guard = await recent_feedback_guard(conn)
    if guard:
        parts.append(guard)
    if not parts:
        return ""
    return (
        "过往画面的质感参考（本曲的情绪、构图和动作由词曲决定）：\n"
        + "\n".join(parts)
    )


async def rated_sample_count(conn: asyncpg.Connection) -> int:
    try:
        val = await conn.fetchval(
            """SELECT count(*)
                 FROM atelier_images i
                 JOIN atelier_versions v ON v.id = i.version_id
                 JOIN atelier_works w ON w.id = v.work_id
                WHERE w.author = 'song_art' AND i.role = 'result'
                  AND (i.rating > 0 OR cardinality(i.taste_tags) > 0 OR cardinality(i.defect_tags) > 0)"""
        )
        return int(val or 0)
    except Exception:  # noqa: BLE001
        return 0


def _shrink_thumb_jpeg(raw: bytes) -> bytes:
    with Image.open(io.BytesIO(raw)) as im:
        work = im.convert("RGB")
    work.thumbnail((512, 512))
    out = io.BytesIO()
    work.save(out, format="JPEG", quality=80)
    return out.getvalue()


async def analyze_taste_dna_from_images(st: Any, *, max_pos: int = 6, max_neg: int = 4) -> dict[str, Any]:
    """真正调用视觉模型看用户近期高分/低分/快标实图，提炼并更新私人美学 DNA（不覆盖 user_note）。"""
    async with st.pool.acquire() as conn:
        cfg = await load_config(conn, st.sealer)
        if not cfg.ready:
            raise ValueError("请先配置可用的模型网关")
        pos_rows = await conn.fetch(
            """SELECT i.id, i.rating, i.taste_tags, i.defect_tags
                 FROM atelier_images i
                 JOIN atelier_versions v ON v.id = i.version_id
                 JOIN atelier_works w ON w.id = v.work_id
                WHERE w.author = 'song_art' AND i.role = 'result' AND i.archived_at IS NULL
                  AND (i.rating >= 4 OR i.taste_tags && $1::text[])
                ORDER BY (CASE WHEN i.rating = 5 THEN 2 WHEN i.rating = 4 THEN 1 ELSE 0 END) DESC,
                         cardinality(i.taste_tags) DESC, i.created_at DESC
                LIMIT $2""",
            list(POSITIVE_TASTE_TAGS),
            int(max_pos),
        )
        neg_rows = await conn.fetch(
            """SELECT i.id, i.rating, i.taste_tags, i.defect_tags
                 FROM atelier_images i
                 JOIN atelier_versions v ON v.id = i.version_id
                 JOIN atelier_works w ON w.id = v.work_id
                WHERE w.author = 'song_art' AND i.role = 'result'
                  AND (i.rating IN (1, 2) OR cardinality(i.defect_tags) > 0 OR i.taste_tags && $1::text[])
                ORDER BY i.created_at DESC
                LIMIT $2""",
            list(NEGATIVE_TASTE_TAGS),
            int(max_neg),
        )
        total_rated = await rated_sample_count(conn)

    content: list[dict[str, Any]] = [
        {"type": "text", "text": "以下是用户近期真实曲绘的高分图与踩雷图，请直接看图提炼 3 行私人美学 DNA："},
    ]
    sample_ids: list[int] = []
    seen_ids: set[int] = set()

    async def _append_group(rows: list[Any], label: str) -> None:
        for r in rows:
            iid = int(r["id"])
            if iid in seen_ids:
                continue
            async with st.pool.acquire() as conn:
                got = await atelier.image_bytes(conn, iid, thumb=True, state=st)
            if not got:
                continue
            try:
                jpg = await asyncio.to_thread(_shrink_thumb_jpeg, got[0])
            except Exception:  # noqa: BLE001
                continue
            seen_ids.add(iid)
            sample_ids.append(iid)
            tags = [*(r["taste_tags"] or []), *(r["defect_tags"] or [])]
            meta = f"【{label} #{iid}｜{int(r['rating'] or 0)}分" + (f"｜标：{'、'.join(tags)}" if tags else "") + "】"
            b64 = base64.b64encode(jpg).decode()
            img_block = (
                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}}
                if cfg.kind == "anthropic"
                else {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64}}
            )
            content.append({"type": "text", "text": meta})
            content.append(img_block)

    await _append_group(pos_rows, "高分喜欢")
    await _append_group(neg_rows, "低分/踩雷")
    if not sample_ids:
        raise ValueError("还没有带评分或快标的曲绘实图，先给几张图打分或点快标再来进化吧")

    model = cfg.song_art_model()
    llm = LLM(cfg, transport=getattr(st, "llm_transport", None), timeout=60, purpose=TASTE_PURPOSE, interactive=True)
    try:
        reply = await llm.chat(model, _VISION_SYSTEM, [{"role": "user", "content": content}], [], max_tokens=512)
    finally:
        await llm.aclose()
    text = sanitize_vision_summary((reply.text or "").strip()[:420])
    if not text:
        raise ValueError("视觉模型没有返回有效摘要，请稍后再试")

    async with st.pool.acquire() as conn:
        saved = await save_taste_dna(
            conn,
            {
                "summary": text,
                "source": "vision",
                "analyzed_at": clock.now().isoformat(),
                "analyzed_count": total_rated,
                "sample_ids": sample_ids,
            },
        )
    return {"ok": True, "dna": saved, "seen_images": len(sample_ids)}


_EVOLVE_RUNNING = False
_EVOLVE_TASKS: set[asyncio.Task[Any]] = set()


async def maybe_auto_evolve(st: Any) -> None:
    """当新评分/新快标累计达到阈值时，后台静默触发一次看实图进化（失败静默不打扰用户）。"""
    global _EVOLVE_RUNNING
    if _EVOLVE_RUNNING or st is None or getattr(st, "pool", None) is None:
        return
    try:
        async with st.pool.acquire() as conn:
            dna = await load_taste_dna(conn)
            if not dna.get("enabled") or not dna.get("auto_evolve"):
                return
            total = await rated_sample_count(conn)
            prev = int(dna.get("analyzed_count") or 0)
            if total < 4 or total - prev < AUTO_EVOLVE_DELTA:
                return
        _EVOLVE_RUNNING = True
        try:
            await analyze_taste_dna_from_images(st)
        finally:
            _EVOLVE_RUNNING = False
    except Exception:  # noqa: BLE001
        _EVOLVE_RUNNING = False
        log.info("song_art: 后台美学 DNA 进化跳过", exc_info=True)


def schedule_auto_evolve(st: Any) -> None:
    """在当前事件循环中非阻塞排队一次美学 DNA 进化检查，测试收尾不会泄漏未回收任务。"""
    if _EVOLVE_RUNNING or st is None or getattr(st, "pool", None) is None:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(maybe_auto_evolve(st))
    _EVOLVE_TASKS.add(task)
    task.add_done_callback(_EVOLVE_TASKS.discard)


async def all_style_stats(conn: asyncpg.Connection, sealer: Sealer) -> dict[str, Any]:
    """只读统计全量历史曲绘的画风分布（收藏/好评分/低评分/归档），用于复盘风格保留与瘦身效果。"""
    rows = await conn.fetch(
        """SELECT i.id AS image_id, i.starred_at, i.archived_at, i.rating,
                  COALESCE(i.defect_tags, ARRAY[]::text[]) AS defect_tags,
                  v.params, v.segments,
                  m.variant, m.board
             FROM atelier_images i
             JOIN atelier_versions v ON v.id = i.version_id
             JOIN atelier_works w ON w.id = v.work_id
             LEFT JOIN LATERAL (
                  SELECT variant, board
                    FROM music_song_art
                   WHERE atelier_work_id = w.id OR atelier_image_id = i.id
                   ORDER BY (COALESCE(source, '') <> 'album') DESC, (atelier_image_id = i.id) DESC, created_at ASC
                   LIMIT 1
             ) m ON true
            WHERE (w.author = 'song_art' OR m.variant IS NOT NULL)
              AND w.archived_at IS NULL
              AND i.role = 'result'"""
    )

    hidden_recent = (mac._PREV_11_DEFAULT_POOL_SET | mac._PREV_19_DEFAULT_POOL_SET) - set(mac.STYLE_CATALOG)  # noqa: SLF001
    stats: dict[str, dict[str, Any]] = {}

    def _bucket(key: str) -> dict[str, Any]:
        entry = stats.get(key)
        if entry is None:
            entry = {
                "total_active": 0, "total_archived": 0,
                "starred_active": 0, "starred_archived": 0,
                "r5": 0, "r4": 0, "r3": 0, "r2": 0, "r1": 0,
                "defects": 0, "first_star": "", "last_star": "",
            }
            stats[key] = entry
        return entry

    totals = {
        "active": 0, "archived": 0,
        "starred_active": 0, "starred_archived": 0,
        "r5": 0, "r4": 0, "r3": 0, "r2": 0, "r1": 0,
        "defects": 0, "first_star": "", "last_star": "",
    }

    for r in rows:
        variant = str(r["variant"] or "")
        board_raw = str(r["board"] or "")
        sk = mac.extract_version_style_key(r["params"])
        if not sk:
            sk = mac.style_key_from_variant_or_board(variant, board_raw, sealer)
        if not sk and r["segments"]:
            try:
                segs = json.loads(sealer.open(r["segments"]))
                if isinstance(segs, dict):
                    sk = mac.infer_style_key_from_text(str(segs.get("style") or ""))
            except Exception:  # noqa: BLE001
                sk = ""
        if not sk:
            sk = "unknown"

        st = _bucket(sk)
        is_arch = r["archived_at"] is not None
        is_star = r["starred_at"] is not None
        rating = int(r["rating"] or 0)
        has_def = bool(r["defect_tags"])

        if is_arch:
            st["total_archived"] += 1
            totals["archived"] += 1
            if is_star:
                st["starred_archived"] += 1
                totals["starred_archived"] += 1
        else:
            st["total_active"] += 1
            totals["active"] += 1
            if is_star:
                st["starred_active"] += 1
                totals["starred_active"] += 1
                sd = r["starred_at"].strftime("%Y-%m-%d")
                for tgt in (st, totals):
                    if not tgt["first_star"] or sd < tgt["first_star"]:
                        tgt["first_star"] = sd
                    if not tgt["last_star"] or sd > tgt["last_star"]:
                        tgt["last_star"] = sd

        if 1 <= rating <= 5:
            rk = f"r{rating}"
            st[rk] += 1
            totals[rk] += 1
        if has_def:
            st["defects"] += 1
            totals["defects"] += 1

    out_rows: list[dict[str, Any]] = []
    all_keys = set(stats.keys()) | set(mac.STYLE_CATALOG.keys()) | hidden_recent
    for k in all_keys:
        st = _bucket(k)
        if k in mac.STYLE_CATALOG:
            pool = "active"
            label = mac.STYLE_CATALOG[k][0]
        elif k in hidden_recent:
            pool = "hidden"
            label = mac.LEGACY_STYLE_CATALOG.get(k, (k,))[0]
        elif k in mac.LEGACY_STYLE_CATALOG:
            pool = "older_legacy"
            label = mac.LEGACY_STYLE_CATALOG[k][0]
        else:
            pool = "other"
            label = "未知/早期未归类" if k == "unknown" else k
        rated = st["r5"] + st["r4"] + st["r3"] + st["r2"] + st["r1"]
        high_45 = st["r5"] + st["r4"]
        low_12 = st["r1"] + st["r2"]
        avg_rating = round((5 * st["r5"] + 4 * st["r4"] + 3 * st["r3"] + 2 * st["r2"] + 1 * st["r1"]) / rated, 2) if rated else None
        star_rate = round(100.0 * st["starred_active"] / st["total_active"], 1) if st["total_active"] else 0.0
        out_rows.append({
            "key": k,
            "label": label,
            "pool": pool,
            **st,
            "high_45": high_45,
            "low_12": low_12,
            "rated": rated,
            "avg_rating": avg_rating,
            "star_rate": star_rate,
        })

    out_rows.sort(key=lambda x: (-x["starred_active"], -x["high_45"], -x["total_active"], x["key"]))
    return {"totals": totals, "rows": out_rows}
