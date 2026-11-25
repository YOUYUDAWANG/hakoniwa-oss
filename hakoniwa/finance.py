"""钱（Finance）：CSV 账单导入（PayPay、支付宝、微信支付、通用 CSV）与邮箱扣费同步。
自动识别表头、去重（按外部单号，没有就按日期、时刻、商家、金额的指纹加上在文件里第几次出现）、按商家名初步归类。
邮箱收据和账单、手工记的像是同一笔钱时，把邮箱那条标成疑似重复（dup_of），不删不合并，不计入汇总。
"""

from __future__ import annotations

import csv
import hashlib
import io
import logging
import re
import unicodedata
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import asyncpg

from . import clock, domains, fx
from .seal import Sealer

log = logging.getLogger("hakoniwa.finance")

# 卡牌专营店/フリマ，或煤炉/骏河屋/雅虎上的卡牌谷子进货放在「日用」之前；煤炉单纯买日用品仍落回「日用」个人消费。
_FLEA_PAT = (
    r"(?:メルカリ|mercari|駿河屋|Yahoo!かんたん決済|ヤフオク"
    r"|Yahoo!\s*(?:フリマ|オークション|拍卖|拍賣)"
    r"|ペイペイフリマ|paypay\s*フリマ|雅虎(?:拍卖|拍賣|フリマ|オークション)?"
    r"|ラクマ|rakuma)"
)
_GOODS_PAT = (
    r"(?:カード|ポケ|遊戯王|(?<![A-Za-z0-9])(?:SAR|AR|SR|UR|CHR|CSR|RR|RRR|SEC|BOX)(?![A-Za-z0-9])|"
    r"パック|スリーブ|ローダー|アクリルスタンド|アクスタ|缶バッジ|フィギュア|まとめ売り|仕入|在庫|[0-9０-９]+\s*枚)"
)
_CARD_TERMS = (
    r"ポケモンカード|ポケカ|pok[eé]mon\s*card|遊戯王|遊☆戯☆王|(?<![a-z])ocg(?![a-z])|"
    r"デュエリスト|デュエル・?マスターズ|デュエマ|ワンピ(?:ース)?カード|"
    r"ヴァイス(?:シュヴァルツ)?|ユニオンアリーナ|マジック[:：]?ザ[:：]?ギャザリング|(?<![A-Za-z0-9])MTG(?![A-Za-z0-9])|"
    r"トレカ|トレーディングカード|シングルカード|カードゲーム|"
    r"アルティメット(?:レア)?|レリーフ|プリズマ(?:ティック)?|プリシク|オバプリ|オーバーフレーム|"
    r"クオシク|シークレット(?:レア)?|ウルトラレア|スーパーレア|コレクターズレア|ホログラフィック|20thシク|25thシク|"
    r"プロモ(?:カード)?|ブースターパック|拡張パック|マスターボールミラー|モンスターボールミラー|"
    r"(?<![A-Za-z0-9])[A-Z0-9]{2,5}-(?:JP|AE|EN|KR)[0-9]{3}(?![A-Za-z0-9])|"
    r"晴れる屋|カードラッシュ|カードラボ|ドラゴンスター|宝可梦卡|游戏王|卡牌"
)
_CARD_FLEA = re.compile(
    rf"{_CARD_TERMS}|snkrdunk|スニダン|"
    r"(?<![A-Za-z0-9])(?:PSA(?:\s*(?:10|9|8))?|BGS(?:\s*(?:10|9))?|ARS\s*(?:10|9|8)|magi)(?![A-Za-z0-9])|"
    r"ARS鑑定|Yahoo!\s*フリマ|ペイペイフリマ|"
    rf"(?s:{_FLEA_PAT}.*{_GOODS_PAT}|{_GOODS_PAT}.*{_FLEA_PAT})",
    re.I,
)
_FLEA_PAYOUT = re.compile(_FLEA_PAT, re.I)
# 快递公司（寄东西的运费）。只认运输公司本身：「ヤマトフィナンシャル」是代收货款的支付公司，不算；单写「ヤマト」也不算
#（「宇宙戦艦ヤマト」这类商品名）。词表是 agent 定的
_POSTAGE = re.compile(r"日本郵便|郵便局|ゆうパック|ゆうパケット|ゆうゆうメルカリ便|佐川|ヤマト運輸|yamato\s*transport|クロネコ", re.I)

CAT_RULES: list[tuple[re.Pattern[str], str]] = [
    # 2026-11-15：补上小超市、其他便利店、自动售货机和店内点餐（ダイニー）——他说的「水和吃的」多在这些地方买，原来落到「其他」
    (re.compile(r"セブン|ローソン|ファミリーマート|ファミマ|ミニストップ|デイリーヤマザキ|newdays|ニューデイズ|まいばすけっと|成城石井|"
                r"自販機|自動販売機|ダイニー|dinii|松屋|すき家|吉野家|マクドナルド|スターバックス|カフェ|レストラン|食堂|外食|美团|饿了么|餐饮|饮品|"
                r"居酒屋|スシロー|サイゼリヤ|uber\s*eats|焼肉|焼き肉|ラーメン|寿司|定食|ケンタッキー|kfc|rocket\s*now|ロケットナウ|出前館|wolt|"
                r"じゃが芋|じゃがいも|野菜|果物|食品|ピザ|pizza|韓友家|とんこつ|博多風|鳥貴族|すかいらーく|ガスト|バーミヤン|しゃぶ葉|ハナマサ|"
                r"ding\s*tai\s*f[eu]ng|鼎泰豐|鼎泰丰|mocktail|bar\b|食堂|弁当", re.I), "餐饮"),
    # 短词加边界：原来「ana」会在 Panasonic 里误中，AC 适配器被分到「交通」（2026-11-15）
    (re.compile(r"suica|pasmo|icoca|(?<![a-z])jr(?![a-z])|地下鉄|メトロ|バス|タクシー|didi|滴滴|打车|铁路|航空|(?<![a-z])ana(?![a-z])|(?<![a-z])jal(?![a-z])|"
                r"新幹線|交通|高速|自動車交通|taiwan\s*high\s*speed|高鐵|高铁|jetstar|ジェットスター|peach|ピーチ|zipair|skymark|スカイマーク", re.I), "交通"),
    (_CARD_FLEA, "公司经营"),
    (re.compile(r"amazon|アマゾン|楽天|メルカリ|mercari|ユニクロ|無印|ニトリ|ダイソー|ドラッグ|マツモトキヨシ|マツキヨ|ココカラファイン|ウエルシア|"
                r"スギ薬局|サンドラッグ|ツルハ|スーパー|イオン|ライフ|業務スーパー|淘宝|京东|拼多多|日用|超市|百货|百貨店|伊勢丹|高島屋|丸井|"
                r"島忠|ホームセンター|カインズ|製陶|うつわ|食器|"
                # 煤炉上买的家电日用品：商户是付款渠道时只看商品，原来「掃除機」落到「其他」（2026-11-15）
                r"掃除機|洗濯機|炊飯器|電子レンジ|冷蔵庫|ドライヤー|加湿器|扇風機|電気ケトル", re.I), "日用"),
    (re.compile(r"家賃|水道|電気|でんき|ガス|東京電力|東京ガス|オクトパスエナジ|octopus\s*energy|nhk|管理費|房租|水电|物业", re.I), "住房"),
    # 电子硬件设备归入「数码」，不归入「通讯订阅」
    (re.compile(r"apple\s*watch|iphone|ipad|macbook|imac|mac\s*mini|airpods", re.I), "数码"),
    (re.compile(r"anthropic|openai|claude|chatgpt|cursor|google|apple|アップル|icloud|github|cloudflare|ntt|docomo|(?<![a-z])au(?![a-z])|softbank|rakuten\s*mobile|povo|ahamo|さくら|"
                r"(?<![a-z])aws(?![a-z])|netflix|spotify|youtube|xai|grok|"
                r"so-net|ｓｏ－ｎｅｔ|ソネット|订阅|话费|宽带|通信", re.I), "通讯订阅"),
    (re.compile(r"ヨドバシ|yodobashi|ビックカメラ|(?<![a-z])pc(?![a-z])|(?<![a-z])mac(?![a-z])|iphone|ipad|sony|nintendo|panasonic|アダプター|充電器|xprice|数码|电子", re.I), "数码"),
    (re.compile(r"病院|クリニック|薬局|歯科|医院|诊所|药房|体检|医疗", re.I), "医疗"),
    (re.compile(r"大学|書店|丸善|紀伊國屋|kindle|arxiv|ieee|acm|学费|教材|科研|书籍", re.I), "学业科研"),
    (re.compile(r"steam|playstation|映画|シネマ|カラオケ|旅行|ホテル|じゃらん|booking|agoda|trip\.com|トリップドットコム|ropeway|ロープウェイ|"
                r"娱乐|游戏|电影", re.I), "娱乐"),
    (re.compile(r"红包|礼金|礼物|转账给|人情", re.I), "人情"),
    # 寄快递的运费优先归为个人支出
    (_POSTAGE, "其他"),
    (re.compile(r"法人|税理士|法務局|仕入|送料|通关|物流|包装", re.I), "公司经营"),
]


