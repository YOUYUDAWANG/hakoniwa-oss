"""对话内交互卡片与零知识密钥转交单一真源（2026-11-24）。

收口全部四类对话内结构化交互能力（供 hakoniwa_chat_interact MCP、plain_chat HTTP、living_desk 兼容委托与设置保险箱共用）：
1. choice / widget：单选、多选（multi）、多题问卷向导（form），支持内联与居中弹窗呈现；
2. secret / secret_request：双向零知识密码/令牌录入，默认「仅本次回合有效、agent_host_15 用完即焚」，可选勾选顺便封存入保险箱；
3. suggestions：对话回复后的轻量备选答复（点击直发或填入输入框微调，继续发言后自动收起）；
4. approval / confirm：将待拍板的 butler_items（含高风险操作）直接拉进对话内居中拍板弹窗。

零知识物理底线：
- 密钥明文绝不写入 chat_messages、butler_runs、audit_log、nijika_inbox.content 或提示词历史；
- 一次性递交在 chat_secret_deliveries 加密短存（15 分钟 TTL），agent_host_15 认领本人回合时原子读取并立刻清空 value_sealed；
- 保险箱列表接口仅返回名称、中文标签与更新时间，绝不返回任何明文。
"""

from __future__ import annotations

import json
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

import asyncpg

from . import clock, confirm_cards
from .auth import Principal
from .seal import Sealer

SECRET_VAULT_PREFIX = "secret.vault."
SECRET_META_PREFIX = "secret.vault_meta."
SECRET_VAULT_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{1,79}$")
SECRET_DELIVERY_TTL = timedelta(minutes=15)
SECRET_MAX_CHARS = 16_000

WIDGET_STYLES = ("default", "primary", "danger")
WIDGET_MODES = ("single", "multi", "form")
CARD_TYPES = ("widget", "secret_request", "suggestions", "approval")
HIGH_RISK_ACTIONS = frozenset({
    "dispatch", "dev_merge", "dev_revert", "dev_discard", "delete",
    "schedule_delete", "merge_people", "invite", "mail_send",
})


def _one_line(text: Any, limit: int = 240) -> str:
    return " ".join(str(text or "").split())[:limit]


def _clean_id(raw: Any, prefix: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]", "", str(raw or "").strip())[:40]
    return cleaned or f"{prefix}_{secrets.token_hex(4)}"


