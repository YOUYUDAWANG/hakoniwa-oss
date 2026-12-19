"""台面卡片的来源、标记归属及显隐。纯投影，不写另一份台面。"""

from __future__ import annotations

from hashlib import sha256
from typing import Any


PLACEHOLDER_LEAD_IDS = frozenset({"empty", "calm-desk"})
_PLACEHOLDER_LEAD_TITLE = "现在没有等你定的事"


def is_placeholder_lead(lead: Any) -> bool:
    """程序在无真实主线时填入的占位主卡，不属于用户可标记/收起的真实卡片。"""
    if not isinstance(lead, dict):
        return True
    if str(lead.get("id") or "").strip() in PLACEHOLDER_LEAD_IDS:
        return True
    title = str(lead.get("title") or "").strip()
    return not title or title == _PLACEHOLDER_LEAD_TITLE


def _workshop_card_id(item: Any) -> str:
    """与前端 desk-view.js 对齐的工坊卡标识：交付单用 ws:<id>，实时 T3 会话用自身 id（如 t3:...）。"""
    if not isinstance(item, dict):
        return ""
    did = item.get("deliverable_id")
    if did is not None and str(did).isdigit():
        return f"ws:{did}"
    return str(item.get("id") or "").strip()


def apply_marks(manifest: dict[str, Any], marks: dict[str, str]) -> bool:
    """把他点了「做完了」或「收起」的卡从这一版里拿掉。返回这一版原本有卡、现在是不是全处理完了。"""
    if not marks:
        return False
    lead = manifest.get("lead_compass")
    has_lead = not is_placeholder_lead(lead)
    keep_lead = has_lead and str(lead.get("id") or "") not in marks
    if has_lead and not keep_lead:
        manifest["lead_compass"] = None
    cards = [c for c in manifest.get("curated_cards") or [] if isinstance(c, dict)]
    kept = [c for c in cards if str(c.get("id") or "") not in marks]
    manifest["curated_cards"] = kept
    ws = manifest.get("workshop_strip") if isinstance(manifest.get("workshop_strip"), dict) else {"items": []}
    items = [w for w in ws.get("items") or [] if isinstance(w, dict)]
    kept_ws = [w for w in items if _workshop_card_id(w) not in marks]
    manifest["workshop_strip"] = {"active_count": len(kept_ws), "items": kept_ws}
    return bool(has_lead or cards or items) and not (keep_lead or kept or kept_ws)


def _target(card: dict[str, Any], *, lead: bool) -> str:
    """手摆编号可自定义；只有明确的关联才能证明是同一对象。"""
    if lead and card.get("dossier_slug"):
        return f"dossier:{card['dossier_slug']}"
    return _action_target(card.get("action_payload") or {})


def _action_target(action: dict[str, Any]) -> str:
    match action.get("kind"):
        case "open_dossier" if action.get("slug"):
            return f"dossier:{action['slug']}"
        case "item" | "butler_item" if action.get("item_id"):
            return f"item:{action['item_id']}"
        case "mail_outbox" if action.get("outbox_id"):
            return f"outbox:{action['outbox_id']}"
        case "wish" if action.get("slug"):
            return f"wish:{action['slug']}"
    return ""


def _card(m: dict[str, Any], cid: str, *, system_generated: bool = False) -> tuple[str, str]:
    """返回标题和带类型的来源。第二项为空表示不能确认来源，并非两个空值就是同一件事。"""
    if cid == "reason":
        return "台面最上面那句话", cid
    lead = m.get("lead_compass") or {}
    if not is_placeholder_lead(lead) and str(lead.get("id") or "") == cid:
        return str(lead.get("title") or ""), _target(lead, lead=True)
    for c in m.get("curated_cards") or []:
        if isinstance(c, dict) and str(c.get("id") or "") == cid:
            # 系统副卡按来源编号生成；快捷入口可能去别处，不能拿来结案。
            return str(c.get("title") or ""), cid if system_generated else _target(c, lead=False)
    for w in (m.get("workshop_strip") or {}).get("items") or []:
        if _workshop_card_id(w) == cid:
            return str(w.get("task_title") or w.get("title") or ""), cid if cid.startswith(("ws:", "t3:")) else ""
    return "", ""


def find_card(m: dict[str, Any], cid: str, *, system_generated: bool = False) -> tuple[str, str]:
    """返回标题和可结案的卷宗 slug；不可从手摆 ID 推断卷宗。"""
    title, source = _card(m, cid, system_generated=system_generated)
    return title, source.removeprefix("dossier:") if source.startswith("dossier:") else ""


