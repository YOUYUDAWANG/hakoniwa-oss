"""空间共处意识（Ambient Co-Presence）：记录并拼入用户此刻的空间姿态、卡带氛围、音乐歌词行与注视焦点。

职责：
1. `GET / POST /api/space/presence`：维护 `space_presence` 单行状态（当前空间姿态，含听歌 / 看图 / 放映厅 / 画桌 / 复盘等顶栏页、
   观测透镜、双轨财务切换态、视觉卡带、正在听的曲目与歌词行、正在注视的卡片/图表）；
2. 状态会过期：页面超过 30 分钟没有新的上报，就不再说「正在看」和「眼前这张卡」；
   「正在听」只认播放器的心跳（`music_talk.now_playing`，30 秒内报告过且在放），不看这里存过的歌名，也不拿播放记录补；
3. `build_chat_presence_block`：生成简短、克制的现场快照，在对话入口注入 `Brain` 系统上下文与 WSL 虹夏桥接 `context`，
   **绝不污染 `butler_runs.input` 设计约定**，100% 保护 `daytalk.py` 每日原话日记提取。
"""

from __future__ import annotations

import json
from typing import Any, Callable

import asyncpg
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import music_runtime_adapter
from .auth import Principal
from .seal import Sealer

# 页面多久没有新的上报，就算用户已经不在看了（「正在看」「眼前这张卡」不再返回）
ACTIVE_MINUTES = 30

# 名字和网页上看到的一致（2026-11-12）：原来没有 "music"，用户在听歌页时被记成在台面；
# 标签用的是内部叫法（活态书桌、全景观测台），虹夏照着念出来，用户在界面上找不到这些名字。
# 2026-11-13 顶部导航拆开（需求：「全景视界里面功能太多了」）：原来全景视界里的五块各是一个入口，
# 新的页面直接报这五个名字；"observatory" 加透镜的旧报法留着，给还没刷新的页面用。
# 2026-11-16：顶栏新页（看图 / 放映厅）以前没登记，报上来会掉成 desk，虹夏以为他还在台面（整体性 ref）。
VALID_POSTURES = ("desk", "economy", "mercari", "ledger", "rhythm", "projects", "fleet",
                  "observatory", "music", "workshop", "atelier", "gallery", "cinema",
                  "sanctuary", "cellar", "talk", "calendar", "mail", "review", "growth", "books")
# 2026-11-17 顶栏改名（只去修饰语，见 space-shell.js 的 POSTURES）：这里照顶栏的名字，一页一个叫法。
POSTURE_LABELS: dict[str, str] = {
    "desk": "台面",
    "economy": "经济",
    "mercari": "经济",  # 旧名，页面已收进经济模块
    "ledger": "经济",
    "rhythm": "身心节律",
    "projects": "项目",
    "fleet": "机器",
    "observatory": "全景视界",
    "music": "听歌",
    "talk": "对话",
    "workshop": "工坊",
    "atelier": "画桌",  # 顶栏叫「画桌」，别再念成工坊
    "gallery": "看图",
    "cinema": "放映厅",
    "growth": "成长",
    "sanctuary": "自留地",
    "cellar": "底册",
    "calendar": "日历",
    "mail": "邮箱",
    "review": "复盘",
    "books": "阅读",
}
CARTRIDGE_LABELS: dict[str, str] = {"sunlit": "晴窗琉璃", "midnight": "雨夜暗房", "zine": "画报折页"}
LENS_LABELS: dict[str, str] = {"finance": "收支", "rhythm": "身心节律", "projects": "主线与算力"}


def _json_dict(val: Any) -> dict[str, Any]:
    if isinstance(val, dict):
        return dict(val)
    if isinstance(val, str) and val.strip():
        try:
            parsed = json.loads(val)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


async def _ensure_presence_row(conn: asyncpg.Connection) -> None:
    from . import viewer
    if not viewer.writes_allowed():   # 只读旁观打开页面时不顺手改状态（viewer.py）
        return
    await conn.execute("INSERT INTO space_presence (id) VALUES (1) ON CONFLICT (id) DO NOTHING")


