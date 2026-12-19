"""曲绘画法与画风独立。沿用订单占位和画桌版本，不用读设置的次数计数。"""
from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

from . import music_cast_catalog as mcc
from .music_art_ideas import ART_FORMS, DIRECT_BOARD_MAX, GRAPHIC_FORMS, BoardError, visual_direction

KEY = "music.song_art.form_rotation"
DEFAULT = {"enabled": False, "pool": ["cinema", "time", "detail", "shadow"], "stars": ["cinema", "time"]}
NAMES = {k: v.split("。")[0] or "经典插画" for k, v in ART_FORMS.items()}
FREE = [k for k in ART_FORMS if k not in ("classic", "interpret", *GRAPHIC_FORMS)]


def normalize(raw):
    if not isinstance(raw, dict) or type(raw.get("enabled")) is not bool:
        raise ValueError("轮换设置无效")
    pool, stars = raw.get("pool"), raw.get("stars")
    if not isinstance(pool, list) or not pool or any(type(k) is not str or k not in ART_FORMS or k == "interpret" for k in pool):
        raise ValueError("请至少选一种可轮换的画法")
    if not isinstance(stars, list) or any(k not in pool for k in stars):
        raise ValueError("常画项必须在轮换里")
    return dict(enabled=raw["enabled"], pool=list(dict.fromkeys(pool)), stars=list(dict.fromkeys(stars)))


def read(value):
    try:
        return normalize(json.loads(value or "{}"))
    except (ValueError, TypeError):
        return normalize(DEFAULT)


def resolve(prefs, intent, *, specific=False):
    intent = intent if isinstance(intent, dict) else {}
    key = intent.get("art_form", prefs["art_form"])
    if not isinstance(key, str) or key not in ART_FORMS:
        raise ValueError("不认识的曲绘模式")
    config = normalize(intent.get("form_rotation", prefs.get("form_rotation", DEFAULT)))
    if specific or ("art_form" in intent and "form_rotation" not in intent):
        config["enabled"] = False
    prefs.update(art_form="classic" if specific else key, form_rotation=config)


