"""她把文件交给他（计划阶段 4.5，2026-11-16）。

和「她发图」（tests/test_reply_images.py）同一条路：她在回复里写 Markdown 链接 [文件名](她电脑上的路径)，常驻进程读出来
随 done 带走，桥接客户端随 complete 给云端，云端存进 chat_files、把路径换成 /api/chat/files/<id>，他点了就下载。
白名单后缀（pdf、csv、tsv、md、txt、json、zip、docx、xlsx）、单个 20MB、一条最多 3 个；隐藏目录和像钥匙的文件不带。
"""

from __future__ import annotations

import asyncio
import base64
import tempfile
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from hakoniwa import nijika_bridge, server
from hakoniwa.seal import Sealer

from test_reply_images import _CloudHTTP, _client, _daemon, _FlakyHTTP, _img, _new_chat_task

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
ZIP = b"PK\x05\x06" + b"\x00" * 18          # 空 zip


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def test_daemon_picks_whitelisted_files_and_says_why_not(tmp_path):
    mod = _daemon()
    home = tmp_path / "home" / "niji"
    (home / "out").mkdir(parents=True)
    (home / ".hermes").mkdir()
    (home / "out" / "月度账单 (11月).csv").write_text("日期,金额\n2026-11-01,1200\n", encoding="utf-8")
    (home / "out" / "report.pdf").write_bytes(PDF)
    (home / "out" / "pack.zip").write_bytes(ZIP)
    (home / "out" / "fake.pdf").write_text("不是 pdf", encoding="utf-8")
    (home / "out" / "bin.txt").write_bytes(b"\x00\x01\x02")
    (home / ".hermes" / "auth.json").write_text('{"x": 1}', encoding="utf-8")
    (home / "out" / "api_keys.txt").write_text("k", encoding="utf-8")
    (home / "out" / "big.txt").write_text("x" * 2048, encoding="utf-8")
    orig_png = _img("PNG", size=(1206, 2622), color=(250, 210, 120))
    (home / "out" / "pic.png").write_bytes(orig_png)
    (home / "out" / "wall.png").write_bytes(orig_png)
    (home / "out" / "fake.png").write_text("不是真图", encoding="utf-8")
    reply = "\n".join([
        "账单和报告都在这：",
        "[11 月账单](~/out/月度账单 (11月).csv)",
        f"[报告]({home}/out/report.pdf)",
        "[打包](~/out/pack.zip \"标题\")",
        "[壁纸原图](~/out/wall.png)",
        "[冒充图](~/out/fake.png)",
        "[冒充 pdf](~/out/fake.pdf)",
        "[二进制当文本](~/out/bin.txt)",
        "[登录信息](~/.hermes/auth.json)",
        "[钥匙](~/out/api_keys.txt)",
        "[网址](https://example.com/a.pdf)",
        "[箱庭地址](/api/chat/files/abc)",
        "[目录](~/out/)",
        "![图片走图片那条](~/out/pic.png)",
        "[不存在](~/out/none.md)",
    ])
    got = mod.collect_reply_files(reply, home=home, roots=(home,), max_files=6)
    by_path = {g["path"]: g for g in got}
    assert set(by_path) == {"~/out/月度账单 (11月).csv", f"{home}/out/report.pdf", "~/out/pack.zip", "~/out/wall.png",
                            "~/out/fake.png", "~/out/fake.pdf", "~/out/bin.txt", "~/.hermes/auth.json",
                            "~/out/api_keys.txt", "~/out/none.md"}
    assert base64.b64decode(by_path["~/out/月度账单 (11月).csv"]["b64"]).decode() == "日期,金额\n2026-11-01,1200\n"
    assert by_path["~/out/月度账单 (11月).csv"]["name"] == "月度账单 (11月).csv"
    assert base64.b64decode(by_path[f"{home}/out/report.pdf"]["b64"]) == PDF and by_path["~/out/pack.zip"].get("b64")
    assert base64.b64decode(by_path["~/out/wall.png"]["b64"]) == orig_png
    assert by_path["~/out/fake.png"]["why"] == "内容和后缀对不上"
    assert by_path["~/out/fake.pdf"]["why"] == "内容和后缀对不上" and by_path["~/out/bin.txt"]["why"] == "内容和后缀对不上"
    assert by_path["~/.hermes/auth.json"]["why"] == "不在能读的目录里"            # 隐藏目录一律不带
    assert by_path["~/out/api_keys.txt"]["why"] == "看着像钥匙或登录信息"
    assert by_path["~/out/none.md"]["why"] == "没找到这个文件"

    # 个数、单个大小、和图共用的总预算
    two = mod.collect_reply_files("[a](~/out/report.pdf)\n[b](~/out/pack.zip)\n[c](~/out/big.txt)", home=home, roots=(home,), max_files=2)
    assert [bool(g.get("b64")) for g in two] == [True, True, False] and two[2]["why"] == "一次最多带 2 个"
    small = mod.collect_reply_files("[c](~/out/big.txt)", home=home, roots=(home,), max_bytes=1024)
    assert small[0]["why"].startswith("超过")
    tight = mod.collect_reply_files("[c](~/out/big.txt)", home=home, roots=(home,), budget=100)
    assert tight[0]["why"] == "这一轮带的东西加起来太大"


