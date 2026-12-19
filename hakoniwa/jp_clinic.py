"""日语「空座位表达诊所」轻量后端（Wave 12）。

把箱庭曲绘已验证的「换场景特异性」判据（ref）迁到个人日语表达练习：
先试着表达 -> 找出换个对象/场景也能套用的「空座位万能词」-> 给出两组换对象自然对照 -> 复述与新场景迁移。
优先复用箱庭现有 LLM 网关；网关未开、离线或解析异常时优雅回落到本地启发式对照，不引入新平台或打卡机制。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from .brain.llm import LLM, Config, LLMError

log = logging.getLogger("alife.jp_clinic")

_JSON_BLOCK_RE = re.compile(r"\{.*\}", re.S)

_SYSTEM_PROMPT = """你是一位懂东京日常、煤炉交易、朋友闲聊与职场分寸的日语表达搭档。
用户会给你一个具体情境和他先写的一句日语草稿。你的任务不是批改对错，也绝不是机械消灭所有通用万能句——
日语里的通用表达（如「大丈夫です」「ちょっと忙しい」「すみません」）本身具有极宝贵的社交安全垫与留白价值！
我们要帮用户练的是「三档换挡与真实场景迁移能力」：
1. 先正面说明这句通用表达在什么场合下**就该保留直接用**（keep_when）；
2. 再指出如果用户此刻想拉近距离或说得更透彻，哪一处属于可换挡的通用位（empty_seat / why）；若原句是一句多义安全句（如「大丈夫です」），顺手点出不同听者会分别听成什么含义（接受 / 婉拒 / 安慰），帮用户练「何时该换」而非机械禁词；
3. 给出两组不同对象与距离感的自然换挡对照；
4. 给一个复述提示，再给一个全新的跨场景迁移小题，帮用户把刚练顺的语感真正迁到别的日常情境里。

