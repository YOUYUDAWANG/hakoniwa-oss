"""手机 App 的包名 → 显示用的名字。

采集器送上来的每个 App 都带着包名（bundle）和它自己认出来的名字（app）。看的时候按这张表再对一次：
要补名字就改这里，对已经收到的记录也生效，不用等采集器重新送。认不出的照采集器给的词显示，不编名字。
只收确定的包名。"""
from __future__ import annotations

from typing import Any

from .config import get_settings

NAMES: dict[str, str] = {
    "com.apple.mobilesafari": "Safari", "com.apple.MobileSMS": "信息", "com.apple.mobilemail": "邮件",
    "com.apple.mobileslideshow": "照片", "com.apple.camera": "相机", "com.apple.Maps": "地图",
    "com.apple.Music": "音乐", "com.apple.mobilenotes": "备忘录", "com.apple.Preferences": "设置",
    "com.apple.AppStore": "App Store", "com.apple.mobilecal": "日历", "com.apple.Health": "健康",
    "com.apple.mobilephone": "电话", "com.apple.facetime": "FaceTime", "com.apple.InCallService": "通话",
    "com.apple.weather": "天气", "com.apple.mobiletimer": "时钟", "com.apple.reminders": "提醒事项",
    "com.apple.DocumentsApp": "文件", "com.apple.Passbook": "钱包", "com.apple.podcasts": "播客",
    "com.apple.iBooks": "图书", "com.apple.tv": "Apple TV", "com.apple.stocks": "股市",
    "com.apple.calculator": "计算器", "com.apple.findmy": "查找", "com.apple.shortcuts": "快捷指令",
    "com.apple.Translate": "翻译", "com.apple.Fitness": "健身", "com.apple.Home": "家庭",
    "com.apple.VoiceMemos": "语音备忘录", "com.apple.freeform": "无边记", "com.apple.Bridge": "Watch",
    "com.tencent.xin": "微信", "com.tencent.mqq": "QQ", "jp.naver.line": "LINE",
    "com.tencent.tim": "TIM", "com.ss.iphone.ugc.Aweme": "抖音", "com.zhiliaoapp.musically": "TikTok",
    "tv.danmaku.bilianime": "哔哩哔哩", "com.xingin.discover": "小红书", "com.zhihu.ios": "知乎",
    "com.sina.weibo": "微博", "com.taobao.taobao4iphone": "淘宝", "com.alipay.iphoneclient": "支付宝",
    "com.jingdong.app.mall": "京东", "com.xunmeng.pinduoduo": "拼多多", "com.meituan.imeituan": "美团",
    "com.autonavi.amap": "高德地图", "com.baidu.map": "百度地图", "com.netease.cloudmusic": "网易云音乐",
    "com.tencent.QQMusic": "QQ音乐", "com.laiwang.DingTalk": "钉钉", "jp.ne.paypay.iosapp": "PayPay",
    "com.atebits.Tweetie2": "X", "com.google.ios.youtube": "YouTube", "com.burbn.instagram": "Instagram",
    "com.hammerandchisel.discord": "Discord", "ph.telegra.Telegraph": "Telegram", "net.whatsapp.WhatsApp": "WhatsApp",
    "com.facebook.Facebook": "Facebook", "com.facebook.Messenger": "Messenger", "com.reddit.Reddit": "Reddit",
    "com.spotify.client": "Spotify", "com.netflix.Netflix": "Netflix", "com.amazon.Amazon": "Amazon",
    "com.amazon.Lassen": "Kindle", "com.google.Maps": "Google 地图", "com.google.Gmail": "Gmail",
    "com.google.chrome.ios": "Chrome", "com.openai.chat": "ChatGPT", "com.anthropic.claude": "Claude",
    "notion.id": "Notion", "md.obsidian": "Obsidian", "com.tinyspeck.chatlyio": "Slack",
    "us.zoom.videomeetings": "Zoom", "com.microsoft.skype.teams": "Teams", "com.valvesoftware.Steam": "Steam",
    "com.github.stormbreaker.prod": "GitHub", "com.duolingo.DuolingoMobile": "Duolingo", "com.miHoYo.Yuanshen": "原神",
    "com.kouzoh.ios.mercari": "メルカリ", "jp.co.yahoo.paypayfleamarket": "Yahoo!フリマ",
    "dev.fandao.fanear": "饭耳", "CCB.CCBCompanyBank": "建行企业银行", "com.cmi.jegotrip": "无忧行",
}


def display_name(item: dict[str, Any], names: dict[str, str] | None = None) -> str:
    """一条 {app, bundle, …} → 显示用的名字。names 是手机上实际装着的 App 的名字（电脑从手机读来的，最准），
    里面没有再查上面这张手写的表，都没有就用采集器给的词。"""
    bundle = str(item.get("bundle") or "")
    if bundle and bundle == get_settings().ios_bundle_id:
        return "箱庭"   # 箱庭自己的 iOS 客户端
    return ((names or {}).get(bundle) or NAMES.get(bundle) or str(item.get("app") or item.get("name") or "").strip())[:40]


async def device_names(conn: Any, sealer: Any) -> dict[str, str]:
    """电脑上的采集器从手机读来的「包名 → 名字」（mac-collector/phone_apps 事件，取最新一条）。没有就是空的。"""
    import json

    row = await conn.fetchrow(
        "SELECT payload FROM events WHERE source = 'mac-collector' AND kind = 'phone_apps' ORDER BY occurred_at DESC, id DESC LIMIT 1")
    if not row or not row["payload"]:
        return {}
    try:
        apps = (json.loads(sealer.open(row["payload"])) or {}).get("apps")
    except ValueError:
        return {}
    return {str(k): str(v) for k, v in apps.items() if k and v} if isinstance(apps, dict) else {}