# mark_card 对外部 ID 先 strip 再截取；以制表符开头的内部键不可能由外部直接写入。
# 手摆清单中的 ID 可任意命名，故不把任何内部键直接交给清单匹配。
_SYSTEM_PREFIX = "\trollover:"


_BOUND_PREFIX = "\tdue:"


def due_digest(key: str) -> str:
    """逐期比对，避免把原始凭据或文案写进标记键。"""
    return sha256(key.encode()).hexdigest()


def occurrence(refs, action=None) -> str:
    """卡片实际要处理的对象。不取文案、标签和辅助资料；相同原件重排或改名不换卡。"""
    refs = refs or []
    parts = {due_digest(r["id"]) for r in refs
             if r.get("kind") == "due" and str(r.get("id") or "").startswith("due:")}
    # 有直接操作入口时以它为准。打开卷宗只是阅读入口；手摆卡也能用明确的原件号关联待拍板事项。
    target = _action_target(action or {})
    if target and not target.startswith("dossier:"):
        targets = {target}
    else:
        targets = {_action_target({"kind": r["kind"], "item_id": r["id"], "outbox_id": r["id"]})
                   for r in refs if r.get("kind") in ("butler_item", "mail_outbox") and r.get("id")}
    # 无动作的旧到期标记保持原值；带类型摘要不能充作到期键，更不是拍板凭据。
    parts.update("@" + sha256(t.encode()).hexdigest() for t in targets)
    return ".".join(sorted(parts))


def mark_token(cid: str, evidence: str) -> str | None:
    # 对外只传不透明的逐卡前置条件，不是凭证或额外授权。
    return sha256(f"{cid}\n{evidence}".encode()).hexdigest() if evidence else None


def public_id(key: str) -> str:
    if key.startswith(_BOUND_PREFIX):
        return key.removeprefix(_BOUND_PREFIX).partition(":")[2]
    return key.removeprefix(_SYSTEM_PREFIX)


def marked_occurrences(rows) -> set[str]:
    return {part for row in rows if (key := row["card_id"]).startswith(_BOUND_PREFIX)
            for part in key.removeprefix(_BOUND_PREFIX).partition(":")[0].split(".") if not part.startswith("@")}


def _cards(m):
    return [c for c in [m.get("lead_compass"), *(m.get("curated_cards") or [])] if isinstance(c, dict)]


def manifest_card(manifest, cid: str):
    return next((c for c in _cards(manifest) if c.get("id") == cid), None)


def workshop_source(manifest, cid: str) -> bool:
    if not cid.startswith(("ws:", "t3:")):
        return False
    if not manifest or not manifest_card(manifest, cid):
        return True
    if any(_workshop_card_id(w) == cid for w in (manifest.get("workshop_strip") or {}).get("items") or []):
        raise ValueError("台面有两张编号相同的卡，请回到原件核对。")
    return False


def card_occurrence(manifest, cid: str) -> str:
    card = manifest_card(manifest, cid)
    return occurrence(card.get("evidence_refs"), card.get("action_payload")) if card else ""


def storage_key(cid: str, previous: dict[str, Any] | None, evidence: str = "") -> str:
    """跨夜同来源、同一期沿用手摆标记。系统卷宗可原地换期，独立保留每期处理。"""
    if previous:
        old_title, old_source = _card(previous, cid)
        if old_title:
            if old_source == cid:
                old = card_occurrence(previous, cid) if cid.startswith("dossier:") else ""
                if old == evidence:
                    return cid
            if not evidence:
                return _SYSTEM_PREFIX + cid
    return f"{_BOUND_PREFIX}{evidence}:{cid}" if evidence else cid


def project(rows, previous: dict[str, Any] | None, *, generated=None, workshop=()) -> dict[str, str]:
    # 凭据与呈现标题来自同一行，只在自动合成卷宗上附带，不信任手摆输入。
    bindings = {}
    if generated:
        for card in _cards(generated):
            cid = card["id"]
            if cid.startswith("dossier:") and (evidence := occurrence(card.get("evidence_refs"), card.get("action_payload"))):
                card["mark_token"] = mark_token(cid, evidence)
                bindings[cid] = evidence
    for item in workshop:
        cid = _workshop_card_id(item)
        if item.get("mark_token") and cid not in bindings:
            bindings[cid] = "@" + item["mark_token"]
    marks = {}
    for row in rows:
        cid = public_id(row["card_id"])
        if storage_key(cid, previous, bindings.get(cid, "")) == row["card_id"]:
            marks[cid] = row["verdict"]
    return marks
