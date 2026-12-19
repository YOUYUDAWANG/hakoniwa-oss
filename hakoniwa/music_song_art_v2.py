"""曲绘 2.0 扩展模块（2026-11-27，年轮 ref）：
1. 成图彻底删除（原子清理画桌图片/空版本/空作品、回退或清理曲绘行、回收孤立本地 blob）；
2. 第二期「角色底牌」明牌化（单曲锁定 / 记住歌手角色 / 候选官方图聚合与实时搜索 / 本地上传与粘贴图入库）；
3. 第三期「曲绘画册」瀑布流多维检索与「专辑统一画风连载」（绑定专辑默认画风 + 一键补画未画曲目）；
4. 第四期「虹夏共赏记忆」（为伴听与聊天提供轻量曲绘审美与当前画面上下文，不侵占音乐主界面）。
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
from typing import Any
from urllib.parse import urlparse

import asyncpg
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import atelier, blobstore, domain_registry, gallery_runtime_adapter, music_art_forms, music_art_presets as art_presets, music_art_story, music_art_taste as art_taste, music_cast_catalog as mcc, music_lore, music_song_art as msa, music_song_art_view as msa_view, space_wallpaper
from .auth import Principal
from .seal import Sealer

log = logging.getLogger(__name__)

MAX_DECK_UPLOAD_BYTES = 12 * 1024 * 1024
MAX_DECK_LOOKS = 6  # 一个角色最多锁几套形象
ALBUM_FILL_MAX_PER_RUN = 8
_ALLOWED_DATA_MIMES = frozenset({"data:image/png", "data:image/jpeg", "data:image/jpg", "data:image/webp"})
_ATELIER_IMG_PATH_RE = re.compile(r"^/api/atelier/images/(\d{1,12})/image(?:\?.*)?$")


def _clip(val: Any, limit: int) -> str:
    return " ".join(str(val or "").split())[:limit]


# ---------- 1. 彻底删除曲绘成图 ----------

async def delete_song_art_image(
    st: Any,
    conn: asyncpg.Connection,
    image_id: int,
    *,
    song_id: str = "",
) -> dict[str, Any]:
    """永久删除一张曲绘成图；若该图是从本人/虹夏画桌作品或另一首歌跨绑过来的，仅解绑曲绘引用，不删画桌原图。"""
    iid = int(image_id)
    target_sid = str(song_id or "").strip()
    row = await conn.fetchrow(
        """SELECT i.id, i.version_id, i.blob_key, i.thumb_blob_key, i.gallery_media_id, v.work_id, w.author
             FROM atelier_images i
             JOIN atelier_versions v ON v.id = i.version_id
             JOIN atelier_works w ON w.id = v.work_id
            WHERE i.id = $1 AND i.role = 'result'""",
        iid,
    )
    if row is None:
        raise ValueError("找不到这张曲绘")

    vid = int(row["version_id"])
    wid = int(row["work_id"])
    bkey = str(row["blob_key"] or "")
    tkey = str(row["thumb_blob_key"] or "")
    gmid = int(row["gallery_media_id"] or 0)
    work_songs = await conn.fetch("SELECT song_id, variant FROM music_song_art WHERE atelier_work_id = $1", wid)
    bound_rows = await conn.fetch(
        "SELECT song_id, variant FROM music_song_art WHERE atelier_work_id IS NULL AND atelier_image_id = $1",
        iid,
    )
    native_sids = {str(r["song_id"]) for r in work_songs}
    cross_rows = [r for r in bound_rows if str(r["variant"]).startswith(msa.BOUND_PREFIX)]
    if row["author"] != msa.SONG_ART and not cross_rows:
        raise ValueError("找不到这张曲绘")

    target_in_native = bool(target_sid) and target_sid in native_sids
    target_cross_rows = [r for r in cross_rows if str(r["song_id"]) == target_sid] if target_sid else []
    if target_sid and not target_in_native and not target_cross_rows:
        # 过期页面传来的歌曲已不归属这张曲绘：绝不回退解绑其他歌曲或物理删除原图
        return {"ok": True, "image_id": iid, "song_id": target_sid, "deleted": False, "already_gone": True}

    is_cross_only = row["author"] != msa.SONG_ART or (bool(target_sid) and not target_in_native and bool(target_cross_rows))
    if is_cross_only:
        to_unbind = target_cross_rows if target_sid else cross_rows
        async with conn.transaction():
            for r in to_unbind:
                await conn.execute(
                    "DELETE FROM music_song_art WHERE song_id = $1 AND variant = $2",
                    r["song_id"], r["variant"],
                )
                await conn.execute(
                    """UPDATE music_song_art_song_prefs
                          SET cover_image_id = CASE WHEN cover_image_id = $2 THEN NULL ELSE cover_image_id END,
                              portrait_cover_image_id = CASE WHEN portrait_cover_image_id = $2 THEN NULL ELSE portrait_cover_image_id END,
                              updated_at = now()
                        WHERE song_id = $1 AND (cover_image_id = $2 OR portrait_cover_image_id = $2)""",
                    r["song_id"], iid,
                )
        for r in to_unbind:
            msa._publish_song_art(str(r["song_id"]), str(r["variant"]))  # noqa: SLF001
        primary_song = target_sid or (str(to_unbind[0]["song_id"]) if to_unbind else "")
        return {"ok": True, "image_id": iid, "song_id": primary_song, "deleted": True, "unbound": True}

    async with conn.transaction():
        await conn.execute("SELECT id FROM atelier_works WHERE id = $1 FOR UPDATE", wid)
        if target_sid:
            still_native = await conn.fetchval(
                "SELECT 1 FROM music_song_art WHERE atelier_work_id = $1 AND song_id = $2 LIMIT 1",
                wid, target_sid,
            )
            if not still_native:
                return {"ok": True, "image_id": iid, "song_id": target_sid, "deleted": False, "already_gone": True}
        direct_rows = await conn.fetch(
            "SELECT song_id, variant FROM music_song_art WHERE atelier_work_id IS NULL AND atelier_image_id = $1 FOR UPDATE",
            iid,
        )
        await conn.execute(
            """UPDATE music_song_art_song_prefs
                  SET cover_image_id = CASE WHEN cover_image_id = $1 THEN NULL ELSE cover_image_id END,
                      portrait_cover_image_id = CASE WHEN portrait_cover_image_id = $1 THEN NULL ELSE portrait_cover_image_id END,
                      updated_at = now()
                WHERE cover_image_id = $1 OR portrait_cover_image_id = $1""",
            iid,
        )
        await conn.execute("UPDATE atelier_works SET cover_id = NULL WHERE id = $1 AND cover_id = $2", wid, iid)
        await conn.execute("DELETE FROM atelier_images WHERE id = $1", iid)

        for dr in direct_rows:
            await conn.execute("DELETE FROM music_song_art WHERE song_id = $1 AND variant = $2", dr["song_id"], dr["variant"])

        rem_in_ver = await conn.fetchval("SELECT count(*) FROM atelier_images WHERE version_id = $1", vid)
        open_jobs_ver = await conn.fetchval(
            "SELECT count(*) FROM atelier_jobs WHERE version_id = $1 AND state IN ('queued', 'running')", vid,
        )
        if not rem_in_ver and not open_jobs_ver:
            await conn.execute("DELETE FROM atelier_versions WHERE id = $1", vid)

        affected_songs = await msa.reconcile_work_song_art(conn, wid, purge_if_empty=True)
        for dr in direct_rows:
            pair = (str(dr["song_id"]), str(dr["variant"]))
            if pair not in affected_songs:
                affected_songs.append(pair)

    # 回收不再被任何记录引用的本地加密 blob 文件（失败不影响主业务）
    blob_dir = getattr(getattr(st, "settings", None), "blob_dir", None)
    for key, kind in ((bkey, "atelier_images"), (tkey, "atelier_thumbs")):
        if not key:
            continue
        try:
            still_used = await conn.fetchval(
                "SELECT 1 FROM atelier_images WHERE blob_key = $1 OR thumb_blob_key = $1 LIMIT 1", key,
            )
            if not still_used:
                p = blobstore.blob_path(key, kind, blob_dir=blob_dir)
                if p.exists():
                    p.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            log.debug("song_art: 清理本地 blob %s 跳过", key, exc_info=True)

    gp_res: dict[str, Any] = {"purged": 0, "gphotos_removed": False, "gphotos_note": ""}
    if st is not None and getattr(st, "sealer", None) is not None:
        gp_res = await gallery_runtime_adapter.purge_media(
            conn,
            st,
            gallery_media_ids=[gmid] if gmid else [],
            kind_keys=[("song_art", str(iid))],
        )

    primary_song = affected_songs[0][0] if affected_songs else ""
    for sid, var in affected_songs:
        msa._publish_song_art(sid, var)  # noqa: SLF001
    atelier._changed(wid)  # noqa: SLF001
    return {
        "ok": True,
        "image_id": int(image_id),
        "song_id": primary_song,
        "deleted": True,
        "gphotos_removed": bool(gp_res.get("gphotos_removed")),
        "gphotos_note": str(gp_res.get("gphotos_note") or ""),
    }


SONG_ART_DEFECT_TAGS: tuple[str, ...] = (
    "手/多指",
    "大头/比例",
    "肢体错位",
    "脸/不像",
    "透视崩坏",
    "道具穿模",
    "多人粘连",
)
_SONG_ART_DEFECT_TAG_SET = frozenset(SONG_ART_DEFECT_TAGS)


def normalize_defect_tags(raw: Any) -> list[str]:
    """清洗曲绘畸形标注标签：仅接受标准标签并按固定顺序去重。"""
    if not isinstance(raw, (list, tuple, set)):
        return []
    picked = {str(x or "").strip() for x in raw if str(x or "").strip() in _SONG_ART_DEFECT_TAG_SET}
    return [tag for tag in SONG_ART_DEFECT_TAGS if tag in picked]


async def save_song_art_defects(
    conn: asyncpg.Connection,
    image_id: int,
    *,
    defect_tags: list[str],
    rating: int | None = None,
    archive: bool = False,
    song_id: str = "",
) -> dict[str, Any]:
    """保存曲绘结构化畸形标注（可选联动评分与一键归档）。"""
    iid = int(image_id)
    tags = normalize_defect_tags(defect_tags)
    if rating is not None and (type(rating) is not int or not 0 <= rating <= 5):
        raise ValueError("分数只能是 0 到 5")

    row = await conn.fetchrow(
        """SELECT i.id, i.rating, i.archived_at, v.work_id, w.author
             FROM atelier_images i
             JOIN atelier_versions v ON v.id = i.version_id
             JOIN atelier_works w ON w.id = v.work_id
            WHERE i.id = $1 AND i.role = 'result'""",
        iid,
    )
    if row is None:
        raise ValueError("找不到这张曲绘")

    wid = int(row["work_id"])
    target_sid = str(song_id or "").strip()
    work_songs = await conn.fetch("SELECT song_id, variant FROM music_song_art WHERE atelier_work_id = $1", wid)
    bound_rows = await conn.fetch(
        "SELECT song_id, variant FROM music_song_art WHERE atelier_work_id IS NULL AND atelier_image_id = $1",
        iid,
    )
    native_sids = {str(r["song_id"]) for r in work_songs}
    cross_rows = [r for r in bound_rows if str(r["variant"]).startswith(msa.BOUND_PREFIX)]
    if row["author"] != msa.SONG_ART and not cross_rows:
        raise ValueError("找不到这张曲绘")

    target_in_native = bool(target_sid) and target_sid in native_sids
    target_cross_rows = [r for r in cross_rows if str(r["song_id"]) == target_sid] if target_sid else []
    if target_sid and not target_in_native and not target_cross_rows:
        return {
            "ok": True,
            "image_id": iid,
            "defect_tags": tags,
            "rating": int(row["rating"] or 0),
            "archived": bool(archive or row["archived_at"] is not None),
            "already_gone": True,
        }

    is_cross_only = row["author"] != msa.SONG_ART or (
        bool(target_sid) and not target_in_native and bool(target_cross_rows)
    )
    cur_rating = int(row["rating"] or 0)
    next_rating = rating
    if next_rating is None and tags and (cur_rating == 0 or cur_rating >= 3):
        next_rating = 2

    if is_cross_only:
        final_archived = False
        if archive:
            arch_res = await archive_song_art_image(conn, iid, archived=True, song_id=target_sid)
            final_archived = bool(arch_res.get("archived", True))
        return {
            "ok": True,
            "image_id": iid,
            "defect_tags": tags,
            "rating": next_rating if next_rating is not None else cur_rating,
            "archived": final_archived,
        }

    async with conn.transaction():
        if next_rating is not None:
            await conn.execute(
                """UPDATE atelier_images
                      SET defect_tags = $2::text[],
                          rating = $3::int,
                          rated_at = CASE WHEN $3::int = 0 THEN NULL ELSE now() END,
                          starred_at = CASE WHEN $3::int >= 4 THEN coalesce(starred_at, now())
                                            WHEN $3::int IN (1, 2) OR rating >= 4 THEN NULL
                                            ELSE starred_at END
                    WHERE id = $1""",
                iid, tags, next_rating,
            )
        else:
            await conn.execute(
                "UPDATE atelier_images SET defect_tags = $2::text[] WHERE id = $1",
                iid, tags,
            )

    final_archived = row["archived_at"] is not None
    if archive:
        arch_res = await archive_song_art_image(conn, iid, archived=True, song_id=target_sid)
        final_archived = bool(arch_res.get("archived", True))
    else:
        notified: set[tuple[str, str]] = set()
        for r in list(work_songs) + cross_rows:
            pair = (str(r["song_id"]), str(r["variant"]))
            if pair not in notified:
                notified.add(pair)
                msa._publish_song_art(pair[0], pair[1])  # noqa: SLF001
        if not notified and target_sid:
            msa._publish_song_art(target_sid, "")  # noqa: SLF001
        atelier._changed(wid)  # noqa: SLF001

    return {
        "ok": True,
        "image_id": iid,
        "defect_tags": tags,
        "rating": next_rating if next_rating is not None else cur_rating,
        "archived": final_archived,
    }


async def save_song_art_taste_tags(
    conn: asyncpg.Connection,
    image_id: int,
    *,
    taste_tags: list[str] | None = None,
    defect_tags: list[str] | None = None,
    rating: int | None = None,
    song_id: str = "",
) -> dict[str, Any]:
    """保存曲绘正负向快标（可选同时更新畸形标与评分），服务私人美学 DNA 闭环。"""
    iid = int(image_id)
    if rating is not None and (type(rating) is not int or not 0 <= rating <= 5):
        raise ValueError("分数只能是 0 到 5")

    row = await conn.fetchrow(
        """SELECT i.id, i.rating, i.taste_tags, i.defect_tags, v.work_id, w.author
             FROM atelier_images i
             JOIN atelier_versions v ON v.id = i.version_id
             JOIN atelier_works w ON w.id = v.work_id
            WHERE i.id = $1 AND i.role = 'result'""",
        iid,
    )
    if row is None:
        raise ValueError("找不到这张曲绘")

    wid = int(row["work_id"])
    target_sid = str(song_id or "").strip()
    work_songs = await conn.fetch("SELECT song_id, variant FROM music_song_art WHERE atelier_work_id = $1", wid)
    bound_rows = await conn.fetch(
        "SELECT song_id, variant FROM music_song_art WHERE atelier_work_id IS NULL AND atelier_image_id = $1",
        iid,
    )
    native_sids = {str(r["song_id"]) for r in work_songs}
    cross_rows = [r for r in bound_rows if str(r["variant"]).startswith(msa.BOUND_PREFIX)]
    if row["author"] != msa.SONG_ART and not cross_rows:
        raise ValueError("找不到这张曲绘")

    cur_taste = list(row["taste_tags"] or [])
    cur_defects = list(row["defect_tags"] or [])
    cur_rating = int(row["rating"] or 0)
    next_taste = art_taste.normalize_taste_tags(taste_tags) if taste_tags is not None else cur_taste
    next_defects = normalize_defect_tags(defect_tags) if defect_tags is not None else cur_defects
    next_rating = rating if rating is not None else cur_rating

    target_in_native = bool(target_sid) and target_sid in native_sids
    target_cross_rows = [r for r in cross_rows if str(r["song_id"]) == target_sid] if target_sid else []
    if target_sid and not target_in_native and not target_cross_rows:
        return {
            "ok": True,
            "image_id": iid,
            "taste_tags": cur_taste,
            "defect_tags": cur_defects,
            "rating": cur_rating,
            "already_gone": True,
        }

    is_cross_only = row["author"] != msa.SONG_ART or (
        bool(target_sid) and not target_in_native and bool(target_cross_rows)
    )
    if is_cross_only:
        return {
            "ok": True,
            "image_id": iid,
            "taste_tags": next_taste,
            "defect_tags": next_defects,
            "rating": next_rating,
        }

    async with conn.transaction():
        if rating is not None:
            await conn.execute(
                """UPDATE atelier_images
                      SET taste_tags = $2::text[],
                          defect_tags = $3::text[],
                          rating = $4::int,
                          rated_at = CASE WHEN $4::int = 0 THEN NULL ELSE now() END,
                          starred_at = CASE WHEN $4::int >= 4 THEN coalesce(starred_at, now())
                                            WHEN $4::int IN (1, 2) OR rating >= 4 THEN NULL
                                            ELSE starred_at END
                    WHERE id = $1""",
                iid, next_taste, next_defects, next_rating,
            )
        else:
            await conn.execute(
                "UPDATE atelier_images SET taste_tags = $2::text[], defect_tags = $3::text[] WHERE id = $1",
                iid, next_taste, next_defects,
            )

    notified: set[tuple[str, str]] = set()
    for r in list(work_songs) + cross_rows:
        pair = (str(r["song_id"]), str(r["variant"]))
        if pair not in notified:
            notified.add(pair)
            msa._publish_song_art(pair[0], pair[1])  # noqa: SLF001
    if not notified and target_sid:
        msa._publish_song_art(target_sid, "")  # noqa: SLF001
    atelier._changed(wid)  # noqa: SLF001

    return {
        "ok": True,
        "image_id": iid,
        "taste_tags": next_taste,
        "defect_tags": next_defects,
        "rating": next_rating,
    }


async def archive_song_art_image(
    conn: asyncpg.Connection,
    image_id: int,
    *,
    archived: bool,
    song_id: str = "",
) -> dict[str, Any]:
    """归档隐藏或恢复一张曲绘成图；跨作品绑定的画桌图仅解绑曲绘引用，绝不误归档画桌原图。"""
    iid = int(image_id)
    target_sid = str(song_id or "").strip()
    base = await conn.fetchrow(
        """SELECT i.id, v.work_id, w.author
             FROM atelier_images i
             JOIN atelier_versions v ON v.id = i.version_id
             JOIN atelier_works w ON w.id = v.work_id
            WHERE i.id = $1 AND i.role = 'result'""",
        iid,
    )
    if base is None:
        raise ValueError("找不到这张曲绘")
    wid = int(base["work_id"])
    work_songs = await conn.fetch("SELECT song_id, variant FROM music_song_art WHERE atelier_work_id = $1", wid)
    bound_rows = await conn.fetch(
        "SELECT song_id, variant FROM music_song_art WHERE atelier_work_id IS NULL AND atelier_image_id = $1",
        iid,
    )
    native_sids = {str(r["song_id"]) for r in work_songs}
    cross_rows = [r for r in bound_rows if str(r["variant"]).startswith(msa.BOUND_PREFIX)]
    if base["author"] != msa.SONG_ART and not cross_rows:
        raise ValueError("找不到这张曲绘")

    target_in_native = bool(target_sid) and target_sid in native_sids
    target_cross_rows = [r for r in cross_rows if str(r["song_id"]) == target_sid] if target_sid else []
    if target_sid and not target_in_native and not target_cross_rows:
        return {"ok": True, "image_id": iid, "song_id": target_sid, "archived": bool(archived), "already_gone": True}

    is_cross_only = base["author"] != msa.SONG_ART or (
        bool(target_sid) and not target_in_native and bool(target_cross_rows)
    )
    if is_cross_only:
        to_unbind = target_cross_rows if target_sid else cross_rows
        if archived:
            async with conn.transaction():
                for r in to_unbind:
                    await conn.execute(
                        "DELETE FROM music_song_art WHERE song_id = $1 AND variant = $2",
                        r["song_id"], r["variant"],
                    )
                    await conn.execute(
                        """UPDATE music_song_art_song_prefs
                              SET cover_image_id = CASE WHEN cover_image_id = $2 THEN NULL ELSE cover_image_id END,
                                  portrait_cover_image_id = CASE WHEN portrait_cover_image_id = $2 THEN NULL ELSE portrait_cover_image_id END,
                                  updated_at = now()
                            WHERE song_id = $1 AND (cover_image_id = $2 OR portrait_cover_image_id = $2)""",
                        r["song_id"], iid,
                    )
        for r in to_unbind:
            msa._publish_song_art(str(r["song_id"]), str(r["variant"]))  # noqa: SLF001
        primary_sid = target_sid or (str(to_unbind[0]["song_id"]) if to_unbind else "")
        return {"ok": True, "image_id": iid, "song_id": primary_sid, "archived": bool(archived), "unbound": bool(archived)}

    primary_row = await conn.fetchrow(
        """SELECT song_id FROM music_song_art
            WHERE atelier_work_id = $1 OR atelier_image_id = $2
            ORDER BY (COALESCE(source, '') <> 'album') DESC, (atelier_image_id = $2) DESC, created_at ASC
            LIMIT 1""",
        wid, iid,
    )
    async with conn.transaction():
        await conn.execute("SELECT id FROM atelier_works WHERE id = $1 FOR UPDATE", wid)
        if archived:
            await conn.execute("UPDATE atelier_images SET archived_at = COALESCE(archived_at, now()) WHERE id = $1", iid)
            await conn.execute(
                """UPDATE music_song_art_song_prefs
                      SET cover_image_id = CASE WHEN cover_image_id = $1 THEN NULL ELSE cover_image_id END,
                          portrait_cover_image_id = CASE WHEN portrait_cover_image_id = $1 THEN NULL ELSE portrait_cover_image_id END,
                          updated_at = now()
                    WHERE cover_image_id = $1 OR portrait_cover_image_id = $1""",
                iid,
            )
            if cross_rows:
                await conn.execute(
                    "DELETE FROM music_song_art WHERE atelier_work_id IS NULL AND atelier_image_id = $1 AND variant LIKE 'bound.%'",
                    iid,
                )
        else:
            await conn.execute("UPDATE atelier_images SET archived_at = NULL WHERE id = $1", iid)
        affected = await msa.reconcile_work_song_art(conn, wid, purge_if_empty=False)
    for r in cross_rows:
        pair = (str(r["song_id"]), str(r["variant"]))
        if pair not in affected:
            affected.append(pair)
    out_sid = str((primary_row["song_id"] if primary_row else "") or (affected[0][0] if affected else ""))
    if affected:
        for sid, var in affected:
            msa._publish_song_art(sid, var)  # noqa: SLF001
    elif out_sid:
        msa._publish_song_art(out_sid, "")  # noqa: SLF001
    atelier._changed(wid)  # noqa: SLF001
    return {"ok": True, "image_id": iid, "song_id": out_sid, "archived": bool(archived)}


def build_repair_prompt(note: str) -> str:
    """按用户这句话改原图，没提到的地方保持原样。
    2026-12-06 前写死「只修人体手足局部、不要重画其他区域」，用户写「头太大 比例失衡 重画」「身体整体修复」时模板和他的话打架，改不动。"""
    clean = _clip(note, 300)
    return (
        f"按这句话修改原图：{clean}。"
        "这句话没提到的地方——构图、人物长相与发色服饰、画风、光影色调和纸面笔触——保持原样。"
    )


async def repair_song_art_image(
    st: Any,
    image_id: int,
    *,
    note: str,
    song_id: str = "",
    actor: str = "owner",
) -> dict[str, Any]:
    """按用户的话修改一张曲绘：原图作为 base 送入画桌 edit_image 队列，修好后新图接管封面，原图归档隐藏（可恢复）。"""
    clean_note = _clip(note, 300)
    if not clean_note:
        raise ValueError("请先写一句要修补哪一处（例如：删掉多余的第三只手）")
    iid = int(image_id)
    target_sid_hint = str(song_id or "").strip()

    async with st.pool.acquire() as conn:
        row = await conn.fetchrow(
            """SELECT i.id, i.width, i.height, i.version_id,
                      v.work_id, v.params, v.segments, v.song_art_idea,
                      w.author, w.title AS work_title
                 FROM atelier_images i
                 JOIN atelier_versions v ON v.id = i.version_id
                 JOIN atelier_works w ON w.id = v.work_id
                WHERE i.id = $1 AND i.role = 'result'""",
            iid,
        )
        if row is None:
            raise ValueError("找不到这张曲绘")

        wid = int(row["work_id"])
        art_row = await conn.fetchrow(
            """SELECT song_id, variant, title, artist, album, album_id
                 FROM music_song_art
                WHERE atelier_work_id = $1 OR atelier_image_id = $2
                ORDER BY ($3 <> '' AND song_id = $3) DESC, (atelier_image_id = $2) DESC, created_at DESC
                LIMIT 1""",
            wid, iid, target_sid_hint,
        )
        if row["author"] != msa.SONG_ART and art_row is None:
            raise ValueError("找不到这张曲绘")

        cfg = await msa.load_config(conn, st.sealer)
        model = space_wallpaper.resolve_image_model(cfg.model_image, None)
        if not model:
            raise ValueError("请先在设置里选生图模型")
        if not cfg.base_url or not cfg.api_key:
            raise ValueError("请先在设置里保存模型网关")

        raw_params = row["params"]
        if isinstance(raw_params, str):
            try:
                orig_params = json.loads(raw_params)
            except ValueError:
                orig_params = {}
        elif isinstance(raw_params, dict):
            orig_params = dict(raw_params)
        else:
            orig_params = {}

        w_px, h_px = int(row["width"] or 0), int(row["height"] or 0)
        if h_px > w_px > 0:
            cand_size = msa.resolve_art_size(orig_params.get("size") or msa.PORTRAIT_SIZE)
            draw_size = cand_size if msa.size_orientation(cand_size) == "portrait" else msa.PORTRAIT_SIZE
        else:
            draw_size = msa.SIZE

        orig_sk = msa.extract_version_style_key(orig_params)
        if not orig_sk and row["segments"]:
            try:
                segs_old = json.loads(st.sealer.open(row["segments"]))
                orig_sk = msa.infer_style_key_from_text(str(segs_old.get("style") or ""))
            except Exception:  # noqa: BLE001
                orig_sk = ""

        orig_idea = ""
        if row["song_art_idea"]:
            try:
                orig_idea = st.sealer.open(row["song_art_idea"])
            except Exception:  # noqa: BLE001
                orig_idea = ""

        target_sid = target_sid_hint or (str(art_row["song_id"]) if art_row else "")
        target_var = str(art_row["variant"]) if art_row else ""
        song_title = str(art_row["title"]) if art_row and art_row["title"] else ""
        work_title = st.sealer.open(row["work_title"]) if row["work_title"] else msa.atelier_title(song_title or target_sid, target_var)
        existing_wid = wid if row["author"] == msa.SONG_ART else None

        segs = atelier.normalize_segments({"subject": build_repair_prompt(clean_note)})
        params = dict(
            atelier.DEFAULT_PARAMS,
            size=draw_size,
            quality="high",
            n=1,
            postprocess="",   # 原图已有纸纹/胶片颗粒，局修不二次叠暗房滤镜
            repair_of=iid,
            **({"style_key": orig_sk} if orig_sk in msa.ALL_STYLE_CATALOG else {}),
        )
        job_note = f"局部修补：{_clip(clean_note, 48)}"
        idea_text = orig_idea or job_note

        async with conn.transaction():
            new_wid, new_vid = await atelier.enqueue_work_version(
                conn, st.sealer,
                existing_work_id=existing_wid,
                title=work_title,
                author=msa.SONG_ART,
                segments=segs,
                params=params,
                refs=[{"image_id": iid, "role": "base"}],
                actor=actor,
                purpose=msa.IMAGE_PURPOSE,
                awaiting=False,
                note=job_note,
            )
            repaired_params = dict(atelier.normalize_params(params))
            if isinstance(orig_params.get("composition"), dict):
                repaired_params["composition"] = orig_params["composition"]
            if isinstance(orig_params.get("look"), dict):
                repaired_params["look"] = orig_params["look"]
            await conn.execute(
                "UPDATE atelier_versions SET song_art_idea = $2, params = $3::jsonb WHERE id = $1",
                new_vid, st.sealer.seal(idea_text), repaired_params,
            )
            if existing_wid is None and target_sid and target_var:
                await conn.execute(
                    "UPDATE music_song_art SET atelier_work_id = COALESCE(atelier_work_id, $3) WHERE song_id = $1 AND variant = $2",
                    target_sid, target_var, new_wid,
                )

    atelier._changed(new_wid)  # noqa: SLF001
    atelier.kick(st)
    if target_sid and target_var:
        msa._publish_song_art(target_sid, target_var)  # noqa: SLF001
    return {
        "ok": True,
        "mode": "wait",
        "song_id": target_sid,
        "variant": target_var,
        "work_id": new_wid,
        "version_id": new_vid,
        "repair_of": iid,
        "orientation": msa.size_orientation(draw_size),
    }


# ---------- 2. 第二期：角色底牌（明牌查看 / 候选切换 / 自传粘贴图 / 两档锁定） ----------

async def resolve_locked_deck(conn: asyncpg.Connection, *, song_id: str, artist: str) -> dict[str, Any] | None:
    return await msa.resolve_locked_deck(conn, song_id=song_id, artist=artist)



def primary_artist_key(artist: str) -> str:
    hints = msa._artist_cache_hints(artist)  # noqa: SLF001
    return hints[0] if hints else ""


async def get_character_deck(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    song_id: str,
    title: str,
    artist: str,
    album: str,
) -> dict[str, Any]:
    """返回这首歌当前生效的角色底牌（已锁或自动识别）及可选的官方参考立绘候选清单。"""
    locked = await resolve_locked_deck(conn, song_id=song_id, artist=artist)
    candidates: list[dict[str, Any]] = []
    seen_keys: set[str] = set()

    def _add_cand(*, image_id: int | None = None, url: str = "", label: str = "", source: str = "cache") -> None:
        key = f"id:{image_id}" if image_id else f"url:{url}"
        if not image_id and not url:
            return
        if key in seen_keys:
            return
        seen_keys.add(key)
        candidates.append({
            "image_id": image_id,
            "url": atelier.image_url(image_id) if image_id else url,
            "thumb_url": atelier.image_url(image_id, thumb=True) if image_id else url,
            "source_url": url,
            "label": _clip(label, 80),
            "source": source,
        })

    for iid in (locked or {}).get("image_ids") or []:
        _add_cand(image_id=int(iid), label=(locked or {}).get("character_name") or "当前锁定参考图", source="locked")

    # 本曲用过的立绘和本地资料缓存里的图，只留标签说的就是这个人的；用她的歌画别的作品角色时的立绘、同名模糊搜到的别人都不列。
    who = mcc.character_names(*(n for n in ((locked or {}).get("character_name") or "", artist) if n))
    song_refs = await msa._cached_song_refs(conn, sealer, song_id, limit=8)  # noqa: SLF001
    if song_refs:
        c_rows = await conn.fetch(
            "SELECT url, atelier_image_id, label FROM music_ref_image_cache WHERE url = ANY($1::text[])",
            [u for u, _ in song_refs],
        )
        by_u = {str(r["url"]): (int(r["atelier_image_id"]), str(r["label"] or "")) for r in c_rows}
        for u, note in song_refs:
            if u in by_u and mcc.label_names(note or by_u[u][1], who):
                iid, lbl = by_u[u]
                _add_cand(image_id=iid, url=u, label=note or lbl, source="song")

    hints = msa._artist_cache_hints(artist)  # noqa: SLF001
    if hints:
        a_rows = await conn.fetch(
            """SELECT c.url, c.atelier_image_id, c.label
                 FROM music_ref_image_cache c
                 JOIN atelier_images i ON i.id = c.atelier_image_id
                WHERE c.artist_hint = ANY($1::text[])
                  AND (i.image IS NOT NULL OR i.blob_key IS NOT NULL OR i.gallery_media_id IS NOT NULL)
                ORDER BY c.last_used_at DESC
                LIMIT 10""",
            hints,
        )
        for r in a_rows:
            if not mcc.label_names(str(r["label"] or ""), who):
                continue
            _add_cand(image_id=int(r["atelier_image_id"]), url=str(r["url"] or ""), label=str(r["label"] or artist), source="artist")

    cast = msa.library_cast(artist, album)
    if cast is not None:
        for u in msa._urls_for_cast(cast):  # noqa: SLF001
            cid = await msa._cached_ref_image_id(conn, u)  # noqa: SLF001
            _add_cand(image_id=cid, url=u, label=cast.line, source="cast")

    # 从本地已缓存的 Bangumi/网页资料里顺手捞出同歌手/同歌名候选立绘（零外网耗时）
    q_terms = [t for t in (_clip(artist, 60), _clip(title, 60)) if len(t) >= 2]
    if q_terms:
        ext_rows = await conn.fetch(
            """SELECT payload FROM music_lore_ext_cache
                WHERE query = ANY($1::text[])
                ORDER BY fetched_at DESC LIMIT 6""",
            q_terms,
        )
        for er in ext_rows:
            payload = er["payload"]
            if isinstance(payload, str):
                try:
                    payload = json.loads(payload)
                except ValueError:
                    payload = {}
            if isinstance(payload, dict):
                for im in _own_images(payload.get("images") or [], who)[:6]:
                    u = str(im["url"]).strip()
                    cid = await msa._cached_ref_image_id(conn, u)  # noqa: SLF001
                    _add_cand(image_id=cid, url=u, label=_image_label(im), source="lore")

    if locked is not None:
        active = locked
    else:
        auto_name = cast.line if cast is not None else ""
        first_cand = candidates[0] if candidates else None
        if not auto_name and first_cand:
            auto_name = str(first_cand.get("label") or "")
        active = msa._deck_payload(  # noqa: SLF001
            "auto" if (auto_name or first_cand) else "none",
            auto_name,
            [int(first_cand["image_id"])] if first_cand and first_cand["image_id"] else [],
            first_cand["source_url"] if first_cand else "",
        )

    return {
        "ok": True,
        "song_id": song_id,
        "artist_key": primary_artist_key(artist),
        "can_lock_artist": bool(primary_artist_key(artist)),
        "active": active,
        "candidates": candidates[:12],
    }


async def _materialize_deck_image(
    st: Any,
    *,
    image_id: int | None = None,
    image_url: str = "",
    data_url: str = "",
    label: str = "",
    artist: str = "",
    actor: str = "owner",
) -> tuple[int | None, str]:
    """把用户选定/粘贴/上传的底牌参考图安全转成 atelier_images.id（不在事务内发外网请求）。"""
    blob_dir = getattr(getattr(st, "settings", None), "blob_dir", None)
    if data_url:
        if len(data_url) > MAX_DECK_UPLOAD_BYTES * 2:
            raise ValueError("上传图片太大（请小于 12MB）")
        head, sep, b64_part = data_url.strip().partition(";base64,")
        if not sep or head.lower() not in _ALLOWED_DATA_MIMES:
            raise ValueError("只支持上传或粘贴 PNG / JPG / WebP 图片")
        try:
            raw = await asyncio.to_thread(lambda: base64.b64decode(b64_part, validate=False))
        except Exception as exc:  # noqa: BLE001
            raise ValueError("图片数据解析失败") from exc
        if not raw or len(raw) > MAX_DECK_UPLOAD_BYTES:
            raise ValueError("上传图片大小不合要求（上限 12MB）")
        if space_wallpaper.sniff_image(raw) is None:
            raise ValueError("不是有效的 PNG / JPG / WebP 图片")
        async with st.pool.acquire() as conn:
            stored = await atelier.store_image(conn, raw, actor=actor, role="ref", sealer=st.sealer, blob_dir=blob_dir)
        return int(stored["id"]), ""

    clean_url = str(image_url or "").strip()
    if clean_url:
        pm = _ATELIER_IMG_PATH_RE.match(clean_url) or _ATELIER_IMG_PATH_RE.match(urlparse(clean_url).path or "")
        if pm:
            image_id = int(pm.group(1))
            clean_url = ""
        elif clean_url.startswith(("http://", "https://")):
            async with st.pool.acquire() as conn:
                cached = await msa._cached_ref_image_id(conn, clean_url)  # noqa: SLF001
            if cached is not None:
                return cached, clean_url[:1000]
            try:
                raw = await atelier.fetch_web_image(clean_url)
            except atelier.AtelierError as exc:
                raise ValueError(f"参考图下载失败：{exc}") from exc
            if space_wallpaper.sniff_image(raw) is None:
                raise ValueError("链接指向的不是 PNG / JPG / WebP 图片")
            async with st.pool.acquire() as conn:
                stored = await atelier.store_image(conn, raw, actor=actor, role="ref", sealer=st.sealer, blob_dir=blob_dir)
                await msa._cache_ref_image(  # noqa: SLF001
                    conn, url=clean_url, image_id=int(stored["id"]), label=label or artist, artist=artist,
                )
            return int(stored["id"]), clean_url[:1000]
        else:
            raise ValueError("参考图地址只支持 https 链接或站内图片")

    if image_id:
        async with st.pool.acquire() as conn:
            ok = await conn.fetchval(
                """SELECT id FROM atelier_images
                    WHERE id = $1 AND (image IS NOT NULL OR blob_key IS NOT NULL OR gallery_media_id IS NOT NULL)""",
                int(image_id),
            )
        if not ok:
            raise ValueError("找不到这张参考图")
        return int(ok), ""

    return None, ""


async def save_character_deck(
    st: Any,
    *,
    song_id: str,
    title: str = "",
    artist: str = "",
    album: str = "",
    scope: str = "song",
    character_name: str = "",
    image_ids: list[int] | None = None,
    image_urls: list[str] | None = None,
    data_url: str = "",
    clear_artist: bool = False,
    actor: str = "owner",
) -> dict[str, Any]:
    """保存或清除这首歌（或这位歌手）的角色底牌锁定；可以同时锁几套形象（几张立绘），出图时轮流用。"""
    sc = str(scope or "song").strip().lower()
    if sc not in ("song", "artist", "clear"):
        raise ValueError("锁定范围只能是 song、artist 或 clear")

    if sc == "clear":
        hints = msa._artist_cache_hints(artist) if clear_artist else []  # noqa: SLF001
        async with st.pool.acquire() as conn, conn.transaction():
            await conn.execute(
                """UPDATE music_song_art_song_prefs
                      SET character_name = '', locked_ref_image_ids = '{}', locked_ref_url = '', updated_at = now()
                    WHERE song_id = $1""",
                song_id,
            )
            if hints:
                await conn.execute("DELETE FROM music_song_art_artist_prefs WHERE artist_key = ANY($1::text[])", hints)
        msa._publish_song_art(song_id, "")  # noqa: SLF001
        async with st.pool.acquire() as conn:
            return await get_character_deck(conn, st.sealer, song_id=song_id, title=title, artist=artist, album=album)

    cname = _clip(character_name, 120)
    looks: list[int] = []
    src_url = ""
    picks = [{"image_id": int(i)} for i in image_ids or []] + [{"image_url": u} for u in image_urls or [] if str(u).strip()]
    if data_url:
        picks.append({"data_url": data_url})
    for pick in picks[:MAX_DECK_LOOKS]:
        iid, url = await _materialize_deck_image(st, **pick, label=cname or artist, artist=artist, actor=actor)
        if iid and iid not in looks:
            looks.append(iid)
            src_url = src_url or url
    if not cname and not looks:
        raise ValueError("请至少填写角色名或选一张参考图")

    if sc == "artist":
        akey = primary_artist_key(artist)
        if not akey:
            raise ValueError("这首歌缺少歌手名，无法按歌手全局记住，请选择「锁给这首歌」")
        async with st.pool.acquire() as conn, conn.transaction():
            await conn.execute(
                """INSERT INTO music_song_art_artist_prefs
                   (artist_key, artist_name, character_name, locked_ref_image_ids, locked_ref_url, updated_at)
                   VALUES ($1, $2, $3, $4, $5, now())
                   ON CONFLICT (artist_key) DO UPDATE SET
                     artist_name = EXCLUDED.artist_name,
                     character_name = EXCLUDED.character_name,
                     locked_ref_image_ids = EXCLUDED.locked_ref_image_ids,
                     locked_ref_url = EXCLUDED.locked_ref_url,
                     updated_at = now()""",
                akey, _clip(artist, 120), cname, looks, src_url,
            )
            # 清掉本曲单独的旧底牌覆盖，让歌手级锁定立刻在本曲生效
            await conn.execute(
                """UPDATE music_song_art_song_prefs
                      SET character_name = '', locked_ref_image_ids = '{}', locked_ref_url = '', updated_at = now()
                    WHERE song_id = $1""",
                song_id,
            )
    else:
        async with st.pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO music_song_art_song_prefs
                   (song_id, character_name, locked_ref_image_ids, locked_ref_url, updated_at)
                   VALUES ($1, $2, $3, $4, now())
                   ON CONFLICT (song_id) DO UPDATE SET
                     character_name = EXCLUDED.character_name,
                     locked_ref_image_ids = EXCLUDED.locked_ref_image_ids,
                     locked_ref_url = EXCLUDED.locked_ref_url,
                     updated_at = now()""",
                song_id, cname, looks, src_url,
            )

    msa._publish_song_art(song_id, "")  # noqa: SLF001
    async with st.pool.acquire() as conn:
        return await get_character_deck(conn, st.sealer, song_id=song_id, title=title, artist=artist, album=album)


