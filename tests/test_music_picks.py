"""虹夏接着排歌（2026-11-10，方案「虹夏音乐与选项」第 2 步）。
挑哪几首、说什么由模型定（用户 2026-11-10：「调歌还有说话肯定要调用模型」）；程序备材料、把关、守边界。"""

from __future__ import annotations

import json
import random
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest

from hakoniwa import music_online, music_picks, offers, server
from hakoniwa.auth import create_key
from hakoniwa.chat_bridge_runtime import PERSONA
from hakoniwa.brain.llm import Config

from test_music import PASSWORD, client  # noqa: F401
from test_music_history import play

CFG = Config("openai", "https://gw.test/v1", "sk", "m-deep", "m-fast", True)
NOW = datetime(2026, 11, 10, 21, 30, tzinfo=ZoneInfo("Asia/Tokyo"))


class Library:
    """假曲库：每位歌手 4 首；随机里有没听过的、很久没听的、刚听过的。"""

    def __init__(self):
        self.asked: list[str] = []

    async def artist_songs(self, name):
        self.asked.append(name)
        return [{"id": f"{name}-{i}", "title": f"{name}的歌{i}", "artist": name, "album": "专辑", "duration": 200, "playCount": 3, "played": "2099-01-01T00:00:00Z", "path": "/secret"} for i in range(4)]

    async def random_songs(self, size=60):
        return [{"id": "new1", "title": "新歌", "artist": "新人", "playCount": 0},
                {"id": "old1", "title": "老歌", "artist": "故人", "playCount": 9, "played": "2026-01-01T00:00:00Z"},
                {"id": "hot1", "title": "昨天听的", "artist": "熟人", "playCount": 30, "played": "2099-01-01T00:00:00Z"}]

    async def starred_songs(self):
        return [{"id": "star1", "title": "收藏的歌", "artist": "收藏的人", "playCount": 1, "played": "2099-01-01T00:00:00Z"}]


class Model:
    """假模型：记下收到的提示，按给定函数回话。"""

    def __init__(self, answer):
        self.answer, self.requests = answer, []

    def handler(self, req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        self.requests.append(body)
        out = self.answer(body["messages"][-1]["content"])
        if isinstance(out, httpx.Response):
            return out
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)},
                                                      "finish_reason": "stop"}], "usage": {"prompt_tokens": 900, "completion_tokens": 80}})


TASTE = {"since": "2026-11-10", "coverage": "只含箱庭", "counts": {"plays": 9}, "top_artists": [{"artist": "甲", "minutes": 12}, {"artist": "乙", "minutes": 5}],
         "on_repeat": [], "often_skipped": {"artists": [{"artist": "某乐队", "skipped": 3, "plays": 3}], "songs": []}, "by_time": {}, "nijika_picks": {}}
RECENT = [{"started_at": "2026-11-10T12:20:00+00:00", "title": "切掉的那首", "artist": "某乐队", "outcome": "skipped", "listened": 8.0, "queued_by": "nijika"}]


async def run(answer, **kw):
    model, lib = Model(answer), Library()
    args = dict(taste=TASTE, library={"frequent_artists": [{"artist": "丙", "plays": 40}]}, recent=RECENT, now_playing={"title": "正在放的", "artist": "甲"},
                about_user="用户确认过的：\n- （现在在意的事）最近在赶论文", avoid={"甲-0"}, heard=set(), rejected=[], local_now=NOW,
                transport=httpx.MockTransport(model.handler), rng=random.Random(5)) | kw
    return await music_picks.propose(CFG, lib, **args), model, lib


def pick_by_title(*titles, line="赶论文的晚上，先接几首不吵的。", options=None):
    """从提示里的候选按歌名找编号，像一个认真读了材料的模型。"""
    def answer(prompt):
        nums = {ln.split(" | ")[1].strip("《》"): ln.split(" | ")[0] for ln in prompt.split("候选（只能从这里挑）：\n")[1].split("\n\n")[0].split("\n")}
        return {"picks": [{"n": nums[t], "why": f"选{t}"} for t in titles], "line": line,
                "options": options if options is not None else [{"label": "换一批", "action": "music.repick"}, {"label": "不要了", "action": "music.undo_picks"}]}
    return answer


