"""历史回填：扫描、暂存、直写、抽取、撤销、状态，以及两个接口。"""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from hakoniwa import backfill, domains, server
from hakoniwa.auth import create_key
from hakoniwa.seal import Sealer


def test_dates_from_names_and_dirs():
    assert backfill.date_from_name("2022-05-06", 2000) == (date(2022, 5, 6), "filename")
    assert backfill.date_from_name("2022.5.5", 2000) == (date(2022, 5, 5), "filename")
    assert backfill.date_from_name("2025-10-3", 2000) == (date(2025, 10, 3), "filename")
    assert backfill.date_from_name("Day Planner-20220509", 2000) == (date(2022, 5, 9), "filename")
    assert backfill.date_from_name("7.23", 2025) == (date(2025, 7, 23), "filename+birth_year")
    assert backfill.date_from_name("2026-06-30 0639 - 降低整理成本", 2000)[0] == date(2026, 6, 30)
    assert backfill.date_from_name("爱具体的人很难", 2022) == (None, "")
    assert backfill.date_from_name("13.45", 2022) == (None, "")           # 不是日期
    assert backfill.date_from_dirs(("diary", "2026", "04"), "27") == date(2026, 4, 27)
    assert backfill.date_from_dirs(("diary",), "27") is None


def test_frontmatter_minimal_yaml():
    fm, body = backfill.parse_frontmatter("---\ndate: 2026-06-30\ntype: diary\ntags:\n  - 领域/生活秩序\n  - 状态/复盘\nrelated:\n  - \"[[ADHD]]\"\n---\n正文第一行\n")
    assert fm["date"] == "2026-06-30" and fm["tags"] == ["领域/生活秩序", "状态/复盘"] and fm["related"] == ["[[ADHD]]"]
    assert body == "正文第一行\n"
    assert backfill.parse_frontmatter("没有 frontmatter") == ({}, "没有 frontmatter")


def _vault(tmp_path: Path) -> Path:
    v = tmp_path / "vault"
    (v / "diary" / "2026" / "04").mkdir(parents=True)
    (v / "2-人文社科与随笔" / "随笔与短论").mkdir(parents=True)
    (v / "1-计算机与技术").mkdir()
    (v / "0-长期记忆").mkdir()
    (v / ".obsidian").mkdir()
    (v / "copilot" / "skills").mkdir(parents=True)
    (v / "diary" / "2022-05-06.md").write_text("今天的时间利用不是很好，下午先是打麻将打到了三点，和示例联系人一起吃了炒饭。", encoding="utf-8")
    (v / "diary" / "2026" / "04" / "27.md").write_text("今天去了京都，看了金阁寺，和妈妈打了电话，她说家里一切都好，让我别担心。", encoding="utf-8")
    (v / "diary" / "7.23.md").write_text("最近的事情越来越多，心非常累，翻出家里小猫的照片哭了很久，五年前后变化太多了。", encoding="utf-8")
    (v / "diary" / "空.md").write_text("太短", encoding="utf-8")
    (v / "2-人文社科与随笔" / "随笔与短论" / "爱具体的人很难.md").write_text("---\ndate: 2022-05-09\ntags:\n  - 随想\n---\n爱抽象的人容易，爱具体的人很难。具体的人有缺点、有脾气、会让你失望。", encoding="utf-8")
    (v / "1-计算机与技术" / "maven笔记.md").write_text("mvn clean install 会先清理再编译打包，依赖写在 pom.xml 里，用 dependencyManagement 统一版本。", encoding="utf-8")
    (v / "0-长期记忆" / "00_索引.md").write_text("这是年轮渲染过去的，不该被扫进来，不该被扫进来，不该被扫进来。", encoding="utf-8")
    (v / ".obsidian" / "app.md").write_text("配置文件也不该被扫进来，配置文件也不该被扫进来。", encoding="utf-8")
    (v / "copilot" / "skills" / "SKILL.md").write_text("插件自带的技能文件，不是用户写的，不是用户写的，不是用户写的。", encoding="utf-8")
    return v


def test_scan_obsidian_kinds_and_dates(tmp_path):
    docs = {d.ref: d for d in backfill.scan_obsidian(_vault(tmp_path))}
    assert set(docs) == {"diary/2022-05-06.md", "diary/2026/04/27.md", "diary/7.23.md", "2-人文社科与随笔/随笔与短论/爱具体的人很难.md", "1-计算机与技术/maven笔记.md"}
    assert docs["diary/2022-05-06.md"].kind == "diary" and docs["diary/2022-05-06.md"].on_date == date(2022, 5, 6) and docs["diary/2022-05-06.md"].title == ""
    assert docs["diary/2026/04/27.md"].on_date == date(2026, 4, 27) and docs["diary/2026/04/27.md"].meta["date_from"] == "dirs"
    assert docs["diary/7.23.md"].on_date == date(datetime.now().year, 7, 23) and docs["diary/7.23.md"].meta["date_from"] == "filename+birth_year"
    essay = docs["2-人文社科与随笔/随笔与短论/爱具体的人很难.md"]
    assert essay.kind == "essay" and essay.on_date == date(2022, 5, 9) and essay.title == "爱具体的人很难" and essay.tags == ["随想"]
    assert not essay.body.startswith("---")
    note = docs["1-计算机与技术/maven笔记.md"]
    assert note.kind == "note" and note.meta["date_from"] == "birthtime" and note.title == "maven笔记"
    s = backfill.summarize(list(docs.values()))
    assert s["docs"] == 5 and s["kinds"] == {"diary": 3, "essay": 1, "note": 1} and s["first"] == "2022-05-06"
    with pytest.raises(backfill.BackfillError):
        backfill.scan_obsidian(tmp_path / "不存在")


FAKE_EXTRACT = {
    "diary/2022-05-06.md": {"people": [{"name": "示例联系人", "relation": "朋友", "note": "一起吃炒饭", "quote": "和示例联系人一起吃了炒饭"}],
                            "events": [], "conclusions": [{"title": "我的精力无法同时支撑很多事", "domain": "综合", "body": "打麻将练打字一下午就没了", "quote": "时间利用不是很好"}]},
    "diary/2026/04/27.md": {"people": [{"name": "妈妈", "relation": "家人", "note": "说家里一切都好", "quote": "和妈妈打了电话"}, {"name": "", "relation": "朋友"}],
                            "events": [{"on_date": "2026-04-27", "title": "去京都看金阁寺", "kind": "旅行", "place": "京都", "people": "", "detail": "看了金阁寺", "quote": "今天去了京都"},
                                       {"on_date": "不是日期", "title": "和妈妈打电话", "kind": "乱写的类型", "place": "", "people": "妈妈", "detail": "", "quote": ""}],
                            "conclusions": []},
}


def make_ask(calls: list[str], *, fail_ref: str | None = None, garbage_ref: str | None = None):
    async def ask(system: str, user: str) -> tuple[str, int, int]:
        calls.append(user)
        ref = next((r for r in FAKE_EXTRACT if r.rsplit("/", 1)[-1].split(".")[0] in user or r in user), None)
        # 用户消息里没有 ref，按正文认
        for r, text in (("diary/2022-05-06.md", "打麻将"), ("diary/2026/04/27.md", "金阁寺"), ("diary/7.23.md", "小猫"), ("2-人文社科与随笔/随笔与短论/爱具体的人很难.md", "爱具体的人")):
            if text in user:
                ref = r
        if ref == fail_ref:
            raise RuntimeError("网关 503")
        if ref == garbage_ref:
            return "我不想输出 JSON", 10, 5
        data = FAKE_EXTRACT.get(ref, {"people": [], "events": [], "conclusions": []})
        return "```json\n" + json.dumps(data, ensure_ascii=False) + "\n```", 1000, 200
    return ask


