"""录音与来信中的双向隐含承诺语义捕获（Implicit Commitment Mining，语义版）。

从近 48 小时环境录音原话（recording_text）与近 7 天待处理来信（mail.info）中，
通过轻量语义模型识别跨中/日/英的真实双向约定与截止日（严禁用中文关键词正则或万能罐头套话冒充）：
- 按游标状态（settings['commitment_miner.state']）幂等评估，每封新信/每段新录音只判一次；
- 静默落入「等你定 / 台面」（butler_items，mode='suggested'）并附贴合原事与语种的半步草稿，绝不自动外发；
- 仅在约定到期前 1 天（due == today + 1）仍未拍板/未完成时，经 event_coalescer 轻提一嘴。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import date, datetime, timedelta
from typing import Any

import asyncpg

from . import card_actions as actions, confirm_cards as butler_items, domains
from . import event_coalescer, http_core, mail_projection, recording_text
from .brain import llm as brain_llm
from .seal import Sealer

log = logging.getLogger("hakoniwa.commitment_miner")

STATE_KEY = "commitment_miner.state"
SEEN_CAP = 300
# 一件事可能处于的三种状态。随口吐槽不算其中任何一种，不落库。
DIRECTIONS = ("我答应的", "对方答应的", "未拍板")
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.I | re.S)

_SYSTEM_PROMPT = """你是箱庭后台的「双向约定与半步草稿提炼器」。主人是住在东京的早稻田大学研究生，日常语言含中文、日文、英文（涵盖研究室往来、个人联络、メルカリ煤炉与 eBay 卡牌交易、账务与发货收货）。

请从给定的【待判条目】中，只挑出真正存在「明确双向约定或时限义务」的事项，输出严格 JSON：{"items": [...]}。没有任何真实约定时输出 {"items": []}。宁缺毋滥。

判定准则：
0. 先分清这段话属于下面哪一类，再决定要不要输出。判断依据是「谁向谁、是否说定」，不是话题像不像正事：
   - "我答应的"：主人本人向某个具体的人说定了要做某件具体的事（交付、回复、出席、发货）。说定的标志是有明确的对象和事情；有没有日期不是必要条件。
   - "对方答应的"：某个具体的对方直接向主人说定了要做某件具体的事，需要主人到期核对。
   - "未拍板"：事情在商量，但双方还没有说定由谁做、做什么或什么时候做——开放的决定、待定的安排、还在比较方案。它是一件悬着的事，但**不是任何人的承诺**。
   - 随口吐槽、感慨、抱怨、玩笑：只是在表达情绪或评价，没有要处理的事情。一律不输出，连"未拍板"也不算。
   两条容易混淆的界线：
   - 主人说的是带余地的话（「也许」「可能」「到时候看」「再说吧」「〜かもしれない」）而对方也没有当成承诺来确认 → 是"未拍板"，不是"我答应的"。
   - 主人只是复述、转达或附和别人的安排（别人要去做某事、主人只说「好」「了解」）→ 既不是"我答应的"也不是"对方答应的"；除非主人在其中自己承担了具体的事。
1. 卡片展示字段全程使用自然简体中文：`title`、`what`、`why`、`draft_label` 一律写自然平实的简体中文（即使原录音或来信是日文/英文，也必须转述为中文，严禁直接照搬整句日文当标题或正文）。
2. 严守双向承诺门槛，只提两类与主人本人直接相关的真约定：
   - "我答应的"：必须是主人本人明确答应某人交付材料/回复/出席某次具体安排，或交易平台明确要求主人发货/回评。
   - "对方答应的"：必须是具名对方或交易卖家**直接向主人本人**明确承诺交付/回复/寄出某物，且需要主人到期核对。**严禁**把「第三人 A 向第三人 B 答应去联系 C」（如同学答应老师去联系另一位同学）算作给主人的约定；泛化未知的「说话人」若无上下文印证不要乱认。
   "未拍板"的事只在它确实需要主人拿主意、而且原话里说得很具体时才输出，`direction` 填 "未拍板"，`due` 填 null（没说定的安排没有截止日），不配草稿。
