"""歌词核对：模型判断找到的每一份词是不是这首歌的（2026-11-16 需求：「还有歌词现在也经常不对，让ai也介入到检验歌词找歌词环节吧」）。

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
                    "search": [{"title": "青春コンプレックス Full", "artist": "結束バンド"}], "note": "先用 TV 版，建议重搜完整版"}),
        ["A"], complete_labels=set(),
    )
    assert partial["pick"] == "A" and partial["search"] == [{"title": "青春コンプレックス Full", "artist": "結束バンド"}]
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
    """曲库那份被判成这首的中文译文（不是别的歌）：照 ref「换成原文加译文」配起来，不当错词扔掉。"""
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
    """ref「我自己挑就行」：他挑过的（source=user）不经核对，模型不推翻。"""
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
        tc.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=h)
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


@pytest.mark.asyncio(loop_scope="session")
async def test_title_clean_keeps_raw_title_for_live_cover_exact_match(pool, clean):
    """回归（2026-11-28，花譜《銀河 at I SCREAM LIVE (Cover)》）：
    首次取词未清洗标题时命中网易云原样收录的现场翻唱词；后台 AI 核对触发标题清洗成《銀河 (Cover)》后，
    必须保留 raw_title 参与搜索与匹配，不能把刚刚还对的歌词弄丢或误标成纯音乐。"""
    live_title = "銀河 at I SCREAM LIVE (Cover)"
    live_lines = [
        "めぐりめぐる銀河のような 果てないセンチロマンス",
        "月の影からささやくようにうたおう",
        "シティライトうつす鏡のよう 星のそらに君をさがした",
        "あの日見上げた夜空の色",
        "今も胸の奥で光っている",
        "言葉にならない想いを乗せて",
    ]
    searches: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        if req.url.host == "music.163.com" and req.url.path == "/api/cloudsearch/pc":
            s = q.get("s", "")
            searches.append(s)
            if "I SCREAM LIVE" in s:
                return httpx.Response(200, json={"result": {"songs": [
                    {"id": 9001, "name": live_title, "ar": [{"name": "花譜"}], "dt": 266_000},
                ]}})
            return httpx.Response(200, json={"result": {"songs": []}})
        if req.url.host == "music.163.com" and req.url.path == "/api/song/lyric":
            return httpx.Response(200, json={"lrc": {"lyric": _lrc(live_lines)}})
        if req.url.host == "lrclib.net":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    class _LiveClient(_Client):
        async def song(self, sid: str) -> dict:
            return {"id": sid, "title": live_title, "artist": "花譜", "album": "I SCREAM LIVE", "duration": 266}

    def llm_reply(ask: str) -> dict:
        if ask.startswith("标题："):
            return {"title": "銀河", "performer": "花譜", "original_artist": "", "cover": True}
        assert f'"原标题": "{live_title}"' in ask
        return _judge_by_first_line("めぐりめぐる銀河")(ask)

    tr = httpx.MockTransport(handler)
    client = _LiveClient(None, title=live_title, artist="花譜")
    first = await _resolve(pool, client, tr, want_check=True)
    assert [ln["text"] for ln in first["lines"]] == live_lines and first.get("checking") is True

    model = _Model(llm_reply, llm_reply)
    after = await _resolve(pool, client, tr, recheck=True, checker=_checker(model))
    assert [ln["text"] for ln in after["lines"]] == live_lines
    assert after.get("note") != music_media.PURE_INSTRUMENTAL_NOTE
    assert any("I SCREAM LIVE" in s for s in searches)

    # 标题清洗缓存落地后，「换一份歌词」同样能列出原样收录的现场词
    listed = await music_media.lyric_candidates(pool, client, SID, media_transport=tr)
    assert any(c["source"] == "netease" and c["title"] == live_title for c in listed["candidates"])


@pytest.mark.asyncio(loop_scope="session")
async def test_recheck_preserves_cached_lyrics_on_miss_and_avoids_false_instrumental_note(pool, clean):
    """后台核对遇到上游临时空返回时，必须把当前自动缓存词一并交给模型核对：
    判对或模型失败都保留原词不清空；判错才删掉。未找到歌词且模型只说「没有歌词」时，绝不误标「纯音乐，无歌词」。"""
    now = datetime.now(timezone.utc)
    cached_lines = [{"t": 10000 + i * 5000, "text": t} for i, t in enumerate(RIGHT_JA)]
    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO music_lyrics_cache(song_id, synced, lines, source, note, checked_at, expires_at, fmt)
               VALUES ($1, true, $2, 'netease', '', $3, $4, $5)""",
            SID, cached_lines, now, now + timedelta(days=30), music_media.LYRICS_FMT,
        )
    empty_tr = _ext({})

    # 1) 上游全空但已有正确缓存：模型看到缓存词判 this_song → 保留，不清空
    keep_model = _Model(_judge_by_first_line("「眠れない"))
    kept = await _resolve(pool, _Client(None), empty_tr, recheck=True, checker=_checker(keep_model))
    assert [ln["text"] for ln in kept["lines"]] == RIGHT_JA

    # 2) 缓存里是错词、上游也全空：模型判 other_song → 照常剔除并给 AI 核对说明，不误标纯音乐
    async with pool.acquire() as c:
        await c.execute("DELETE FROM music_lyrics_check WHERE song_id=$1", SID)
        await c.execute(
            "UPDATE music_lyrics_cache SET lines=$2 WHERE song_id=$1",
            SID, [{"t": 10000 + i * 5000, "text": t} for i, t in enumerate(OTHER_JA)],
        )
    drop_model = _Model(lambda ask: {
        "groups": {k: {"verdict": "other_song", "why": "是别的歌"} for k in _groups_in(ask)},
        "pick": None, "search": [], "note": "当前候选都不是这首歌，暂无歌词",
    })
    dropped = await _resolve(pool, _Client(None), empty_tr, recheck=True, checker=_checker(drop_model))
    assert dropped["lines"] == [] and dropped.get("note") == music_media.CHECK_NONE_NOTE

    # 3) 完全没找到词：模型只写「没有歌词」或给出二次搜索建议时不标纯音乐；明确说是纯音乐且不给 search 才标
    async with pool.acquire() as c:
        await c.execute("DELETE FROM music_lyrics_check WHERE song_id=$1", SID)
        await c.execute("DELETE FROM music_lyrics_cache WHERE song_id=$1", SID)
    no_hit_model = _Model(lambda _ask: {"groups": {}, "pick": None, "search": [], "note": "各来源均没有歌词，暂未找到"})
    no_hit = await _resolve(pool, _Client(None), empty_tr, recheck=True, checker=_checker(no_hit_model))
    assert no_hit["lines"] == [] and no_hit.get("note", "") != music_media.PURE_INSTRUMENTAL_NOTE

    async with pool.acquire() as c:
        await c.execute("DELETE FROM music_lyrics_check WHERE song_id=$1", SID)
        await c.execute("DELETE FROM music_lyrics_cache WHERE song_id=$1", SID)
    inst_model = _Model(lambda _ask: {"groups": {}, "pick": None, "search": [], "note": "这首是纯音乐伴奏，没有唱词"})
    inst = await _resolve(pool, _Client(None), empty_tr, recheck=True, checker=_checker(inst_model))
    assert inst["lines"] == [] and inst.get("note") == music_media.PURE_INSTRUMENTAL_NOTE