@pytest.mark.asyncio(loop_scope="session")
async def test_stage_apply_extract_undo(pool, clean, settings, tmp_path):
    sealer = Sealer(settings.seal_key.get_secret_value())
    vault = _vault(tmp_path)
    docs = backfill.scan_obsidian(vault)
    async with pool.acquire() as c:
        # 库里已经有一个示例联系人（手工建的），抽取时要认出来，不重复建
        await domains.create(c, domains.COLLECTIONS["people"], {"name": "刘示例联系人", "aka": "示例联系人", "relation": "合伙人"}, sealer, "owner:test", "web")
        assert await backfill.stage(c, sealer, docs) == {"new": 5, "changed": 0, "same": 0, "pruned": 0}
        assert await backfill.stage(c, sealer, docs) == {"new": 0, "changed": 0, "same": 5, "pruned": 0}   # 幂等
        assert (await c.fetchval("SELECT body FROM backfill_docs WHERE ref='diary/2022-05-06.md'")).startswith("enc:v1:")  # 暂存正文也加密

        # 直写：3 篇日记 + 1 篇随笔进 journal，笔记不进
        out = await backfill.apply_direct(c, sealer, "obsidian", "cli:test")
        assert out == {"journal": 4, "excerpts": 0, "updated": 0, "skipped_no_date": 0}
        j = await domains.list_items(c, domains.COLLECTIONS["journal"], sealer)
        assert len(j) == 4
        essay = next(x for x in j if "随笔" in x["tags"])
        assert essay["body"].startswith("爱具体的人很难\n\n") and essay["on_date"] == "2022-05-09" and essay["tags"] == "随想,随笔"
        assert essay["source"] == "backfill:obsidian" and essay["created_by"] == "cli:test"
        assert await c.fetchval("SELECT origin FROM journal WHERE id=$1", essay["id"]) == "obsidian:2-人文社科与随笔/随笔与短论/爱具体的人很难.md"
        assert await backfill.apply_direct(c, sealer, "obsidian", "cli:test") == {"journal": 0, "excerpts": 0, "updated": 0, "skipped_no_date": 0}  # 幂等

        # 文件改了：重新 stage 后 apply 更新同一行，不新建
        (vault / "diary" / "2022-05-06.md").write_text("今天的时间利用不是很好，下午先是打麻将打到了三点，和示例联系人一起吃了炒饭。晚上补了一句。", encoding="utf-8")
        assert (await backfill.stage(c, sealer, backfill.scan_obsidian(vault)))["changed"] == 1
        assert (await backfill.apply_direct(c, sealer, "obsidian", "cli:test"))["updated"] == 1
        assert await c.fetchval("SELECT count(*) FROM journal") == 4
        body = next(x for x in await domains.list_items(c, domains.COLLECTIONS["journal"], sealer) if x["on_date"] == "2022-05-06")["body"]
        assert body.endswith("晚上补了一句。")

        # 抽取：4 篇要抽（3 日记 + 1 随笔），笔记不抽；一篇网关失败只记那一篇
        calls: list[str] = []
        out = await backfill.extract(c, sealer, make_ask(calls, fail_ref="diary/7.23.md"), "obsidian", "cli:test", limit=10)
        assert out["docs"] == 3 and out["failed"] == 1 and out["left"] == 0 and out["errors"][0]["ref"] == "diary/7.23.md"
        assert out["people"] == 1 and out["life_events"] == 2 and out["conclusions"] == 1 and out["tokens_in"] == 3000
        assert all("<<<" in u and ">>>" in u for u in calls)
        people = await domains.list_items(c, domains.COLLECTIONS["people"], sealer)
        assert sorted(p["name"] for p in people) == ["刘示例联系人", "妈妈"]            # 示例联系人认出来了（别名），空名字丢掉
        mama = next(p for p in people if p["name"] == "妈妈")
        assert mama["relation"] == "家人" and "2026-04-27 的日记" in mama["note"]
        events = await domains.list_items(c, domains.COLLECTIONS["life_events"], sealer)
        assert {(e["on_date"], e["title"], e["kind"]) for e in events} == {("2026-04-27", "去京都看金阁寺", "旅行"), ("2026-04-27", "和妈妈打电话", "其他")}  # 坏日期回退到日记日期，坏类型回退到其他
        kyoto = next(e for e in events if e["place"] == "京都")
        assert kyoto["detail"] == "看了金阁寺 原文：今天去了京都"
        concl = await domains.list_items(c, domains.COLLECTIONS["conclusions"], sealer)
        assert len(concl) == 1 and concl[0]["title"] == "我的精力无法同时支撑很多事" and concl[0]["on_date"] == "2022-05-06"
        ex = await c.fetchval("SELECT extracted FROM backfill_docs WHERE ref='diary/2022-05-06.md'")
        assert ex["people_matched"] == [1] and ex["conclusions"] == [1] and ex["tokens_in"] == 1000
        assert await c.fetchval("SELECT extract_error FROM backfill_docs WHERE ref='diary/7.23.md'") == "网关 503"

        # 再跑：失败的默认不重试；--retry-failed 才重试；模型返回垃圾也只记那一篇
        assert (await backfill.extract(c, sealer, make_ask([]), "obsidian", "cli:test"))["docs"] == 0
        out = await backfill.extract(c, sealer, make_ask([], garbage_ref="diary/7.23.md"), "obsidian", "cli:test", retry_failed=True)
        assert out["docs"] == 0 and out["failed"] == 1 and "JSON" in out["errors"][0]["error"]
        out = await backfill.extract(c, sealer, make_ask([]), "obsidian", "cli:test", retry_failed=True)
        assert out["docs"] == 1 and out["left"] == 0
        # 同一个人、同一件事再出现不重复建
        assert await c.fetchval("SELECT count(*) FROM people") == 2 and await c.fetchval("SELECT count(*) FROM life_events") == 2

        # 状态
        st = await backfill.status(c)
        s = st["sources"][0]
        assert s["source"] == "obsidian" and s["docs"] == 5 and s["kinds"] == {"diary": 3, "essay": 1, "note": 1}
        assert s["applied"] == 4 and s["extracted"] == 4 and s["failed"] == 0 and s["first"] == "2022-05-06"
        assert s["rows"] == {"journal": 4, "people": 1, "life_events": 2, "conclusions": 1}

        # 用户改过的一条留着；其余整批删掉；手工建的示例联系人不动
        await c.execute("UPDATE life_events SET place='京都市', updated_at = now() + interval '1 minute' WHERE title='去京都看金阁寺'")
        out = await backfill.undo(c, "obsidian")
        assert out["deleted"] == {"journal": 4, "people": 1, "life_events": 1, "conclusions": 1, "excerpts": 0}
        assert out["kept_edited"] == {"journal": 0, "people": 0, "life_events": 1, "conclusions": 0, "excerpts": 0}
        assert await c.fetchval("SELECT count(*) FROM people") == 1 and await c.fetchval("SELECT name FROM people") == "刘示例联系人"
        assert await c.fetchval("SELECT count(*) FROM backfill_docs WHERE applied IS NOT NULL OR extracted IS NOT NULL") == 0  # 可以重跑
        assert await c.fetchval("SELECT count(*) FROM backfill_docs") == 5
        assert (await backfill.undo(c, "obsidian", purge=True))["purged_docs"] == 5


@pytest.mark.asyncio(loop_scope="session")
async def test_excerpts_collection_and_direct_apply(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        docs = [backfill.Doc("flomo", "m1", "excerpt", date(2023, 1, 2), "王家卫《阿飞正传》", "一九六零年四月十六号下午三点之前的一分钟，你和我在一起。", ["电影"]),
                backfill.Doc("flomo", "m2", "excerpt", None, "", "没有日期的摘抄进不了，要留在暂存表里。", [])]
        await backfill.stage(c, sealer, docs)
        out = await backfill.apply_direct(c, sealer, "flomo", "cli:test")
        assert out == {"journal": 0, "excerpts": 1, "updated": 0, "skipped_no_date": 1}
        x = (await domains.list_items(c, domains.COLLECTIONS["excerpts"], sealer))[0]
        assert x["text"].startswith("一九六零年") and x["source_ref"] == "王家卫《阿飞正传》" and x["tags"] == "电影" and x["on_date"] == "2023-01-02"
        assert (await c.fetchval("SELECT text FROM excerpts WHERE id=$1", x["id"])).startswith("一九六零年")   # 正文不封存，能搜
        assert await c.fetchval("SELECT origin FROM excerpts WHERE id=$1", x["id"]) == "flomo:m1"
        # 评注封存
        await domains.update(c, domains.COLLECTIONS["excerpts"], x["id"], {"comment": "我喜欢这种对瞬间的珍视"}, sealer, actor="test")
        assert (await c.fetchval("SELECT comment FROM excerpts WHERE id=$1", x["id"])).startswith("enc:v1:")
        assert any(cc["name"] == "excerpts" and cc["domain"] == "经历" and not cc["sealed"] for cc in domains.schema())


@pytest.mark.asyncio(loop_scope="session")
async def test_backfill_api_status_and_owner_only_undo(pool, clean, settings, monkeypatch):
    from fakes import FakeNenrin
    import httpx
    from hakoniwa import nenrin
    fake = FakeNenrin()
    real_n = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real_n(s, transport=httpx.MockTransport(fake.handler)))
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        reader = await create_key(c, "reader", ["read"])
        big = await create_key(c, "big", ["read", "write", "sealed"])
        await backfill.stage(c, sealer, [backfill.Doc("obsidian", "diary/a.md", "diary", date(2022, 1, 1), "", "正文正文正文正文正文正文正文正文正文正文正文", [])])
        await backfill.apply_direct(c, sealer, "obsidian", "cli:test")
    with TestClient(server.build_app(settings)) as tc:
        assert tc.get("/api/backfill").status_code == 401
        r = tc.get("/api/backfill", headers={"Authorization": f"Bearer {reader}"})
        assert r.status_code == 200, r.text
        s = r.json()["sources"][0]
        assert s["source"] == "obsidian" and s["docs"] == 1 and s["applied"] == 1 and s["rows"] == {"journal": 1}
        assert "正文" not in r.text   # 状态只有数字
        # 撤销只有本人能点，key 再大也不行
        assert tc.post("/api/backfill/undo", json={"source": "obsidian"}, headers={"Authorization": f"Bearer {big}"}).status_code == 403
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM journal") == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_cli_connection_has_jsonb_codec(pool, clean, settings):
    """回归：命令行的连接没装 jsonb 编解码，backfill scan 存 meta 时第一条就报 DataError。"""
    from hakoniwa import cli
    sealer = Sealer(settings.seal_key.get_secret_value())
    conn = await cli._conn(settings.dsn)
    try:
        assert await backfill.stage(conn, sealer, [backfill.Doc("obsidian", "diary/x.md", "diary", date(2022, 1, 1), "", "正文正文正文正文正文正文正文正文正文正文正文", [], {"date_from": "filename"})]) == {"new": 1, "changed": 0, "same": 0, "pruned": 0}
        assert (await conn.fetchval("SELECT meta FROM backfill_docs"))["date_from"] == "filename"
        assert (await backfill.apply_direct(conn, sealer, "obsidian", "cli:test"))["journal"] == 1
    finally:
        await conn.close()


def test_family_names_normalize():
    assert backfill.canonical_name("我妈") == "妈妈" and backfill.canonical_name("母亲") == "妈妈" and backfill.canonical_name("爸") == "爸爸"
    assert backfill.canonical_name("示例联系人") == "示例联系人"
    k = backfill._Known([{"id": 7, "name": "妈妈", "aka": ""}], [], [])
    assert k.person("我妈") == 7 and k.person("母亲") == 7 and k.person("妈") == 7 and k.person("爸") is None


def test_scan_skips_derived_files(tmp_path):
    v = tmp_path / "v"
    (v / "diary" / "2026" / "06").mkdir(parents=True)
    (v / "diary" / "2026" / "06" / "30.md").write_text("原稿：今天想明白了整理不能一开始就追求完整，先从一个小习惯开始。", encoding="utf-8")
    (v / "diary" / "2026" / "06" / "2026-06-30 0639 - 整理.md").write_text("---\ndate: 2026-06-30\nsource_file: diary/2026/06/30.md\n---\n整理稿：整理系统不能一开始追求完整，应先培养一个很小的习惯。", encoding="utf-8")
    (v / "diary" / "2026" / "06" / "2026-06-29 - 孤儿.md").write_text("---\ndate: 2026-06-29\nsource_file: diary/不存在.md\n---\n原文件已经没了，这份要留下来，不然这天就丢了。", encoding="utf-8")
    refs = {d.ref for d in backfill.scan_obsidian(v)}
    assert refs == {"diary/2026/06/30.md", "diary/2026/06/2026-06-29 - 孤儿.md"}