def _clean_https_url(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s or len(s) > 1000:
        return ""
    try:
        u = urlparse(s)
    except ValueError:
        return ""
    if u.scheme not in ("https", "http") or not u.netloc:
        return ""
    # 非本机地址强制 https，防钓鱼降级
    host = (u.hostname or "").lower()
    if u.scheme == "http" and host not in ("127.0.0.1", "localhost"):
        return ""
    return s


def normalize_secret_name(raw_name: str, fallback_label: str = "") -> str:
    """校验或从中文标签自动生成合法的密钥标识名（字母开头，2-80 字符）。"""
    clean = (raw_name or "").strip()
    if clean:
        if not SECRET_VAULT_NAME_RE.match(clean):
            raise ValueError("secret_request 的密钥标识 name 只允许字母开头、含字母数字或 _ . -（2-80 字符）")
        return clean
    ascii_slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", (fallback_label or "").strip()).strip("_.-").upper()
    if ascii_slug and ascii_slug[0].isalpha() and len(ascii_slug) >= 2:
        cand = ascii_slug[:48]
        if SECRET_VAULT_NAME_RE.match(cand):
            return cand
    return f"SECRET_{secrets.token_hex(3).upper()}"


def _normalize_options(raw_opts: Any, *, field_label: str = "widget.options") -> list[dict[str, Any]]:
    opts = raw_opts if isinstance(raw_opts, list) else []
    if not (1 <= len(opts) <= 8):
        raise ValueError(f"{field_label} 需要提供 1 到 8 个选项")
    norm: list[dict[str, Any]] = []
    seen_values: set[str] = set()
    for idx, item in enumerate(opts):
        if isinstance(item, str):
            lbl = _one_line(item, 48)
            val = lbl
            desc = ""
            style = "default"
            recommended = False
        elif isinstance(item, dict):
            lbl = _one_line(item.get("label") or item.get("title") or "", 48)
            val = _one_line(item.get("value") or lbl, 160)
            desc = _one_line(item.get("description") or item.get("hint") or "", 120)
            raw_st = str(item.get("style") or "default").strip().lower()
            style = raw_st if raw_st in WIDGET_STYLES else "default"
            recommended = bool(item.get("recommended"))
            if recommended and style == "default":
                style = "primary"
        else:
            raise ValueError(f"第 {idx + 1} 个选项格式不合法")
        if not lbl:
            raise ValueError(f"第 {idx + 1} 个选项缺少显示文字 label")
        eff_val = val or lbl
        if eff_val in seen_values:
            eff_val = f"{eff_val}_{idx + 1}"
        seen_values.add(eff_val)
        entry: dict[str, Any] = {"label": lbl, "value": eff_val}
        if desc:
            entry["description"] = desc
        if style != "default":
            entry["style"] = style
        if recommended:
            entry["recommended"] = True
        norm.append(entry)
    return norm


def build_widget_card(
    *,
    prompt: str,
    options: Any = None,
    questions: Any = None,
    mode: str = "",
    multi: bool = False,
    presentation: str = "",
    card_id: str = "",
    help_text: str = "",
    allow_custom: bool = True,
    dismiss_on_move_on: bool = True,
    min_select: int = 1,
    max_select: int = 0,
) -> dict[str, Any]:
    """校验并构造对话内选择卡（支持 single 单选、multi 多选、form 多题向导，兼容旧单选格式）。"""
    clean_prompt = _one_line(prompt, 200)
    clean_help = _one_line(help_text, 240)
    cid = _clean_id(card_id, "w")

    raw_qs = questions if isinstance(questions, list) and questions else None
    if raw_qs is not None:
        if not (1 <= len(raw_qs) <= 6):
            raise ValueError("多题选择框 questions 需提供 1 到 6 道题")
        norm_qs: list[dict[str, Any]] = []
        seen_qids: set[str] = set()
        for qidx, raw_q in enumerate(raw_qs):
            if not isinstance(raw_q, dict):
                raise ValueError(f"第 {qidx + 1} 道题格式不合法")
            qp = _one_line(raw_q.get("prompt") or raw_q.get("question") or raw_q.get("title") or "", 180)
            if not qp:
                raise ValueError(f"第 {qidx + 1} 道题缺少提问文字 prompt")
            q_opts = _normalize_options(raw_q.get("options"), field_label=f"第 {qidx + 1} 题的 options")
            raw_qid = re.sub(r"[^a-zA-Z0-9_-]", "", str(raw_q.get("id") or "").strip())[:32] or f"q{qidx + 1}"
            if raw_qid in seen_qids:
                raw_qid = f"q{qidx + 1}_{qidx}"
            seen_qids.add(raw_qid)
            q_entry: dict[str, Any] = {
                "id": raw_qid,
                "prompt": qp,
                "options": q_opts,
                "multi": bool(raw_q.get("multi") or raw_q.get("is_multi_select")),
                "allow_custom": bool(raw_q.get("allow_custom", True)),
            }
            q_help = _one_line(raw_q.get("help_text") or raw_q.get("hint") or "", 160)
            if q_help:
                q_entry["help_text"] = q_help
            norm_qs.append(q_entry)
        eff_prompt = clean_prompt or norm_qs[0]["prompt"]
        eff_pres = presentation.strip().lower() if presentation else "modal"
        if eff_pres not in ("inline", "modal"):
            eff_pres = "modal"
        out: dict[str, Any] = {
            "type": "widget",
            "id": cid,
            "mode": "form",
            "presentation": eff_pres,
            "prompt": eff_prompt,
            "options": norm_qs[0]["options"],  # 兼容只读 options 的旧客户端摘要
            "questions": norm_qs,
            "allow_custom": bool(allow_custom),
            "dismiss_on_move_on": bool(dismiss_on_move_on),
            "state": "open",
        }
        if clean_help:
            out["help_text"] = clean_help
        return out

    if not clean_prompt:
        raise ValueError("widget 需要提供提问标题 prompt")
    norm_opts = _normalize_options(options, field_label="widget.options")
    eff_mode = (mode or ("multi" if multi else "single")).strip().lower()
    if eff_mode not in ("single", "multi"):
        eff_mode = "multi" if multi else "single"
    eff_pres = (presentation or "inline").strip().lower()
    if eff_pres not in ("inline", "modal"):
        eff_pres = "inline"

    out = {
        "type": "widget",
        "id": cid,
        "mode": eff_mode,
        "presentation": eff_pres,
        "prompt": clean_prompt,
        "options": norm_opts,
        "allow_custom": bool(allow_custom),
        "dismiss_on_move_on": bool(dismiss_on_move_on),
        "state": "open",
    }
    if eff_mode == "multi":
        lo = max(1, int(min_select or 1))
        hi = int(max_select or 0)
        out["min_select"] = min(lo, len(norm_opts))
        if hi >= lo:
            out["max_select"] = min(hi, len(norm_opts) + (1 if allow_custom else 0))
    if clean_help:
        out["help_text"] = clean_help
    return out


def build_secret_request_card(
    *,
    label: str,
    secret_name: str = "",
    card_id: str = "",
    description: str = "",
    placeholder: str = "",
    url: str = "",
    multiline: bool = False,
    allow_save: bool = True,
    default_save: bool = False,
) -> dict[str, Any]:
    """校验并构造零知识密钥录入卡片（secret_request）：明文绝不进对话，默认仅本次有效、用完即焚。"""
    clean_label = _one_line(label, 80)
    if not clean_label:
        raise ValueError("secret_request 需要提供给用户看的名字 label（如「OpenAI 接口密钥」）")
    clean_name = normalize_secret_name(secret_name, clean_label)
    clean_desc = _one_line(description, 240)
    clean_ph = _one_line(placeholder, 60)
    clean_url = _clean_https_url(url)
    cid = _clean_id(card_id, "sec")
    out: dict[str, Any] = {
        "type": "secret_request",
        "id": cid,
        "label": clean_label,
        "name": clean_name,
        "allow_save": bool(allow_save),
        "default_save": bool(default_save),
        "multiline": bool(multiline),
        "state": "open",
    }
    if clean_desc:
        out["description"] = clean_desc
    if clean_ph:
        out["placeholder"] = clean_ph
    if clean_url:
        out["url"] = clean_url
    return out


def build_suggestions_card(
    *,
    items: Any,
    card_id: str = "",
) -> dict[str, Any]:
    """校验并构造对话后轻量备选回复芯片（1-4 条，点击直发或填入输入框微调）。"""
    raw = items if isinstance(items, list) else []
    if not (1 <= len(raw) <= 4):
        raise ValueError("suggestions 需要提供 1 到 4 条备选回复")
    norm: list[dict[str, str]] = []
    seen: set[str] = set()
    for idx, entry in enumerate(raw):
        if isinstance(entry, str):
            lbl = _one_line(entry, 44)
            txt = _one_line(entry, 240)
            mode = "send"
        elif isinstance(entry, dict):
            lbl = _one_line(entry.get("label") or entry.get("title") or entry.get("text") or "", 44)
            txt = _one_line(entry.get("text") or entry.get("prompt") or entry.get("value") or lbl, 240)
            raw_m = str(entry.get("mode") or "send").strip().lower()
            mode = "fill" if raw_m in ("fill", "draft", "edit") else "send"
        else:
            raise ValueError(f"第 {idx + 1} 条备选回复格式不合法")
        if not lbl or not txt or txt in seen:
            continue
        seen.add(txt)
        norm.append({"label": lbl, "text": txt, "mode": mode})
    if not norm:
        raise ValueError("suggestions 至少需要 1 条非空备选回复")
    return {
        "type": "suggestions",
        "id": _clean_id(card_id, "sug"),
        "items": norm,
        "dismiss_on_move_on": True,
        "state": "open",
    }


def is_high_risk_item(item: dict[str, Any]) -> bool:
    action = item.get("action") if isinstance(item.get("action"), dict) else {}
    atype = str(action.get("type") or "")
    kind = str(item.get("kind") or "")
    return atype in HIGH_RISK_ACTIONS or kind in ("派活", "结案") or bool(item.get("due"))


def build_approval_card(item: dict[str, Any], *, card_id: str = "") -> dict[str, Any]:
    """基于已存在的 butler_items 构造对话内拍板卡片（真源仍在 butler_items，不另造第二套审批）。"""
    iid = int(item["id"])
    return {
        "type": "approval",
        "id": _clean_id(card_id or f"appr_{iid}", "appr"),
        "item_id": iid,
        "kind": str(item.get("kind") or "确认"),
        "title": _one_line(item.get("title") or f"待确认事项 #{iid}", 160),
        "did": _one_line(item.get("did") or "", 200),
        "why": _one_line(item.get("why") or "", 200),
        "due": item.get("due"),
        "high_risk": is_high_risk_item(item),
        "options": list(item.get("options") or [])[:4],
        "state": "open" if item.get("status") == "open" else str(item.get("status") or "decided"),
    }


def _match_single_option(
    opts: list[dict[str, Any]],
    raw_val: str,
    *,
    allow_custom: bool,
) -> tuple[str, str]:
    clean_val = _one_line(raw_val, 400)
    if not clean_val:
        raise ValueError("所选内容不能为空")
    matched = next(
        (o for o in opts if isinstance(o, dict) and _one_line(o.get("value") or "", 160) == clean_val),
        None,
    )
    if matched is not None:
        return clean_val, _one_line(matched.get("label") or clean_val, 120)
    if not allow_custom:
        raise ValueError("这张选项卡不支持自定义输入，请从给定选项中点选")
    return clean_val, clean_val[:120]


def resolve_widget_submission(card: dict[str, Any], body: dict[str, Any]) -> tuple[str, str, dict[str, Any] | None]:
    """校验并整理 single / multi / form 选项卡提交 → (chosen摘要, 用户消息正文, 结构化answers)。"""
    mode = str(card.get("mode") or "single").strip().lower()
    prompt_txt = str(card.get("prompt") or "").strip()

    if mode == "form" and isinstance(card.get("questions"), list) and card["questions"]:
        raw_answers = body.get("answers")
        if not isinstance(raw_answers, dict) or not raw_answers:
            raise ValueError("多题选择框需要提供每道题的回答 answers")
        structured: dict[str, Any] = {}
        summary_parts: list[str] = []
        reply_lines: list[str] = []
        for q in card["questions"]:
            if not isinstance(q, dict):
                continue
            qid = str(q.get("id") or "")
            q_prompt = str(q.get("prompt") or "").strip()
            q_opts = q.get("options") if isinstance(q.get("options"), list) else []
            q_multi = bool(q.get("multi"))
            q_custom = q.get("allow_custom", True) is not False
            ans = raw_answers.get(qid)
            if q_multi:
                raw_list = ans if isinstance(ans, list) else ([ans] if isinstance(ans, str) and ans.strip() else [])
                vals = [_one_line(x, 240) for x in raw_list if str(x or "").strip()]
                if not vals:
                    raise ValueError(f"请至少为「{q_prompt[:24]}」选一项")
                labels: list[str] = []
                out_vals: list[str] = []
                for v in vals[:10]:
                    ev, el = _match_single_option(q_opts, v, allow_custom=q_custom)
                    if ev not in out_vals:
                        out_vals.append(ev)
                        labels.append(el)
                structured[qid] = {"values": out_vals, "labels": labels}
                joined = "、".join(labels)
                summary_parts.append(joined)
                reply_lines.append(f"- {q_prompt}：{joined}")
            else:
                if not isinstance(ans, str) or not ans.strip():
                    raise ValueError(f"请先回答「{q_prompt[:24]}」")
                ev, el = _match_single_option(q_opts, ans, allow_custom=q_custom)
                structured[qid] = {"value": ev, "label": el}
                val_tail = "" if ev == el else f"〔{ev[:60]}〕"
                summary_parts.append(el)
                reply_lines.append(f"- {q_prompt}：{el}{val_tail}")
        chosen_summary = " / ".join(summary_parts)[:180]
        header = f"（关于「{prompt_txt[:40]}」，我的选择如下）" if prompt_txt else "（我的选择如下）"
        return chosen_summary, f"{header}\n" + "\n".join(reply_lines), structured

    opts = card.get("options") if isinstance(card.get("options"), list) else []
    allow_custom = card.get("allow_custom", True) is not False

    if mode == "multi":
        raw_vals = body.get("values")
        if not isinstance(raw_vals, list):
            single_v = _one_line(body.get("value") or "", 400)
            raw_vals = [single_v] if single_v else []
        custom_txt = _one_line(body.get("custom") or "", 240)
        picked: list[str] = [_one_line(x, 240) for x in raw_vals if str(x or "").strip()]
        if custom_txt and custom_txt not in picked:
            picked.append(custom_txt)
        min_sel = max(1, int(card.get("min_select") or 1))
        max_sel = int(card.get("max_select") or 0)
        if len(picked) < min_sel:
            raise ValueError(f"请至少选择 {min_sel} 项")
        if max_sel > 0 and len(picked) > max_sel:
            raise ValueError(f"最多只能选择 {max_sel} 项")
        labels = []
        values = []
        for v in picked[:10]:
            ev, el = _match_single_option(opts, v, allow_custom=allow_custom)
            if ev not in values:
                values.append(ev)
                labels.append(el)
        chosen_summary = "、".join(labels)[:160]
        tail_pairs = [
            f"{el}〔{ev[:50]}〕" if ev != el else el
            for ev, el in zip(values, labels)
        ]
        user_text = (
            f"（就「{prompt_txt[:40]}」我多选了：{'、'.join(tail_pairs)}）"
            if prompt_txt
            else "、".join(tail_pairs)
        )
        return chosen_summary, user_text, {"values": values, "labels": labels}

    # 默认单选（完全兼容旧版协议）
    chosen_val = _one_line(body.get("value") or "", 400)
    ev, eff_lbl = _match_single_option(opts, chosen_val, allow_custom=allow_custom)
    val_tail = "" if ev == eff_lbl else f"〔{ev[:80]}〕"
    user_text = f"（就「{prompt_txt[:40]}」我选：{eff_lbl}{val_tail}）" if prompt_txt else f"{eff_lbl}{val_tail}"
    return eff_lbl, user_text, None


# ---------- 零知识一次性密钥递交 + 保险箱管理 ----------

async def list_vault_secrets(conn: asyncpg.Connection, sealer: Sealer | None = None) -> list[dict[str, Any]]:
    """列出保险箱内所有密钥的名称、中文标签与更新时间（绝不返回任何明文）。"""
    rows = await conn.fetch(
        "SELECT key, updated_at FROM settings WHERE key LIKE $1 ORDER BY updated_at DESC",
        f"{SECRET_VAULT_PREFIX}%",
    )
    meta_rows = await conn.fetch(
        "SELECT key, value FROM settings WHERE key LIKE $1",
        f"{SECRET_META_PREFIX}%",
    )
    labels: dict[str, str] = {}
    for mr in meta_rows:
        sname = str(mr["key"]).removeprefix(SECRET_META_PREFIX)
        raw_v = str(mr["value"] or "")
        if not raw_v:
            continue
        try:
            opened = sealer.open(raw_v) if (sealer is not None and sealer.ready) else raw_v
            data = json.loads(opened) if opened.startswith("{") else {"label": opened}
            if isinstance(data, dict) and data.get("label"):
                labels[sname] = str(data["label"])[:80]
        except Exception:  # noqa: BLE001
            continue
    out: list[dict[str, Any]] = []
    for r in rows:
        sname = str(r["key"]).removeprefix(SECRET_VAULT_PREFIX)
        out.append({
            "name": sname,
            "label": labels.get(sname) or sname,
            "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
        })
    return out


async def vault_names_set(conn: asyncpg.Connection) -> set[str]:
    rows = await conn.fetch(
        "SELECT key FROM settings WHERE key LIKE $1",
        f"{SECRET_VAULT_PREFIX}%",
    )
    return {str(r["key"]).removeprefix(SECRET_VAULT_PREFIX) for r in rows}


async def put_vault_secret(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    name: str,
    plaintext: str,
    label: str = "",
    actor: str = "owner",
) -> dict[str, Any]:
    clean_name = normalize_secret_name(name, label)
    clean_val = (plaintext or "").strip()
    if not clean_val:
        raise ValueError("密钥内容不能为空")
    if len(clean_val) > SECRET_MAX_CHARS:
        raise ValueError(f"密钥长度超过上限（{SECRET_MAX_CHARS} 字符）")
    clean_label = _one_line(label or clean_name, 80)
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
           ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
        f"{SECRET_VAULT_PREFIX}{clean_name}",
        sealer.seal(clean_val),
        actor,
    )
    meta_payload = json.dumps({"label": clean_label}, ensure_ascii=False)
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
           ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
        f"{SECRET_META_PREFIX}{clean_name}",
        sealer.seal(meta_payload),
        actor,
    )
    return {"name": clean_name, "label": clean_label}


