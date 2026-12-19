"""钱（Finance）：CSV 账单导入（PayPay、支付宝、微信支付、通用 CSV）与邮箱扣费同步。
自动识别表头、去重（按外部单号，没有就按日期、时刻、商家、金额的指纹加上在文件里第几次出现）、按商家名初步归类。
邮箱收据和账单、手工记的像是同一笔钱时，把邮箱那条标成疑似重复（dup_of），不删不合并，不计入汇总。
"""

from __future__ import annotations

import calendar as pycal
import csv
import hashlib
import io
import logging
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

import asyncpg

from . import clock, domains, fx, mail_projection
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
_POSTAGE = re.compile(
    r"日本郵便|郵便局|ゆうパック|ゆうパケット|ゆうゆうメルカリ便|クリックポスト|click\s*post|レターパック|スマートレター|"
    r"佐川|ヤマト運輸|yamato\s*transport|クロネコ",
    re.I,
)

CAT_RULES: list[tuple[re.Pattern[str], str]] = [
    # 2026-11-15：补上小超市、其他便利店、自动售货机和店内点餐（ダイニー）——他说的「水和吃的」多在这些地方买，原来落到「其他」
    (re.compile(r"セブン|ローソン|ファミリーマート|ファミマ|ミニストップ|デイリーヤマザキ|newdays|ニューデイズ|まいばすけっと|成城石井|"
                r"自販機|自動販売機|ダイニー|dinii|松屋|すき家|吉野家|マクドナルド|mcdonald|スターバックス|starbucks|ドトール|doutor|"
                r"カフェ・?ド・?クリエ|カフェ|レストラン|食堂|外食|美团|饿了么|餐饮|饮品|自助餐|"
                r"居酒屋|とりいちず|スシロー|サイゼリヤ|uber\s*eats|焼肉|焼き肉|ラーメン|寿司|定食|ケンタッキー|kfc|burger\s*king|"
                r"rocket\s*now|ロケットナウ|出前館|wolt|"
                r"じゃが芋|じゃがいも|野菜|果物|食品|ピザ|pizza|韓友家|とんこつ|博多風|鳥貴族|すかいらーく|ガスト|バーミヤン|しゃぶ葉|ハナマサ|"
                r"ding\s*tai\s*f[eu]ng|鼎泰豐|鼎泰丰|mocktail|bar\b|弁当", re.I), "餐饮"),
    # 短词加边界：原来「ana」会在 Panasonic 里误中，AC 适配器被分到「交通」（2026-11-15）
    (re.compile(r"suica|pasmo|icoca|(?<![a-z])jr(?![a-z])|地下鉄|メトロ|バス|タクシー|didi|滴滴|打车|铁路|航空|(?<![a-z])ana(?![a-z])|(?<![a-z])jal(?![a-z])|"
                r"新幹線|交通|高速|自動車交通|taiwan\s*high\s*speed|高鐵|高铁|jetstar|ジェットスター|peach|ピーチ|zipair|skymark|スカイマーク", re.I), "交通"),
    (_CARD_FLEA, "公司经营"),
    (re.compile(r"amazon|アマゾン|楽天|メルカリ|mercari|ユニクロ|無印|ニトリ|ダイソー|ドラッグ|マツモトキヨシ|マツキヨ|ココカラファイン|ウエルシア|welcia|"
                r"スギ薬局|サンドラッグ|ツルハ|スーパー|イオン|ライフ|業務スーパー|淘宝|京东|拼多多|日用|超市|百货|百貨店|伊勢丹|高島屋|丸井|"
                r"島忠|ホームセンター|カインズ|製陶|うつわ|食器|"
                # 煤炉上买的家电日用品：商户是付款渠道时只看商品，原来「掃除機」落到「其他」（2026-11-15）
                r"掃除機|洗濯機|炊飯器|電子レンジ|冷蔵庫|ドライヤー|加湿器|扇風機|電気ケトル", re.I), "日用"),
    (re.compile(r"家賃|水道|電気|でんき|ガス|東京電力|東京ガス|オクトパスエナジ|octopus\s*energy|nhk|管理費|房租|水电|物业", re.I), "住房"),
    # Apple Watch、iPhone 这类设备是数码，不是订阅（11-07 Apple Watch Ultra 4 ¥145,800 落到「通讯订阅」，2026-11-15）
    (re.compile(r"apple\s*watch|iphone|ipad|macbook|imac|mac\s*mini|airpods|paidy\s*分期", re.I), "数码"),
    (re.compile(r"anthropic|openai|claude|chatgpt|cursor|google|apple|アップル|icloud|github|cloudflare|ntt|docomo|(?<![a-z])au(?![a-z])|softbank|rakuten\s*mobile|povo|ahamo|さくら|"
                r"(?<![a-z])aws(?![a-z])|(?<![a-z])oci(?![a-z])|netflix|spotify|youtube|xai|grok|"
                r"so-net|ｓｏ－ｎｅｔ|ソネット|中国联通|中国移动|中国电信|企业微信|seagm|sea\s*gamer\s*mall|手机充值|话费|订阅|宽带|通信", re.I), "通讯订阅"),
    (re.compile(r"ヨドバシ|yodobashi|ビックカメラ|(?<![a-z])pc(?![a-z])|(?<![a-z])mac(?![a-z])|iphone|ipad|sony|nintendo|panasonic|アダプター|充電器|xprice|数码|电子", re.I), "数码"),
    (re.compile(r"病院|クリニック|薬局|歯科|医院|诊所|药房|体检|医疗", re.I), "医疗"),
    (re.compile(r"大学|書店|丸善|紀伊國屋|kindle|arxiv|ieee|acm|学费|教材|科研|书籍", re.I), "学业科研"),
    (re.compile(r"steam|playstation|映画|シネマ|カラオケ|旅行|ホテル|じゃらん|booking|agoda|trip\.com|トリップドットコム|ropeway|ロープウェイ|"
                r"ufotable|ユーフォーテーブル|booth(?:\.pm|\b)|拍照|プリクラ|娱乐|游戏|电影", re.I), "娱乐"),
    (re.compile(r"红包|礼金|礼物|转账给|人情", re.I), "人情"),
    # 寄快递的运费算个人（用户 11-15 逐类定账本时把日本郵便、佐川、ヤマト 18 笔都定成「个人收支」，同日「做成规则」）。
    # 放在「公司经营」前面：备注里写着「送料」也先按运费认。分类记「其他」是 agent 定的（分类里没有快递这一项）
    (_POSTAGE, "其他"),
    # 株式会社ソーダ 是进货的店（用户 11-15「进货（公司）」）；
    # ポケモンセンター 用户 11-15 说那笔「是进货」，以后在那里买的也先按进货记（这一步推广是 agent 定的）
    (re.compile(r"緑華|法人|税理士|法務局|仕入|送料|ebay|通关|物流|包装|"
                r"(?:株式会社|カブシキ[カガ]イシ[ャヤ])\s*ソーダ|ポケモンセンター|pokemon\s*center", re.I), "公司经营"),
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
    # 吃饭喝水算个人，哪怕是用煤炉信用卡（メルカード）付的（2026-11-15 需求：「算个人花销」）。
    # 「メルカード」含「カード」、发件人又是 mercari，会被下面的卡牌/フリマ规则当成进货
    if direction == "支出" and category == "餐饮":
        return "个人"
    # eBay 店铺订阅、出品费是生意（11-14 的 eBay Basic Store ¥3,232 被记成个人通讯订阅，2026-11-15）
    if re.search(r"ebay", blob, re.I) and re.search(r"store|ストア|店铺|店舗|出品|selling|seller|final\s*value|手数料", blob, re.I):
        return "公司"
    if category == "公司经营" or is_card_flea_business(blob, direction=direction) or source in ("mercari", "ebay"):
        return "公司"
    return default


# 四本账（2026-11-15 设计约定见迁移 089）：个人收支、代购、合伙卡牌、自营生意。owner 由账本决定。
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
# 自营：「自己在国内进货 卖一些二次元周边 还有一些其他东西」
_GOODS_BOOK = re.compile(
    r"艦これ|アクリル|アクスタ|缶バッジ|ぬいぐるみ|フィギュア|グッズ|タペストリー|キーホルダー|ラバスト|色紙|ブロマイド|"
    r"ポーチ|イヤホン|谷子|周边|周邊|中[国國]限定", re.I)
_DAIGOU = re.compile(r"代购|代購|代買い|代理購入")
# 生意里固定算合伙的店（用户 11-15 逐类定账本：付给株式会社ソーダ 的「合伙卡牌」，「ebay合伙」；同日「做成规则」）
_PARTNER_SHOP = re.compile(r"(?:株式会社|カブシキ[カガ]イシ[ャヤ])\s*ソーダ|(?<![a-z])ebay(?![a-z])", re.I)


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
    """新记一笔流水（网页、虹夏、管家、连接器）时填上账本：写了账本就照写、owner 跟着走；没写就按归属、商家和备注分。"""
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
            cleaned_net = re.sub(r"[¥￥$,，元円\s]", "", raw_net)
            direction = "支出" if cleaned_net.startswith("-") else "收入"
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
            raw_dir = str(r.get("direction") or r.get("收支") or r.get("收/支") or "").strip()
            raw_dir_l = raw_dir.lower()
            if not raw_dir:
                direction = "支出"
            elif raw_dir in ("支出",) or raw_dir_l in ("out", "expense", "debit", "spend"):
                direction = "支出"
            elif raw_dir in ("收入",) or raw_dir_l in ("in", "income", "credit"):
                direction = "收入"
            else:
                direction = "转账"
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
            owner = BOOK_OWNER[book]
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
    """2026-11-07 需求：「这些老账就不要算了 从今天开始」——邮箱里这天之前的扣费不进流水（扣费记录留着，订阅提醒还要用）。"""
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


def normalize_anchor_day(raw: Any) -> int | None:
    if raw is None or raw == "" or isinstance(raw, bool):
        return None
    try:
        day = int(raw)
    except (TypeError, ValueError):
        return None
    return day if 1 <= day <= 31 else None


def subscription_anchor_day(sub: Any) -> int | None:
    """读取订阅的原始扣款锚点日；未持久化时回退 next_renewal 或 last_settled_on 的日期。"""
    raw = sub.get("anchor_day") if hasattr(sub, "get") else (sub["anchor_day"] if "anchor_day" in sub else None)
    anchored = normalize_anchor_day(raw)
    if anchored is not None:
        return anchored
    nxt = sub.get("next_renewal") if hasattr(sub, "get") else (sub["next_renewal"] if "next_renewal" in sub else None)
    if isinstance(nxt, date):
        return nxt.day
    settled = sub.get("last_settled_on") if hasattr(sub, "get") else (sub["last_settled_on"] if "last_settled_on" in sub else None)
    if isinstance(settled, date):
        return settled.day
    return None


def infer_charge_anchor_day(dates: list[date], period: str) -> int | None:
    """从按时间升序的历史真实扣款日推断锚点日（如 1/31 → 2/28 时恢复 31，而非退化为 28）。"""
    p = (period or "").strip().lower()
    if not dates or p not in ("month", "quarter", "year"):
        return None
    last_d = dates[-1]
    last_eom = pycal.monthrange(last_d.year, last_d.month)[1]
    if last_d.day == last_eom and last_d.day < 31:
        max_hist = max(d.day for d in dates)
        if max_hist > last_d.day:
            return max_hist
    return last_d.day


def advance_period_date(d: date, period: str, *, steps: int = 1, anchor_day: int | None = None) -> date:
    """按计费周期推进 steps 期（默认 1 期）；月底钳制到目标月最后一天，
    同时通过 steps 或 anchor_day 保留原始扣款日（如 1/31 → 2/28 → 3/31 → 4/30），避免过 2 月后永久漂移。"""
    if steps <= 0:
        return d
    p = (period or "month").strip().lower()
    if p == "week":
        return d + timedelta(days=7 * steps)
    day = d.day if anchor_day is None else max(1, min(31, int(anchor_day)))
    if p == "quarter":
        total_m = (d.year * 12 + (d.month - 1)) + 3 * steps
        ny, nm = divmod(total_m, 12)
        return date(ny, nm + 1, min(day, pycal.monthrange(ny, nm + 1)[1]))
    if p == "year":
        ny = d.year + steps
        return date(ny, d.month, min(day, pycal.monthrange(ny, d.month)[1]))
    total_m = (d.year * 12 + (d.month - 1)) + steps
    ny, nm = divmod(total_m, 12)
    return date(ny, nm + 1, min(day, pycal.monthrange(ny, nm + 1)[1]))


_CUR_HINT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"₺|\bTRY\b|里拉", re.I), "TRY"),
    (re.compile(r"\bUSD\b|US\$|美元", re.I), "USD"),
    (re.compile(r"\bCNY\b|\bRMB\b|人民币", re.I), "CNY"),
    (re.compile(r"€|\bEUR\b|欧元", re.I), "EUR"),
    (re.compile(r"\bHKD\b|HK\$|港币", re.I), "HKD"),
)


