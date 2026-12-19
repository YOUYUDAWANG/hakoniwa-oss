"""历史回填：把 Obsidian、OneNote、Flomo、ChatGPT 这类旧材料一次性灌进「人生」（2026-11-08 用户授权这些源）。

三步，每步幂等、可整批撤：
1. scan + stage：来源适配器把文件读成 Doc，进暂存表 backfill_docs（正文加密，按 sha256 判变没变）。不碰业务表。
2. apply：日记和随笔一比一直写 journal，不调模型；摘抄直写 excerpts。每行带 origin=<source>:<ref>。
3. extract：模型只做抽取，从日记和随笔里抽「人、经历与里程碑、认知结论」三类候选，带原文引用；
   程序做去重（和库里已有的人、事、结论比），写进 people / life_events / conclusions，同样带 origin。
undo(source)：按 origin 整批删掉，用户改过的那几行留着；暂存表清掉 applied / extracted，可以重跑。

模型调用抽象成 ask(system, user) -> (text, tokens_in, tokens_out)，由 cli 用 brain.llm 组装；这里不依赖 brain。
"""

from __future__ import annotations

import difflib
import hashlib
import html
import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

import asyncpg

from . import clock, config, domains, insight, nenrin as _nenrin, portrait
from .seal import Sealer
from .brain import llm as butler_llm
from .db import create_pool

log = logging.getLogger("hakoniwa.backfill")

KINDS = ("diary", "essay", "note", "excerpt", "chat")
DIRECT_JOURNAL = ("diary", "essay")          # 直写 journal 的种类
EXTRACT_KINDS = ("diary", "essay", "chat")   # 要模型抽取的种类；note（讲义、技术笔记）只暂存，供以后喂思考层
TABLES = ("journal", "people", "life_events", "conclusions", "excerpts")
MIN_BODY = 4                                  # 与 OneNote 口径一致：极短日记也保留，只滤真正空模板
Ask = Callable[[str, str], Awaitable[tuple[str, int, int]]]


class BackfillError(Exception):
    pass


@dataclass
class Doc:
    source: str
    ref: str
    kind: str
    on_date: date | None
    title: str
    body: str
    tags: list[str] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def origin(self) -> str:
        return f"{self.source}:{self.ref}"

    @property
    def sha(self) -> str:
        return hashlib.sha256(self.body.encode("utf-8")).hexdigest()


# ---------- 日期 ----------

_FM_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?", re.S)
_DATE_PATTERNS = (
    (re.compile(r"(?<!\d)(\d{4})[-._年](\d{1,2})[-._月](\d{1,2})(?!\d)"), "ymd"),
    (re.compile(r"(?<!\d)(\d{4})(\d{2})(\d{2})(?!\d)"), "ymd"),                      # Day Planner-20220509
    (re.compile(r"\A(\d{1,2})[-._月](\d{1,2})(?:日)?(?:\D|\Z)"), "md"),                  # 7.23.md：没有年
)


def _safe_date(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def date_from_name(stem: str, year_hint: int) -> tuple[date | None, str]:
    """从文件名里认日期：2022-05-06、2022.5.5、20220509、7.23（年取 year_hint）。返回 (日期, 怎么来的)。"""
    for pat, how in _DATE_PATTERNS:
        m = pat.search(stem)
        if not m:
            continue
        if how == "ymd":
            d = _safe_date(int(m[1]), int(m[2]), int(m[3]))
            if d and 1990 <= d.year <= 2100:
                return d, "filename"
        else:
            d = _safe_date(year_hint, int(m[1]), int(m[2]))
            if d:
                return d, "filename+birth_year"
    return None, ""


def date_from_dirs(parts: tuple[str, ...], stem: str) -> date | None:
    """diary/2026/04/27.md 这种：年、月在目录名里，日是文件名。"""
    if len(parts) >= 2 and re.fullmatch(r"\d{4}", parts[-2]) and re.fullmatch(r"\d{1,2}", parts[-1]) and re.fullmatch(r"\d{1,2}", stem):
        return _safe_date(int(parts[-2]), int(parts[-1]), int(stem))
    return None


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """只认最简单的 YAML：key: value 和 key:\\n  - item。拿不准的忽略，不引 yaml 库。"""
    m = _FM_RE.match(text)
    if not m:
        return {}, text
    fm: dict[str, Any] = {}
    key: str | None = None
    for line in m[1].splitlines():
        if not line.strip():
            continue
        if line.startswith((" ", "\t")) and key:
            item = line.strip()
            if item.startswith("- "):
                fm.setdefault(key, [])
                if isinstance(fm[key], list):
                    fm[key].append(item[2:].strip().strip('"'))
            continue
        k, sep, v = line.partition(":")
        if not sep:
            continue
        key = k.strip()
        v = v.strip().strip('"')
        fm[key] = v if v else []
    return fm, text[m.end():]


def _birth(p: Path) -> datetime:
    st = p.stat()
    ts = getattr(st, "st_birthtime", None) or st.st_mtime
    return datetime.fromtimestamp(ts)


# ---------- Obsidian ----------

OBSIDIAN_SKIP_DIRS = {".obsidian", ".trash", "attachments", "0-长期记忆", "copilot", "YOLO", "Copilot提示词"}   # 0-长期记忆 是年轮渲染过去的；copilot、YOLO、Copilot提示词 是插件自带的文件，不是用户写的
OBSIDIAN_DIARY_PREFIXES = ("diary/", "5-日记与规划/")
OBSIDIAN_ESSAY_PREFIXES = ("2-人文社科与随笔/随笔与短论/",)


def obsidian_kind(rel: str) -> str:
    if rel.startswith(OBSIDIAN_DIARY_PREFIXES):
        return "diary"
    if rel.startswith(OBSIDIAN_ESSAY_PREFIXES):
        return "essay"
    return "note"


def obsidian_doc(rel: str, raw: str, born: date, modified: date, *, source: str = "obsidian", has_file: Callable[[str], bool] | None = None) -> Doc | None:
    """一个 Obsidian 文件 → Doc（扫描和 Mac 采集器实时推送共用）。太短、由别的文件整理出来的（frontmatter source_file）返回 None。
    has_file 判断 source_file 指向的文件在不在库里；实时推送时拿不到库，写了 source_file 就一律当整理稿跳过。"""
    rel_parts = tuple(rel.split("/"))
    stem = Path(rel_parts[-1]).stem
    fm, body = parse_frontmatter(raw)
    body = body.strip()
    if len(body) < MIN_BODY:
        return None
    src = fm.get("source_file")
    if isinstance(src, str) and src and (has_file(src) if has_file else True):
        return None   # 由另一份文件整理出来的（比如 GPT 润色过的日记），原稿才算数，不然同一天的结论会成对出现
    kind = obsidian_kind(rel)
    on, how = None, ""
    if isinstance(fm.get("date"), str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", fm["date"]):
        on, how = date.fromisoformat(fm["date"]), "frontmatter"
    if on is None:
        on = date_from_dirs(rel_parts[:-1], stem)
        how = "dirs" if on else ""
    if on is None:
        on, how = date_from_name(stem, born.year)
    if on is None:
        on, how = born, "birthtime"
    tags = [t for t in (fm.get("tags") or []) if isinstance(t, str)] if isinstance(fm.get("tags"), list) else []
    title = fm.get("title") if isinstance(fm.get("title"), str) and fm.get("title") else ("" if kind == "diary" and how != "birthtime" else stem)
    if kind == "diary" and re.fullmatch(r"[\d\-._年月日 ]+", stem or ""):
        title = ""
    return Doc(source, rel, kind, on, title, body, tags,
               {"date_from": how, "chars": len(body), "born": born.isoformat(), "modified": modified.isoformat()})


def obsidian_skipped(rel_parts: tuple[str, ...]) -> bool:
    return any(part in OBSIDIAN_SKIP_DIRS or part.startswith(".") for part in rel_parts[:-1])


def scan_obsidian(root: Path, source: str = "obsidian") -> list[Doc]:
    """读一个 Obsidian 库：日记按文件名或目录认日期；随笔和笔记用 frontmatter 的 date，没有就用文件创建时间。"""
    root = Path(root)
    if not root.is_dir():
        raise BackfillError(f"不是目录：{root}")
    docs: list[Doc] = []
    for p in sorted(root.rglob("*.md")):
        rel_parts = p.relative_to(root).parts
        if obsidian_skipped(rel_parts):
            continue
        rel = "/".join(rel_parts)
        try:
            raw = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError) as exc:
            log.warning("读不了 %s：%s", rel, exc)
            continue
        d = obsidian_doc(rel, raw, _birth(p).date(), datetime.fromtimestamp(p.stat().st_mtime).date(), source=source, has_file=lambda f: (root / f).is_file())
        if d is not None:
            docs.append(d)
    return docs


# ---------- OneNote ----------
# 吃的是 Graph 导出脚本写出来的 Markdown 文件夹：笔记本/分区组…/分区/页.md，frontmatter 带 title、created、modified、onenote_id。

ONENOTE_DIARY_PARTS = {"diary", "日记", "日記"}    # 路径里有这一级的整组都是日记
ONENOTE_EXCERPT_PARTS = {"摘抄"}
ONENOTE_TZ = timezone(timedelta(hours=9))          # created 是 UTC，按东九区落到哪一天
ONENOTE_MIN_DIARY = 4                              # 日记分区里一两句话的短日记也是日记（2020 年的 niki 分区大半不足 20 字），只有空页不要
_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_DATE_ONLY_RE = re.compile(r"[\d\-._/年月日 :：星期周一二三四五六日天()（）]+")


def onenote_kind(rel_parts: tuple[str, ...]) -> str:
    folders = {p.strip().lower() for p in rel_parts[:-1]}
    if folders & ONENOTE_DIARY_PARTS:
        return "diary"
    if folders & ONENOTE_EXCERPT_PARTS:
        return "excerpt"
    return "note"


def _iso_day(value: Any) -> date | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (dt.astimezone(ONENOTE_TZ) if dt.tzinfo else dt).date()


def onenote_doc(rel: str, raw: str, *, source: str = "onenote") -> Doc | None:
    """一页 OneNote → Doc。日记的日期先认页标题（2022.5.5、7.23 这类，年取创建年份），认不出用创建时间；图片链接去掉。"""
    rel_parts = tuple(rel.split("/"))
    fm, body = parse_frontmatter(raw)
    body = re.sub(r"\n{3,}", "\n\n", _MD_IMAGE_RE.sub("", body)).strip()
    kind = onenote_kind(rel_parts)
    if len(body) < (MIN_BODY if kind == "note" else ONENOTE_MIN_DIARY if kind == "diary" else 1):
        return None
    title = fm.get("title") if isinstance(fm.get("title"), str) else ""
    title = title or Path(rel_parts[-1]).stem
    created, modified = _iso_day(fm.get("created")), _iso_day(fm.get("modified"))
    on, how = (None, "")
    if kind == "diary":
        on, how = date_from_name(title, (created or clock.today()).year)
        if on and created and on > created + timedelta(days=2):
            on, how = None, ""      # 标题里的日子比建页还晚：多半是只有月日、年份猜错了，或者标题不是日期
    if on is None and created:
        on, how = created, "created"
    if kind == "diary" and (_DATE_ONLY_RE.fullmatch(title) or title.startswith("无标题")):
        title = ""
    meta = {"date_from": how, "chars": len(body), "born": created.isoformat() if created else "", "modified": modified.isoformat() if modified else "",
            "onenote_id": fm.get("onenote_id") if isinstance(fm.get("onenote_id"), str) else ""}
    return Doc(source, rel, kind, on, title, body, [], meta)


def scan_onenote(root: Path, source: str = "onenote") -> list[Doc]:
    root = Path(root)
    if not root.is_dir():
        raise BackfillError(f"不是目录：{root}")
    docs: list[Doc] = []
    for p in sorted(root.rglob("*.md")):
        rel_parts = p.relative_to(root).parts
        if any(part.startswith((".", "_")) for part in rel_parts[:-1]):
            continue
        try:
            raw = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError) as exc:
            log.warning("读不了 %s：%s", "/".join(rel_parts), exc)
            continue
        d = onenote_doc("/".join(rel_parts), raw, source=source)
        if d is not None:
            docs.append(d)
    return docs