def _image_label(im: dict[str, Any]) -> str:
    return str(im.get("label") or im.get("role") or "")


def _own_images(images: list[Any], names: tuple[str, ...]) -> list[dict[str, Any]]:
    """资料站搜到的图里只留画的就是这个人的：标签得说的是这个名字（模糊搜索会带回「山中鹿乃子」「鹿泉区」）；
    资料站有同名真人（歌手本人）时，同名的动画角色是别的作品里的人，不要。"""
    mine = [im for im in images if isinstance(im, dict) and im.get("url") and mcc.label_names(_image_label(im), names)]
    if any(im.get("source") == "Bangumi 人物" for im in mine):
        mine = [im for im in mine if im.get("source") != "Bangumi 角色"]
    return mine


async def search_deck_candidates(
    st: Any,
    *,
    song_id: str,
    title: str,
    artist: str,
    album: str,
    query: str,
) -> dict[str, Any]:
    """按用户输入的角色名或歌手名实时检索官方立绘候选图。"""
    q = _clip(query or artist or title, 100)
    if not q:
        return {"ok": False, "error": "请输入要搜索的角色名或歌手名"}
    lore_tr = getattr(st, "lore_transport", None)
    res = await music_lore.search_media_and_refs(
        q, kind="character", title=title, artist=artist, album=album, db=st.pool, transport=lore_tr,
    )
    imgs = _own_images(res.get("images") or [], mcc.character_names(q))
    out_cands: list[dict[str, Any]] = []
    seen: set[str] = set()
    for im in imgs[:12]:
        u = str(im.get("url") or "").strip()
        if not u or u in seen:
            continue
        seen.add(u)
        out_cands.append({
            "image_id": None,
            "url": u,
            "thumb_url": u,
            "source_url": u,
            "label": _clip(im.get("label") or im.get("role") or q, 80),
            "source": "search",
        })
    return {"ok": True, "song_id": song_id, "query": q, "candidates": out_cands}