3. 坚决剔除噪音与重复：促销广告、新闻订阅、单纯入账回执、安全/流量提醒、客套寒暄、含【验收】字样的测试语一律忽略；同一件事跨录音块只合并输出 1 条；若与【已在待确认区、已有约定或近期已处理/被拒事项】实质相同，严禁重复输出。
4. 绝不编造截止日期：
   - `due` 只在原录音/来信明确提到具体日期、星期或截止日时填写，且「明天/后天/周五」等相对时间必须按该条目的**录音日期 / 收信日期**换算（不能按 today 误算）；
   - 未明确说日期的一律填 `null`，严禁为了「尽快处理」自行编造明天或周末日期。
5. 半步草稿按需生成，绝不硬编外发邮件：
   - 仅当这件事**确实需要对外发一封回信或留言**（如回复来信、メルカリ取引メッセージ、到期向对方跟进交稿）时才填写 `draft` 与 `draft_label`，且草稿正文按收件方习惯使用自然日/中/英文（no-reply 平台通知写发给交易对方的取引メッセージ，不写「回邮件」）；
   - 若是当面已定好的会议出席、本人自行去窗口办理等无需发信的事项，`draft` 与 `draft_label` 一律留空字符串 `""`，严禁擅自替主人向老师或他人编造「先日はありがとうございました」之类的汇报邮件。

每项字段格式：
{
  "source_ref": "原样照抄输入里的条目编号（如 mail:xxx 或 rec:xxx）",
  "direction": "我答应的、对方答应的、未拍板 三选一",
  "person": "涉及的具名联系人姓名或称呼（如 及川靖广 / 小林），无具名个人则填 null",
  "title": "不超过36字的简体中文人话标题（例：煤炉发货（11-29前）：エレグ SP）",
  "what": "不超过120字的简体中文具体待办或约定内容",
  "due": "YYYY-MM-DD 或 null（按该条目的录音日期/收信日期换算；无明确日期必须填 null）",
  "why": "不超过80字的简体中文，一句话交代来源与依据",
  "evidence_lines": [12, 13],
  "draft_label": "需要发信时写草稿类型（如：メルカリ取引メッセージ草稿 / 日文回信草稿 / 中文跟进留言），无需发信留空字符串",
  "draft": "需要发信时写可直接复制的正文，无需发信留空字符串"
}
注：录音条目务必在 `evidence_lines` 中填入 1–3 个最直接证明该约定的行号整数（对应输入里的 `[L1]`、`[L2]` 编号）；来信条目填 `[]`。"""


def _clip(text: str, n: int) -> str:
    s = " ".join((text or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _parse_json_items(raw: str) -> list[dict[str, Any]] | None:
    """解析模型返回的 JSON 约定列表。空响应、纯文本拒绝或损坏 JSON 返回 None，不推进水位；仅合法 `{"items": []}` 返回 []。"""
    cleaned = _FENCE_RE.sub("", (raw or "").strip()).strip()
    if not cleaned:
        return None
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start >= 0 and end > start:
        cleaned = cleaned[start : end + 1]
    try:
        obj = json.loads(cleaned)
    except ValueError:
        return None
    if not isinstance(obj, dict) or not isinstance(obj.get("items"), list):
        return None
    return [x for x in obj["items"] if isinstance(x, dict)]


async def _load_state(conn: asyncpg.Connection) -> dict[str, list[str]]:
    raw = await conn.fetchval("SELECT value FROM settings WHERE key = $1", STATE_KEY) or ""
    try:
        obj = json.loads(raw) if raw else {}
    except ValueError:
        obj = {}
    return {
        "seen_mail": [str(x) for x in (obj.get("seen_mail") or []) if x][-SEEN_CAP:],
        "seen_rec": [str(x) for x in (obj.get("seen_rec") or []) if x][-SEEN_CAP:],
    }


async def _save_state(conn: asyncpg.Connection, state: dict[str, list[str]]) -> None:
    payload = json.dumps(
        {
            "seen_mail": state.get("seen_mail", [])[-SEEN_CAP:],
            "seen_rec": state.get("seen_rec", [])[-SEEN_CAP:],
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'commitment_miner')
           ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_by = 'commitment_miner', updated_at = now()""",
        STATE_KEY,
        payload,
    )