@pytest.mark.asyncio
async def test_model_picks_and_speaks_from_prepared_material():
    out, model, lib = await run(pick_by_title("甲的歌1", "乙的歌2", "丙的歌0", "收藏的歌", "新歌"))
    assert [s["title"] for s in out["songs"]] == ["甲的歌1", "乙的歌2", "丙的歌0", "收藏的歌", "新歌"] and out["songs"][0]["why"] == "选甲的歌1"
    assert all("path" not in s and "playCount" not in s for s in out["songs"])
    assert out["offer"] == {"kind": "music.continue", "line": "赶论文的晚上，先接几首不吵的。",
                            "options": [{"label": "换一批", "action": "music.repick"}, {"label": "不要了", "action": "music.undo_picks"}]}   # 话和按钮上的字都是她写的
    assert out["usage"] == {"model": "m-deep", "tokens_in": 900, "tokens_out": 80, "candidates": 15}
    req = model.requests[0]
    assert req["model"] == "m-deep"
    assert PERSONA and "\n".join(PERSONA) in req["messages"][0]["content"]
    prompt = req["messages"][-1]["content"]
    for must in ("2026-11-10 21:30（二）", "正在放：《正在放的》 甲", "最近在赶论文", '"top_artists"', "- 11-10 21:20 《切掉的那首》 某乐队：切掉，听了 8 秒，你排的",   # 库里的 UTC 换成当地时间
                 "丙 40 次", "music.undo_picks：撤掉她排的", "没听过", "很久没听"):
        assert must in prompt, must
    assert "甲的歌0" not in prompt and "/secret" not in prompt                                            # 队列里已有的不进候选；文件路径不给模型
    assert lib.asked == ["甲", "乙", "丙"]


@pytest.mark.asyncio
async def test_gate_drops_songs_outside_candidates_and_actions_she_cannot_do():
    def answer(prompt):
        return "好的，我来排：\n```json\n" + json.dumps({"picks": [{"n": "c1", "why": "x" * 200}, {"n": 999}, {"n": "c1"}, {"n": "编的歌"}, 2, {"n": 3}, {"n": 4}, {"n": 5}, {"n": 6}],
                                                 "line": "长" * 300, "options": [{"label": "暂停", "action": "music.pause"}, {"label": "撤掉", "action": "music.undo_picks"}, "乱写"]}, ensure_ascii=False) + "\n```"
    out, _, _ = await run(answer)
    assert len(out["songs"]) == 5 and len({s["id"] for s in out["songs"]}) == 5                           # 不在候选里的、重复的丢掉，最多五首
    assert len(out["songs"][0]["why"]) == music_picks.WHY_MAX and len(out["offer"]["line"]) <= music_picks.LINE_MAX + 1
    assert out["offer"]["options"] == [{"label": "撤掉", "action": "music.undo_picks"}]                  # 她给不出一个暂停按钮
    assert not any(a.split(".")[1] in ("pause", "play", "next", "volume", "seek", "clear") for a in offers.ACTIONS)


@pytest.mark.asyncio
async def test_no_model_means_no_picks_instead_of_program_guessing():
    for answer, why in ((lambda p: "我觉得可以听点轻松的", "没按格式回"), (lambda p: {"picks": [{"n": 999}], "line": "x"}, "都不在候选里"),
                        (lambda p: httpx.Response(401, json={"error": "bad key"}), "模型没接上")):
        with pytest.raises(music_picks.PickError, match=why):
            await run(answer)
    off = Config("openai", "https://gw.test/v1", "sk", "m-deep", "", False)
    with pytest.raises(music_picks.PickError, match="还没开"):
        await music_picks.propose(off, Library(), taste=TASTE, library=None, recent=[], now_playing=None, about_user="", avoid=set(), heard=set(), rejected=[], local_now=NOW)


@pytest.mark.asyncio
async def test_repick_tells_her_what_was_rejected():
    out, model, _ = await run(pick_by_title("新歌"), rejected=[{"title": "上一批的歌", "artist": "甲"}], avoid={"甲-0", "甲-1"})
    prompt = model.requests[0]["messages"][-1]["content"]
    assert "他刚点了「换一批」" in prompt and "《上一批的歌》甲" in prompt and "甲的歌1" not in prompt and [s["title"] for s in out["songs"]] == ["新歌"]