def infer_missing_currency(raw_cur: Any, blob: str = "") -> str:
    """当邮件抽取未填三位币种码时，先看文本里的货币符号/名称，防止把 ₺9.90 误当成 9.9 JPY。"""
    code = str(raw_cur or "").strip().upper()
    if re.match(r"^[A-Z]{3}$", code):
        return domains.normalize_currency(code, "JPY")
    for pat, detected in _CUR_HINT_PATTERNS:
        if pat.search(blob or ""):
            return detected
    return "JPY"


_CHANNEL_WRAPPED_STORE_RE = re.compile(
    r"^(?:メルカード|メルペイ|メルカリ)\s*(?:利用|決済|决済)\s*[（(]\s*([^)）]+?)\s*[)）]$",
    re.I,
)
_STORE_PAY_SUFFIX_RE = re.compile(
    r"\s*(?:店舗[決决]済|モバイルオーダー)?\s*[（(]\s*(?:メルペイ|メルカード|Mastercard|Apple\s*Pay|クレジット)[^)）]*[)）]\s*",
    re.I,
)
_DISCOUNT_AMT_RE = re.compile(
    r"(?:"
    r"(?:値引き|值引き|値引|值引|立减|立減|优惠|優惠|折扣|割引|クーポン(?:割引|値引き)?)\s*(?:額|金额|金額)?\s*[:：]?\s*[¥￥\-−]?\s*(\d[\d,]*(?:\.\d+)?)"
    r"|"
    r"[¥￥]?\s*(\d[\d,]*(?:\.\d+)?)\s*(?:円|日元|元)?\s*(?:の)?(?:値引き|值引き|値引|值引|立减|立減|优惠|優惠|折扣|割引|オフ|(?<![a-z])off(?![a-z]))"
    r")",
    re.I,
)
_CARD_PAID_AMT_RE = re.compile(
    r"(?:クレジット|信用卡|实付|実付|实际扣款|實際扣款|实扣|実扣|卡支付)(?:部分|支付|利用|扣款?|实付|実付)?(?:为|為|是)?\s*[:：]?\s*[¥￥]?\s*(\d[\d,]*(?:\.\d+)?)",
    re.I,
)
_ORIG_PRICE_AMT_RE = re.compile(
    r"(?:原价|原價|定価|小計|合计|合計|订单金额|注文金額)\s*[:：]?\s*[¥￥]?\s*(\d[\d,]*(?:\.\d+)?)",
    re.I,
)