# ---------- Flomo ----------
# 吃的是 flomo 官方「导出全部笔记」解压后的目录（里面一个 HTML，每条 memo 一个 div.memo）。

_FLOMO_MEMO_RE = re.compile(r'<div class="memo">\s*<div class="time">(.*?)</div>\s*<div class="content">(.*?)</div>\s*<div class="files">', re.S)
_FLOMO_TAG_RE = re.compile(r"(?<![\w/])#([^\s#]+)")


def _html_text(fragment: str) -> str:
    t = re.sub(r"<li[^>]*>", "- ", fragment)
    t = re.sub(r"</(p|li|div|h\d)>|<br\s*/?>", "\n", t)
    t = html.unescape(re.sub(r"<[^>]+>", "", t))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(line.strip() for line in t.splitlines())).strip()


def flomo_docs(page: str, *, source: str = "flomo") -> list[Doc]:
    docs: list[Doc] = []
    seen: set[str] = set()
    for m in _FLOMO_MEMO_RE.finditer(page):
        stamp, body = m[1].strip(), _html_text(m[2])
        if not body:
            continue
        try:
            on = datetime.strptime(stamp[:10], "%Y-%m-%d").date()
        except ValueError:
            on = None
        ref = f"{stamp}#{hashlib.sha256(body.encode('utf-8')).hexdigest()[:8]}"
        if ref in seen:
            continue
        seen.add(ref)
        tags = sorted(set(_FLOMO_TAG_RE.findall(body)))
        docs.append(Doc(source, ref, "excerpt", on, "", body, tags, {"date_from": "flomo_time" if on else "", "chars": len(body)}))
    return docs


def scan_flomo(root: Path, source: str = "flomo") -> list[Doc]:
    root = Path(root)
    pages = [root] if root.is_file() else sorted(root.rglob("*.html")) if root.is_dir() else []
    if not pages:
        raise BackfillError(f"没找到 flomo 导出的 HTML：{root}")
    docs: list[Doc] = []
    for p in pages:
        docs += flomo_docs(p.read_text(encoding="utf-8"), source=source)
    return docs


SCANNERS: dict[str, Callable[[Path], list[Doc]]] = {"obsidian": scan_obsidian, "onenote": scan_onenote, "flomo": scan_flomo}


# ---------- 暂存 ----------

async def stage(conn: asyncpg.Connection, sealer: Sealer, docs: list[Doc], *, prune: bool = False) -> dict[str, int]:
    """进暂存表。同一 (source, ref) 正文没变就跳过；变了更新正文并保留 applied（apply 时会把 journal 那条也更新）。
    prune=True：这个来源里这次没扫到的材料（文件删了、改名了、被新规则跳过了）连同它直写的那一行一起删掉，用户改过的那行留着。"""
    out = {"new": 0, "changed": 0, "same": 0, "pruned": 0}
    if prune and docs:
        source = docs[0].source
        refs = [d.ref for d in docs]
        gone = await conn.fetch("SELECT id, ref, applied FROM backfill_docs WHERE source=$1 AND NOT (ref = ANY($2::text[]))", source, refs)
        for g in gone:
            await drop_doc(conn, source, g["ref"])
            out["pruned"] += 1
    for d in docs:
        if d.kind not in KINDS:
            raise BackfillError(f"未知种类 {d.kind}")
        row = await conn.fetchrow("SELECT id, sha256 FROM backfill_docs WHERE source=$1 AND ref=$2", d.source, d.ref)
        if row and row["sha256"] == d.sha:
            out["same"] += 1
            continue
        sealed = sealer.seal(d.body)
        if row:
            await conn.execute("""UPDATE backfill_docs SET kind=$2, on_date=$3, title=$4, body=$5, tags=$6, meta=$7, sha256=$8,
                                  extracted=NULL, extract_error='', updated_at=now() WHERE id=$1""",
                               row["id"], d.kind, d.on_date, d.title, sealed, ",".join(d.tags), d.meta, d.sha)
            out["changed"] += 1
        else:
            await conn.execute("""INSERT INTO backfill_docs(source, ref, kind, on_date, title, body, tags, meta, sha256)
                                  VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)""",
                               d.source, d.ref, d.kind, d.on_date, d.title, sealed, ",".join(d.tags), d.meta, d.sha)
            out["new"] += 1
    return out


async def drop_doc(conn: asyncpg.Connection, source: str, ref: str) -> bool:
    """一份材料没了（文件删了、改名了）：连同它直写和抽出来的行一起删，用户改过的那行留着。返回暂存表里有没有这份。"""
    g = await conn.fetchrow("SELECT id, applied FROM backfill_docs WHERE source=$1 AND ref=$2", source, ref)
    if g is None:
        return False
    async with conn.transaction():
        applied = g["applied"] or {}
        for table in ("journal", "excerpts"):
            if applied.get(table):
                await conn.execute(f"DELETE FROM {table} WHERE id=$1 AND origin=$2 AND updated_at <= created_at + interval '2 seconds'",
                                   int(applied[table]), f"{source}:{ref}")
        for table in ("people", "life_events", "conclusions"):
            await conn.execute(f"DELETE FROM {table} WHERE origin=$1 AND updated_at <= created_at + interval '2 seconds'", f"{source}:{ref}")
        await conn.execute("DELETE FROM backfill_docs WHERE id=$1", g["id"])
    return True


