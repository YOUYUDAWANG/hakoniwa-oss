"""卡片与文本基础整理工具（2026-11-23 阶段 2 重构，年轮 ref）。

彻底废除正则文案警察（problems / card_problems / reply_problems / VAGUE_OPTIONS / 退回重写循环），
只保留 URL 校验、依据/选项结构整理、段落拆分与无阻塞文本辅助。语气和表达交还给强模型本身。
"""

from __future__ import annotations

import json
import re
from typing import Any

from .llm import LLM, Config, LLMError

TITLE_MAX = 40
WHY_MAX = 100
ASK_TITLE_MAX = 80
REPLY_MAX_LINES = 6
REPLY_MAX_CHARS = 240
OPTIONS_MAX = 3
OPTION_THEN_MAX = 80
EVIDENCE_MAX, EVIDENCE_LABEL_MAX, EVIDENCE_TEXT_MAX = 8, 12, 400
URL_MAX = 300

REPLY_SEP_RE = re.compile(r"(?m)^\s*---+\s*依据\s*---+\s*$|---依据---")
_URL_RE = re.compile(r"(?:https://[^\s<>\"'`]{4,%d}|/?#/[^\s<>\"'`]{2,%d}|/api/connect/[^\s<>\"'`]{2,%d})" % (URL_MAX, URL_MAX, URL_MAX))


def clean_url(u: Any) -> str:
    """只收 https 完整网址或站内安全跳转路径（#/… 与 /api/connect/…）。"""
    s = str(u or "").strip()
    return s if _URL_RE.fullmatch(s) else ""


def clean_evidence(evidence: Any) -> list[dict[str, str]] | None:
    """把依据整理成 [{label, text}] 列表；None/空串视为空列表。"""
    if evidence is None or evidence == "":
        return []
    if not isinstance(evidence, list):
        return None
    out: list[dict[str, str]] = []
    for e in evidence:
        if not isinstance(e, dict):
            return None
        label, text = str(e.get("label") or "").strip(), str(e.get("text") or "").strip()
        if not label or not text:
            return None
        out.append({"label": label[:EVIDENCE_LABEL_MAX], "text": text[:EVIDENCE_TEXT_MAX]})
    return out[:EVIDENCE_MAX]


def option_notes(raw: Any) -> list[dict[str, str]]:
    """整理选项补充：[{label, then?, url?}]。"""
    out: list[dict[str, str]] = []
    for o in raw if isinstance(raw, list) else []:
        if not isinstance(o, dict):
            continue
        label = str(o.get("label") or "").strip()[:80]
        if not label:
            continue
        n: dict[str, str] = {"label": label}
        if then := str(o.get("then") or "").strip()[:OPTION_THEN_MAX]:
            n["then"] = then
        if url := clean_url(o.get("url")):
            n["url"] = url
        out.append(n)
    return out[:4]


def split_reply(text: str) -> tuple[str, str]:
    raw = (text or "").strip()
    if not raw:
        return "", ""
    parts = REPLY_SEP_RE.split(raw, maxsplit=1)
    return (parts[0].strip(), parts[1].strip()) if len(parts) == 2 else (raw, "")


def compose_reply(main: str, detail: str = "") -> str:
    m, d = (main or "").strip(), (detail or "").strip()
    return f"{m}\n---依据---\n{d}" if d else m


REWORD_SYSTEM = "你把给用户看的一张卡片改写成更容易一眼看懂的中文。只输出 JSON。"


async def reword(cfg: Config, *, kind: str, title: str, why: str, what: str, question: bool, transport=None) -> dict[str, str]:
    """用户点『没看懂』时用日常模型把卡片改写得更清楚（无正则卡关）。"""
    if not cfg.ready:
        raise LLMError("模型网关未就绪，暂时无法改写")
    llm = LLM(cfg, transport=transport, timeout=60, purpose="plain.reword")
    try:
        prompt = (
            f"请把下面这张卡片（{kind}）改写成自然直白的中文（title 一句话，why 一句话），"
            f'只输出 {{"title": "...", "why": "..."}}：\n标题：{title}\n理由：{why}\n动作：{what or "无"}'
        )
        r = await llm.chat(cfg.model(deep=False), REWORD_SYSTEM, [{"role": "user", "content": prompt}], [], max_tokens=600)
        m = re.search(r"\{.*\}", r.text or "", re.S)
        d = json.loads(m.group(0)) if m else {}
        new_t, new_w = str(d.get("title") or "").strip(), str(d.get("why") or "").strip()
        if not new_t:
            raise LLMError("模型未返回有效标题")
        return {"title": new_t, "why": new_w}
    except ValueError as exc:
        raise LLMError(f"改写结果格式异常：{exc}") from exc
    finally:
        await llm.aclose()