# ---------- 3. 第三期：曲绘画册（PinPix 瀑布流）与专辑统一画风连载 ----------

def _variant_parts(variant: str, explicit_style_key: str = "") -> tuple[str, str, str]:
    """从 variant 与版本实际成片 style_key 拆出 (subject, catalog_style_key, display_style_label)。
    仅认真实画风目录键进 style_key，绝不把 auto/rotate/limited 或脏串塞进「按画风」分面。
    """
    raw = str(variant or "").strip()
    if raw.startswith(msa.BOUND_PREFIX):
        sk = str(explicit_style_key or "").strip().lower()
        if sk in msa.ALL_STYLE_CATALOG:
            return "song", sk, msa.ALL_STYLE_CATALOG[sk][0]
        return "song", "", "画桌选定"
    subj, _, rest = raw.partition("-")
    if subj not in msa.subject_keys():
        # 兼容早期极少数带前缀的旧记录（如 legacy-song-auto / v1-nijika-preset）
        matched = False
        for cand in msa.subject_keys():
            marker = f"{cand}-"
            idx = raw.find(marker)
            if idx >= 0:
                subj = cand
                rest = raw[idx + len(marker):]
                matched = True
                break
        if not matched:
            subj = "song"
    mode, _, fixed = rest.partition(".")
    sk = str(explicit_style_key or "").strip().lower()
    if sk not in msa.ALL_STYLE_CATALOG:
        sk = (fixed or msa.DEFAULT_FIXED) if mode == "preset" else ""
    if sk in msa.ALL_STYLE_CATALOG:
        return subj, sk, msa.ALL_STYLE_CATALOG[sk][0]
    fallback_lbl = msa.STYLE_NAMES.get(mode, "")
    return subj, "", fallback_lbl