def _advance(seen: list[str], sigs: list[str]) -> None:
    """把这次处理到的水位记进游标。

    同一条录音的水位只留最新的一条：读了一段又读下一段时替换掉旧的，不一条条往上叠。
    """
    latest = {sig.split(":", 1)[0]: sig for sig in sigs}
    kept = [sig for sig in seen if sig.split(":", 1)[0] not in latest]
    seen[:] = kept[-SEEN_CAP:]
    seen.extend(latest.values())


def _parse_iso_date(raw: Any) -> date | None:
    """原话里写的日期，原样解析。

    这里只判断"是不是一个合法日期"，不按今天裁剪。以前早于今天两天、晚于今天九十天的日期会被清掉：
    于是"三天前该交的"和"三个月后要到期的"都变成了没有日期。日期是事实的一部分，过期与否由别处决定要不要提醒。
    """
    s = str(raw or "").strip()[:10]
    if not s or s.lower() == "null":
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def _format_staged_draft(direction: str, what: str, due: date | None, draft_label: str, draft: str) -> tuple[str, str]:
    clean_draft = (draft or "").strip()
    if not clean_draft:
        return "", ""
    due_txt = due.isoformat() if due else "近期"
    lbl = _clip(draft_label or ("跟进草稿" if direction == "我答应的" else "到期核验要点"), 32)
    did = f"已备好半步草稿（{lbl} · 截止 {due_txt}），未自动外发"
    detail = (
        f"【已提前准备的半步草稿 · {lbl}（仅供核对，未自动发送）】\n"
        f"- 约定方向：{direction}（时限：{due_txt}）\n"
        f"- 事项要点：{what}\n"
        f"- 草稿正文：\n{clean_draft}"
    )
    return did, detail


def _resolve_evidence_text(src: dict[str, Any], item: dict[str, Any]) -> str:
    """录音优先按模型指出的 [L编号] 截取真实原话行，避免永远显示块头无关的前 4 行。"""
    if src.get("kind") == "rec":
        lines = src.get("lines") or []
        offset = int(src.get("line_offset") or 0)   # 这一段之前还有多少行：模型给的是整条录音的行号
        raw_nums = item.get("evidence_lines")
        picked: list[str] = []
        seen_idx: set[int] = set()
        if isinstance(raw_nums, list):
            for n in raw_nums:
                if isinstance(n, bool):
                    continue
                try:
                    idx = int(n) - offset
                except (TypeError, ValueError):
                    continue
                if 1 <= idx <= len(lines) and idx not in seen_idx:
                    seen_idx.add(idx)
                    picked.append(lines[idx - 1])
                    if len(picked) >= 3:
                        break
        if picked:
            return " / ".join(picked)
        quote = _clip(str(item.get("evidence_quote") or ""), 320)
        if quote:
            return quote
    return str(src.get("evidence_text") or "")


async def _stage_commitment(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    key: str,
    title: str,
    why: str,
    direction: str,
    what: str,
    due: date | None,
    did: str,
    detail: str,
    evidence_label: str,
    evidence_text: str,
    today_d: date,
    person_id: int | None = None,
) -> int | None:
    norm_key = butler_items.normalize_key(key, prefix="commit")
    if await conn.fetchval("SELECT 1 FROM butler_items WHERE key = $1 LIMIT 1", norm_key):
        return None
    # 约定的事实和"现在要不要人来处理"是两件事。到期日已经过去的约定照样记下来、保留真实日期，
    # 但落成已过期的留档卡：不进「等你定」、不占待办名额、不会被到期提醒碰到。
    # 以前是整条丢掉，于是"昨天该交的"从记录里消失，过两天再听到也认不出是同一件事。
    already_past = due is not None and due < today_d
    if not already_past and await butler_items.open_count(conn, today_d) >= butler_items.MAX_OPEN:
        return None
    # 没说定的事不是任何人的承诺，不能写成一条约定（约定的方向只有"我答应的 / 对方答应的"）。
    # 它进「等你定」是为了让主人拿主意；点「知道了」只是记下，不往约定里写东西。
    undecided = direction == "未拍板"
    action: dict[str, Any] = (
        {"type": "none"}
        if undecided else
        {
            "type": "add",
            "collection": "promises",
            "data": {
                "direction": direction,
                "what": what[:500],
                **({"due": due.isoformat()} if due else {}),
                **({"person_id": int(person_id)} if person_id else {}),
            },
        }
    )
    if await butler_items.blocked_targets(conn, actions.targets(action, title), "suggested"):
        return None
    choices = (
        [{"label": "知道了", "does": "accept"}, {"label": "不用管", "does": "reject"}, {"label": "过几天再看", "does": "later"}]
        if undecided else
        [{"label": "记进约定", "does": "accept"}, {"label": "不用记", "does": "reject"}, {"label": "过几天再看", "does": "later"}]
    )
    return await butler_items.create(
        conn,
        sealer,
        run_id=None,
        key=norm_key,
        mode="suggested",
        kind="待办",
        title=_clip(title, 72),
        why=_clip(why, 200),
        action=action,
        status="expired" if already_past else "open",
        result=f"这条约定在 {due.isoformat()} 已到期，记下来留档，不需要现在处理" if already_past else "",
        did=did,
        detail=detail[:2000],
        evidence=[{"label": evidence_label, "text": _clip(evidence_text, 320)}],
        choices=choices,
        recommend=0,
        due=due,
    )