@pytest.mark.asyncio(loop_scope="session")
async def test_instrumental_title_short_circuits_without_fetching_vocal_lyrics(pool, clean):
    """回归（2026-11-28）：标明 Instrumental / オリジナル・カラオケ 的伴奏曲直接判纯音乐，不拉人声歌词、不触发 AI。"""
    calls: list[str] = []
    tr = _ext({"キズナヒトツ": ("キズナヒトツ", "山本希望", RIGHT_JA)}, calls)
    for title in ("キズナヒトツ (Instrumental)", "アタシポンコツアンドロイド (オリジナル・カラオケ)"):
        async with pool.acquire() as c:
            await c.execute("DELETE FROM music_lyrics_cache WHERE song_id=$1", SID)
            await c.execute("DELETE FROM music_lyrics_check WHERE song_id=$1", SID)
        out = await _resolve(pool, _Client(None, title=title, artist="山本希望"), tr, want_check=True)
        assert out["lines"] == [] and out.get("note") == music_media.PURE_INSTRUMENTAL_NOTE
        assert "checking" not in out and not calls
        # 命中缓存后也不应触发后台 AI 核对
        cached = await _resolve(pool, _Client(None, title=title, artist="山本希望"), tr, want_check=True)
        assert cached["lines"] == [] and cached.get("note") == music_media.PURE_INSTRUMENTAL_NOTE
        assert "checking" not in cached