async def _song_playing_now(conn: asyncpg.Connection, stored: dict[str, Any], lyric_fresh: bool) -> dict[str, Any]:
    """现在在放的歌。「在不在放」全站只有一个口径：播放器的心跳（music_talk.now_playing）。

    2026-11-15 以前这里另有一套：页面上报过的歌名一直留着（关掉播放器、过了一夜也还在），没有歌名时再拿
    20 分钟内的播放记录补——那条查询用的两个列名表里没有，从来没查成过。结果虹夏的上下文里一边写「正在听：《…》」，
    另一边按心跳判断是没在放。歌词行是页面报的：同一首歌、且刚报上来（和心跳同一个时限）才带上。"""
    now = await music_runtime_adapter.now_playing(conn)
    if not now or not now.get("playing"):   # 播放器没在报告，或者停着：都不算正在听
        return {"id": "", "title": "", "artist": "", "lyric_line": ""}
    same = bool(stored.get("title")) and (
        (stored.get("id") and str(stored.get("id")) == now["id"]) or str(stored.get("title")) == now["title"])
    return {
        "id": now["id"],
        "title": now["title"],
        "artist": now["artist"],
        "lyric_line": str(stored.get("lyric_line") or "") if (same and lyric_fresh) else "",
    }


async def get_presence(conn: asyncpg.Connection) -> dict[str, Any]:
    """用户此刻在哪个页面、盯着哪张卡、在听什么。带采样时间（updated_at）和是否过期（stale）。

    过期（页面超过 ACTIVE_MINUTES 分钟没有新的上报）以后，posture 仍是最后一次报的页面，但 focus_card 清空、stale 为真：
    调用方不要再把它说成「正在看」。song 不看这张表里存的，只看播放器心跳，见 _song_playing_now。"""
    try:
        r = await conn.fetchrow(
            """SELECT *, updated_at >= now() - make_interval(mins => $1) AS fresh,
                      updated_at >= now() - make_interval(secs => $2) AS just_now
               FROM space_presence WHERE id = 1""",
            ACTIVE_MINUTES, music_runtime_adapter.FRESH_SECONDS,
        )
    except asyncpg.UndefinedTableError:
        return {
            "ok": True,
            "posture": "desk",
            "lens": "overview",
            "finance_track": "personal",
            "cartridge": "sunlit",
            "song": {},
            "focus_card": {},
            "updated_at": None,
            "stale": True,
        }
    if r is None:   # 只读旁观时不会顺手建这一行：没有上报过，就是不知道
        return {"ok": True, "posture": "desk", "posture_label": POSTURE_LABELS["desk"], "lens": "overview", "finance_track": "personal",
                "cartridge": "sunlit", "song": await _song_playing_now(conn, {}, False),
                "focus_card": {"kind": "", "id": "", "title": ""}, "updated_at": None, "stale": True, "active_within_minutes": ACTIVE_MINUTES}
    fresh = bool(r["fresh"])
    song = await _song_playing_now(conn, _json_dict(r["song"]), bool(r["just_now"]))
    focus = _json_dict(r["focus_card"]) if fresh else {}
    return {
        "ok": True,
        "posture": r["posture"] or "desk",
        "posture_label": POSTURE_LABELS.get(r["posture"] or "desk", "台面"),
        "lens": r["lens"] or "overview",
        "finance_track": r["finance_track"] or "personal",
        "cartridge": r["cartridge"] or "sunlit",
        "song": song,
        "focus_card": {
            "kind": str(focus.get("kind") or ""),
            "id": str(focus.get("id") or ""),
            "title": str(focus.get("title") or ""),
        }
        if focus
        else {"kind": "", "id": "", "title": ""},
        "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
        "stale": not fresh,
        "active_within_minutes": ACTIVE_MINUTES,
    }


