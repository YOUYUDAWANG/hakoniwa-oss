"""曲绘自由画面参数与云端自定义预设（Web 与 iOS 共享单一真源）。

覆盖用户可自由组合并一键存为预设的 7 组核心维度：
- outfit（服装）、socks（袜子）、shoes（鞋子/赤足）、proportion（头身比）、
  framing（景别/是否画全身）、angle（视角）、focus（聚焦重点）。

设计边界：
- 零新表：复用 settings['music.song_art.visual_presets'] 存激活预设、草稿参数与用户自定义预设列表；
- 默认全项 auto：不锁定、不强迫换装或硬凑鞋袜，完全交由分镜与美学 DNA 按歌选最优解；
- 选中非 auto 项时，注入清晰克制的分镜提示，并同步驱动 build_segments 的头身比锚点（避免分镜与生图锚点打架）。
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Sequence
from typing import Any

import asyncpg

from . import music_art_catalog as mac, music_cast_catalog as mcc

PRESETS_SETTINGS_KEY = "music.song_art.visual_presets"
MAX_CUSTOM_PRESETS = 24
_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,40}$")

# 每项格式：(key, label, prompt_directive)
OUTFIT_OPTIONS: tuple[tuple[str, str, str], ...] = (
    ("auto", "自动", ""),
    ("original", "原版立绘", "穿立绘里的原版服装，帽子头饰也照立绘"),
    ("casual", "日常私服", "穿精致可爱的日系少女日常私服（如荷叶领衬衫配高腰背带裙或轻薄连衣裙）"),
    ("sailor", "水手服/制服", "穿清爽挺括的日系水手服或学院风百褶裙制服"),
    ("classic_dress", "轻古典洋装", "穿精致柔和的轻古典蕾丝小洋装或褶边连衣裙"),
    ("knit_skirt", "针织百褶裙", "穿柔软贴身的针织开衫叠穿衬衫与高腰格纹百褶裙"),
    ("lounge", "居家睡裙", "穿软糯松弛的浅色居家棉连衣裙或宽松软针织居家服"),
    ("yukata", "素雅和服/浴衣", "穿清爽素雅的少女浴衣或轻盈日常和风衣装，避免厚重拖沓"),
    ("winter_coat", "冬日大衣", "穿精致短呢斗篷大衣或羊绒大衣配柔和围巾与百褶裙"),
    ("stage", "演出舞台", "穿闪耀灵动的轻盈舞台演出服与精致发饰"),
)

SOCKS_OPTIONS: tuple[tuple[str, str, str], ...] = (
    ("auto", "自动最优", ""),
    ("frill_short", "白花边短袜", "穿精致的白色蕾丝花边短袜"),
    ("white_crew", "白中筒袜", "穿洁净柔白的学院中筒袜"),
    ("overknee", "白色过膝袜", "穿贴合腿型的洁净白色/浅色过膝袜"),
    ("black_tights", "深色连裤袜", "穿细腻半透的深灰或黑色连裤袜"),
    ("loose_socks", "堆堆短袜", "穿柔软微褶的针织堆堆短袜"),
    ("barefoot", "不穿袜", "不穿袜子，露出洁净柔和的裸足与脚踝"),
)

SHOES_OPTIONS: tuple[tuple[str, str, str], ...] = (
    ("auto", "自动最优", ""),
    ("mary_jane", "玛丽珍鞋", "配轻巧圆头玛丽珍鞋"),
    ("loafer", "乐福鞋", "配经典轻便的皮质乐福鞋"),
    ("sneakers", "轻盈球鞋", "配干净轻盈的浅色帆布鞋或板鞋"),
    ("short_boots", "精致短靴", "配贴合脚踝的柔软系带或切尔西短靴"),
    ("plush_slippers", "毛绒拖鞋", "配软糯可爱的浅色居家毛绒拖鞋"),
    ("barefoot", "不穿鞋", "不穿鞋，洁净赤足自然落地、轻踩木地板/榻榻米或水边"),
)

PROPORTION_OPTIONS: tuple[tuple[str, str, str], ...] = (
    ("auto", "自动（约6头身）", ""),
    ("petite_55", "娇小 5.5 头身", "人物呈现娇小软萌的约 5.5 头身少女比例，面庞精致小巧、四肢纤细轻盈"),
    ("balanced_60", "匀称 6 头身", "人物严格保持约 6 头身匀称纤细少女比例，头小肩窄协调"),
    ("slender_65", "修长 6.5 头身", "人物呈现清丽修长的约 6.5 头身纤细少女比例，身姿轻盈优雅"),
)

FRAMING_OPTIONS: tuple[tuple[str, str, str], ...] = (
    ("auto", "自动交替", ""),
    ("full_body", "完整全身", "采用完整全身构图，人物从头到脚完整入画，脚下留出自然地面空间、绝不裁切双足与鞋袜"),
    ("seated_full", "坐姿全身", "采用全身坐姿构图，完整呈现人物坐姿、裙摆与自然落地或轻垂的双腿鞋袜/双足"),
    ("three_quarter", "七分身中景", "采用七分身膝上中景构图，平衡人物神情、上身穿搭与环境空间"),
    ("half_body", "暖光半身", "采用暖光半身中近景构图，突出人物面部灵气、发丝透光与上半身衣领细节"),
    ("closeup", "神情特写", "采用贴近面部的柔和近景特写，细腻刻画清澈眼神、睫毛微光与轻柔表情"),
)

ANGLE_OPTIONS: tuple[tuple[str, str, str], ...] = (
    ("auto", "自动", ""),
    ("eye_level", "平视", "平视自然视角，宛如身旁随手定格的真实生活瞬间"),
    ("high_angle", "微俯拍", "柔和微俯拍视角，带出轻盈少女感与地面/桌面的透气空间层次"),
    ("low_angle", "微仰拍", "轻盈微仰拍视角，让身姿与天空/建筑背景更舒展通透"),
    ("side_profile", "侧面构图", "温柔的四分之三侧面构图，侧逆光勾勒清透轮廓与发丝微光"),
    ("over_shoulder", "轻回眸", "自然放松的轻回眸视角，肩颈顺着转身方向轻转、目光清澈望向镜头侧方"),
)

FOCUS_OPTIONS: tuple[tuple[str, str, str], ...] = (
    ("auto", "自动", ""),
    ("face_eyes", "神情眼神", "视觉焦点优先落在清澈透亮的眼眸、微光发丝与细腻情绪神态上"),
    ("outfit_detail", "穿搭细节", "视觉焦点清晰呈现衣领蕾丝、面料褶皱与整套少女穿搭层次"),
    ("feet_shoes", "鞋袜足部", "视觉焦点放在脚踝与鞋袜：camera 写明低机位贴近脚边、双足与鞋袜在前景清晰对焦并受光，动作设计让脚部自然入镜不被遮挡"),
    ("interaction", "双人互动", "突出人物之间留有空气距离的鲜活眼神交流与日常小照应"),
    ("atmosphere", "空间光影", "突出通透环境光影、前景微虚与画面留白的呼吸感"),
)

REF_MODE_OPTIONS: tuple[tuple[str, str, str], ...] = (
    ("auto", "智能弱参考", ""),
    ("none", "不挂参考图", ""),
    ("high", "全身强还原", ""),
)

DIMENSION_SPEC: tuple[tuple[str, str, tuple[tuple[str, str, str], ...]], ...] = (
    ("outfit", "服装", OUTFIT_OPTIONS),
    ("socks", "袜子", SOCKS_OPTIONS),
    ("shoes", "鞋子", SHOES_OPTIONS),
    ("proportion", "头身比", PROPORTION_OPTIONS),
    ("framing", "景别/全身", FRAMING_OPTIONS),
    ("angle", "视角", ANGLE_OPTIONS),
    ("focus", "聚焦重点", FOCUS_OPTIONS),
    ("ref_mode", "参考图", REF_MODE_OPTIONS),
)

# 面板分三块：穿什么 / 怎么拍 / 身形。「怎么拍」不让人自己凑景别、视角、聚焦三项，而是给几种搭好的镜头
DIMENSION_GROUP: dict[str, str] = {
    "outfit": "wear", "socks": "wear", "shoes": "wear",
    "framing": "shot", "angle": "shot", "focus": "shot",
    "proportion": "body", "ref_mode": "body",
}

# 每种镜头 = 景别 × 视角 × 聚焦 的一组搭配（2026-12-08 用户「按这个方向重做」）；16:10 横幅里全身人物本来就小，
# 所以要聚焦脚部的镜头不再同时要求「从头到脚完整入画」
SHOT_PRESETS: tuple[tuple[str, str, dict[str, str]], ...] = (
    ("auto", "按歌", {"framing": "auto", "angle": "auto", "focus": "auto"}),
    ("full_level", "全身平视", {"framing": "full_body", "angle": "eye_level", "focus": "outfit_detail"}),
    ("seated_high", "坐姿俯拍", {"framing": "seated_full", "angle": "high_angle", "focus": "auto"}),
    ("feet_low", "脚边低机位", {"framing": "auto", "angle": "auto", "focus": "feet_shoes"}),
    ("knee_mid", "七分身", {"framing": "three_quarter", "angle": "eye_level", "focus": "auto"}),
    ("half_warm", "暖光半身", {"framing": "half_body", "angle": "auto", "focus": "face_eyes"}),
    ("glance_close", "回眸特写", {"framing": "closeup", "angle": "over_shoulder", "focus": "face_eyes"}),
    ("wide_air", "远景留白", {"framing": "auto", "angle": "auto", "focus": "atmosphere"}),
)
MAX_NOTE_CHARS = 80

_OPTION_MAP: dict[str, dict[str, tuple[str, str]]] = {
    field: {k: (lbl, desc) for k, lbl, desc in opts}
    for field, _, opts in DIMENSION_SPEC
}

DEFAULT_PARAMS: dict[str, str] = {field: "auto" for field, _, _ in DIMENSION_SPEC}

BUILTIN_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "id": "preset_auto",
        "name": "默认自动",
        "builtin": True,
        "params": dict(DEFAULT_PARAMS),
    },
    {
        "id": "preset_casual_mj",
        "name": "私服全身 · 花边袜玛丽珍",
        "builtin": True,
        "params": {
            "outfit": "casual",
            "socks": "frill_short",
            "shoes": "mary_jane",
            "proportion": "balanced_60",
            "framing": "full_body",
            "angle": "eye_level",
            "focus": "outfit_detail",
        },
    },
    {
        "id": "preset_lounge_bare",
        "name": "居家赤足 · 暖光坐姿",
        "builtin": True,
        "params": {
            "outfit": "lounge",
            "socks": "barefoot",
            "shoes": "barefoot",
            "proportion": "balanced_60",
            "framing": "seated_full",
            "angle": "high_angle",
            "focus": "auto",
        },
    },
    {
        "id": "preset_classic_tights",
        "name": "轻古典洋装 · 深色连裤袜",
        "builtin": True,
        "params": {
            "outfit": "classic_dress",
            "socks": "black_tights",
            "shoes": "mary_jane",
            "proportion": "slender_65",
            "framing": "full_body",
            "angle": "eye_level",
            "focus": "outfit_detail",
        },
    },
    {
        "id": "preset_closeup_mood",
        "name": "暖光半身 · 眼神情绪",
        "builtin": True,
        "params": {
            "outfit": "auto",
            "socks": "auto",
            "shoes": "auto",
            "proportion": "auto",
            "framing": "half_body",
            "angle": "auto",
            "focus": "face_eyes",
        },
    },
)
_BUILTIN_MAP: dict[str, dict[str, Any]] = {p["id"]: p for p in BUILTIN_PRESETS}


def normalize_params(raw: Any) -> dict[str, str]:
    out = dict(DEFAULT_PARAMS)
    if not isinstance(raw, dict):
        return out
    for field, allowed in _OPTION_MAP.items():
        val = str(raw.get(field) or "auto").strip().lower()
        if val in allowed:
            out[field] = val
    return out


def merge_params(base: dict[str, str] | None, override: Any) -> dict[str, str]:
    merged = normalize_params(base)
    if not isinstance(override, dict):
        return merged
    for field, allowed in _OPTION_MAP.items():
        if field in override:
            val = str(override.get(field) or "auto").strip().lower()
            if val in allowed:
                merged[field] = val
    return merged


def is_all_auto(params: dict[str, str]) -> bool:
    return all(params.get(field, "auto") == "auto" for field in DEFAULT_PARAMS)


def params_summary(params: dict[str, str], *, preset_name: str = "") -> str:
    clean = normalize_params(params)
    if preset_name and preset_name != "默认自动":
        return preset_name
    labels = [
        _OPTION_MAP[field][clean[field]][0]
        for field, _, _ in DIMENSION_SPEC
        if clean[field] != "auto"
    ]
    if not labels:
        return "默认自动"
    if len(labels) <= 3:
        return " · ".join(labels)
    return " · ".join(labels[:3]) + f" +{len(labels) - 3}"


def catalog_payload() -> list[dict[str, Any]]:
    return [
        {
            "key": field,
            "label": title,
            "group": DIMENSION_GROUP[field],
            "options": [{"key": k, "label": lbl} for k, lbl, _ in opts],
        }
        for field, title, opts in DIMENSION_SPEC
    ]


def shots_payload() -> list[dict[str, Any]]:
    return [{"key": k, "label": lbl, "params": dict(p)} for k, lbl, p in SHOT_PRESETS]


def clean_note(raw: Any) -> str:
    return " ".join(str(raw or "").split())[:MAX_NOTE_CHARS]

def normalize_look_snapshot(raw: object) -> dict[str, Any]:
    """Accept a single draw's look without changing the active preset."""
    if not isinstance(raw, dict) or not isinstance(raw.get("params"), dict) or not isinstance(raw.get("note", ""), str):
        raise ValueError("本次造型参数无效")
    return {"params": normalize_params(raw["params"]), "note": clean_note(raw.get("note"))}