async def delete_vault_secret(conn: asyncpg.Connection, name: str) -> bool:
    clean_name = (name or "").strip()
    if not SECRET_VAULT_NAME_RE.match(clean_name):
        raise ValueError("密钥标识不合法")
    deleted = await conn.fetchval(
        "DELETE FROM settings WHERE key = $1 RETURNING key",
        f"{SECRET_VAULT_PREFIX}{clean_name}",
    )
    await conn.execute("DELETE FROM settings WHERE key = $1", f"{SECRET_META_PREFIX}{clean_name}")
    return deleted is not None


async def create_secret_delivery(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    name: str,
    label: str,
    plaintext: str,
    save_to_vault: bool = False,
    actor: str = "owner",
) -> dict[str, Any]:
    """创建一次性加密递交记录（15 分钟过期，agent_host_15 认领后立刻擦除）；仅当 save_to_vault=True 时同时封存入保险箱。"""
    clean_val = (plaintext or "").strip()
    if not clean_val:
        raise ValueError("密钥内容不能为空")
    if len(clean_val) > SECRET_MAX_CHARS:
        raise ValueError(f"密钥长度超过上限（{SECRET_MAX_CHARS} 字符）")
    clean_label = _one_line(label or name or "敏感内容", 80)
    clean_name = normalize_secret_name(name, clean_label)
    delivery_id = f"sd_{secrets.token_urlsafe(18)}"
    expires_at = datetime.now(timezone.utc) + SECRET_DELIVERY_TTL
    await conn.execute(
        """INSERT INTO chat_secret_deliveries(id, name, label, value_sealed, created_by, expires_at)
           VALUES ($1, $2, $3, $4, $5, $6)""",
        delivery_id,
        clean_name,
        sealer.seal(clean_label),
        sealer.seal(clean_val),
        actor,
        expires_at,
    )
    if save_to_vault:
        await put_vault_secret(conn, sealer, name=clean_name, plaintext=clean_val, label=clean_label, actor=actor)
    return {
        "delivery_id": delivery_id,
        "name": clean_name,
        "label": clean_label,
        "saved_to_vault": bool(save_to_vault),
        "chars": len(clean_val),
    }