async def set_album_art_prefs(
    conn: asyncpg.Connection,
    *,
    album_id: str,
    album_name: str = "",
    artist_name: str = "",
    style_key: str | None = None,
    subject: str | None = None,
) -> dict[str, Any]:
    sk = style_key.strip().lower() if style_key is not None else None
    raw_subject = subject.strip() if subject is not None else None
    subj = msa.preference_subject(raw_subject) if raw_subject else raw_subject
    if sk and sk not in msa.ALL_STYLE_CATALOG:
        raise ValueError(f"不认识的画风：{sk}")
    if raw_subject and not subj:
        raise ValueError(f"不认识的主体：{raw_subject}")

    async with conn.transaction():
        await conn.execute(
            """INSERT INTO music_song_art_album_prefs AS p (album_id, album_name, artist_name, style_key, subject, updated_at)
               VALUES ($1, $2, $3, COALESCE($4, ''), COALESCE($5, ''), now())
               ON CONFLICT (album_id) DO UPDATE SET
                 album_name = COALESCE(NULLIF(EXCLUDED.album_name, ''), p.album_name),
                 artist_name = COALESCE(NULLIF(EXCLUDED.artist_name, ''), p.artist_name),
                 style_key = COALESCE($4, p.style_key),
                 subject = COALESCE($5, p.subject),
                 updated_at = now()""",
            album_id, _clip(album_name, 160), _clip(artist_name, 160), sk, subj,
        )
        await conn.execute("DELETE FROM music_song_art_album_prefs WHERE album_id = $1 AND style_key = '' AND subject = ''", album_id)
        return await msa.get_album_art_prefs(conn, album_id)