def _extract_discount_evidence(product: str, note: str) -> tuple[set[Decimal], set[Decimal], set[Decimal]]:
    """从商品名与备注中提取 (立减/値引き金额集合, 信用卡/实付金额集合, 原价/合计金额集合)。"""
    blob = _norm_text(f"{product or ''} {note or ''}")
    discounts: set[Decimal] = set()
    paids: set[Decimal] = set()
    origs: set[Decimal] = set()
    for m in _DISCOUNT_AMT_RE.finditer(blob):
        raw = (m.group(1) or m.group(2) or "").replace(",", "")
        try:
            v = Decimal(raw)
            if v > 0 and v.is_finite():
                discounts.add(v)
        except InvalidOperation:
            pass
    for m in _CARD_PAID_AMT_RE.finditer(blob):
        raw = (m.group(1) or "").replace(",", "")
        try:
            v = Decimal(raw)
            if v > 0 and v.is_finite():
                paids.add(v)
        except InvalidOperation:
            pass
    for m in _ORIG_PRICE_AMT_RE.finditer(blob):
        raw = (m.group(1) or "").replace(",", "")
        try:
            v = Decimal(raw)
            if v > 0 and v.is_finite():
                origs.add(v)
        except InvalidOperation:
            pass
    return discounts, paids, origs


def resolve_charge_merchant_and_note(merchant: str, product: str, note: str, account: str = "") -> tuple[str, str]:
    """把付款渠道名（如 Mercari（メルペイ））还原为真实消费商家，渠道退回备注。"""
    m = (merchant or "").strip()
    p = (product or "").strip()
    n = (note or "").strip()
    channel_tag = ""
    if p and _PAY_CHANNEL_MERCHANT.match(m):
        channel_tag = "经メルペイ/メルカード支付"
        m_wrap = _CHANNEL_WRAPPED_STORE_RE.match(p)
        if m_wrap:
            m = m_wrap.group(1).strip()
            p = ""
        elif re.search(r"\bm\d{10,}\b", f"{p} {n}"):
            m = f"メルカリ：{p[:60]}"
            p = ""
        else:
            cleaned = _STORE_PAY_SUFFIX_RE.sub(" ", p).strip()
            if "上下水道料金" in cleaned:
                m = "東京都水道局"
            elif cleaned:
                m = cleaned.split("  ")[0].strip()
                if m == cleaned:
                    p = ""
    parts = [x for x in (p if p and p != m else "", n, channel_tag, f"来自邮箱 {account}" if account else "") if x]
    return (m or merchant or "消费")[:160], " · ".join(parts)


def effective_charge_amount(raw_amount: Decimal, product: str, note: str) -> Decimal:
    """区分 1:1 积分抵扣（照算支出）与商家/卡组织的直接立减値引き（按减免后实付计入）。"""
    discounts, paids, _ = _extract_discount_evidence(product, note)
    if not discounts or not paids:
        return raw_amount
    for paid in sorted(paids):
        if paid < raw_amount and (raw_amount - paid) in discounts:
            return paid
    return raw_amount


async def settle_due_subscriptions(
    conn: asyncpg.Connection,
    sealer: Sealer,
    today: date,
    *,
    actor: str = "subscription-auto",
) -> dict[str, int]:
    """1A 固定消费到期自动落账与排期推进（单事务幂等）：
    - 无单笔邮件收据的固定支出/分期（房租、Paidy 分期等，mail_billed=false）：到扣款日自动写入当月支出（ext_id=sub:<id>:<due> 防重），
      推进下次扣款日；计期分期期数 +1，扣满总期数自动标为停用（active=false）。
    - 由邮件收据驱动的订阅/浮动账单（mail_billed=true 或 kind='variable'）：由真实收据入账并推进；若超过宽限期仍未收到扣款信（如礼品卡余额抵扣），仅推进排期不重复造流水。
    """
    effective_since = await mail_since(conn)
    settled_tx = advanced = finished = 0
    async with conn.transaction():
        rows = await conn.fetch(
            """SELECT * FROM manual_subscriptions
               WHERE active AND next_renewal IS NOT NULL AND next_renewal <= $1
               ORDER BY id
               FOR UPDATE SKIP LOCKED""",
            today,
        )
        for sub in rows:
            nxt: date | None = sub["next_renewal"]
            anchor_day = subscription_anchor_day(sub)
            active = bool(sub["active"])
            kind = str(sub.get("kind") or "fixed")
            period = str(sub.get("period") or "month")
            mail_billed = bool(sub.get("mail_billed")) or kind == "variable"
            cur_inst = sub.get("installment_current")
            tot_inst = sub.get("installment_total")
            last_settled = sub.get("last_settled_on")
            book = str(sub.get("book") or ("合伙卡牌" if sub["owner"] == "公司" else "个人收支"))
            if book not in BOOKS:
                book = "合伙卡牌" if sub["owner"] == "公司" else "个人收支"
            owner = BOOK_OWNER[book]
            cat = str(sub.get("category") or "")
            if cat not in domains.TX_CATEGORIES:
                cat = guess_category(sub["service"], sub.get("plan") or "", "", "支出")
                if cat == "其他":
                    cat = "通讯订阅"
            changed_sub = False
            guard = 0
            while active and nxt is not None and nxt <= today and guard < 24:
                guard += 1
                if mail_billed:
                    if nxt > today - timedelta(days=5):
                        break
                    nxt = advance_period_date(nxt, period, anchor_day=anchor_day)
                    changed_sub = True
                    advanced += 1
                    continue

                due_d = nxt
                raw_amt = Decimal(str(sub["amount"]))
                cur_code = domains.normalize_currency(sub["currency"], "JPY")
                if kind == "installment" and tot_inst:
                    step_n = int(cur_inst or 1)
                    raw_note = f"固定分期自动入账 · 第 {step_n}/{int(tot_inst)} 期"
                else:
                    raw_note = f"固定消费自动入账{(' · ' + sub['plan']) if sub.get('plan') else ''}"
                tx_amt, tx_cur, tx_note = await normalize_ledger_money(
                    conn, raw_amt, cur_code, note=raw_note, source="subscription", book=book,
                )
                if effective_since is None or due_d >= effective_since:
                    already = await conn.fetchval(
                        """SELECT 1 FROM transactions
                           WHERE book = $1 AND direction = '支出' AND void_reason = '' AND dup_of IS NULL
                             AND currency = $2 AND amount = $3
                             AND abs(on_date - $4::date) <= 4
                             AND (lower(merchant) = lower($5) OR ext_id = $6)
                           LIMIT 1""",
                        book, tx_cur, tx_amt, due_d, sub["service"], f"sub:{sub['id']}:{due_d.isoformat()}",
                    )
                    if not already:
                        res = await conn.execute(
                            """INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, ext_id, note, created_by, source, book, book_by)
                               VALUES ($1, '支出', $2, $3, $4, $5, $6, $7, $8, $9, 'subscription', $10, 'rule')
                               ON CONFLICT (source, ext_id) WHERE ext_id <> '' DO NOTHING""",
                            due_d, tx_amt, tx_cur, cat, sub["service"][:160], owner,
                            f"sub:{sub['id']}:{due_d.isoformat()}", sealer.seal(tx_note), actor, book,
                        )
                        if res == "INSERT 0 1":
                            settled_tx += 1

                last_settled = due_d
                changed_sub = True
                if kind == "installment" and tot_inst:
                    step_n = int(cur_inst or 1)
                    if step_n >= int(tot_inst):
                        active = False
                        nxt = None
                        finished += 1
                    else:
                        cur_inst = step_n + 1
                        nxt = advance_period_date(due_d, period, anchor_day=anchor_day)
                        advanced += 1
                else:
                    nxt = advance_period_date(due_d, period, anchor_day=anchor_day)
                    advanced += 1

            if changed_sub:
                new_plan = str(sub.get("plan") or "")
                if kind == "installment" and tot_inst and cur_inst:
                    new_plan = re.sub(r"第\s*\d+\s*期", f"第 {int(cur_inst)} 期", new_plan) if "期" in new_plan else f"{int(tot_inst)} 期分期 · 本期第 {int(cur_inst)} 期"
                await conn.execute(
                    """UPDATE manual_subscriptions
                       SET next_renewal = $2, installment_current = $3, active = $4,
                           last_settled_on = $5, plan = $6,
                           anchor_day = CASE WHEN $2::date IS NULL THEN NULL ELSE COALESCE(anchor_day, $7) END,
                           updated_at = now()
                       WHERE id = $1""",
                    sub["id"], nxt, cur_inst, active, last_settled, new_plan[:160], anchor_day,
                )
    return {"settled_tx": settled_tx, "advanced": advanced, "finished": finished}