_PAY_CHANNEL_MERCHANT = re.compile(r"^\s*(?:mercari|メルカリ|メルペイ)\s*(?:[（(]\s*(?:メルペイ|メルカード|メルカリ)\s*[)）])?\s*$", re.I)


_KANA_DASH = re.compile(r"(?<=[\u30a0-\u30ff])[\-\u2010-\u2015\u2212\uff0d\uff70](?=[\u30a0-\u30ff])")


def _norm_text(text: str) -> str:
    """全角字母数字转半角（ＪＲ東日本、Ｙａｈｏｏ！フリマ 原来认不出），片假名之间的各种横线统一成「ー」
    （ロ―ソン、とんこつラ－メン、カブシキガイシヤソ-ダ）。2026-11-15 核对其他邮箱旧账时发现。"""
    return _KANA_DASH.sub("ー", unicodedata.normalize("NFKC", text or ""))


def _norm_pay(text: str) -> str:
    """「メルカード」是煤炉的信用卡，不是卡牌：换成「メルペイ」，免得「カード」碰上卡牌规则（2026-11-15：
    用メルカード付的 So-net 网费、ヨドバシ 小票被判成公司经营）。「Apple Pay」「经 Mercari」只是怎么付的，
    不参与分类（Trip.com、RocketNow 外卖原来因为写着 Apple Pay 被分到「通讯订阅」）。"""
    t = _norm_text(text).replace("メルカード", "メルペイ")
    t = re.sub(r"apple\s*pay|google\s*pay", " ", t, flags=re.I)
    return re.sub(r"[经經]\s*(?:mercari|メルカリ|メルペイ)[^）)，,]*", " ", t, flags=re.I)


def is_card_flea_business(text: str, *, direction: str = "支出") -> bool:
    """卡牌、フリマ、煤炉卡牌谷子进货及二手平台卖货回款。"""
    s = _norm_pay(text)
    return bool(_CARD_FLEA.search(s) or (direction == "收入" and _FLEA_PAYOUT.search(s)))


def money_owner(*, source: str = "", blob: str = "", category: str = "", direction: str = "支出",
                explicit: str = "", default: str = "个人") -> str:
    """公司经营，或来自卡牌 / フリマ / 煤炉进货与回款 / eBay 的钱，归属默认公司。调用方写了个人或公司就照写。"""
    if explicit in ("个人", "公司"):
        return explicit
    # 吃饭喝水算个人，哪怕是用煤炉信用卡（メルカード）付的（2026-11-15 需求说明：「算个人花销」）。
    # 「メルカード」含「カード」、发件人又是 mercari，会被下面的卡牌/フリマ规则当成进货
    if direction == "支出" and category == "餐饮":
        return "个人"
    # eBay 店铺订阅、出品费是生意（11-14 的 eBay Basic Store ¥3,232 被记成个人通讯订阅，2026-11-15）
    if re.search(r"ebay", blob, re.I) and re.search(r"store|ストア|店铺|店舗|出品|selling|seller|final\s*value|手数料", blob, re.I):
        return "公司"
    if category == "公司经营" or is_card_flea_business(blob, direction=direction) or source in ("mercari", "ebay"):
        return "公司"
    return default


# 四本账（2026-11-15 设计说明见迁移 089）：个人收支、代购、合伙卡牌、自营生意。owner 由账本决定。
BOOKS = domains.TX_BOOKS
BOOK_PERSONAL, BOOK_DAIGOU, BOOK_PARTNER, BOOK_OWN = BOOKS
BOOK_OWNER = {BOOK_PERSONAL: "个人", BOOK_DAIGOU: "个人", BOOK_PARTNER: "公司", BOOK_OWN: "公司"}
PERSONAL_BOOKS = (BOOK_PERSONAL, BOOK_DAIGOU)
BUSINESS_BOOKS = (BOOK_PARTNER, BOOK_OWN)
# 账本是怎么定的：manual 有人明确定的，rule 规则分的，guess 拿不准先放着等用户确认，pending 还没细分
BOOK_BY_LABELS = {"manual": "明确定的", "rule": "按规则", "guess": "拿不准，等你确认", "pending": "还没细分"}