@pytest.mark.asyncio(loop_scope="session")
async def test_multi_source_strict_consensus_skips_ai_hallucination(pool, clean):
    """回归（2026-11-28，サターン）：两个以上独立来源均歌名+歌手+时长严格命中且词一致、无冲突时，
    直接采信共识并写入 consensus 记录，不交 AI 盲猜，避免幻觉把真词判错。"""
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "music.163.com" and req.url.path == "/api/cloudsearch/pc":
            return httpx.Response(200, json={"result": {"songs": [
                {"id": 1325356411, "name": "サターン", "ar": [{"name": "ずっと真夜中でいいのに。"}], "dt": 250_000},
            ]}})
        if req.url.host == "music.163.com" and req.url.path == "/api/song/lyric":
            return httpx.Response(200, json={"lrc": {"lyric": _lrc(RIGHT_JA)}})
        if req.url.host == "lrclib.net" and req.url.path == "/api/search":
            return httpx.Response(200, json=[
                {"trackName": "サターン", "artistName": "ZUTOMAYO", "duration": 250.0, "syncedLyrics": _lrc(RIGHT_JA)},
            ])
        return httpx.Response(404)

    class _ZutoClient(_Client):
        async def song(self, sid: str) -> dict:
            return {"id": sid, "title": "サターン", "artist": "ずっと真夜中でいいのに。", "album": "正しい偽りからの起床", "duration": 250}

    # 故意放一个会把真词判错的“抽风模型”：多源严格一致时根本不该调用它
    hallucinating = _Model(lambda ask: {"groups": {k: {"verdict": "other_song", "why": "幻觉"} for k in _groups_in(ask)}, "pick": None, "search": [], "note": ""})
    tr = httpx.MockTransport(handler)
    client = _ZutoClient(None)
    first = await _resolve(pool, client, tr, want_check=True)
    assert [ln["text"] for ln in first["lines"]] == RIGHT_JA
    assert "checking" not in first, "两源严格一致，直接信任不再发 checking"

    rechecked = await _resolve(pool, client, tr, recheck=True, checker=_checker(hallucinating))
    assert [ln["text"] for ln in rechecked["lines"]] == RIGHT_JA and not hallucinating.asks
    async with pool.acquire() as c:
        model_saved = await c.fetchval("SELECT model FROM music_lyrics_check WHERE song_id=$1", SID)
    assert model_saved == "consensus"


def test_artist_match_supports_cv_parentheses_and_blocks_short_artistless_matches():
    """括号内声优名与常见日英艺名能对上；歌手完全不匹配时，短重名歌即便时长差 ≤ 2 秒也拒绝。"""
    assert music_media.artists_match("山口愛", "こころメッセージ", "滝本ひふみ (CV:山口愛)")
    assert music_media.artists_match("田所あずさ", "Precious Grain", "最上静香( CV.田所あずさ)")
    assert music_media.artists_match("ずっと真夜中でいいのに。", "サターン", "ZUTOMAYO")
    # 歌手完全不匹配 + 极短歌名：拒绝
    short_ja = {"title": "夜空", "artist": "花譜", "duration": 200}
    short_en = {"title": "One", "artist": "Someone", "duration": 200}
    assert music_media.compatible_lyric_candidate(short_ja, "夜空", "別の人", 200.5)[0] is False
    assert music_media.compatible_lyric_candidate(short_en, "One", "Other", 200.5)[0] is False
    # 歌手匹配时短歌名照常通过
    assert music_media.compatible_lyric_candidate(short_ja, "夜空", "KAF", 200.5)[0] is True


