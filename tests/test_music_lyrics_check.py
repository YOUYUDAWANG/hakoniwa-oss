"""歌词核对：模型判断找到的每一份词是不是这首歌的（2026-11-16 需求说明：「还有歌词现在也经常不对，让ai也介入到检验歌词找歌词环节吧」）。

线上 517 首实测（2026-11-16）：52 首曲库自带的词和外面找到的对不上，其中 41 首网页显示的是曲库那份，抽看大多是另一首歌的词
（鹿乃《DAYBREAK FRONTLINE》曲库里是中文歌「我还记得我们相遇在一年前」）。规则分不出谁对，判断交给模型。
用户 11-16 选了「自动换」：没亲自挑过的歌，AI 判出显示的是别的歌的词就自动换掉；一份对的都没有就不显示错词。
"""

from __future__ import annotations

import json
import time
import urllib.parse as U
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import music_lyrics_check as lc
from hakoniwa import music_media, nenrin, server
from hakoniwa.brain.llm import Config
from hakoniwa.seal import Sealer

from fakes import FakeNenrin
from test_music import PASSWORD, FakeGateway

SID = "so-dawn"
WRONG_ZH = ["我还记得我们相遇在一年前", "我还记得我们牵起手的一瞬间", "你说你会一直陪在我身边", "可是后来你走得那么远",
            "雨落下的时候我想起了你", "风吹过的时候我还在原地", "如果时间可以倒流", "我会不会再一次牵你的手"]
RIGHT_JA = ["「眠れないんだ」", "風もなく茹だりそうな夜に", "君はそう言って笑った", "夜明けまで走り続けて",
            "ふたりだけの最前線で", "まだ見ぬ朝を探してた", "誰も知らない場所へ", "手を伸ばした夏の終わり"]
OTHER_JA = ["午後9時半に", "遺伝子操作", "誰かが笑って", "知らない街で", "消えない夢を見る", "まだ終わらない", "夜が明けるまで", "歌い続ける"]
# 曲库自带的错词：另一首日文歌的（线上理芽《共犯者》曲库里是《ジュブナイル》的「午後9時半に」）。
# 曲库里是中文歌的那种，规则会当成译文去配（_pair_translation），这里用日文的，规则只能留着它。
LIB_JA = ["月の果てまで逃げ切ってやる", "君の細い手を導いて", "この空もやがて雨になる", "誰にも言えない秘密を",
          "抱えたままで笑っていた", "ふたりは共犯者", "夜明けの鐘が鳴るまで", "さよならは言わないで"]


def _lrc(lines: list[str], start: int = 10) -> str:
    return "\n".join(f"[00:{start + i * 5:02d}.00]{t}" for i, t in enumerate(lines))


class _Client:
    """只实现 resolve_lyrics 要用的两样：曲库自带的词、歌曲信息。"""

    def __init__(self, local: list[str] | None, title: str = "DAYBREAK FRONTLINE", artist: str = "鹿乃"):
        self.local, self.title, self.artist = local, title, artist

    async def lyrics(self, sid: str) -> dict:
        if not self.local:
            return {"synced": False, "lines": []}
        return {"synced": True, "lines": [{"t": 7000 + i * 5000, "text": t} for i, t in enumerate(self.local)]}

    async def song(self, sid: str) -> dict:
        return {"id": sid, "title": self.title, "artist": self.artist, "album": "one", "duration": 233}


def _ext(found: dict[str, list[str]], calls: list[str] | None = None):
    """假的外部来源：LRCLIB 按搜索词里含哪个关键字回哪份词（歌名、歌手照搜索词回，时长对得上）；网易云什么都没有。"""
    def handler(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        if req.url.host == "lrclib.net" and req.url.path == "/api/search":
            if calls is not None:
                calls.append(q.get("q", ""))
            for needle, (title, artist, lines) in found.items():
                if needle in q.get("q", ""):
                    return httpx.Response(200, json=[{"trackName": title, "artistName": artist, "duration": 233.0, "syncedLyrics": _lrc(lines)}])
            return httpx.Response(200, json=[])
        if req.url.host == "music.163.com":
            return httpx.Response(200, json={"result": {"songs": []}})
        return httpx.Response(404)
    return httpx.MockTransport(handler)


class _Model:
    """假的文字模型：按组里开头那句判断。replies 是一串函数（每次调用用下一个），拿到的是这次给模型看的全文，回 JSON。"""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.asks: list[dict] = []
        self.fail = False

    def handler(self, req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        self.asks.append(body)
        if self.fail:
            return httpx.Response(500, text="boom")
        ask = next(m["content"] for m in body["messages"] if m["role"] == "user")      # 提醒那次也按原来那份材料判
        reply = self.replies[min(len(self.asks), len(self.replies)) - 1](ask)
        content = reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": content},
                                                      "finish_reason": "stop"}], "usage": {"prompt_tokens": 100, "completion_tokens": 20}})