# 卡牌：用户 11-15「也就是煤炉平台上面的游戏王卡片 绝大部分都是我和他一起做的」，宝可梦卡同日答「也算合伙」。
# 只认卡：光写「ポケモン」的可能是周边（ぬいぐるみ），不算。
_CARD_BOOK = re.compile(
    rf"{_CARD_TERMS}|"
    r"(?<![A-Za-z0-9])(?:SAR|AR|SR|UR|SEC|CHR|CSR|SSR|HR|RR|RRR|PSA(?:\s*(?:10|9|8))?|BGS(?:\s*(?:10|9))?|ARS\s*(?:10|9|8)|GX|VMAX|VSTAR)(?![A-Za-z0-9])|"
    r"ARS鑑定|[0-9０-９]+\s*枚",
    re.I,
)
# 周边商品关键词
_GOODS_BOOK = re.compile(
    r"アクリル|アクスタ|缶バッジ|ぬいぐるみ|フィギュア|グッズ|タペストリー|キーホルダー|ラバスト|色紙|ブロマイド|"
    r"ポーチ|イヤホン|周边|周邊", re.I)
_DAIGOU = re.compile(r"代购|代購|代買い|代理購入")
_PARTNER_SHOP = re.compile(r"(?<![a-z])ebay(?![a-z])", re.I)


def title_kind(title: str) -> str:
    """看商品名是卡（card）还是周边等其他货（goods）；看不出或两边都像就返回空串。"""
    text = _norm_pay(title)
    card, goods = bool(_CARD_BOOK.search(text)), bool(_GOODS_BOOK.search(text))
    if card and not goods:
        return "card"
    if goods and not card:
        return "goods"
    return ""


def money_book(*, owner: str = "个人", direction: str = "支出", category: str = "", blob: str = "",
               source: str = "", membership: str | None = None) -> tuple[str, str]:
    """(账本, 怎么定的)。owner 是已经判好的个人 / 公司；membership 是煤炉成交在 shop_orders 里的归属。

    备注或商品里写着代购的进代购账；个人的其余都是个人收支。公司的：煤炉成交照 shop_orders（共同 → 合伙卡牌，
    自己的 → 自营生意）；其余看买卖的是卡还是周边；都看不出来先放合伙卡牌、标成 guess 等用户确认。
    卡和周边的词表、「看不出先放合伙」都是 agent 定的。"""
    text = _norm_pay(blob)
    if _DAIGOU.search(text):
        return BOOK_DAIGOU, "rule"
    # 寄快递的运费算个人（用户 11-15）。煤炉成交（商品名里可能有这些字）和在フリマ上买卡买谷子的不算（这两条排除是 agent 定的）
    if direction == "支出" and source != "mercari_system" and _POSTAGE.search(text) and not is_card_flea_business(text):
        return BOOK_PERSONAL, "rule"
    if owner != "公司":
        return BOOK_PERSONAL, "rule"
    if membership == "shared":
        return BOOK_PARTNER, "rule"
    if membership == "own":
        return BOOK_OWN, "rule"
    if _PARTNER_SHOP.search(text):
        return BOOK_PARTNER, "rule"
    kind = title_kind(text)
    if kind == "card":
        return BOOK_PARTNER, "rule"
    if kind == "goods":
        return BOOK_OWN, "rule"
    # 补货管理器从煤炉进的货（メルカリ仕入：…）是卡
    if source == "mercari_system" and "仕入" in text and not _GOODS_BOOK.search(text):
        return BOOK_PARTNER, "rule"
    return BOOK_PARTNER, "guess"


def book_fields(vals: dict[str, Any], data: dict[str, Any]) -> None:
    """新记一笔流水（网页、助手、管家、连接器）时填上账本：写了账本就照写、owner 跟着走；没写就按归属、商家和备注分。"""
    book = vals.get("book")
    if book in BOOKS:
        vals["book_by"] = "manual"
        vals["owner"] = BOOK_OWNER[book]
        return
    vals.pop("book", None)
    note = data.get("note") if isinstance(data.get("note"), str) else ""
    blob = f"{vals.get('merchant') or ''} {note}".strip()
    direction = vals.get("direction") or "支出"
    cat = vals.get("category") or ""
    if not cat:
        cat = guess_category(vals.get("merchant") or "", note, direction=direction)
        vals["category"] = cat
    raw_owner = data.get("owner") if isinstance(data.get("owner"), str) else ""
    explicit_owner = raw_owner.strip() if raw_owner.strip() in ("个人", "公司") else ""
    owner = money_owner(blob=blob, category=cat, direction=direction, explicit=explicit_owner)
    vals["book"], vals["book_by"] = money_book(
        owner=owner, direction=direction, category=cat, blob=blob)
    vals["owner"] = BOOK_OWNER[vals["book"]]


async def reconcile_books(conn: asyncpg.Connection, sealer: Sealer | None = None, *,
                          ids: list[int] | None = None, all_rows: bool = False) -> dict[str, int]:
    """把还没细分（pending）的流水分进四本账；煤炉成交跟着 shop_orders 的归属走。明确定过的（manual）不动。
    有 sealer 时连备注（买了什么）一起看，拿不准的（guess）也再判一次。ids 只看这几条；all_rows 重判所有非 manual 的。"""
    conds = ["t.book_by = 'pending'", "(t.source = 'mercari_system' AND t.direction = '收入')"]
    if sealer is not None:
        conds.append("t.book_by = 'guess'")
    if all_rows:
        conds.append("TRUE")
    where = f"t.book_by <> 'manual' AND ({' OR '.join(conds)})"
    args: list[Any] = []
    if ids is not None:
        where = "t.book_by <> 'manual' AND t.id = ANY($1::bigint[])"
        args.append(ids)
    rows = await conn.fetch(
        f"""SELECT t.id, t.owner, t.direction, t.category, t.merchant, t.note, t.source, t.book, t.book_by, s.membership
            FROM transactions t
            LEFT JOIN shop_orders s ON s.source = t.source AND s.ext_id = t.ext_id AND t.ext_id <> ''
            WHERE {where}""", *args)
    changed = 0
    for r in rows:
        note = ""
        if sealer is not None and r["note"]:
            try:
                note = sealer.open(r["note"])
            except Exception:  # noqa: BLE001 —— 打不开的备注当没有，只看商家
                note = ""
        book, by = money_book(owner=r["owner"], direction=r["direction"], category=r["category"],
                              blob=f"{r['merchant']} {note}", source=r["source"], membership=r["membership"])
        if (book, by) != (r["book"], r["book_by"]):
            # 不动 updated_at：自动分账不算有人改过（mail.py 撤单时靠 updated_at 判断流水有没有被人改过）
            await conn.execute("UPDATE transactions SET book = $2, book_by = $3 WHERE id = $1", r["id"], book, by)
            changed += 1
    return {"checked": len(rows), "changed": changed}