def test_she_is_told_how_to_hand_over_a_file():
    rule = _daemon().USER_CHAT_AUTONOMY_RULE
    assert "[文件名](完整路径)" in rule and "含原图文件" in rule and "下载" in rule


@pytest.mark.asyncio(loop_scope="session")
async def test_client_carries_files_and_drops_them_before_losing_the_text():
    mod = _client()
    files = [{"path": "~/a.csv", "name": "a.csv", "b64": "x" * 4_000_000}]
    payload = {"task_id": 1, "status": "done", "reply": "[a](~/a.csv)", "reply_files": files}
    assert mod.complete_timeout_sec(payload) == 40.0
    http = _FlakyHTTP([urllib.error.HTTPError("http://x", 413, "too large", None, None)])  # type: ignore[arg-type]
    c = mod.NijikaBridgeClient(http_client=http, complete_retry_base_sec=0.0, complete_max_retries=4)
    assert await c._post_complete_with_retry(dict(payload)) == {"ok": True}
    assert ["reply_files" in p for p, _ in http.sent] == [True, False] and http.sent[-1][0]["reply"] == "[a](~/a.csv)"


@pytest.mark.asyncio(loop_scope="session")
async def test_complete_stores_files_encrypted_and_rewrites_links(pool, clean, settings):
    seal = Sealer(settings.seal_key.get_secret_value())
    rid, tid = await _new_chat_task(pool, seal, said="把 11 月账单导出成 csv 给我")
    csv = "日期,金额\n2026-11-01,1200\n".encode()
    wall_png = _img("PNG", size=(1206, 2622), color=(235, 200, 120))
    reply = "\n".join([
        "导出好了：[11 月账单](/srv/niji/out/bill.csv)，原始报告 [报告](/srv/niji/out/r.pdf)。",
        "压缩包没带上：[打包](/srv/niji/out/p.zip)",
        "这个是冒充的：[假的](/srv/niji/out/fake.pdf)",
        "原图：[壁纸原图.png](/srv/niji/out/wall.png)",
        "普通链接 [文档](https://example.com/doc) 和代码路径 `~/out/bill.csv` 不动。",
    ])
    body = {"task_id": tid, "run_id": rid, "status": "done", "reply": reply,
            "reply_files": [{"path": "/srv/niji/out/bill.csv", "name": "bill.csv", "b64": _b64(csv)},
                            {"path": "/srv/niji/out/r.pdf", "name": "r.pdf", "b64": _b64(PDF)},
                            {"path": "/srv/niji/out/wall.png", "name": "wall.png", "b64": _b64(wall_png)},
                            {"path": "/srv/niji/out/p.zip", "name": "p.zip", "why": "超过 20MB"},
                            {"path": "/srv/niji/out/fake.pdf", "name": "fake.pdf", "b64": _b64(b"not a pdf")}]}
    out = await nijika_bridge.complete_task(pool, seal, SimpleNamespace(live_runs={}), body)
    assert out["ok"] and out["status"] == "done"
    from hakoniwa import blobstore
    async with pool.acquire() as c:
        files = {seal.open(r["name"]): r for r in await c.fetch("SELECT id, name, mime, size, data, blob_key FROM chat_files")}
        summary = seal.open(await c.fetchval("SELECT summary FROM butler_runs WHERE id=$1", rid))
    assert set(files) == {"bill.csv", "r.pdf", "wall.png"}
    assert files["bill.csv"]["mime"] == "text/csv" and files["bill.csv"]["data"] is None
    assert files["wall.png"]["mime"] == "image/png" and files["wall.png"]["size"] == len(wall_png)
    assert blobstore.get(files["wall.png"]["blob_key"], "chat_files", sealer=seal, blob_dir=settings.blob_dir) == wall_png
    assert blobstore.get(files["bill.csv"]["blob_key"], "chat_files", sealer=seal, blob_dir=settings.blob_dir) == csv
    assert blobstore.blob_path(files["bill.csv"]["blob_key"], "chat_files", blob_dir=settings.blob_dir).read_bytes().startswith(b"enc:v1:")
    assert f"[11 月账单](/api/chat/files/{files['bill.csv']['id']})" in summary
    assert f"[报告](/api/chat/files/{files['r.pdf']['id']})" in summary
    assert f"[壁纸原图.png](/api/chat/files/{files['wall.png']['id']})" in summary
    assert "打包（文件没带过来：超过 20MB）" in summary and "假的（文件没带过来：内容和后缀对不上）" in summary
    assert "/srv/niji" not in summary and "[文档](https://example.com/doc)" in summary and "`~/out/bill.csv`" in summary

    # 他点了：csv 下载，pdf 在浏览器里看
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        h = {"Origin": settings.origin}
        got = tc.get(f"/api/chat/files/{files['bill.csv']['id']}", headers=h)
        assert got.status_code == 200 and got.content == csv and got.headers["content-disposition"].startswith("attachment;")
        pdf = tc.get(f"/api/chat/files/{files['r.pdf']['id']}", headers=h)
        assert pdf.headers["content-disposition"].startswith("inline;")