def _journal_body(title: str, body: str) -> str:
    text = f"{title}\n\n{body}" if title else body
    return text[: domains.MAX_LONG]


async def apply_direct(conn: asyncpg.Connection, sealer: Sealer, source: str, actor: str, *, limit: int | None = None) -> dict[str, int]:
    """日记和随笔直写 journal（随笔加标签「随笔」），摘抄直写 excerpts。已写过且正文变了的，更新那一行。"""
    out = {"journal": 0, "excerpts": 0, "updated": 0, "skipped_no_date": 0}
    rows = await conn.fetch("""SELECT * FROM backfill_docs WHERE source=$1 AND kind = ANY($2::text[])
                               AND (applied IS NULL OR (applied->>'sha') IS DISTINCT FROM sha256) ORDER BY on_date NULLS LAST, id""",
                            source, list(DIRECT_JOURNAL) + ["excerpt"])
    jc, xc = domains.get_collection("journal"), domains.get_collection("excerpts")
    for r in rows[: limit or None]:
        if r["on_date"] is None:
            out["skipped_no_date"] += 1
            continue
        body = sealer.open(r["body"])
        tags = [t for t in (r["tags"] or "").split(",") if t]
        applied = dict(r["applied"] or {})
        if applied.get("merged") and r["kind"] != "excerpt":
            out["skipped_merged"] = out.get("skipped_merged", 0) + 1   # 这一篇已合并进同日的另一行（merge_same_day_journal），不再按暂存正文覆盖合并后的正文
            continue
        async with conn.transaction():
            if r["kind"] == "excerpt":
                data = {"on_date": r["on_date"].isoformat(), "text": body[: domains.MAX_LONG], "source_ref": r["title"], "tags": ",".join(tags)}
                if applied.get("excerpts"):
                    await domains.update(conn, xc, int(applied["excerpts"]), data, sealer, actor=actor)
                    out["updated"] += 1
                else:
                    item = await domains.create(conn, xc, data, sealer, actor, f"backfill:{source}")
                    await conn.execute("UPDATE excerpts SET origin=$2 WHERE id=$1", item["id"], f"{source}:{r['ref']}")
                    applied["excerpts"] = item["id"]
                    out["excerpts"] += 1
            else:
                if r["kind"] == "essay" and "随笔" not in tags:
                    tags.append("随笔")
                data = {"on_date": r["on_date"].isoformat(), "body": _journal_body(r["title"], body), "tags": ",".join(tags)}
                if applied.get("journal"):
                    await domains.update(conn, jc, int(applied["journal"]), data, sealer, actor=actor)
                    out["updated"] += 1
                else:
                    item = await domains.create(conn, jc, data, sealer, actor, f"backfill:{source}")
                    await conn.execute("UPDATE journal SET origin=$2 WHERE id=$1", item["id"], f"{source}:{r['ref']}")
                    applied["journal"] = item["id"]
                    out["journal"] += 1
            applied["sha"] = r["sha256"]
            await conn.execute("UPDATE backfill_docs SET applied=$2, updated_at=now() WHERE id=$1", r["id"], applied)
    return out


# ---------- 抽取 ----------

EXTRACT_SYSTEM = """你在帮一个人整理他自己多年前写的日记和随笔，从一篇里抽出三类东西，输出 JSON，不输出别的。
只抽文中明确写了的，不推断、不补全、不编日期；没有就给空数组。人名、地名照原文写。
{
  "people": [{"name": "文中出现的人（真名或称呼）", "relation": "家人|伴侣|朋友|伙伴|合伙人|同事|老师|客户|其他", "note": "文中关于这个人的一两句话", "quote": "原文里提到他的一小段"}],
  "events": [{"on_date": "YYYY-MM-DD（文中明确的日期，或就是这篇的日期）", "title": "发生了什么，不超过 40 字", "kind": "里程碑|学业|工作|旅行|生活|健康|人际|其他",
              "place": "地点，没有留空", "people": "一起的人，逗号分隔，没有留空", "detail": "一两句细节", "quote": "原文片段"}],
  "conclusions": [{"title": "作者自己得出的看法、原则或决定，一句话，不超过 60 字", "domain": "目标|人|经历|健康|钱|综合", "body": "依据：原文里的话", "quote": "原文片段"}]
}
规则：
- people 只收作者生活里真实往来的具体的人（有名字或固定称呼），不收「老师们」「同学」这类泛称，不收作者自己，不收名人、作者、网红这类公众人物。
  家人用统一称呼：妈妈、爸爸、哥哥、姐姐、弟弟、妹妹、爷爷、奶奶、外公、外婆（「我妈」「母亲」「妈」都写成「妈妈」；「爸爸妈妈」拆成两个人）。
- events 只收多年后回看仍值得记得的事：里程碑、开始或结束一段学业工作、搬家、旅行、重要的购置、就医或开始用药、和重要的人的见面、生日、做出并执行了的决定。
  不收日常琐事：几点起床、吃了什么、上了一节普通的课、打了一下午游戏、在家待了一天。拿不准就问自己「三年后还值得记得吗」。
- conclusions 只收作者自己明确表达的结论（「我发现…」「以后要…」「我认为…」），不收引用别人的话，不收一时的情绪。
- 每类最多 6 条。拿不准宁可不抽。"""


# 内容被拦：模型对这段返回空，或网关明确说是内容过滤 / 安全拦截。整篇被拦就切段再抽，被拦的段跳过；
# 每段都被拦才记成 degraded=blocked（已处理、没抽到）。模型回了不是 JSON 的话、网络断了、网关 5xx，不降级，只记失败。
# 协议结构错误不是内容过滤：缺 choices / message、响应不是一条模型回复。旧逻辑把「网关回的格式不对」一律当成被拦，
# 写成 extracted 非空、degraded=blocked，并清空 extract_error。这种行 doc_outcome 判成 blocked，
# protocol_docs 和 failed_docs 都不选，--retry-failed 也要求 extracted 为空，所以自动重抽选不中。
# 新的协议错误必须另记：extract_error 留着原因，extracted 置空。已经落成旧形态的，只有 repair/extract 点名编号才重抽，例如 291,292,344。
# 不点名就不重抽：这种行和真的内容拦截在库里长得一样，自动全选会把内容拦截也重抽一遍。
# 兼容网关的结构异常载荷里常有 safetyRatings.blocked=false、unblocked、token blocked，或字段文字里的「拦截」。
# 这些不是内容过滤。异常已经标明「协议结构错误：」或「网关回的不是模型回复」时按协议错误算，尾部 blob 不能翻案。
# 点名重抽旧卡住行时若是临时失败（503、连接中断、不是 JSON），必须把空壳 extracted 置空并留下错误。
# 只写错误会变成 extracted 非空且错误非空：failed / protocol / legacy 都选不中，再传编号也回不来；状态还会继续显示成内容被拦。
PROTOCOL_PREFIX = "协议结构错误："
_PROTOCOL_HINTS = ("协议结构错误", "网关回的格式不对", "不是模型回复", "缺 choices", "缺 message", "no choices", "no message")
_CONTENT_HINTS = ("content_filter", "content filter", "prohibited", "内容被拦", "内容过滤", "安全拦截", "拦截")
_EXPLICIT_PROTOCOL = (PROTOCOL_PREFIX, "网关回的不是模型回复")
SEGMENT_CHARS = 1800


class Blocked(BackfillError):
    """这段内容被安全策略拦下，或模型返回了空。"""


class ProtocolError(BackfillError):
    """网关回的不是一条模型回复。不是内容过滤。"""


def _has_hint(text: str, hints: tuple[str, ...]) -> bool:
    raw = text or ""
    low = raw.lower()
    return any(h in low or h in raw for h in hints)


def _has_content_hint(text: str) -> bool:
    """内容过滤字样。unblocked、"blocked": false、token blocked 不是内容被拦。"""
    raw = text or ""
    low = raw.lower()
    if _has_hint(raw, _CONTENT_HINTS):
        return True
    scrubbed = re.sub(r"unblocked", " ", low)
    scrubbed = re.sub(r"token\s+blocked", " ", scrubbed)
    scrubbed = re.sub(r"""["']blocked["']\s*:\s*false\b""", " ", scrubbed)
    return re.search(r"\bblocked\b", scrubbed) is not None


def _explicit_protocol(text: str) -> bool:
    return any(marker in (text or "") for marker in _EXPLICIT_PROTOCOL)