严格只输出一个 JSON 对象，不要 Markdown 围栏、不要额外解释，键名固定：
{
  "keep_when": "一句话正面说明：在什么关系或场合下，原句这种通用表达反而最好用、完全不必硬改（中文，<=50字）",
  "empty_seat": "草稿里适合按对象换挡的通用表达位（若草稿已很具体自然，写空字符串）",
  "why": "一句话说明想拉近距离或把话说透时，为什么可以换一档更贴合现场（中文，<=48字）",
  "contrasts": [
    {
      "scene": "换挡A（贴近当前对象，如：熟人/拉近说透）",
      "audience": "对象距离（如：平辈熟人 · 轻松留余地）",
      "jp": "更地道自然的日语整句",
      "nuance": "中文一句点出微妙体感（<=38字）"
    },
    {
      "scene": "换挡B（换一个对象/距离感，如：买家/半熟人）",
      "audience": "对象距离（如：礼貌清晰 · 不生硬）",
      "jp": "换了对象后的自然日语整句",
      "nuance": "中文一句点出分寸差异（<=38字）"
    }
  ],
  "retell_prompt": "一句温和的复述引导（中文，<=42字）",
  "transfer_scene": "一个紧接着的跨场景迁移小题（中文，换个全新生活对象/情境把刚练顺的表达迁过去，<=60字）"
}"""

_FALLBACK_PATTERNS: tuple[tuple[tuple[str, ...], dict[str, Any]], ...] = (
    (
        ("ちょっと忙しい", "忙しいです", "いそがしい", "行けません", "できません"),
        {
            "keep_when": "面对不想深聊的泛泛之交或群发邀约时，「ちょっと忙しい」留白得体、最省心力，完全不必硬改。",
            "empty_seat": "ちょっと忙しい / 行けません",
            "why": "但对还想继续约的熟人或想保住热度的场合，换一档带出具体画面和下周余地会亲近得多。",
            "contrasts": [
                {
                    "scene": "跟熟人朋友婉拒，但还想留着下次",
                    "audience": "平辈熟人 · 轻快不疏远",
                    "jp": "ごめん、今週ちょっとバタバタしてて…来週あたりなら行けそう！",
                    "nuance": "用「バタバタしてて」带出忙碌画面感，顺手抛下周时间接住关系。",
                },
                {
                    "scene": "跟半熟同事或群里温和推掉",
                    "audience": "礼貌留体面 · 不生硬",
                    "jp": "お誘いありがとうございます！あいにく今週は予定が詰まっていて、また次の機会にぜひ。",
                    "nuance": "先接住好意，再用「予定が詰まっていて」替代直白说忙。",
                },
            ],
            "retell_prompt": "把其中更贴近你现在这位对象的那句，换成你自己的时间或理由再写一遍。",
            "transfer_scene": "换个新场景：如果对方是你挺喜欢的同好约看展，但当天真抽不开身，你想表达「很想去但只能改天」，会怎么说？",
        },
    ),
    (
        ("大丈夫", "だいじょうぶ"),
        {
            "keep_when": "在便利店收银、路人轻碰等瞬间交互里，「大丈夫です」简短安全、零压力，本身就是最自然的地道用法。",
            "empty_seat": "大丈夫です",
            "why": "只有在需要明确区分「别担心我没事」还是「谢谢但我不需要」时，换一档才不会让对方猜来猜去。",
            "contrasts": [
                {
                    "scene": "接受对方好意或说明不用担心",
                    "audience": "朋友/熟人 · 清楚松弛",
                    "jp": "気にかけてくれてありがとう、こっちは全然平気だよ。",
                    "nuance": "先谢对方的关心，再用「全然平気」明确表示没事，不产生歧义。",
                },
                {
                    "scene": "礼貌婉拒对方额外帮忙或服务",
                    "audience": "店员/半熟人 · 干脆得体",
                    "jp": "ありがとうございます、今はけっこうです。",
                    "nuance": "用「けっこうです」配前一句道谢，避免「大丈夫」被听反。",
                },
            ],
            "retell_prompt": "选出你此刻真正想表达的那一边（安心 vs 婉拒），加一个你自己的细节复述一遍。",
            "transfer_scene": "换个新场景：朋友问你「刚才那件事没吓到你吧，要不要陪你聊聊」，你其实已经缓过来了，怎么自然接话？",
        },
    ),
    (
        ("すみません", "ごめんなさい", "遅れて", "発送", "おくれ"),
        {
            "keep_when": "日常轻擦肩、叫店员或小客套时，一句干脆的「すみません」就是最通用的润滑剂，完全没必要复杂化。",
            "empty_seat": "すみません（泛道歉）",
            "why": "但在涉及发货时间或迟到等待时，补上具体时间点与下一步动作，比反复道歉更让对方安心。",
            "contrasts": [
                {
                    "scene": "煤炉交易中提前告知发货晚一天",
                    "audience": "买家 · 安心透明",
                    "jp": "ご購入ありがとうございます。恐れ入りますが発送が明日夕方になりそうです。完了次第すぐご連絡いたします。",
                    "nuance": "先致谢再落定具体时间点和下一步承诺，比连说抱歉更让人放心。",
                },
                {
                    "scene": "跟朋友约见面路上晚到十分钟",
                    "audience": "熟人 · 坦诚利落",
                    "jp": "ごめん！乗り換えで少し押しちゃって、10分くらい着くの遅れそう。",
                    "nuance": "说清原因和分钟数，语气轻快，不把小迟到说得太沉重。",
                },
            ],
            "retell_prompt": "按你的真实对象，把具体时间点或下一步动作塞进去再说一遍。",
            "transfer_scene": "换个新场景：如果是忘记回朋友前天发来的消息，今天想起来回，怎么自然开场又不显得过于正式？",
        },
    ),
    (
        ("面白い", "おもしろい", "いいです", "好きです", "すき", "すごい"),
        {
            "keep_when": "刚听完随口赞一句、或跟不熟的人轻松接话时，直接说「いいです / 好きです」干脆真诚，不必硬端着夸。",
            "empty_seat": "面白い / いいです / 好きです",
            "why": "只有当你想跟同好深聊「到底哪一下击中了你」时，换成一个具体画面或听感细节，对话才真正接得下去。",
            "contrasts": [
                {
                    "scene": "聊一首最近循环的歌或画面质感",
                    "audience": "同好/朋友 · 有具体钩子",
                    "jp": "派手じゃないんだけど、サビに入る前の間（ま）が妙にクセになるんだよね。",
                    "nuance": "把「好き」拆成具体听感——不浮夸、副歌前的停顿让人上头。",
                },
                {
                    "scene": "给陌生创作者或群里留一句简短夸赞",
                    "audience": "半熟人/公开评论 · 克制真诚",
                    "jp": "色づかいがすごく落ち着いていて、つい何度も見返してしまいました。",
                    "nuance": "用「忍不住反复回看」的身体反应代替空泛的「すごい」。",
                },
            ],
            "retell_prompt": "把你草稿里的泛评价词拿掉，换成一个只有这一件事才有的小细节再写一遍。",
            "transfer_scene": "换个新场景：刚吃完一家很合胃口的小店，不用「おいしい」三个字，怎么跟朋友形容它哪里好？",
        },
    ),
)


def _fallback_analysis(situation: str, user_draft: str, audience: str) -> dict[str, Any]:
    blob = f"{situation} {user_draft} {audience}"
    for needles, payload in _FALLBACK_PATTERNS:
        if any(n in blob for n in needles):
            return {**payload, "source": "local"}
    snippet = user_draft.strip()[:24]
    return {
        "keep_when": "在泛泛打招呼或不必展开说明的场合，你这句通用说法本身完全成立、省心安全，不需要强行改掉。",
        "empty_seat": snippet or "整句偏通用",
        "why": "试着检查句中有没有换个对象也能照搬的客套词，把「为什么是此刻、为什么是对方」补进一个细节。",
        "contrasts": [
            {
                "scene": "平辈熟人 · 直接带一点现场感",
                "audience": audience or "熟悉的朋友",
                "jp": f"実はね、{user_draft.strip()}って思っててさ。今ちょうどそんな気分なんだ。",
                "nuance": "加一句开场缓冲和当下体感，把书面句变成嘴里说出来的话。",
            },
            {
                "scene": "半熟对象 · 留余地但不生硬",
                "audience": "需要分寸感的对象",
                "jp": f"もしよろしければなんですけど、{user_draft.strip()}という感じでお願いできますか。",
                "nuance": "用「もしよろしければ」和柔和收尾拉开一点礼貌距离。",
            },
        ],
        "retell_prompt": "挑一组更像你会说出口的语气，换掉其中最像课本的那两个词再复述一遍。",
        "transfer_scene": "换个新场景：如果对象换成不太熟但想保持好感的人，把你刚才这句重说一遍，哪里会收一格？",
        "source": "local",
    }


def _parse_json_reply(raw_text: str) -> dict[str, Any] | None:
    text = (raw_text or "").strip()
    if not text:
        return None
    m = _JSON_BLOCK_RE.search(text)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    raw_contrasts = data.get("contrasts")
    if not isinstance(raw_contrasts, list) or len(raw_contrasts) < 1:
        return None
    contrasts = []
    for item in raw_contrasts[:2]:
        if not isinstance(item, dict):
            continue
        jp = str(item.get("jp") or "").strip()
        if not jp:
            continue
        contrasts.append({
            "scene": str(item.get("scene") or "对照场景").strip()[:60],
            "audience": str(item.get("audience") or "").strip()[:48],
            "jp": jp[:220],
            "nuance": str(item.get("nuance") or "").strip()[:120],
        })
    if not contrasts:
        return None
    return {
        "keep_when": str(data.get("keep_when") or "在不必展开细节或需要保持礼貌距离的场合，原句这种通用说法本身很安全好用。").strip()[:140],
        "empty_seat": str(data.get("empty_seat") or "").strip()[:80],
        "why": str(data.get("why") or "").strip()[:160],
        "contrasts": contrasts,
        "retell_prompt": str(data.get("retell_prompt") or "挑更顺耳的一句，用自己的话复述一遍。").strip()[:120],
        "transfer_scene": str(data.get("transfer_scene") or "换个对象或时间点，把这句重新迁过去试试。").strip()[:160],
        "source": "llm",
    }


async def analyze_jp_expression(
    cfg: Config | None,
    *,
    situation: str,
    user_draft: str,
    audience: str = "",
    goal_title: str = "",
) -> dict[str, Any]:
    """执行一次日语「空座位表达」诊断与换场对照。"""
    sit = (situation or "").strip()[:240]
    draft = (user_draft or "").strip()[:320]
    aud = (audience or "").strip()[:80]
    goal = (goal_title or "").strip()[:80]
    if not draft:
        raise ValueError("先写一句你现在会说出口的日语草稿")

    if cfg is not None and cfg.ready:
        model = cfg.model(deep=False)
        if model:
            user_msg = (
                f"目标背景：{goal or '日语自然表达'}\n"
                f"情境：{sit or '日常交流'}\n"
                f"对象/关系：{aud or '未指定（请对比熟人与半熟人）'}\n"
                f"用户先试写的日语：{draft}"
            )
            client = LLM(cfg, purpose="jp_clinic", interactive=True)
            try:
                reply = await client.chat(
                    model,
                    _SYSTEM_PROMPT,
                    [{"role": "user", "content": user_msg}],
                    [],
                    max_tokens=900,
                )
                parsed = _parse_json_reply(reply.text)
                if parsed is not None:
                    return parsed
            except (LLMError, Exception) as exc:  # noqa: BLE001
                log.warning("jp_clinic LLM fallback: %s", str(exc)[:160])
            finally:
                await client.aclose()

    return _fallback_analysis(sit, draft, aud)