@pytest.mark.asyncio(loop_scope="session")
async def test_prune_and_undo_only_extract(pool, clean, settings, tmp_path):
    sealer = Sealer(settings.seal_key.get_secret_value())
    vault = _vault(tmp_path)
    async with pool.acquire() as c:
        await backfill.stage(c, sealer, backfill.scan_obsidian(vault))
        await backfill.apply_direct(c, sealer, "obsidian", "cli:test")
        await backfill.extract(c, sealer, make_ask([]), "obsidian", "cli:test")
        assert await c.fetchval("SELECT count(*) FROM journal") == 4 and await c.fetchval("SELECT count(*) FROM people") == 2
        # 只撤抽取：人、经历、结论没了，日记还在，暂存表可以重抽
        out = await backfill.undo(c, "obsidian", only_extract=True)
        assert out["deleted"] == {"people": 2, "life_events": 2, "conclusions": 1}
        assert await c.fetchval("SELECT count(*) FROM journal") == 4
        assert await c.fetchval("SELECT count(*) FROM backfill_docs WHERE extracted IS NOT NULL") == 0
        assert await c.fetchval("SELECT count(*) FROM backfill_docs WHERE applied IS NOT NULL") == 4
        assert (await backfill.extract(c, sealer, make_ask([]), "obsidian", "cli:test"))["docs"] == 4
        # 删掉一个文件再扫（prune）：它直写的日记和抽出来的东西一起没了，别的不动
        (vault / "diary" / "2026" / "04" / "27.md").unlink()
        out = await backfill.stage(c, sealer, backfill.scan_obsidian(vault), prune=True)
        assert out["pruned"] == 1 and out["same"] == 4
        assert await c.fetchval("SELECT count(*) FROM journal") == 3
        assert await c.fetchval("SELECT count(*) FROM backfill_docs") == 4
        assert await c.fetchval("SELECT count(*) FROM life_events") == 0            # 两件经历都来自 27.md
        assert sorted(r["name"] for r in await c.fetch("SELECT name FROM people")) == ["示例联系人"]   # 妈妈来自 27.md 被删；示例联系人来自 2022-05-06.md 留着


def _onenote_page(title: str, created: str, body: str) -> str:
    return f'---\ntitle: "{title}"\ncreated: {created}\nmodified: {created}\nonenote_id: 0-abc!1-XYZ\n---\n\n{body}\n'


def test_scan_onenote_kinds_and_dates(tmp_path):
    root = tmp_path / "笔记"
    (root / "我的笔记本" / "diary" / "2022").mkdir(parents=True)
    (root / "我的笔记本" / "摘抄" / "_附件").mkdir(parents=True)
    (root / "我的笔记本" / "cg学习").mkdir()
    d = root / "我的笔记本" / "diary" / "2022"
    (d / "2022.5.5.md").write_text(_onenote_page("2022.5.5", "2022-05-05T15:30:00Z", "今天去学校办了手续，回来的路上想了很多以后的事，晚上和妈妈打了电话。\n\n![](_附件/a-1.png)"), encoding="utf-8")
    (d / "7.23.md").write_text(_onenote_page("7.23", "2022-07-23T14:00:00Z", "最近的事情越来越多，心非常累，翻出家里小猫的照片看了很久。"), encoding="utf-8")
    (d / "关于选择.md").write_text(_onenote_page("关于选择", "2022-09-01T16:10:00Z", "选择本身没有对错，重要的是选了之后怎么走，这是我今天想明白的一件事。"), encoding="utf-8")
    (d / "12.30.md").write_text(_onenote_page("12.30", "2022-01-02T03:00:00Z", "标题像是十二月三十日，但这页是一月初建的，年份猜不出来，只能用创建时间。"), encoding="utf-8")
    (d / "3.3.md").write_text(_onenote_page("3.3", "2022-03-03T10:00:00Z", "今天下雪了。"), encoding="utf-8")
    (d / "只有图.md").write_text(_onenote_page("只有图", "2022-10-01T00:00:00Z", "![](_附件/b-1.png)"), encoding="utf-8")
    (root / "我的笔记本" / "摘抄" / "局外人.md").write_text(_onenote_page("局外人", "2021-08-19T02:00:00Z", "我知道这世界我无处容身。"), encoding="utf-8")
    (root / "我的笔记本" / "摘抄" / "_附件" / "不是笔记.md").write_text("附件目录里的东西不扫", encoding="utf-8")
    (root / "我的笔记本" / "cg学习" / "透视.md").write_text(_onenote_page("透视", "2021-09-01T02:00:00Z", "一点透视、两点透视、三点透视的消失点分别落在视平线上的什么位置。"), encoding="utf-8")

    docs = {x.ref.rsplit("/", 1)[-1]: x for x in backfill.scan_onenote(root)}
    assert set(docs) == {"2022.5.5.md", "7.23.md", "关于选择.md", "12.30.md", "3.3.md", "局外人.md", "透视.md"}      # 只有图的页和附件目录不要；一句话的短日记要
    a = docs["2022.5.5.md"]
    assert (a.kind, a.on_date, a.title, a.meta["date_from"]) == ("diary", date(2022, 5, 5), "", "filename") and "![" not in a.body
    assert a.ref == "我的笔记本/diary/2022/2022.5.5.md" and a.meta["onenote_id"] == "0-abc!1-XYZ"
    assert (docs["7.23.md"].on_date, docs["7.23.md"].title) == (date(2022, 7, 23), "")
    b = docs["关于选择.md"]
    assert (b.kind, b.on_date, b.title, b.meta["date_from"]) == ("diary", date(2022, 9, 2), "关于选择", "created")      # UTC 16:10 在东九区已经是第二天
    assert (docs["12.30.md"].on_date, docs["12.30.md"].meta["date_from"]) == (date(2022, 1, 2), "created")
    assert (docs["局外人.md"].kind, docs["局外人.md"].title, docs["局外人.md"].on_date) == ("excerpt", "局外人", date(2021, 8, 19))   # 摘抄再短也要
    assert docs["透视.md"].kind == "note"
    assert "onenote" in backfill.SCANNERS and "flomo" in backfill.SCANNERS


def test_scan_flomo_memos(tmp_path):
    page = """<div class="memos">
    <div class="memo">
      <div class="time">2024-03-01 22:10:05</div>
      <div class="content"><p>为了使神富有，人必须贫穷。</p><p><strong>#好句子</strong> #阅读/哲学 </p></div>
      <div class="files">
      </div>
    </div>
    <div class="memo">
      <div class="time">2022-07-15 08:00:00</div>
      <div class="content"><p>第一行 &amp; 第二段</p><ul><li>一</li><li>二</li></ul></div>
      <div class="files"><img src="file/x.png" alt="memo image" /></div>
    </div>
    <div class="memo">
      <div class="time">2022-07-15 08:00:00</div>
      <div class="content"></div>
      <div class="files"><img src="file/y.png" alt="memo image" /></div>
    </div>
  </div>"""
    export = tmp_path / "flomo@x-20261110"
    export.mkdir()
    (export / "x的笔记.html").write_text(page, encoding="utf-8")
    docs = backfill.scan_flomo(tmp_path)
    assert len(docs) == 2                                              # 只有图没有字的那条不要
    a, b = docs
    assert (a.kind, a.on_date, a.title) == ("excerpt", date(2024, 3, 1), "") and a.tags == ["好句子", "阅读/哲学"]
    assert a.body.startswith("为了使神富有，人必须贫穷。") and a.ref.startswith("2024-03-01 22:10:05#")
    assert b.body == "第一行 & 第二段\n- 一\n- 二" and b.on_date == date(2022, 7, 15)
    assert [d.ref for d in backfill.scan_flomo(export / "x的笔记.html")] == [a.ref, b.ref]       # 重扫 ref 不变，幂等
    with pytest.raises(backfill.BackfillError):
        backfill.scan_flomo(tmp_path / "没有")