async def update_presence(conn: asyncpg.Connection, patch: dict[str, Any]) -> dict[str, Any]:
    await _ensure_presence_row(conn)
    async with conn.transaction():
        cur = await conn.fetchrow(
            "SELECT *, updated_at >= now() - make_interval(mins => $1) AS fresh FROM space_presence WHERE id = 1 FOR UPDATE",
            ACTIVE_MINUTES)
        posture = str(patch.get("posture") or cur["posture"] or "desk").strip().lower()
        if posture not in VALID_POSTURES:
            posture = "desk"
        lens = str(patch.get("lens") if patch.get("lens") is not None else (cur["lens"] or "overview")).strip()[:40]
        f_track = str(
            patch.get("finance_track") if patch.get("finance_track") is not None else (cur["finance_track"] or "personal")
        ).strip()[:24]
        if f_track not in ("personal", "company", "mercari"):
            f_track = "personal"
        cartridge = str(
            patch.get("cartridge") if patch.get("cartridge") is not None else (cur["cartridge"] or "sunlit")
        ).strip()[:40]

        song = _json_dict(cur["song"])
        if isinstance(patch.get("song"), dict):
            s_in = patch["song"]
            song = {
                "id": str(s_in.get("id") or "")[:80],
                "title": str(s_in.get("title") or "")[:120],
                "artist": str(s_in.get("artist") or "")[:120],
                "lyric_line": str(s_in.get("lyric_line") or "")[:200],
            }

        # 上一次上报已经过期、或已经切到别的页面且本轮没再报焦点卡时，不把旧页面的卡带过来
        prev_posture = str(cur["posture"] or "desk").strip().lower()
        posture_switched = posture != prev_posture
        focus_card = _json_dict(cur["focus_card"]) if (cur["fresh"] and not posture_switched) else {}
        # space_presence.focus_card 是未封存列且对 read 钥匙可读：邮件主题与录音封存标题不得落入明文 title
        def _sanitize_focus_title(posture_key: str, raw_title: str) -> str:
            t = str(raw_title or "").strip()[:140]
            if not t:
                return ""
            if posture_key == "mail":
                return "邮箱 · 写信" if "写信" in t else "邮箱 · 读信"
            if posture_key == "review":
                allowed_review = {"复盘 · 一日总览", "复盘 · 足迹轨迹", "复盘 · 身心节律", "复盘 · 录音复盘", "身心节律"}
                return t if t in allowed_review else "复盘 · 录音复盘"
            return t

        if "focus_card" in patch:
            fc_in = patch.get("focus_card")
            if isinstance(fc_in, dict) and (fc_in.get("title") or fc_in.get("id")):
                kind_str = str(fc_in.get("kind") or posture)[:40]
                safe_title = _sanitize_focus_title(
                    "mail" if kind_str == "mail" else posture,
                    str(fc_in.get("title") or ""),
                )
                focus_card = {
                    "kind": kind_str,
                    "id": str(fc_in.get("id") or "")[:80],
                    "title": safe_title,
                }
            else:
                focus_card = {}
        elif "creationSlug" in patch:
            cslug = str(patch.get("creationSlug") or "").strip()[:80]
            ftitle = str(patch.get("focus") or "").strip()[:140]
            focus_card = (
                {"kind": "sanctuary", "id": cslug, "title": ftitle or cslug}
                if cslug
                else {}
            )
        elif "focus" in patch:
            raw_focus = str(patch.get("focus") or "").strip()
            bare_labels = set(POSTURE_LABELS.values()) | {"听歌", "读信"}
            is_sticky_echo = raw_focus.startswith(("她", "同看 · 她", "同处 ·", "同听 ·"))
            if raw_focus and raw_focus not in bare_labels and not is_sticky_echo:
                obj_id = "" if posture == "mail" else str(patch.get("object_id") or patch.get("songId") or "").strip()[:80]
                focus_card = {
                    "kind": posture[:40],
                    "id": obj_id,
                    "title": _sanitize_focus_title(posture, raw_focus),
                }
            elif not is_sticky_echo:
                focus_card = {}

        await conn.execute(
            """UPDATE space_presence
               SET posture = $1,
                   lens = $2,
                   finance_track = $3,
                   cartridge = $4,
                   song = $5::jsonb,
                   focus_card = $6::jsonb,
                   updated_at = now()
               WHERE id = 1""",
            posture,
            lens,
            f_track,
            cartridge,
            song,
            focus_card,
        )
    return await get_presence(conn)