def test_live_cover_queries_preserve_exact_raw_and_add_short_title_artist_recall():
    """现场翻唱既保留完整原标题精确查询，也补上规范化短歌名+歌手召回，不被截断丢弃。"""
    cleaned_track = {
        "id": "EXKzFag8BFurwpsmf4ZNh2",
        "title": "銀河 (Cover)",
        "raw_title": "銀河 at I SCREAM LIVE (Cover)",
        "artist": "花譜",
        "album": "I SCREAM LIVE",
        "duration": 266.45,
    }
    q_cleaned = music_media.lyric_queries(cleaned_track)
    assert "銀河 at I SCREAM LIVE (Cover) 花譜" in q_cleaned
    assert "銀河 花譜" in q_cleaned
    assert q_cleaned.index("銀河 at I SCREAM LIVE (Cover) 花譜") < 4
    assert q_cleaned.index("銀河 花譜") < 4

    # 未经过标题清洗、直接拿原始长标题查词时，同样要能抽出短歌名「銀河」+ 歌手「花譜」
    raw_only_track = {
        "id": "EXKzFag8BFurwpsmf4ZNh2",
        "title": "銀河 at I SCREAM LIVE (Cover)",
        "artist": "花譜",
        "album": "I SCREAM LIVE",
        "duration": 266.45,
    }
    q_raw = music_media.lyric_queries(raw_only_track)
    assert "銀河 at I SCREAM LIVE (Cover) 花譜" in q_raw
    assert "銀河 花譜" in q_raw
    assert music_media.extract_title_info("銀河 at I SCREAM LIVE (Cover)")[0] == "銀河"
    assert music_media.extract_title_info("今夜がおわらない at I SCREAM LIVE (Cover)")[0] == "今夜がおわらない"