_REC_WINDOW_LINES = 60      # 一段最多读多少行
_REC_WINDOW_CHARS = 4200    # 一段最多多少字
_REC_CAND_MAX = 6


def _rec_watermark(sig: str, cid: str) -> int:
    """从游标里读出某条录音已经处理到第几行。没见过是 0。

    游标写成「录音 id:已处理到的行数」。旧版存的是「录音 id:总行数」，形状一样：
    对旧录音它正好等于读完的水位，所以旧状态不用迁移，行为也和以前一致。
    """
    prefix = f"{cid}:"
    if not sig.startswith(prefix):
        return 0
    try:
        return int(sig[len(prefix):])
    except ValueError:
        return 0


def _rec_window(clean_lines: list[str], start: int) -> tuple[list[str], list[str], int]:
    """从第 `start` 行（从 1 数）起读一段。

    返回（这一段的行、带原始行号的提示行、已经读到的行号）。行号是整条录音里的真实行号，
    所以模型引用的 evidence_lines 能对回原文，不因为分段而错位。
    水位一律是"读到了第几行"：读完时等于总行数，之后录音又长了，新增的行下一拍照样会读到。
    """
    lines: list[str] = []
    numbered: list[str] = []
    chars = 0
    pos = start - 1
    while pos < len(clean_lines) and len(lines) < _REC_WINDOW_LINES:
        row = f"[L{pos + 1}] {clean_lines[pos]}"
        if lines and chars + len(row) > _REC_WINDOW_CHARS:
            break
        lines.append(clean_lines[pos])
        numbered.append(row)
        chars += len(row) + 1
        pos += 1
    return lines, numbered, pos