def is_protocol(exc: BaseException) -> bool:
    """缺 choices / message、响应不是模型回复。
    已经标明的协议结构（专用异常、协议结构错误：、网关回的不是模型回复）优先，
    尾部载荷里的 blocked / 拦截 不能把它翻成内容拦截。"""
    if isinstance(exc, ProtocolError):
        return True
    if isinstance(exc, Blocked):
        return False
    text = str(exc)
    if _explicit_protocol(text):
        return True
    if _has_content_hint(text):
        return False
    return _has_hint(text, _PROTOCOL_HINTS)


def is_blocked(exc: BaseException) -> bool:
    """只有内容过滤、安全拦截、模型返回空。协议结构错误不是被拦。"""
    if isinstance(exc, Blocked):
        return True
    if is_protocol(exc):
        return False
    return _has_content_hint(str(exc))


def protocol_error_text(exc: BaseException) -> str:
    raw = str(exc).strip()
    if raw.startswith(PROTOCOL_PREFIX):
        return raw
    return f"{PROTOCOL_PREFIX}{raw}"


def doc_outcome(degraded: str, extract_error: str, has_extracted: bool) -> str:
    """一篇暂存的抽取状态。不能只看 extracted 有没有值、extract_error 空不空。
    ok 抽成；partial 部分降级；blocked 内容被拦；protocol 协议结构错误；failed 其他失败；pending 还没抽。
    旧逻辑误记的协议错误也落在 blocked 里（extracted 非空、degraded=blocked、extract_error 为空），和真的内容拦截分不开。
    非协议的 extract_error 只要还在，就是失败：degraded=blocked 的空壳不能把 503 或非 JSON 盖住。"""
    err = extract_error or ""
    deg = degraded or ""
    if deg == "protocol" or (err and is_protocol(RuntimeError(err))):
        return "protocol"
    if err:
        return "failed"
    if deg == "blocked":
        return "blocked"
    if deg.startswith("segments:"):
        return "partial"
    if has_extracted:
        return "ok"
    return "pending"


def legacy_stuck(degraded: str, extract_error: str, has_extracted: bool) -> bool:
    """旧逻辑留下的卡住行：extracted 非空、degraded=blocked、extract_error 为空。
    doc_outcome 判 blocked。只有调用方点名编号时才拿去重抽。"""
    return bool(has_extracted) and (degraded or "") == "blocked" and not (extract_error or "")


def segments(body: str, size: int = SEGMENT_CHARS) -> list[str]:
    """按段落攒成不超过 size 字的几段；单段太长的硬切。"""
    out: list[str] = []
    cur = ""
    for para in re.split(r"\n\s*\n", body):
        para = para.strip()
        while len(para) > size:
            if cur:
                out.append(cur)
                cur = ""
            out.append(para[:size])
            para = para[size:]
        if cur and len(cur) + len(para) + 2 > size:
            out.append(cur)
            cur = ""
        cur = f"{cur}\n\n{para}" if cur else para
    if cur.strip():
        out.append(cur)
    return out


async def _ask_extract(ask: Ask, row: asyncpg.Record, body: str, when: str) -> tuple[dict[str, Any], int, int, str]:
    """调模型抽一篇。返回（抽到的 JSON、入 token、出 token、降级说明）。长文不截断，整篇超长走分段抽全。"""
    head = f"这篇写于 {when}" + (f"，标题「{row['title']}」" if row["title"] else "")
    if len(body) <= 32000:
        try:
            text, tin, tout = await ask(EXTRACT_SYSTEM, f"{head}。\n<<<\n{body}\n>>>")
            if not (text or "").strip():
                raise Blocked("模型返回空（网关拦截）")
            return _parse_json(text), tin, tout, ""
        except Exception as exc:  # noqa: BLE001 — 只有内容被拦才降级；协议结构错误另记，不切段
            if is_protocol(exc):
                raise ProtocolError(protocol_error_text(exc)) from exc
            if not is_blocked(exc):
                raise
    parts = segments(body)
    merged: dict[str, list[Any]] = {"people": [], "events": [], "conclusions": []}
    tin = tout = ok = 0
    for i, seg in enumerate(parts, 1):
        try:
            text, a, b = await ask(EXTRACT_SYSTEM, f"{head}（只给你这篇的第 {i}/{len(parts)} 段）。\n<<<\n{seg}\n>>>")
            if not (text or "").strip():
                raise Blocked("模型返回空（网关拦截）")
            part = _parse_json(text)
        except Exception as exc:  # noqa: BLE001
            if is_protocol(exc):
                raise ProtocolError(protocol_error_text(exc)) from exc
            if not is_blocked(exc):
                raise
            continue
        ok += 1
        tin, tout = tin + a, tout + b
        for k in merged:
            merged[k] += [x for x in (part.get(k) or []) if isinstance(x, dict)]
    return merged, tin, tout, f"segments:{ok}/{len(parts)}" if ok else "blocked"


def _parse_json(text: str) -> dict[str, Any]:
    t = text.strip()
    t = re.sub(r"\A```(?:json)?\s*|\s*```\Z", "", t, flags=re.S).strip()
    start, end = t.find("{"), t.rfind("}")
    if start < 0 or end < 0:
        raise BackfillError("模型没有返回 JSON")
    try:
        data = json.loads(t[start:end + 1])
    except json.JSONDecodeError as exc:
        raise BackfillError(f"模型返回的 JSON 解析失败：{exc}") from exc
    if not isinstance(data, dict):
        raise BackfillError("模型返回的不是对象")
    return data


def _ratio(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, (a or "").strip(), (b or "").strip()).ratio()


def _choice(value: Any, choices: tuple[str, ...], fallback: str) -> str:
    v = str(value or "").strip()
    return v if v in choices else fallback


FAMILY_ALIASES = {
    "妈妈": ("妈妈", "母亲", "我妈", "妈", "老妈", "母", "妈咪"),
    "爸爸": ("爸爸", "父亲", "我爸", "爸", "老爸", "父"),
    "爷爷": ("爷爷", "祖父"), "奶奶": ("奶奶", "祖母"), "外公": ("外公", "外祖父", "姥爷"), "外婆": ("外婆", "外祖母", "姥姥"),
    "哥哥": ("哥哥", "哥", "我哥"), "姐姐": ("姐姐", "姐", "我姐"), "弟弟": ("弟弟", "弟", "我弟"), "妹妹": ("妹妹", "妹", "我妹"),
}
_FAMILY_LOOKUP = {alias: canon for canon, aliases in FAMILY_ALIASES.items() for alias in aliases}


def canonical_name(name: str) -> str:
    """家人的各种叫法归成一个：我妈、母亲、妈 → 妈妈。别的名字原样返回。"""
    n = name.strip()
    return _FAMILY_LOOKUP.get(n, n)


class _Known:
    """库里已有的人、事、结论，用来去重；本轮新写的也加进来。"""

    def __init__(self, people: list[dict[str, Any]], events: list[dict[str, Any]], conclusions: list[dict[str, Any]]):
        self.people = people
        self.events = events
        self.conclusions = conclusions

    def person(self, name: str) -> int | None:
        n = canonical_name(name)
        if not n:
            return None
        for p in self.people:
            names = [canonical_name(p["name"])] + [canonical_name(a) for a in domains.split_aka(p.get("aka"))]
            if any(n == x or (len(n) >= 2 and len(x) >= 2 and (n in x or x in n)) for x in names):
                return p["id"]
        return None

    def event(self, on: date, title: str) -> int | None:
        for e in self.events:
            if abs((e["on_date"] - on).days) <= 3 and _ratio(e["title"], title) >= 0.75:
                return e["id"]
        return None

    def conclusion(self, title: str) -> int | None:
        for c in self.conclusions:
            if _ratio(c["title"], title) >= 0.8:
                return c["id"]
        return None


async def _load_known(conn: asyncpg.Connection) -> _Known:
    people = [dict(r) for r in await conn.fetch("SELECT id, name, aka FROM people")]
    events = [dict(r) for r in await conn.fetch("SELECT id, on_date, title FROM life_events")]
    conclusions = [dict(r) for r in await conn.fetch("SELECT id, title FROM conclusions")]
    return _Known(people, events, conclusions)