async def _reconcile_charge_with_subscription(conn: asyncpg.Connection, c: Any, merchant: str, owner: str) -> None:
    """当收到真实订阅扣款/浮动账单收据时，自动关联对应固定消费、更新当期金额并推进下期扣款日。"""
    charged_on: date | None = c["charged_on"]
    if charged_on is None or c["kind"] not in ("subscription", "one_time"):
        return
    sub_id = c["subscription_id"] if "subscription_id" in c else None
    sub = None
    if sub_id:
        sub = await conn.fetchrow("SELECT * FROM manual_subscriptions WHERE id = $1 FOR UPDATE", int(sub_id))
    if sub is None:
        m_low = (merchant or c["merchant"] or "").strip().lower()
        p_low = (c["product"] or "").strip().lower()
        if not m_low:
            return
        candidates = await conn.fetch(
            "SELECT * FROM manual_subscriptions WHERE active AND owner = $1 ORDER BY id FOR UPDATE",
            owner,
        )
        for cand in candidates:
            svc = (cand["service"] or "").strip().lower()
            if not svc:
                continue
            if svc == m_low or (len(svc) >= 4 and (svc in m_low or m_low in svc or svc in p_low)):
                if cand["currency"].upper() == (c["currency"] or "JPY").upper() or cand["kind"] == "variable":
                    sub = cand
                    break
    if sub is None:
        return
    if c["message_id"]:
        await conn.execute(
            """INSERT INTO subscription_mail_links(message_id, subscription_id, link_kind, scheduled_on, amount, currency)
               VALUES ($1, $2, 'charge', $3, $4, $5)
               ON CONFLICT (message_id, subscription_id) DO NOTHING""",
            c["message_id"], sub["id"], charged_on, c["amount"], domains.normalize_currency(c["currency"], sub["currency"]),
        )
    if not sub["active"]:
        return
    last_s = sub["last_settled_on"]
    if last_s and charged_on <= last_s:
        return
    cur_nxt: date | None = sub["next_renewal"]
    if cur_nxt and charged_on < cur_nxt - timedelta(days=20):
        return
    anchor_day = subscription_anchor_day(sub) or charged_on.day
    new_nxt = (
        c["next_renewal"]
        if (c["next_renewal"] and c["next_renewal"] > charged_on)
        else advance_period_date(charged_on, sub["period"], anchor_day=anchor_day)
    )
    new_amt = Decimal(str(c["amount"])) if sub["kind"] == "variable" and c["amount"] is not None else sub["amount"]
    await conn.execute(
        """UPDATE manual_subscriptions
           SET amount = $2, next_renewal = $3, last_settled_on = $4, mail_billed = true,
               anchor_day = COALESCE(anchor_day, $5), updated_at = now()
           WHERE id = $1""",
        sub["id"], new_amt, new_nxt, charged_on, anchor_day,
    )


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
        # 已在备注注明「已有取消通知 / 承認取消」的预授权直接作废，不再挂在个人支出里
        await conn.execute(
            """UPDATE charges SET voided_by = '预授权已取消，不产生实际扣款'
               WHERE voided_by = '' AND coalesce(note, '') ~* '(已有取消通知|承認取消|キャンセル済|取消済み)'""")
        # 煤炉卡一笔消费常来两封信：刷卡时「ご利用がありました」（授权金额）和事后「決済金額が確定しました」（确定金额），
        # 取引番号相同（2026-11-15：10-17 株式会社ソーダ 授权 ¥44,800、确定 ¥42,300 记了两笔）。
        # 同一邮箱同一取引番号的消费或订阅只留最后一封信那笔，并继承用户在预授权阶段手改过的账本/分类
        order_charges = await conn.fetch(
            """SELECT id, account, order_ref, message_id, created_at
               FROM charges
               WHERE order_ref <> '' AND kind IN ('one_time', 'subscription') AND voided_by = ''"""
        )
        by_order: dict[tuple[str, str], list[asyncpg.Record]] = {}
        for oc in order_charges:
            by_order.setdefault((str(oc["account"] or ""), str(oc["order_ref"] or "")), []).append(oc)
        dup_groups = [grp for grp in by_order.values() if len(grp) > 1]
        recv_map = (
            await mail_projection.fetch_message_received_map(
                conn,
                [str(c["message_id"]) for grp in dup_groups for c in grp if c["message_id"]],
            )
            if dup_groups
            else {}
        )
        superseded_pairs: list[dict[str, int]] = []
        for grp in dup_groups:
            ranked_grp = sorted(
                grp,
                key=lambda c: (recv_map.get(str(c["message_id"] or "")) or c["created_at"], int(c["id"])),
                reverse=True,
            )
            keep_id = int(ranked_grp[0]["id"])
            for old_c in ranked_grp[1:]:
                superseded_pairs.append({"old_id": int(old_c["id"]), "keep_id": keep_id})
        preserved_edits: dict[int, tuple[str, str, str, str]] = {}
        for sp in superseded_pairs:
            old_tx = await conn.fetchrow(
                "SELECT book, book_by, owner, category FROM transactions WHERE source = 'mail' AND ext_id = $1",
                f"charge:{sp['old_id']}",
            )
            if old_tx and old_tx["book_by"] == "manual":
                preserved_edits[int(sp["keep_id"])] = (
                    old_tx["book"], old_tx["book_by"], old_tx["owner"], old_tx["category"],
                )
        if superseded_pairs:
            await conn.execute(
                "UPDATE charges SET voided_by = '同一笔的授权通知，以确定金额为准' WHERE id = ANY($1::bigint[])",
                [int(sp["old_id"]) for sp in superseded_pairs],
            )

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
            blob_raw = " ".join(x for x in (c["merchant"], c["product"] or "", c["note"] or "") if x)
            cur = infer_missing_currency(c["currency"], blob_raw)
            direction = "收入" if c["kind"] == "refund" else "支出"
            merchant_clean, note = resolve_charge_merchant_and_note(
                c["merchant"], c["product"] or "", c["note"] or "", c["account"] or "",
            )
            is_preauth = (c["auth_stage"] if "auth_stage" in c else "final") == "preauth" or bool(
                re.search(r"利用承認照会|利用承认照会|信用卡授权通知|オーソリ", f"{c['product'] or ''} {c['note'] or ''}")
            )
            if is_preauth and "预授权" not in note and "承認照会" not in note and "承认照会" not in note:
                note = f"预授权（待清算） · {note}" if note else "预授权（待清算）"
            model_cat = (c["category"] if "category" in c else "") or ""
            cat = (
                model_cat if model_cat in domains.TX_CATEGORIES
                else ("通讯订阅" if c["kind"] == "subscription" else guess_category(merchant_clean, c["product"] or "", "", direction))
            )
            if cat == "通讯订阅" and c["kind"] == "one_time" and float(c["amount"] or 0) >= 30000 and re.search(r"apple|アップル", _norm_text(f"{merchant_clean} {c['product'] or ''}"), re.I):
                cat = "数码"
            blob = " ".join(x for x in (merchant_clean, c["product"] or "", c["note"] or "") if x)
            model_book = (c["book"] if "book" in c else "") or ""
            if direction == "支出" and _DAIGOU_SHOP.search(_norm_text(blob)):
                direction, cat, owner = "转账", "转账", "个人"
                note = f"给人代购，钱该由对方还 · {note}"
                book, book_by = BOOK_DAIGOU, "rule"
            elif model_book in BOOKS:
                book, book_by = model_book, "rule"
                owner = BOOK_OWNER[book]
            else:
                owner = money_owner(source="mail", blob=blob, category=cat, direction=direction, default="个人")
                book, book_by = money_book(owner=owner, direction=direction, category=cat, blob=f"{blob} {note}", source="mail")
            if int(c["id"]) in preserved_edits:
                book, book_by, owner, cat = preserved_edits[int(c["id"])]

            raw_amt = effective_charge_amount(Decimal(str(c["amount"])), c["product"] or "", c["note"] or "")
            tx_amt, tx_cur, tx_note = await normalize_ledger_money(
                conn, raw_amt, cur, note=note, source="mail", book=book,
            )
            res = await conn.execute(
                """INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, ext_id, note, created_by, source, book, book_by)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, 'mail', $11, $12)
                   ON CONFLICT (source, ext_id) WHERE ext_id <> '' DO NOTHING""",
                c["charged_on"] or as_of, direction, tx_amt, tx_cur, cat, merchant_clean, owner,
                f"charge:{c['id']}", sealer.seal(tx_note), actor, book, book_by,
            )
            if res == "INSERT 0 1":
                imported += 1
            else:
                skipped += 1
            await _reconcile_charge_with_subscription(conn, c, merchant_clean, owner)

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
        sub_settled = await settle_due_subscriptions(conn, sealer, as_of, actor=actor or "subscription-auto")
        dups = await mark_dups(conn)
        await link_refunds_to_returns(conn)
        await reconcile_books(conn, sealer)
        # 标完重复再收提醒：同一笔事务里能看见刚写上的 owner / dup_of，失败一起回滚
        dismissed = await dismiss_ineligible_charge_big(conn, as_of)
        if dismissed:
            log.info("收起 %s 条不该再挂着的大额扣费提醒", dismissed)

    out = {"imported": imported, "skipped": skipped, "voided": voided, "dups": dups}
    if sub_settled["settled_tx"]:
        out["sub_settled"] = sub_settled["settled_tx"]
    return out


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
_PROCESSOR_FEE_RATIO_MAX = Decimal("0.10")  # 支付网关/发卡行实扣含手续费或汇兑加价时，最多高出商家净额 10%
_CHANNEL_DISCOUNT_RATIO_MAX = Decimal("0.10")  # 支付渠道未写明立减额时，默认接受的立减/折扣差额上限（10%）
_JPY_SMALL_DISCOUNT_MAX = Decimal("10")  # 日元小额刷卡常见的固定 ¥10 立减（如メルカード 65→55 円）
_PROCESSOR_NEAR_SECS = 900  # 无显式共享单号时，支付通知与商家确认信的收信时间差上限（15 分钟）
_CARD_RECEIPT_NEAR_SECS = 180  # 发卡行收单简称与商家/Square 发票品牌名不同时，同日精确同额紧邻配对窗口（3 分钟）
_EXPLICIT_DISCOUNT_NEAR_SECS = 7200  # 备注已明确写出立减额/原价且严丝合缝对上时，允许同日收信延迟上限（2 小时）
_ORDER_CORP_SUFFIX_RE = re.compile(
    r"\b(?:sdn\.?\s*bhd\.?|pte\.?\s*ltd\.?|co\.?\s*ltd\.?|inc\.?|ltd\.?|llc\.?|corp\.?|gmbh|limited)\b",
    re.I,
)
_MERCHANT_DECOR_RE = re.compile(
    r"(?:^ap[_\s]+|[/／]\s*ap\b|モバイルオーダー|\b(?:japan|jpn)\b)",
    re.I,
)
_MERCHANT_ALIASES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"mcdonald|マクドナルド|麦当劳", re.I), "mcdonalds"),
    (re.compile(r"starbucks|スターバックス|星巴克", re.I), "starbucks"),
    (re.compile(r"7[\-\s]?eleven|seven[\-\s]?eleven|セブン[\-ー]?イレブン|セブン", re.I), "seven_eleven"),
    (re.compile(r"lawson|ローソン", re.I), "lawson"),
    (re.compile(r"family\s*mart|ファミリーマート|ファミマ", re.I), "familymart"),
    (re.compile(r"amazon|アマゾン|亚马逊", re.I), "amazon"),
    (re.compile(r"apple|アップル|苹果", re.I), "apple"),
    (re.compile(r"google|グーグル", re.I), "google"),
    (re.compile(r"openai|chatgpt", re.I), "openai"),
    (re.compile(r"daiso|ダイソー", re.I), "daiso"),
    (re.compile(r"\bkfc\b|kentucky|ケンタッキー|肯德基", re.I), "kfc"),
    (re.compile(r"burger\s*king|バーガーキング", re.I), "burger_king"),
    (re.compile(r"uber\s*eats|ウーバーイーツ", re.I), "uber_eats"),
    (re.compile(r"uniqlo|ユニクロ|优衣库", re.I), "uniqlo"),
    (re.compile(r"nitori|ニトリ", re.I), "nitori"),
    (re.compile(r"mercari|メルカリ", re.I), "mercari"),
    (re.compile(r"yodobashi|ヨドバシ", re.I), "yodobashi"),
    (re.compile(r"bic\s*camera|ビックカメラ", re.I), "bic_camera"),
    (re.compile(r"rocket\s*now|ロケットナウ", re.I), "rocketnow"),
    (re.compile(r"trip\.com|トリップドットコム", re.I), "trip_com"),
    (re.compile(r"netflix|ネットフリックス", re.I), "netflix"),
    (re.compile(r"spotify|スポティファイ", re.I), "spotify"),
    (re.compile(r"steam|スチーム", re.I), "steam"),
    (re.compile(r"saizeriya|サイゼリヤ", re.I), "saizeriya"),
    (re.compile(r"sushiro|スシロー", re.I), "sushiro"),
)
_ORDER_TEXT_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:[A-Z]{1,3}-?\d{6,14}(?:-\d{4,12})?|\d{6,14}-\d{4,12})(?![A-Za-z0-9])",
    re.I,
)
_YYYYMMDD_RE = re.compile(r"^20\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])$")