async def fill_album_art(
    st: Any,
    *,
    album_id: str,
    album_name: str = "",
    artist_name: str = "",
    songs: list[dict[str, Any]],
    style_key: str = "",
    actor: str = "owner",
) -> dict[str, Any]:
    """一键补画这张专辑里还没画曲绘的曲目（每次最多排入 ALBUM_FILL_MAX_PER_RUN 首，防误刷）。"""
    async with st.pool.acquire() as conn:
        if style_key:
            alb_pref = await set_album_art_prefs(
                conn, album_id=album_id, album_name=album_name, artist_name=artist_name, style_key=style_key,
            )
        else:
            alb_pref = await msa.get_album_art_prefs(conn, album_id)
        prefs = await msa.read_prefs(conn)
        eff_subj = alb_pref["subject"] or prefs["subject"]
        eff_style = "preset" if alb_pref["style_key"] else prefs["style"]
        eff_fixed = alb_pref["style_key"] or prefs["style_fixed"]
        subjects = msa.cast_drawings(prefs["cast"]) if eff_subj == "cast" else [msa.prefs_with_subject(prefs, eff_subj)["subject"]]
        target_variants = [msa.variant_of(subj, eff_style, eff_fixed) for subj in subjects]

        clean_songs: list[dict[str, str]] = []
        for s in songs[:200]:
            if not isinstance(s, dict):
                continue
            sid = msa._check_id(s.get("id") or s.get("song_id"))  # noqa: SLF001
            if not sid:
                continue
            clean_songs.append({
                "song_id": sid,
                "title": _clip(s.get("title"), 120),
                "artist": _clip(s.get("artist") or artist_name, 120),
                "album": _clip(s.get("album") or album_name, 120),
            })

        if not clean_songs:
            return {"ok": False, "error": "专辑里没有可画的曲目"}

        sids = [s["song_id"] for s in clean_songs]
        done_rows = await conn.fetch(
            """SELECT a.song_id, bool_or(a.status = 'ready') AS ready
                 FROM music_song_art a
                 LEFT JOIN atelier_versions v ON v.work_id = a.atelier_work_id
                 LEFT JOIN atelier_images i ON i.version_id = v.id AND i.role = 'result' AND i.archived_at IS NULL
                WHERE a.song_id = ANY($1::text[])
                  AND a.variant = ANY($2::text[])
                  AND (a.status = 'pending'
                       OR (a.status = 'ready' AND a.source = 'generated'
                           AND ((a.atelier_work_id IS NOT NULL AND i.id IS NOT NULL)
                                OR (a.atelier_work_id IS NULL AND (a.image IS NOT NULL OR a.blob_key IS NOT NULL OR a.gallery_media_id IS NOT NULL)))))
                GROUP BY a.song_id""",
            sids, target_variants,
        )
        already = {str(r["song_id"]) for r in done_rows}
        pending = sum(not row["ready"] for row in done_rows)

    missing = [s for s in clean_songs if s["song_id"] not in already]
    to_queue = missing[:ALBUM_FILL_MAX_PER_RUN]
    queued = 0
    already_hit = 0
    first_error = ""
    for item in to_queue:
        res = await msa.consider(
            st,
            song_id=item["song_id"],
            title=item["title"],
            artist=item["artist"],
            album=item["album"],
            album_id=album_id,
            redraw=False,
            subject_override=alb_pref["subject"] or None,
            style_override="preset" if alb_pref["style_key"] else None,
            style_fixed_override=alb_pref["style_key"] or None,
            album_reuse_override=False,
            actor=actor,
        )
        if res.get("ok") is False:
            first_error = str(res.get("error") or "生图配置未就绪")
            break
        if res.get("mode") == "hold":
            first_error = "壁纸已锁定，暂时不能补画"
            break
        if res.get("mode") == "wait":
            queued += 1
        elif res.get("mode") == "art":
            already_hit += 1

    if queued == 0 and already_hit == 0 and first_error:
        return {"ok": False, "error": first_error}
    return {
        "ok": True,
        "album_id": album_id,
        "variant": target_variants[0] if len(target_variants) == 1 else "",
        "style_key": alb_pref["style_key"],
        "style_label": alb_pref["style_label"],
        "queued": queued,
        "already_ready": len(already) - pending + already_hit,
        "pending": pending,
        "error": first_error,
        "remaining": max(0, len(missing) - queued - already_hit),
        "total_tracks": len(clean_songs),
    }