async def extract_one(conn: asyncpg.Connection, sealer: Sealer, ask: Ask, row: asyncpg.Record, known: _Known, actor: str, source: str) -> dict[str, Any]:
    body = sealer.open(row["body"])
    when = row["on_date"].isoformat() if row["on_date"] else "不详"
    data, tin, tout, degraded = await _ask_extract(ask, row, body, when)
    origin = f"{source}:{row['ref']}"
    result: dict[str, Any] = {"people": [], "people_matched": [], "life_events": [], "events_matched": [], "conclusions": [], "conclusions_matched": [],
                              "tokens_in": tin, "tokens_out": tout}
    if degraded:
        result["degraded"] = degraded   # 记在 extracted 里：这篇不是正常抽的（整篇被网关拦了，或只抽到几段），要复盘时一查便知
    pc, ec, cc = domains.get_collection("people"), domains.get_collection("life_events"), domains.get_collection("conclusions")
    async with conn.transaction():
        for p in (data.get("people") or []):
            if not isinstance(p, dict) or not str(p.get("name") or "").strip():
                continue
            name = canonical_name(str(p["name"]))[:60]
            if (pid := known.person(name)) is not None:
                result["people_matched"].append(pid)
                continue
            note = " ".join(x for x in (str(p.get("note") or "").strip(), f"（{when} 的日记：{str(p.get('quote') or '').strip()}）" if p.get("quote") else "") if x)
            item = await domains.create(conn, pc, {"name": name, "relation": _choice(p.get("relation"), domains.RELATIONS, "其他"), "note": note[: domains.MAX_LONG]},
                                        sealer, actor, f"backfill:{source}")
            await conn.execute("UPDATE people SET origin=$2 WHERE id=$1", item["id"], origin)
            known.people.append({"id": item["id"], "name": name, "aka": ""})
            result["people"].append(item["id"])
        for e in (data.get("events") or []):
            if not isinstance(e, dict) or not str(e.get("title") or "").strip():
                continue
            on_raw = str(e.get("on_date") or "").strip()
            on = date.fromisoformat(on_raw) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", on_raw) and _safe_date(*map(int, on_raw.split("-"))) else row["on_date"]
            if on is None:
                continue
            title = str(e["title"]).strip()[:120]
            if (eid := known.event(on, title)) is not None:
                result["events_matched"].append(eid)
                continue
            detail = " ".join(x for x in (str(e.get("detail") or "").strip(), f"原文：{str(e.get('quote') or '').strip()}" if e.get("quote") else "") if x)
            item = await domains.create(conn, ec, {"on_date": on.isoformat(), "title": title, "kind": _choice(e.get("kind"), ec.field("kind").choices, "其他"),
                                                   "place": str(e.get("place") or "").strip()[:200], "people": str(e.get("people") or "").strip()[:200],
                                                   "detail": detail[: domains.MAX_LONG]}, sealer, actor, f"backfill:{source}")
            await conn.execute("UPDATE life_events SET origin=$2 WHERE id=$1", item["id"], origin)
            known.events.append({"id": item["id"], "on_date": on, "title": title})
            result["life_events"].append(item["id"])
        for c in (data.get("conclusions") or []):
            if not isinstance(c, dict) or not str(c.get("title") or "").strip():
                continue
            title = str(c["title"]).strip()[:160]
            if (cid := known.conclusion(title)) is not None:
                result["conclusions_matched"].append(cid)
                continue
            body_text = " ".join(x for x in (str(c.get("body") or "").strip(), f"原文：{str(c.get('quote') or '').strip()}" if c.get("quote") else "") if x)
            item = await domains.create(conn, cc, {"domain": _choice(c.get("domain"), cc.field("domain").choices, "综合"),
                                                   "on_date": (row["on_date"] or clock.today()).isoformat(), "title": title, "body": body_text[: domains.MAX_LONG]},
                                        sealer, actor, f"backfill:{source}")
            await conn.execute("UPDATE conclusions SET origin=$2 WHERE id=$1", item["id"], origin)
            known.conclusions.append({"id": item["id"], "title": title})
            result["conclusions"].append(item["id"])
        await conn.execute("UPDATE backfill_docs SET extracted=$2, extract_error='', updated_at=now() WHERE id=$1", row["id"], result)
    return result


def _extract_cond(args: list[Any], *, retry_failed: bool, ids: list[int] | None, force_ids: list[int]) -> str:
    """args 里已经有 source、kinds。force_ids 是这一次查出来的（协议错误，或点名的旧卡住行），抽完要重查。
    点名时不能只要求 extracted 为空：旧卡住行的 extracted 是非空的。"""
    cond = "extracted IS NULL" + ("" if (retry_failed or ids) else " AND extract_error = ''")
    if ids:
        args.append(list(ids))
        cond += f" AND id = ANY(${len(args)}::bigint[])"
    if force_ids:
        args.append(list(force_ids))
        cond = f"({cond} OR id = ANY(${len(args)}::bigint[]))"
    return cond


async def _force_extract_ids(conn: asyncpg.Connection, ids: list[int] | None, *, retry_failed: bool) -> list[int]:
    """extracted 已经非空、这次仍要重抽的编号。协议错误在重试失败或点名时都算；旧卡住行只有点名才算。"""
    proto = await protocol_docs(conn, ids) if (retry_failed or ids) else []
    return sorted(set(proto) | set(await legacy_stuck_docs(conn, ids)))


async def extract(conn: asyncpg.Connection, sealer: Sealer, ask: Ask, source: str, actor: str, *, limit: int = 50, retry_failed: bool = False,
                  ids: list[int] | None = None) -> dict[str, Any]:
    """对还没抽过的日记和随笔逐篇调模型。一篇失败只记在那一行，不影响其他；limit 控制这一轮花多少。
    ids：只处理这几行（暂存表编号），连抽失败的也重试——线上修复失败篇目用。被网关拦的篇目会降级抽（见 _ask_extract）。
    协议结构错误即使曾被写成 extracted，重试失败或按编号时也要能再抽。
    旧卡住行（extracted 非空、degraded=blocked、extract_error 为空）只有点名编号才重抽；不点名时内容 blocked 不进这一轮。"""
    args: list[Any] = [source, list(EXTRACT_KINDS)]
    force_ids = await _force_extract_ids(conn, ids, retry_failed=retry_failed)
    cond = _extract_cond(args, retry_failed=retry_failed, ids=ids, force_ids=force_ids)
    rows = await conn.fetch(f"SELECT * FROM backfill_docs WHERE source=$1 AND kind = ANY($2::text[]) AND {cond} ORDER BY on_date NULLS LAST, id LIMIT {max(1, int(limit))}", *args)
    known = await _load_known(conn)
    out: dict[str, Any] = {"docs": 0, "failed": 0, "people": 0, "life_events": 0, "conclusions": 0, "tokens_in": 0, "tokens_out": 0, "errors": [], "degraded": [], "protocol": []}
    for r in rows:
        try:
            res = await extract_one(conn, sealer, ask, r, known, actor, source)
        except Exception as exc:  # noqa: BLE001 — 一篇坏了记下来继续
            protocol = is_protocol(exc)
            msg = (protocol_error_text(exc) if protocol else str(exc))[:300]
            # 这一轮没抽成。协议错误和临时失败都清掉 extracted：旧卡住行的空壳若留着，
            # 再叠一条错误，failed / protocol / legacy 都选不中，按编号也回不来。
            await conn.execute("UPDATE backfill_docs SET extracted=NULL, extract_error=$2, updated_at=now() WHERE id=$1", r["id"], msg)
            if protocol:
                out["protocol"].append(r["id"])
            out["failed"] += 1
            out["errors"].append({"ref": r["ref"], "error": msg})
            log.warning("抽取失败 %s:%s：%s", source, r["ref"], msg)
            continue
        out["docs"] += 1
        if res.get("degraded"):
            out["degraded"].append({"id": r["id"], "how": res["degraded"]})
        for k in ("people", "life_events", "conclusions"):
            out[k] += len(res[k])
        out["tokens_in"] += res["tokens_in"]
        out["tokens_out"] += res["tokens_out"]
    left_args: list[Any] = [source, list(EXTRACT_KINDS)]
    still_force = await _force_extract_ids(conn, ids, retry_failed=retry_failed)
    left_cond = _extract_cond(left_args, retry_failed=retry_failed, ids=ids, force_ids=still_force)
    left = await conn.fetchval(f"SELECT count(*) FROM backfill_docs WHERE source=$1 AND kind = ANY($2::text[]) AND {left_cond}", *left_args)
    out["left"] = int(left)
    return out


# ---------- 从旧日记理解用户 ----------
# 2026-11-10 用户决定：「我想要他也能从旧日记里面可以理解我」。模型通读回填来的日记，提几条反复出现的东西；
# 每条的依据（哪天的日记 + 原话或意思）由 portrait.propose_from_history 核对日期，并且要来自相隔一个月以上的两篇。写进去的只是提议，用户确认前虹夏不当事实用。