async def _collect_recording_candidates(
    conn: asyncpg.Connection,
    sealer: Sealer,
    today_d: date,
    now_dt: datetime,
    seen_rec: set[str],
) -> tuple[list[dict[str, Any]], list[str]]:
    """近 48 小时录音里还没读完的段。

    以前一条录音只读前 60 行，读完就把整条记成已处理：约定出现在第 90 句时永远看不到。
    现在按段读，游标只记到「确实读过并处理完」的那一行；没读完的下一拍接着读，而且排在最前面，
    免得被不断涌进来的新录音挤掉。
    """
    since = now_dt - timedelta(hours=48)
    chunks = await recording_text.recordings_between(conn, sealer, since=since, order="newest", limit=20)
    started: list[tuple[dict[str, Any], list[str], int, int]] = []   # 读过一部分、还没读完的
    fresh: list[tuple[dict[str, Any], list[str]]] = []                # 还没开始读的
    for idx, ch in enumerate(chunks):
        cid = str(ch.get("id") or ch.get("client_id") or f"idx-{idx}")
        clean_lines: list[str] = []
        for ln in ch.get("lines") or []:
            txt = str(ln.get("text") or "").strip()
            if len(txt) < 5 or "【验收】" in txt or ln.get("voice_hint") == "疑似非人声":
                continue
            who = str(ln.get("who") or "").strip()
            is_self = bool(ln.get("is_self")) or who.lower() in recording_text.SELF_LABELS
            speaker = "我（本人）" if is_self else (who or "说话人")
            clean_lines.append(f"{speaker}：{_clip(txt, 180)}")
        if not clean_lines:
            continue
        done = max((_rec_watermark(sig, cid) for sig in seen_rec if sig.startswith(f"{cid}:")), default=0)
        if done >= len(clean_lines):
            continue                                      # 这条已经读完
        if done > 0:
            started.append((ch, clean_lines, done, idx))
        else:
            fresh.append((ch, clean_lines))

    cands: list[dict[str, Any]] = []
    sigs: list[str] = []

    def take(ch: dict[str, Any], clean_lines: list[str], start: int) -> None:
        cid = str(ch.get("id") or ch.get("client_id"))
        anchor = ch.get("on_date") if isinstance(ch.get("on_date"), date) else today_d
        lines, numbered, watermark = _rec_window(clean_lines, start)
        if not lines:
            return
        cands.append({
            "ref": f"rec:{cid}",
            "kind": "rec",
            "anchor": anchor,
            "lines": lines,
            "line_offset": start - 1,      # 这一段的第 1 行是整条录音的第 start 行
            "prompt_block": f"[rec:{cid}] 录音日期={anchor.isoformat()}\n" + "\n".join(numbered),
            "evidence_label": f"录音（{anchor.isoformat()}）",
            "evidence_text": " / ".join(lines[:3]),
        })
        sigs.append(f"{cid}:{watermark}")

    for ch, clean_lines, done, _idx in started:
        if len(cands) >= _REC_CAND_MAX:
            break
        take(ch, clean_lines, done + 1)
    for ch, clean_lines in fresh:
        if len(cands) >= _REC_CAND_MAX:
            break
        take(ch, clean_lines, 1)
    return cands, sigs


async def _collect_mail_candidates(
    conn: asyncpg.Connection,
    sealer: Sealer,
    seen_mail: set[str],
) -> tuple[list[dict[str, Any]], list[str]]:
    items = await mail_projection.info(conn, sealer, days=7, todo=True, limit=30)
    cands: list[dict[str, Any]] = []
    mids: list[str] = []
    for it in items:
        mid = str(it.get("id") or "").strip()
        if not mid or mid in seen_mail:
            continue
        kind = str(it.get("kind") or "")
        if kind in ("newsletter", "receipt", "security"):
            mids.append(mid)
            continue
        subj = str(it.get("subject") or "").strip()
        summ = str(it.get("summary") or "").strip()
        act = str(it.get("action") or "").strip()
        if "【验收】" in f"{subj} {summ} {act}":
            mids.append(mid)
            continue
        sender = _clip(str(it.get("from") or it.get("domain") or "发件方"), 60)
        raw_due = str(it.get("due") or "").strip()[:10] or "未标明"
        recv_day = str(it.get("received_at") or "").strip()[:10] or "未知"
        mids.append(mid)
        cands.append({
            "ref": f"mail:{mid}",
            "kind": "mail",
            "default_due": raw_due if raw_due != "未标明" else None,
            "prompt_block": (
                f"[mail:{mid}] 收信日期={recv_day} | 发件方={sender} | 分类={kind} | 信面截止={raw_due}\n"
                f"主题：{_clip(subj, 120)}\n摘要：{_clip(summ, 180)}\n建议动作：{_clip(act, 140)}"
            ),
            "evidence_label": f"来信（{_clip(sender, 24)}）",
            "evidence_text": f"{subj} — {summ}",
        })
        if len(cands) >= 10:
            break
    return cands, mids