def _groups_in(ask: str) -> dict[str, str]:
    """从给模型看的全文里拿出每组的组号和正文第一句。"""
    out: dict[str, str] = {}
    for block in ask.split("【")[1:]:
        label = block[0]
        head = block.split("歌词正文：\n", 1)[1].split("\n", 1)[0]
        out[label] = head
    return out


def _judge_by_first_line(right: str, *, search: list[dict] | None = None):
    def reply(ask: str) -> dict:
        groups = _groups_in(ask)
        verdicts = {k: {"verdict": "this_song" if v.startswith(right) else "other_song", "why": "开头对得上" if v.startswith(right) else "是别的歌"}
                    for k, v in groups.items()}
        pick = next((k for k, v in verdicts.items() if v["verdict"] == "this_song"), None)
        return {"groups": verdicts, "pick": pick, "search": search or [], "note": ""}
    return reply


def _checker(model: _Model, interactive: bool = False) -> lc.Checker:
    cfg = Config(kind="openai", base_url="https://llm.test/v1", api_key="k", model_deep="deep-1", model_fast="fast-1", enabled=True)
    return lc.Checker(cfg, transport=httpx.MockTransport(model.handler), interactive=interactive)


async def _resolve(pool, client, transport, **kw):
    return await music_media.resolve_lyrics(pool, client, SID, media_transport=transport, **kw)


@pytest.fixture(autouse=True)
def _reset():
    music_media._CHECK_RETRY_AT.clear()
    music_media._UPGRADE_RETRY_AT.clear()
    yield
    music_media._CHECK_RETRY_AT.clear()


# ---------- 校验模型的回答 ----------

def test_parse_reply_only_trusts_known_groups_and_this_song_pick():
    text = "好的：" + json.dumps({"groups": {"A": {"verdict": "other_song", "why": "是另一首"}, "B": {"verdict": "this_song", "why": "x" * 200},
                                          "Z": {"verdict": "this_song"}},
                               "pick": "A", "search": [{"title": "t", "artist": "a"}], "note": "n"}, ensure_ascii=False)
    out = lc.parse_reply(text, ["A", "B", "C"])
    assert out["groups"]["A"]["verdict"] == "other_song" and out["groups"]["C"]["verdict"] == "unsure"
    assert "Z" not in out["groups"] and len(out["groups"]["B"]["why"]) <= lc.WHY_MAX
    assert out["pick"] is None, "推荐的必须是判成 this_song 的那组"
    assert out["search"] == [{"title": "t", "artist": "a"}], "尊重模型给的二次搜索建议，不再被硬规则清空"
    # 现有候选只有 TV Size / 残缺 / 无时间轴（不在 complete_labels 里）时，保留模型的二次搜索建议不强清
    partial = lc.parse_reply(
        json.dumps({"groups": {"A": {"verdict": "this_song", "why": "是 TV Size 残缺版"}}, "pick": "A",
                    "search": [{"title": "青春コンプレックス Full", "artist": "示例乐队"}], "note": "先用 TV 版，建议重搜完整版"}),
        ["A"], complete_labels=set(),
    )
    assert partial["pick"] == "A" and partial["search"] == [{"title": "青春コンプレックス Full", "artist": "示例乐队"}]
    # MAX_GROUPS 放宽并优先保留带时间轴的候选，不再按顺序硬截 8 组
    assert lc.MAX_GROUPS >= 12 and not hasattr(lc, "HEAD_LINES") and "30 字以内" not in lc.SYSTEM
    unsynced = [[{"source": "s", "synced": False, "lines": [{"text": f"line{i}"}]}] for i in range(15)]
    synced_late = [{"source": "netease", "synced": True, "lines": [{"t": (i + 1) * 20000, "text": f"s{i}"} for i in range(10)]}]
    picked_groups = lc._prioritize_groups(unsynced + [synced_late], 220.0)
    assert len(picked_groups) == lc.MAX_GROUPS and synced_late in picked_groups
    weird = lc.parse_reply(json.dumps({"groups": {"A": {"verdict": "maybe", "why": "?"}}, "pick": "A",
                                       "search": [{"title": "原曲", "artist": "原唱"}, {"title": "原曲", "artist": "原唱"}, {"title": "b"}, {"title": "c"}]}), ["A"])
    assert weird["groups"]["A"]["verdict"] == "unsure" and weird["pick"] is None
    assert weird["search"] == [{"title": "原曲", "artist": "原唱"}, {"title": "b", "artist": ""}], "最多两组、不重复"
    for bad in ("我觉得是这首", "{not json}", json.dumps({"groups": []}), json.dumps({"groups": {}})):
        with pytest.raises(lc.CheckError):
            lc.parse_reply(bad, ["A"])