async def create_vault_delivery(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    name: str,
    label: str = "",
    actor: str = "owner",
) -> dict[str, Any]:
    """从箱庭保险箱读取已有密文并生成一次性回合递交（前端与对话历史全程不接触明文）。"""
    clean_name = (name or "").strip()
    if not SECRET_VAULT_NAME_RE.match(clean_name):
        raise ValueError("密钥标识不合法")
    raw_sealed = await conn.fetchval("SELECT value FROM settings WHERE key = $1", f"{SECRET_VAULT_PREFIX}{clean_name}")
    if not raw_sealed:
        raise LookupError(f"保险箱里找不到密钥「{clean_name}」")
    plaintext = sealer.open(raw_sealed)
    if not plaintext:
        raise LookupError(f"保险箱密钥「{clean_name}」为空或无法解封")
    eff_label = label.strip()
    if not eff_label:
        meta_raw = await conn.fetchval("SELECT value FROM settings WHERE key = $1", f"{SECRET_META_PREFIX}{clean_name}")
        if meta_raw:
            try:
                parsed = json.loads(sealer.open(meta_raw))
                eff_label = str(parsed.get("label") or "").strip()
            except Exception:  # noqa: BLE001
                eff_label = ""
    return await create_secret_delivery(
        conn,
        sealer,
        name=clean_name,
        label=eff_label or clean_name,
        plaintext=plaintext,
        save_to_vault=False,
        actor=actor,
    ) | {"from_vault": True, "saved_to_vault": True}