def _canon_merchant_brand(name: str) -> str:
    """把常见跨文字体系连锁品牌（如 マクドナルド ↔ McDonald's Japan）归一到同一品牌键。"""
    s = _norm_text(name)
    if not s:
        return ""
    for pat, key in _MERCHANT_ALIASES:
        if pat.search(s):
            return key
    return ""


def _norm_merchant_key(name: str) -> str:
    s = _norm_text(name).lower()
    s = _ORDER_CORP_SUFFIX_RE.sub(" ", s)
    cleaned = _MERCHANT_DECOR_RE.sub(" ", s)
    out = re.sub(r"[\s\-_/·・.,'’()（）]+", "", cleaned)
    return out or re.sub(r"[\s\-_/·・.,'’()（）]+", "", s)


def _expand_order_token(raw: str) -> set[str]:
    """把订单号展开成可比对的核心段：S-95956126-70164018 与 P95956126 都能抽出 95956126；排除纯 YYYYMMDD 日期。"""
    s = re.sub(r"\s+", "", (raw or "").upper())
    if len(s) < 6 or not any(ch.isdigit() for ch in s):
        return set()
    out: set[str] = set()
    if not _YYYYMMDD_RE.match(s):
        out.add(s)
    for seg in re.split(r"[-_/:.]+", s):
        if not seg:
            continue
        m_num = re.fullmatch(r"[A-Z]{0,2}(\d{6,14})", seg)
        if m_num and not _YYYYMMDD_RE.match(m_num.group(1)):
            out.add(m_num.group(1))
    return out