def test_prompt_groups_same_text_and_shows_headers_sources_and_timing():
    a = {"source": "lddc", "synced": True, "match_title": "DAYBREAK FRONTLINE", "match_artist": "鹿乃",
         "lines": [{"t": 0, "text": "DAYBREAK FRONTLINE - 鹿乃 (かの)"}, {"t": 900, "text": "词：Orangestar"}] + [{"t": 5000 + i * 5000, "text": t} for i, t in enumerate(RIGHT_JA)]}
    b = {"source": "netease", "synced": True, "lines": [{"t": 5000 + i * 5000, "text": t, "sub": f"译{i}"} for i, t in enumerate(RIGHT_JA)]}
    c = {"source": "navidrome", "synced": True, "lines": [{"t": 7000 + i * 5000, "text": t} for i, t in enumerate(WRONG_ZH)]}
    groups = lc.group_docs([a, b, c], music_media._same_lyrics)
    assert [len(g) for g in groups] == [2, 1], "文字一样的归一组"
    ask = lc.build_prompt({"title": "DAYBREAK FRONTLINE", "artist": "鹿乃", "album": "one", "duration": 233}, groups, "", music_media.SOURCE_NAMES)
    assert "【A】" in ask and "【B】" in ask and "【C】" not in ask
    assert "DAYBREAK FRONTLINE - 鹿乃 (かの)" in ask, "开头的「歌名 - 歌手」行是证据，要给模型看"
    assert "LDDC" in ask and "网易云" in ask and "曲库自带" in ask and "时长 233 秒" in ask and "带中文译文" in ask
    assert lc.candidates_key(groups) == lc.candidates_key(lc.group_docs([c, b, a], music_media._same_lyrics))


# ---------- 自动择优里的核对 ----------

@pytest.mark.asyncio(loop_scope="session")
async def test_library_lyrics_of_another_song_are_replaced_after_model_check(pool, clean):
    """曲库自带的是另一首歌的中文词、外面找到的是日文原词：规则只能留曲库那份；模型判曲库那份是别的歌后换成外面的，
    判断记下来，之后从缓存取（不带核对器）也不退回曲库那份，也不再问模型。"""
    tr = _ext({"DAYBREAK": ("DAYBREAK FRONTLINE", "鹿乃", RIGHT_JA)})
    client = _Client(LIB_JA)
    before = await _resolve(pool, client, tr, want_check=True)
    assert before["lines"][0]["text"] == LIB_JA[0], "没核对前：规则分不出，留着曲库那份"
    assert before.get("checking") is True, "还没核对过：告诉调用方去后台核对"

    model = _Model(_judge_by_first_line("「眠れない"))
    trace: dict = {}
    after = await _resolve(pool, client, tr, recheck=True, checker=_checker(model), trace=trace)
    assert [ln["text"] for ln in after["lines"]] == RIGHT_JA and "checking" not in after
    assert len(model.asks) == 1 and trace["check"]["removed"] == 1 and trace["check"]["reused"] is False
    ask = model.asks[0]["messages"][-1]["content"]
    assert LIB_JA[0] in ask and RIGHT_JA[0] in ask and "DAYBREAK FRONTLINE" in ask
    async with pool.acquire() as c:
        row = await c.fetchrow("SELECT cands_key, model FROM music_lyrics_check WHERE song_id=$1", SID)
        purpose = await c.fetchval("SELECT purpose FROM model_calls ORDER BY id DESC LIMIT 1")
    assert row and row["model"] == "deep-1"
    assert purpose in (None, lc.PURPOSE_AUTO)

    again = await _resolve(pool, client, tr, want_check=True)
    assert [ln["text"] for ln in again["lines"]] == RIGHT_JA and "checking" not in again, "判过了：缓存命中时照判断来，不再要求核对"
    recheck = await _resolve(pool, client, tr, recheck=True, checker=_checker(model))
    assert [ln["text"] for ln in recheck["lines"]] == RIGHT_JA and len(model.asks) == 1, "候选没变：沿用上次的判断，不再问模型"


