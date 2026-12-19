"""短期听感：暂时听腻了、还想继续听。

和红心、和 music_avoid（以后少放 / 外站拉黑）分开。
这里只按时间衰减一个排序加减分，不改长期喜爱，不碰收藏，普通切歌也不进这里。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from . import music_match

COOL = "cool"
MORE = "more"
KINDS = (COOL, MORE)

# 14–21 天区间的中点。线性衰减到 0，到期当没这回事。
COOL_SPAN_DAYS = 18.0
# 接下来几拍，按小时收回，不写成永久喜欢。
MORE_SPAN_HOURS = 6.0

COOL_PENALTY = 0.85
MORE_SONG = 0.40
MORE_ARTIST = 0.16


def _aware(now: datetime) -> datetime:
    if now.tzinfo is None:
        raise ValueError("now 必须带时区")
    return now.astimezone(timezone.utc)


def remaining(kind: str, created_at: datetime, now: datetime) -> float:
    """1 是刚点下，0 是已经恢复。过了跨度就是 0，不留尾巴。"""
    if kind not in KINDS:
        return 0.0
    start = _aware(created_at)
    ref = _aware(now)
    elapsed = (ref - start).total_seconds()
    if elapsed < 0:
        elapsed = 0.0
    span = (COOL_SPAN_DAYS * 86400.0) if kind == COOL else (MORE_SPAN_HOURS * 3600.0)
    if elapsed >= span:
        return 0.0
    return 1.0 - elapsed / span


def rank_delta(song: dict[str, Any], moments: list[dict[str, Any]] | None) -> float:
    """只动这一次的排序分。听腻了只压这一首；还想听则这首抬一档，同歌手再轻抬一档。"""
    if not moments:
        return 0.0
    sid = str(song.get("id") or "")
    _, performer = music_match.split_title(song.get("title") or "", song.get("artist") or "")
    aks = set(music_match.artist_keys(performer))
    cool = 0.0
    more_song = 0.0
    more_artist = 0.0
    for moment in moments:
        rem = float(moment.get("remaining") or 0.0)
        if rem <= 0:
            continue
        same = bool(sid) and sid == str(moment.get("song_id") or "")
        kind = moment.get("kind")
        if kind == COOL and same:
            cool = max(cool, rem)
        elif kind == MORE:
            if same:
                more_song = max(more_song, rem)
            elif aks:
                other = set(music_match.artist_keys(moment.get("artist") or ""))
                if other and aks & other:
                    more_artist = max(more_artist, rem)
    return (-COOL_PENALTY * cool) + (MORE_SONG * more_song) + (MORE_ARTIST * more_artist)


async def set_moment(conn: Any, owner: str, song_id: str, kind: str, *, title: str = "", artist: str = "", now: datetime) -> None:
    """kind 为 off 时清掉这首的短期状态。cool / more 互相覆盖，衰减从这一下重新算。"""
    if kind == "off":
        await conn.execute("DELETE FROM music_moment WHERE owner=$1 AND song_id=$2", owner, song_id)
        return
    if kind not in KINDS:
        raise ValueError("kind 只能是 cool、more 或 off")
    await conn.execute(
        """INSERT INTO music_moment(owner, song_id, kind, title, artist, created_at)
           VALUES ($1, $2, $3, $4, $5, $6)
           ON CONFLICT (owner, song_id) DO UPDATE
             SET kind=EXCLUDED.kind, title=EXCLUDED.title, artist=EXCLUDED.artist, created_at=EXCLUDED.created_at""",
        owner, song_id, kind, (title or "")[:300], (artist or "")[:300], _aware(now),
    )


async def active(conn: Any, owner: str, now: datetime) -> list[dict[str, Any]]:
    """还没衰减完的短期状态。到期的顺手删掉，表里不留已恢复的行。"""
    ref = _aware(now)
    rows = await conn.fetch(
        "SELECT song_id, kind, title, artist, created_at FROM music_moment WHERE owner=$1",
        owner,
    )
    live: list[dict[str, Any]] = []
    dead: list[str] = []
    for row in rows:
        rem = remaining(row["kind"], row["created_at"], ref)
        if rem <= 0:
            dead.append(row["song_id"])
            continue
        live.append({
            "song_id": row["song_id"],
            "kind": row["kind"],
            "title": row["title"],
            "artist": row["artist"],
            "remaining": round(rem, 4),
            "created_at": row["created_at"].astimezone(timezone.utc).isoformat(),
        })
    if dead:
        await conn.execute(
            "DELETE FROM music_moment WHERE owner=$1 AND song_id = ANY($2::text[])",
            owner, dead,
        )
    live.sort(key=lambda m: (m["kind"], m["song_id"]))
    return live