async def gallery_items(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    filter_mode: str = "all",
    orientation: str = "",
    album_id: str = "",
    artist: str = "",
    style_key: str = "",
    q: str = "",
    limit: int = 120,
    offset: int = 0,
) -> dict[str, Any]:
    """曲绘画册多维查询：返回瀑布流卡片与顶部筛选计数（全部 / 仅收藏 / 按专辑 / 按歌手 / 按画风 / 横竖屏 / 已隐藏）。"""
    del sealer
    mode = str(filter_mode or "all").strip().lower()
    if mode not in ("all", "starred", "archived", "defects"):
        mode = "all"
    orient = msa.normalize_orientation(orientation)
    lim = max(1, min(int(limit or 120), 240))
    off = max(0, int(offset or 0))

    rows = await conn.fetch(
        """WITH work_song AS (
               SELECT DISTINCT ON (atelier_work_id)
                      atelier_work_id, song_id, variant, title, artist, album, album_id
                 FROM music_song_art
                WHERE atelier_work_id IS NOT NULL
                ORDER BY atelier_work_id, (COALESCE(source, '') <> 'album') DESC, created_at ASC
           ),
           img_song AS (
               SELECT DISTINCT ON (atelier_image_id)
                      atelier_image_id, song_id, variant, title, artist, album, album_id
                 FROM music_song_art
                WHERE atelier_image_id IS NOT NULL
                ORDER BY atelier_image_id, (COALESCE(source, '') <> 'album') DESC, created_at ASC
           )
           SELECT i.id AS image_id, i.version_id, i.width, i.height, i.starred_at, i.archived_at, i.rating, i.defect_tags, i.taste_tags, i.created_at,
                  v.work_id,
                  v.params AS version_params,
                  COALESCE(ws.song_id, ims.song_id) AS song_id,
                  COALESCE(ws.variant, ims.variant) AS variant,
                  COALESCE(ws.title, ims.title) AS title,
                  COALESCE(ws.artist, ims.artist) AS artist,
                  COALESCE(ws.album, ims.album) AS album,
                  COALESCE(ws.album_id, ims.album_id) AS album_id,
                  sp.cover_image_id,
                  sp.portrait_cover_image_id
             FROM atelier_images i
             JOIN atelier_versions v ON v.id = i.version_id
             JOIN atelier_works w ON w.id = v.work_id
             LEFT JOIN work_song ws ON ws.atelier_work_id = w.id
             LEFT JOIN img_song ims ON ws.song_id IS NULL AND ims.atelier_image_id = i.id
             LEFT JOIN music_song_art_song_prefs sp ON sp.song_id = COALESCE(ws.song_id, ims.song_id)
            WHERE (w.author = $1 OR ims.song_id IS NOT NULL) AND w.archived_at IS NULL AND i.role = 'result'
            ORDER BY i.created_at DESC, i.id DESC
            LIMIT 5000""",
        msa.SONG_ART,
    )

    alb_pref_rows = await conn.fetch("SELECT album_id, style_key FROM music_song_art_album_prefs")
    alb_styles = {
        str(r["album_id"]): (
            str(r["style_key"]),
            msa.ALL_STYLE_CATALOG.get(str(r["style_key"]), ("",))[0],
        )
        for r in alb_pref_rows
        if str(r["style_key"] or "") in msa.ALL_STYLE_CATALOG
    }

    total_all = 0
    total_starred = 0
    total_archived = 0
    total_defects = 0
    total_landscape = 0
    total_portrait = 0
    song_counts: dict[str, int] = {}
    albums_map: dict[str, dict[str, Any]] = {}
    artists_map: dict[str, int] = {}
    styles_map: dict[str, tuple[str, int]] = {}
    parsed: list[dict[str, Any]] = []

    for r in rows:
        iid = int(r["image_id"])
        w = int(r["width"] or 1536)
        h = int(r["height"] or 1024)
        img_orient = msa.art_orientation(w, h)
        is_arch = r["archived_at"] is not None
        is_star = r["starred_at"] is not None
        item_rating = int(r["rating"] or 0) if "rating" in r else 0
        item_defects = list(r["defect_tags"] or []) if "defect_tags" in r else []
        item_taste = list(r["taste_tags"] or []) if "taste_tags" in r else []
        if item_defects:
            total_defects += 1
        sid = str(r["song_id"] or "")
        var = str(r["variant"] or "")
        subj, sk, slabel = _variant_parts(var, msa.extract_version_style_key(r["version_params"]))
        title = str(r["title"] or "")
        art_name = str(r["artist"] or "")
        alb_name = str(r["album"] or "")
        alb_id = str(r["album_id"] or "")
        cov_id = int(r["portrait_cover_image_id"]) if (img_orient == "portrait" and r["portrait_cover_image_id"]) else (
            int(r["cover_image_id"]) if (img_orient == "landscape" and r["cover_image_id"]) else 0
        )
        is_cover = bool(cov_id and cov_id == iid and not is_arch)

        if is_arch:
            total_archived += 1
        else:
            total_all += 1
            if img_orient == "portrait":
                total_portrait += 1
            else:
                total_landscape += 1
            if is_star:
                total_starred += 1
            if not orient or img_orient == orient:
                if sid:
                    song_counts[sid] = song_counts.get(sid, 0) + 1
                if art_name:
                    artists_map[art_name] = artists_map.get(art_name, 0) + 1
                if sk:
                    prev_lbl, prev_n = styles_map.get(sk, (slabel or sk, 0))
                    styles_map[sk] = (prev_lbl, prev_n + 1)
                alb_bucket = alb_id or (f"name:{alb_name}" if alb_name else "")
                if alb_bucket and alb_name:
                    entry = albums_map.get(alb_bucket)
                    if entry is None:
                        b_sk, b_lbl = alb_styles.get(alb_id, ("", ""))
                        albums_map[alb_bucket] = {
                            "album_id": alb_id,
                            "album_key": alb_bucket,
                            "album": alb_name,
                            "artist": art_name,
                            "count": 1,
                            "cover_thumb": atelier.image_url(iid, thumb=True),
                            "style_key": b_sk,
                            "style_label": b_lbl,
                        }
                    else:
                        entry["count"] += 1
                        if is_cover:
                            entry["cover_thumb"] = atelier.image_url(iid, thumb=True)

        form_lbl = music_art_forms.label(r["version_params"])
        reprise_ctx = music_art_forms.image_context(r["version_params"], var)
        idea_cast = mcc.idea_cast_from_version(r["version_params"])
        parsed.append({
            "image_id": iid,
            "work_id": int(r["work_id"]),
            "version_id": int(r["version_id"]),
            "url": atelier.image_url(iid),
            "thumb_url": atelier.image_url(iid, thumb=True),
            "width": w,
            "height": h,
            "orientation": img_orient,
            "starred": is_star,
            "archived": is_arch,
            "rating": item_rating,
            "defect_tags": item_defects,
            "taste_tags": item_taste,
            "is_cover": is_cover,
            "song_id": sid,
            "title": title,
            "artist": art_name,
            "album": alb_name,
            "album_id": alb_id,
            "album_key": alb_id or (f"name:{alb_name}" if alb_name else ""),
            "variant": var,
            "label": (f"{(msa.subject_label(subj) or '曲绘')} · {slabel}" if slabel else (msa.variant_label(var) or "曲绘")),
            "subject": subj,
            "subject_label": msa.subject_label(subj) or "曲绘",
            "style_key": sk,
            "style_label": slabel,
            "form_label": form_lbl,
            "creation_params": msa_view.build_creation_params(
                r["version_params"],
                variant=var,
                style_label=slabel,
                form_label=form_lbl,
                width=w,
                height=h,
                orientation=img_orient,
                idea_cast=idea_cast,
                reprise=reprise_ctx,
            ),
            "created_at": r["created_at"].isoformat() if r["created_at"] else "",
        })

    q_low = str(q or "").strip().lower()
    filtered: list[dict[str, Any]] = []
    for item in parsed:
        if mode == "archived":
            if not item["archived"]:
                continue
        elif mode == "defects":
            if not item["defect_tags"]:
                continue
        else:
            if item["archived"]:
                continue
            if mode == "starred" and not item["starred"]:
                continue
        if orient and item["orientation"] != orient:
            continue
        if album_id and item["album_id"] != album_id and item["album_key"] != album_id:
            continue
        if artist and item["artist"] != artist:
            continue
        if style_key and item["style_key"] != style_key:
            continue
        if q_low and not any(q_low in str(item[f] or "").lower() for f in ("title", "artist", "album", "style_label")):
            continue
        item["song_image_count"] = song_counts.get(item["song_id"], 1) if item["song_id"] else 1
        filtered.append(item)

    # An opened album is already filtered in this pass. Build its complete lightweight
    # queue before paginating images; don't scan the gallery again for each page at play time.
    playlist: dict[str, Any] | None = None
    if album_id and mode != "archived" and off == 0:
        tracks: dict[str, dict[str, str]] = {}
        first_art: dict[str, int] = {}
        first_id = ""
        for item in filtered:
            sid = item["song_id"]
            if not sid:
                continue
            if not first_id:
                first_id = sid
            tracks.setdefault(sid, {
                "id": sid, "title": item["title"] or "未知曲目", "artist": item["artist"],
                "album": item["album"], "albumId": item["album_id"],
            })
            if sid == first_id:
                first_art.setdefault(item["orientation"], item["image_id"])
        playlist = {"tracks": list(tracks.values()), "first_art": first_art}

    page_items = filtered[off: off + lim]
    next_offset = off + lim if off + lim < len(filtered) else None

    albums_out = sorted(albums_map.values(), key=lambda x: x["count"], reverse=True)
    artists_out = [{"artist": k, "count": n} for k, n in sorted(artists_map.items(), key=lambda kv: kv[1], reverse=True)]
    styles_out = [{"style_key": k, "style_label": v[0], "count": v[1]} for k, v in sorted(styles_map.items(), key=lambda kv: kv[1][1], reverse=True)]
    if q_low:
        albums_out = [
            a for a in albums_out
            if q_low in str(a.get("album") or "").lower()
            or q_low in str(a.get("artist") or "").lower()
            or q_low in str(a.get("style_label") or "").lower()
        ]
        artists_out = [a for a in artists_out if q_low in a["artist"].lower()]
        styles_out = [s for s in styles_out if q_low in s["style_label"].lower() or q_low in s["style_key"].lower()]

    return {
        "ok": True,
        **({"playlist": playlist} if playlist is not None else {}),
        "items": page_items,
        "total": len(filtered),
        "next_offset": next_offset,
        "facets": {
            "counts": {
                "all": total_all,
                "starred": total_starred,
                "archived": total_archived,
                "defects": total_defects,
                "landscape": total_landscape,
                "portrait": total_portrait,
            },
            "albums": albums_out[:60],
            "artists": artists_out[:60],
            "styles": styles_out,
        },
    }