def compact_look_record(params: Any, note: Any = "") -> dict[str, str]:
    """Persist only non-auto look choices and optional note into atelier_versions.params['look']."""
    rec = {
        k: v for k, v in (params.items() if isinstance(params, dict) else ())
        if isinstance(v, str) and v and v != "auto"
    }
    clean = str(note or "").strip()
    if clean:
        rec["note"] = clean
    return rec


def _clean_custom_list(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        pid = str(item.get("id") or "").strip()
        if not pid or pid in _BUILTIN_MAP or not _ID_RE.fullmatch(pid) or pid in seen:
            continue
        name = " ".join(str(item.get("name") or "").split())[:24]
        if not name:
            continue
        seen.add(pid)
        out.append({
            "id": pid, "name": name, "builtin": False,
            "params": normalize_params(item.get("params")), "note": clean_note(item.get("note")),
        })
        if len(out) >= MAX_CUSTOM_PRESETS:
            break
    return out


def _default_state() -> dict[str, Any]:
    return {
        "active_id": "preset_auto",
        "draft": dict(DEFAULT_PARAMS),
        "draft_note": "",
        "based_on": "",
        "custom": [],
    }


def _clean_state(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return _default_state()
    custom = _clean_custom_list(raw.get("custom"))
    custom_map = {p["id"]: p for p in custom}
    active_id = str(raw.get("active_id") or "").strip()
    draft = normalize_params(raw.get("draft"))
    draft_note = clean_note(raw.get("draft_note"))
    if active_id not in _BUILTIN_MAP and active_id not in custom_map and active_id != "custom_draft":
        active_id = "preset_auto" if is_all_auto(draft) and not draft_note else "custom_draft"
    based_on = str(raw.get("based_on") or "").strip()
    if based_on not in custom_map:
        based_on = ""
    return {"active_id": active_id, "draft": draft, "draft_note": draft_note, "based_on": based_on, "custom": custom}


def resolve_effective(state: dict[str, Any]) -> tuple[dict[str, str], str, str]:
    """返回当前生效的（参数, 预设名, 一句补充）。"""
    aid = str(state.get("active_id") or "preset_auto")
    if aid in _BUILTIN_MAP:
        bp = _BUILTIN_MAP[aid]
        return normalize_params(bp["params"]), str(bp["name"]), ""
    for cp in state.get("custom") or []:
        if cp.get("id") == aid:
            return normalize_params(cp.get("params")), str(cp.get("name") or ""), clean_note(cp.get("note"))
    draft = normalize_params(state.get("draft"))
    note = clean_note(state.get("draft_note"))
    return draft, ("默认自动" if is_all_auto(draft) and not note else ""), note


async def load_presets_state(conn: asyncpg.Connection) -> dict[str, Any]:
    raw = await conn.fetchval("SELECT value FROM settings WHERE key = $1", PRESETS_SETTINGS_KEY)
    if not raw:
        return _default_state()
    try:
        return _clean_state(json.loads(str(raw)))
    except ValueError:
        return _default_state()


async def _write_state(conn: asyncpg.Connection, state: dict[str, Any], *, who: str = "owner") -> dict[str, Any]:
    clean = _clean_state(state)
    actor = str(who or "owner").strip() or "owner"
    await conn.execute(
        """INSERT INTO settings (key, value, updated_at, updated_by) VALUES ($1, $2, now(), $3)
           ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now(), updated_by = EXCLUDED.updated_by""",
        PRESETS_SETTINGS_KEY,
        json.dumps(clean, ensure_ascii=False),
        actor,
    )
    return clean


async def active_look(conn: asyncpg.Connection) -> tuple[dict[str, str], str]:
    """当前造型：（参数, 一句补充）。"""
    state = await load_presets_state(conn)
    params, _, note = resolve_effective(state)
    return params, note


def format_api_response(state: dict[str, Any]) -> dict[str, Any]:
    eff, active_name, note = resolve_effective(state)
    return {
        "ok": True,
        "catalog": catalog_payload(),
        "shots": shots_payload(),
        "builtins": [dict(p, note="") for p in BUILTIN_PRESETS],
        "state": state,
        "effective_params": eff,
        "effective_note": note,
        "active_name": active_name or params_summary(eff),
        "summary": params_summary(eff, preset_name=active_name),
    }


async def mutate_presets(conn: asyncpg.Connection, body: dict[str, Any], *, who: str = "owner") -> dict[str, Any]:
    """支持四种清晰操作：select（切换预设）、update_draft（改当前参数）、save_custom（存/改自定义预设）、delete_custom（删自定义预设）。"""
    if not isinstance(body, dict):
        raise ValueError("参数无效")
    state = await load_presets_state(conn)
    action = str(body.get("action") or "").strip().lower()

    if action == "select":
        pid = str(body.get("preset_id") or body.get("active_id") or "preset_auto").strip()
        if pid in _BUILTIN_MAP:
            state["active_id"] = pid
            state["draft"] = normalize_params(_BUILTIN_MAP[pid]["params"])
            state["draft_note"] = ""
            state["based_on"] = ""
        elif any(cp["id"] == pid for cp in state["custom"]):
            hit = next(cp for cp in state["custom"] if cp["id"] == pid)
            state["active_id"] = pid
            state["draft"] = normalize_params(hit["params"])
            state["draft_note"] = clean_note(hit.get("note"))
            state["based_on"] = pid
        elif pid == "custom_draft":
            state["active_id"] = "custom_draft"
            if isinstance(body.get("params"), dict):
                state["draft"] = normalize_params(body["params"])
        else:
            raise ValueError("找不到这个画面预设")
    elif action == "save_custom":
        name = " ".join(str(body.get("name") or "").split())[:24]
        if not name:
            raise ValueError("请先给这套预设起个名字")
        params = normalize_params(body.get("params") if isinstance(body.get("params"), dict) else state["draft"])
        note = clean_note(body["note"]) if "note" in body else clean_note(state.get("draft_note"))
        raw_id = str(body.get("preset_id") or "").strip()
        custom = list(state["custom"])
        if raw_id and any(cp["id"] == raw_id for cp in custom):
            for cp in custom:
                if cp["id"] == raw_id:
                    cp["name"] = name
                    cp["params"] = params
                    cp["note"] = note
            saved_id = raw_id
        else:
            if len(custom) >= MAX_CUSTOM_PRESETS:
                raise ValueError(f"自定义预设最多保存 {MAX_CUSTOM_PRESETS} 套，先删掉不常用的再存")
            saved_id = "u_" + uuid.uuid4().hex[:10]
            custom.append({"id": saved_id, "name": name, "builtin": False, "params": params, "note": note})
        state["custom"] = custom
        state["active_id"] = saved_id
        state["draft"] = params
        state["draft_note"] = note
        state["based_on"] = saved_id
    elif action == "delete_custom":
        pid = str(body.get("preset_id") or "").strip()
        before = len(state["custom"])
        state["custom"] = [cp for cp in state["custom"] if cp["id"] != pid]
        if len(state["custom"]) == before:
            raise ValueError("找不到要删除的自定义预设")
        if state["active_id"] == pid:
            state["active_id"] = "preset_auto"
            state["draft"] = dict(DEFAULT_PARAMS)
            state["draft_note"] = ""
    else:
        # update_draft（默认动作）：直接更新当前自定义参数并生效
        # 改的是哪套就记住哪套，面板上可以「存回」它
        prev = str(state.get("active_id") or "")
        if any(cp["id"] == prev for cp in state["custom"]):
            state["based_on"] = prev
        raw_params = body.get("params") if isinstance(body.get("params"), dict) else body
        draft = merge_params(state["draft"], raw_params)
        if "note" in body:
            state["draft_note"] = clean_note(body.get("note"))
        state["draft"] = draft
        state["active_id"] = "preset_auto" if is_all_auto(draft) and not state.get("draft_note") else "custom_draft"

    saved = await _write_state(conn, state, who=who)
    return format_api_response(saved)


def _feet_bits(socks: str, shoes: str) -> list[str]:
    """袜子 × 鞋子：「不穿鞋」配上袜子就是只穿袜子，不再同时说「穿堆堆袜」和「赤足」。"""
    if shoes == "barefoot":
        if socks in ("auto", "barefoot"):
            return ["光脚不穿鞋袜，洁净赤足与脚踝自然落地、轻踩木地板/榻榻米或水边"]
        return [_OPTION_MAP["socks"][socks][1] + "，不穿鞋，只穿着袜子自然踩在地上"]
    bits = []
    if socks != "auto":
        bits.append(_OPTION_MAP["socks"][socks][1])
    if shoes != "auto":
        bits.append(_OPTION_MAP["shoes"][shoes][1])
    return bits


def build_preset_prompt(params: dict[str, str] | None, note: str = "") -> str:
    """穿什么、身形和一句补充合成分镜指令；镜头另见 build_shot_directive。全 auto 且无补充时返回空串。"""
    clean = normalize_params(params)
    bits: list[str] = []
    if clean["outfit"] != "auto":
        bits.append(_OPTION_MAP["outfit"][clean["outfit"]][1])
    bits += _feet_bits(clean["socks"], clean["shoes"])
    if clean["proportion"] != "auto":
        bits.append(_OPTION_MAP["proportion"][clean["proportion"]][1])
    extra = clean_note(note)
    if extra:
        bits.append("另外：" + extra)
    if not bits:
        return ""
    return "用户选定的造型（务必落实到画面中，未指定项按歌自由发挥）：" + "；".join(bits) + "。"


# 聚焦重点的镜头写法。2026-12-08 先试过在生图那一步才补上这句，用户看了说
# 「还是得在分镜设计的时候就穿进去 不然画面很不协调」：分镜照自己的构图想好再被硬加焦点，前后打架。
# 所以它只进分镜（含整批先想点子那一步），作为必须围绕它设计的镜头条件
_FOCUS_LENS_ZH: dict[str, str] = {
    "face_eyes": "镜头焦点：清晰对焦在眼眸与神情，背景柔和虚化。",
    "outfit_detail": "镜头焦点：整套穿搭的面料、褶皱与蕾丝细节清晰受光，是画面第一视觉重心。",
    "feet_shoes": (
        "镜头焦点：画面第一视觉重心是脚踝与鞋袜。低机位贴近脚边，双足与鞋袜放在前景、占画面下部显著位置，"
        "清晰对焦并受光，鞋袜质感细腻；上半身与背景可轻微虚化，双足完整不被裁切或遮挡。"
    ),
    "interaction": "镜头焦点：落在人物之间的眼神交流与互动动作上。",
    "atmosphere": "镜头焦点：环境光影与空间留白是主角，人物不必占满画面。",
}


def build_shot_directive(params: dict[str, str] | None) -> str:
    """用户选了镜头时，给分镜的硬性镜头条件；全按歌时返回空串。"""
    clean = normalize_params(params)
    bits = [_OPTION_MAP[f][clean[f]][1] for f in ("framing", "angle") if clean[f] != "auto"]
    if clean["focus"] != "auto":
        bits.append(_FOCUS_LENS_ZH.get(clean["focus"]) or _OPTION_MAP["focus"][clean["focus"]][1])
    if not bits:
        return ""
    return (
        "用户指定的镜头（硬性要求，先定镜头再想画面：构图、人物姿势和动作、场景布置都围绕它设计，camera 字段写明这个机位和焦点；"
        "一次画几张时内容可以各不相同，但每张都按这个镜头）：" + "；".join(b.rstrip("。") for b in bits) + "。"
    )


def proportion_anchor_zh(
    proportion_key: str = "", *, slender: bool = False, role_names: Sequence[str] = (),
) -> str:
    """返回与用户选定头身比完全一致的生图比例锚点；auto 按出场角色体型分级（小孩约 5.2 头身 / 普通少女约 6 头身 / 同框身高差）。"""
    key = str(proportion_key or "auto").strip().lower()
    if key == "petite_55":
        return (
            "精致小脸、约 5.5 头身娇小软萌少女比例，头肩协调，纯 2D 手绘结构，手足自然。"
            if slender
            else "人物精致小脸、约 5.5 头身娇小软萌少女比例，头肩协调，纯 2D 手绘结构，姿态与手足自然。"
        )
    if key == "slender_65":
        return (
            "精致小脸、约 6.5 头身修长轻盈少女比例（華奢なシルエット），头小窄肩，纯 2D 手绘结构，手足自然。"
            if slender
            else "人物精致小脸、约 6.5 头身修长轻盈少女比例，头小、肩宽协调，纯 2D 手绘结构，姿态与手足自然。"
        )
    base = mac.SLENDER_ZH if slender else mac.ANIME_PROPORTION_ZH
    if not slender and key in ("", "auto") and role_names:
        return mcc.auto_proportion_anchor_zh(role_names, base)
    return base


def nijika_cast_proportion_zh(role_names: Sequence[str] = ()) -> str:
    if any(str(r or "").strip() in mcc.PETITE_ROLES for r in role_names):
        return "同框角色面庞清秀圆润，头身比贴合原本娇小体型设定（娇小角色约 5.2 头身、普通少女约 6 头身）。"
    return "同框角色精致小脸、约 6 头身，头小、肩宽协调。"


def resolve_ref_execution(
    ref_mode: str = "auto",
    *,
    outfit_key: str = "auto",
    board_subject: str = "",
    has_refs: bool = False,
    only_dynamic_web_refs: bool = False,
) -> tuple[bool, dict[str, str]]:
    """按三档参考图模式裁定（是否挂载参考图, 画桌参考参数）：
    - none（不挂参考图）：纯文生图，画风笔触融合度与构图自由度最高；
    - high（全身强还原）：挂完整全身参考图 + input_fidelity='high'；
    - auto（智能弱参考，默认）：选「原版立绘」或分镜写明穿立绘原版服装时挂全身 high（动态外链除外），
      其余日常/跨季换装自动走头肩五官裁切（ref_crop='head'）+ input_fidelity='low'，兼顾角色辨识度与插画一体感。
    """
    mode = str(ref_mode or "auto").strip().lower()
    if mode == "none":
        return False, {}
    if not has_refs:
        return True, {}
    if mode == "high":
        return True, {"input_fidelity": "high"}
    subj = str(board_subject or "")
    wants_original = str(outfit_key or "auto").strip().lower() == "original" or "原版服装" in subj or "原版立绘" in subj
    if wants_original:
        return True, {"input_fidelity": "low" if only_dynamic_web_refs else "high"}
    return True, {"input_fidelity": "low", "ref_crop": "head"}