@pytest.mark.asyncio(loop_scope="session")
async def test_live_cover_short_title_recall_disambiguates_same_recording_over_wrong_versions(pool, clean, settings, monkeypatch):
    """通过真实听歌接口回归花譜《銀河 at I SCREAM LIVE (Cover)》与《今夜がおわらない at I SCREAM LIVE (Cover)》：
    1) 完整原标题无直接结果时，经「銀河 花譜」短标题召回，靠可验证同场次/专辑证据命中同版，不被时长更近的录音室/不同现场/伴奏/无证据短名抢占；
    2) 《今夜がおわらない at I SCREAM LIVE (Cover)》可优先命中同场次现场版。"""
    sid_ginga = "EXKzFag8BFurwpsmf4ZNh2"
    sid_konya = "UiZ6CwgfGlAv6WwpotUEjs"
    songs = {
        sid_ginga: {
            "id": sid_ginga, "title": "銀河 at I SCREAM LIVE (Cover)", "artist": "花譜",
            "album": "I SCREAM LIVE", "albumId": "al-isl", "duration": 266.45,
        },
        sid_konya: {
            "id": sid_konya, "title": "今夜がおわらない at I SCREAM LIVE (Cover)", "artist": "花譜",
            "album": "I SCREAM LIVE", "albumId": "al-isl", "duration": 261.82,
        },
    }
    gw = FakeGateway()
    orig_gw = gw.handler

    def gw_handler(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        method = req.url.path.rsplit("/", 1)[-1]
        if method == "getLyricsBySongId":
            return gw.ok(lyricsList={"structuredLyrics": []})
        if method == "getSong" and q.get("id") in songs:
            return gw.ok(song=songs[q["id"]])
        return orig_gw(req)

    ginga_live_lines = [f"銀河I_SCREAM现场第{i + 1}句" for i in range(8)]
    ginga_studio_lines = [f"銀河录音室版第{i + 1}句" for i in range(8)]
    ginga_other_live_lines = [f"銀河二场现场第{i + 1}句" for i in range(8)]
    ginga_bare_lines = [f"銀河无专辑短名第{i + 1}句" for i in range(8)]
    ginga_orig_lines = [f"銀河原唱版第{i + 1}句" for i in range(8)]
    konya_live_lines = [f"今夜がおわらない现场第{i + 1}句" for i in range(8)]
    lyrics_by_id = {
        "2084313863": _lrc(ginga_live_lines),
        "900001": _lrc(ginga_studio_lines),
        "900002": _lrc(ginga_other_live_lines),
        "900003": _lrc(ginga_bare_lines),
        "900004": _lrc(ginga_orig_lines),
        "900005": _lrc(["伴奏不应命中"] * 6),
        "2084312318": _lrc(konya_live_lines),
    }
    searches: list[str] = []

    def ext(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        if req.url.host == "music.163.com" and req.url.path == "/api/cloudsearch/pc":
            s = q.get("s", "")
            searches.append(s)
            # 模拟：长标题未搜到，仅「銀河 花譜」短标题召回多种版本，必须用同现场证据消歧
            if s == "銀河 花譜":
                return httpx.Response(200, json={"result": {"songs": [
                    {"id": 900001, "name": "銀河", "ar": [{"name": "花譜"}], "al": {"name": "魔法"}, "dt": 266_440},
                    {"id": 900002, "name": "銀河", "ar": [{"name": "花譜"}], "al": {"name": "I SCREAM LIVE 2"}, "dt": 266_440},
                    {"id": 900005, "name": "銀河 (Off Vocal)", "ar": [{"name": "花譜"}], "al": {"name": "I SCREAM LIVE"}, "dt": 266_450},
                    {"id": 900004, "name": "銀河", "ar": [{"name": "ORESAMA"}], "al": {"name": "Hi-Fi POPS"}, "dt": 266_450},
                    {"id": 900003, "name": "銀河", "ar": [{"name": "花譜"}], "al": {"name": ""}, "dt": 266_450},
                    {"id": 2084313863, "name": "銀河", "ar": [{"name": "花譜"}], "al": {"name": "I SCREAM LIVE"}, "dt": 266_200},
                ]}})
            if "今夜がおわらない" in s and "I SCREAM LIVE" in s:
                return httpx.Response(200, json={"result": {"songs": [
                    {"id": 2084312318, "name": "今夜がおわらない at I SCREAM LIVE (Cover)", "ar": [{"name": "花譜"}], "al": {"name": "I SCREAM LIVE"}, "dt": 261_800},
                ]}})
            return httpx.Response(200, json={"result": {"songs": []}})
        if req.url.host == "music.163.com" and req.url.path == "/api/song/lyric":
            lrc = lyrics_by_id.get(str(q.get("id") or ""))
            return httpx.Response(200, json={"lrc": {"lyric": lrc}} if lrc else {})
        if req.url.host == "lrclib.net":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(gw_handler), raising=False)
    monkeypatch.setattr(server.state, "music_media_transport", httpx.MockTransport(ext), raising=False)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True, "navidrome_db": ""})), client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers={"Origin": settings.origin})
        g_res = tc.get(f"/api/music/lyrics/{sid_ginga}").json()
        assert g_res["synced"] is True and g_res["source"] == "netease"
        assert [ln["text"] for ln in g_res["lines"]] == ginga_live_lines, "短名召回必须靠同现场证据命中 I SCREAM LIVE，而非时长更近的录音室/不同现场/无证据短名"
        assert "銀河 at I SCREAM LIVE (Cover) 花譜" in searches and "銀河 花譜" in searches

        k_res = tc.get(f"/api/music/lyrics/{sid_konya}").json()
        assert k_res["synced"] is True and k_res["source"] == "netease"
        assert [ln["text"] for ln in k_res["lines"]] == konya_live_lines


