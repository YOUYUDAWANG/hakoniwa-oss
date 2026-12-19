"""曲绘图片与队列的只读展示；不负责生成、选角或存储。"""

from __future__ import annotations

import json
from typing import Any

import asyncpg

from . import atelier, music_art_forms, music_art_presets as art_presets, music_cast_catalog as mcc
from .music_art_catalog import (
    ALL_STYLE_CATALOG, BOUND_PREFIX, DEFAULT_FIXED, art_orientation,
    extract_version_style_key, subject_label, variant_label,
)

_LOOK_OPTION_LABELS: dict[str, dict[str, str]] = {
    field: {k: lbl for k, lbl, _ in opts}
    for field, _, opts in art_presets.DIMENSION_SPEC
}
_POSTPROCESS_LABELS: dict[str, str] = {
    "film": "胶片颗粒",
}


def _parse_version_params(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


def _format_cast_summary(cast_map: Any) -> str:
    if not isinstance(cast_map, dict) or not cast_map:
        return ""
    parts: list[str] = []
    for work_key, members in cast_map.items():
        work = mcc.CAST_CATALOG.get(str(work_key))
        work_name = (work.label or work.short or work.ja) if work else str(work_key)
        if isinstance(members, list) and members:
            names = "、".join(str(m) for m in members if str(m).strip())
            if names:
                parts.append(f"{work_name} · {names}")
                continue
        if work_name:
            parts.append(work_name)
    return "；".join(parts)


def build_creation_params(
    version_params: Any,
    *,
    variant: str = "",
    style_label: str = "",
    form_label: str = "",
    width: int = 0,
    height: int = 0,
    orientation: str = "",
    idea_cast: dict[str, list[str]] | None = None,
    reprise: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    """从曲绘版本参数组装可供各端直接展示的创作参数清单（单一真源）。"""
    vparams = _parse_version_params(version_params)
    items: list[dict[str, str]] = []

    if form_label:
        items.append({"key": "form", "label": "曲绘模式", "value": form_label})
    if style_label:
        items.append({"key": "style", "label": "画风", "value": style_label})

    raw_var = str(variant or "").strip()
    if raw_var.startswith(BOUND_PREFIX):
        subj_lbl = "画桌选定"
    else:
        subj_key = raw_var.partition("-")[0]
        subj_lbl = subject_label(subj_key)
    if subj_lbl:
        items.append({"key": "subject", "label": "主体", "value": subj_lbl})

    cast_source = idea_cast or (reprise.get("cast") if isinstance(reprise, dict) else None)
    cast_text = _format_cast_summary(cast_source)
    if cast_text:
        items.append({"key": "cast", "label": "登场角色", "value": cast_text})

    look = vparams.get("look")
    if isinstance(look, dict):
        has_custom_look = False
        for field, title, _ in art_presets.DIMENSION_SPEC:
            val = str(look.get(field) or "").strip().lower()
            if val and val != "auto":
                lbl = _LOOK_OPTION_LABELS.get(field, {}).get(val, val)
                items.append({"key": f"look.{field}", "label": title, "value": lbl})
                has_custom_look = True
        note = str(look.get("note") or "").strip()
        if note:
            items.append({"key": "look.note", "label": "画面备注", "value": note})
            has_custom_look = True
        if not has_custom_look:
            items.append({"key": "look.preset", "label": "造型参数", "value": "全部自动"})
    elif str(vparams.get("input_fidelity") or "").strip().lower() == "high":
        items.append({"key": "look.ref_mode", "label": "参考图", "value": "全身强还原"})

    if width > 0 and height > 0:
        orient_lbl = "竖屏" if orientation == "portrait" else "横屏"
        items.append({"key": "size", "label": "画幅", "value": f"{width} × {height}（{orient_lbl}）"})

    post = str(vparams.get("postprocess") or "").strip().lower()
    if post:
        items.append({"key": "postprocess", "label": "质感后期", "value": _POSTPROCESS_LABELS.get(post, post)})

    return items


def _display_label_for_variant_and_style(variant: str, style_key: str = "") -> str:
    raw = str(variant or "").strip()
    sk = str(style_key or "").strip().lower()
    if raw.startswith(BOUND_PREFIX):
        if sk in ALL_STYLE_CATALOG:
            return f"画桌选定 · {ALL_STYLE_CATALOG[sk][0]}"
        return "画桌选定"
    subj, _, rest = raw.partition("-")
    if sk not in ALL_STYLE_CATALOG:
        mode, _, fixed = rest.partition(".")
        if mode == "preset":
            sk = fixed or DEFAULT_FIXED
    if sk in ALL_STYLE_CATALOG:
        subj_lbl = subject_label(subj) or "曲绘"
        return f"{subj_lbl} · {ALL_STYLE_CATALOG[sk][0]}"
    return variant_label(variant) or str(variant) or "曲绘"

def _format_song_art_image_row(r: asyncpg.Record, *, target_cov: int | None) -> dict[str, Any]:
    iid = int(r["id"])
    w = int(r["width"] or 1536)
    h = int(r["height"] or 1024)
    img_orient = art_orientation(w, h)
    is_cover = target_cov is not None and iid == target_cov and r["archived_at"] is None
    var = str(r["variant"] or "")
    v_sk = extract_version_style_key(r["version_params"])
    if v_sk not in ALL_STYLE_CATALOG:
        _, _, rest = var.partition("-")
        mode, _, fixed = rest.partition(".")
        v_sk = (fixed or DEFAULT_FIXED) if mode == "preset" else ""
    style_lbl = ALL_STYLE_CATALOG[v_sk][0] if v_sk in ALL_STYLE_CATALOG else ""
    reprise_ctx = music_art_forms.image_context(r["version_params"], var)
    form_lbl = music_art_forms.label(r["version_params"])
    idea_cast = mcc.idea_cast_from_version(r["version_params"])
    return {
        "image_id": iid,
        "work_id": int(r["work_id"]),
        "url": atelier.image_url(iid),
        "thumb_url": atelier.image_url(iid, thumb=True),
        "width": w,
        "height": h,
        "orientation": img_orient,
        "variant": var,
        "style_key": v_sk if v_sk in ALL_STYLE_CATALOG else "",
        "style_label": style_lbl,
        "reprise": reprise_ctx,
        "form_label": form_lbl,
        "idea_cast": idea_cast,
        "creation_params": build_creation_params(
            r["version_params"],
            variant=var,
            style_label=style_lbl,
            form_label=form_lbl,
            width=w,
            height=h,
            orientation=img_orient,
            idea_cast=idea_cast,
            reprise=reprise_ctx,
        ),
        "label": _display_label_for_variant_and_style(var, v_sk),
        "rating": int(r["rating"] or 0),
        "defect_tags": list(r["defect_tags"] or []) if "defect_tags" in r else [],
        "taste_tags": list(r["taste_tags"] or []) if "taste_tags" in r else [],
        "lyric_side": str(r["lyric_side"] or ""),
        "song_title": str(r["song_title"] or ""),
        "song_artist": str(r["song_artist"] or ""),
        "starred": r["starred_at"] is not None,
        "starred_at": r["starred_at"].isoformat() if r["starred_at"] else None,
        "archived": r["archived_at"] is not None,
        "archived_at": r["archived_at"].isoformat() if r["archived_at"] else None,
        "is_cover": is_cover,
        "created_at": r["created_at"].isoformat() if r["created_at"] else "",
    }