async def consume_secret_deliveries(
    conn: asyncpg.Connection,
    sealer: Sealer,
    delivery_ids: list[str],
    *,
    run_id: int | None = None,
) -> list[dict[str, Any]]:
    """agent_host_15 认领本人对话任务时原子消费一次性递交：解密出值后立刻清空数据库密文列，并顺手清扫过期行。"""
    clean_ids = [str(x).strip() for x in (delivery_ids or []) if str(x or "").strip()][:6]
    await conn.execute(
        """DELETE FROM chat_secret_deliveries
           WHERE expires_at < now() - interval '1 hour'
              OR (consumed_at IS NOT NULL AND consumed_at < now() - interval '1 hour')"""
    )
    if not clean_ids or sealer is None or not sealer.ready:
        return []
    rows = await conn.fetch(
        """UPDATE chat_secret_deliveries
           SET consumed_at = now(),
               run_id = COALESCE($2, run_id),
               value_sealed = ''
           FROM (
               SELECT id, name, label, value_sealed
               FROM chat_secret_deliveries
               WHERE id = ANY($1::text[]) AND consumed_at IS NULL AND expires_at > now() AND value_sealed <> ''
               FOR UPDATE
           ) AS picked
           WHERE chat_secret_deliveries.id = picked.id
           RETURNING picked.id, picked.name, picked.label, picked.value_sealed""",
        clean_ids,
        run_id,
    )
    out: list[dict[str, Any]] = []
    for r in rows:
        try:
            val = sealer.open(r["value_sealed"])
        except Exception:  # noqa: BLE001
            continue
        if not val:
            continue
        try:
            lbl = sealer.open(r["label"]) if r["label"] else r["name"]
        except Exception:  # noqa: BLE001
            lbl = r["name"]
        out.append({
            "id": str(r["id"]),
            "name": str(r["name"]),
            "label": str(lbl or r["name"]),
            "value": val,
        })
    return out