@pytest.mark.asyncio(loop_scope="session")
async def test_live_cover_without_same_recording_blocks_auto_attach_and_offers_distinct_manual_candidates(pool, clean, settings, monkeypatch):
    """目标现场版不存在时：
    1) 其他歌手同名/同歌手录音室/不同现场/伴奏/无同版证据短名均不自动挂，且不误报纯音乐；
    2) 即使后台 AI 建议短名重搜，也不得绕过现场同版校验把错版自动挂上；
    3) 「换一份歌词」列出明确区分的原唱/疑似/其他版本供手选，手选与时间轴校准在 refresh 后仍受保护；
    4) 已有已验证缓存不被错版或空查覆盖。"""
    sid_ginga = "EXKzFag8BFurwpsmf4ZNh2"
    song_meta = {
        "id": sid_ginga, "title": "銀河 at I SCREAM LIVE (Cover)", "artist": "花譜",
        "album": "I SCREAM LIVE", "albumId": "al-isl", "duration": 266.45,
    }
    gw = FakeGateway()
    orig_gw = gw.handler

    def gw_handler(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        method = req.url.path.rsplit("/", 1)[-1]
        if method == "getLyricsBySongId":
            return gw.ok(lyricsList={"structuredLyrics": []})
        if method == "getSong" and q.get("id") == sid_ginga:
            return gw.ok(song=song_meta)
        return orig_gw(req)

    studio_lines = [f"花譜录音室第{i + 1}句" for i in range(8)]
    other_live_lines = [f"花譜CANDY现场第{i + 1}句" for i in range(8)]
    bare_lines = [f"花譜缺证据短名第{i + 1}句" for i in range(8)]
    orig_lines = [f"ORESAMA原唱第{i + 1}句" for i in range(8)]
    lyrics_by_id = {
        "910001": _lrc(studio_lines),
        "910002": _lrc(other_live_lines),
        "910003": _lrc(bare_lines),
        "910004": _lrc(orig_lines),
        "910005": _lrc(["伴奏不应出现"] * 6),
    }

    def ext(req: httpx.Request) -> httpx.Response:
        q = dict(U.parse_qsl(req.url.query.decode()))
        if req.url.host == "music.163.com" and req.url.path == "/api/cloudsearch/pc":
            if "銀河" in q.get("s", ""):
                return httpx.Response(200, json={"result": {"songs": [
                    {"id": 910001, "name": "銀河", "ar": [{"name": "花譜"}], "al": {"name": "魔法"}, "dt": 266_400},
                    {"id": 910002, "name": "銀河 at CANDY LIVE (Cover)", "ar": [{"name": "花譜"}], "al": {"name": "CANDY LIVE"}, "dt": 266_400},
                    {"id": 910003, "name": "銀河", "ar": [{"name": "花譜"}], "al": {"name": ""}, "dt": 266_450},
                    {"id": 910004, "name": "銀河", "ar": [{"name": "ORESAMA"}], "al": {"name": "Hi-Fi POPS"}, "dt": 228_000},
                    {"id": 910005, "name": "銀河 (Inst.)", "ar": [{"name": "花譜"}], "al": {"name": "I SCREAM LIVE"}, "dt": 266_450},
                ]}})
            return httpx.Response(200, json={"result": {"songs": []}})
        if req.url.host == "music.163.com" and req.url.path == "/api/song/lyric":
            lrc = lyrics_by_id.get(str(q.get("id") or ""))
            return httpx.Response(200, json={"lrc": {"lyric": lrc}} if lrc else {})
        if req.url.host == "lrclib.net":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    tr = httpx.MockTransport(ext)
    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(gw_handler), raising=False)
    monkeypatch.setattr(server.state, "music_media_transport", tr, raising=False)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    h = {"Origin": settings.origin}

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True, "navidrome_db": ""})), client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=h)
        auto = tc.get(f"/api/music/lyrics/{sid_ginga}").json()
        assert auto["lines"] == [], f"无同现场版时不得自动挂错版，实际拿到：{auto}"
        assert auto.get("note") != music_media.PURE_INSTRUMENTAL_NOTE, "无同版时绝不误报纯音乐"

        # 后台 AI 核对建议按「銀河 / ORESAMA」「銀河 / 花譜」重搜时，也不得把原唱或录音室自动挂成本现场版
        class _LiveGingaClient(_Client):
            async def song(self, sid: str) -> dict:
                return song_meta

        ai_model = _Model(
            lambda ask: {"groups": {}, "pick": None, "search": [{"title": "銀河", "artist": "花譜"}, {"title": "銀河", "artist": "ORESAMA"}], "note": "未找到现场版"},
            lambda ask: _judge_by_first_line("ORESAMA原唱")(ask),
        )
        # TestClient 的诊断与应用连接池属于它自己的事件循环。
        async def recheck_live():
            return await music_media.resolve_lyrics(
                server.state.pool, _LiveGingaClient(None), sid_ginga,
                media_transport=tr, recheck=True, checker=_checker(ai_model),
            )

        rechecked = tc.portal.call(recheck_live)
        assert rechecked["lines"] == [], "AI 二次短名搜索也不得把原唱/录音室自动挂成现场版"
        assert rechecked.get("note") != music_media.PURE_INSTRUMENTAL_NOTE

        # 候选面板允许明确区分地列出原唱与疑似/其他版本供用户手选，但不列出伴奏
        cand_res = tc.get(f"/api/music/lyrics/{sid_ginga}/candidates").json()
        cands = cand_res["candidates"]
        assert cands, "只有原唱或疑似版本时，手选列表应给出明确区分的候选"
        assert not any("伴奏不应出现" in " ".join(c.get("preview") or []) for c in cands)
        assert all(c.get("manual_only") is True for c in cands)
        assert any(c.get("artist") == "ORESAMA" and c.get("version_match") == "original" and "非本现场" in (c.get("note") or "") for c in cands)
        assert any(c.get("artist") == "花譜" and c.get("version_match") in ("other_version", "suspected") and "非本现场" in (c.get("note") or "") or "缺少同现场" in (c.get("note") or "") for c in cands)

        # 用户手选原唱并校准时间轴后，refresh 不覆盖手选词与校准值
        oresama_cand = next(c for c in cands if c.get("artist") == "ORESAMA")
        chosen = tc.post(f"/api/music/lyrics/{sid_ginga}/choose", json={"id": oresama_cand["id"]}, headers=h).json()
        assert chosen["source"] == "user" and [ln["text"] for ln in chosen["lines"]] == orig_lines
        cid = chosen["cid"]
        off = tc.post(f"/api/music/lyrics/{sid_ginga}/offset", json={"offset_ms": 1400, "cid": cid}, headers=h).json()
        assert off["offset_ms"] == 1400
        after_refresh = tc.get(f"/api/music/lyrics/{sid_ginga}?refresh=1").json()
        assert after_refresh["source"] == "user" and after_refresh["offset_ms"] == 1400
        assert [ln["text"] for ln in after_refresh["lines"]] == orig_lines

    # 已有已验证自动缓存（source='netease', note=''）在错版/空查下不被覆盖
    verified_lines = [{"t": 19080 + i * 4000, "text": f"已验证现场词第{i + 1}句"} for i in range(6)]
    now = datetime.now(timezone.utc)
    async with pool.acquire() as c:
        await c.execute("DELETE FROM music_lyrics_check WHERE song_id=$1", sid_ginga)
        await c.execute(
            """INSERT INTO music_lyrics_cache(song_id, synced, lines, source, note, checked_at, expires_at, fmt)
               VALUES ($1, true, $2, 'netease', '', $3, $4, $5)
               ON CONFLICT (song_id) DO UPDATE SET synced=EXCLUDED.synced, lines=EXCLUDED.lines, source=EXCLUDED.source,
               note=EXCLUDED.note, checked_at=EXCLUDED.checked_at, expires_at=EXCLUDED.expires_at, fmt=EXCLUDED.fmt""",
            sid_ginga, verified_lines, now - timedelta(days=31), now - timedelta(days=1), music_media.LYRICS_FMT,
        )
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True, "navidrome_db": ""})), client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=h)
        kept = tc.get(f"/api/music/lyrics/{sid_ginga}").json()
        assert kept["lines"] == verified_lines, "过期重查无同版时不得用错版或空结果覆盖已验证好词"


def test_non_live_normal_track_matches_same_studio_and_rejects_live_as_strict():
    """非现场普通同版照常严格匹配；普通录音室曲目不把现场版当严格同版。"""
    studio = {"title": "銀河", "artist": "花譜", "album": "観測", "duration": 240.0}
    assert music_media.compatible_lyric_candidate(studio, "銀河", "KAF", 240.5, cand_album="観測")[0] is True
    assert music_media.compatible_lyric_candidate(studio, "銀河", "花譜", 240.5)[0] is True
    assert music_media.compatible_lyric_candidate(studio, "銀河 at I SCREAM LIVE (Cover)", "花譜", 240.5, cand_album="I SCREAM LIVE")[0] is False
    assert music_media.compatible_lyric_candidate(studio, "銀河 (Inst.)", "花譜", 240.0)[0] is False