# ---------- 4. 第四期：虹夏共赏记忆与审美汇总 ----------

async def taste_digest_for_nijika(conn: asyncpg.Connection, sealer: Sealer, *, limit: int = 40) -> dict[str, Any]:
    """返回曲绘审美复盘数据（已合并进 starred_song_arts，此处保留同签名直接委托）。"""
    return await msa.starred_song_arts(conn, sealer, limit=limit)


def build_routes(*, api_wrap: Any, state: Any, json_fn: Any, body_fn: Any) -> list[Route]:
    @api_wrap("write", owner_only=True)
    async def api_image_repair(request: Request, who: Principal) -> Response:
        raw_id = str(request.path_params.get("image_id") or "")
        if not raw_id.isdigit():
            return json_fn(404, {"ok": False, "error": "not_found"})
        body = await body_fn(request)
        note = str(body.get("note") or "") if isinstance(body, dict) else ""
        raw_sid = (body.get("song_id") if isinstance(body, dict) else None) or request.query_params.get("song_id") or ""
        target_sid = msa._check_id(raw_sid, allow_empty=True) or ""  # noqa: SLF001
        try:
            out = await repair_song_art_image(state, int(raw_id), note=note, song_id=target_sid, actor=who.actor)
        except ValueError as exc:
            status = 404 if "找不到" in str(exc) else 400
            return json_fn(status, {"ok": False, "error": str(exc)})
        return json_fn(200, out)

    @api_wrap("write", owner_only=True)
    async def api_image_delete(request: Request, who: Principal) -> Response:
        del who
        raw_id = str(request.path_params.get("image_id") or "")
        if not raw_id.isdigit():
            return json_fn(404, {"ok": False, "error": "not_found"})
        body = await body_fn(request) if request.method == "POST" else {}
        raw_sid = (body.get("song_id") if isinstance(body, dict) else None) or request.query_params.get("song_id") or ""
        target_sid = msa._check_id(raw_sid, allow_empty=True) or ""  # noqa: SLF001
        try:
            async with state.pool.acquire() as conn:
                out = await delete_song_art_image(state, conn, int(raw_id), song_id=target_sid)
        except ValueError as exc:
            return json_fn(404, {"ok": False, "error": str(exc)})
        return json_fn(200, out)

    @api_wrap("read", owner_only=True)
    async def api_deck_get(request: Request, who: Principal) -> Response:
        del who
        song_id = msa._check_id(request.path_params.get("song_id"))  # noqa: SLF001
        if song_id is None:
            return json_fn(404, {"ok": False, "error": "not_found"})
        title = _clip(request.query_params.get("title"), 120)
        artist = _clip(request.query_params.get("artist"), 120)
        album = _clip(request.query_params.get("album"), 120)
        async with state.pool.acquire() as conn:
            out = await get_character_deck(
                conn, state.sealer, song_id=song_id, title=title, artist=artist, album=album,
            )
        return json_fn(200, out)

    @api_wrap("write", owner_only=True)
    async def api_deck_save(request: Request, who: Principal) -> Response:
        song_id = msa._check_id(request.path_params.get("song_id"))  # noqa: SLF001
        if song_id is None:
            return json_fn(404, {"ok": False, "error": "not_found"})
        body = await body_fn(request)
        raw_ids = body.get("image_ids") or []
        raw_urls = body.get("image_urls") or []
        if not isinstance(raw_ids, list) or any(isinstance(i, bool) or not isinstance(i, int) or i <= 0 for i in raw_ids):
            return json_fn(400, {"ok": False, "error": "参考图编号不对"})
        if not isinstance(raw_urls, list) or not all(isinstance(u, str) for u in raw_urls):
            return json_fn(400, {"ok": False, "error": "参考图地址不对"})
        try:
            out = await save_character_deck(
                state,
                song_id=song_id,
                title=_clip(body.get("title"), 120),
                artist=_clip(body.get("artist"), 120),
                album=_clip(body.get("album"), 120),
                scope=str(body.get("scope") or "song"),
                character_name=_clip(body.get("character_name"), 120),
                image_ids=raw_ids,
                image_urls=raw_urls,
                data_url=str(body.get("data_url") or ""),
                clear_artist=bool(body.get("clear_artist")),
                actor=who.actor,
            )
        except ValueError as exc:
            return json_fn(400, {"ok": False, "error": str(exc)})
        return json_fn(200, out)

    @api_wrap("write", owner_only=True)
    async def api_deck_search(request: Request, who: Principal) -> Response:
        del who
        song_id = msa._check_id(request.path_params.get("song_id"))  # noqa: SLF001
        if song_id is None:
            return json_fn(404, {"ok": False, "error": "not_found"})
        body = await body_fn(request)
        out = await search_deck_candidates(
            state,
            song_id=song_id,
            title=_clip(body.get("title"), 120),
            artist=_clip(body.get("artist"), 120),
            album=_clip(body.get("album"), 120),
            query=_clip(body.get("query"), 100),
        )
        return json_fn(200 if out.get("ok") else 400, out)

    @api_wrap("read", owner_only=True)
    async def api_gallery(request: Request, who: Principal) -> Response:
        del who
        qp = request.query_params
        raw_lim = qp.get("limit") or "120"
        raw_off = qp.get("offset") or "0"
        async with state.pool.acquire() as conn:
            out = await gallery_items(
                conn,
                state.sealer,
                filter_mode=str(qp.get("filter") or "all"),
                orientation=str(qp.get("orientation") or ""),
                album_id=str(qp.get("album_id") or ""),
                artist=_clip(qp.get("artist"), 120),
                style_key=_clip(qp.get("style"), 40),
                q=_clip(qp.get("q"), 80),
                limit=int(raw_lim) if raw_lim.isdigit() else 120,
                offset=int(raw_off) if raw_off.isdigit() else 0,
            )
        return json_fn(200, out)

    @api_wrap("read", owner_only=True)
    async def api_album_prefs_get(request: Request, who: Principal) -> Response:
        del who
        album_id = msa._check_id(request.path_params.get("album_id"))  # noqa: SLF001
        if album_id is None:
            return json_fn(404, {"ok": False, "error": "not_found"})
        async with state.pool.acquire() as conn:
            out = await msa.get_album_art_prefs(conn, album_id)
        return json_fn(200, {"ok": True, **out})

    @api_wrap("write", owner_only=True)
    async def api_album_prefs_set(request: Request, who: Principal) -> Response:
        del who
        album_id = msa._check_id(request.path_params.get("album_id"))  # noqa: SLF001
        if album_id is None:
            return json_fn(404, {"ok": False, "error": "not_found"})
        body = await body_fn(request)
        try:
            async with state.pool.acquire() as conn:
                out = await set_album_art_prefs(
                    conn,
                    album_id=album_id,
                    album_name=_clip(body.get("album_name") or body.get("album"), 160),
                    artist_name=_clip(body.get("artist_name") or body.get("artist"), 160),
                    style_key=str(body["style_key"] or "") if "style_key" in body else None,
                    subject=str(body["subject"] or "") if "subject" in body else None,
                )
        except ValueError as exc:
            return json_fn(400, {"ok": False, "error": str(exc)})
        return json_fn(200, {"ok": True, **out})

    @api_wrap("write", owner_only=True)
    async def api_album_fill(request: Request, who: Principal) -> Response:
        album_id = msa._check_id(request.path_params.get("album_id"))  # noqa: SLF001
        if album_id is None:
            return json_fn(404, {"ok": False, "error": "not_found"})
        body = await body_fn(request)
        songs = body.get("songs")
        if not isinstance(songs, list):
            return json_fn(400, {"ok": False, "error": "songs 要是列表"})
        try:
            out = await fill_album_art(
                state,
                album_id=album_id,
                album_name=_clip(body.get("album_name") or body.get("album"), 160),
                artist_name=_clip(body.get("artist_name") or body.get("artist"), 160),
                songs=songs,
                style_key=str(body.get("style_key") or ""),
                actor=who.actor,
            )
        except ValueError as exc:
            return json_fn(400, {"ok": False, "error": str(exc)})
        return json_fn(200 if out.get("ok") else 400, out)

    @api_wrap("write", owner_only=True)
    async def api_image_archive(request: Request, who: Principal) -> Response:
        """归档隐藏或恢复一张曲绘成图（不真删，随时可从已隐藏列表恢复）。"""
        del who
        raw_id = str(request.path_params.get("image_id") or "")
        if not raw_id.isdigit():
            return json_fn(404, {"ok": False, "error": "not_found"})
        body = await body_fn(request)
        archived = bool(body.get("archived", True)) if isinstance(body, dict) else True
        raw_sid = (body.get("song_id") if isinstance(body, dict) else None) or request.query_params.get("song_id") or ""
        target_sid = msa._check_id(raw_sid, allow_empty=True) or ""  # noqa: SLF001
        try:
            async with state.pool.acquire() as conn:
                out = await archive_song_art_image(conn, int(raw_id), archived=archived, song_id=target_sid)
        except ValueError as exc:
            return json_fn(404, {"ok": False, "error": str(exc)})
        return json_fn(200, out)

    @api_wrap("write", owner_only=True)
    async def api_image_defects(request: Request, who: Principal) -> Response:
        """保存曲绘结构化畸形标注，可选同步打分与一键归档。"""
        del who
        raw_id = str(request.path_params.get("image_id") or "")
        if not raw_id.isdigit():
            return json_fn(404, {"ok": False, "error": "not_found"})
        body = await body_fn(request)
        if not isinstance(body, dict):
            return json_fn(400, {"ok": False, "error": "请求体必须是 JSON 对象"})
        raw_tags = body.get("defect_tags")
        if raw_tags is not None and not isinstance(raw_tags, list):
            return json_fn(400, {"ok": False, "error": "defect_tags 必须是数组"})
        raw_rating = body.get("rating") if "rating" in body else None
        archive_flag = bool(body.get("archive", False))
        raw_sid = body.get("song_id") or request.query_params.get("song_id") or ""
        target_sid = msa._check_id(raw_sid, allow_empty=True) or ""  # noqa: SLF001
        try:
            async with state.pool.acquire() as conn:
                out = await save_song_art_defects(
                    conn,
                    int(raw_id),
                    defect_tags=raw_tags or [],
                    rating=raw_rating,
                    archive=archive_flag,
                    song_id=target_sid,
                )
        except ValueError as exc:
            status = 404 if "找不到" in str(exc) else 400
            return json_fn(status, {"ok": False, "error": str(exc)})
        art_taste.schedule_auto_evolve(state)
        return json_fn(200, out)

    @api_wrap("write", owner_only=True)
    async def api_image_taste(request: Request, who: Principal) -> Response:
        """保存曲绘正负向快标（可同时更新畸形标与评分），并按阈值后台静默触发美学 DNA 进化。"""
        del who
        raw_id = str(request.path_params.get("image_id") or "")
        if not raw_id.isdigit():
            return json_fn(404, {"ok": False, "error": "not_found"})
        body = await body_fn(request)
        if not isinstance(body, dict):
            return json_fn(400, {"ok": False, "error": "请求体必须是 JSON 对象"})
        raw_taste = body.get("taste_tags") if "taste_tags" in body else None
        if raw_taste is not None and not isinstance(raw_taste, list):
            return json_fn(400, {"ok": False, "error": "taste_tags 必须是数组"})
        raw_defects = body.get("defect_tags") if "defect_tags" in body else None
        if raw_defects is not None and not isinstance(raw_defects, list):
            return json_fn(400, {"ok": False, "error": "defect_tags 必须是数组"})
        raw_rating = body.get("rating") if "rating" in body else None
        raw_sid = body.get("song_id") or request.query_params.get("song_id") or ""
        target_sid = msa._check_id(raw_sid, allow_empty=True) or ""  # noqa: SLF001
        try:
            async with state.pool.acquire() as conn:
                out = await save_song_art_taste_tags(
                    conn,
                    int(raw_id),
                    taste_tags=raw_taste,
                    defect_tags=raw_defects,
                    rating=raw_rating,
                    song_id=target_sid,
                )
        except ValueError as exc:
            status = 404 if "找不到" in str(exc) else 400
            return json_fn(status, {"ok": False, "error": str(exc)})
        art_taste.schedule_auto_evolve(state)
        return json_fn(200, out)

    @api_wrap("read", owner_only=True)
    async def api_taste_dna_get(request: Request, who: Principal) -> Response:
        del request, who
        async with state.pool.acquire() as conn:
            dna = await art_taste.load_taste_dna(conn)
            rated_count = await art_taste.rated_sample_count(conn)
        return json_fn(200, {
            "ok": True,
            "dna": dna,
            "positive_tags": list(art_taste.POSITIVE_TASTE_TAGS),
            "negative_tags": list(art_taste.NEGATIVE_TASTE_TAGS),
            "defect_tags": list(SONG_ART_DEFECT_TAGS),
            "rated_count": rated_count,
        })

    @api_wrap("write", owner_only=True)
    async def api_taste_dna_set(request: Request, who: Principal) -> Response:
        body = await body_fn(request)
        if not isinstance(body, dict):
            return json_fn(400, {"ok": False, "error": "请求体必须是 JSON 对象"})
        try:
            async with state.pool.acquire() as conn:
                dna = await art_taste.save_taste_dna(conn, body, who=who.actor)
        except ValueError as exc:
            return json_fn(400, {"ok": False, "error": str(exc)})
        return json_fn(200, {"ok": True, "dna": dna})

    @api_wrap("write", owner_only=True)
    async def api_taste_dna_analyze(request: Request, who: Principal) -> Response:
        del request, who
        try:
            out = await art_taste.analyze_taste_dna_from_images(state)
        except ValueError as exc:
            return json_fn(400, {"ok": False, "error": str(exc)})
        except Exception as exc:  # noqa: BLE001
            log.warning("song_art: 视觉分析私人美学 DNA 失败", exc_info=True)
            return json_fn(502, {"ok": False, "error": f"视觉分析暂时不可用：{str(exc)[:120]}"})
        return json_fn(200, out)

    @api_wrap("read", owner_only=True)
    async def api_presets_get(request: Request, who: Principal) -> Response:
        del request, who
        async with state.pool.acquire() as conn:
            st_doc = await art_presets.load_presets_state(conn)
        return json_fn(200, art_presets.format_api_response(st_doc))

    @api_wrap("write", owner_only=True)
    async def api_presets_set(request: Request, who: Principal) -> Response:
        body = await body_fn(request)
        if not isinstance(body, dict):
            return json_fn(400, {"ok": False, "error": "请求体必须是 JSON 对象"})
        try:
            async with state.pool.acquire() as conn:
                out = await art_presets.mutate_presets(conn, body, who=who.actor)
        except ValueError as exc:
            return json_fn(400, {"ok": False, "error": str(exc)})
        return json_fn(200, out)

    return [
        Route("/api/music/song-art/gallery", api_gallery, methods=["GET"]),
        Route("/api/music/song-art/presets", api_presets_get, methods=["GET"]),
        Route("/api/music/song-art/presets", api_presets_set, methods=["POST"]),
        Route("/api/music/song-art/taste-dna/analyze", api_taste_dna_analyze, methods=["POST"]),
        Route("/api/music/song-art/taste-dna", api_taste_dna_get, methods=["GET"]),
        Route("/api/music/song-art/taste-dna", api_taste_dna_set, methods=["POST"]),
        Route("/api/music/song-art/images/{image_id}/taste", api_image_taste, methods=["POST"]),
        Route("/api/music/song-art/images/{image_id}/defects", api_image_defects, methods=["POST"]),
        Route("/api/music/song-art/images/{image_id}/archive", api_image_archive, methods=["POST"]),
        Route("/api/music/song-art/images/{image_id}/repair", api_image_repair, methods=["POST"]),
        Route("/api/music/song-art/images/{image_id}/delete", api_image_delete, methods=["POST"]),
        Route("/api/music/song-art/images/{image_id}", api_image_delete, methods=["DELETE"]),
        Route("/api/music/song-art/albums/{album_id}/prefs", api_album_prefs_get, methods=["GET"]),
        Route("/api/music/song-art/albums/{album_id}/prefs", api_album_prefs_set, methods=["POST"]),
        Route("/api/music/song-art/albums/{album_id}/fill", api_album_fill, methods=["POST"]),
        Route("/api/music/song-art/{song_id}/deck/search", api_deck_search, methods=["POST"]),
        Route("/api/music/song-art/{song_id}/deck", api_deck_get, methods=["GET"]),
        Route("/api/music/song-art/{song_id}/deck", api_deck_save, methods=["POST"]),
        *music_art_story.build_routes(api_wrap=api_wrap, state=state, json_fn=json_fn, body_fn=body_fn),
        *msa.build_routes(api_wrap=api_wrap, state=state, json_fn=json_fn, body_fn=body_fn),
    ]


domain_registry.register_atelier_song_art_hooks(delete_song_art_image_fn=delete_song_art_image)