@pytest.mark.asyncio(loop_scope="session")
async def test_external_lyrics_of_another_song_are_dropped_and_model_search_finds_the_right_one(pool, clean):
    """外面只找到一份别的歌的词（线上：理芽《ジュブナイル》配成了《共犯者》的词）：模型判它不对，给出该搜的歌名歌手；
    按它再查一轮找到对的，第二次判断推荐它。"""
    calls: list[str] = []
    tr = _ext({"DAYBREAK FRONTLINE 鹿乃": ("DAYBREAK FRONTLINE", "鹿乃", OTHER_JA), "Orangestar": ("DAYBREAK FRONTLINE", "Orangestar", RIGHT_JA)}, calls)
    first = _judge_by_first_line("「眠れない", search=[{"title": "DAYBREAK FRONTLINE", "artist": "Orangestar"}])
    model = _Model(first, _judge_by_first_line("「眠れない"))
    out = await _resolve(pool, _Client(None), tr, recheck=True, checker=_checker(model))
    assert [ln["text"] for ln in out["lines"]] == RIGHT_JA
    assert len(model.asks) == 2 and any("Orangestar" in q for q in calls)
    assert OTHER_JA[0] not in json.dumps(out, ensure_ascii=False)

    # 之后重查：候选没变，不再问模型，但照样按它给的歌名歌手再查一轮，用上它判过的那份
    n = len(calls)
    again = await _resolve(pool, _Client(None), tr, recheck=True, checker=_checker(model))
    assert [ln["text"] for ln in again["lines"]] == RIGHT_JA and len(model.asks) == 2 and any("Orangestar" in q for q in calls[n:])


@pytest.mark.asyncio(loop_scope="session")
async def test_nothing_found_asks_model_what_to_search_once(pool, clean):
    """各来源一份都没找到（线上 35 首是这样，有的是歌名写法不一样）：也问模型该换什么歌名歌手去搜；按它找到的再判一次。
    之后放这首不再要求核对，也不再问模型。"""
    calls: list[str] = []
    tr = _ext({"Orangestar": ("DAYBREAK FRONTLINE", "Orangestar", RIGHT_JA)}, calls)
    model = _Model(_judge_by_first_line("「眠れない", search=[{"title": "DAYBREAK FRONTLINE", "artist": "Orangestar"}]),
                   _judge_by_first_line("「眠れない"))
    miss = await _resolve(pool, _Client(None), tr, want_check=True)
    assert miss["lines"] == [] and miss.get("checking") is True
    out = await _resolve(pool, _Client(None), tr, recheck=True, checker=_checker(model))
    assert [ln["text"] for ln in out["lines"]] == RIGHT_JA and len(model.asks) == 2
    assert "一份词都没找到" in model.asks[0]["messages"][-1]["content"]
    later = await _resolve(pool, _Client(None), tr, want_check=True)
    assert [ln["text"] for ln in later["lines"]] == RIGHT_JA and "checking" not in later and len(model.asks) == 2


@pytest.mark.asyncio(loop_scope="session")
async def test_nothing_right_shows_no_lyrics_with_a_note_instead_of_wrong_ones(pool, clean):
    """一份对的都没有（曲库的和外面的都是别的歌）：不显示错词，说一句为什么。"""
    tr = _ext({"DAYBREAK": ("DAYBREAK FRONTLINE", "鹿乃", OTHER_JA)})
    model = _Model(_judge_by_first_line("「眠れない"))
    out = await _resolve(pool, _Client(LIB_JA), tr, recheck=True, checker=_checker(model))
    assert out["lines"] == [] and "AI 核对" in out["note"]
    cached = await _resolve(pool, _Client(LIB_JA), tr)
    assert cached["lines"] == [] and "AI 核对" in cached["note"], "之后从缓存取也不退回曲库的错词"