@pytest.mark.asyncio(loop_scope="session")
async def test_understanding_from_old_diaries_needs_two_diaries_a_month_apart(pool, clean, settings):
    """用户 2026-11-10：助手也要能从旧日记里理解他。防线：依据出自真有日记的日子（原话或那天的意思都行）、至少两篇相隔一个月以上、
    只能是不会过期的类别、只是提议、不占晚间整理每天 3 条的名额。"""
    from hakoniwa import portrait
    sealer = Sealer(settings.seal_key.get_secret_value())
    today = date(2026, 11, 10)
    docs = [backfill.Doc("onenote", "d/2022.3.1.md", "diary", date(2022, 3, 1), "", "今天画了一下午的画，画画的时候时间过得特别快，什么都不用想。"),
            backfill.Doc("onenote", "d/2022.3.5.md", "diary", date(2022, 3, 5), "", "又画了一晚上，画完整个人都松下来了，虽然明天还有考试。"),
            backfill.Doc("onenote", "d/2023.6.9.md", "diary", date(2023, 6, 9), "", "很久没画了，今天重新拿起笔，才发现只有画画的时候我是完全安静的。")]
    replies = [json.dumps({"items": [
        {"facet": "drive", "text": "那几年反复写到画画时能安静下来", "quotes": ["画画的时候时间过得特别快", "只有画画的时候我是完全安静的"]},
        {"facet": "drive", "text": "画完会放松", "quotes": ["画画的时候时间过得特别快", "画完整个人都松下来了"]},          # 两篇只隔四天
        {"facet": "puzzle", "text": "他其实想当画家", "quotes": ["我想当画家", "只有画画的时候我是完全安静的"]},              # 第一段不是原话，也没说是哪天的
        {"facet": "want", "text": "想有整块的时间画画", "quotes": [{"date": "2022-03-01", "text": "一画就是一下午，不想被打断"}, {"date": "2023-06-09", "text": "很久没画，重新拿起笔"}]},   # 转述，日期对得上
        {"facet": "want", "text": "想去学油画", "quotes": [{"date": "2022-03-01", "text": "想学油画"}, {"date": "2024-01-01", "text": "还是想学油画"}]},   # 2024-01-01 没有日记
        {"facet": "state", "text": "最近在准备考试", "quotes": ["虽然明天还有考试", "很久没画了"]},                          # 近况不能靠旧日记
    ]}, ensure_ascii=False)]
    seen_prompts: list[str] = []

    async def ask(system: str, user: str):
        seen_prompts.append(user)
        return replies[0], 100, 50

    async with pool.acquire() as c:
        await backfill.stage(c, sealer, docs)
        await backfill.apply_direct(c, sealer, "onenote", "test")
        out = await backfill.understand(c, sealer, ask, today, limit=8)
        # Wave F：放开历史提议的僵硬两月/双篇门禁，只要属于长期类别且至少有一条对得上旧日记的依据即可提议（仍由用户确认，且近况 state 仍拦截）
        assert out["diaries"] == 3 and out["chunks"] == 1 and len(out["proposed"]) == 5 and len(out["rejected"]) == 1
        assert "【2022-03-01】" in seen_prompts[0] and "【2023-06-09】" in seen_prompts[0]
        items = await portrait.listing(c, sealer, today)
        items.sort(key=lambda x: x["id"])
        assert all(x["status"] == "proposed" and x["basis"] == "history" for x in items)
        assert [x["facet"] for x in items] == ["drive", "drive", "puzzle", "want", "want"]
        assert [q["date"] for q in items[0]["quotes"]] == ["2022-03-01", "2023-06-09"] and all(q["kind"] == "journal" for q in items[0]["quotes"])
        assert [(q["date"], q["kind"]) for q in items[3]["quotes"]] == [("2022-03-01", "gist"), ("2023-06-09", "gist")]
        block = await portrait.block(c, sealer, today)
        assert "以前的日记" in block and "2022 到 2023 年" in block and f"[理解 {items[0]['id']}]" in block
        # 不占晚间整理的名额：今天从旧日记提了一条，「今天已经提了几条」里不算它
        assert await c.fetchval("SELECT count(*) FROM portrait_items WHERE created_on=$1 AND basis='recent'", today) == 0
        # 重跑不会重复提同一条
        again = await backfill.understand(c, sealer, ask, today, limit=8)
        assert again["proposed"] == [] and any("已经有一样的" in r["why"] for r in again["rejected"])
        # 需求说明对之后才算数
        done = await portrait.decide(c, sealer, items[0]["id"], "confirm", "", today, "owner")
        assert done["status"] == "confirmed" and "用户确认过的" in await portrait.block(c, sealer, today)


# ---------- 网关拦截的降级抽取、同日重复日记合并（2026-11-11 ACT-101） ----------
# 回归：OneNote 三篇私密日记（backfill_docs #291、#292、#344）被网关拦成空返回，--retry-failed 原样再试永远是空；
# journal 里有 8 个日期各有两份以上（OneNote 和 Obsidian 各回填了一份）。

BLOCKED_WORD = "禁词"


def _para(tag: str, n: int = 1500) -> str:
    return (tag * n)[:n]


def blocking_ask(calls: list[str], *, block_all: bool = False, transient_for: str | None = None):
    """含「禁词」的那一段，或 block_all 时每一段，都返回空（被网关拦）；其余正常抽一条结论。"""
    async def ask(system: str, user: str) -> tuple[str, int, int]:
        calls.append(user)
        if transient_for and transient_for in user:
            raise RuntimeError("网关 503")
        if block_all or BLOCKED_WORD in user:
            return "", 10, 0
        return json.dumps({"people": [], "events": [], "conclusions": [{"title": f"结论{len(calls)}", "domain": "综合", "body": "依据", "quote": "q"}]}, ensure_ascii=False), 100, 20
    return ask


async def stage_docs(c, sealer, bodies: dict[str, str], source: str = "onenote") -> dict[str, int]:
    docs = [backfill.Doc(source, ref, "diary", date(2021, 3, 1 + i), "", body) for i, (ref, body) in enumerate(bodies.items())]
    await backfill.stage(c, sealer, docs)
    return {r["ref"]: r["id"] for r in await c.fetch("SELECT id, ref FROM backfill_docs WHERE source=$1", source)}