def test_streaming_text_hides_local_file_paths_but_keeps_the_name():
    shown = nijika_bridge.strip_local_images("账单在这 [11 月账单](/srv/niji/out/bill.csv)，网址 [文档](https://example.com/x) 照旧")
    assert shown == "账单在这 11 月账单，网址 [文档](https://example.com/x) 照旧"
    assert nijika_bridge.strip_local_images("[](~/out/a.md)") == "a.md"


def test_own_file_links_survive_the_public_reply_scrub():
    fid = "AbC_d-12"
    text = f"好了。[账单](/api/chat/files/{fid})"
    assert nijika_bridge.public_reply(text) == text


def test_secretish_name_allows_normal_docs_and_blocks_real_secrets(tmp_path):
    mod = _daemon()
    home = tmp_path / "home" / "niji"
    (home / "out").mkdir(parents=True)
    (home / "out" / "key-metrics.csv").write_text("k,v\n1,2\n", encoding="utf-8")
    (home / "out" / "oauth-notes.md").write_text("# notes\n", encoding="utf-8")
    (home / "out" / "tokenizer.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (home / "out" / "api_keys.txt").write_text("secret", encoding="utf-8")
    reply = "\n".join([
        "[指标](~/out/key-metrics.csv)",
        "[笔记](~/out/oauth-notes.md)",
        "[词表](~/out/tokenizer.csv)",
        "[密钥](~/out/api_keys.txt)",
    ])
    got = mod.collect_reply_files(reply, home=home, roots=(home,), max_files=5)
    by_path = {g["path"]: g for g in got}
    assert by_path["~/out/key-metrics.csv"].get("b64")
    assert by_path["~/out/oauth-notes.md"].get("b64")
    assert by_path["~/out/tokenizer.csv"].get("b64")
    assert by_path["~/out/api_keys.txt"]["why"] == "看着像钥匙或登录信息"


@pytest.mark.asyncio(loop_scope="session")
async def test_file_travels_from_her_disk_to_the_conversation(pool, clean, settings):
    daemon_mod, client_mod = _daemon(), _client()
    seal = Sealer(settings.seal_key.get_secret_value())
    rid, tid = await _new_chat_task(pool, seal, said="把这周的花销导出给我")
    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        f = Path(td) / "这周花销.csv"
        f.write_text("日期,金额\n2026-11-16,980\n", encoding="utf-8")
        reply = f"导出好了：[这周花销]({f})"

        class FakeAgent:
            model = "gemini-4-carbon-low"
            provider = "custom"
            api_key = "k"
            base_url = "http://127.0.0.1:1/v1"
            api_mode = "chat_completions"
            session_id = "local-main-1"
            stream_delta_callback = None
            interim_assistant_callback = None
            tool_start_callback = None
            tool_complete_callback = None
            _persist_disabled = False

            def clear_interrupt(self) -> None:
                pass

            def run_conversation(self, *, user_message: str, conversation_history: list, task_id: str, persist_user_message=None):
                return {"final_response": reply, "messages": list(conversation_history) + [{"role": "assistant", "content": reply}]}

        sock = Path(td) / "h.sock"
        daemon = daemon_mod.NijikaHermesDaemon(
            agent=FakeAgent(), bg_agent=None, session_db=None, initial_session_id="local-main-1", initial_history=[],
            fast_model="gemini-4-carbon-low", deep_model="gemini-4-carbon-high",
            sock_path=sock, main_session_file=Path(td) / "main.json", socket_group=None)
        await daemon.start()
        try:
            http = _CloudHTTP(pool, seal, SimpleNamespace(live_runs={}))
            client = client_mod.NijikaBridgeClient(http_client=http, sock_path=sock, complete_retry_base_sec=0.0, complete_max_retries=1)
            sent = await asyncio.wait_for(client.execute_task({"task_id": tid, "run_id": rid, "kind": "user_chat", "job": "ask", "prompt": "把这周的花销导出给我"}), timeout=20)
        finally:
            await daemon.close()
    assert [(x["name"], bool(x.get("b64"))) for x in sent["reply_files"]] == [("这周花销.csv", True)]
    from hakoniwa import blobstore
    async with pool.acquire() as c:
        row = await c.fetchrow("SELECT id, mime, data, blob_key FROM chat_files")
        summary = seal.open(await c.fetchval("SELECT summary FROM butler_runs WHERE id=$1", rid))
    assert row["mime"] == "text/csv" and row["data"] is None
    assert blobstore.get(row["blob_key"], "chat_files", sealer=seal, blob_dir=settings.blob_dir).decode() == "日期,金额\n2026-11-16,980\n"
    assert summary == f"导出好了：[这周花销](/api/chat/files/{row['id']})"


def test_epub_reply_files_are_accepted_end_to_end_and_reject_spoofed_headers(tmp_path, settings):
    """回归：合法 .epub（ZIP 魔数）允许随聊天回复带出并入库为 application/epub+zip，伪造文件头被两端拦截。"""
    mod = _daemon()
    home = tmp_path / "home" / "niji"
    (home / "books").mkdir(parents=True)
    (home / "books" / "real.epub").write_bytes(ZIP)
    (home / "books" / "fake.epub").write_text("<html>not epub</html>", encoding="utf-8")

    got = mod.collect_reply_files(
        "[真书](~/books/real.epub)\n[假书](~/books/fake.epub)",
        home=home, roots=(home,), max_files=4,
    )
    by_path = {g["path"]: g for g in got}
    assert base64.b64decode(by_path["~/books/real.epub"]["b64"]) == ZIP
    assert by_path["~/books/fake.epub"]["why"] == "内容和后缀对不上"

    seal = Sealer(settings.seal_key.get_secret_value())
    ok_res = nijika_bridge._prepare_reply_file(seal, "real.epub", _b64(ZIP))
    assert ok_res is not None and ok_res[0] == "application/epub+zip"
    assert nijika_bridge._prepare_reply_file(seal, "fake.epub", _b64(b"<html>not epub</html>")) is None
    mime, nbytes, _sealed, _txt = nijika_bridge._prepare_stream_upload(seal, "real.epub", ZIP)
    assert mime == "application/epub+zip" and nbytes == len(ZIP)
    with pytest.raises(ValueError):
        nijika_bridge._prepare_stream_upload(seal, "fake.epub", b"<html>not epub</html>")