@pytest.mark.asyncio(loop_scope="session")
async def test_library_translation_still_pairs_as_original_plus_translation(pool, clean):
    """曲库那份被判成这首的中文译文（不是别的歌）：照 「换成原文加译文」配起来，不当错词扔掉。"""
    def reply(ask: str) -> dict:
        groups = _groups_in(ask)
        v = {k: {"verdict": "this_song" if h.startswith("「眠れない") else "translation", "why": ""} for k, h in groups.items()}
        return {"groups": v, "pick": next(k for k, x in v.items() if x["verdict"] == "this_song"), "search": [], "note": ""}
    tr = _ext({"DAYBREAK": ("DAYBREAK FRONTLINE", "鹿乃", RIGHT_JA)})
    out = await _resolve(pool, _Client(WRONG_ZH), tr, recheck=True, checker=_checker(_Model(reply)))
    sung = [ln for ln in out["lines"] if ln.get("text")]
    assert [ln["text"] for ln in sung] == RIGHT_JA and [ln.get("sub") for ln in sung] == WRONG_ZH


@pytest.mark.asyncio(loop_scope="session")
async def test_model_failure_falls_back_to_rules_and_waits_before_retrying(pool, clean):
    tr = _ext({"DAYBREAK": ("DAYBREAK FRONTLINE", "鹿乃", RIGHT_JA)})
    model = _Model(_judge_by_first_line("「眠れない"))
    model.fail = True
    trace: dict = {}
    out = await _resolve(pool, _Client(LIB_JA), tr, recheck=True, checker=_checker(model), trace=trace)
    assert out["lines"][0]["text"] == LIB_JA[0] and "check_error" in trace, "模型没接上：照原来的规则，不挡歌词"
    n = len(model.asks)
    later = await _resolve(pool, _Client(LIB_JA), tr, want_check=True)
    assert "checking" not in later, "刚失败过：过一会儿再试，不每次放都去问"
    await _resolve(pool, _Client(LIB_JA), tr, recheck=True, checker=_checker(model))
    assert len(model.asks) == n


@pytest.mark.asyncio(loop_scope="session")
async def test_user_choice_is_never_touched_by_the_check(pool, clean):
    """「我自己挑就行」：他挑过的（source=user）不经核对，模型不推翻。"""
    mine = [{"t": 1000 + i * 1000, "text": t} for i, t in enumerate(WRONG_ZH)]
    now = datetime.now(timezone.utc)
    async with pool.acquire() as c:
        await c.execute("""INSERT INTO music_lyrics_cache(song_id, synced, lines, source, note, checked_at, expires_at, fmt)
                           VALUES ($1, true, $2, 'user', '', $3, $4, $5)""", SID, mine, now, now + timedelta(days=365), music_media.LYRICS_FMT)
    model = _Model(_judge_by_first_line("「眠れない"))
    tr = _ext({"DAYBREAK": ("DAYBREAK FRONTLINE", "鹿乃", RIGHT_JA)})
    out = await _resolve(pool, _Client(LIB_JA), tr, recheck=True, checker=_checker(model), want_check=True)
    assert out["source"] == "user" and out["lines"] == mine and not model.asks and "checking" not in out


# ---------- 网页：放歌时后台核对、「换一份歌词」里标出 AI 的判断 ----------

async def _enable_llm(pool, settings) -> None:
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        for k, v in {"llm.kind": "openai", "llm.base_url": "https://llm.test/v1", "llm.api_key": sealer.seal("k"),
                     "llm.model_deep": "deep-1", "llm.enabled": "true"}.items():
            await c.execute("INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 't') ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value", k, v)