def guess_category(merchant: str, item: str = "", raw_cat: str = "", direction: str = "支出") -> str:
    if direction == "收入":
        return "收入"
    if direction == "转账":
        return "转账"
    if raw_cat in domains.TX_CATEGORIES:
        return raw_cat
    # 商户只是付款渠道（「Mercari（メルペイ）」这类メルペイ / メルカード 付款通知）时，先只看买了什么
    merchant = _norm_text(merchant)
    item = _norm_text(item)
    if item and _PAY_CHANNEL_MERCHANT.match(merchant or ""):
        for pat, cat in CAT_RULES:
            if pat.search(_norm_pay(item)):
                return cat
        # 按买了什么没认出来：不拿「Mercari」去碰「日用」（焼肉店、肯德基原来都成了日用），
        # 只留煤炉上买卡牌/谷子这一条（商户是煤炉、商品像卡牌谷子 → 公司经营）
        return "公司经营" if is_card_flea_business(f"{merchant} {item}") else "其他"
    blob = _norm_pay(f"{merchant} {item} {raw_cat}")
    for pat, cat in CAT_RULES:
        if pat.search(blob):
            return cat
    return "其他"


def _parse_date(raw: str) -> date | None:
    s = (raw or "").strip()
    if not s:
        return None
    m = re.search(r"(\d{4})[-/年.](\d{1,2})[-/月.](\d{1,2})", s)
    if m:
        try:
            return date(int(m[1]), int(m[2]), int(m[3]))
        except ValueError:
            return None
    return None