def order(config, history, own, count):
    """历史由近及远。每批先覆盖可用项，同一张抽卡只占一次。"""
    pool, stars = config["pool"], config["stars"]
    history = [k for k in history if k in pool]
    out = []
    for _ in range(count):
        recent = out[::-1] + history
        used = set(out[len(out) // len(pool) * len(pool):])
        last = out[-1] if out else own
        since = recent[:next((i for i, k in enumerate(recent) if k not in stars), len(recent))]
        prefer = set(pool) - set(stars) if set(stars) <= set(since) else set(stars)
        def score(k):
            age = recent.index(k) if k in recent else len(recent)
            return (k in used, k == last, k in recent[:1], k not in prefer, -age)
        out.append(min(pool, key=score))
    return out


async def reserve(conn, prefs, song, n, mode, offset=0, *, tickets=()):
    cfg = prefs.get("form_rotation", DEFAULT)
    if not cfg["enabled"]:
        return
    # 调用方已在 _LOCK_KEY 事务中。画桌同一版本可能多次重试，只读一次，失败和取消不占位。
    if not offset:
        rows = await conn.fetch("""
            SELECT v.params->'composition' AS plan FROM atelier_versions v
            WHERE v.params->'composition'->>'strategy'='rotate'
              AND (EXISTS (SELECT 1 FROM atelier_images i WHERE i.version_id=v.id AND i.role='result')
                OR EXISTS (SELECT 1 FROM atelier_jobs j WHERE j.version_id=v.id AND j.state IN ('queued','running','awaiting')))
            ORDER BY v.id DESC LIMIT 96""")
        pending = await conn.fetch("""
            SELECT song_id,cast_plan->'form_plan' AS plan FROM music_song_art a
            WHERE status='pending' AND cast_plan ? 'form_plan' AND created_at > now()-interval '15 minutes'
              AND NOT EXISTS(SELECT FROM atelier_versions v WHERE v.work_id=a.atelier_work_id
                  AND v.params->'composition'->>'id'=a.cast_plan->'form_plan'->'ids'->>0)
            ORDER BY created_at DESC""")
        turns = {r["plan"]["id"]: (r["plan"]["song"], r["plan"]["form"]) for r in rows}
        # 同一变体可连续追加，数据库的单曲占位只保留最后一单。补上仍在分镜的前几单。
        pending = list(pending) + [t for t in reversed(list(tickets)) if t.get("plan")]
        future = {tid: (r["song_id"], key) for r in pending
                  for key, tid in reversed(list(zip(r["plan"]["keys"], r["plan"]["ids"]))) if tid not in turns}
        recent = list(future.values()) + list(turns.values())
        prefs["_history"] = ([k for _, k in recent], next((k for sid, k in recent if sid == song), ""))
    keys = order(cfg, *prefs["_history"], offset + (1 if mode == "same" else n))[offset:]
    prefs["form_plan"] = dict(config=cfg, keys=keys, ids=[uuid4().hex for _ in keys])


def slot(prefs, i=0):
    plan = prefs.get("form_plan")
    if plan:
        key = plan["keys"][i]
        pool = plan["config"]["pool"]
        return dict(key=key, pool=pool, strategy="rotate", id=plan["ids"][i])
    key = prefs.get("art_form", "classic")
    return dict(key=key, pool=FREE if key == "interpret" else [key],
                strategy="interpret" if key == "interpret" else "fixed")


def fit(turn, material, subject):
    if subject == "scenery" or not (material.get("framing") in ("full_body", "seated_full") or material.get("ref_mode") == "high"):
        return turn
    pool = [k for k in turn["pool"] if k != "detail"]
    if not pool:
        raise BoardError("物件特写和全身要求冲突，请换一种画法或放宽景别与参考强度")
    if turn["key"] == "interpret":
        return dict(turn, pool=pool)
    return dict(turn, pool=pool, key=turn["key"] if turn["key"] in pool else pool[0])


def available(turn):
    key = turn["key"]
    return [key] if key in GRAPHIC_FORMS else turn["pool"]


def options(turn, *, describe=True):
    key, pool = turn["key"], available(turn)
    if pool == ["classic"]:
        return ""
    if key == "interpret":
        rule = "随歌选最合适的一项。"
    elif len(pool) > 1:
        rule = f"优先 {key}，与歌曲或阵容冲突才改选表内另一项，并写明原因。"
    else:
        rule = f"仅限 {key}。"
    if not describe:
        return rule + ("可选 " + "、".join(pool) if len(pool) > 1 else "")
    return rule + "可用画法编号 " + " ".join(k + "=" + (ART_FORMS[k] or "经典插画") for k in pool)


def batch_material(material, turns):
    keys = {t["key"] for t in turns}
    menu = list(dict.fromkeys(k for t in turns for k in available(t)))
    material.update(form_keys=menu, form_turns=turns, direct_batch=len(turns) <= DIRECT_BOARD_MAX,
                    art_form=menu[0] if len(menu) == 1 else "interpret")
    return keys


def material_for(material: dict[str, Any], prefs, deck):
    turn = fit(slot(prefs), material, prefs["subject"])
    if turn["pool"] == ["classic"]:
        return
    material["art_form"] = "interpret" if len(turn["pool"]) > 1 else turn["key"]
    material["form_options"] = options(turn)
    material["form_turns"] = [turn]
    if subject_for(prefs["subject"], deck, turn["key"]) == "open":
        material["open_subject"] = "1"
        material["ref_mode"] = "none"


def _checked_form(turn, result):
    key = result.get("form") or turn["key"]
    if turn["strategy"] == "rotate":
        if key not in turn["pool"]:
            raise BoardError("分镜未采用勾选的画法")
        if key != turn["key"] and not result.get("skip"):
            raise BoardError("改换画法需在 skip 里说明冲突原因")
    return key if key in turn["pool"] else turn["key"]


def check_rotation(parse, material):
    """在分镜纠错机会和并发避重登记之前校验，别等整批入队才发现换错画法。"""
    turns = (material or {}).get("form_turns", ())
    if not any(t["strategy"] == "rotate" for t in turns):
        return parse

    def checked(raw):
        plan = parse(raw)
        for i, (turn, result) in enumerate(zip(turns, plan.get("ideas", [plan]), strict=True), 1):
            try:
                _checked_form(turn, result)
            except BoardError as exc:
                raise BoardError(f"第 {i} 幅优先 {turn['key']}，{exc}") from exc
        return plan

    return checked


def finish(turn, result, song):
    return dict(strategy=turn["strategy"], form=_checked_form(turn, result), song=song, id=turn.get("id", ""))


def reprise(subject, picked, mixed):
    if subject == "nijika":
        return dict(subject="cast", cast={"kessoku": [mcc.NIJIKA.ja]}, castCount="all")
    if picked:
        return dict(subject="cast", cast={subject: [r.ja for r in picked]}, castCount="all")
    if mixed:
        cast = {}
        for work, role in mixed:
            key = next((k for k, w in mcc.CAST_CATALOG.items() if w is work), None)
            if key:
                cast.setdefault(key, []).append(role.ja)
        if cast:
            return dict(subject="mix", cast=cast, castCount="all")
    return dict(subject="song" if subject == "open" else subject, cast={}, castCount="auto")


def image_context(params, variant):
    # 旧图的名单只在再次创作时按当前目录取交集，原始版本及评分保持原样。
    if isinstance(params, str):
        try:
            params = json.loads(params)
        except ValueError:
            params = None
    if isinstance(params, dict):
        plan = params.get("composition")
        old = plan.get("reprise") if isinstance(plan, dict) else None
        if params.get("idea_cast"):
            old = dict(subject="mix", cast=params["idea_cast"], castCount="all")
        if isinstance(old, dict) and old.get("cast"):
            cast = mcc.normalize_cast(old["cast"])
            if not cast:
                return {"unavailable": True}
            return dict(old, cast=cast)
        if isinstance(plan, dict):
            return old
    head = variant.partition("-")[0]
    if head in ("song", "scenery", "character", "nijika_cast"):
        return reprise(head, None, None)
    if head in mcc.CAST_CATALOG:
        return dict(subject="cast", cast={head: None}, castCount="auto")
    return None


def label(params):
    if isinstance(params, str):
        try:
            params = json.loads(params)
        except ValueError:
            return ""
    plan = params.get("composition") if isinstance(params, dict) else None
    if not isinstance(plan, dict) or plan.get("form") not in NAMES:
        return ""
    return {"rotate": "轮换 → ", "interpret": "随歌 → "}.get(plan.get("strategy"), "") + NAMES[plan["form"]]


def subject_for(subject, deck, form):
    return "open" if subject == "song" and not deck and form != "classic" else subject


def expand(material, form, subject, shot=None):
    result = dict(material, art_form=form, form_options="")
    if shot and shot.get("scene"):
        result["committed_scene"] = shot["scene"]
    elif form != "classic" and (direction := visual_direction(shot or {})):
        result["form_options"] = "沿用本张已选的画面形式、主角与构图扩写：" + direction
    result.pop("open_subject", None)
    if subject == "open":
        result.update(open_subject="1", ref_mode="none")
    return result


async def duplicate(conn, song, token, tickets):
    if any(t.get("client_token") == token and t.get("song_id") == song for t in tickets.values()):
        return True
    return await conn.fetchval("""
        SELECT EXISTS(SELECT FROM music_song_art a WHERE song_id=$1 AND
            (status='pending' AND cast_plan->>'draw_token'=$2 OR EXISTS(
                SELECT FROM atelier_versions v JOIN atelier_jobs j ON j.version_id=v.id
                WHERE v.work_id=a.atelier_work_id AND j.client_token=$2
                  AND (j.state IN ('queued','running','awaiting') OR EXISTS(
                     SELECT FROM atelier_images i WHERE i.version_id=v.id AND i.role='result')))))""", song, token)