async def test_she_is_told_what_is_still_queued_ahead():
    """2026-11-12 起提前备歌：来要的时候后面可能还排着一两首，要告诉她，接的歌好衔接；点了方向重挑时不说这句。"""
    out, model, _ = await run(pick_by_title("新歌"), ahead=[{"title": "还排着的", "artist": "丁"}])
    prompt = model.requests[0]["messages"][-1]["content"]
    assert "队列快放完了" in prompt and "队列只剩正在放的这一首" not in prompt
    assert "正在放的这首后面还排着：《还排着的》丁。你接的歌排在它们后面。" in prompt and [s["title"] for s in out["songs"]] == ["新歌"]
    _, steered, _ = await run(pick_by_title("新歌"), ahead=[{"title": "还排着的", "artist": "丁"}], direction="安静的")
    assert "后面还排着" not in steered.requests[0]["messages"][-1]["content"]


class FakeRadio:
    """网关的 YouTube Music 电台：每次给同一页。"""
    def __init__(self, tracks):
        self.tracks, self.calls, self.closed = tracks, [], False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.closed = True

    async def browse(self, kind, params):
        self.calls.append((kind, dict(params)))
        return {"tracks": [{"id": f"online:youtube:{v}", "title": t, "artist": a, "duration": d, "provider": "youtube"} for v, t, a, d in self.tracks]}

    async def aclose(self):
        self.closed = True


@pytest.mark.asyncio(loop_scope="session")
async def test_continue_uses_ytm_radio_from_the_queue_end_without_the_model(client, pool, monkeypatch):
    """回归（2026-12-06）：自动续播让虹夏用模型挑 5 首要几十秒到一分多钟，切得快就断粮。
    现在从队列最后一首起 YouTube Music 电台接一批，不调模型；队列最后一首不是 YouTube 的，按歌名起电台。"""
    model = Model(pick_by_title("随机1", line="不该用到"))
    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(model.handler), raising=False)
    client.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=client.h)
    page = [("v0", "排着的歌", "甲", 200), ("live1", "【24時間】作業用ライブ", "乙", 86400), ("v2", "新的歌", "丙", 210), ("v3", "又一首", "丁", 190)]
    made: list[FakeRadio] = []
    users: list[str] = []
    monkeypatch.setattr(music_online.OnlineClient, "from_settings",
                        classmethod(lambda cls, settings, user="", *a, **k: users.append(user) or made.append(FakeRadio(page)) or made[-1]))
    r = client.post("/api/music/continue", json={"queue": ["so9", "online:youtube:v0"], "ahead": [{"title": "排着的歌", "artist": "甲"}]}, headers=client.h).json()
    assert [s["id"] for s in r["songs"]] == ["online:youtube:v2", "online:youtube:v3"] and r["offer"] is None and model.requests == []
    assert all("radioStation" not in s and s["recSurface"] == "pick" for s in r["songs"])
    assert made[-1].calls[0] == ("ytm-radio", {"id": "v0"}) and made[-1].closed
    r = client.post("/api/music/continue", json={"queue": ["so9"], "now": {"title": "青春コンプレックス", "artist": "結束バンド"}}, headers=client.h).json()
    assert len(r["songs"]) == 3 and made[-1].calls[0] == ("ytm-radio", {"q": "青春コンプレックス 結束バンド"}) and model.requests == []
    # 回归（2026-12-06 线上）：队列最后一首是曲库/网易云的，电台头一首就是它在 YTM 上的同一首，不能再接一遍
    r = client.post("/api/music/continue", json={"queue": ["so9"], "now": {"title": "又一首", "artist": "丁"}}, headers=client.h).json()
    assert "online:youtube:v3" not in [s["id"] for s in r["songs"]] and len(r["songs"]) == 2
    async with pool.acquire() as c:
        last = await c.fetchval("SELECT result FROM audit_log WHERE action='music_continue' ORDER BY id DESC LIMIT 1")
    assert last["mode"] == "ytm"
    # 回归（2026-12-06 线上）：这里建网关客户端没带音乐库用户名，歌记在「owner」名下，放的时候按「demo_user」查不到，报「请重新搜索」
    assert users and set(users) == {"demo_user"}


def test_offer_drops_options_she_cannot_do():
    o = offers.offer("x", "一句话", [{"label": "撤掉", "action": "music.undo_picks"}, {"label": "暂停", "action": "music.pause"},
                                    {"label": "", "action": "music.repick"}, {"label": "再撤", "action": "music.undo_picks"}, {"action": "music.repick", "label": "换"}])
    assert o == {"kind": "x", "line": "一句话", "options": [{"label": "撤掉", "action": "music.undo_picks"}, {"label": "换", "action": "music.repick"}]}
    assert "music.brought" in offers.PACED and "music.bring_ask" in offers.PACED