# ---------- 助手 MCP 统一对话交互入口 ----------

async def nijika_interact_op(
    st: Any,
    who: Principal,
    *,
    op: str,
    push_card_fn: Any,
    busy_run_fn: Any,
    title: str = "",
    prompt: str = "",
    help_text: str = "",
    options: Any = None,
    questions: Any = None,
    multi: bool = False,
    presentation: str = "",
    allow_custom: bool = True,
    dismiss_on_move_on: bool = True,
    label: str = "",
    secret_name: str = "",
    description: str = "",
    placeholder: str = "",
    url: str = "",
    multiline: bool = False,
    allow_save: bool = True,
    default_save: bool = False,
    items: Any = None,
    item_id: int = 0,
    card_id: str = "",
    run_id: int | None = None,
    today_fn: Any = None,
) -> dict[str, Any]:
    """统一执行 hakoniwa_chat_interact：支持 choice / secret / suggestions / confirm。"""
    act = (op or "").strip().lower()
    req_run = int(run_id) if (who.kind == "owner" and run_id and int(run_id) > 0) else None

    if act in ("choice", "widget"):
        card = build_widget_card(
            prompt=(prompt or title or "").strip(),
            options=options,
            questions=questions,
            multi=multi,
            presentation=presentation,
            card_id=card_id,
            help_text=help_text,
            allow_custom=allow_custom,
            dismiss_on_move_on=dismiss_on_move_on,
        )
        need_sealed = False
        note = "已向对话发送选择框；等待用户点选或提交。"
    elif act in ("secret", "secret_request"):
        card = build_secret_request_card(
            label=(label or title or prompt or "").strip(),
            secret_name=secret_name,
            card_id=card_id,
            description=(description or help_text or "").strip(),
            placeholder=placeholder,
            url=url,
            multiline=multiline,
            allow_save=allow_save,
            default_save=default_save,
        )
        need_sealed = True
        note = "已向对话发送零知识安全输入框；用户填写后将经安全临时文件直达你本机并在回合结束自动销毁，明文不进对话。"
    elif act in ("suggestions", "quick_replies"):
        card = build_suggestions_card(items=items or options, card_id=card_id)
        need_sealed = False
        note = "已附加轻量备选回复芯片，用户可一键发送或填入输入框微调。"
    elif act in ("confirm", "approval"):
        if not item_id or int(item_id) <= 0:
            raise ValueError("confirm 需要提供已创建的待定事项编号 item_id")
        need_sealed = True
        card = None
        note = "已将待拍板事项挂载到当前对话，用户可在对话内直接弹窗查看依据并拍板。"
    else:
        raise ValueError("op 只能是 choice（单选/多选/多题弹窗）、secret（零知识密码框）、suggestions（轻量备选回复）或 confirm（高风险拍板弹窗）")

    async with st.pool.acquire() as conn:
        if not who.can("write"):
            raise PermissionError("403 需要 write 作用域才能发起对话互动卡片")
        if need_sealed and not who.can("sealed"):
            raise PermissionError("403 需要 sealed 与 write 作用域才能发起密钥录入或拍板卡片")
        if card is None:
            today_d = today_fn() if callable(today_fn) else clock.today()
            it = await confirm_cards.get(conn, st.sealer, int(item_id), today_d)
            if it is None or it.get("mode") != "suggested":
                raise ValueError(f"找不到可拍板的待定事项 #{item_id}")
            card = build_approval_card(it, card_id=card_id)
        rid = req_run if req_run is not None else await busy_run_fn(conn)
        saved = await push_card_fn(
            conn, st.sealer, getattr(st, "brain", None), rid, card, caller_kind=who.kind,
        )
    return {"ok": True, "run_id": rid, "card": saved, "note": note}