UNDERSTAND_SYSTEM = """你在读一个人过去几年写的日记。他的陪伴者想理解他，请你从这些日记里找出反复出现、很可能是他这个人身上比较稳定的东西。输出 JSON，不输出别的。
{"items": [{"facet": "类别", "text": "一句话，不超过 80 字，一条只说一件事", "quotes": [{"date": "那篇日记的日期 YYYY-MM-DD", "text": "那篇里的原话，或者那篇写的意思"}, {"date": "另一篇的日期", "text": "…"}]}]}
facet 只能是：
- drive：什么让他有劲、什么让他没劲
- want：他想要的、反复冒出来的冲动
- puzzle：他一直没想清的事、反复出现的困惑
- people：对他重要的人，以及这个人对他意味着什么
- health：身体和精神状态上反复出现的事
- money：他和钱的关系
- intimate：亲密关系
规则：
- 每条至少两条依据，必须来自相隔一个月以上的不同日记，写明是哪天的。只在一篇里、或只在几天里说过的，是那阵子的心情，不要写。
- 依据每条 4 到 400 字：能照抄原话最好，把那篇的意思概括出来也可以；日期必须是真有日记的那天。
- text 只转述他自己写下的意思，用他自己的词；不诊断、不贴标签、不评价好坏、不给建议。
- 这些是过去的他。text 写成对那几年的观察（比如「那几年反复写到……」），不要断定他现在还这样。
- 宁缺毋滥：最多 {limit} 条，挑日记里分量最重、出现最多的。没有就给空数组。"""


