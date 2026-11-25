"""在「人生」里把年轮的待办标成「处理过了」。很多事用户在别处处理完了，没人回年轮关那条待办，它就一直挂在「等你处理」里。

- 整条都处理了：直接取代成一条 verified。结案说明是程序拼的，没有逐字原话，来源记成 agent 报告，不拿按钮名当引文。不调模型。
- 只处理了一部分：一条待办里常常写着好几件事（「待用户：…；待 agent：…」）。用户写一句处理了哪些，
  日常模型起草「还剩什么」，页面给用户看，用户确认了才写进年轮（取代成新的 next）。模型只起草，不落笔。
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

from .brain.llm import LLM, Config, LLMError
from .nenrin import NenrinClient, NenrinError

MAX = 4000


class NextError(Exception):
    pass


async def find(nenrin: NenrinClient, fact_id: int) -> dict[str, Any]:
    for f in await nenrin.facts(["next"]):
        if f["id"] == fact_id:
            return f
    raise NextError(f"年轮 #{fact_id} 已经不是一条还开着的待办了（可能刚被别人改过），刷新看看")


def whole_text(f: dict[str, Any], today: date, note: str = "") -> str:
    head = f"{today.isoformat()} 用户在「人生」确认这条待办已经处理完{('：' + note.strip()) if note.strip() else ''}。原待办 #{f['id']}："
    return head + f["text"][: MAX - len(head) - 1] + ("…" if len(head) + len(f["text"]) > MAX else "")


DRAFT_PROMPT = """年轮里的一条待办（项目「{project}」，#{id}）：
<<<
{text}
>>>
需求说明其中这些已经处理了：
<<<
{note}
>>>
把这条待办改写成「还没处理的部分」：
- 删掉需求说明处理了的那几项，其余的逐字保留（编号可以重排），不要加新内容，不要改写没处理的那些。
- 开头如果有「某某待办（日期…）」这样的说明，保留，把日期改成 {today}。
- 全部都处理了，remaining 就给空字符串。
只输出一个 JSON 对象，不要别的文字：{{"remaining": "改写后的待办全文", "done": "一句话：处理了什么"}}"""


def parse_draft(text: str) -> dict[str, str]:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise NextError("模型没按格式回，再试一次")
    try:
        d = json.loads(m.group(0))
    except ValueError as exc:
        raise NextError("模型没按格式回，再试一次") from exc
    remaining, done = str(d.get("remaining") or "").strip(), str(d.get("done") or "").strip()
    if len(remaining) > MAX:
        raise NextError(f"改写后还有 {len(remaining)} 字，超过 {MAX}，写短一点再试")
    return {"remaining": remaining, "done": done[:200]}


async def draft(cfg: Config, f: dict[str, Any], note: str, today: date, transport=None) -> dict[str, str]:
    if not cfg.ready:
        raise NextError("要先在设置页开启管家（起草要用日常模型）；整条都处理了的不用模型")
    llm = LLM(cfg, transport=transport, timeout=60, purpose="nexts.draft")
    try:
        r = await llm.chat(cfg.model(deep=True), "你帮用户改写一条待办。只输出 JSON。",
                           [{"role": "user", "content": DRAFT_PROMPT.format(project=f["project"], id=f["id"], text=f["text"], note=note.strip(), today=today.isoformat())}],
                           [], max_tokens=4096)
    except LLMError as exc:
        raise NextError(str(exc)) from exc
    finally:
        await llm.aclose()
    out = parse_draft(r.text)
    if out["remaining"] == f["text"].strip():
        raise NextError("没看出哪几项处理了，写具体一点（比如「旧年轮早报已经停了」）")
    return out


async def close(nenrin: NenrinClient, f: dict[str, Any], version: int, today: date, *, remaining: str = "", done: str = "") -> dict[str, Any]:
    if version != f["version"]:
        raise NextError(f"年轮 #{f['id']} 刚被改过（现在是第 {f['version']} 版），刷新看看")
    remaining = remaining.strip()
    # 结案正文是程序拼的（「用户在人生确认…」或模型改写的剩余部分），不是用户当轮原话。
    # 旧待办若是 user_decision，年轮会拒绝用 agent 报告取代；不改标成 user_decision，也不编一句引文。
    args: dict[str, Any] = {"project": f["project"], "supersedes": f["id"], "expected_version": version, "evidence_date": today.isoformat(),
                            "source_kind": "agent_report"}
    if remaining:
        if len(remaining) > MAX:
            raise NextError(f"不超过 {MAX} 字")
        args |= {"category": "next", "text": remaining}
    else:
        args |= {"category": "verified", "text": whole_text(f, today, done)}
    try:
        res = await nenrin.write_fact(**args)
    except NenrinError as exc:
        raise NextError(f"年轮没收：{str(exc)[:300]}") from exc
    return {"fact": (res.get("fact") or {}).get("id"), "category": args["category"]}