async def build_chat_presence_block(conn: asyncpg.Connection, sealer: Sealer | None = None) -> tuple[str, dict[str, Any]]:
    """生成注入对话上下文的一行现场快照。两部分各有各的时效：

    - 「正在看」「眼前这张卡」：页面最近 ACTIVE_MINUTES 分钟内上报过才说；
    - 「正在听」：播放器此刻在放才说（心跳，和 music_talk 同一个口径）。
    两样都没有就返回空串；快照照样返回，里面 stale 为真、没有卡片和歌（调用方把它当资料带给虹夏，她看得到已经过期）。
    2026-11-15 以前写着「仅 30 分钟内活跃才返回」，条件却是
    「不新鲜 且 没存过歌名 且 没存过卡片标题」才不返回——只要存过一次歌名，就一直说他正在看、正在听。"""
    del sealer
    try:
        has_tbl = bool(await conn.fetchval("SELECT to_regclass('public.space_presence') IS NOT NULL"))
        if not has_tbl:
            return "", {}
        snap = await get_presence(conn)
        fresh = not snap["stale"]
        if not fresh and not snap["song"].get("title"):
            return "", snap

        # 这一行会进虹夏的对话上下文，她常常照着说给用户听：只用界面上看得到的名字，不带内部代号和编号
        # 布景不提：2026-11-12 起界面只留一套主题，说了也是多余
        bits: list[str] = []
        if fresh:
            bits.append(f"用户正在看「{snap.get('posture_label') or '台面'}」")
            if snap["posture"] in ("economy", "mercari", "ledger"):
                track = str(snap.get("finance_track") or "personal")
                track_label = {"personal": "个人生活", "company": "公司财务", "mercari": "煤炉经营"}.get(track, "个人生活")
                bits.append(f"看的是「经济 · {track_label}」")
            elif snap["posture"] == "observatory":
                lens_key = str(snap.get("lens") or "")
                if lens_key == "finance":
                    track = str(snap.get("finance_track") or "personal")
                    track_label = {"personal": "个人生活", "company": "公司财务", "mercari": "煤炉经营"}.get(track, "个人生活")
                    bits.append(f"看的是「经济 · {track_label}」")
                elif lens_key in LENS_LABELS:
                    bits.append(f"看的是「{LENS_LABELS[lens_key]}」")
            fc = snap["focus_card"]
            if fc.get("title"):
                bits.append(f"眼前这张卡：「{fc['title']}」")
        sg = snap["song"]
        if sg.get("title"):
            artist_part = f" - {sg['artist']}" if sg.get("artist") else ""
            lyric_part = f"（正唱到：「{sg['lyric_line']}」）" if sg.get("lyric_line") else ""
            bits.append(f"{'' if bits else '用户'}正在听：《{sg['title']}》{artist_part}{lyric_part}")

        line = "；".join(bits) + "。"
        return line, snap
    except Exception:  # noqa: BLE001
        return "", {}


def build_routes(
    *,
    api_wrap: Callable[..., Any],
    state: Any,
    body_fn: Callable[[Request], Any],
    json_fn: Callable[[int, Any], Response],
) -> list[Route]:
    @api_wrap("read")
    async def api_space_presence_get(request: Request, who: Principal) -> Response:
        del request
        async with state.pool.acquire() as conn:
            out = await get_presence(conn)
        fc = out.get("focus_card")
        if isinstance(fc, dict) and fc.get("kind") == "mail" and not who.can("mail"):
            out = {**out, "focus_card": {**fc, "id": ""}}
        return json_fn(200, out)

    @api_wrap("write", audit_writes=False)   # 页面每次切换都报一次在哪，不改用户数据，不记审计
    async def api_space_presence_post(request: Request, who: Principal) -> Response:
        del who
        b = await body_fn(request)
        async with state.pool.acquire() as conn:
            out = await update_presence(conn, b if isinstance(b, dict) else {})
        return json_fn(200, out)

    return [
        Route("/api/space/presence", api_space_presence_get, methods=["GET"]),
        Route("/api/space/presence", api_space_presence_post, methods=["POST"]),
    ]