def _parse_time(raw: str) -> str:
    """日期后面带的交易时刻（时:分[:秒]），只用来算指纹；没有就空。"""
    m = re.search(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", raw or "")
    return f"{int(m[1]):02d}:{m[2]}:{m[3] or '00'}" if m else ""


def _parse_amount(raw: str) -> Decimal | None:
    s = re.sub(r"[¥￥$,，元円\s]", "", (raw or "").strip())
    if not s or s == "-":
        return None
    try:
        v = Decimal(s)
        return abs(v) if v.is_finite() else None
    except InvalidOperation:
        return None


def _strip_preamble(text: str) -> str:
    """支付宝和微信账单前面常有十几行说明文字，找到真正的表头行再交给 csv.DictReader。"""
    lines = text.splitlines()
    for i, line in enumerate(lines[:45]):
        if any(k in line for k in ("交易时间", "取引日", "利用日", "取引完了日", "購入日", "Order number", "on_date", "日期", "Date")):
            return "\n".join(lines[i:])
    return text


def parse_csv(text: str, default_owner: str = "个人", default_currency: str = "JPY", account_id: int | None = None) -> tuple[str, list[dict[str, Any]]]:
    cleaned = _strip_preamble(text.lstrip("\ufeff").strip())
    reader = csv.DictReader(io.StringIO(cleaned))
    headers = [h.strip() for h in (reader.fieldnames or []) if h]
    hset = set(headers)
    if {"取引日", "取引内容"} <= hset or "出金金額（円）" in hset:
        source = "paypay"
    elif "商品名" in hset and ("販売利益" in hset or "販売価格" in hset):
        source = "mercari"
    elif "Order number" in hset and ("Net amount" in hset or "Total amount" in hset):
        source = "ebay"
    elif "交易对方" in hset and "商品说明" in hset:
        source = "alipay"
    elif "交易对方" in hset and "金额(元)" in hset:
        source = "wechat"
    else:
        source = "csv"

    rows: list[dict[str, Any]] = []
    seen: dict[str, int] = {}  # 弱身份（指纹、eBay 订单号）在这个文件里出现过几次
    for raw_row in reader:
        r = {(k or "").strip(): (v or "").strip() for k, v in raw_row.items() if k}
        weak = ""
        if source == "paypay":
            raw_d = r.get("取引日") or r.get("利用日") or ""
            d = _parse_date(raw_d)
            out_amt = _parse_amount(r.get("出金金額（円）") or r.get("利用金額") or "")
            in_amt = _parse_amount(r.get("入金金額（円）") or "")
            content = r.get("取引内容") or ""
            if "失敗" in content or "取消" in content:
                continue
            if out_amt:
                direction, amount = ("转账" if "チャージ" in content or "送金" in content else "支出"), out_amt
            elif in_amt:
                direction, amount = ("转账" if "チャージ" in content else "收入"), in_amt
            else:
                continue
            merchant = r.get("取引先") or r.get("利用先") or content
            currency = "JPY"
            ext_id = r.get("取引番号") or ""
            note = content
            cat = guess_category(merchant, content, "", direction)
        elif source == "mercari":
            raw_d = r.get("取引完了日") or r.get("購入日") or r.get("日付") or ""
            d = _parse_date(raw_d)
            profit = _parse_amount(r.get("販売利益") or "")
            price = _parse_amount(r.get("販売価格") or r.get("金額") or "")
            if profit:
                direction, amount, cat = "收入", profit, "收入"
            elif price:
                direction, amount, cat = "支出", price, "公司经营"
            else:
                continue
            item = r.get("商品名") or ""
            merchant = f"メルカリ：{item[:60]}" if item else "メルカリ"
            currency = "JPY"
            ext_id = r.get("取引ID") or r.get("商品ID") or ""
            note = item
        elif source == "ebay":
            raw_d = r.get("Transaction creation date") or r.get("Order creation date") or r.get("Date") or ""  # 退款记在退款那天
            d = _parse_date(raw_d)
            amount = _parse_amount(r.get("Net amount") or r.get("Total amount") or "")
            if not d or amount is None or amount == 0:
                continue
            raw_net = (r.get("Net amount") or r.get("Total amount") or "").strip()
            direction = "支出" if raw_net.startswith("-") else "收入"
            cat = "公司经营" if direction == "支出" else "收入"
            item = r.get("Item title") or r.get("Description") or ""
            merchant = f"eBay：{item[:60]}" if item else "eBay"
            currency = domains.normalize_currency(r.get("Payout currency") or r.get("Transaction currency"), "USD")
            # Transaction ID 是「买家+商品+价格」那一笔买卖，同一件的退款可能还是这个号；订单号更粗。
            # 所以号后面都带上交易类型和日期：同一订单的销售、退款、运费各是一笔；同类型又重复的再按第几次出现区分
            ext_id = ""
            base_id = r.get("Transaction ID") or r.get("Order number") or ""
            if base_id:
                weak = f"{base_id}:{r.get('Type') or direction}:{d.isoformat()}"[:72]
            note = item
        elif source in ("alipay", "wechat"):
            status = r.get("交易状态") or r.get("当前状态") or ""
            if any(x in status for x in ("关闭", "失败", "已全额退款")):
                continue
            raw_d = r.get("交易时间") or ""
            d = _parse_date(raw_d)
            amount = _parse_amount(r.get("金额") or r.get("金额(元)") or "")
            if not d or amount is None or amount == 0:
                continue
            io_dir = r.get("收/支") or ""
            direction = io_dir if io_dir in ("收入", "支出") else "转账"
            merchant = r.get("交易对方") or ""
            item = r.get("商品说明") or r.get("商品") or ""
            raw_cat = r.get("交易分类") or r.get("交易类型") or ""
            currency = "CNY"
            ext_id = (r.get("交易订单号") or r.get("交易单号") or "").strip()
            note = item
            cat = guess_category(merchant, item, raw_cat, direction)
        else:
            raw_d = r.get("on_date") or r.get("date") or r.get("日期") or r.get("Date") or ""
            d = _parse_date(raw_d)
            amount = _parse_amount(r.get("amount") or r.get("金额") or r.get("Amount") or "")
            if not d or amount is None:
                continue
            raw_dir = r.get("direction") or r.get("收支") or "支出"
            direction = raw_dir if raw_dir in ("支出", "收入", "转账") else ("收入" if raw_dir in ("in", "income") else "支出")
            merchant = r.get("merchant") or r.get("商家") or r.get("对方") or r.get("description") or ""
            raw_cat = r.get("category") or r.get("分类") or ""
            currency = domains.normalize_currency(r.get("currency") or r.get("币种"), default_currency)
            ext_id = r.get("ext_id") or r.get("单号") or ""
            note = r.get("note") or r.get("备注") or ""
            cat = guess_category(merchant, note, raw_cat, direction)

        if not d or amount is None:
            continue
        explicit = str(r.get("owner") or r.get("归属") or "").strip()
        owner = money_owner(source=source, blob=f"{merchant} {note}", category=cat, direction=direction, explicit=explicit, default=default_owner)
        book_raw = str(r.get("book") or r.get("账本") or "").strip()
        if book_raw in BOOKS:
            book, book_by = book_raw, "manual"
            owner = BOOK_OWNER[book]
        else:
            book, book_by = money_book(owner=owner, direction=direction, category=cat, blob=f"{merchant} {note}", source=source)
        if not ext_id:
            if not weak:
                at = _parse_time(r.get("time") or r.get("时间") or raw_d)
                weak = hashlib.sha1(f"{d.isoformat()}|{at}|{direction}|{amount}|{currency}|{merchant[:40]}|{note[:40]}".encode()).hexdigest()[:16]
            # 同一个文件里一模一样的第二笔、第三笔：带上序号，都入账；同一个文件再导一次序号不变，不会重复
            n = seen.get(weak, 0)
            seen[weak] = n + 1
            ext_id = f"{weak}#{n}" if n else weak
        rows.append({
            "account_id": account_id,
            "on_date": d,
            "direction": direction,
            "amount": amount,
            "currency": currency,
            "category": cat,
            "merchant": merchant[:160],
            "owner": owner,
            "book": book,
            "book_by": book_by,
            "ext_id": ext_id[:80],
            "note": note[:500],
            "source": source,
        })
    return source, rows


async def is_cny_ledger(
    conn: asyncpg.Connection | None,
    *,
    account_id: int | None = None,
    source: str = "",
    book: str = "",
) -> bool:
    """判断一笔流水是否属于人民币账本（支付宝/微信账单，或挂在人民币账户下）。"""
    if str(source or "").strip().lower() in ("alipay", "wechat"):
        return True
    if "人民币" in str(book or ""):
        return True
    if account_id is not None and conn is not None and hasattr(conn, "fetchval"):
        try:
            acct_cur = await conn.fetchval("SELECT currency FROM accounts WHERE id = $1", int(account_id))
            if str(acct_cur or "").strip().upper() == "CNY":
                return True
        except Exception:  # noqa: BLE001
            pass
    return False


async def normalize_ledger_money(
    conn: asyncpg.Connection | None,
    amount: Decimal,
    currency: str,
    *,
    note: str = "",
    account_id: int | None = None,
    source: str = "",
    book: str = "",
    quote: fx.FxQuote | None = None,
) -> tuple[Decimal, str, str]:
    """记入正式账本（transactions）时的币种归口（2026-11-24 用户决定）：
    除人民币账本（支付宝/微信账单或人民币账户）保留 CNY 外，
    美元、里拉、人民币、欧元等外币一律按公开中间价折算成日元（JPY）入账，并在备注中留存原币金额。
    无可用汇率时保留原币种，绝不把外币数值 1:1 伪造成日元。"""
    cur = domains.normalize_currency(currency, "JPY")
    if cur == "JPY":
        return amount, "JPY", note
    if cur == "CNY" and await is_cny_ledger(conn, account_id=account_id, source=source, book=book):
        return amount, "CNY", note
    q = quote if quote is not None else await fx.quote_for_conn(conn, need=cur)
    jpy = fx.convert_to_jpy(amount, cur, q)
    if jpy is None:
        return amount, cur, note
    orig_amt = f"{amount.normalize():f}" if amount != 0 else "0"
    orig_tag = f"原 {orig_amt} {cur}"
    clean_note = str(note or "").strip()
    if orig_tag not in clean_note:
        clean_note = f"{clean_note} · {orig_tag}" if clean_note else orig_tag
    return jpy, "JPY", clean_note[:500]


async def import_csv(conn: asyncpg.Connection, sealer: Sealer, text: str, actor: str,
                     default_owner: str = "个人", default_currency: str = "JPY", account_id: int | None = None) -> dict[str, Any]:
    source, rows = parse_csv(text, default_owner=default_owner, default_currency=default_currency, account_id=account_id)
    if not rows:
        raise domains.Invalid("没认出有效流水行（检查表头：支持 PayPay、支付宝、微信支付，或含 日期/金额/商家 的 CSV）")
    imported = skipped = 0
    for r in rows:
        tx_amt, tx_cur, tx_note = await normalize_ledger_money(
            conn,
            r["amount"],
            r["currency"],
            note=r["note"],
            account_id=r["account_id"],
            source=r["source"],
            book=r["book"],
        )
        res = await conn.execute(
            """INSERT INTO transactions(account_id, on_date, direction, amount, currency, category, merchant, owner, ext_id, note, created_by, source, book, book_by)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
               ON CONFLICT (source, ext_id) WHERE ext_id <> '' DO NOTHING""",
            r["account_id"], r["on_date"], r["direction"], tx_amt, tx_cur, r["category"],
            r["merchant"], r["owner"], r["ext_id"], sealer.seal(tx_note) if tx_note else "", actor, r["source"],
            r["book"], r["book_by"],
        )
        if res == "INSERT 0 1":
            imported += 1
        else:
            skipped += 1
    return {"source": source, "total": len(rows), "imported": imported, "skipped": skipped, "dups": await mark_dups(conn)}


MAIL_SINCE_KEY = "finance.mail_since"   # 邮箱记账从哪天开始（YYYY-MM-DD）；没设就不限


async def mail_since(conn: asyncpg.Connection) -> date | None:
    """2026-11-07 需求说明：「这些老账就不要算了 从今天开始」——邮箱里这天之前的扣费不进流水（扣费记录留着，订阅提醒还要用）。"""
    v = await conn.fetchval("SELECT value FROM settings WHERE key=$1", MAIL_SINCE_KEY)
    try:
        return date.fromisoformat(v) if v else None
    except ValueError:
        return None


def tokyo_today() -> date:
    """箱庭按用户时区切日（clock.today）。调用方能传入 today 时用传入的；没有调用方时同步收尾用这个。
    名字留着是因为 mail.py 在调；新代码直接用 clock.today()。"""
    return clock.today()


def charge_big_since(today: date) -> date:
    """大额扣费提醒保留的最早交易日：东京时间的昨天（含）。再早的是历史补拉，不再挂提醒。"""
    return today - timedelta(days=1)


async def sync_charges(conn: asyncpg.Connection, sealer: Sealer, actor: str, *, since: date | None = None,
                       account: str | None = None, today: date | None = None) -> dict[str, Any]:
    """把邮箱收据抽出的扣费（charges 表）同步进 transactions，同一笔 charge 只进一次；邮箱记账开始那天之前的不进。
    若 settings 里未设置 finance.mail_since，则拒绝盲目全量灌入并告警；
    若某些已同步的历史扣费后来被标记 voided_by <> ''，则同步撤销或清理，避免静默漂移。
    收尾时把不该再挂着的 open charge-big:*（交易日早于昨天、公司归属、疑似重复）收成 dismissed，和入账、标重复同一笔事务。
    """
    effective_since = since if since is not None else await mail_since(conn)
    if effective_since is None:
        if actor != "mail":
            log.warning("settings['%s'] 未设置，拒绝盲目同步历史扣费至 transactions（防偏离老账边界）", MAIL_SINCE_KEY)
            return {"imported": 0, "skipped": 0, "voided": 0, "dups": 0, "warning": "finance.mail_since not configured"}
        log.warning("settings['%s'] 未设置，允许邮件提取流水入库，但建议配置记账起点", MAIL_SINCE_KEY)

    as_of = today or tokyo_today()
    async with conn.transaction():
        # 绑卡、确认额度时扣的 ¥1「利用承認 / 照会」不是消费：作废，已入账的由下面的作废清理删掉（留痕）
        await conn.execute(
            """UPDATE charges SET voided_by = '利用承认，不是消费'
               WHERE voided_by = '' AND amount IS NOT NULL AND amount <= 1
                 AND (coalesce(product, '') ~ '承認|照会|認証|承认|验证' OR coalesce(note, '') ~ '承認|照会|認証|承认|验证')""")
        # あと払い / 後払い 的月结账单是把当月消费合起来扣款，不是一笔新消费：算进去会和当月每一笔重复（2026-11-15）
        # 写法很多：「5月分利用請求清算」「メルペイ3月分請求支払い」「10月分账单还款」「1月分后付账单还款」「Paidy后付账单还款」
        # （2026-11-15 核对其他邮箱旧账：iCloud 邮箱里这类月结约 590 万日元，原来只认「あと払い」）
        await conn.execute(
            """UPDATE charges SET voided_by = '月结账单，不是新消费'
               WHERE voided_by = '' AND kind <> 'refund'
                 AND (merchant || ' ' || coalesce(product, '') || ' ' || coalesce(note, '')) ~* '(あと払い|後払い|后付|翌月払い|メルペイ|paidy|ペイディ|paypayカード)'
                 AND coalesce(product, '') ~* '([0-9]+\\s*月\\s*(分|利用)|账单|帐单|帳单|請求|清算|结清|結清|还款|返済|后付|あと払い|後払い)'""")
        # 煤炉卡一笔消费常来两封信：刷卡时「ご利用がありました」（授权金额）和事后「決済金額が確定しました」（确定金额），
        # 取引番号相同（2026-11-15：10-17 株式会社ソーダ 授权 ¥44,800、确定 ¥42,300 记了两笔）。
        # 同一邮箱同一取引番号的几笔普通消费只留最后一封信那笔，退款、取消不受影响
        await conn.execute(
            """UPDATE charges c SET voided_by = '同一笔的授权通知，以确定金额为准'
               FROM (SELECT c2.id, row_number() OVER (PARTITION BY c2.account, c2.order_ref ORDER BY m.received_at DESC, c2.id DESC) AS rn
                     FROM charges c2 JOIN mail_messages m ON m.id = c2.message_id
                     WHERE c2.order_ref <> '' AND c2.kind = 'one_time' AND c2.voided_by = '') x
               WHERE c.id = x.id AND x.rn > 1""")
        charges = await conn.fetch(
            """SELECT * FROM charges
               WHERE amount IS NOT NULL AND amount > 0 AND voided_by = ''
                 AND kind IN ('subscription', 'one_time', 'refund')
                 AND ($1::date IS NULL OR charged_on >= $1::date)
                 AND ($2::text IS NULL OR account = $2)
               ORDER BY id""",
            effective_since, account,
        )
        imported = skipped = 0
        for c in charges:
            cur = domains.normalize_currency(c["currency"], "JPY")
            direction = "收入" if c["kind"] == "refund" else "支出"
            cat = "通讯订阅" if c["kind"] == "subscription" else guess_category(c["merchant"], c["product"] or "", "", direction)
            # Apple 一次性付 ¥30,000 以上的是买设备，不是订阅（APPLE.COM/JP ¥159,800 原来落到「通讯订阅」，2026-11-15）
            if cat == "通讯订阅" and c["kind"] == "one_time" and float(c["amount"] or 0) >= 30000 and re.search(r"apple|アップル", _norm_text(f"{c['merchant']} {c['product'] or ''}"), re.I):
                cat = "数码"
            blob = " ".join(x for x in (c["merchant"], c["product"] or "", c["note"] or "") if x)
            owner = money_owner(source="mail", blob=blob, category=cat, default="个人")
            note = " · ".join(x for x in (c["product"], c["note"], f"来自邮箱 {c['account']}") if x)
            # 在 K-pop 周边店买的是给人代购（用户 11-15：Weverse、UNIVERSAL MUSIC、タワーレコード、mu-mo「代购」，
            # BABYMONSTER「都是代购」）：记成转账，不算他自己的消费，钱该由对方还。以后这些店也先按代购记（推广是 agent 定的）
            if direction == "支出" and _DAIGOU_SHOP.search(_norm_text(blob)):
                direction, cat, owner = "转账", "转账", "个人"
                note = f"给人代购，钱该由对方还 · {note}"
            # 四本账：上面认出是代购的，备注里写着「代购」，这里就进代购账
            book, book_by = money_book(owner=owner, direction=direction, category=cat, blob=f"{blob} {note}", source="mail")
            raw_amt = Decimal(str(c["amount"]))
            tx_amt, tx_cur, tx_note = await normalize_ledger_money(
                conn, raw_amt, cur, note=note, source="mail", book=book,
            )
            res = await conn.execute(
                """INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, ext_id, note, created_by, source, book, book_by)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, 'mail', $11, $12)
                   ON CONFLICT (source, ext_id) WHERE ext_id <> '' DO NOTHING""",
                c["charged_on"] or as_of, direction, tx_amt, tx_cur, cat, c["merchant"][:160], owner,
                f"charge:{c['id']}", sealer.seal(tx_note), actor, book, book_by,
            )
            if res == "INSERT 0 1":
                imported += 1
            else:
                skipped += 1

        # 若某些 charge 后续被作废（voided_by <> ''），同步清理对应的 mail transaction，并在 row_history 留痕避免静默漂移
        to_void = await conn.fetch(
            """SELECT * FROM transactions
               WHERE source = 'mail'
                 AND ext_id IN (
                     SELECT 'charge:' || id::text
                     FROM charges
                     WHERE voided_by IS NOT NULL AND voided_by <> ''
                 )"""
        )
        for r in to_void:
            await conn.execute(
                """INSERT INTO row_history(tbl, row_id, op, actor, before)
                   VALUES ('transactions', $1, 'delete', $2, $3)""",
                r["id"],
                actor or "mail:void",
                domains._snapshot(r),
            )
        if to_void:
            ids = [r["id"] for r in to_void]
            await conn.execute("DELETE FROM transactions WHERE id = ANY($1::bigint[])", ids)
        voided = len(to_void)
        dups = await mark_dups(conn)
        await link_refunds_to_returns(conn)
        await reconcile_books(conn, sealer)
        # 标完重复再收提醒：同一笔事务里能看见刚写上的 owner / dup_of，失败一起回滚
        dismissed = await dismiss_ineligible_charge_big(conn, as_of)
        if dismissed:
            log.info("收起 %s 条不该再挂着的大额扣费提醒", dismissed)

    return {"imported": imported, "skipped": skipped, "voided": voided, "dups": dups}


async def eligible_big_charges(conn: asyncpg.Connection, today: date) -> list[asyncpg.Record]:
    """近两日、已入个人账、不是疑似重复的大额扣费。历史补拉、公司经营、dup_of 非空的不挂 charge-big 提醒。"""
    floor = charge_big_since(today)
    mail_from = await mail_since(conn)
    return await conn.fetch(
        """SELECT c.id, c.merchant, c.product, c.amount, c.currency, c.charged_on
           FROM charges c
           JOIN transactions t ON t.source = 'mail' AND t.ext_id = 'charge:' || c.id::text
           WHERE coalesce(t.on_date, c.charged_on) >= $1::date
             AND ($2::date IS NULL OR coalesce(t.on_date, c.charged_on) >= $2::date)
             AND c.amount IS NOT NULL AND c.voided_by = ''
             AND c.kind IN ('one_time', 'subscription')
             AND t.owner <> '公司' AND t.dup_of IS NULL
             AND NOT EXISTS (
               SELECT 1 FROM charges f WHERE f.kind = 'refund' AND f.voided_by = ''
                 AND lower(f.merchant) = lower(c.merchant)
                 AND f.amount = c.amount AND f.charged_on >= c.charged_on)
             AND (
               (c.currency = 'JPY' AND c.amount >= 10000) OR
               (c.currency IN ('USD', 'EUR') AND c.amount >= 100) OR
               (c.currency = 'CNY' AND c.amount >= 500)
             )
           ORDER BY c.id DESC LIMIT 10""",
        floor, mail_from,
    )


async def dismiss_ineligible_charge_big(conn: asyncpg.Connection, today: date) -> int:
    """把仍 open 的 charge-big:* 里，交易日早于昨天、公司归属或疑似重复的收成 dismissed。
    不自己提交：跟 sync_charges 的入账和标重复放在同一笔事务里。"""
    floor = charge_big_since(today)
    rows = await conn.fetch(
        """UPDATE butler_items b
           SET status = 'dismissed', decided_at = now(), decided_by = 'mail',
               result = '历史补拉、公司经营或疑似重复，不再挂在待定里'
           WHERE b.mode = 'suggested' AND b.status = 'open' AND b.key LIKE 'charge-big:%'
             AND EXISTS (
               SELECT 1 FROM charges c
               LEFT JOIN transactions t ON t.source = 'mail' AND t.ext_id = 'charge:' || c.id::text
               WHERE b.key = 'charge-big:' || c.id::text
                 AND (
                   coalesce(t.on_date, c.charged_on) < $1::date
                   OR t.owner = '公司'
                   OR t.dup_of IS NOT NULL
                 )
             )
           RETURNING b.id""",
        floor,
    )
    return len(rows)


REFUND_DAYS = 120  # 退货后的退款最晚几天到


async def link_refunds_to_returns(conn: asyncpg.Connection) -> int:
    """已经标成退货、不计入的一笔支出，后来邮箱里来了同金额同币种的退款：退款也不另算收入（否则收入凭空多一笔）。
    一笔退货只配一笔退款，日期最近的先配。返回这次配上了几笔。"""
    pairs = await conn.fetch(
        """SELECT r.id AS refund_id, p.id AS paid_id
           FROM transactions r JOIN transactions p
             ON p.direction = '支出' AND p.void_reason <> '' AND p.amount = r.amount AND p.currency = r.currency
            AND r.on_date BETWEEN p.on_date AND p.on_date + $1::int
           WHERE r.direction = '收入' AND r.void_reason = '' AND r.dup_of IS NULL
             AND NOT EXISTS (SELECT 1 FROM transactions q WHERE q.void_reason LIKE '%（#' || p.id || '）%')
           ORDER BY r.on_date - p.on_date, r.id""", REFUND_DAYS)
    used_r: set[int] = set()
    used_p: set[int] = set()
    n = 0
    for pr in pairs:
        if pr["refund_id"] in used_r or pr["paid_id"] in used_p:
            continue
        used_r.add(pr["refund_id"])
        used_p.add(pr["paid_id"])
        await conn.execute("UPDATE transactions SET void_reason = $2 WHERE id = $1",   # 自动配的，不算有人改过
                           pr["refund_id"], f"退货的退款（#{pr['paid_id']}），不另算收入")
        n += 1
    return n


DUP_DAYS = 2  # 邮箱收据和账单上的日期最多差几天还算同一笔


def _merchants_compatible_for_dup(mail_merchant: str, keep_merchant: str, keep_source: str) -> bool:
    """判断两笔同额同日流水是否可能是同一笔：防止同天在两家不同店铺花同样金额被误标重复。"""
    mm = re.sub(r"[\s\-_/·・.,()（）]+", "", (mail_merchant or "").lower())
    km = re.sub(r"[\s\-_/·・.,()（）]+", "", (keep_merchant or "").lower())
    if not mm or not km:
        return True
    if mm in km or km in mm:
        return True
    if re.search(_PAY_NOTICE_RE, mail_merchant or "", re.I) or re.search(_PAY_NOTICE_RE, keep_merchant or "", re.I):
        return True
    # 跨文字体系（如英文收据 "Lawson"/"Amazon.co.jp" vs 日/中文账单 "ローソン"/"亚马逊"）默认放行
    if all(ord(ch) < 128 for ch in mm) != all(ord(ch) < 128 for ch in km):
        return True
    # 检查是否有 2 字以上公共片段（处理全角/分店后缀差异如「ローソン渋谷店」vs「ローソン」）
    shorter, longer = (mm, km) if len(mm) <= len(km) else (km, mm)
    if len(shorter) >= 2 and any(shorter[i : i + 2] in longer for i in range(len(shorter) - 1)):
        return True
    return keep_source in ("connector:apple-pay", "connector:wallet") and len(km) <= 3


async def mark_dups(conn: asyncpg.Connection) -> int:
    """邮箱收据（source='mail'）和账单 CSV 或手工记的一条方向、币种、金额都一样，日期差不超过 DUP_DAYS 天且商家相容，
    就把邮箱那条的 dup_of 指向那一条（疑似重复），不删不合并；被标的不计入汇总和预算。
    一条只配一条，日期最近的先配；连接器的日汇总不算；用户点过「不是重复」（not_dup）的不再标。返回这次新标了几条。"""
    pairs = await conn.fetch(
        """SELECT m.id AS mail_id, t.id AS keep_id,
                  coalesce(m.merchant, '') AS mail_merchant,
                  coalesce(t.merchant, '') AS keep_merchant,
                  coalesce(t.source, '') AS keep_source
           FROM transactions m JOIN transactions t
             ON t.direction = m.direction AND t.currency = m.currency AND t.amount = m.amount AND abs(t.on_date - m.on_date) <= $1
           WHERE m.source = 'mail' AND m.dup_of IS NULL AND NOT m.not_dup
             AND t.source <> 'mail' AND (t.source NOT LIKE 'connector:%' OR t.source IN ('connector:apple-pay', 'connector:wallet'))
             AND t.dup_of IS NULL
             AND NOT EXISTS (SELECT 1 FROM transactions x WHERE x.dup_of = t.id)
           ORDER BY abs(t.on_date - m.on_date), m.id, t.id""", DUP_DAYS)
    used_mail: set[int] = set()
    used_keep: set[int] = set()
    marks: list[tuple[int, int]] = []
    for p in pairs:
        if p["mail_id"] in used_mail or p["keep_id"] in used_keep:
            continue
        if not _merchants_compatible_for_dup(p["mail_merchant"], p["keep_merchant"], p["keep_source"]):
            continue
        used_mail.add(p["mail_id"])
        used_keep.add(p["keep_id"])
        marks.append((p["mail_id"], p["keep_id"]))
    # 同一笔在两个邮箱里各有一封：店家收据（如 163 邮箱的麦当劳）和付款渠道通知（煤炉邮箱的メルペイ/Mastercard），
    # 两条都是 source='mail'，上面只拿邮件比非邮件，查不出来（2026-11-15：11-13 麦当劳 ¥600 记了两次）。
    # 金额币种方向一样、日期差不超过 1 天、来自不同的两封信（同一邮箱里也会有：Mac Studio 的收据和「Apple Pay決済」通知）、
    # 其中一条写着付款渠道，就把付款通知那条标成重复。
    # 代收方（KOMOJU、Stripe、Square……）发来的回执也算付款通知：Weverse 的「お支払いが完了しました」发到下单的邮箱，
    # KOMOJU 的「Weverse Shop JAPAN へのお支払い」几秒后发到付款时填的另一个邮箱，同一笔钱记了两次（2026-11-15，25 笔 ¥1,178,300）。
    # 同一天同额的单子好几笔时，先配收信时间最近的
    pairs2 = await conn.fetch(
        """SELECT m.id AS mail_id, t.id AS keep_id
           FROM transactions m
           JOIN charges mc ON m.ext_id = 'charge:' || mc.id::text
           LEFT JOIN mail_messages mm ON mm.id = mc.message_id AND mm.account = mc.account
           JOIN transactions t ON t.source = 'mail' AND t.id <> m.id AND t.direction = m.direction AND t.currency = m.currency
                              AND t.amount = m.amount AND abs(t.on_date - m.on_date) <= 1
           JOIN charges tc ON t.ext_id = 'charge:' || tc.id::text
           LEFT JOIN mail_messages tm ON tm.id = tc.message_id AND tm.account = tc.account
           WHERE m.source = 'mail' AND m.dup_of IS NULL AND NOT m.not_dup AND t.dup_of IS NULL AND mc.message_id <> tc.message_id
             AND ((mc.merchant || ' ' || coalesce(mc.product, '') || ' ' || coalesce(mc.note, '')) ~* $1
                  OR coalesce(mm.sender_domain, '') ~* $2)
             AND NOT ((tc.merchant || ' ' || coalesce(tc.product, '')) ~* $1 OR coalesce(tm.sender_domain, '') ~* $2)
             AND NOT EXISTS (SELECT 1 FROM transactions x WHERE x.dup_of = t.id)
           ORDER BY abs(t.on_date - m.on_date),
                    abs(extract(epoch FROM coalesce(mm.received_at, now()) - coalesce(tm.received_at, now()))), m.id, t.id""",
        _PAY_NOTICE_RE, _PAY_PROCESSOR_DOMAIN_RE)
    for p in pairs2:
        if p["mail_id"] in used_mail or p["keep_id"] in used_keep or p["keep_id"] in used_mail:
            continue
        used_mail.add(p["mail_id"])
        used_keep.add(p["keep_id"])
        marks.append((p["mail_id"], p["keep_id"]))
    if marks:
        await conn.executemany("UPDATE transactions SET dup_of = $2, updated_at = now() WHERE id = $1", marks)
    return len(marks)


_DAIGOU_SHOP = re.compile(r"weverse|babymonster|universal\s*music|タワーレコード|tower\s*records|mu-?mo\s*(?:shop|ショップ)|ムーモ", re.I)
_PAY_NOTICE_RE = r"メルペイ|メルカード|mastercard|マスターカード|apple ?pay|paypay|クレジットカード|デビット|debit|決済（|决済（"
# 替商家收钱的代收方，回执的发件域名（店家自己通常另发一封确认信）
_PAY_PROCESSOR_DOMAIN_RE = r"(^|\.)(komoju\.com|stripe\.com|squareup\.com|paypal\.com|paidy\.com)$"