async def understand(conn: asyncpg.Connection, sealer: Sealer, ask: Ask, today: date, *, limit: int = 8, budget: int = 120_000) -> dict[str, Any]:
    """让模型通读回填来的日记，提几条理解。日记多就按时间切成几段分别读；每段提的都过同一道逐字核对。"""
    rows = await conn.fetch("SELECT on_date, body FROM journal WHERE origin <> '' AND on_date IS NOT NULL ORDER BY on_date, id")
    out: dict[str, Any] = {"diaries": len(rows), "chunks": 0, "proposed": [], "rejected": [], "tokens_in": 0, "tokens_out": 0}
    chunks: list[list[str]] = [[]]
    size = 0
    for r in rows:
        piece = f"【{r['on_date'].isoformat()}】\n{sealer.open(r['body']).strip()}"
        if chunks[-1] and size + len(piece) > budget:
            chunks.append([])
            size = 0
        chunks[-1].append(piece)
        size += len(piece)
    chunks = [c for c in chunks if c]
    room = min(max(1, limit), portrait.HISTORY_OPEN_MAX - await portrait.history_open(conn))
    if room <= 0:
        out["note"] = f"从旧日记里提的已经有 {portrait.HISTORY_OPEN_MAX} 条还没确认，先让用户看完"
        return out
    for i, chunk in enumerate(chunks):
        left = room - len(out["proposed"])
        if left <= 0:
            break
        share = max(1, -(-left // (len(chunks) - i)))      # 剩下的名额摊给剩下的段
        text, tin, tout = await ask(UNDERSTAND_SYSTEM.replace("{limit}", str(share)), "\n\n".join(chunk))
        out["chunks"] += 1
        out["tokens_in"] += tin
        out["tokens_out"] += tout
        items = _parse_json(text).get("items")
        for it in (items if isinstance(items, list) else [])[:share]:
            if not isinstance(it, dict):
                continue
            try:
                item = await portrait.propose_from_history(conn, sealer, str(it.get("facet") or ""), str(it.get("text") or ""),
                                                           it.get("quotes") if isinstance(it.get("quotes"), list) else [], today)
            except portrait.PortraitError as exc:
                out["rejected"].append({"facet": str(it.get("facet") or ""), "why": str(exc)[:80]})
                continue
            out["proposed"].append({"id": item["id"], "facet": item["facet"]})
    return out


# ---------- 撤销与状态 ----------

EXTRACT_TABLES = ("people", "life_events", "conclusions")


async def undo(conn: asyncpg.Connection, source: str, *, purge: bool = False, only_extract: bool = False) -> dict[str, Any]:
    """按来源整批删掉回填写出去的行。用户之后改过的（updated_at 明显晚于 created_at）留着，数出来告诉用户。
    only_extract=True：只撤模型抽出来的人、经历、结论，直写的日记和摘抄不动，之后可以换提示词重抽。"""
    out: dict[str, Any] = {"deleted": {}, "kept_edited": {}}
    pattern = f"{source}:%"
    tables = EXTRACT_TABLES if only_extract else TABLES
    async with conn.transaction():
        for t in tables:
            kept = await conn.fetchval(f"SELECT count(*) FROM {t} WHERE origin LIKE $1 AND updated_at > created_at + interval '2 seconds'", pattern)
            deleted = await conn.fetchval(f"WITH d AS (DELETE FROM {t} WHERE origin LIKE $1 AND updated_at <= created_at + interval '2 seconds' RETURNING 1) SELECT count(*) FROM d", pattern)
            out["deleted"][t] = int(deleted)
            out["kept_edited"][t] = int(kept)
        if only_extract:
            await conn.execute("UPDATE backfill_docs SET extracted=NULL, extract_error='', updated_at=now() WHERE source=$1", source)
        elif purge:
            out["purged_docs"] = int(await conn.fetchval("WITH d AS (DELETE FROM backfill_docs WHERE source=$1 RETURNING 1) SELECT count(*) FROM d", source))
        else:
            await conn.execute("UPDATE backfill_docs SET applied=NULL, extracted=NULL, extract_error='', updated_at=now() WHERE source=$1", source)
    return out


def _source_bucket(source: str) -> dict[str, Any]:
    return {"source": source, "docs": 0, "kinds": {}, "applied": 0, "extracted": 0,
            "ok": 0, "partial": 0, "blocked": 0, "protocol": 0, "failed": 0,
            "first": None, "last": None, "rows": {}}


async def status(conn: asyncpg.Connection) -> dict[str, Any]:
    """每个来源：暂存了多少、各种类多少、直写和抽取进度、写出去了多少行。
    抽取进度分成抽成、部分降级、内容被拦、协议错误、其他失败，不把 extracted 非空或 extract_error 为空当成抽成。"""
    docs = await conn.fetch("""SELECT source, kind, applied IS NOT NULL AS applied, extracted IS NOT NULL AS has_extracted,
                                      COALESCE(extracted->>'degraded', '') AS degraded, extract_error, on_date
                               FROM backfill_docs""")
    sources: dict[str, dict[str, Any]] = {}
    for r in docs:
        s = sources.setdefault(r["source"], _source_bucket(r["source"]))
        s["docs"] += 1
        s["kinds"][r["kind"]] = s["kinds"].get(r["kind"], 0) + 1
        s["applied"] += int(bool(r["applied"]))
        s["extracted"] += int(bool(r["has_extracted"]))
        outcome = doc_outcome(r["degraded"], r["extract_error"], bool(r["has_extracted"]))
        if outcome in ("ok", "partial", "blocked", "protocol", "failed"):
            s[outcome] += 1
        v = r["on_date"]
        if v and (s["first"] is None or v < s["first"]):
            s["first"] = v
        if v and (s["last"] is None or v > s["last"]):
            s["last"] = v
    for t in TABLES:
        for r in await conn.fetch(f"SELECT split_part(origin, ':', 1) AS source, count(*) AS n FROM {t} WHERE origin <> '' GROUP BY 1"):
            s = sources.setdefault(r["source"], _source_bucket(r["source"]))
            s["rows"][t] = r["n"]
    for s in sources.values():
        s["first"], s["last"] = (s["first"].isoformat() if s["first"] else None), (s["last"].isoformat() if s["last"] else None)
    return {"sources": sorted(sources.values(), key=lambda x: x["source"]), "scanners": sorted(SCANNERS)}


def summarize(docs: list[Doc]) -> dict[str, Any]:
    """扫描结果的统计，给 CLI 打印用。"""
    kinds: dict[str, int] = {}
    dates = [d.on_date for d in docs if d.on_date]
    how: dict[str, int] = {}
    for d in docs:
        kinds[d.kind] = kinds.get(d.kind, 0) + 1
        how[d.meta.get("date_from", "")] = how.get(d.meta.get("date_from", ""), 0) + 1
    return {"docs": len(docs), "kinds": kinds, "chars": sum(len(d.body) for d in docs), "first": min(dates).isoformat() if dates else None,
            "last": max(dates).isoformat() if dates else None, "date_from": how}


# ---------- 线上一次性修复（2026-11-11 ACT-101）----------
# 失败篇目重抽 + 思考层漏灌补齐 + （单独同意才做的）同日重复日记合并。全部幂等：重抽完没有失败的、思考层齐了、合并完没有同日重复了，再跑什么都不动。
# 同日合并要删日记行、改「对你的理解」的引文，属于改正式记录：必须额外加 --merge-same-day，并有 --rollback-merge 能原样撤销。
# 用法（线上，默认只演练不动数据）：
#   cd ~/services/hakoniwa && .venv/bin/python -m hakoniwa.backfill repair                              # 演练：只打印要做什么
#   cd ~/services/hakoniwa && .venv/bin/python -m hakoniwa.backfill repair --apply                      # 重抽 + 补灌思考层 + 洞察不落后（不动日记行）
#   cd ~/services/hakoniwa && .venv/bin/python -m hakoniwa.backfill repair --apply --merge-same-day     # 用户同意后：再合并同日重复日记
#   cd ~/services/hakoniwa && .venv/bin/python -m hakoniwa.backfill repair --apply --rollback-merge     # 撤销合并
# 只打印编号和数量，不打印任何日记正文。

REPAIR_ACTOR = "p1:repair"
MERGE_SEP = "\n\n———（同一天的另一份记录，来自 {origin}）———\n\n"


def _flat(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def merge_bodies(parts: list[tuple[str, str]]) -> tuple[str, list[str]]:
    """同一天几份日记合成一份，一个字不丢。parts: [(来源, 正文)]（按编号排好）。
    一份完整包含在另一份里（含完全相同）的只留大的；其余按顺序拼，后面的各带一行「来自哪个来源」的分隔。返回（合并正文, 被并入的来源）。"""
    kept: list[tuple[str, str]] = []
    for origin, text in parts:
        t = text.strip()
        if not t or any(_flat(t) in _flat(k) for _, k in kept):
            continue
        kept = [(o, k) for o, k in kept if _flat(k) not in _flat(t)] + [(origin, t)]
    body = kept[0][1] if kept else ""
    for origin, t in kept[1:]:
        body += MERGE_SEP.format(origin=origin or "手写") + t
    return body, [o for o, _ in kept]


async def _remap_portrait_quotes(conn: asyncpg.Connection, sealer: Sealer, mapping: dict[int, int], actor: str) -> int:
    """用户确认过的理解里，引文指向的日记编号（journal_id）跟着合并改指向合并后的那一行。"""
    changed = 0
    for r in await conn.fetch("SELECT * FROM portrait_items WHERE quotes <> ''"):
        try:
            quotes = json.loads(sealer.open(r["quotes"]))
        except (ValueError, TypeError):
            continue
        if not isinstance(quotes, list) or not any(isinstance(q, dict) and q.get("journal_id") in mapping for q in quotes):
            continue
        await conn.execute("INSERT INTO row_history(tbl, row_id, op, actor, before) VALUES ('portrait_items', $1, 'update', $2, $3)", r["id"], actor, domains._snapshot(r))
        for q in quotes:
            if isinstance(q, dict) and q.get("journal_id") in mapping:
                q["journal_id"] = mapping[q["journal_id"]]
        await conn.execute("UPDATE portrait_items SET quotes=$2 WHERE id=$1", r["id"], sealer.seal(json.dumps(quotes, ensure_ascii=False)))
        changed += 1
    return changed


async def merge_same_day_journal(conn: asyncpg.Connection, sealer: Sealer, *, actor: str = REPAIR_ACTOR, apply: bool = True) -> dict[str, Any]:
    """同一天有几行日记（OneNote、Obsidian 回填各写了一份）：合成一行，原文一个字不丢。
    - 每个日期一个事务；合并前主行和被并入的行整行进 row_history（op update/delete），误合并能原样找回。
    - 日谈（source='talk'）那行不动：它带对话来源和「写完有没有被改过」的标记，并进别的行会弄丢。有日谈的日子，其余几份仍然合并，日谈那行留着。
    - 合并后检查：每一份原文都能在合并正文里找到，找不到就整个日期回滚、报出来。
    - 被并入的行在 backfill_docs.applied 里标 merged 并改指向主行；用户确认过的理解里引的日记编号也跟着改。"""
    jc = domains.get_collection("journal")
    out: dict[str, Any] = {"dates": 0, "merged": [], "kept_talk": [], "skipped": [], "removed_rows": 0, "portrait_quotes_remapped": 0}
    dates = [r["on_date"] for r in await conn.fetch("SELECT on_date FROM journal GROUP BY on_date HAVING count(*) > 1 ORDER BY on_date")]
    out["dates"] = len(dates)
    for d in dates:
        try:
            async with conn.transaction():
                rows = await conn.fetch("SELECT * FROM journal WHERE on_date=$1 ORDER BY id FOR UPDATE", d)
                movable = [r for r in rows if r["source"] != "talk"]
                if len(rows) != len(movable):
                    out["kept_talk"].append(d.isoformat())
                if len(movable) < 2:
                    continue
                primary, rest = movable[0], movable[1:]
                texts = [(r["origin"] or r["source"], sealer.open(r["body"])) for r in movable]
                body, used = merge_bodies(texts)
                for _, t in texts:   # 一个字不丢的核对
                    if t.strip() and _flat(t) not in _flat(body):
                        raise BackfillError(f"{d} 合并后找不到某份原文，放弃这一天")
                tags = list(dict.fromkeys(x for r in movable for x in (r["tags"] or "").split(",") if x))
                mood = next((r["mood"] for r in movable if r["mood"] is not None), None)
                if apply:
                    await domains._remember(conn, jc, primary, "update", actor)
                    await conn.execute("UPDATE journal SET body=$2, tags=$3, mood=$4, updated_at=now() WHERE id=$1", primary["id"], sealer.seal(body), ",".join(tags), mood)
                    mapping = {r["id"]: primary["id"] for r in rest}
                    for dr in await conn.fetch("SELECT * FROM backfill_docs WHERE (applied->>'journal') = ANY($1::text[])", [str(r["id"]) for r in movable]):
                        await conn.execute("INSERT INTO row_history(tbl, row_id, op, actor, before) VALUES ('backfill_docs', $1, 'update', $2, $3)", dr["id"], actor, domains._snapshot(dr))   # 回滚时还原 applied
                    for r in rest:
                        await domains._remember(conn, jc, r, "delete", actor)
                        await conn.execute("DELETE FROM journal WHERE id=$1", r["id"])
                        await conn.execute("""UPDATE backfill_docs SET applied = applied || jsonb_build_object('journal', $2::bigint, 'merged', true, 'merged_from', $1::bigint)
                                              WHERE (applied->>'journal') = $3::text""", r["id"], primary["id"], str(r["id"]))
                    await conn.execute("UPDATE backfill_docs SET applied = applied || '{\"merged\": true}'::jsonb WHERE (applied->>'journal') = $1::text", str(primary["id"]))   # 主行也标上：之后任何一份来源改了，都不再覆盖合并后的正文
                    out["portrait_quotes_remapped"] += await _remap_portrait_quotes(conn, sealer, mapping, actor)
                out["merged"].append({"date": d.isoformat(), "kept": primary["id"], "removed": [r["id"] for r in rest], "sources": used})
                out["removed_rows"] += len(rest)
        except BackfillError as exc:
            out["skipped"].append({"date": d.isoformat(), "why": str(exc)})
    return out


async def rollback_merge(conn: asyncpg.Connection, sealer: Sealer, *, actor: str = REPAIR_ACTOR, apply: bool = True) -> dict[str, Any]:
    """撤销 merge_same_day_journal：按 row_history 把被并入而删掉的日记行原样放回（同一个编号），主行的正文、标签、心情还原成合并前，
    「对你的理解」的引文编号和暂存表 applied 也还原。每个对象取这个操作者最早的一份快照（合并前的样子）。
    合并之后用户又改过的主行（updated_at 比合并时间晚 5 分钟以上）不覆盖，报在 skipped_edited 里。幂等：已经还原的再跑不动。"""
    out: dict[str, Any] = {"restored_rows": [], "reverted_primary": [], "skipped_edited": [], "portrait_reverted": 0, "docs_reverted": 0}

    def as_dict(v: Any) -> dict[str, Any]:
        return v if isinstance(v, dict) else json.loads(v)

    async def earliest(tbl: str, op: str) -> list[asyncpg.Record]:
        return await conn.fetch("SELECT DISTINCT ON (row_id) id, row_id, before, at FROM row_history WHERE tbl=$1 AND op=$2 AND actor=$3 ORDER BY row_id, id", tbl, op, actor)

    async with conn.transaction():
        for h in await earliest("journal", "delete"):
            if await conn.fetchval("SELECT 1 FROM journal WHERE id=$1", h["row_id"]):
                continue
            out["restored_rows"].append(h["row_id"])
            if apply:
                await conn.execute("INSERT INTO journal SELECT * FROM jsonb_populate_record(NULL::journal, $1::jsonb)", as_dict(h["before"]))
        if apply and out["restored_rows"]:
            await conn.execute("SELECT setval(pg_get_serial_sequence('journal', 'id'), (SELECT max(id) FROM journal))")
        for h in await earliest("journal", "update"):
            cur = await conn.fetchrow("SELECT body, tags, mood, updated_at FROM journal WHERE id=$1", h["row_id"])
            if cur is None:
                continue
            before = as_dict(h["before"])
            if cur["updated_at"] > h["at"] + timedelta(minutes=5):
                out["skipped_edited"].append(h["row_id"])
                continue
            if cur["body"] == before["body"] and cur["tags"] == before["tags"] and cur["mood"] == before["mood"]:
                continue
            out["reverted_primary"].append(h["row_id"])
            if apply:
                await conn.execute("UPDATE journal SET (body, tags, mood, updated_at) = (SELECT body, tags, mood, updated_at FROM jsonb_populate_record(NULL::journal, $2::jsonb)) WHERE id=$1",
                                   h["row_id"], before)
        for h in await earliest("portrait_items", "update"):
            before = as_dict(h["before"])
            cur = await conn.fetchval("SELECT quotes FROM portrait_items WHERE id=$1", h["row_id"])
            if cur is None or cur == before["quotes"]:
                continue
            out["portrait_reverted"] += 1
            if apply:
                await conn.execute("UPDATE portrait_items SET quotes=$2 WHERE id=$1", h["row_id"], before["quotes"])
        for h in await earliest("backfill_docs", "update"):
            before = as_dict(h["before"])
            cur = await conn.fetchval("SELECT applied FROM backfill_docs WHERE id=$1", h["row_id"])
            if cur == before.get("applied") or not await conn.fetchval("SELECT 1 FROM backfill_docs WHERE id=$1", h["row_id"]):
                continue
            out["docs_reverted"] += 1
            if apply:
                await conn.execute("UPDATE backfill_docs SET applied=$2::jsonb WHERE id=$1", h["row_id"], before.get("applied"))
    return out


async def failed_docs(conn: asyncpg.Connection, ids: list[int] | None = None) -> list[int]:
    """抽取失败（没抽成、有错误记录）的暂存篇目编号；给了 ids 就只看这几个。"""
    rows = await conn.fetch("SELECT id FROM backfill_docs WHERE extracted IS NULL AND extract_error <> '' AND kind = ANY($1::text[]) AND ($2::bigint[] IS NULL OR id = ANY($2::bigint[])) ORDER BY id",
                            list(EXTRACT_KINDS), ids)
    return [r["id"] for r in rows]


async def _outcome_rows(conn: asyncpg.Connection, ids: list[int] | None) -> list[asyncpg.Record]:
    return await conn.fetch("""SELECT id, extracted IS NOT NULL AS has_extracted, COALESCE(extracted->>'degraded', '') AS degraded, extract_error
                               FROM backfill_docs
                               WHERE kind = ANY($1::text[]) AND ($2::bigint[] IS NULL OR id = ANY($2::bigint[]))
                               ORDER BY id""", list(EXTRACT_KINDS), ids)


async def protocol_docs(conn: asyncpg.Connection, ids: list[int] | None = None) -> list[int]:
    """协议结构错误的篇目。给了 ids 就只看这几个。旧卡住行不在这里：doc_outcome 判它们是 blocked。"""
    rows = await _outcome_rows(conn, ids)
    return [r["id"] for r in rows if doc_outcome(r["degraded"], r["extract_error"], bool(r["has_extracted"])) == "protocol"]


async def legacy_stuck_docs(conn: asyncpg.Connection, ids: list[int] | None = None) -> list[int]:
    """点名编号里、旧逻辑卡住的篇目（extracted 非空、degraded=blocked、extract_error 为空）。
    没给编号就返回空：这种行和真的内容拦截长得一样，不能自动全选。"""
    if not ids:
        return []
    rows = await _outcome_rows(conn, list(ids))
    return [r["id"] for r in rows if legacy_stuck(r["degraded"], r["extract_error"], bool(r["has_extracted"]))]


async def repair_extract_targets(conn: asyncpg.Connection, ids: list[int] | None = None) -> list[int]:
    """repair 会重抽的篇目：普通失败、协议结构错误，以及点名的旧卡住行。
    不点名时旧卡住行不进目标，避免把真的内容拦截整批重抽。抽成的和部分降级的，点了名也不重抽。"""
    return sorted(set(await failed_docs(conn, ids)) | set(await protocol_docs(conn, ids)) | set(await legacy_stuck_docs(conn, ids)))


async def _repair(args: Any) -> dict[str, Any]:
    from .cli import _conn

    s = config.get_settings()
    sealer = Sealer(s.seal_key.get_secret_value())
    apply = bool(args.apply)
    out: dict[str, Any] = {"apply": apply}
    if args.rollback_merge:   # 只做撤销：把合并掉的日记按 row_history 放回去，不碰别的
        conn = await _conn()
        try:
            out["rollback_merge"] = await rollback_merge(conn, sealer, apply=apply)
        finally:
            await conn.close()
        return out
    conn = await _conn()
    try:
        # 1. 失败篇目重抽（带降级）。点名时连旧卡住行一起选，例如 --ids 291,292,344。
        targets = await repair_extract_targets(conn, args.ids or None)
        out["extract_targets"] = targets
        if targets and apply:
            cfg = await butler_llm.load_config(conn, sealer)
            if not (cfg.base_url and cfg.api_key and cfg.model(True)):
                out["extract"] = {"error": "管家的模型网关还没配好，没重抽"}
            else:
                client = butler_llm.LLM(cfg, purpose="backfill.extract")
                model = cfg.model(True)

                async def ask(system: str, user: str) -> tuple[str, int, int]:
                    r = await client.chat(model, system, [{"role": "user", "content": user}], [], max_tokens=16384)
                    return r.text, r.tokens_in, r.tokens_out
                try:
                    srcs = [r["source"] for r in await conn.fetch("SELECT DISTINCT source FROM backfill_docs WHERE id = ANY($1::bigint[])", targets)]
                    out["extract"] = {src: await extract(conn, sealer, ask, src, REPAIR_ACTOR, limit=len(targets), ids=targets) for src in srcs}
                finally:
                    await client.aclose()
        # 2. 同日重复日记合并：会删日记行、改「对你的理解」的引文，属于改正式记录，必须加 --merge-same-day 才真做；不加只演练、报出会合并哪几天
        out["merge"] = await merge_same_day_journal(conn, sealer, apply=apply and bool(args.merge_same_day))
        if apply and not args.merge_same_day:
            out["merge"]["note"] = "没有加 --merge-same-day，只列出了会合并的日期，没有动日记"
    finally:
        await conn.close()
    # 3. 思考层：补灌缺的日记 + 洞察全部重写到不落后
    if insight.enabled(s):
        pool = await create_pool(s.dsn, 1, 2)
        nenrin = _nenrin.NenrinClient(s)
        try:
            out["insight"] = await insight.repair(pool, nenrin, sealer, s, apply=apply)
        finally:
            await nenrin.aclose()
            await pool.close()
    else:
        out["insight"] = {"ok": False, "error": "没配 HAKONIWA_INSIGHT_URL，思考层没开"}
    return out


def main(argv: list[str] | None = None) -> int:
    import argparse
    import asyncio
    ap = argparse.ArgumentParser(prog="python -m hakoniwa.backfill", description="历史回填的线上修复")
    sub = ap.add_subparsers(dest="cmd", required=True)
    x = sub.add_parser("repair", help="重抽失败篇目、补灌思考层并让洞察不落后；加 --merge-same-day 才合并同日重复日记（默认只演练）")
    x.add_argument("--apply", action="store_true", help="真的改数据（不加就只打印要做什么）")
    x.add_argument("--ids", type=lambda v: [int(i) for i in v.split(",") if i.strip()], default=None, help="只重抽这几个暂存篇目编号（逗号分隔）。旧逻辑卡住的行（extracted 非空、degraded=blocked、错误为空）也要靠编号才能选中，例如 291,292,344；默认是全部失败的和协议错误")
    x.add_argument("--merge-same-day", action="store_true", help="同时合并同日重复的日记（会删日记行；默认不做，只演练。需要用户同意后再加）")
    x.add_argument("--rollback-merge", action="store_true", help="撤销之前的同日合并（按 row_history 放回被删的日记行、还原正文和引文），和 --apply 一起用才真做")
    args = ap.parse_args(argv)
    out = asyncio.run(_repair(args))
    print(json.dumps(out, ensure_ascii=False, default=str))
    ins = out.get("insight") or {}
    return 0 if not ins.get("failed") and not ins.get("models_stale_after") and not (out.get("merge") or {}).get("skipped") else 1


if __name__ == "__main__":
    raise SystemExit(main())