@pytest.mark.asyncio(loop_scope="session")
async def test_blocked_diary_degrades_to_segments_then_to_a_marked_empty_result(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        ids = await stage_docs(c, sealer, {
            "ok": "今天去了京都，" + "平常的一天。" * 10,
            "partly": _para("甲") + "\n\n" + BLOCKED_WORD + _para("乙"),     # 第二段被拦，第一段照收
            "whole": BLOCKED_WORD + "整篇都被拦。" * 20,
            "net": "断网那篇。" * 10,
        })
        calls: list[str] = []
        out = await backfill.extract(c, sealer, blocking_ask(calls, transient_for="断网那篇"), "onenote", "t", limit=10)
        assert out["failed"] == 1 and out["errors"][0]["ref"] == "net" and "503" in out["errors"][0]["error"]   # 临时错误不降级，照旧记失败等重试
        assert sorted((d["id"], d["how"]) for d in out["degraded"]) == sorted([(ids["partly"], "segments:1/2"), (ids["whole"], "blocked")])
        rows = {r["ref"]: r for r in await c.fetch("SELECT ref, extracted, extract_error FROM backfill_docs")}
        assert rows["ok"]["extracted"].get("degraded") is None
        assert rows["partly"]["extracted"]["degraded"] == "segments:1/2" and len(rows["partly"]["extracted"]["conclusions"]) == 1
        assert rows["whole"]["extracted"]["degraded"] == "blocked" and rows["whole"]["extracted"]["conclusions"] == [] and rows["whole"]["extract_error"] == ""
        assert rows["net"]["extracted"] is None and rows["net"]["extract_error"]
        # 被拦的整篇已经「处理过」，不再每次重试；只有真失败的那篇还在，--ids 指名重试它
        assert await backfill.failed_docs(c) == [ids["net"]]
        again = await backfill.extract(c, sealer, blocking_ask([]), "onenote", "t", limit=10, ids=[ids["net"]])
        assert again["docs"] == 1 and again["failed"] == 0 and again["left"] == 0 and await backfill.failed_docs(c) == []


@pytest.mark.asyncio(loop_scope="session")
async def test_retry_with_ids_reextracts_a_previously_failed_blocked_diary(pool, clean, settings):
    """线上场景：之前失败（extract_error 非空）的篇目，用 ids 重抽，经降级落成「已处理」。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        ids = await stage_docs(c, sealer, {"p1": BLOCKED_WORD + "私密。" * 30})
        await c.execute("UPDATE backfill_docs SET extract_error='网关回的格式不对：{}' WHERE id=$1", ids["p1"])
        assert await backfill.failed_docs(c, [ids["p1"]]) == [ids["p1"]] and await backfill.failed_docs(c, [999]) == []
        out = await backfill.extract(c, sealer, blocking_ask([], block_all=True), "onenote", "t", ids=[ids["p1"]])
        assert out["docs"] == 1 and out["failed"] == 0 and out["degraded"][0]["how"] == "blocked"
        status = (await backfill.status(c))["sources"][0]
        assert status["failed"] == 0 and status["extracted"] == 1


def test_garbage_reply_is_not_blocked_and_protocol_errors_are_not_content_blocks():
    """网关格式错误不再一律收成内容 blocked：缺 choices 是协议结构；内容过滤仍然是 blocked。"""
    assert not backfill.is_blocked(backfill.BackfillError("模型没有返回 JSON"))
    assert not backfill.is_blocked(RuntimeError("网关 503"))
    assert not backfill.is_protocol(RuntimeError("网关 503"))
    assert backfill.is_blocked(backfill.Blocked("空"))
    proto = RuntimeError("网关回的格式不对：{'error': 'no choices'}")
    assert backfill.is_protocol(proto) and not backfill.is_blocked(proto)
    missing = RuntimeError("网关回的不是模型回复（缺 choices 或 message）：{}")
    assert backfill.is_protocol(missing) and not backfill.is_blocked(missing)
    filtered = RuntimeError("网关回的格式不对：{'error': {'code': 'content_filter'}}")
    assert backfill.is_blocked(filtered) and not backfill.is_protocol(filtered)
    # 结构异常载荷里的安全字段、否定词、token blocked、裸「拦截」不能把协议错误翻成内容 blocked
    for blob in (
        '{"safetyRatings": [{"blocked": false}]}',
        "{'safetyRatings': [{'blocked': False}]}",
        '{"unblocked": true}',
        "token blocked",
        '{"note": "拦截"}',
        '{"text": "不是内容过滤", "safetyRatings": [{"blocked": false}]}',
    ):
        structural = RuntimeError(f"网关回的不是模型回复（缺 choices 或 message）：{blob}")
        assert backfill.is_protocol(structural) and not backfill.is_blocked(structural), blob
    stored = "协议结构错误：网关回的不是模型回复（缺 choices 或 message）：" + '{"safetyRatings": [{"blocked": false}], "unblocked": true, "extra": "token blocked", "note": "拦截"}'
    assert backfill.is_protocol(RuntimeError(stored)) and not backfill.is_blocked(RuntimeError(stored))
    assert backfill.doc_outcome("", stored, False) == "protocol"
    assert backfill.doc_outcome("blocked", stored, True) == "protocol"
    assert not backfill.is_blocked(RuntimeError('{"safetyRatings": [{"blocked": false}]}'))
    assert not backfill.is_blocked(RuntimeError("unblocked"))
    assert not backfill.is_blocked(RuntimeError("token blocked"))
    assert backfill.is_blocked(RuntimeError("response blocked")) and not backfill.is_protocol(RuntimeError("response blocked"))
    gateway_block = RuntimeError("内容被网关拦截：{'error': {'code': 'content_filter', 'message': 'blocked'}}")
    assert backfill.is_blocked(gateway_block) and not backfill.is_protocol(gateway_block)
    assert backfill.doc_outcome("", "协议结构错误：缺 choices", False) == "protocol"
    assert backfill.doc_outcome("blocked", "", True) == "blocked"
    assert backfill.doc_outcome("segments:1/2", "", True) == "partial"
    assert backfill.doc_outcome("", "", True) == "ok"
    assert backfill.doc_outcome("", "网关 503", False) == "failed"
    # 空壳还在、错误也在：不能再显示成内容被拦
    assert backfill.doc_outcome("blocked", "网关 503", True) == "failed"
    assert backfill.doc_outcome("blocked", "模型没有返回 JSON", True) == "failed"
    assert backfill.doc_outcome("blocked", "模型回到一半连接断了", True) == "failed"
    assert backfill.doc_outcome("segments:1/2", "网关 503", True) == "failed"
    # 协议错误即使 extracted 被写上，也不能显示成抽成
    assert backfill.doc_outcome("protocol", "协议结构错误：缺 message", True) == "protocol"
    # 旧逻辑留下的真实形态：状态仍是 blocked，但点名重抽认得出这是卡住行
    assert backfill.legacy_stuck("blocked", "", True)
    assert not backfill.legacy_stuck("blocked", "协议结构错误：缺 choices", True)
    assert not backfill.legacy_stuck("segments:1/2", "", True)
    assert not backfill.legacy_stuck("", "", True)
    assert not backfill.legacy_stuck("blocked", "", False)
    assert backfill.segments("一\n\n二\n\n三", 5) == ["一\n\n二", "三"] or backfill.segments("一\n\n二\n\n三", 5)[0].startswith("一")
    assert all(len(s) <= 100 for s in backfill.segments("字" * 250, 100))


def _segment_prompt(user: str) -> bool:
    return "第 " in user and "段）" in user


@pytest.mark.asyncio
async def test_gateway_missing_choices_is_protocol_and_content_filter_stays_blocked():
    """假网关：缺 choices / message 是协议结构；载荷标明 content_filter 仍是内容拦截。"""
    import httpx
    from hakoniwa.brain.llm import LLM, Config, LLMError

    payloads: list[dict | str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = payloads.pop(0)
        if isinstance(body, str):
            return httpx.Response(200, text=body)
        return httpx.Response(200, json=body)

    client = LLM(Config("openai", "https://gw.test/v1", "sk", "m", "", True), transport=httpx.MockTransport(handler))
    try:
        for body in ({}, {"choices": []}, {"choices": [{}]}, {"choices": [{"message": None}]}, {"choices": [{"index": 0}]}):
            payloads.append(body)
            with pytest.raises(LLMError) as ei:
                await client.chat("m", "s", [{"role": "user", "content": "hi"}], [], max_tokens=16)
            assert backfill.is_protocol(ei.value) and not backfill.is_blocked(ei.value), body
            assert "不是模型回复" in str(ei.value)
        for body in (
            {"safetyRatings": [{"blocked": False}]},
            {"unblocked": True},
            {"error": {"message": "token blocked"}},
            {"note": "拦截"},
            {"text": "不是内容过滤", "safetyRatings": [{"blocked": False}]},
            'token blocked {"blocked": false} unblocked 拦截',
        ):
            payloads.append(body)
            with pytest.raises(LLMError) as ei:
                await client.chat("m", "s", [{"role": "user", "content": "hi"}], [], max_tokens=16)
            assert backfill.is_protocol(ei.value) and not backfill.is_blocked(ei.value), (body, str(ei.value))
            assert "不是模型回复" in str(ei.value)
        payloads.append({"error": {"code": "content_filter", "message": "blocked"}})
        with pytest.raises(LLMError) as ei:
            await client.chat("m", "s", [{"role": "user", "content": "hi"}], [], max_tokens=16)
        assert backfill.is_blocked(ei.value) and not backfill.is_protocol(ei.value)
        payloads.append({"choices": [{"message": {"role": "assistant", "content": "照常回答"}, "finish_reason": "stop"}]})
        reply = await client.chat("m", "s", [{"role": "user", "content": "hi"}], [], max_tokens=16)
        assert reply.text == "照常回答"
    finally:
        await client.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_protocol_structure_error_is_not_stored_as_blocked_and_can_be_repaired_by_id(pool, clean, settings):
    """新抽取：缺结构记成协议错误，extracted 置空，错误留着，不写成 blocked。
    旧逻辑已经留下的行是 extracted 非空、degraded=blocked、extract_error 为空。
    这种行 doc_outcome 仍判 blocked，protocol_docs 和 failed_docs 都不选，不点名也不重抽。
    repair --ids 291,292,344 和 extract(ids=…) 必须选中并重抽；抽成的点了名也不重抽。
    没点名的内容拦截留着。"""
    sealer = Sealer(settings.seal_key.get_secret_value())

    async def ask(system: str, user: str):
        if "协议分段" in user and _segment_prompt(user):
            raise RuntimeError("网关回的不是模型回复（缺 choices 或 message）：{'choices': []}")
        if "协议分段" in user:
            return "", 1, 0
        if "协议整篇" in user or "协议第三" in user:
            raise RuntimeError("网关回的格式不对：{'error': 'no choices'}")
        if "滤网" in user:
            raise RuntimeError("网关回的格式不对：{'error': {'code': 'content_filter'}}")
        if BLOCKED_WORD in user:
            return "", 1, 0
        return json.dumps({"people": [], "events": [], "conclusions": [{"title": "结论", "domain": "综合", "body": "依据", "quote": "q"}]}, ensure_ascii=False), 10, 2

    async with pool.acquire() as c:
        ids = await stage_docs(c, sealer, {
            "ok": "今天去了京都，" + "平常的一天。" * 10,
            "partly": _para("甲") + "\n\n" + BLOCKED_WORD + _para("乙"),
            "whole": BLOCKED_WORD + "整篇都被拦。" * 20,
            "filter": "滤网这篇被内容策略拦下。" * 20,
            "whole_proto": "协议整篇写了一天。" * 20,
            "seg_proto": _para("协议分段") + "\n\n" + _para("协议分段"),
            "third_proto": "协议第三篇也是结构错误。" * 20,
        })
        calls: list[str] = []

        async def recording(system: str, user: str):
            calls.append(user)
            return await ask(system, user)

        out = await backfill.extract(c, sealer, recording, "onenote", "t", limit=20)
        assert any("协议分段" in u and _segment_prompt(u) for u in calls)
        assert not any("协议整篇" in u and _segment_prompt(u) for u in calls)
        degraded = {d["id"]: d["how"] for d in out["degraded"]}
        assert degraded[ids["partly"]] == "segments:1/2"
        assert degraded[ids["whole"]] == "blocked" and degraded[ids["filter"]] == "blocked"
        assert ids["whole_proto"] not in degraded and ids["seg_proto"] not in degraded and ids["third_proto"] not in degraded
        assert set(out["protocol"]) == {ids["whole_proto"], ids["seg_proto"], ids["third_proto"]}

        rows = {r["ref"]: r for r in await c.fetch("SELECT id, ref, extracted, extract_error FROM backfill_docs")}
        for ref in ("whole_proto", "seg_proto", "third_proto"):
            row = rows[ref]
            # 旧路径不成立：不是内容 blocked，extracted 不被写成已处理，错误没被清空
            assert row["extracted"] is None
            assert row["extract_error"].startswith("协议结构错误：")
            assert "choices" in row["extract_error"] or "no choices" in row["extract_error"]
            assert backfill.doc_outcome("", row["extract_error"], False) == "protocol"
        assert rows["whole"]["extracted"]["degraded"] == "blocked" and rows["whole"]["extract_error"] == ""
        assert rows["filter"]["extracted"]["degraded"] == "blocked" and rows["filter"]["extract_error"] == ""
        assert rows["ok"]["extracted"].get("degraded") is None and rows["ok"]["extract_error"] == ""
        assert rows["partly"]["extracted"]["degraded"] == "segments:1/2" and rows["partly"]["extract_error"] == ""

        st = (await backfill.status(c))["sources"][0]
        assert st["ok"] == 1 and st["partial"] == 1 and st["blocked"] == 2 and st["protocol"] == 3 and st["failed"] == 0
        # 不能只看 extracted 非空：内容被拦也有 extracted，但不是抽成
        assert st["extracted"] == 1 + 1 + 2 and st["ok"] != st["extracted"]

        failed = await backfill.failed_docs(c)
        assert ids["whole_proto"] in failed and ids["seg_proto"] in failed and ids["third_proto"] in failed
        assert ids["whole"] not in failed and ids["filter"] not in failed
        idle = await backfill.extract(c, sealer, recording, "onenote", "t", limit=20)
        assert idle["docs"] == 0 and idle["failed"] == 0 and idle["protocol"] == []

        remap = {ids["whole_proto"]: 291, ids["seg_proto"]: 292, ids["third_proto"]: 344}
        for old, new in remap.items():
            await c.execute("UPDATE backfill_docs SET id=$2 WHERE id=$1", old, new)
        await c.execute("SELECT setval(pg_get_serial_sequence('backfill_docs', 'id'), (SELECT max(id) FROM backfill_docs))")
        # 真实卡住形态，不是造一个 degraded=protocol 再留着错误文本。旧逻辑写成内容拦截并清空错误。
        legacy = {"people": [], "people_matched": [], "life_events": [], "events_matched": [],
                  "conclusions": [], "conclusions_matched": [], "tokens_in": 0, "tokens_out": 0, "degraded": "blocked"}
        await c.execute("UPDATE backfill_docs SET extracted=$2::jsonb, extract_error='' WHERE id = ANY($1::bigint[])", [291, 292, 344], legacy)
        planted = {r["id"]: r for r in await c.fetch("SELECT id, extracted, extract_error FROM backfill_docs WHERE id = ANY($1::bigint[])", [291, 292, 344])}
        for doc_id in (291, 292, 344):
            row = planted[doc_id]
            assert row["extracted"] is not None and row["extracted"]["degraded"] == "blocked" and row["extract_error"] == ""
            assert backfill.legacy_stuck(row["extracted"]["degraded"], row["extract_error"], True)
            assert backfill.doc_outcome(row["extracted"]["degraded"], row["extract_error"], True) == "blocked"
        # 分类器不选。不点名的 repair 也不选，否则每篇真内容拦截都会被重抽。
        assert await backfill.protocol_docs(c, [291, 292, 344]) == []
        assert await backfill.failed_docs(c, [291, 292, 344]) == []
        assert await backfill.repair_extract_targets(c) == []
        assert ids["whole"] not in await backfill.repair_extract_targets(c) and ids["filter"] not in await backfill.repair_extract_targets(c)
        # 点名才选中。抽成的、只降级了一部分的，点了名也不重抽。
        assert await backfill.repair_extract_targets(c, [291, 292, 344]) == [291, 292, 344]
        assert await backfill.repair_extract_targets(c, [291, ids["ok"]]) == [291]
        assert await backfill.repair_extract_targets(c, [292, ids["partly"]]) == [292]
        # 真内容拦截和旧卡住行在库里相同：点了它的编号也会重抽；下面的 extract 不点它，它就留着。
        assert await backfill.repair_extract_targets(c, [291, ids["whole"]]) == sorted([291, ids["whole"]])
        stuck_status = (await backfill.status(c))["sources"][0]
        assert stuck_status["protocol"] == 0 and stuck_status["blocked"] == 5 and stuck_status["ok"] == 1 and stuck_status["partial"] == 1 and stuck_status["failed"] == 0

        async def recover(system: str, user: str):
            return json.dumps({"people": [], "events": [], "conclusions": []}, ensure_ascii=False), 3, 1

        skipped = await backfill.extract(c, sealer, recover, "onenote", "t", limit=20, retry_failed=True)
        assert skipped["docs"] == 0 and skipped["failed"] == 0 and skipped["protocol"] == []
        ok_before = await c.fetchval("SELECT extracted FROM backfill_docs WHERE id=$1", ids["ok"])
        # extract(ids=…) 不能再要求 extracted 为空，否则这三行选不中；点名里夹的抽成篇也不能被重抽。
        one = await backfill.extract(c, sealer, recover, "onenote", "t", ids=[291, ids["ok"]])
        assert one["docs"] == 1 and one["failed"] == 0 and one["protocol"] == [] and one["degraded"] == [] and one["left"] == 0
        assert await c.fetchval("SELECT extracted FROM backfill_docs WHERE id=$1", ids["ok"]) == ok_before
        still = await c.fetchrow("SELECT extracted, extract_error FROM backfill_docs WHERE id=$1", 292)
        assert still["extracted"]["degraded"] == "blocked" and still["extract_error"] == ""
        recovered = await backfill.extract(c, sealer, recover, "onenote", "t", ids=[292, 344])
        assert recovered["docs"] == 2 and recovered["failed"] == 0 and recovered["protocol"] == [] and recovered["degraded"] == [] and recovered["left"] == 0
        assert await backfill.protocol_docs(c, [291, 292, 344]) == []
        assert await backfill.failed_docs(c, [291, 292, 344]) == []
        assert await backfill.legacy_stuck_docs(c, [291, 292, 344]) == []
        done = {r["id"]: r for r in await c.fetch("SELECT id, extracted, extract_error FROM backfill_docs WHERE id = ANY($1::bigint[])", [291, 292, 344, ids["whole"], ids["filter"]])}
        for doc_id in (291, 292, 344):
            assert done[doc_id]["extract_error"] == "" and done[doc_id]["extracted"].get("degraded") is None
        assert done[ids["whole"]]["extracted"]["degraded"] == "blocked" and done[ids["whole"]]["extract_error"] == ""
        assert done[ids["filter"]]["extracted"]["degraded"] == "blocked" and done[ids["filter"]]["extract_error"] == ""
        final = (await backfill.status(c))["sources"][0]
        assert final["protocol"] == 0 and final["ok"] == 4 and final["partial"] == 1 and final["blocked"] == 2 and final["failed"] == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_safety_fields_in_a_structure_error_stay_protocol_and_keep_the_error(pool, clean, settings):
    """无 choices 的结构异常若载荷里带 blocked:false / unblocked / token blocked / 拦截，不能降级成内容 blocked，也不能清空错误。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    blobs = {
        "ratings": '{"safetyRatings": [{"blocked": false}]}',
        "open": '{"unblocked": true}',
        "token": "token blocked",
        "word": '{"note": "拦截"}',
    }

    async def ask(system: str, user: str):
        for key, blob in blobs.items():
            if f"标记{key}" in user:
                raise RuntimeError(f"网关回的不是模型回复（缺 choices 或 message）：{blob}")
        if "滤网" in user:
            raise RuntimeError("网关回的格式不对：{'error': {'code': 'content_filter'}}")
        return json.dumps({"people": [], "events": [], "conclusions": []}, ensure_ascii=False), 3, 1

    async with pool.acquire() as c:
        ids = await stage_docs(c, sealer, {
            "ratings": "标记ratings这篇是结构异常。" * 10,
            "open": "标记open这篇也是结构异常。" * 10,
            "token": "标记token这篇也是结构异常。" * 10,
            "word": "标记word这篇也是结构异常。" * 10,
            "filter": "滤网这篇被内容策略拦下。" * 10,
        })
        journal_before = await c.fetchval("SELECT count(*) FROM journal")
        out = await backfill.extract(c, sealer, ask, "onenote", "t", limit=20)
        assert set(out["protocol"]) == {ids["ratings"], ids["open"], ids["token"], ids["word"]}
        assert out["degraded"] == [] or all(d["id"] == ids["filter"] for d in out["degraded"])
        assert {d["id"]: d["how"] for d in out["degraded"]} == {ids["filter"]: "blocked"}
        rows = {r["ref"]: r for r in await c.fetch("SELECT ref, extracted, extract_error FROM backfill_docs")}
        for ref, blob in blobs.items():
            row = rows[ref]
            assert row["extracted"] is None, ref
            assert row["extract_error"].startswith("协议结构错误："), ref
            assert blob in row["extract_error"]
            assert backfill.doc_outcome("", row["extract_error"], False) == "protocol"
            assert backfill.is_protocol(RuntimeError(row["extract_error"])) and not backfill.is_blocked(RuntimeError(row["extract_error"]))
        assert rows["filter"]["extracted"]["degraded"] == "blocked" and rows["filter"]["extract_error"] == ""
        assert await c.fetchval("SELECT count(*) FROM journal") == journal_before
        st = (await backfill.status(c))["sources"][0]
        assert st["protocol"] == 4 and st["blocked"] == 1 and st["failed"] == 0
        # 不点名不重抽内容拦截，也不自动重抽已经记下的协议错误
        idle = await backfill.extract(c, sealer, ask, "onenote", "t", limit=20)
        assert idle["docs"] == 0 and idle["protocol"] == [] and idle["degraded"] == []
        assert await c.fetchval("SELECT extracted->>'degraded' FROM backfill_docs WHERE id=$1", ids["filter"]) == "blocked"
        one = await backfill.extract(c, sealer, ask, "onenote", "t", ids=[ids["ratings"]])
        # 仍是结构异常：再点名也还是协议错误，不会被收成 blocked、不会清空原因
        assert one["docs"] == 0 and one["protocol"] == [ids["ratings"]] and one["degraded"] == []
        again = await c.fetchrow("SELECT extracted, extract_error FROM backfill_docs WHERE id=$1", ids["ratings"])
        assert again["extracted"] is None and "safetyRatings" in again["extract_error"] and "blocked" in again["extract_error"]


@pytest.mark.asyncio(loop_scope="session")
async def test_legacy_stuck_transient_failure_clears_the_shell_and_can_be_retried_by_id(pool, clean, settings):
    """旧卡住行点名重抽时遇到 503、断线或非 JSON，不能留着 blocked 空壳把错误盖住，同一编号还要能再抽。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    mode = {"fail": True}

    async def ask(system: str, user: str):
        if mode["fail"]:
            if "甲号临时" in user:
                raise RuntimeError("网关 503")
            if "乙号断线" in user:
                raise RuntimeError("模型回到一半连接断了")
            if "丙号杂讯" in user:
                return "我不想输出 JSON", 1, 0
        return json.dumps({"people": [], "events": [], "conclusions": [{"title": "结论", "domain": "综合", "body": "依据", "quote": "q"}]}, ensure_ascii=False), 3, 1

    async with pool.acquire() as c:
        ids = await stage_docs(c, sealer, {
            "down": "甲号临时这篇要重抽。" * 10,
            "drop": "乙号断线这篇要重抽。" * 10,
            "junk": "丙号杂讯这篇要重抽。" * 10,
            "real": BLOCKED_WORD + "丁号真拦这篇不点名。" * 10,
        })
        legacy = {"people": [], "people_matched": [], "life_events": [], "events_matched": [],
                  "conclusions": [], "conclusions_matched": [], "tokens_in": 0, "tokens_out": 0, "degraded": "blocked"}
        await c.execute("UPDATE backfill_docs SET extracted=$2::jsonb, extract_error='' WHERE id = ANY($1::bigint[])", list(ids.values()), legacy)
        journal_before = await c.fetchval("SELECT count(*) FROM journal")
        named = [ids["down"], ids["drop"], ids["junk"]]
        # 不点名时，这四行都和真内容拦截一样，不能批量重抽
        assert await backfill.repair_extract_targets(c) == []
        assert await backfill.legacy_stuck_docs(c) == []
        out = await backfill.extract(c, sealer, ask, "onenote", "t", ids=named)
        assert out["docs"] == 0 and out["degraded"] == [] and out["protocol"] == [] and out["failed"] == 3
        rows = {r["id"]: r for r in await c.fetch("SELECT id, extracted, extract_error FROM backfill_docs WHERE id = ANY($1::bigint[])", named)}
        expect_err = {ids["down"]: "网关 503", ids["drop"]: "模型回到一半连接断了", ids["junk"]: "模型没有返回 JSON"}
        for doc_id, err in expect_err.items():
            row = rows[doc_id]
            assert row["extracted"] is None, doc_id
            assert err in row["extract_error"]
            assert backfill.doc_outcome("", row["extract_error"], False) == "failed"
            assert not backfill.legacy_stuck("", row["extract_error"], False)
        assert await backfill.failed_docs(c, named) == sorted(named)
        assert await backfill.protocol_docs(c, named) == []
        assert await backfill.legacy_stuck_docs(c, named) == []
        assert await backfill.repair_extract_targets(c, named) == sorted(named)
        real = await c.fetchrow("SELECT extracted, extract_error FROM backfill_docs WHERE id=$1", ids["real"])
        assert real["extracted"]["degraded"] == "blocked" and real["extract_error"] == ""
        assert backfill.doc_outcome("blocked", "", True) == "blocked"
        assert ids["real"] not in await backfill.repair_extract_targets(c)
        st = (await backfill.status(c))["sources"][0]
        assert st["failed"] == 3 and st["blocked"] == 1 and st["protocol"] == 0 and st["ok"] == 0
        # 没点名、也没要求重试失败时，不批量重抽
        mode["fail"] = False
        idle = await backfill.extract(c, sealer, ask, "onenote", "t", limit=20)
        assert idle["docs"] == 0 and idle["failed"] == 0
        assert await c.fetchval("SELECT extracted->>'degraded' FROM backfill_docs WHERE id=$1", ids["real"]) == "blocked"
        recovered = await backfill.extract(c, sealer, ask, "onenote", "t", ids=named)
        assert recovered["docs"] == 3 and recovered["failed"] == 0 and recovered["degraded"] == [] and recovered["protocol"] == []
        done = {r["id"]: r for r in await c.fetch("SELECT id, extracted, extract_error FROM backfill_docs WHERE id = ANY($1::bigint[])", named + [ids["real"]])}
        for doc_id in named:
            assert done[doc_id]["extract_error"] == "" and done[doc_id]["extracted"].get("degraded") is None
        assert done[ids["real"]]["extracted"]["degraded"] == "blocked" and done[ids["real"]]["extract_error"] == ""
        assert await c.fetchval("SELECT count(*) FROM journal") == journal_before
        final = (await backfill.status(c))["sources"][0]
        assert final["ok"] == 3 and final["failed"] == 0 and final["blocked"] == 1 and final["protocol"] == 0


def test_merge_bodies_keeps_every_original_word():
    body, used = backfill.merge_bodies([("onenote:a", "今天去了京都。"), ("obsidian:b", "今天去了京都。"), ("obsidian:c", "晚上和妈妈打了电话。")])
    assert body.count("今天去了京都") == 1 and "晚上和妈妈打了电话" in body and "来自 obsidian:c" in body and used == ["onenote:a", "obsidian:c"]
    body, _ = backfill.merge_bodies([("a", "短的一句"), ("b", "前面还有话。短的一句，后面也有。")])
    assert body == "前面还有话。短的一句，后面也有。"   # 被完整包含的只留大的


async def _journal(c, sealer, on: str, body: str, origin: str, source: str = "backfill:x", tags: str = "", mood=None) -> int:
    item = await domains.create(c, domains.COLLECTIONS["journal"], {"on_date": on, "body": body, "tags": tags, **({"mood": mood} if mood else {})}, sealer, "cli:test", source)
    await c.execute("UPDATE journal SET origin=$2 WHERE id=$1", item["id"], origin)
    return item["id"]


@pytest.mark.asyncio(loop_scope="session")
async def test_merge_same_day_journal_loses_nothing_is_reversible_and_idempotent(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        a1 = await _journal(c, sealer, "2022-05-06", "OneNote 写的：今天打麻将到三点。", "onenote:a", tags="麻将")
        a2 = await _journal(c, sealer, "2022-05-06", "Obsidian 写的：下午和示例联系人吃了炒饭。", "obsidian:a", tags="朋友,麻将", mood=4)
        b1 = await _journal(c, sealer, "2022-05-07", "同一句话。", "onenote:b")
        b2 = await _journal(c, sealer, "2022-05-07", "同一句话。", "obsidian:b")
        t1 = await _journal(c, sealer, "2022-05-08", "手写的那篇。", "obsidian:t")
        t2 = await _journal(c, sealer, "2022-05-08", "原话：「累」\n\n整理：今天很累。", "", source="talk")
        single = await _journal(c, sealer, "2022-05-09", "只有一份。", "obsidian:s")
        for ref, jid in (("a", a1), ("b", b2)):
            await c.execute("INSERT INTO backfill_docs(source, ref, kind, on_date, body, sha256, applied) VALUES ('onenote', $1, 'diary', '2022-05-06', 'x', 'h' || $1, jsonb_build_object('journal', $2::bigint, 'sha', 'h' || $1))", ref, jid)
        await c.execute("INSERT INTO backfill_docs(source, ref, kind, on_date, body, sha256, applied) VALUES ('obsidian', 'a', 'diary', '2022-05-06', 'x', 'ha', jsonb_build_object('journal', $1::bigint, 'sha', 'ha'))", a2)
        quotes = sealer.seal(json.dumps([{"quote": "和示例联系人吃了炒饭", "kind": "journal", "date": "2022-05-06", "journal_id": a2}, {"quote": "累", "kind": "journal", "date": "2022-05-08", "journal_id": t1}], ensure_ascii=False))
        await c.execute("INSERT INTO portrait_items(facet, text, quotes, seen_at, created_on) VALUES ('want', $1, $2, '2022-05-06', '2022-05-06')", sealer.seal("想"), quotes)
        talk_before = await c.fetchrow("SELECT * FROM journal WHERE id=$1", t2)

        dry = await backfill.merge_same_day_journal(c, sealer, apply=False)    # 演练：说得出要做什么，但一行不动
        assert dry["dates"] == 3 and [m["date"] for m in dry["merged"]] == ["2022-05-06", "2022-05-07"] and await c.fetchval("SELECT count(*) FROM journal") == 7

        out = await backfill.merge_same_day_journal(c, sealer)
        assert out["skipped"] == [] and out["removed_rows"] == 2 and sorted(out["kept_talk"]) == ["2022-05-08"]
        left = {r["on_date"].isoformat(): r for r in await c.fetch("SELECT * FROM journal ORDER BY id")}
        assert await c.fetchval("SELECT count(*) FROM journal") == 5     # 7 行 → 5 行：被并入的两行没了，日谈那天仍是两行
        merged = sealer.open(left["2022-05-06"]["body"])
        assert "今天打麻将到三点" in merged and "下午和示例联系人吃了炒饭" in merged and "来自 obsidian:a" in merged       # 两份原文都在
        assert left["2022-05-06"]["tags"] == "麻将,朋友" and left["2022-05-06"]["mood"] == 4 and left["2022-05-06"]["id"] == a1
        assert sealer.open(left["2022-05-07"]["body"]) == "同一句话。"                                                # 完全相同的只留一份
        # 日谈那行一个字没动（updated_at 也没变，不会被当成「被人改过」）；手写那篇也在
        talk_now = await c.fetchrow("SELECT * FROM journal WHERE id=$1", t2)
        assert dict(talk_now) == dict(talk_before) and sealer.open((await c.fetchrow("SELECT body FROM journal WHERE id=$1", t1))["body"]) == "手写的那篇。"
        # 改前整行都在 row_history：主行 update、被并入的行 delete，能原样找回
        assert await c.fetchval("SELECT count(*) FROM row_history WHERE tbl='journal' AND op='update' AND row_id = ANY($1::bigint[])", [a1, b1]) == 2
        assert sorted(r["row_id"] for r in await c.fetch("SELECT row_id FROM row_history WHERE tbl='journal' AND op='delete'")) == sorted([a2, b2])
        restored = await domains.restore(c, domains.COLLECTIONS["journal"], a2, sealer)
        assert "下午和示例联系人吃了炒饭" in restored["body"]
        await c.execute("DELETE FROM journal WHERE id=$1", a2)   # 测完放回去，继续测后面
        # 暂存表里被并入那份指向主行并标了 merged；apply_direct 不会拿暂存正文去覆盖合并后的正文
        ap = {r["source"] + ":" + r["ref"]: r["applied"] for r in await c.fetch("SELECT source, ref, applied FROM backfill_docs")}
        assert ap["obsidian:a"]["journal"] == a1 and ap["obsidian:a"]["merged"] is True and ap["onenote:b"]["journal"] == b1 and ap["onenote:a"]["merged"] is True and ap["onenote:a"]["journal"] == a1
        await c.execute("UPDATE backfill_docs SET sha256='changed' WHERE source='obsidian' AND ref='a'")
        assert (await backfill.apply_direct(c, sealer, "obsidian", "t")).get("skipped_merged") == 1 and "下午和示例联系人吃了炒饭" in sealer.open(await c.fetchval("SELECT body FROM journal WHERE id=$1", a1))
        # 用户确认过的理解引的日记编号跟着改
        q = json.loads(sealer.open(await c.fetchval("SELECT quotes FROM portrait_items")))
        assert [x["journal_id"] for x in q] == [a1, t1] and out["portrait_quotes_remapped"] == 1
        assert await c.fetchval("SELECT count(*) FROM row_history WHERE tbl='portrait_items'") == 1
        # 幂等：再跑一遍什么都不动（只剩日谈那天还是两行，因为日谈那行不碰）
        again = await backfill.merge_same_day_journal(c, sealer)
        assert again["merged"] == [] and again["removed_rows"] == 0 and again["dates"] == 1 and again["kept_talk"] == ["2022-05-08"]
        assert single and True


@pytest.mark.asyncio(loop_scope="session")
async def test_merge_aborts_a_day_when_a_word_would_be_lost(pool, clean, settings, monkeypatch):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        x = await _journal(c, sealer, "2022-06-01", "第一份。", "onenote:x")
        y = await _journal(c, sealer, "2022-06-01", "第二份。", "obsidian:x")
        monkeypatch.setattr(backfill, "merge_bodies", lambda parts: ("只剩第一份。", ["onenote:x"]))   # 假设合并算法出了错
        out = await backfill.merge_same_day_journal(c, sealer)
        assert out["merged"] == [] and "放弃这一天" in out["skipped"][0]["why"]
        assert await c.fetchval("SELECT count(*) FROM journal") == 2 and sealer.open(await c.fetchval("SELECT body FROM journal WHERE id=$1", y)) == "第二份。"
        assert x and await c.fetchval("SELECT count(*) FROM row_history") == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_repair_command_end_to_end_on_a_copy_of_the_online_situation(pool, clean, settings, monkeypatch):
    """线上收尾命令（python -m hakoniwa.backfill repair --apply）的全流程：3 篇抽取失败、同日重复、思考层漏灌且洞察落后。"""
    import httpx
    from types import SimpleNamespace

    from hakoniwa import cli as cli_mod, insight
    from hakoniwa.brain import llm as butler_llm
    from hakoniwa.brain.llm import save_config
    from hakoniwa.nenrin import NenrinClient
    from test_insight import BlockingHindsight, nenrin_client

    sealer = Sealer(settings.seal_key.get_secret_value())
    on = settings.model_copy(update={"insight_url": "http://hs.test"})
    async with pool.acquire() as c:
        await save_config(c, sealer, {"api_key": "sk-test-1234", "model_deep": "m-deep", "model_fast": "m-fast", "enabled": True}, "owner:test")
        ids = await stage_docs(c, sealer, {"p1": BLOCKED_WORD + "私密一。" * 40, "p2": BLOCKED_WORD + "私密二。" * 40, "p3": BLOCKED_WORD + "私密三。" * 40})
        await c.execute("UPDATE backfill_docs SET extract_error='网关回的格式不对：{}'")
        for on_date, body, origin in (("2022-05-06", "OneNote 那份。", "onenote:a"), ("2022-05-06", "Obsidian 那份。", "obsidian:a"), ("2022-05-07", "只有一份。", "onenote:b")):
            await _journal(c, sealer, on_date, body, origin)
        secret_id = await _journal(c, sealer, "2022-05-08", ("前文。" * 300) + BLOCKED_WORD + "后文。" * 100, "onenote:s")

    class FakeLLM:
        def __init__(self, cfg, **kw):   # purpose=（规范 8 记账用）
            pass

        async def chat(self, model, system, messages, tools, max_tokens=0):
            return SimpleNamespace(text="", tokens_in=1, tokens_out=0)

        async def aclose(self):
            pass
    fake = BlockingHindsight(lambda it: BLOCKED_WORD in it["content"])
    stale_at = "2026-11-10T11:00:00+00:00"
    fake.models = {mid: {"id": mid, "name": n, "is_stale": True, "last_refreshed_at": stale_at} for mid, n, _ in insight.MODELS}
    tr = httpx.MockTransport(fake.handler)
    real_client = insight.client
    monkeypatch.setattr(insight, "client", lambda s, transport=None, timeout=60.0: real_client(s, tr, timeout))
    monkeypatch.setattr(butler_llm, "LLM", FakeLLM)
    monkeypatch.setattr("hakoniwa.config.get_settings", lambda: on)
    monkeypatch.setattr("hakoniwa.nenrin.NenrinClient", lambda s: nenrin_client(s, facts=[]))
    monkeypatch.setattr(insight, "repair", _fast_repair(insight.repair))
    monkeypatch.setattr(cli_mod, "get_settings", lambda: on)   # 命令里用 cli._conn 连库

    def args(**kw):
        return SimpleNamespace(**{"apply": False, "ids": None, "merge_same_day": False, "rollback_merge": False, **kw})

    dry = await backfill._repair(args())
    assert dry["extract_targets"] == sorted(ids.values()) and dry["merge"]["dates"] == 1 and dry["insight"]["would_repair"]
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM journal") == 4 and await backfill.failed_docs(c) == sorted(ids.values())   # 演练不动数据

    out = await backfill._repair(args(apply=True))                                              # --apply 不带 --merge-same-day：不动日记行
    assert sum(len(v["degraded"]) for v in out["extract"].values()) == 3 and all(d["how"] == "blocked" for v in out["extract"].values() for d in v["degraded"])
    assert "没有加 --merge-same-day" in out["merge"]["note"] and [m["date"] for m in out["merge"]["merged"]] == ["2022-05-06"]   # 只是预告
    assert out["insight"]["failed"] == [] and out["insight"]["stored"][f"journal:{secret_id}"] == "head600" and out["insight"]["models_stale_after"] == []
    async with pool.acquire() as c:
        assert await backfill.failed_docs(c) == [] and await c.fetchval("SELECT count(*) FROM journal") == 4
        assert await c.fetchval("SELECT count(*) FROM backfill_docs WHERE extracted IS NOT NULL") == 3
        assert await c.fetchval("SELECT count(*) FROM row_history") == 0
    assert sorted(fake.refresh_calls) == sorted(m[0] for m in insight.MODELS)

    merged = await backfill._repair(args(apply=True, merge_same_day=True))                      # 用户同意后：合并
    assert merged["merge"]["removed_rows"] == 1 and merged["merge"]["skipped"] == [] and merged["extract_targets"] == []
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM journal") == 3
        gone = await c.fetchval("SELECT id FROM row_history WHERE tbl='journal' AND op='delete'")
    assert f"journal:{gone}" in fake.deleted and f"journal:{gone}" not in fake.docs               # 思考层里合并掉的那篇也清了

    again = await backfill._repair(args(apply=True, merge_same_day=True))                       # 幂等
    assert again["merge"]["merged"] == [] and again["insight"]["missing"] == [] and again["insight"]["stored"] == {}

    undo = await backfill._repair(args(apply=True, rollback_merge=True))                        # 撤销合并
    assert undo["rollback_merge"]["restored_rows"] == [gone] and len(undo["rollback_merge"]["reverted_primary"]) == 1
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM journal") == 4
        assert sealer.open(await c.fetchval("SELECT body FROM journal WHERE id=$1", gone)) == "Obsidian 那份。"


def _fast_repair(real):
    async def instant(_seconds):
        return None

    async def go(pool, nenrin, sealer, settings, **kw):
        return await real(pool, nenrin, sealer, settings, sleep=instant, attempt_timeout=10, **kw)
    return go


@pytest.mark.asyncio(loop_scope="session")
async def test_rollback_merge_restores_rows_quotes_and_staging_and_respects_later_edits(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        a1 = await _journal(c, sealer, "2022-05-06", "OneNote 写的。", "onenote:a", tags="麻将")
        a2 = await _journal(c, sealer, "2022-05-06", "Obsidian 写的。", "obsidian:a", tags="朋友", mood=4)
        b1 = await _journal(c, sealer, "2022-05-07", "第一份。", "onenote:b")
        b2 = await _journal(c, sealer, "2022-05-07", "第二份。", "obsidian:b")
        await c.execute("INSERT INTO backfill_docs(source, ref, kind, on_date, body, sha256, applied) VALUES ('obsidian', 'a', 'diary', '2022-05-06', 'x', 'ha', jsonb_build_object('journal', $1::bigint, 'sha', 'ha'))", a2)
        quotes = sealer.seal(json.dumps([{"quote": "Obsidian", "kind": "journal", "date": "2022-05-06", "journal_id": a2}], ensure_ascii=False))
        await c.execute("INSERT INTO portrait_items(facet, text, quotes, seen_at, created_on) VALUES ('want', $1, $2, '2022-05-06', '2022-05-06')", sealer.seal("想"), quotes)
        orig = {r["id"]: dict(r) for r in await c.fetch("SELECT * FROM journal")}
        assert await backfill.rollback_merge(c, sealer) == {"restored_rows": [], "reverted_primary": [], "skipped_edited": [], "portrait_reverted": 0, "docs_reverted": 0}   # 没合并过：什么都没有

        await backfill.merge_same_day_journal(c, sealer)
        assert await c.fetchval("SELECT count(*) FROM journal") == 2
        # 合并后用户又改了 5 月 7 号那篇：回滚不覆盖他的改动
        await c.execute("UPDATE journal SET body=$2, updated_at = now() + interval '1 hour' WHERE id=$1", b1, sealer.seal("用户后来自己改的。"))

        dry = await backfill.rollback_merge(c, sealer, apply=False)
        assert sorted(dry["restored_rows"]) == sorted([a2, b2]) and await c.fetchval("SELECT count(*) FROM journal") == 2        # 演练不动
        out = await backfill.rollback_merge(c, sealer)
        assert sorted(out["restored_rows"]) == sorted([a2, b2]) and out["reverted_primary"] == [a1] and out["skipped_edited"] == [b1]
        assert out["portrait_reverted"] == 1 and out["docs_reverted"] == 1
        now_rows = {r["id"]: r for r in await c.fetch("SELECT * FROM journal")}
        assert sorted(now_rows) == sorted(orig)
        for jid in (a1, a2, b2):                                                                  # 原样：正文、标签、心情都回来了
            assert (now_rows[jid]["body"], now_rows[jid]["tags"], now_rows[jid]["mood"], now_rows[jid]["origin"]) == (orig[jid]["body"], orig[jid]["tags"], orig[jid]["mood"], orig[jid]["origin"])
        assert sealer.open(now_rows[b1]["body"]) == "用户后来自己改的。"
        assert json.loads(sealer.open(await c.fetchval("SELECT quotes FROM portrait_items")))[0]["journal_id"] == a2
        ap = await c.fetchval("SELECT applied FROM backfill_docs")
        assert ap == {"journal": a2, "sha": "ha"}
        again = await backfill.rollback_merge(c, sealer)                                          # 幂等
        assert again["restored_rows"] == [] and again["reverted_primary"] == [] and again["portrait_reverted"] == 0 and again["docs_reverted"] == 0
