"""各领域的明细：一份声明（COLLECTIONS）生成增删改查、校验、加密、网页表单和 MCP 工具。
现在有目标、人、经历、健康四个领域；钱 2026-11-06 需求说明数据不好拿，先不做，以后照这里的写法加一组声明就行。

- 共享领域（目标、经历的事件）带 read 作用域就能读；封存领域（人、健康、日记）要 sealed。
- 封存的自由文字列落库前用 seal.py 加密，读出来解密；金额、日期、分类、名字不加密，好统计。
- 列名只来自声明，SQL 里拼的只有声明里的名字，值全部走参数。
各领域的汇总（该联系谁、目标进度、健康该复查了）在文件后半部分，「今天」页和管家都用它们。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo
from decimal import Decimal, InvalidOperation
from typing import Any, Callable

import asyncpg

from . import clock
from .seal import Sealer
from .views import norm


class Invalid(Exception):
    pass


class Conflict(Invalid):
    """乐观锁：带 _if_updated_at 来改，但那一行在这之后已经被别人改过。"""


@dataclass(frozen=True)
class F:
    name: str
    label: str
    type: str = "text"          # text / longtext / date / number / int / choice / bool / ref
    required: bool = False
    choices: tuple[str, ...] = ()
    suggest: tuple[str, ...] = ()  # 常用值，可以填别的
    sealed: bool = False
    ref: str | None = None
    hint: str = ""


@dataclass(frozen=True)
class C:
    name: str
    label: str
    domain: str
    sealed: bool                # 整个集合要 sealed 作用域
    fields: tuple[F, ...]
    order: str                  # ORDER BY，只用声明里的列
    title: str                  # 列表里当标题的列
    parent: str | None = None   # 挂在哪个集合下（外键列名）

    @property
    def table(self) -> str:
        return self.name

    def field(self, name: str) -> F | None:
        return next((f for f in self.fields if f.name == name), None)


GOAL_AREAS = ("学习", "工作", "生意", "生活", "健康", "钱", "人际", "其他")
GOAL_STATUSES = ("进行中", "暂停", "完成", "放弃")
GOAL_DONE = "完成"
GOAL_CLOSED = tuple(s for s in GOAL_STATUSES if s != "进行中")   # 年轮回流时认这几种状态字样（回归：曾写成「已完成」永远匹配不上）
RELATIONS = ("家人", "伴侣", "朋友", "伙伴", "合伙人", "同事", "老师", "客户", "其他")
CURRENCIES = ("JPY", "CNY", "USD", "EUR", "HKD")
TX_CATEGORIES = ("餐饮", "日用", "交通", "住房", "通讯订阅", "数码", "医疗", "学业科研", "娱乐", "人情", "公司经营", "收入", "转账", "其他")
# 四本账（2026-11-15 用户：个人收入与支出、给人代购、和合伙人做的卡牌生意、自己国内进货卖周边和其他东西）。迁移 089
TX_BOOKS = ("个人收支", "代购", "合伙卡牌", "自营生意")
SUB_CURRENCIES = CURRENCIES + ("TRY",)   # 订阅常有按土耳其区计价的（Google One 30 TB 是里拉）
_ISO_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


def normalize_currency(raw: Any, fallback: str = "JPY") -> str:
    """规范化 ISO 4217 三位币种码（供识别原币并按公开汇率折算成日元）；为空或非法才回落 fallback。"""
    code = str(raw or "").strip().upper()
    if code in CURRENCIES or _ISO_CURRENCY_RE.match(code):
        return code
    fb = str(fallback or "JPY").strip().upper()
    return fb if _ISO_CURRENCY_RE.match(fb) else "JPY"
SUB_PERIODS = ("week", "month", "quarter", "year")   # 和 manual_subscriptions.period 的约束一致
ENGINEERING_PROJECTS = {"hakoniwa", "system", "infrastructure", "ci", "test"}
TECH_KEYWORDS = ["select ", "update ", "insert ", "alter table", "audit_log", "pytest", "sql", "git "]

COLLECTIONS: dict[str, C] = {c.name: c for c in [
    C("goals", "目标", "目标", False, (
        F("title", "目标", required=True), F("area", "领域", "choice", choices=GOAL_AREAS),
        F("why", "为什么", "longtext"), F("measure", "怎么算做到", hint="比如：N1 合格、每天 30 分钟"),
        F("target_date", "截止", "date"), F("status", "状态", "choice", choices=GOAL_STATUSES),
        F("progress", "进度 %", "int"),
    ), "status = '进行中' DESC, target_date NULLS LAST, id DESC", "title"),
    C("goal_logs", "进展记录", "目标", False, (
        F("goal_id", "目标", "ref", required=True, ref="goals"), F("on_date", "日期", "date"),
        F("amount", "数量", "number"), F("unit", "单位", suggest=("分钟", "小时", "个", "页", "次")), F("note", "记一笔", "longtext"),
    ), "on_date DESC, id DESC", "note", parent="goal_id"),
    C("people", "人", "人", True, (
        F("name", "名字", required=True), F("aka", "别名", hint="群昵称、外号，逗号分隔"), F("relation", "关系", "choice", choices=RELATIONS),
        F("contact", "联系方式", sealed=True, hint="QQ、微信、邮箱这类，不写住址"), F("how_met", "怎么认识的", "longtext", sealed=True),
        F("birthday", "生日", hint="MM-DD 或 YYYY-MM-DD"), F("every_days", "多久联系一次（天）", "int"),
        F("note", "记一笔", "longtext", sealed=True), F("archived", "不再跟进", "bool"),
    ), "archived, name", "name"),
    C("interactions", "往来", "人", True, (
        F("person_id", "人", "ref", required=True, ref="people"), F("on_date", "日期", "date"),
        F("kind", "方式", "choice", choices=("见面", "聊天", "电话", "消息", "帮忙", "礼物", "其他")), F("summary", "聊了什么", "longtext", sealed=True),
    ), "on_date DESC, id DESC", "summary", parent="person_id"),
    C("promises", "约定", "人", True, (
        F("person_id", "人", "ref", ref="people"), F("direction", "谁答应的", "choice", choices=("我答应的", "对方答应的")),
        F("what", "答应了什么", "longtext", required=True, sealed=True), F("due", "什么时候", "date"), F("done", "做到了", "bool"),
    ), "done, due NULLS LAST, id DESC", "what", parent="person_id"),
    C("life_events", "经历", "经历", False, (
        F("on_date", "日期", "date", required=True), F("end_date", "到", "date"), F("title", "发生了什么", required=True),
        F("kind", "类型", "choice", choices=("里程碑", "学业", "工作", "旅行", "生活", "健康", "人际", "其他")), F("place", "地点"),
        F("people", "一起的人", hint="逗号分隔"), F("detail", "细节", "longtext", sealed=True),
    ), "on_date DESC, id DESC", "title"),
    C("journal", "日记", "经历", True, (
        F("on_date", "日期", "date"), F("mood", "心情 1-5", "int"), F("body", "写点什么", "longtext", required=True, sealed=True), F("tags", "标签"),
    ), "on_date DESC, id DESC", "body"),
    # 摘抄（2026-11-08 加，回填 Flomo 用）：用户多年摘的文章和句子，他说这代表他的审美和他认为正确、美的东西。正文不封存，评注封存。
    C("excerpts", "摘抄", "经历", False, (
        F("on_date", "日期", "date"), F("text", "摘抄原文", "longtext", required=True), F("source_ref", "出处", hint="书名、作者或链接"),
        F("comment", "我的评注", "longtext", sealed=True), F("tags", "标签"),
    ), "on_date DESC, id DESC", "text"),
    C("health_metrics", "身体数据", "健康", True, (
        F("on_date", "日期", "date"), F("kind", "项目", required=True, suggest=("体重", "睡眠", "步数", "运动", "静息心率", "血压收缩", "血压舒张")),
        F("value", "数值", "number", required=True), F("unit", "单位", suggest=("kg", "小时", "步", "分钟", "bpm", "mmHg")), F("note", "备注", sealed=True),
    ), "on_date DESC, id DESC", "kind"),
    C("health_records", "体检和就医", "健康", True, (
        F("on_date", "日期", "date"), F("kind", "类型", "choice", choices=("体检", "就医", "用药", "疫苗", "其他")), F("title", "事情", required=True),
        F("detail", "细节", "longtext", sealed=True), F("next_due", "下次", "date", hint="复查、下次体检"),
    ), "on_date DESC, id DESC", "title"),
    C("conclusions", "领域结论", "经历", True, (
        F("domain", "领域", "choice", choices=("目标", "人", "经历", "健康", "钱", "综合")),
        F("on_date", "日期", "date"), F("title", "结论", required=True),
        F("body", "依据与详情", "longtext", sealed=True),
    ), "on_date DESC, id DESC", "title"),
    C("accounts", "账户", "钱", True, (
        F("name", "账户名", required=True, hint="比如：常用银行账户、电子钱包、公司公户"),
        F("kind", "类型", "choice", choices=("银行", "信用卡", "电子钱包", "现金", "投资", "公户", "其他")),
        F("owner", "归属", "choice", choices=("个人", "公司")),
        F("currency", "币种", "choice", choices=CURRENCIES),
        F("balance", "当前余额", "number"), F("balance_date", "余额日期", "date"),
        F("note", "备注", "longtext", sealed=True), F("archived", "停用", "bool"),
    ), "archived, owner, id", "name"),
    C("balance_snapshots", "余额快照", "钱", True, (
        F("account_id", "账户", "ref", required=True, ref="accounts"),
        F("on_date", "日期", "date"), F("balance", "余额", "number", required=True),
        F("note", "备注", sealed=True),
    ), "on_date DESC, id DESC", "balance", parent="account_id"),
    C("transactions", "收支流水", "钱", True, (
        F("account_id", "账户", "ref", ref="accounts"),
        F("on_date", "日期", "date"),
        F("direction", "收支", "choice", choices=("支出", "收入", "转账")),
        F("amount", "金额", "number", required=True),
        F("currency", "币种", "choice", choices=CURRENCIES,
          hint="除人民币账本/账户外，美元、里拉、人民币等外币入账时会自动按公开汇率折算成日元（JPY）并在备注保留原币"),
        F("category", "分类", "choice", choices=TX_CATEGORIES),
        F("merchant", "对方/商家", hint="比如：セブンイレブン、Anthropic、房租"),
        # 2026-11-15 用户：用煤炉信用卡买的饭和水「算个人花销」
        F("owner", "归属", "choice", choices=("个人", "公司"),
          hint="跟着账本走：个人收支、代购是个人；合伙卡牌、自营生意是公司。吃饭、喝水这类日常花销算个人，哪怕是用煤炉信用卡（メルカード）付的"),
        # 2026-11-15 用户分了四本账；宝可梦卡「也算合伙」；代购「拿不准就问我」
        F("book", "账本", "choice", choices=TX_BOOKS,
          hint="个人收支：自己的吃穿用和收入。代购：替别人买、钱该对方还（对方还钱记一笔代购收入）。"
               "合伙卡牌：和合伙人一起做的游戏王、宝可梦等卡牌生意。自营生意：自己在国内进货卖的二次元周边和其他东西。"
               "看不出是不是代购就问用户，不要猜；不写会按商家和买的东西自动分"),
        F("void_reason", "不计入的原因", hint="退货、取消、全额退了的写上原因，这笔就不算进任何汇总；空着照常算"),
        F("person_id", "相关的人", "ref", ref="people", hint="这笔和谁有关（请客、借还、代购的是谁）"),
        F("note", "备注", "longtext", sealed=True),
        F("dup_of", "疑似重复于", "ref", ref="transactions", hint="邮箱收据和账单像是同一笔时自动标上，标了的不计入汇总和预算"),
        F("not_dup", "不是重复", "bool", hint="勾上就取消疑似重复，以后也不再标"),
    ), "on_date DESC, id DESC", "merchant"),
    # 固定订阅：经济页「个人固定订阅」和月度折算读的就是这张表（observatory）。2026-11-15 起进通用集合，
    # 用户当面说的订阅助手可以直接记（SAID_ADD），能撤销；表名沿用 manual_subscriptions，说 subscriptions、订阅也认（ALIASES）。
    C("manual_subscriptions", "固定订阅", "钱", True, (
        F("service", "服务", required=True, hint="比如：Google One、谷歌 20X Ultra、ChatGPT Team"),
        F("plan", "方案", hint="比如：30 TB（月付）"),
        F("amount", "每期金额", "number", required=True),
        F("currency", "币种", "choice", required=True, choices=SUB_CURRENCIES),   # 表的默认是 USD，不填就会被当成美元
        F("period", "周期", "choice", choices=SUB_PERIODS),
        F("next_renewal", "下次扣费", "date"),
        F("owner", "归属", "choice", choices=("个人", "公司")),
        F("replaces_key", "覆盖识别项", hint="转手记覆盖邮箱自动识别项时填写的 sub_key"),
        F("note", "备注"),
        F("active", "还在订", "bool"),
    ), "active DESC, next_renewal NULLS LAST, id DESC", "service"),
    C("budgets", "月度预算", "钱", True, (
        F("category", "分类", "choice", required=True, choices=tuple(x for x in TX_CATEGORIES if x not in ("收入", "转账"))),
        F("owner", "归属", "choice", choices=("个人", "公司")),
        F("currency", "币种", "choice", choices=CURRENCIES),
        F("monthly_limit", "月度上限", "number", required=True),
        F("note", "备注", sealed=True),
    ), "owner, currency, category", "category"),
    C("documents", "证件与合同", "经历", True, (
        F("title", "名称", required=True, hint="比如：身份证件、住房租约、公司注册与税务文件"),
        F("kind", "类型", "choice", choices=("证件", "合同", "税务法人", "保险", "发票保修", "其他")),
        F("owner", "归属", "choice", choices=("个人", "公司")),
        F("issued_on", "签发/起始日", "date"),
        F("expires_on", "到期/续期日", "date"),
        F("location", "存放位置", sealed=True, hint="只写放在哪，不传扫描件"),
        F("note", "备注", "longtext", sealed=True),
        F("archived", "归档", "bool"),
    ), "archived, expires_on NULLS LAST, id DESC", "title"),
    C("devices", "实体设备", "资源", True, (
        F("name", "设备名", required=True, hint="比如：MacBook Pro、workstation_3、cloud_server 实例"),
        F("kind", "类型", "choice", choices=("电脑", "手机平板", "服务器", "外设显示", "网络存储", "其他")),
        F("model", "型号/规格", hint="比如：M3 Max 64GB、ARM 4C 24GB"),
        F("bought_on", "购入日期", "date"),
        F("price", "购入价", "number"),
        F("currency", "币种", "choice", choices=CURRENCIES),
        F("warranty_until", "保修到期", "date"),
        F("status", "状态", "choice", choices=("在用", "备用", "闲置", "已出", "报废")),
        F("note", "备注", "longtext"),
    ), "status = '在用' DESC, warranty_until NULLS LAST, id", "name"),
    # 额度（2026-11-07 加）：自动采的那几条由 quotas.py 按 auto_key 更新，汇总和提醒也在 quotas.py
    C("quotas", "额度", "资源", False, (
        F("service", "哪家服务", required=True, suggest=("Colab", "Grok", "OpenAI API", "Anthropic API", "Gemini API", "DeepSeek", "OpenRouter", "Moonshot", "Codex", "Antigravity")),
        F("name", "账号/套餐", hint="比如：Colab Pro、SuperGrok、某个 API 账号"),
        F("unit", "单位", suggest=("CU", "USD", "CNY", "JPY", "tokens", "次", "%", "积分")),
        F("remaining", "还剩", "number"),
        F("total", "总量", "number", hint="有就填，比如每月 100 CU"),
        F("resets_on", "重置/到期日", "date"),
        F("reset_kind", "到那天会", "choice", choices=("定期重置", "到期作废", "不重置")),
        F("warn_below", "剩到多少提醒", "number", hint="不填：有总量的剩 20% 时提醒"),
        F("note", "备注", "longtext"),
        F("archived", "不再跟踪", "bool"),
    ), "archived, service, name, id", "service"),
]}

MAX_TEXT, MAX_LONG = 200, 4000
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def schema() -> list[dict[str, Any]]:
    """给网页和 agent 看的声明：有哪些集合、每个字段什么类型。"""
    return [{"name": c.name, "label": c.label, "domain": c.domain, "sealed": c.sealed, "title": c.title, "parent": c.parent,
             "fields": [{"name": f.name, "label": f.label, "type": f.type, "required": f.required, "choices": list(f.choices),
                         "suggest": list(f.suggest), "sealed": f.sealed, "ref": f.ref, "hint": f.hint} for f in c.fields]}
            for c in COLLECTIONS.values()]


# 模型常猜的叫法（2026-11-15：近 119 轮对话里猜错集合名是「X 步没办成」最常见的原因）
ALIASES = {"subscriptions": "manual_subscriptions", "subscription": "manual_subscriptions", "manual_subscription": "manual_subscriptions",
           "订阅": "manual_subscriptions", "固定订阅": "manual_subscriptions"}
_NO_SCHEDULE = ("日程不是集合：查日程用 hakoniwa_list(collection=\"calendar\", since, until)；"
                "记一件新的用 hakoniwa_nijika_action（op=record，action.type=schedule_add），改、删用 schedule_update / schedule_delete（带查到的 id）")
NOT_COLLECTIONS = {k: _NO_SCHEDULE for k in (
    "schedule", "schedules", "calendar", "calendars", "calendar_event", "calendar_events", "event", "events",
    "agenda", "appointments", "日程", "日历",
)}


def is_calendar_name(name: str) -> bool:
    """模型常把日程当集合来查（schedule、calendar、日历……）：这些名字由 hakoniwa_list 转去查日程。"""
    return str(name or "").strip().lower() in NOT_COLLECTIONS


def get_collection(name: str) -> C:
    key = str(name or "").strip()
    c = COLLECTIONS.get(key) or COLLECTIONS.get(ALIASES.get(key.lower(), ""))
    if c is None:
        if key.lower() in NOT_COLLECTIONS:
            raise Invalid(NOT_COLLECTIONS[key.lower()])
        raise Invalid(f"没有 {name} 这个集合，可用：{', '.join(COLLECTIONS)}")
    return c


def coerce(f: F, raw: Any) -> Any:
    """网页和 agent 传来的值按字段类型收口。空值返回 None，让数据库用默认值。"""
    if raw is None or (isinstance(raw, str) and raw.strip() == "" and f.type != "bool"):
        return None
    if f.type in ("text", "longtext", "choice"):
        v = str(raw).strip()
        if len(v) > (MAX_LONG if f.type == "longtext" else MAX_TEXT):
            raise Invalid(f"{f.label}太长了")
        if f.choices and v not in f.choices:
            raise Invalid(f"{f.label}只能是：{'、'.join(f.choices)}")
        return v
    if f.type == "date":
        v = str(raw).strip()
        if not DATE_RE.match(v):
            raise Invalid(f"{f.label}要写成 YYYY-MM-DD")
        try:
            return date.fromisoformat(v)
        except ValueError as exc:
            raise Invalid(f"{f.label}不是一个真实的日期") from exc
    if f.type == "number":
        try:
            v = Decimal(str(raw).replace(",", "").strip())
        except InvalidOperation as exc:
            raise Invalid(f"{f.label}要是数字") from exc
        if not v.is_finite() or abs(v) >= Decimal("1e12"):
            raise Invalid(f"{f.label}不对")
        if f.name == "monthly_limit" and v <= 0:
            raise Invalid("月度上限要大于 0")
        return v
    if f.type in ("int", "ref"):
        try:
            v = int(str(raw).strip())
        except ValueError as exc:
            raise Invalid(f"{f.label}要是整数") from exc
        if f.name == "progress" and not 0 <= v <= 100:
            raise Invalid("进度在 0 到 100 之间")
        if f.name == "mood" and not 1 <= v <= 5:
            raise Invalid("心情在 1 到 5 之间")
        return v
    if f.type == "bool":
        return raw if isinstance(raw, bool) else str(raw).strip().lower() in ("1", "true", "yes", "on", "是")
    raise Invalid(f"未知字段类型 {f.type}")


def _row(c: C, r: asyncpg.Record, sealer: Sealer) -> dict[str, Any]:
    out: dict[str, Any] = {"id": r["id"]}
    for f in c.fields:
        v = r[f.name]
        if f.sealed and isinstance(v, str):
            v = sealer.open(v)
        if isinstance(v, (date,)):
            v = v.isoformat()
        elif isinstance(v, Decimal):
            v = float(v) if v != v.to_integral_value() else int(v)
        out[f.name] = v
    out["created_by"], out["source"] = r["created_by"], r["source"]
    out["created_at"], out["updated_at"] = r["created_at"].isoformat(), r["updated_at"].isoformat()
    if c.name == "goals":  # 同步年轮的状态：页面上提示没进年轮的
        out["sync_state"], out["sync_error"] = r["sync_state"], r["sync_error"]
    return out


_GENERIC_PERSON_NAMES = frozenset({
    "他", "她", "它", "我", "你", "您", "对方", "本人", "自己",
    "女朋友", "男朋友", "前男友", "女友", "男友", "彼氏",
    "恋人", "对象", "伴侣", "朋友", "同学", "同事", "老师", "教授", "老板",
    "客户", "买家", "卖家", "陌生人", "未知", "群友", "路人",
})


def _prepare(c: C, data: dict[str, Any], sealer: Sealer, partial: bool) -> dict[str, Any]:
    unknown = set(data) - {f.name for f in c.fields}
    if unknown:
        raise Invalid(f"{c.label}没有这些字段：{', '.join(sorted(unknown))}")
    vals: dict[str, Any] = {}
    for f in c.fields:
        if f.name not in data:
            if f.required and not partial:
                raise Invalid(f"{f.label}要填")
            continue
        v = coerce(f, data[f.name])
        if v is None:
            if f.required:
                raise Invalid(f"{f.label}要填")
            v = "" if f.type in ("text", "longtext") else None
            if v is None and partial is False:
                continue
        if f.sealed and isinstance(v, str):
            v = sealer.seal(v)
        vals[f.name] = v
    if c.name == "people" and isinstance(vals.get("name"), str):
        nm = vals["name"].strip()
        if nm.lower() in _GENERIC_PERSON_NAMES:
            raise Invalid(f"不要用代词或泛称「{nm}」新建联系人，请填具体姓名或在已有联系人别名中登记")
    return vals


def _jsonable(v: Any) -> Any:
    if isinstance(v, Decimal):
        return str(v)
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return v


def _snapshot(r: asyncpg.Record) -> dict[str, Any]:
    return {k: _jsonable(v) for k, v in dict(r).items()}


_CHANGED_HOOKS: dict[str, Callable[["C"], None]] = {}
_WRITE_HOOKS: dict[tuple[str, str], dict[str, Callable[..., Any]]] = {}
_PROVIDERS: dict[str, Callable[..., Any]] = {}


def on_changed(fn: Callable[["C"], None], *, name: str = "") -> None:
    """登记记录变更后的进程内广播钩子（按 name 幂等去重）。"""
    key = name or f"{fn.__module__}.{fn.__qualname__}"
    _CHANGED_HOOKS[key] = fn


def on_write(collection: str, stage: str, fn: Callable[..., Any], *, name: str = "") -> None:
    """登记指定集合写入钩子（stage: before_create / after_create / after_update / after_restore，同事务执行）。"""
    key = name or f"{fn.__module__}.{fn.__qualname__}"
    _WRITE_HOOKS.setdefault((collection, stage), {})[key] = fn


def register_provider(name: str, fn: Callable[..., Any]) -> None:
    """登记上层汇总数据提供者（如 shop.digest / mail.subscriptions / machine_metrics / wechat_archive）。"""
    _PROVIDERS[name] = fn


def hook_summary() -> dict[str, Any]:
    """返回当前进程已登记的全部钩子与 provider 名单，供启动自检与测试核对一致性。"""
    return {
        "changed": sorted(_CHANGED_HOOKS),
        "write": {f"{col}:{stage}": sorted(hooks) for (col, stage), hooks in sorted(_WRITE_HOOKS.items())},
        "providers": sorted(_PROVIDERS),
    }


def changed(c: "C") -> None:
    """一条记录增、改、删、恢复以后：通知已登记的监听（如新空间 resource_changed，观测台缓存跟着作废）。
    在 create / update / delete / restore 里调，入口（网页接口、MCP、管家）不再各自广播（规范 6）。"""
    for fn in list(_CHANGED_HOOKS.values()):
        fn(c)


async def _remember(conn: asyncpg.Connection, c: C, before: asyncpg.Record, op: str, actor: str) -> None:
    """改或删之前把整行存进 row_history（封存列照密文存），误删误改能找回来。"""
    await conn.execute("INSERT INTO row_history(tbl, row_id, op, actor, before) VALUES ($1, $2, $3, $4, $5)", c.table, before["id"], op, actor or "", _snapshot(before))


# ---------- 人物别名：拆和写只走这几个函数（docs/backend-standard.md 规范 4） ----------
# 2026-11-15 前有 4 种拆法（有的只认半角逗号），合并人物时又用全角逗号写回：
# 合并过、或用中文逗号填过别名的人，记往来和管家查重都认不出，会新建重复的人。
AKA_SPLIT = re.compile(r"[,，、/;；\s]+")   # 半角逗号、全角逗号、顿号、斜杠、半角和全角分号、空白
AKA_JOIN = "，"                              # 写回统一用全角逗号：和字段提示「逗号分隔」一致，复盘那边按 SQL 拆的两处也认它


def split_aka(text: str | None) -> list[str]:
    """把「别名」一栏拆成一个个名字：去空白、去空、按原样去重，保留顺序。"""
    out: list[str] = []
    for part in AKA_SPLIT.split(text or ""):
        p = part.strip()
        if p and p not in out:
            out.append(p)
    return out


def join_aka(names: Any) -> str:
    """把一组别名写回成「别名」一栏：去空、去重（忽略大小写和全半角），用 AKA_JOIN 连起来。"""
    out: list[str] = []
    for n in names or []:
        n = str(n or "").strip()
        if n and all(norm(n) != norm(x) for x in out):
            out.append(n)
    return AKA_JOIN.join(out)


def aka_has(aka: str | None, name: str) -> bool:
    """这个名字是不是「别名」一栏里的一个（比较时忽略大小写和全半角）。
    名字里带空白（「示例联系人 太郎」）时，别名一栏里连着的那几段也算对上：空白也是分隔符，不这样就认不出带空格的别名。"""
    want = [norm(t) for t in split_aka(name)]
    have = [norm(t) for t in split_aka(aka)]
    n = len(want)
    return n > 0 and any(have[i:i + n] == want for i in range(len(have) - n + 1))


async def find_person(conn: asyncpg.Connection, name: str) -> int | None:
    """按名字或别名找人，不含已归档的（归档的人在人物页、选人框、复盘认人里都不出现，挂到他名下的往来用户看不见）。"""
    key = norm(name)
    if not key:
        return None
    for r in await conn.fetch("SELECT id, name, aka FROM people WHERE NOT archived ORDER BY id"):
        if norm(r["name"]) == key or aka_has(r["aka"], name):
            return r["id"]
    return None


_NAME_SPLIT = AKA_SPLIT   # 经历里「一起的人」那一栏也按同样的分隔符拆


async def link_event_people(conn: asyncpg.Connection, event_id: int, people_text: str | None) -> list[int]:
    """把经历的「一起的人」（逗号分隔的名字）解析成真正的关联：按人的名字或别名认，认不出的名字留在文本里。"""
    names = [n.strip() for n in _NAME_SPLIT.split(people_text or "") if n.strip()]
    await conn.execute("DELETE FROM event_people WHERE event_id=$1", event_id)
    if not names:
        return []
    rows = await conn.fetch("SELECT id, name, aka FROM people WHERE NOT archived")
    ids: list[int] = []
    for n in names:
        nl = n.lower()
        for p in rows:
            akas = [a.lower() for a in split_aka(p["aka"])]
            if nl == p["name"].strip().lower() or nl in akas:
                if p["id"] not in ids:
                    ids.append(p["id"])
                break
    for pid in ids:
        await conn.execute("INSERT INTO event_people(event_id, person_id) VALUES ($1, $2) ON CONFLICT DO NOTHING", event_id, pid)
    return ids


async def relink_all_events(conn: asyncpg.Connection) -> int:
    """给已有的经历补关联（迁移 029 之后跑一次，之后新建和修改时自动维护）。"""
    n = 0
    for r in await conn.fetch("SELECT id, people FROM life_events WHERE people <> ''"):
        n += len(await link_event_people(conn, r["id"], r["people"]))
    return n


async def create(conn: asyncpg.Connection, c: C, data: dict[str, Any], sealer: Sealer, actor: str, source: str) -> dict[str, Any]:
    work = dict(data)
    for fn in list(_WRITE_HOOKS.get((c.name, "prepare_create"), {}).values()):
        await fn(conn, work, source)
    vals = _prepare(c, work, sealer, partial=False)
    for fn in list(_WRITE_HOOKS.get((c.name, "before_create"), {}).values()):
        fn(vals, work)
    cols = list(vals) + ["created_by", "source"]
    args = list(vals.values()) + [actor, source]
    async with conn.transaction():   # 主表和联动（余额、重复标记、关联人）一起成或一起不成
        try:
            r = await conn.fetchrow(f"INSERT INTO {c.table}({', '.join(cols)}) VALUES ({', '.join(f'${i + 1}' for i in range(len(cols)))}) RETURNING *", *args)
        except asyncpg.ForeignKeyViolationError as exc:
            raise Invalid("关联的那一条不存在") from exc
        except asyncpg.UniqueViolationError as exc:
            raise Invalid("已经有一条一样的了") from exc
        except asyncpg.IntegrityConstraintViolationError as exc:
            raise Invalid(f"有字段不合规矩：{exc.constraint_name or type(exc).__name__}") from exc
        if c.name == "balance_snapshots":
            await _account_balance(conn, r["account_id"], None)
        if c.name == "life_events" and vals.get("people"):
            await link_event_people(conn, r["id"], vals["people"])
        for fn in list(_WRITE_HOOKS.get((c.name, "after_create"), {}).values()):
            await fn(conn, r, data, sealer)
    changed(c)
    return _row(c, r, sealer)


async def _account_balance(conn: asyncpg.Connection, account_id: int, old: asyncpg.Record | None) -> None:
    """账户的当前余额跟着最新一条余额快照走。快照新增、改、删以后都调：
    账户现在的数就是从被改（删）的那条快照来的，按剩下最新的一条重算；没有快照了就不动（可能是手填的）。
    账户手填的日期比所有快照都新的，也不动。"""
    acc = await conn.fetchrow("SELECT balance, balance_date FROM accounts WHERE id=$1", account_id)
    if acc is None:
        return
    latest = await conn.fetchrow("SELECT balance, on_date FROM balance_snapshots WHERE account_id=$1 ORDER BY on_date DESC, id DESC LIMIT 1", account_id)
    derived = old is not None and acc["balance"] == old["balance"] and acc["balance_date"] == old["on_date"]
    if latest and (derived or acc["balance_date"] is None or acc["balance_date"] <= latest["on_date"]):
        await conn.execute("UPDATE accounts SET balance=$2, balance_date=$3, updated_at=now() WHERE id=$1", account_id, latest["balance"], latest["on_date"])


async def update(conn: asyncpg.Connection, c: C, item_id: int, data: dict[str, Any], sealer: Sealer, *, actor: str, if_updated_at: str | None = None) -> dict[str, Any] | None:
    """改一行。actor 必填：是谁改的，进修改历史（网页和 MCP 是 Principal.actor，管家是 butler，命令行写明是哪条命令）。
    if_updated_at 是调用方上次看到的 updated_at（ISO）：对不上说明中间有人改过，抛 Conflict，不盖掉别人的改动。"""
    vals = _prepare(c, data, sealer, partial=True)
    if not vals:
        raise Invalid("没有要改的")
    if c.name == "transactions" and vals.get("not_dup"):
        vals["dup_of"] = None  # 「不是重复」：取消标记
    if c.name == "transactions" and vals.get("book"):
        vals["book_by"] = "manual"  # 有人明确定了账本：以后自动分账不再动它（owner 由触发器跟着账本改）
    sets = ", ".join(f"{k} = ${i + 2}" for i, k in enumerate(vals))
    async with conn.transaction():
        before = await conn.fetchrow(f"SELECT * FROM {c.table} WHERE id=$1 FOR UPDATE", item_id)
        if before is None:
            return None
        if (c.name == "goals" and before["status"] == "暂停" and before["pause_context"]
                and vals.get("status") == "进行中" and not actor.startswith("owner:")):
            raise Invalid("目标按本人原话暂停，提起或到期不代表恢复")
        if if_updated_at and before["updated_at"].isoformat() != if_updated_at:
            raise Conflict(f"{c.label} #{item_id} 在你看过之后又被改过（{before['updated_at']:%m-%d %H:%M}），刷新再改")
        await _remember(conn, c, before, "update", actor)
        try:
            r = await conn.fetchrow(f"UPDATE {c.table} SET {sets}, updated_at = now() WHERE id = $1 RETURNING *", item_id, *vals.values())
        except asyncpg.IntegrityConstraintViolationError as exc:
            raise Invalid(f"改不了：{exc.constraint_name or type(exc).__name__}") from exc
        if c.name == "balance_snapshots":
            await _account_balance(conn, before["account_id"], before)
            if r["account_id"] != before["account_id"]:
                await _account_balance(conn, r["account_id"], None)
        if c.name == "life_events" and "people" in vals:
            await link_event_people(conn, item_id, vals["people"])
        need_reload = False
        for fn in list(_WRITE_HOOKS.get((c.name, "after_update"), {}).values()):
            if await fn(conn, r, vals, data, sealer):
                need_reload = True
        if need_reload:
            r = await conn.fetchrow(f"SELECT * FROM {c.table} WHERE id = $1", item_id)
    changed(c)
    return _row(c, r, sealer)


async def delete(conn: asyncpg.Connection, c: C, item_id: int, *, actor: str) -> bool:
    """删一行。整行先进 row_history，restore 能原样找回（同一个编号）。actor 必填，同 update。"""
    async with conn.transaction():
        before = await conn.fetchrow(f"SELECT * FROM {c.table} WHERE id=$1 FOR UPDATE", item_id)
        if before is None:
            return False
        await _remember(conn, c, before, "delete", actor)
        await conn.execute(f"DELETE FROM {c.table} WHERE id = $1", item_id)
        if c.name == "balance_snapshots":
            await _account_balance(conn, before["account_id"], before)
    changed(c)
    return True


async def restore(conn: asyncpg.Connection, c: C, item_id: int, sealer: Sealer) -> dict[str, Any]:
    """把删掉的那一行原样放回去（同一个编号）。挂在它下面的东西（往来、进展）如果当时级联没了，不会一起回来。"""
    h = await conn.fetchrow("SELECT id, before FROM row_history WHERE tbl=$1 AND row_id=$2 AND op='delete' ORDER BY id DESC LIMIT 1", c.table, item_id)
    if h is None:
        raise Invalid(f"{c.label} #{item_id} 没有删除记录，恢复不了")
    if await conn.fetchval(f"SELECT 1 FROM {c.table} WHERE id=$1", item_id):
        raise Invalid(f"{c.label} #{item_id} 还在，不用恢复")
    async with conn.transaction():
        try:
            before = h["before"] if isinstance(h["before"], dict) else json.loads(h["before"])   # 连接装了 jsonb 编解码就是 dict
            r = await conn.fetchrow(f"INSERT INTO {c.table} SELECT * FROM jsonb_populate_record(NULL::{c.table}, $1::jsonb) RETURNING *", before)
        except asyncpg.ForeignKeyViolationError as exc:
            raise Invalid("它关联的那一条已经不在了，先把那条恢复") from exc
        await conn.execute(f"SELECT setval(pg_get_serial_sequence('{c.table}', 'id'), (SELECT max(id) FROM {c.table}))")
        if c.name == "life_events" and r["people"]:
            await link_event_people(conn, r["id"], r["people"])
        for fn in list(_WRITE_HOOKS.get((c.name, "after_restore"), {}).values()):
            await fn(conn, r, sealer)
    changed(c)
    return _row(c, r, sealer)


async def history(conn: asyncpg.Connection, c: C, item_id: int, sealer: Sealer, limit: int = 50) -> list[dict[str, Any]]:
    """一行的改动历史：每次改前、删前的样子（封存列解开）。"""
    rows = await conn.fetch("SELECT id, op, actor, at, before FROM row_history WHERE tbl=$1 AND row_id=$2 ORDER BY id DESC LIMIT $3", c.table, item_id, limit)
    out = []
    for h in rows:
        before = h["before"]
        shown = {f.name: (sealer.open(before.get(f.name)) if f.sealed and isinstance(before.get(f.name), str) else before.get(f.name)) for f in c.fields if f.name in before}
        out.append({"id": h["id"], "op": h["op"], "actor": h["actor"], "at": h["at"].isoformat(), "before": shown, "updated_at": before.get("updated_at")})
    return out


async def list_items(conn: asyncpg.Connection, c: C, sealer: Sealer, *, where: dict[str, Any] | None = None,
                     since: date | None = None, until: date | None = None, limit: int = 200, offset: int = 0) -> list[dict[str, Any]]:
    conds, args = [], []
    for k, v in (where or {}).items():
        f = c.field(k)
        if f is None or f.sealed:
            raise Invalid(f"不能按 {k} 筛")
        args.append(coerce(f, v))
        conds.append(f"{k} = ${len(args)}")
    date_col = next((f.name for f in c.fields if f.type == "date"), None)
    if date_col and since:
        args.append(since)
        conds.append(f"{date_col} >= ${len(args)}")
    if date_col and until:
        args.append(until)
        conds.append(f"{date_col} <= ${len(args)}")
    args += [max(1, min(limit, 1000)), max(0, offset)]
    rows = await conn.fetch(f"SELECT * FROM {c.table} {'WHERE ' + ' AND '.join(conds) if conds else ''} ORDER BY {c.order} LIMIT ${len(args) - 1} OFFSET ${len(args)}", *args)
    return [_row(c, r, sealer) for r in rows]


async def get(conn: asyncpg.Connection, c: C, item_id: int, sealer: Sealer) -> dict[str, Any] | None:
    r = await conn.fetchrow(f"SELECT * FROM {c.table} WHERE id = $1", item_id)
    return _row(c, r, sealer) if r else None


# ---------- 各领域的汇总 ----------

def _next_birthday(text: str, today_: date) -> date | None:
    m = re.match(r"^(?:\d{4}-)?(\d{1,2})-(\d{1,2})$", (text or "").strip())
    if not m:
        return None
    for year in (today_.year, today_.year + 1):
        try:
            d = date(year, int(m[1]), int(m[2]))
        except ValueError:
            return None
        if d >= today_:
            return d
    return None


async def people_digest(conn: asyncpg.Connection, sealer: Sealer, today_: date) -> dict[str, Any]:
    two_way_fn = _PROVIDERS.get("wechat_archive.two_way_sql")
    two_way_sql = two_way_fn() if two_way_fn else "SELECT NULL::bigint AS person_id, NULL::date AS last WHERE false"
    rows = await conn.fetch(
        f"""SELECT p.id, p.name, p.relation, p.birthday, p.every_days, GREATEST(max(i.on_date), max(w.last)) AS last
           FROM people p LEFT JOIN interactions i ON i.person_id = p.id
           LEFT JOIN ({two_way_sql}) w ON w.person_id = p.id
           WHERE NOT p.archived GROUP BY p.id ORDER BY p.name""")
    due, birthdays, everyone, no_birthday = [], [], [], 0
    for r in rows:
        last = r["last"]
        quiet = (today_ - last).days if last else None
        item = {"id": r["id"], "name": r["name"], "relation": r["relation"], "last": last.isoformat() if last else None, "days_quiet": quiet}
        everyone.append(item)
        if r["every_days"] and (quiet is None or quiet >= r["every_days"]):
            due.append(item | {"every_days": r["every_days"]})
        b = _next_birthday(r["birthday"], today_)
        if b is None:
            no_birthday += 1
        if b and (b - today_).days <= 14:
            birthdays.append(item | {"birthday": b.isoformat(), "in_days": (b - today_).days})
    promises = [{"id": r["id"], "person": r["name"], "person_id": r["person_id"], "direction": r["direction"], "what": sealer.open(r["what"]),
                 "due": r["due"].isoformat() if r["due"] else None, "in_days": (r["due"] - today_).days if r["due"] else None}
                for r in await conn.fetch(
                    """SELECT pr.id, pr.person_id, pr.direction, pr.what, pr.due, p.name FROM promises pr LEFT JOIN people p ON p.id = pr.person_id
                       WHERE NOT pr.done ORDER BY pr.due NULLS LAST, pr.id""")]
    return {"due": sorted(due, key=lambda x: -(x["days_quiet"] or 10 ** 6)), "birthdays": sorted(birthdays, key=lambda x: x["in_days"]),
            "promises": promises, "people": everyone,
            # 没记（或记不成月-日）生日的人数：「近期无生日」要和「根本没记生日」分得开，不能显示成正常的 0（2026-11-09）
            "birthday_unknown": no_birthday}


def _step_row(r: asyncpg.Record) -> dict[str, Any]:
    return {
        "id": r["id"],
        "goal_id": r["goal_id"],
        "title": r["title"],
        "done": bool(r["done"]),
        "due": r["due"].isoformat() if r["due"] else None,
        "ord": r["ord"],
        "note": r["note"] or "",
        "done_at": r["done_at"].isoformat() if r["done_at"] else None,
        "created_by": r["created_by"],
        "source": r["source"],
    }


async def list_goal_steps(conn: asyncpg.Connection, goal_id: int | None = None) -> list[dict[str, Any]]:
    if goal_id is not None:
        rows = await conn.fetch("SELECT * FROM goal_steps WHERE goal_id=$1 ORDER BY done, ord, id", goal_id)
    else:
        rows = await conn.fetch("SELECT * FROM goal_steps ORDER BY goal_id, done, ord, id")
    return [_step_row(r) for r in rows]


async def add_goal_steps(conn: asyncpg.Connection, goal_id: int, raw_steps: list[dict[str, Any]], actor: str, source: str = "web") -> list[dict[str, Any]]:
    g = await conn.fetchrow("SELECT id FROM goals WHERE id=$1", goal_id)
    if g is None:
        raise Invalid(f"目标 #{goal_id} 不存在")
    if not raw_steps or len(raw_steps) > 20:
        raise Invalid("每次添加 1 到 20 个子步骤")
    max_ord = int(await conn.fetchval("SELECT coalesce(max(ord), 0) FROM goal_steps WHERE goal_id=$1", goal_id) or 0)
    created: list[dict[str, Any]] = []
    for idx, it in enumerate(raw_steps, start=1):
        title = str(it.get("title") or "").strip()
        if not title or len(title) > MAX_TEXT:
            raise Invalid("步骤标题不能为空且不超过 200 字")
        due_val = coerce(F("due", "截止日", "date"), it.get("due")) if it.get("due") else None
        note_val = str(it.get("note") or "").strip()[:MAX_TEXT]
        ord_val = int(it["ord"]) if it.get("ord") is not None else (max_ord + idx)
        r = await conn.fetchrow(
            """INSERT INTO goal_steps(goal_id, title, due, ord, note, created_by, source)
               VALUES ($1, $2, $3, $4, $5, $6, $7) RETURNING *""",
            goal_id, title, due_val, ord_val, note_val, actor, source,
        )
        created.append(_step_row(r))
    return created


async def update_goal_step(conn: asyncpg.Connection, step_id: int, data: dict[str, Any], today_: date, actor: str) -> dict[str, Any] | None:
    async with conn.transaction():
        return await _update_goal_step(conn, step_id, data, today_, actor)


async def _update_goal_step(conn: asyncpg.Connection, step_id: int, data: dict[str, Any], today_: date, actor: str) -> dict[str, Any] | None:
    old = await conn.fetchrow("SELECT * FROM goal_steps WHERE id=$1 FOR UPDATE", step_id)
    if old is None:
        return None
    title = str(data["title"]).strip() if "title" in data and data["title"] is not None else old["title"]
    if not title or len(title) > MAX_TEXT:
        raise Invalid("步骤标题不能为空且不超过 200 字")
    done = coerce(F("done", "完成", "bool"), data["done"]) if "done" in data else old["done"]
    due = coerce(F("due", "截止日", "date"), data["due"]) if "due" in data else old["due"]
    note = str(data["note"]).strip()[:MAX_TEXT] if "note" in data and data["note"] is not None else old["note"]
    ord_val = int(data["ord"]) if "ord" in data and data["ord"] is not None else old["ord"]

    becoming_done = bool(done) and not bool(old["done"])
    r = await conn.fetchrow(
        """UPDATE goal_steps
           SET title=$2, done=$3, due=$4, note=$5, ord=$6,
               done_at = CASE WHEN $3 AND NOT done THEN now() WHEN NOT $3 THEN NULL ELSE done_at END,
               updated_at = now()
           WHERE id=$1 RETURNING *""",
        step_id, title, bool(done), due, note, ord_val,
    )
    out = _step_row(r)
    if becoming_done and data.get("log_progress", True):
        goal_id = r["goal_id"]
        await conn.execute(
            """INSERT INTO goal_logs(goal_id, on_date, note, created_by, source)
               VALUES ($1, $2, $3, $4, 'step')""",
            goal_id, today_, f"完成步骤：{title}", actor,
        )
    elif old["done"] and not done:
        await conn.execute(
            "INSERT INTO goal_logs(goal_id, on_date, note, created_by, source) VALUES ($1, $2, $3, $4, 'step')",
            r["goal_id"], today_, f"重新打开步骤：{title}（此前完成记录不代表当前已完成）", actor,
        )
    # Steps are a plan, not the goal's acceptance criteria. Never infer goal progress from their count.
    return out


async def delete_goal_step(conn: asyncpg.Connection, step_id: int) -> bool:
    return await conn.execute("DELETE FROM goal_steps WHERE id=$1", step_id) == "DELETE 1"


async def goals_digest(conn: asyncpg.Connection, today_: date) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        """SELECT g.id, g.title, g.area, g.target_date, g.progress, g.status, max(l.on_date) FILTER (WHERE l.on_date <= $1) AS last,
                  count(l.id) FILTER (WHERE l.on_date > $1::date - 7 AND l.on_date <= $1) AS week, coalesce(sum(l.amount) FILTER (WHERE l.on_date > $1::date - 7 AND l.on_date <= $1), 0) AS week_amount
           FROM goals g LEFT JOIN goal_logs l ON l.goal_id = g.id WHERE g.status = '进行中' GROUP BY g.id ORDER BY g.target_date NULLS LAST, g.id""", today_)
    step_rows = await conn.fetch("SELECT * FROM goal_steps ORDER BY goal_id, done, ord, id")
    steps_by_goal: dict[int, list[dict[str, Any]]] = {}
    for sr in step_rows:
        steps_by_goal.setdefault(sr["goal_id"], []).append(_step_row(sr))
    out = []
    for r in rows:
        left = (r["target_date"] - today_).days if r["target_date"] else None
        quiet = (today_ - r["last"]).days if r["last"] else None
        g_steps = steps_by_goal.get(r["id"], [])
        undone = [s for s in g_steps if not s["done"]]
        overdue_dues = sorted(s["due"] for s in undone if s.get("due") and s["due"] < today_.isoformat())
        out.append({
            "id": r["id"], "title": r["title"], "area": r["area"],
            "target_date": r["target_date"].isoformat() if r["target_date"] else None,
            "days_left": left, "progress": r["progress"],
            "last": r["last"].isoformat() if r["last"] else None, "days_quiet": quiet,
            "week_logs": r["week"], "week_amount": float(r["week_amount"]),
            "stuck": False, "record_stale": quiet is not None and quiet > 14,
            "record_missing": quiet is None, "late": left is not None and left < 0,
            "overdue_steps": len(overdue_dues),
            "earliest_overdue_due": overdue_dues[0] if overdue_dues else None,
            "steps": g_steps,
            "steps_total": len(g_steps),
            "steps_done": len(g_steps) - len(undone),
            "next_step": undone[0] if undone else None,
        })
    return out


# 健康的每日汇总。累加量是一天里越积越多的（步数、运动、睡眠）；别的（体重、血压、心率……）都按一次次的测量值算。
CUMULATIVE_KINDS = frozenset({
    "步数", "运动", "睡眠", "卧床时间",
    # 2026-11-11 起：这些也是一段段相加的量（距离、楼层、能量、晒太阳的分钟、每次训练的分钟、系统发过几次提醒）
    "步行跑步距离", "骑行距离", "爬楼层数", "活动能量", "静息能量", "站立时间", "站立小时",
    "日光下时间", "体能训练", "正念时长", "洗手时长", "刷牙时长", "饮水量", "咖啡因",
    "心率过高提醒", "心率过低提醒", "心律不齐提醒", "睡眠呼吸暂停提醒", "心肺适能偏低提醒", "环境噪音过大提醒", "耳机音量过大提醒",
})
# health_metrics 里 source 是这个的行，是导入样本算出来的每日汇总（每天每项一条，见 012 迁移）；别的 source 都是手记的。
IMPORT_SOURCE = "apple_health"


# 感知数据的五态（vision 目标 3「不拿残缺数据瞎操心」：没数据、过期、残缺、没接，必须能分清）。
# fresh 完整且新；stale 太久没有新的；partial 有，但只是残片（比如手表半夜没电，整晚睡眠只录到两三个小时），不能当整晚用；
# missing 接了但这一项从没来过；unconfigured 这条管道根本没接。
SENSE_FRESH, SENSE_STALE, SENSE_PARTIAL, SENSE_MISSING, SENSE_UNCONFIGURED = "fresh", "stale", "partial", "missing", "unconfigured"
SENSE_STATES = (SENSE_FRESH, SENSE_STALE, SENSE_PARTIAL, SENSE_MISSING, SENSE_UNCONFIGURED)
# 单日睡眠低于这个小时数，当作设备断电的残片（不是真的只睡了这么久）。2026-11-11 实测：旧 Apple Watch S6 夜里没电，
# 近 7 天只录到 3.49h、2.44h 两段，曾据此发出 high 级「近 7 天平均睡眠仅 3.0 小时」的假警报。
SLEEP_COMPLETE_MIN_HOURS = 3.5
_HOUR_UNITS = frozenset({"", "小时", "h", "hr", "hrs", "hour", "hours"})
# 各项「几天没新的算过期」；没列的按 30 天（体重、血压这类本来就不是天天测）
SENSE_STALE_DAYS = {"睡眠": 3, "步数": 3, "运动": 7}


def sleep_complete(value: float | Decimal, unit: str = "小时") -> bool:
    """一天的睡眠数是不是一整晚。单位不是小时的（手记写了别的单位）不判，当完整。"""
    return float(value) >= SLEEP_COMPLETE_MIN_HOURS or (unit or "").strip().lower() not in _HOUR_UNITS


def sense_state(last_seen: date | None, today_: date, stale_days: int, *, configured: bool = True, partial: bool = False) -> str:
    """五态里的一个。顺序：没接 > 没来过 > 太旧 > 残片 > 新鲜（太旧的残片只说它旧）。"""
    if not configured:
        return SENSE_UNCONFIGURED
    if last_seen is None:
        return SENSE_MISSING
    if (today_ - last_seen).days > stale_days:
        return SENSE_STALE
    return SENSE_PARTIAL if partial else SENSE_FRESH


def _avg(vals: list[Decimal]) -> Decimal:
    # 只有一个数就原样用；几个数的平均保留两位小数
    return vals[0] if len(vals) == 1 else (sum(vals) / len(vals)).quantize(Decimal("0.01"))


def combine_samples(kind: str, samples: list[Any]) -> Decimal:
    """导入样本（health_samples 的行，按时间排好）合成某天某项的一个数。
    累加量：每个来源先各算一天——每段增量相加，当日累计取最大，两种都有取大的；
    来源之间再取最大，因为手机和手表常记的是同一段路，加起来会重复算。
    测量值：多次读数都留在样本里，汇总取当天平均（不分来源），单次读数的上下波动被抹平。"""
    if kind not in CUMULATIVE_KINDS:
        return _avg([s["value"] for s in samples])
    per_source: dict[str, list[Decimal]] = {}  # 来源 -> [增量之和, 累计最大]
    for s in samples:
        acc = per_source.setdefault(s["source"], [Decimal(0), Decimal(0)])
        if s["mode"] == "delta":
            acc[0] += s["value"]
        else:
            acc[1] = max(acc[1], s["value"])
    return max(max(acc) for acc in per_source.values())


def combine_day(kind: str, rows: list[Any]) -> tuple[Decimal, str]:
    """health_metrics 里某天某项的几行合成一个数：当天有手记就以手记为准（手记多半是补记或纠正导入的数），
    手记几条时累加量相加、测量值取平均；没有手记才用导入的每日汇总。"""
    use = [r for r in rows if r["source"] != IMPORT_SOURCE] or rows
    vals = [r["value"] for r in use]
    return (sum(vals) if kind in CUMULATIVE_KINDS else _avg(vals)), use[-1]["unit"]


SLEEP_GAP_TOL_MINUTES = 60


def _union_time_intervals(spans: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    """合并重叠的时间段（不合并间隙），保证真实累计睡眠时长绝不因多源重叠被重复计算。"""
    cleaned = sorted((a, b) for a, b in spans if b > a)
    if not cleaned:
        return []
    out: list[tuple[datetime, datetime]] = [cleaned[0]]
    for a, b in cleaned[1:]:
        pa, pb = out[-1]
        if a <= pb:
            out[-1] = (pa, max(pb, b))
        else:
            out.append((a, b))
    return out


def _cluster_sleep_segments(
    raw_spans: list[tuple[datetime, datetime]],
    *,
    gap_tol: timedelta,
    source: str,
    label: str,
) -> list[dict[str, Any]]:
    """把已去重的睡眠分片按 gap_tol 聚合成连续整觉，同时保留真实有效睡眠时长（不含中途清醒间隙）。"""
    unioned = _union_time_intervals(raw_spans)
    if not unioned:
        return []
    groups: list[list[tuple[datetime, datetime]]] = [[unioned[0]]]
    for seg in unioned[1:]:
        if seg[0] <= groups[-1][-1][1] + gap_tol:
            groups[-1].append(seg)
        else:
            groups.append([seg])

    episodes: list[dict[str, Any]] = []
    for grp in groups:
        full_s = grp[0][0]
        full_e = grp[-1][1]
        asleep_sec = sum((b - a).total_seconds() for a, b in grp)
        if asleep_sec < 15 * 60:
            continue
        span_sec = (full_e - full_s).total_seconds()
        covered: set[date] = set()
        for a, b in grp:
            d = a.date()
            end_d = (b - timedelta(microseconds=1)).date()
            while d <= end_d:
                covered.add(d)
                d += timedelta(days=1)
        episodes.append({
            "start": full_s,
            "end": full_e,
            "asleep_hours": round(asleep_sec / 3600.0, 2),
            "span_hours": round(span_sec / 3600.0, 2),
            "wake_date": full_e.date(),
            "source": source,
            "label": label,
            "covered_dates": covered,
        })
    return episodes


def merge_sleep_episodes(
    sample_segments: list[tuple[datetime, datetime, str]],
    tz: tzinfo,
    *,
    gap_tol_minutes: int = SLEEP_GAP_TOL_MINUTES,
    include_in_bed: bool = True,
) -> list[dict[str, Any]]:
    """全仓库唯一的跨午夜整觉合并函数（docs/backend-standard.md 规范 4）。

    - 优先按「睡眠」阶段分片合并；仅当 include_in_bed=True 且某段卧床记录与已有睡眠整觉不重叠时，
      用「卧床时间」补位。
    - 跨过 00:00 午夜的连续睡眠合并为同一整觉事件，归属到醒来所在自然日（wake_date），
      避免把 19:48→05:08 的 9.2 小时整觉拦腰劈成两天各 4～5 小时的假性睡眠不足。
    """
    gap_tol = timedelta(minutes=max(1, int(gap_tol_minutes)))
    asleep_raw = [(a.astimezone(tz), b.astimezone(tz)) for a, b, k in sample_segments if k == "睡眠" and b > a]
    episodes = _cluster_sleep_segments(asleep_raw, gap_tol=gap_tol, source="health_segments", label="睡眠记录")
    if include_in_bed:
        inbed_raw = [(a.astimezone(tz), b.astimezone(tz)) for a, b, k in sample_segments if k == "卧床时间" and b > a]
        if inbed_raw:
            inbed_eps = _cluster_sleep_segments(inbed_raw, gap_tol=gap_tol, source="in_bed", label="睡眠 · 按卧床记录")
            for ep in inbed_eps:
                overlapped = any(
                    max(ep["start"], ex["start"]) < min(ep["end"], ex["end"]) - timedelta(minutes=15)
                    for ex in episodes
                )
                if not overlapped:
                    episodes.append(ep)
            episodes.sort(key=lambda x: x["start"])
    return episodes


async def load_sleep_sample_segments(
    conn: asyncpg.Connection,
    scan_lo: datetime,
    scan_hi: datetime,
    tz: tzinfo,
    *,
    kinds: tuple[str, ...] = ("睡眠", "卧床时间"),
) -> list[tuple[datetime, datetime, str]]:
    """从 health_samples 读取 [scan_lo, scan_hi) 邻域内的真实睡眠/卧床分段（绝不读心率臆测）。"""
    seg_rows = await conn.fetch(
        """SELECT kind, measured_at, value, unit FROM health_samples
           WHERE kind = ANY($1::text[]) AND measured_at IS NOT NULL
             AND measured_at >= $2 AND measured_at < $3
           ORDER BY measured_at ASC""",
        list(kinds),
        scan_lo - timedelta(hours=14),
        scan_hi + timedelta(hours=12),
    )
    sample_segs: list[tuple[datetime, datetime, str]] = []
    for r in seg_rows:
        st_dt = r["measured_at"].astimezone(tz)
        val_f = max(0.0, float(r["value"] or 0.0))
        u = str(r["unit"] or "小时").strip().lower()
        hrs = val_f / 60.0 if u in ("分钟", "min", "mins", "m") else val_f
        if 0.01 <= hrs <= 18.0:
            sample_segs.append((st_dt, st_dt + timedelta(hours=hrs), str(r["kind"])))
    return sample_segs


def daily_sleep_from_episodes(
    episodes: list[dict[str, Any]],
) -> tuple[dict[date, float], set[date]]:
    """按醒来自然日汇总完整整觉小时数，同时返回所有已有分段样本覆盖到的自然日集合。"""
    by_wake_day: dict[date, float] = {}
    covered_days: set[date] = set()
    for ep in episodes:
        wd = ep["wake_date"]
        by_wake_day[wd] = round(by_wake_day.get(wd, 0.0) + float(ep["asleep_hours"]), 3)
        covered_days.update(ep.get("covered_dates") or {wd})
    return by_wake_day, covered_days


async def _sleep_sense(conn: asyncpg.Connection, today_: date, daily: list[tuple[date, Decimal, str]]) -> dict[str, Any]:
    """睡眠这一项的感知状态与「能拿来判断的」近 7 天：低于 SLEEP_COMPLETE_MIN_HOURS 的单日是残片，不进均值、不触发失眠判断。
    返回里 valid_nights / partial_nights 是近 7 天各有几晚；avg_7d 只用完整的夜晚算，且至少 2 晚才给。"""
    window = [(d, float(v), u) for d, v, u in daily if d > today_ - timedelta(days=7)]
    complete = [x for x in window if sleep_complete(x[1], x[2])]
    partial = [x for x in window if not sleep_complete(x[1], x[2])]
    configured = bool(daily) or bool(await conn.fetchval("SELECT EXISTS(SELECT 1 FROM health_samples)"))
    state = sense_state(daily[-1][0] if daily else None, today_, SENSE_STALE_DAYS["睡眠"], configured=configured,
                        partial=bool(daily) and not sleep_complete(daily[-1][1], daily[-1][2]))
    return {"state": state, "min_hours": SLEEP_COMPLETE_MIN_HOURS,
            "valid_nights": len(complete), "partial_nights": len(partial),
            "partial_dates": [d.isoformat() for d, _, _ in partial],
            "avg_7d": round(sum(x[1] for x in complete) / len(complete), 1) if len(complete) >= 2 else None}


async def health_digest(conn: asyncpg.Connection, today_: date, *, tz: tzinfo | None = None) -> dict[str, Any]:
    # 最新值和 60 天趋势都读每日汇总：每天每项先用 combine_day 合成一个数
    # 睡眠项若存在真实分段时间戳（health_samples），统一按跨午夜整觉归属醒来日，不把一觉拆成两晚失眠
    use_tz = tz or clock.zone()
    rows = await conn.fetch(
        """SELECT kind, on_date, value, unit, source FROM health_metrics m
           WHERE on_date > $1::date - 60 OR on_date = (SELECT max(on_date) FROM health_metrics x WHERE x.kind = m.kind)
           ORDER BY kind, on_date, id""", today_)
    due = await conn.fetch("SELECT id, title, kind, next_due FROM health_records WHERE next_due IS NOT NULL AND next_due <= $1::date + 30 ORDER BY next_due", today_)
    scan_lo = datetime.combine(today_ - timedelta(days=62), datetime.min.time(), tzinfo=use_tz)
    scan_hi = datetime.combine(today_ + timedelta(days=1), datetime.min.time(), tzinfo=use_tz)
    sleep_segs = await load_sleep_sample_segments(conn, scan_lo, scan_hi, use_tz, kinds=("睡眠",))
    ep_by_day, ep_covered_days = daily_sleep_from_episodes(
        merge_sleep_episodes(sleep_segs, use_tz, include_in_bed=False)
    )

    by_kind: dict[str, dict[date, list[asyncpg.Record]]] = {}
    for r in rows:
        by_kind.setdefault(r["kind"], {}).setdefault(r["on_date"], []).append(r)
    latest: list[dict[str, Any]] = []
    series: dict[str, list[list[Any]]] = {}
    states: dict[str, str] = {}   # 每一项最新读数的五态：fresh / stale / partial（睡眠残片）
    sleep_daily: list[tuple[date, Decimal, str]] = []
    for kind, days in by_kind.items():
        if kind == "睡眠" and ep_covered_days:
            merged_sleep: dict[date, tuple[Decimal, str]] = {}
            for d, rs in days.items():
                has_manual = any(r["source"] != IMPORT_SOURCE for r in rs)
                if has_manual:
                    merged_sleep[d] = combine_day(kind, rs)
                elif d in ep_by_day:
                    merged_sleep[d] = (Decimal(str(ep_by_day[d])), "小时")
                elif d not in ep_covered_days:
                    merged_sleep[d] = combine_day(kind, rs)
                # d in ep_covered_days 且不在 ep_by_day（如早睡前半截并入了次日整觉）：不重复计作单日失眠
            for d, hrs in ep_by_day.items():
                if d <= today_ and d not in merged_sleep:
                    merged_sleep[d] = (Decimal(str(hrs)), "小时")
            daily = sorted((d, v, u) for d, (v, u) in merged_sleep.items())
            if not daily:
                daily = [(d, *combine_day(kind, rs)) for d, rs in days.items()]
        else:
            daily = [(d, *combine_day(kind, rs)) for d, rs in days.items()]
        d, v, unit = daily[-1]
        partial = kind == "睡眠" and not sleep_complete(v, unit)
        latest.append({"kind": kind, "value": float(v), "unit": unit, "on_date": d.isoformat()})
        states[kind] = sense_state(d, today_, SENSE_STALE_DAYS.get(kind, 30), partial=partial)
        pts = [[d.isoformat(), float(v)] for d, v, _ in daily if d > today_ - timedelta(days=60)]
        if pts:
            series[kind] = pts
        if kind == "睡眠":
            sleep_daily = daily
    return {"latest": latest,
            "series": series,
            "states": states,
            "sleep": await _sleep_sense(conn, today_, sleep_daily),
            "due": [{"id": r["id"], "title": r["title"], "kind": r["kind"], "next_due": r["next_due"].isoformat(), "in_days": (r["next_due"] - today_).days} for r in due]}


def finance_range(today_: date, period: str | None = None, start: str | None = None, end: str | None = None) -> tuple[date, date]:
    """财务汇总的起止日期，两头都算。给了 start 就是 start 到 end（不给 end 就到今天）；
    否则看 period：this_month 本月 1 日到今天（默认）、last_month 上个自然月、YYYY 那一整年、YYYY-MM 那一整月。"""
    if start or end:
        if not start:
            raise Invalid("给了 end 也要给 start")
        s = coerce(F("start", "start", "date"), start)
        e = coerce(F("end", "end", "date"), end) if end else today_
    else:
        p = str(period or "this_month").strip()
        first = today_.replace(day=1)
        try:
            if p == "this_month":
                s, e = first, today_
            elif p == "last_month":
                e = first - timedelta(days=1)
                s = e.replace(day=1)
            elif re.fullmatch(r"\d{4}", p):
                s, e = date(int(p), 1, 1), date(int(p), 12, 31)
            elif m := re.fullmatch(r"(\d{4})-(\d{2})", p):
                s = date(int(m[1]), int(m[2]), 1)
                e = (s.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
            else:
                raise Invalid("period 只能是 this_month、last_month、YYYY 或 YYYY-MM")
        except ValueError as exc:
            raise Invalid(f"period {p} 不是真实的年月") from exc
    if s > e:
        raise Invalid("start 不能晚于 end")
    return s, e


SUB_WINDOW_DAYS = 30


async def subscriptions_brief(conn: asyncpg.Connection, today_: date) -> dict[str, Any]:
    """订阅和扣费（计划阶段 3.2，以前她读不到）：在用的几项、未来 30 天要扣的、近 30 天扣过的。
    订阅和下次续费的出处是 mail.subscriptions（经 domain_hooks 登记，日历页也用它）；扣过的是 charges。"""
    subs_fn = _PROVIDERS.get("mail.subscriptions")
    pack = await subs_fn(conn, today_) if subs_fn else {"subscriptions": []}
    live = [s for s in pack.get("subscriptions") or [] if not s.get("lapsed")]
    upcoming = sorted((s for s in live if s.get("days_left") is not None and 0 <= s["days_left"] <= SUB_WINDOW_DAYS),
                      key=lambda s: s["days_left"])
    monthly: dict[str, float] = {}
    for s in live:
        if s.get("monthly") is not None:
            cur = s.get("currency") or "JPY"
            monthly[cur] = round(monthly.get(cur, 0.0) + float(s["monthly"]), 2)
    charged = await conn.fetch(
        """SELECT merchant, product, kind, amount, currency, charged_on FROM charges
           WHERE voided_by = '' AND charged_on >= $1 AND charged_on <= $2 ORDER BY charged_on DESC, id DESC LIMIT 40""",
        today_ - timedelta(days=SUB_WINDOW_DAYS), today_)
    return {
        "active": len(live),
        "monthly_by_currency": monthly,
        "next_30_days": [{"merchant": s["merchant"], "product": s.get("product") or "", "amount": s.get("amount"),
                          "currency": s.get("currency") or "JPY", "on": s["next_renewal"], "estimated": bool(s.get("estimated")),
                          **({"manual": True, "id": s["manual_id"]} if s.get("manual") else {})} for s in upcoming],
        # 他手记的固定订阅全列上编号（计划阶段 3.2 补，2026-11-16 评测 S2）：他说哪条记错了，她拿编号直接用
        # hakoniwa_update(collection="manual_subscriptions", id=…) 改，不用再去列一遍。以前汇总里没编号，她看出错了也没法直接改
        "manual": [{"id": s["manual_id"], "service": s["merchant"], "amount": s.get("amount"), "currency": s.get("currency") or "JPY",
                    "next_renewal": s.get("next_renewal")} for s in live if s.get("manual")],
        "charged_last_30_days": [{"merchant": r["merchant"], "product": r["product"] or "", "kind": r["kind"],
                                  "amount": float(r["amount"]) if r["amount"] is not None else None, "currency": r["currency"] or "JPY",
                                  "on": r["charged_on"].isoformat() if r["charged_on"] else None} for r in charged],
        "note": "estimated=true 的下次扣费日是按上次扣费和周期推的；manual 是他手记的固定订阅，带的 id 是 manual_subscriptions 的编号",
    }


async def finance_digest(conn: asyncpg.Connection, sealer: Sealer, today_: date, start: date | None = None, end: date | None = None) -> dict[str, Any]:
    """余额和净值是现在的；收支和分类按 start 到 end（默认本月 1 日到今天）；预算永远比当月。疑似重复（dup_of）的不算。"""
    acct_col = COLLECTIONS["accounts"]
    acct_rows = await conn.fetch("SELECT * FROM accounts WHERE NOT archived ORDER BY owner, id")
    accounts = [_row(acct_col, r, sealer) for r in acct_rows]
    net_worth: dict[str, float] = {}
    by_owner_balance: dict[str, dict[str, float]] = {"个人": {}, "公司": {}}
    for a in accounts:
        if a["balance"] is not None:
            cur = a["currency"] or "JPY"
            val = float(a["balance"])
            net_worth[cur] = round(net_worth.get(cur, 0.0) + val, 2)
            ow = a["owner"] if a["owner"] in by_owner_balance else "个人"
            by_owner_balance[ow][cur] = round(by_owner_balance[ow].get(cur, 0.0) + val, 2)

    start, end = start or today_.replace(day=1), end or today_
    # 四本账（2026-11-15）：个人 = 「个人收支」这本（代购不算你的收支，单列在 by_book）；公司 = 合伙卡牌 + 自营生意。
    # 退货、取消标了不计入的（void_reason）和疑似重复的一样不算
    tx_sums = await conn.fetch(
        """SELECT direction, currency, category, book, sum(amount) AS total
           FROM transactions WHERE on_date BETWEEN $1 AND $2 AND dup_of IS NULL AND void_reason = ''
           GROUP BY direction, currency, category, book""", start, end)
    income: dict[str, float] = {}
    expense: dict[str, float] = {}
    cat_map: dict[tuple[str, str], float] = {}
    owner_exp: dict[str, dict[str, float]] = {"个人": {}, "公司": {}}
    owner_inc: dict[str, dict[str, float]] = {"个人": {}, "公司": {}}
    cat_owner: dict[str, dict[tuple[str, str], float]] = {"个人": {}, "公司": {}}
    book_exp: dict[str, dict[str, float]] = {b: {} for b in TX_BOOKS}
    book_inc: dict[str, dict[str, float]] = {b: {} for b in TX_BOOKS}
    book_out: dict[str, dict[str, float]] = {b: {} for b in TX_BOOKS}   # 支出 + 转账：代购垫出去的钱多记成转账
    for r in tx_sums:
        cur, amt = r["currency"] or "JPY", float(r["total"] or 0)
        bk = r["book"] if r["book"] in book_exp else "个人收支"
        ow = {"个人收支": "个人", "合伙卡牌": "公司", "自营生意": "公司"}.get(bk)
        if r["direction"] == "收入":
            book_inc[bk][cur] = round(book_inc[bk].get(cur, 0.0) + amt, 2)
        elif r["direction"] in ("支出", "转账"):
            book_out[bk][cur] = round(book_out[bk].get(cur, 0.0) + amt, 2)
        if r["direction"] == "支出":
            book_exp[bk][cur] = round(book_exp[bk].get(cur, 0.0) + amt, 2)
        if ow is None:
            continue
        if r["direction"] == "收入":
            income[cur] = round(income.get(cur, 0.0) + amt, 2)
            owner_inc[ow][cur] = round(owner_inc[ow].get(cur, 0.0) + amt, 2)
        elif r["direction"] == "支出":
            expense[cur] = round(expense.get(cur, 0.0) + amt, 2)
            cat_map[(r["category"], cur)] = round(cat_map.get((r["category"], cur), 0.0) + amt, 2)
            owner_exp[ow][cur] = round(owner_exp[ow].get(cur, 0.0) + amt, 2)
            key = (r["category"] or "", cur)
            cat_owner[ow][key] = round(cat_owner[ow].get(key, 0.0) + amt, 2)

    def _cats(m: dict[tuple[str, str], float]) -> list[dict[str, Any]]:
        return [{"category": k[0], "currency": k[1], "amount": v}
                for k, v in sorted(m.items(), key=lambda x: (x[0][1], -x[1]))]

    by_category = _cats(cat_map)
    by_cat_owner = {ow: _cats(cat_owner[ow]) for ow in ("个人", "公司")}
    # 每类金额最大的 3 笔直接跟在分类合计上（2026-11-15）：问「这个月钱花在哪」时，她以前拿到合计后
    # 还要按类把流水一页页列出来（一句话列了 14 次、65 秒），因为流水清单超长会被截短。
    top_rows = await conn.fetch(
        """SELECT category, currency, on_date, amount, merchant, book FROM (
               SELECT category, currency, on_date, amount, merchant, book,
                      row_number() OVER (PARTITION BY category, currency ORDER BY amount DESC, id DESC) AS rn
               FROM transactions
               WHERE direction = '支出' AND book <> '代购' AND on_date BETWEEN $1 AND $2 AND dup_of IS NULL AND void_reason = ''
           ) t WHERE rn <= 3 ORDER BY category, currency, rn""", start, end)
    top_by_cat: dict[tuple[str, str], list[str]] = {}
    for r in top_rows:
        who_paid = (r["merchant"] or "").strip()[:24] or "（没记商家）"
        book_tag = "" if r["book"] == "个人收支" else f"〔{r['book']}〕"
        top_by_cat.setdefault((r["category"], r["currency"] or "JPY"), []).append(
            f"{r['on_date'].strftime('%m-%d')} {who_paid} {float(r['amount']):g}{book_tag}")
    for c in by_category:
        c["top"] = top_by_cat.get((c["category"], c["currency"]), [])
    tx_col = COLLECTIONS["transactions"]
    recent_rows = await conn.fetch(
        """SELECT * FROM (
               (SELECT * FROM transactions WHERE owner = '个人' ORDER BY on_date DESC, id DESC LIMIT 80)
               UNION ALL
               (SELECT * FROM transactions WHERE owner <> '个人' ORDER BY on_date DESC, id DESC LIMIT 100)
           ) t
           ORDER BY on_date DESC, id DESC"""
    )
    recent = [_row(tx_col, r, sealer) for r in recent_rows]
    tx_count_by_owner = {"个人": 0, "公司": 0}
    tx_count = 0
    for r in await conn.fetch("SELECT owner, count(*) AS c FROM transactions GROUP BY owner"):
        tx_count += int(r["c"])
        if r["owner"] in tx_count_by_owner:
            tx_count_by_owner[r["owner"]] = int(r["c"])
    escrow = await _escrow_digest(conn, sealer)
    shop_fn = _PROVIDERS.get("shop.digest")
    shop_summary = await shop_fn(conn, start, end) if shop_fn else {}

    # 月预算比的是当月：本月 1 日到今天
    month_start = today_.replace(day=1)
    cat_owner_map: dict[tuple[str, str, str], float] = {}
    for r in await conn.fetch(
            """SELECT category, CASE WHEN book = '个人收支' THEN '个人' WHEN book = '代购' THEN '代购' ELSE '公司' END AS owner,
                      currency, sum(amount) AS total FROM transactions
               WHERE direction = '支出' AND on_date BETWEEN $1 AND $2 AND dup_of IS NULL AND void_reason = ''
               GROUP BY 1, 2, 3""", month_start, today_):
        cat_owner_map[(r["category"], r["owner"], r["currency"])] = round(float(r["total"] or 0), 2)
    b_col = COLLECTIONS["budgets"]
    b_rows = await conn.fetch("SELECT * FROM budgets ORDER BY owner, currency, category")
    budgets = []
    for r in b_rows:
        b = _row(b_col, r, sealer)
        spent = cat_owner_map.get((b["category"], b["owner"], b["currency"]), 0.0)
        limit_val = float(b["monthly_limit"] or 0)
        ratio = round(spent / limit_val, 3) if limit_val > 0 else 0.0
        budgets.append(b | {"spent": spent, "ratio": ratio, "over": ratio >= 1.0, "warn": 0.8 <= ratio < 1.0})

    overview = await books_overview(conn)
    subs = await subscriptions_brief(conn, today_)
    # 顺序有讲究：助手拿到的工具结果超长时只留头约 3000 字、尾约 1500 字（repeat_guard），
    # 所以先放各本账的合计、生意利润这些短的结论，长清单（流水、在途单、账本明细）放最后（2026-11-15）
    return {
        "subscriptions": subs,
        "period": {
            "start": start.isoformat(),
            "end": end.isoformat(),
            # 四本账各自的支出、收入；代购的 out 含记成转账的垫付
            "by_book": {b: {"expense": book_exp[b], "income": book_inc[b], "out": book_out[b]} for b in TX_BOOKS},
            "expense_by_owner": owner_exp,
            "income_by_owner": owner_inc,
            "income": income,
            "expense": expense,
            "by_category": by_category,
            "by_category_by_owner": by_cat_owner,
        },
        "books": {
            "daigou": overview["daigou"]["by_currency"],
            "unsure_count": overview["unsure_total"],
            "not_counted_count": overview["not_counted_total"],
            "note": "个人 = 个人收支这本；代购、合伙卡牌、自营生意各算各的。拿不准归哪本、标了不计入的明细在 books_detail",
        },
        # 煤炉 / Yahoo!フリマ 生意：同一时间段里已完结订单的实收、归属、成本登记和缺口（见 shop.digest）
        "shop": shop_summary,
        "budgets": budgets,
        "budget_period": {"start": month_start.isoformat(), "end": today_.isoformat()},
        "net_worth": net_worth,
        "balance_by_owner": by_owner_balance,
        "accounts": accounts,
        "default_owner": "个人",
        "tx_count": tx_count,
        "tx_count_by_owner": tx_count_by_owner,
        "books_detail": overview,
        "escrow": escrow,
        "recent": recent,
    }


async def books_overview(conn: asyncpg.Connection) -> dict[str, Any]:
    """四本账不分时段的情况：代购垫出去多少、收回多少、还差多少；哪些流水拿不准归哪本账（等用户确认）；哪些标了不计入。"""
    owed: dict[str, dict[str, float]] = {}
    for r in await conn.fetch(
            """SELECT currency,
                      coalesce(sum(amount) FILTER (WHERE direction IN ('支出', '转账')), 0) AS paid,
                      coalesce(sum(amount) FILTER (WHERE direction = '收入'), 0) AS back
               FROM transactions WHERE book = '代购' AND dup_of IS NULL AND void_reason = '' GROUP BY currency"""):
        paid, back = float(r["paid"] or 0), float(r["back"] or 0)
        owed[r["currency"] or "JPY"] = {"paid": round(paid, 2), "back": round(back, 2), "outstanding": round(paid - back, 2)}

    def _brief(r: asyncpg.Record, *extra: str) -> dict[str, Any]:
        out = {"id": r["id"], "on_date": r["on_date"].isoformat() if r["on_date"] else None, "direction": r["direction"],
               "amount": _money(r["amount"]), "currency": r["currency"], "merchant": r["merchant"]}
        out.update({k: r[k] for k in extra})
        return out

    daigou = await conn.fetch(
        """SELECT id, on_date, direction, amount, currency, merchant, person_id FROM transactions
           WHERE book = '代购' AND dup_of IS NULL AND void_reason = '' ORDER BY on_date DESC, id DESC LIMIT 30""")
    guess = await conn.fetch(
        """SELECT id, on_date, direction, amount, currency, merchant, category, book FROM transactions
           WHERE book_by = 'guess' AND dup_of IS NULL AND void_reason = '' ORDER BY on_date DESC, id DESC LIMIT 30""")
    voided = await conn.fetch(
        """SELECT id, on_date, direction, amount, currency, merchant, book, void_reason FROM transactions
           WHERE void_reason <> '' AND dup_of IS NULL ORDER BY on_date DESC, id DESC LIMIT 20""")
    unsure_total = int(await conn.fetchval(
        "SELECT count(*) FROM transactions WHERE book_by = 'guess' AND dup_of IS NULL AND void_reason = ''") or 0)
    not_counted_total = int(await conn.fetchval(
        "SELECT count(*) FROM transactions WHERE void_reason <> '' AND dup_of IS NULL") or 0)
    return {
        "unsure_total": unsure_total,
        "not_counted_total": not_counted_total,
        "daigou": {"by_currency": owed, "items": [_brief(r, "person_id") for r in daigou]},
        # 规则拿不准、先放在某本账里的：问用户归哪本，用 update 改 book
        "unsure": [_brief(r, "category", "book") for r in guess],
        "not_counted": [_brief(r, "book", "void_reason") for r in voided],
    }


def _money(value: Any) -> int | float | None:
    if value is None:
        return None
    num = float(value)
    return int(num) if num.is_integer() else round(num, 2)


async def _escrow_digest(conn: asyncpg.Connection, sealer: Sealer) -> dict[str, Any]:
    """在途订单（买家已拍、还没结算）。不进 transactions 的收支合计。"""
    agg_rows = await conn.fetch(
        """SELECT owner, currency, count(*) AS c,
                  coalesce(sum(gross_amount), 0) AS g,
                  coalesce(sum(coalesce(est_net_amount, gross_amount)), 0) AS n
           FROM escrow_orders
           WHERE stage IN ('awaiting_payment', 'awaiting_shipment', 'awaiting_settlement')
           GROUP BY owner, currency""")
    gross: dict[str, float] = {}
    est_net: dict[str, float] = {}
    gross_by_owner: dict[str, dict[str, float]] = {"个人": {}, "公司": {}}
    est_net_by_owner: dict[str, dict[str, float]] = {"个人": {}, "公司": {}}
    count_by_owner = {"个人": 0, "公司": 0}
    total_count = 0
    for a in agg_rows:
        cur = a["currency"] or "JPY"
        ow = a["owner"] if a["owner"] in count_by_owner else "个人"
        c_num = int(a["c"] or 0)
        g = float(a["g"] or 0)
        n = float(a["n"] or 0)
        total_count += c_num
        count_by_owner[ow] += c_num
        gross[cur] = round(gross.get(cur, 0.0) + g, 2)
        est_net[cur] = round(est_net.get(cur, 0.0) + n, 2)
        gross_by_owner[ow][cur] = round(gross_by_owner[ow].get(cur, 0.0) + g, 2)
        est_net_by_owner[ow][cur] = round(est_net_by_owner[ow].get(cur, 0.0) + n, 2)
    rows = await conn.fetch(
        """SELECT * FROM escrow_orders
           WHERE stage IN ('awaiting_payment', 'awaiting_shipment', 'awaiting_settlement')
           ORDER BY ordered_on DESC, id DESC LIMIT 100""")
    items = [{
        "id": r["id"], "source": r["source"], "ext_id": r["ext_id"], "marketplace": r["marketplace"],
        "item_id": r["item_id"], "title": r["title"],
        "ordered_on": r["ordered_on"].isoformat() if r["ordered_on"] else None,
        "gross_amount": _money(r["gross_amount"]), "est_net_amount": _money(r["est_net_amount"]),
        "currency": r["currency"] or "JPY", "owner": r["owner"], "stage": r["stage"],
        "note": sealer.open(r["note"]) if r["note"] else "",
    } for r in rows]
    return {
        "items": items, "count": total_count, "count_by_owner": count_by_owner,
        "gross": gross, "est_net": est_net, "gross_by_owner": gross_by_owner, "est_net_by_owner": est_net_by_owner,
    }


async def documents_digest(conn: asyncpg.Connection, sealer: Sealer, today_: date) -> dict[str, Any]:
    c = COLLECTIONS["documents"]
    rows = await conn.fetch("SELECT * FROM documents ORDER BY archived, expires_on NULLS LAST, id DESC")
    items = [_row(c, r, sealer) | {"in_days": (r["expires_on"] - today_).days if r["expires_on"] else None} for r in rows]
    due = []
    for r in rows:
        if not r["archived"] and r["expires_on"] is not None:
            in_days = (r["expires_on"] - today_).days
            if in_days <= 30:
                due.append({
                    "id": r["id"],
                    "title": r["title"],
                    "kind": r["kind"],
                    "owner": r["owner"],
                    "expires_on": r["expires_on"].isoformat(),
                    "in_days": in_days,
                })
    return {"due": sorted(due, key=lambda x: x["in_days"]), "items": items}


async def devices_digest(conn: asyncpg.Connection, sealer: Sealer, today_: date) -> dict[str, Any]:
    c = COLLECTIONS["devices"]
    rows = await conn.fetch("SELECT * FROM devices ORDER BY status = '在用' DESC, warranty_until NULLS LAST, id")
    items = [_row(c, r, sealer) for r in rows]
    warranty_due = []
    for r in rows:
        if r["status"] in ("在用", "备用") and r["warranty_until"] is not None:
            in_days = (r["warranty_until"] - today_).days
            if in_days <= 30:
                warranty_due.append({
                    "id": r["id"],
                    "name": r["name"],
                    "kind": r["kind"],
                    "model": r["model"],
                    "warranty_until": r["warranty_until"].isoformat(),
                    "in_days": in_days,
                })
    machines_fn = _PROVIDERS.get("machine_metrics.latest_by_node")
    machines = await machines_fn(conn) if machines_fn else []
    return {"machines": machines, "machines_with_issues": [m["node"] for m in machines if m["issues"]],
            "warranty_due": sorted(warranty_due, key=lambda x: x["in_days"]), "items": items}


async def person_dossier(conn: asyncpg.Connection, nenrin: Any, sealer: Sealer, person_id: int) -> dict[str, Any] | None:
    """立体人脉档案：聚合一个人的基本资料、往来、约定、共同经历（life_events）、随笔提及（journal）、流水提及（transactions）与年轮事实。"""
    p = await get(conn, COLLECTIONS["people"], person_id, sealer)
    if p is None:
        return None
    inter_rows = await conn.fetch("SELECT * FROM interactions WHERE person_id=$1 ORDER BY on_date DESC, id DESC LIMIT 80", person_id)
    prom_rows = await conn.fetch("SELECT * FROM promises WHERE person_id=$1 ORDER BY done, due NULLS LAST, id DESC", person_id)
    interactions = [_row(COLLECTIONS["interactions"], r, sealer) for r in inter_rows]
    promises = [_row(COLLECTIONS["promises"], r, sealer) for r in prom_rows]

    raw_tokens = [p["name"]] + split_aka(p.get("aka"))
    tokens = [t.strip().lower() for t in raw_tokens if t and len(t.strip()) >= 2]
    if not tokens and (p.get("name") or "").strip():
        tokens = [p["name"].strip().lower()]

    def _hit(*texts: Any) -> bool:
        if not tokens:
            return False
        joined = " ".join(str(x or "") for x in texts).lower()
        return any(tok in joined for tok in tokens)

    linked = await conn.fetch("SELECT e.* FROM life_events e JOIN event_people ep ON ep.event_id=e.id WHERE ep.person_id=$1 ORDER BY e.on_date DESC, e.id DESC LIMIT 200", person_id)
    shared_events = [_row(COLLECTIONS["life_events"], r, sealer) for r in linked]   # 先按关系表（2026-11-08 加）
    seen_ids = {e["id"] for e in shared_events}
    ev_rows = await conn.fetch("SELECT * FROM life_events ORDER BY on_date DESC, id DESC LIMIT 200")
    for r in ev_rows:
        if r["id"] in seen_ids:
            continue
        item = _row(COLLECTIONS["life_events"], r, sealer)   # detail 是密文，解开再匹配（回归：曾在密文上做子串匹配）
        if _hit(item.get("people"), item.get("title"), item.get("detail")):
            shared_events.append(item)
    shared_events.sort(key=lambda e: (e.get("on_date") or "", e["id"]), reverse=True)

    jr_rows = await conn.fetch("SELECT * FROM journal ORDER BY on_date DESC, id DESC LIMIT 120")
    journals = []
    for r in jr_rows:
        item = _row(COLLECTIONS["journal"], r, sealer)
        if _hit(item.get("body"), item.get("tags")):
            journals.append(item)

    tx_rows = await conn.fetch("SELECT * FROM transactions WHERE dup_of IS NULL ORDER BY on_date DESC, id DESC LIMIT 200")
    transactions = []
    for r in tx_rows:
        item = _row(COLLECTIONS["transactions"], r, sealer)
        if _hit(item.get("merchant"), item.get("note")):
            transactions.append(item)

    facts: list[dict[str, Any]] = []
    nenrin_error: str | None = None
    if nenrin is not None:
        try:
            all_facts = await nenrin.facts(limit=300)
            for f in all_facts:
                if _hit(f.get("text"), f.get("project")):
                    facts.append({
                        "id": f["id"],
                        "project": f.get("project") or "",
                        "category": f.get("category") or "",
                        "text": f.get("text") or "",
                        "evidence_date": f.get("evidence_date") or "",
                    })
        except Exception as exc:  # noqa: BLE001
            nenrin_error = str(exc)[:200] or "年轮暂时读不到"

    wechat_fn = _PROVIDERS.get("wechat_archive.person_wechat")
    out = {
        "person": p,
        "interactions": interactions,
        "promises": promises,
        "wechat": await wechat_fn(conn, person_id) if wechat_fn else {},
        "shared_events": shared_events[:25],
        "journals": journals[:20],
        "transactions": transactions[:25],
        "facts": facts[:20],
    }
    if nenrin_error:
        out["nenrin_error"] = nenrin_error
    return out



async def search(conn: asyncpg.Connection, c: C, sealer: Sealer, q: str, *, can_sealed: bool, limit: int = 30, sealed_scan: int = 2000) -> list[dict[str, Any]]:
    """搜一个集合。明文的文字列用 ILIKE 在库里筛（明文标题列有 trigram 索引）；封存列只能解密后在 Python 里找，按新到旧最多扫 sealed_scan 行。
    回归：原来每个集合只看最近 300 条，老记录搜不到。"""
    ql = q.lower()
    plain_cols = [f.name for f in c.fields if f.type in ("text", "longtext", "choice") and not f.sealed]
    hits: dict[int, dict[str, Any]] = {}
    if plain_cols:
        where = " OR ".join(f"{col} ILIKE '%' || $1 || '%'" for col in plain_cols)
        for r in await conn.fetch(f"SELECT * FROM {c.table} WHERE {where} ORDER BY {c.order} LIMIT $2", q, limit):
            hits[r["id"]] = _row(c, r, sealer)
    if can_sealed and any(f.sealed for f in c.fields) and len(hits) < limit:
        offset = 0
        while offset < sealed_scan and len(hits) < limit:
            rows = await conn.fetch(f"SELECT * FROM {c.table} ORDER BY {c.order} LIMIT 200 OFFSET $1", offset)
            if not rows:
                break
            for r in rows:
                if r["id"] in hits:
                    continue
                item = _row(c, r, sealer)
                if any(ql in str(item.get(f.name) or "").lower() for f in c.fields if f.sealed):
                    hits[r["id"]] = item
                    if len(hits) >= limit:
                        break
            offset += 200
    return list(hits.values())