async def _existing_context(conn: asyncpg.Connection, sealer: Sealer) -> list[str]:
    """汇总当前待确认卡、已有未结约定与近 14 天已处理/被拒/收起的约定卡，避免重复打扰。"""
    out: list[str] = []
    rows = await conn.fetch(
        """SELECT title, due FROM butler_items
           WHERE status IN ('open', 'later')
           ORDER BY id DESC LIMIT 20"""
    )
    for r in rows:
        t = (sealer.open(r["title"]) if r["title"] else "").strip()
        if t:
            d = f"（截止 {r['due'].isoformat()}）" if r["due"] else ""
            out.append(f"- [待确认] {t}{d}")
    decided = await conn.fetch(
        """SELECT title, status, due FROM butler_items
           WHERE key LIKE 'commit:%' AND status IN ('rejected', 'expired', 'accepted', 'done')
             AND coalesce(decided_at, created_at) > now() - interval '14 days'
           ORDER BY coalesce(decided_at, created_at) DESC LIMIT 15"""
    )
    tag_map = {"rejected": "用户已拒", "expired": "已收起", "accepted": "已记入", "done": "已完成"}
    for r in decided:
        t = (sealer.open(r["title"]) if r["title"] else "").strip()
        if t:
            d = f"（截止 {r['due'].isoformat()}）" if r["due"] else ""
            out.append(f"- [{tag_map.get(r['status'], r['status'])}] {t}{d}")
    if await conn.fetchval("SELECT to_regclass('public.promises') IS NOT NULL"):
        proms = await conn.fetch(
            "SELECT what, due FROM promises WHERE NOT done ORDER BY id DESC LIMIT 15"
        )
        for r in proms:
            w = _clip(sealer.open(r["what"]) if r["what"] else "", 80)
            if w:
                d = f"（截止 {r['due'].isoformat()}）" if r["due"] else ""
                out.append(f"- [已有约定] {w}{d}")
    return out


async def _extract_via_llm(
    conn: asyncpg.Connection,
    sealer: Sealer,
    today_d: date,
    cands: list[dict[str, Any]],
) -> list[dict[str, Any]] | None:
    if not cands:
        return []
    cfg = await brain_llm.load_config(conn, sealer)
    if not cfg.ready:
        return None
    weekdays = "一二三四五六日"
    existing = await _existing_context(conn, sealer)
    existing_block = (
        "【已在待确认区、已有约定或近期已处理/被拒事项（切勿重复提炼）】\n" + "\n".join(existing) + "\n\n"
        if existing
        else ""
    )
    user_msg = (
        f"今天日期（today）：{today_d.isoformat()}（周{weekdays[today_d.weekday()]}）\n\n"
        + existing_block
        + "【待判条目】\n" + "\n\n".join(c["prompt_block"] for c in cands)
    )
    transport = getattr(http_core.state, "llm_transport", None)
    client = brain_llm.LLM(cfg, transport=transport, timeout=60.0, purpose="commitment.mine")
    try:
        reply = await client.chat(
            cfg.model(deep=False),
            _SYSTEM_PROMPT,
            [{"role": "user", "content": user_msg}],
            [],
            max_tokens=2048,
        )
    finally:
        await client.aclose()
    return _parse_json_items(reply.text)


async def nudge_due_tomorrow(
    conn: asyncpg.Connection,
    sealer: Sealer,
    today_d: date,
    now_dt: datetime,
) -> int:
    tomorrow = today_d + timedelta(days=1)
    nudged = 0
    rows = await conn.fetch(
        """SELECT id, key, title, why FROM butler_items
           WHERE key LIKE 'commit:%' AND mode = 'suggested' AND status = 'open' AND due = $1
           ORDER BY id ASC LIMIT 6""",
        tomorrow,
    )
    for r in rows:
        ttl = sealer.open(r["title"]) if r["title"] else "明天到期的约定"
        why = sealer.open(r["why"]) if r["why"] else ""
        res = await event_coalescer.ingest_event(
            conn,
            sealer,
            source="commitment",
            kind="due_tomorrow",
            title=f"明天到期还没拍板：{ttl}",
            summary=f"这条约定明天（{tomorrow.isoformat()}）到期，至今还没动过；已在「等你定」(#{r['id']})备好。{why[:120]}",
            urgency="normal",
            payload={"butler_item_id": int(r["id"]), "due": tomorrow.isoformat()},
            dedupe_key=f"commit-t1:{r['key']}:{tomorrow.isoformat()}",
            now=now_dt,
        )
        if not res.get("deduplicated"):
            nudged += 1
    return nudged