def _charge_order_tokens(order_ref: str, *texts: str) -> set[str]:
    """从 charge 的 order_ref 以及 mail_info.order_ref / product / note 中提取共享核心单号段。"""
    tokens = _expand_order_token(order_ref)
    for txt in texts:
        if not txt:
            continue
        for m in _ORDER_TEXT_TOKEN_RE.finditer(txt):
            tokens.update(_expand_order_token(m.group(0)))
    return tokens


def _ascii_merchant_words(name: str) -> list[str]:
    cleaned = _ORDER_CORP_SUFFIX_RE.sub(" ", _norm_text(name).lower())
    return re.findall(r"[a-z]+", cleaned)


def _is_word_acronym(short: str, words: list[str]) -> bool:
    """判断英文简称是否由全称单词按顺序取首字母或整词组成（如 SEAGM <-> SEA GAMER MALL）。"""
    if len(short) < 3 or len(words) < 2 or not short.isascii() or not short.isalpha():
        return False
    if not all(w.isascii() and w.isalpha() for w in words):
        return False

    def _match(si: int, wi: int) -> bool:
        if wi == len(words):
            return si == len(short)
        if si >= len(short):
            return False
        w = words[wi]
        if short[si] == w[0] and _match(si + 1, wi + 1):
            return True
        if len(w) > 1 and short.startswith(w, si) and _match(si + len(w), wi + 1):
            return True
        return False

    return _match(0, 0)