@pytest.mark.asyncio(loop_scope="session")
async def test_web_checks_in_background_and_marks_candidates(pool, clean, settings, monkeypatch):
    await _enable_llm(pool, settings)
    gw = FakeGateway()
    orig = gw.handler

    def gw_handler(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        method = req.url.path.rsplit("/", 1)[-1]
        if method == "getLyricsBySongId" and q.get("id") == SID:
            return gw.ok(lyricsList={"structuredLyrics": [{"synced": True, "line": [{"start": 7000 + i * 5000, "value": t} for i, t in enumerate(LIB_JA)]}]})
        if method == "getSong" and q.get("id") == SID:
            return gw.ok(song={"id": SID, "title": "DAYBREAK FRONTLINE", "artist": "鹿乃", "album": "one", "albumId": "al-one", "duration": 233})
        return orig(req)

    model = _Model(_judge_by_first_line("「眠れない"))
    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(gw_handler), raising=False)
    monkeypatch.setattr(server.state, "music_media_transport", _ext({"Someone": ("DAYBREAK FRONTLINE", "Someone", OTHER_JA),
                                                                       "DAYBREAK": ("DAYBREAK FRONTLINE", "鹿乃", RIGHT_JA)}), raising=False)
    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(model.handler), raising=False)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    h = {"Origin": settings.origin}
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True, "navidrome_db": ""})), client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/music/config", json={"user": "chaoyi", "password": PASSWORD}, headers=h)
        first = tc.get(f"/api/music/lyrics/{SID}").json()
        assert first["lines"][0]["text"] == LIB_JA[0] and first["checking"] is True, "先照原样给，不让他等模型"
        shown = first
        for _ in range(100):           # 后台那一轮在服务自己的线程里跑：网页隔一会儿再取
            time.sleep(0.1)
            shown = tc.get(f"/api/music/lyrics/{SID}").json()
            if shown["lines"][0]["text"] != LIB_JA[0]:
                break
        assert [ln["text"] for ln in shown["lines"]] == RIGHT_JA and "checking" not in shown, "后台核对完：网页再取就是对的那份"

        listed = tc.get(f"/api/music/lyrics/{SID}/candidates").json()["candidates"]
        n = len(model.asks)
        checked = tc.post(f"/api/music/lyrics/{SID}/candidates/check", json={}, headers=h).json()
        assert checked["checked"] is True and len(model.asks) == n, "这几份自动核对时判过了：照用，不再问"
        by_src = {c["source"]: checked["verdicts"][c["id"]] for c in listed}
        assert by_src["navidrome"]["verdict"] == "other_song" and by_src["navidrome"]["name"] == "像是别的歌"
        assert by_src["lrclib"]["verdict"] == "this_song" and checked["pick"] == next(c["id"] for c in listed if c["source"] == "lrclib")

        # 改了搜索词找到新的一份：没判过，这次问模型（他在等，算亲自发起）
        tc.get(f"/api/music/lyrics/{SID}/candidates", params={"title": "DAYBREAK FRONTLINE", "artist": "Someone"})
        assert tc.post(f"/api/music/lyrics/{SID}/candidates/check", json={}, headers=h).json()["checked"] is True
        async with pool.acquire() as c:
            rows = await c.fetch("SELECT purpose, interactive FROM model_calls ORDER BY id")
        assert [(r["purpose"], r["interactive"]) for r in rows] == [(lc.PURPOSE_AUTO, False)] + [(lc.PURPOSE_PICK, True)] * (len(rows) - 1)

    js = (Path(server.__file__).parent / "static/space/music-parts.js").read_text(encoding="utf-8")
    assert "candidates/check" in js and "AI 推荐" in js and "watchLyricsCheck" in js


def test_parse_reply_tolerates_fences_and_braces_in_text():
    raw = '先说一句{随口}\n```json\n{"groups": {"A": {"verdict": "this_song", "why": "标题行{对}得上"}}, "pick": "A", "search": [], "note": ""}\n```'
    out = lc.parse_reply(raw, ["A"])
    assert out["pick"] == "A" and out["groups"]["A"]["why"] == "标题行{对}得上"


@pytest.mark.asyncio(loop_scope="session")
async def test_ask_model_reminds_once_when_reply_is_not_json(pool, clean):
    model = _Model(lambda ask: "我觉得是这首", _judge_by_first_line("「眠れない"))
    tr = _ext({"DAYBREAK": ("DAYBREAK FRONTLINE", "鹿乃", RIGHT_JA)})
    out = await _resolve(pool, _Client(LIB_JA), tr, recheck=True, checker=_checker(model))
    assert [ln["text"] for ln in out["lines"]] == RIGHT_JA and len(model.asks) == 2
    assert model.asks[1]["messages"][-1]["content"].startswith("只回")