async def mine_tick(
    pool: asyncpg.Pool,
    sealer: Sealer,
    today_d: date,
    now_dt: datetime,
) -> dict[str, int]:
    rec_staged = mail_staged = 0
    async with pool.acquire() as conn:
        if not await conn.fetchval("SELECT pg_try_advisory_lock(hashtext('hakoniwa.commitment_miner'))"):
            return {"recording_staged": 0, "mail_staged": 0, "due_tomorrow_nudged": 0}
        try:
            # 尊重用户点击的「这类事别再问我」（如 #665 对「待办」静音）：跳过新卡提炼与模型调用，不吞游标
            if await butler_items.muted_kind(conn, "待办"):
                nudged_n = await nudge_due_tomorrow(conn, sealer, today_d, now_dt)
                return {"recording_staged": 0, "mail_staged": 0, "due_tomorrow_nudged": nudged_n}
            state = await _load_state(conn)
            has_rec = bool(await conn.fetchval("SELECT to_regclass('public.day_recordings') IS NOT NULL"))
            has_mail = await mail_projection.has_mail_info_table(conn)
            rec_cands, rec_sigs = (
                await _collect_recording_candidates(conn, sealer, today_d, now_dt, set(state["seen_rec"]))
                if has_rec else ([], [])
            )
            mail_cands, mail_ids = (
                await _collect_mail_candidates(conn, sealer, set(state["seen_mail"]))
                if has_mail else ([], [])
            )
            all_cands = [*rec_cands, *mail_cands]
            if all_cands:
                extracted = await _extract_via_llm(conn, sealer, today_d, all_cands)
                if extracted is not None:
                    by_ref = {c["ref"]: c for c in all_cands}
                    for item in extracted:
                        ref = str(item.get("source_ref") or "").strip()
                        src = by_ref.get(ref)
                        if src is None:
                            continue
                        direction = str(item.get("direction") or "").strip()
                        if direction not in DIRECTIONS:
                            continue
                        what = _clip(str(item.get("what") or ""), 240)
                        if not what:
                            continue
                        draft = str(item.get("draft") or "").strip()
                        # 日期原样保留。已经过期的约定不在这里丢掉：它是一条发生过的事实，_stage_commitment 会把它留档
                        due = _parse_iso_date(item.get("due") or src.get("default_due"))
                        title = _clip(str(item.get("title") or what), 64)
                        why = _clip(str(item.get("why") or f"从{src['evidence_label']}识别到的{direction}，静默放到等你定核对。"), 180)
                        # 半步草稿是给"现在要去处理"准备的：已经过期的约定只留档，没说定的事也没有可发的信
                        undecided = direction == "未拍板"
                        already_past = due is not None and due < today_d
                        did, detail = _format_staged_draft(
                            direction, what, due, str(item.get("draft_label") or ""), "" if already_past or undecided else draft,
                        )
                        person_name = str(item.get("person") or "").strip()
                        person_id = await domains.find_person(conn, person_name) if person_name else None
                        ev_text = _resolve_evidence_text(src, item)
                        digest = hashlib.sha1(f"{ref}:{direction}:{what[:60]}".encode("utf-8")).hexdigest()[:12]
                        created = await _stage_commitment(
                            conn,
                            sealer,
                            key=f"commit:{src['kind']}:{digest}",
                            title=title,
                            why=why,
                            direction=direction,
                            what=what,
                            due=due,
                            did=did,
                            detail=detail,
                            evidence_label=src["evidence_label"],
                            evidence_text=ev_text,
                            today_d=today_d,
                            person_id=person_id,
                        )
                        if created is not None:
                            if src["kind"] == "rec":
                                rec_staged += 1
                            else:
                                mail_staged += 1
                    # 模型这一轮答完了才推进水位：答不上来（extracted 为 None）时水位不动，下一拍重读同一段
                    _advance(state["seen_rec"], rec_sigs)
                    state["seen_mail"].extend(mail_ids)
                    await _save_state(conn, state)
            elif rec_sigs or mail_ids:
                _advance(state["seen_rec"], rec_sigs)
                state["seen_mail"].extend(mail_ids)
                await _save_state(conn, state)

            nudged_n = await nudge_due_tomorrow(conn, sealer, today_d, now_dt)
        finally:
            await conn.execute("SELECT pg_advisory_unlock(hashtext('hakoniwa.commitment_miner'))")
    return {"recording_staged": rec_staged, "mail_staged": mail_staged, "due_tomorrow_nudged": nudged_n}