def _same_merchant_name(a: str, b: str) -> bool:
    """严格判断两笔流水的真实商家名是否指向同一家店（用于含手续费/立减差额去重，不把支付渠道当通配）。"""
    ba, bb = _canon_merchant_brand(a), _canon_merchant_brand(b)
    if ba and bb:
        return ba == bb
    na = _norm_merchant_key(a)
    nb = _norm_merchant_key(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    shorter, longer = (na, nb) if len(na) <= len(nb) else (nb, na)
    if len(shorter) >= 4 and shorter in longer:
        return True
    w1, w2 = _ascii_merchant_words(a), _ascii_merchant_words(b)
    if (len(w1) == 1 and _is_word_acronym(w1[0], w2)) or (len(w2) == 1 and _is_word_acronym(w2[0], w1)):
        return True
    if not (na.isascii() and nb.isascii()) and len(shorter) >= 2 and shorter in longer:
        return True
    return False


def _merchants_compatible_for_dup(mail_merchant: str, keep_merchant: str, keep_source: str) -> bool:
    """判断两笔同额同日流水是否可能是同一笔：防止同天在两家不同店铺花同样金额被误标重复。"""
    mm = _norm_merchant_key(mail_merchant)
    km = _norm_merchant_key(keep_merchant)
    if not mm or not km:
        return True
    if re.search(_PAY_NOTICE_RE, mail_merchant or "", re.I) or re.search(_PAY_NOTICE_RE, keep_merchant or "", re.I):
        return True
    if _same_merchant_name(mail_merchant, keep_merchant):
        return True
    return keep_source in ("connector:apple-pay", "connector:wallet") and len(km) <= 3


_IMPORT_FINGERPRINT_RE = re.compile(r"^[0-9a-f]{16}(?:#\d+)?$")


def _keep_order_tokens(keep_source: str, keep_ext_id: str) -> set[str]:
    """只从通用 CSV 显式单号列提取商户订单号段；排除无单号时生成的 16 位十六进制导入指纹，
    以及支付/交易平台自有流水号（PayPay 取引番号、支付宝交易单号、煤炉取引 ID、eBay 交易拼串等）。"""
    raw = (keep_ext_id or "").strip()
    if keep_source != "csv" or not raw or _IMPORT_FINGERPRINT_RE.fullmatch(raw):
        return set()
    return _expand_order_token(raw)


def _dup_order_conflict(mail_tokens: set[str], keep_tokens: set[str]) -> bool:
    """两笔同额流水的商户订单号都有、又没有共用的号段，就不是同一笔。只有一边有订单号不算冲突。"""
    return bool(mail_tokens and keep_tokens and not (mail_tokens & keep_tokens))


async def mark_dups(conn: asyncpg.Connection) -> int:
    """邮箱收据（source='mail'）和账单 CSV 或手工记的一条方向、币种、金额都一样，日期差不超过 DUP_DAYS 天且商家相容，
    就把邮箱那条的 dup_of 指向那一条（疑似重复），不删不合并；被标的不计入汇总和预算。
    一条只配一条，日期最近的先配；连接器的日汇总不算；用户点过「不是重复」（not_dup）的不再标。返回这次新标了几条。"""
    pairs = await conn.fetch(
        """SELECT m.id AS mail_id, t.id AS keep_id,
                  coalesce(m.merchant, '') AS mail_merchant,
                  coalesce(t.merchant, '') AS keep_merchant,
                  coalesce(t.source, '') AS keep_source,
                  coalesce(mc.order_ref, '') AS mail_order_ref,
                  coalesce(mc.message_id, '') AS mc_message_id,
                  coalesce(mc.account, '') AS mc_account,
                  t.ext_id AS keep_ext_id,
                  abs(t.on_date - m.on_date) AS day_diff
           FROM transactions m
           LEFT JOIN charges mc ON m.ext_id = 'charge:' || mc.id::text
           JOIN transactions t
             ON t.direction = m.direction AND t.currency = m.currency AND t.amount = m.amount AND abs(t.on_date - m.on_date) <= $1
           WHERE m.source = 'mail' AND m.dup_of IS NULL AND NOT m.not_dup
             AND t.source <> 'mail' AND (t.source NOT LIKE 'connector:%' OR t.source IN ('connector:apple-pay', 'connector:wallet'))
             AND t.dup_of IS NULL
             AND NOT EXISTS (SELECT 1 FROM transactions x WHERE x.dup_of = t.id)""", DUP_DAYS)
    info_order_refs = await mail_projection.fetch_info_order_ref_map(
        conn,
        [(str(p["mc_message_id"]), str(p["mc_account"])) for p in pairs if p["mc_message_id"]],
    )
    used_mail: set[int] = set()
    used_keep: set[int] = set()
    marks: list[tuple[int, int]] = []
    ranked: list[tuple[tuple[Any, ...], int, int]] = []
    for p in pairs:
        mail_info_ref = info_order_refs.get((str(p["mc_message_id"]), str(p["mc_account"])), "")
        mail_tokens = _charge_order_tokens(p["mail_order_ref"], mail_info_ref)
        keep_tokens = _keep_order_tokens(p["keep_source"], p["keep_ext_id"] or "")
        if _dup_order_conflict(mail_tokens, keep_tokens):
            continue
        if not _merchants_compatible_for_dup(p["mail_merchant"], p["keep_merchant"], p["keep_source"]):
            continue
        # 两边共用订单号的最可信，排在只凭日期和金额配上的前面；其余按日期差、入库顺序
        ranked.append(((not (mail_tokens & keep_tokens), p["day_diff"], p["mail_id"], p["keep_id"]), p["mail_id"], p["keep_id"]))
    ranked.sort(key=lambda item: item[0])
    for _, mail_id, keep_id in ranked:
        if mail_id in used_mail or keep_id in used_keep:
            continue
        used_mail.add(mail_id)
        used_keep.add(keep_id)
        marks.append((mail_id, keep_id))
    # 同一笔在两封邮件里各记一次：
    # 通知按三层区分：发卡行/钱包扣款通知（如 Apple Pay / メルカード / 信用卡）→ 代收平台回执（KOMOJU / Fiuu / Stripe / Square）→ 店家自发收据。
    # 允许「发卡行/钱包通知 ↔ 店家收据或代收平台替小商户发的发票（如 Square 請求書）」以及「代收平台回执 ↔ 店家自发收据」配对：
    # 1) 金额相等时：保留更贴近商户原貌的收据（商品名/发票号更完整），把更底层的付款通知标成 dup_of；
    # 2) 支付网关/发卡行实扣含通道手续费或汇兑加价（m > t，差额 <= 10%）：保留实扣更高的付款通知 m，把商家净额 t 标成 dup_of；
    # 3) 发卡行/Apple Pay 实扣含立减折扣（m < t，如メルカード立减 ¥10 实付 ¥590 vs 麦当劳收据 ¥600）：保留实付 m，把原价商家收据 t 标成 dup_of。
    raw_pairs2 = await conn.fetch(
        """SELECT m.id AS mail_id, t.id AS keep_id,
                  m.amount AS m_amount, t.amount AS t_amount,
                  m.currency AS m_currency, t.currency AS t_currency,
                  m.not_dup AS m_not_dup, t.not_dup AS t_not_dup,
                  coalesce(m.merchant, '') AS m_merchant, coalesce(t.merchant, '') AS t_merchant,
                  coalesce(mc.merchant, '') AS mc_merchant, coalesce(tc.merchant, '') AS tc_merchant,
                  coalesce(mc.message_id, '') AS mc_message_id, coalesce(mc.account, '') AS mc_account,
                  coalesce(tc.message_id, '') AS tc_message_id, coalesce(tc.account, '') AS tc_account,
                  coalesce(mc.amount, 0) AS mc_amount, coalesce(tc.amount, 0) AS tc_amount,
                  coalesce(mc.currency, '') AS mc_currency, coalesce(tc.currency, '') AS tc_currency,
                  coalesce(mc.order_ref, '') AS mc_order_ref, coalesce(tc.order_ref, '') AS tc_order_ref,
                  coalesce(mc.product, '') AS mc_product, coalesce(tc.product, '') AS tc_product,
                  coalesce(mc.note, '') AS mc_note, coalesce(tc.note, '') AS tc_note,
                  abs(t.on_date - m.on_date) AS day_diff
           FROM transactions m
           JOIN charges mc ON m.ext_id = 'charge:' || mc.id::text
           JOIN transactions t ON t.source = 'mail' AND t.id <> m.id AND t.direction = m.direction
                              AND abs(t.on_date - m.on_date) <= 1
           JOIN charges tc ON t.ext_id = 'charge:' || tc.id::text
           WHERE m.source = 'mail' AND m.dup_of IS NULL AND t.dup_of IS NULL
             AND m.void_reason = '' AND t.void_reason = ''
             AND mc.message_id IS DISTINCT FROM tc.message_id
             AND NOT EXISTS (SELECT 1 FROM transactions x WHERE x.dup_of IN (m.id, t.id))
             AND (
               (t.currency = m.currency AND m.amount = t.amount)
               OR (t.currency = m.currency AND m.amount > t.amount AND t.amount > 0
                   AND (m.amount - t.amount) <= t.amount * 0.10)
               OR (t.currency = m.currency AND m.amount > 0 AND t.amount > m.amount
                   AND (t.amount - m.amount) <= t.amount * 0.50)
               OR (mc.currency <> '' AND mc.currency = tc.currency AND mc.amount IS NOT NULL AND tc.amount IS NOT NULL
                   AND tc.amount > 0 AND mc.amount > 0 AND abs(mc.amount - tc.amount) <= tc.amount * 0.50)
             )"""
    )
    meta_keys: list[tuple[str, str]] = []
    for p in raw_pairs2:
        if p["mc_message_id"]:
            meta_keys.append((str(p["mc_message_id"]), str(p["mc_account"])))
        if p["tc_message_id"]:
            meta_keys.append((str(p["tc_message_id"]), str(p["tc_account"])))
    dedup_meta = await mail_projection.fetch_mail_dedup_meta_map(conn, meta_keys) if meta_keys else {}
    now_ref = datetime.now(timezone.utc)
    pay_notice_re = re.compile(_PAY_NOTICE_RE, re.I)
    pay_proc_re = re.compile(_PAY_PROCESSOR_DOMAIN_RE, re.I)
    card_issuer_re = re.compile(_CARD_ISSUER_DOMAIN_RE, re.I)
    pairs2: list[dict[str, Any]] = []
    for p in raw_pairs2:
        m_meta = dedup_meta.get((str(p["mc_message_id"]), str(p["mc_account"]))) or {}
        t_meta = dedup_meta.get((str(p["tc_message_id"]), str(p["tc_account"]))) or {}
        m_domain = str(m_meta.get("sender_domain") or "")
        t_domain = str(t_meta.get("sender_domain") or "")
        m_is_card = bool(
            pay_notice_re.search(f"{p['mc_merchant']} {p['mc_product']} {p['mc_note']}")
            or card_issuer_re.search(m_domain)
            or (m_domain == "mercari.jp" and p["mc_merchant"].lower() not in ("mercari", "メルカリ"))
        )
        t_is_card = bool(
            pay_notice_re.search(f"{p['tc_merchant']} {p['tc_product']}")
            or card_issuer_re.search(t_domain)
            or (t_domain == "mercari.jp" and p["tc_merchant"].lower() not in ("mercari", "メルカリ"))
        )
        m_is_proc = bool(pay_proc_re.search(m_domain))
        t_is_proc = bool(pay_proc_re.search(t_domain))
        if not ((m_is_card and not t_is_card) or (m_is_proc and not (t_is_card or t_is_proc))):
            continue
        m_recv = m_meta.get("received_at") or now_ref
        t_recv = t_meta.get("received_at") or now_ref
        pairs2.append({
            **dict(p),
            "m_domain": m_domain,
            "m_is_card": m_is_card,
            "mi_order_ref": str(m_meta.get("info_order_ref") or ""),
            "ti_order_ref": str(t_meta.get("info_order_ref") or ""),
            "sec_diff": abs((m_recv - t_recv).total_seconds()),
        })
    candidates2: list[tuple[tuple[Any, ...], int, int]] = []
    for p in pairs2:
        m_tokens = _charge_order_tokens(p["mc_order_ref"], p["mi_order_ref"], p["mc_product"], p["mc_note"])
        t_tokens = _charge_order_tokens(p["tc_order_ref"], p["ti_order_ref"], p["tc_product"], p["tc_note"])
        shared_order = bool(m_tokens & t_tokens)
        is_proc_dom = bool(re.search(_PAY_PROCESSOR_DOMAIN_RE, p["m_domain"] or "", re.I))
        # 支付网关（Fiuu/KOMOJU/Stripe）回执通常回显商户订单号，互不重合视为不同单；
        # 发卡行/钱包（メルカード/Apple Pay 等）使用发卡方自有交易流水号，与商家订单号天然不同，不能按冲突单号误拒。
        if is_proc_dom and m_tokens and t_tokens and not shared_order:
            continue
        same_tx_cur = p["m_currency"] == p["t_currency"]
        a_m = Decimal(str(p["m_amount"])) if same_tx_cur else Decimal(str(p["mc_amount"]))
        a_t = Decimal(str(p["t_amount"])) if same_tx_cur else Decimal(str(p["tc_amount"]))
        if a_t <= 0 or a_m <= 0:
            continue
        is_exact = same_tx_cur and a_m == a_t
        is_fee_markup = a_m > a_t and (a_m - a_t) <= a_t * _PROCESSOR_FEE_RATIO_MAX
        is_channel_discount = a_m < a_t
        is_cross_cur_exact = (not same_tx_cur) and a_m == a_t
        explicit_discount_match = False
        same_shop = _same_merchant_name(p["m_merchant"], p["t_merchant"])
        sec_diff = float(p["sec_diff"])
        day_diff = int(p["day_diff"])
        near_same_shop = same_shop and sec_diff <= _PROCESSOR_NEAR_SECS
        m_brand = _canon_merchant_brand(p["m_merchant"])
        t_brand = _canon_merchant_brand(p["t_merchant"])
        conflicting_known_brands = bool(m_brand and t_brand and m_brand != t_brand)
        # 发卡行/钱包扣款通知常使用收单主体简称（如 SQ*trime），而商家/Square 发票显示门店品牌名（如 GOODLIFE GYM）；
        # 同日同币种精确同额且两封信紧邻到达（≤3 分钟）且非互异知名品牌，视为同一笔付款。
        near_card_receipt = (
            bool(p["m_is_card"])
            and not conflicting_known_brands
            and day_diff == 0
            and sec_diff <= _CARD_RECEIPT_NEAR_SECS
        )
        if is_exact:
            if not (shared_order or _merchants_compatible_for_dup(p["m_merchant"], p["t_merchant"], "mail") or near_card_receipt):
                continue
            if p["m_not_dup"]:
                continue
            dup_id, keep_id = int(p["mail_id"]), int(p["keep_id"])
        elif is_fee_markup:
            if not (shared_order or near_same_shop):
                continue
            if p["t_not_dup"]:
                continue
            dup_id, keep_id = int(p["keep_id"]), int(p["mail_id"])
        elif is_channel_discount:
            diff = a_t - a_m
            discounts, _, orig_prices = _extract_discount_evidence(p["mc_product"], p["mc_note"])
            mc_raw = Decimal(str(p["mc_amount"])) if p["mc_amount"] else Decimal("0")
            explicit_discount_match = (
                diff in discounts
                or a_t in orig_prices
                or (same_tx_cur and mc_raw == a_t and a_m < a_t)
            )
            cur_code = (p["m_currency"] if same_tx_cur else p["mc_currency"]) or ""
            implicit_small_discount = (
                diff <= a_t * _CHANNEL_DISCOUNT_RATIO_MAX
                or (cur_code == "JPY" and diff <= _JPY_SMALL_DISCOUNT_MAX)
            )
            matched_discount = (
                shared_order
                or (near_same_shop and (explicit_discount_match or implicit_small_discount))
                or (same_shop and explicit_discount_match and day_diff == 0 and sec_diff <= _EXPLICIT_DISCOUNT_NEAR_SECS)
            )
            if not matched_discount:
                continue
            if p["t_not_dup"]:
                continue
            dup_id, keep_id = int(p["keep_id"]), int(p["mail_id"])
        elif is_cross_cur_exact:
            if not (shared_order or near_same_shop):
                continue
            # 原币同额但一边已折算 JPY、一边保留外币：优先保留 JPY 账本记录
            if p["m_currency"] == "JPY" and p["t_currency"] != "JPY":
                if p["t_not_dup"]:
                    continue
                dup_id, keep_id = int(p["keep_id"]), int(p["mail_id"])
            else:
                if p["m_not_dup"]:
                    continue
                dup_id, keep_id = int(p["mail_id"]), int(p["keep_id"])
        else:
            continue
        ratio = abs(a_m - a_t) / a_t
        rank = (
            not shared_order,
            not same_shop,
            not is_exact,
            not explicit_discount_match,
            day_diff,
            sec_diff,
            ratio,
            dup_id,
            keep_id,
        )
        candidates2.append((rank, dup_id, keep_id))
    candidates2.sort(key=lambda item: item[0])
    used_any = used_mail | used_keep
    for _, dup_id, keep_id in candidates2:
        if dup_id in used_any or keep_id in used_any:
            continue
        used_any.add(dup_id)
        used_any.add(keep_id)
        marks.append((dup_id, keep_id))
    if marks:
        await conn.executemany("UPDATE transactions SET dup_of = $2, updated_at = now() WHERE id = $1", marks)
    return len(marks)


_DAIGOU_SHOP = re.compile(r"weverse|babymonster|universal\s*music|タワーレコード|tower\s*records|mu-?mo\s*(?:shop|ショップ)|ムーモ", re.I)
_PAY_NOTICE_RE = r"メルペイ|メルカード|mastercard|マスターカード|apple ?pay|paypay|クレジットカード|デビット|debit|決済（|决済（"
# 替商家收钱的代收方，回执的发件域名（店家自己通常另发一封确认信）
_PAY_PROCESSOR_DOMAIN_RE = (
    r"(^|\.)(komoju\.com|stripe\.com|squareup\.com|paypal\.com|paidy\.com|"
    r"fiuu\.com|molpay\.com|2c2p\.com|adyen\.com|checkout\.com|"
    r"gmo-pg\.com|sbpayment\.jp|veritrans\.jp|degica\.com)$"
)
# 纯发卡行/银行卡通知域名（不含跳蚤市场主站 mercari.jp，mercari.jp 另按非 Mercari 商户识别）
_CARD_ISSUER_DOMAIN_RE = (
    r"(^|\.)(smbc-card\.com|vpass\.ne\.jp|paypay-card\.co\.jp|rakuten-card\.co\.jp|"
    r"jcb\.co\.jp|message\.cmbchina\.com|saisoncard\.co\.jp|eposcard\.co\.jp|americanexpress\.com)$"
)