@pytest.mark.asyncio(loop_scope="session")
async def test_continue_endpoint_calls_the_model_and_respects_switch(client, pool, monkeypatch):
    model = Model(pick_by_title("随机1", "随机3", line="先接两首你没怎么听过的。"))
    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(model.handler), raising=False)
    assert client.post("/api/music/continue", json={"queue": []}, headers=client.h).status_code == 409        # 没连曲库
    client.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=client.h)
    client.post("/api/music/plays", json=play("so9"), headers=client.h)
    # 管家的模型没开：这一次不接，说明原因，不拿程序挑的歌冒充
    r = client.post("/api/music/continue", json={"queue": ["so9"]}, headers=client.h).json()
    assert r["on"] is True and r["songs"] == [] and r["offer"] is None and "还没开" in r["reason"] and model.requests == []
    assert client.post("/api/butler/config", json={"api_key": "sk-1", "model_deep": "m-deep", "model_fast": "m-fast", "enabled": True}, headers=client.h).status_code == 200
    r = client.post("/api/music/continue", json={"queue": ["so9", "bad id", 3], "exclude": ["rnd0"], "now": {"title": "青春コンプレックス", "artist": "結束バンド"},
                                                 "rejected": [{"title": "随机0", "artist": "别的歌手"}]}, headers=client.h).json()
    assert [s["id"] for s in r["songs"]] == ["rnd1", "rnd3"] and r["offer"] is None
    prompt = model.requests[-1]["messages"][-1]["content"]
    assert "正在放：《青春コンプレックス》" in prompt and "《随机0》" in prompt.split("候选（只能从这里挑）")[0] and "| 《随机0》 |" not in prompt and "：听完" in prompt
    assert "/secret/" not in str(r) + prompt and PASSWORD not in str(r) + prompt
    async with pool.acquire() as c:
        logs = await c.fetch("SELECT ok, result FROM audit_log WHERE action='music_continue' ORDER BY id")
    assert [x["ok"] for x in logs] == [False, True] and logs[1]["result"]["tokens_in"] == 900                # 每次调用留痕：花了多少、挑了什么
    # 总开关
    assert client.get("/api/music/autocontinue").json() == {"on": True}
    assert client.post("/api/music/autocontinue", json={"on": False}, headers=client.h).json() == {"on": False}
    n = len(model.requests)
    assert client.post("/api/music/continue", json={"queue": []}, headers=client.h).json() == {"on": False, "songs": [], "offer": None}
    assert len(model.requests) == n                                                                                       # 关着就不调模型
    assert client.post("/api/music/autocontinue", json={"on": True}, headers=client.h).json() == {"on": True}
    async with pool.acquire() as c:
        writer = await create_key(c, "writer", ["read", "write", "sealed"])
    k = {"Authorization": f"Bearer {writer}"}
    assert client.post("/api/music/continue", json={}, headers=k).status_code == 403
    assert client.post("/api/music/autocontinue", json={"on": False}, headers=k).status_code == 403


@pytest.mark.asyncio(loop_scope="session")
async def test_candidates_give_every_source_a_share_and_tell_her_about_other_devices():
    """2026-11-12 给她的候选加料。原来常听歌手每人 6 首、最多 8 位，先排满 48 首就截断：常听歌手一多，收藏和随机一首都进不了候选。
    现在各类有自己的名额，另加三类料：收藏里很久没听的、别的设备上常听而箱庭里没放过的、她最近排的歌里被切掉的（写进材料）。"""
    class Big:
        async def artist_songs(self, name):
            return [{"id": f"{name}-{i}", "title": f"{name}的歌{i}", "artist": name, "playCount": 5, "played": "2099-01-01T00:00:00Z"} for i in range(12)]

        async def random_songs(self, size=60):
            return [{"id": f"rnd{i}", "title": f"随机{i}", "artist": "路人", "playCount": 0} for i in range(40)]

        async def starred_songs(self):
            return ([{"id": f"old{i}", "title": f"旧爱{i}", "artist": "收藏的人", "playCount": 9, "played": "2026-01-01T00:00:00Z"} for i in range(9)]
                    + [{"id": f"hot{i}", "title": f"新欢{i}", "artist": "收藏的人", "playCount": 9, "played": "2099-01-01T00:00:00Z"} for i in range(9)])

    taste = TASTE | {"top_artists": [{"artist": f"歌手{i}", "minutes": 50 - i} for i in range(8)]}
    library = {"frequent_artists": [{"artist": f"曲库常听{i}", "plays": 40} for i in range(8)]}
    elsewhere_songs = [{"id": f"ph{i}", "title": f"手机上常听{i}", "artist": "手机歌手", "playCount": 9 - i, "played": "2026-11-09T10:00:00+00:00"} for i in range(8)]
    pool = await music_picks.candidates(Big(), taste, library, avoid={"歌手0-0"}, heard={"ph0", "ph1"}, rng=random.Random(3), elsewhere=elsewhere_songs)
    by: dict[str, list[str]] = {}
    for s in pool:
        by.setdefault(s["source"], []).append(s["id"])
    assert len(pool) == 48 and "歌手0-0" not in [s["id"] for s in pool]
    assert len(by["常听歌手"]) == 24 and len({i.split("-")[0] for i in by["常听歌手"]}) == 6          # 6 位歌手、每位 4 首，不再把名额占满
    assert len(by["收藏里很久没听的"]) == 6 and all(i.startswith("old") for i in by["收藏里很久没听的"])
    assert len(by["收藏"]) == 4
    assert len(by["别的设备上常听、箱庭里没放过"]) == 6 and not {"ph0", "ph1"} & set(by["别的设备上常听、箱庭里没放过"])   # 箱庭里放过的不算
    assert len(by["曲库随机"]) == 8
    assert next(s for s in pool if s["id"].startswith("old"))["status"] == "很久没听"

    elsewhere = {"days": 30, "plays": 57, "top_artists": [{"artist": "手机歌手", "plays": 31}], "often": [{"song_id": "ph0", "title": "手机上常听0", "artist": "手机歌手", "plays": 9}],
                 "by_time": {"早上": ["手机歌手"]}, "songs": elsewhere_songs[:3]}
    recent = RECENT + [{"started_at": "2026-11-10T12:10:00+00:00", "title": "他自己点的", "artist": "甲", "outcome": "skipped", "listened": 4.0, "queued_by": "user"}]
    out, model, _ = await run(pick_by_title("手机上常听1"), elsewhere=elsewhere, recent=recent)
    prompt = model.requests[0]["messages"][-1]["content"]
    assert "他在别的设备上（手机、Mac）最近 30 天听了 57 次" in prompt and "常听 手机歌手 31 次" in prompt and "反复听的 《手机上常听0》手机歌手 9 次" in prompt and "早上多听手机歌手" in prompt
    assert "你最近排的歌里，被他切掉的：《切掉的那首》某乐队（听了 8 秒）" in prompt and "《他自己点的》" not in prompt.split("你最近排的歌里，被他切掉的")[1].split("\n")[0]
    assert "| 别的设备上常听、箱庭里没放过" in prompt and out["songs"][0]["id"] == "ph1"
    assert "别的设备" not in (await run(pick_by_title("新歌")))[1].requests[0]["messages"][-1]["content"]      # 读不到别的设备的记录时不提


@pytest.mark.asyncio(loop_scope="session")
async def test_avoided_songs_are_left_out_and_start_ignores_the_switch(client, pool, monkeypatch):
    """2026-11-12：「以后少放这首」的歌从候选里拿掉，并告诉她；没放歌时点「让虹夏挑着放」是用户自己要的，接着放关着也照样挑。"""
    model = Model(pick_by_title("随机1", "随机5", line="开场先来两首。"))
    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(model.handler), raising=False)
    client.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=client.h)
    client.post("/api/butler/config", json={"api_key": "sk-1", "model_deep": "m-deep", "model_fast": "m-fast", "enabled": True}, headers=client.h)
    assert client.post("/api/music/avoid", json={"song_id": "bad id"}, headers=client.h).status_code == 400
    assert client.post("/api/music/avoid", json={"song_id": "rnd3", "title": "随机3", "artist": "别的歌手"}, headers=client.h).json() == {"ok": True, "on": True}
    assert [(s["id"], s["title"]) for s in client.get("/api/music/avoid").json()["songs"]] == [("rnd3", "随机3")]
    client.post("/api/music/autocontinue", json={"on": False}, headers=client.h)
    assert client.post("/api/music/continue", json={"queue": []}, headers=client.h).json()["on"] is False       # 自动接歌：关着就不接
    r = client.post("/api/music/continue", json={"queue": [], "start": True}, headers=client.h).json()
    assert [s["id"] for s in r["songs"]] == ["rnd1", "rnd5"] and r["offer"] is None
    prompt = model.requests[-1]["messages"][-1]["content"]
    head, pool_text = prompt.split("候选（只能从这里挑）")
    assert "他还没在放歌，点了「让虹夏挑着放」" in head and "他说过以后少放这些歌" in head and "《随机3》别的歌手" in head
    assert "| 《随机3》 |" not in pool_text and "| 《随机1》 |" in pool_text
    assert client.post("/api/music/avoid", json={"song_id": "rnd3", "on": False}, headers=client.h).json()["on"] is False
    assert client.get("/api/music/avoid").json()["songs"] == []
    r2 = client.post("/api/music/continue", json={"queue": [], "start": True}, headers=client.h).json()
    assert r2["songs"] and "他说过以后少放这些歌" not in model.requests[-1]["messages"][-1]["content"]
    client.post("/api/music/autocontinue", json={"on": True}, headers=client.h)


@pytest.mark.asyncio
async def test_daily_prompt_respects_style_and_omits_continue_actions():
    """今日一批：不再无条件写「新歌占三成」与风格打架，也不再往 prompt 里塞 CONTINUE_ACTIONS 和 options。"""
    _, fam_model, _ = await run(pick_by_title("甲的歌1"), daily=True, count=5, style="familiar")
    fam_prompt = fam_model.requests[0]["messages"][-1]["content"]
    assert "调成了「熟悉」" in fam_prompt and "没听过的占三成左右" not in fam_prompt
    assert "可用动作：" not in fam_prompt and '"options"' not in fam_prompt

    _, exp_model, _ = await run(pick_by_title("新歌"), daily=True, count=5, style="explore")
    exp_prompt = exp_model.requests[0]["messages"][-1]["content"]
    assert "调成了「探索」" in exp_prompt and "没听过的占三成左右" not in exp_prompt and "至少六成" in exp_prompt
    assert "可用动作：" not in exp_prompt

    # candidates() 在探索模式下不让常听歌手占一半
    class BigExplore:
        async def artist_songs(self, name):
            return [{"id": f"{name}-{i}", "title": f"{name}的歌{i}", "artist": name, "playCount": 5, "played": "2099-01-01T00:00:00Z"} for i in range(10)]

        async def random_songs(self, size=80):
            return [{"id": f"rnd{i}", "title": f"随机{i}", "artist": f"新人{i}", "playCount": 0} for i in range(50)]

        async def starred_songs(self):
            return [{"id": f"st{i}", "title": f"收藏{i}", "artist": "旧人", "playCount": 3, "played": "2099-01-01T00:00:00Z"} for i in range(6)]

    taste = TASTE | {"top_artists": [{"artist": f"歌手{i}", "minutes": 50 - i} for i in range(6)]}
    exp_pool = await music_picks.candidates(BigExplore(), taste, None, avoid=set(), heard=set(), rng=random.Random(1), limit=48, style="explore")
    assert sum(s["route"] == "lib_artist" for s in exp_pool) <= 4
    assert sum(s["route"] == "lib_random" for s in exp_pool) >= 30


def test_parse_preserves_library_audio_metadata_including_zero_gain():
    pool = [{
        "id": "lib-1", "title": "サンクチュアリ", "artist": "鹿乃", "artistId": "ar-1",
        "album": "nowhere", "albumId": "al-1", "coverArt": "al-al-1", "duration": 236,
        "starred": True, "suffix": "flac", "bitRate": 1072, "size": 31648163,
        "trackGain": 0.0, "trackPeak": 0.99, "albumGain": -2.5, "albumPeak": 1.0,
        "path": "/secret/path.flac",
    }]
    parsed = music_picks.parse(json.dumps({"picks": [{"n": "c1", "why": "顺"}], "line": "来一首"}), pool)
    song = parsed["songs"][0]
    assert song["suffix"] == "flac" and song["bitRate"] == 1072 and song["size"] == 31648163
    assert song["artistId"] == "ar-1" and song["trackGain"] == 0.0 and song["albumGain"] == -2.5
    assert "path" not in song


@pytest.mark.skipif(shutil.which("node") is None, reason="要本机的 node")
def test_auto_continue_logic_in_the_page():
    r = subprocess.run(["node", str(Path(__file__).parent / "test_music_auto.mjs")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "music auto:" in r.stdout, r.stdout + r.stderr
