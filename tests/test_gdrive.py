"""谷歌网盘（只读）：授权只认 drive.readonly、和 Gmail 共用回调地址按 state 分流、token 加密存、只列和下载录音。Google 是假的。"""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from hakoniwa import gdrive, mail
from hakoniwa.seal import Sealer


class FakeDrive:
    def __init__(self, scope: str = gdrive.SCOPE, api_enabled: bool = True):
        self.scope, self.api_enabled, self.calls = scope, api_enabled, []
        F = gdrive.FOLDER
        def d(i, n): return {"id": i, "name": n, "mimeType": F}
        self.listed: list[str] = []
        self.created_folders: list[tuple[str, str, str]] = []
        self.uploads: list[dict] = []
        self.blobs: dict[str, bytes] = {}
        self._seq = 0
        self.tree = {
            "root": [d("f-fan", "饭耳"), d("f-private", "私人文件夹"), {"id": "doc1", "name": "别的文档", "mimeType": "application/vnd.google-apps.document"}],
            "f-fan": [d("f-log", "记录")], "f-log": [d("f-y", "2026")], "f-y": [d("f-m", "11")], "f-m": [d("f-d14", "14"), d("f-d13", "13")],
            "f-d14": [d("f-rec", "录音"), {"id": "j1", "name": "录音清单.json", "mimeType": "application/json"}],
            "f-d13": [],
            "f-rec": [{"id": f"a{i}", "name": f"15点{i:02d}分00秒.m4a", "mimeType": "audio/mp4", "size": "7000000"} for i in range(3)]
                     + [{"id": "n1", "name": "说明.txt", "mimeType": "text/plain", "size": "10"}],
            "f-private": [{"id": "p1", "name": "秘密.m4a", "mimeType": "audio/mp4", "size": "1"}],
        }

    def handler(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        self.calls.append((req.method, path, dict(req.url.params)))
        if path == "/token":
            form = parse_qs(req.content.decode())
            if form["grant_type"] == ["authorization_code"]:
                return httpx.Response(200, json={"access_token": "at-1", "refresh_token": "rt-drive-secret", "scope": self.scope, "expires_in": 3600})
            return httpx.Response(200, json={"access_token": "at-2", "expires_in": 3600})
        if path == "/revoke":
            return httpx.Response(200, json={})
        if not self.api_enabled:
            return httpx.Response(403, json={"error": {"message": "Google Drive API has not been used in project 1 before or it is disabled.",
                                                       "errors": [{"reason": "accessNotConfigured"}], "status": "PERMISSION_DENIED"}})
        if path == "/drive/v3/about":
            return httpx.Response(200, json={"user": {"emailAddress": "me@example.com"}})
        if path == "/drive/v3/files" and req.method == "GET":
            q = req.url.params["q"]
            m = re.match(r"^'([^']+)' in parents and trashed = false and mimeType (=|!=) 'application/vnd.google-apps.folder'$", q)
            assert m, f"越界的查询：{q}"                      # 只许按上级列下级，不许全盘搜索
            parent, want_folder = m.group(1), m.group(2) == "="
            self.listed.append(parent)
            kids = [k for k in self.tree.get(parent, []) if (k["mimeType"] == gdrive.FOLDER) == want_folder]
            return httpx.Response(200, json={"files": kids})
        if path == "/drive/v3/files" and req.method == "POST":
            import json as _json
            meta = _json.loads(req.content.decode("utf-8"))
            assert meta["mimeType"] == gdrive.FOLDER
            parent = meta["parents"][0]
            self._seq += 1
            fid = f"hk-f{self._seq}"
            entry = {"id": fid, "name": meta["name"], "mimeType": gdrive.FOLDER}
            self.tree.setdefault(parent, []).append(entry)
            self.tree.setdefault(fid, [])
            self.created_folders.append((parent, meta["name"], fid))
            return httpx.Response(200, json=entry)
        if path == "/upload/drive/v3/files" and req.method == "POST":
            import json as _json
            assert req.url.params.get("uploadType") == "multipart"
            ct = req.headers.get("content-type", "")
            m_b = re.search(r"boundary=([^\s;]+)", ct)
            assert m_b, f"缺少 multipart boundary: {ct}"
            boundary = ("--" + m_b.group(1)).encode("ascii")
            parts = req.content.split(boundary)
            # parts[1] = JSON metadata, parts[2] = binary audio
            meta_raw = parts[1].split(b"\r\n\r\n", 1)[1].rstrip(b"\r\n")
            audio_part = parts[2].split(b"\r\n\r\n", 1)[1]
            if audio_part.endswith(b"\r\n"):
                audio_part = audio_part[:-2]
            meta = _json.loads(meta_raw.decode("utf-8"))
            parent = meta["parents"][0]
            self._seq += 1
            fid = f"hk-u{self._seq}"
            entry = {
                "id": fid,
                "name": meta["name"],
                "mimeType": meta.get("mimeType") or "audio/mp4",
                "size": str(len(audio_part)),
            }
            self.tree.setdefault(parent, []).append(entry)
            self.blobs[fid] = audio_part
            self.uploads.append({**entry, "parent": parent})
            return httpx.Response(200, json={"id": fid, "name": entry["name"], "size": entry["size"]})
        if req.method == "PATCH" and path.startswith("/upload/drive/v3/files/"):
            fid = path.rsplit("/", 1)[-1]
            body = bytes(req.content)
            self.blobs[fid] = body
            name = fid
            for kids in self.tree.values():
                for k in kids:
                    if k.get("id") == fid:
                        k["size"] = str(len(body))
                        name = str(k.get("name") or fid)
            return httpx.Response(200, json={"id": fid, "name": name, "size": str(len(body))})
        fid = path.rsplit("/", 1)[-1]
        if req.url.params.get("alt") == "media":
            return httpx.Response(200, content=self.blobs.get(fid, b"AUDIO-" + fid.encode()))
        return httpx.Response(404, json={"error": {"message": "not found"}})


async def _client(conn, sealer) -> None:
    await mail.save_client(conn, sealer, "123-abc.apps.googleusercontent.com", "s3cret", "owner")


@pytest.mark.asyncio(loop_scope="session")
async def test_connect_asks_only_for_readonly_and_stores_sealed_token(pool, clean, settings) -> None:
    sealer = Sealer(settings.seal_key.get_secret_value())
    fake = FakeDrive()
    async with pool.acquire() as conn, httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)) as http:
        with pytest.raises(gdrive.DriveError):
            await gdrive.start(conn, sealer, settings, "owner")                      # 还没填 OAuth 客户端
        await _client(conn, sealer)
        url = await gdrive.start(conn, sealer, settings, "owner")
        q = parse_qs(urlparse(url).query)
        assert url.startswith(mail.AUTH_URL) and q["scope"] == [gdrive.SCOPE]         # 只要只读网盘这一项，不捎带 Gmail 和日历
        assert q["redirect_uri"] == [settings.origin + "/api/connect/gmail/callback"] and q["access_type"] == ["offline"]
        state = q["state"][0]
        assert await gdrive.is_ours(conn, state) and not await gdrive.is_ours(conn, "forged") and not await gdrive.is_ours(conn, "")
        assert await gdrive.finish(conn, sealer, settings, http, "code", state, "owner") == "me@example.com"
        st = await gdrive.status(conn)
        assert st["connected"] is True and st["email"] == "me@example.com" and st["writable"] is True and st["can_share"] is True
        assert "完整读写与共享" in st["scope"]
        stored = await conn.fetchval("SELECT value FROM settings WHERE key = $1", gdrive.KEY_TOKEN)
        assert "rt-drive-secret" not in stored and sealer.open(stored) == "rt-drive-secret"          # 库里是密文
        with pytest.raises(gdrive.DriveError, match="过期"):
            await gdrive.finish(conn, sealer, settings, http, "code", state, "owner")                 # state 只能用一次
        assert await mail.status(conn, sealer, settings) is not None
        assert await conn.fetchval("SELECT count(*) FROM mail_accounts") == 0                       # 没有被当成一个邮箱连上

        # 读：只在「饭耳」和「箱庭」文件夹里逐层找录音，然后下载
        token = await gdrive.access_token(conn, sealer, http)
        got = await gdrive.list_recordings(http, token, ["2026-11-14", "2026-11-13", "2026-11-12"])
        assert list(got) == ["2026-11-14"] and [f["id"] for f in got["2026-11-14"]] == ["a0", "a1", "a2"]   # 不是录音的（说明.txt）不要；没有录音文件夹的日子不出现
        assert all(f["root"] == "饭耳" for f in got["2026-11-14"])
        assert "f-private" not in fake.listed and set(fake.listed) <= {"root", "f-fan", "f-log", "f-y", "f-m", "f-d14", "f-d13", "f-rec"}   # 别的文件夹没碰过
        assert await gdrive.download(http, token, "a1", size=7_000_000) == b"AUDIO-a1"
        with pytest.raises(gdrive.DriveError, match="太大"):
            await gdrive.download(http, token, "a1", size=gdrive.MAX_AUDIO + 1)

        # 上传归档：自动创建 箱庭/记录/2026/11/14/录音，二次上传走目录缓存且同名文件幂等防重传
        u1 = await gdrive.upload_recording(http, token, day_str="2026-11-14", filename="16点00分00秒.m4a", data=b"M4A-WATCH-1")
        assert [c[1] for c in fake.created_folders] == ["箱庭", "记录", "2026", "11", "14", "录音"]
        assert u1["name"] == "16点00分00秒.m4a" and u1["size"] == len(b"M4A-WATCH-1")
        listed_before = len(fake.listed)
        u1_dup = await gdrive.upload_recording(http, token, day_str="2026-11-14", filename="16点00分00秒.m4a", data=b"M4A-WATCH-1")
        assert u1_dup == u1 and len(fake.uploads) == 1
        # 目录缓存生效：只列了一次该日「录音」目录核对同名文件，没有重新发 6 次父目录查询
        assert len(fake.listed) - listed_before == 1
        got_merged = await gdrive.list_recordings(http, token, ["2026-11-14"])
        assert [(f["id"], f["root"]) for f in got_merged["2026-11-14"]] == [
            ("a0", "饭耳"), ("a1", "饭耳"), ("a2", "饭耳"), (u1["id"], "箱庭"),
        ]

        # 兼容旧连接（没存 gdrive.scopes 或只有 drive.readonly）：writable 为 False
        await conn.execute("DELETE FROM settings WHERE key = $1", gdrive.KEY_SCOPES)
        st_legacy = await gdrive.status(conn)
        assert st_legacy["connected"] is True and st_legacy["writable"] is False and "只读" in st_legacy["scope"]

        # 断开：Google 那边收回，这边设置都删
        assert await gdrive.disconnect(conn, sealer, http) is True and ("POST", "/revoke", {}) in fake.calls
        assert (await gdrive.status(conn))["connected"] is False and (await gdrive.status(conn))["writable"] is False
        assert await gdrive.disconnect(conn, sealer, http) is False
        with pytest.raises(gdrive.DriveError, match="还没连"):
            await gdrive.access_token(conn, sealer, http)

        # 只勾了 drive.readonly 一项也能连上，状态标只读
        fake_ro = FakeDrive(scope=gdrive.SCOPE_READ)
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake_ro.handler)) as http_ro:
            state_ro = parse_qs(urlparse(await gdrive.start(conn, sealer, settings, "owner")).query)["state"][0]
            assert await gdrive.finish(conn, sealer, settings, http_ro, "code", state_ro, "owner") == "me@example.com"
            st_ro = await gdrive.status(conn)
            assert st_ro["connected"] is True and st_ro["writable"] is False and "只读" in st_ro["scope"]
            await gdrive.disconnect(conn, sealer, http_ro)


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("scope,api_enabled,msg", [
    (gdrive.SCOPE + " https://www.googleapis.com/auth/gmail.readonly", True, "比要的多"),   # 多给了 Gmail 等非网盘权限：不收
    ("https://www.googleapis.com/auth/userinfo.email", True, "没给查看网盘"),
    (gdrive.SCOPE, False, "启用 Google Drive API"),
])
async def test_connect_refuses_wrong_scope_and_explains_disabled_api(pool, clean, settings, scope, api_enabled, msg) -> None:
    sealer = Sealer(settings.seal_key.get_secret_value())
    fake = FakeDrive(scope=scope, api_enabled=api_enabled)
    async with pool.acquire() as conn, httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)) as http:
        await _client(conn, sealer)
        state = parse_qs(urlparse(await gdrive.start(conn, sealer, settings, "owner")).query)["state"][0]
        with pytest.raises(gdrive.DriveError, match=msg):
            await gdrive.finish(conn, sealer, settings, http, "code", state, "owner")
        assert (await gdrive.status(conn))["connected"] is False                     # 什么都没存


@pytest.mark.asyncio(loop_scope="session")
async def test_http_start_shared_callback_and_owner_only(pool, clean, settings, monkeypatch) -> None:
    from starlette.testclient import TestClient

    from fakes import FakeNenrin
    from hakoniwa import nenrin, server
    from hakoniwa.auth import create_key
    fake_n = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake_n.handler)))
    fake = FakeDrive()
    monkeypatch.setattr(server.state, "google_transport", httpx.MockTransport(fake.handler), raising=False)
    async with pool.acquire() as c:
        agent = await create_key(c, "aris", ["read", "write", "sealed"])
    h = {"Origin": settings.origin}
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        assert tc.get("/api/connect/gdrive", headers={"Authorization": f"Bearer {agent}"}).status_code == 403      # 只有本人能连、能看
        assert tc.get("/api/connect/gdrive/start", headers={"Authorization": f"Bearer {agent}"}, follow_redirects=False).status_code == 403
        assert tc.get("/api/connect/gdrive/start", follow_redirects=False).status_code == 400                      # 没填 OAuth 客户端
        assert tc.post("/api/mail/config", json={"client_id": "123-abc.apps.googleusercontent.com", "client_secret": "s"}, headers=h).status_code == 200
        r = tc.get("/api/connect/gdrive/start", follow_redirects=False)
        assert r.status_code == 302 and r.headers["location"].startswith(mail.AUTH_URL)
        state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
        r = tc.get(f"/api/connect/gmail/callback?code=x&state={state}", follow_redirects=False)                    # 共用的回调：按 state 分给网盘
        assert r.status_code == 200 and "谷歌网盘连上了" in r.text and "me@example.com" in r.text and "再连一次" not in r.text
        gd_json = tc.get("/api/connect/gdrive").json()
        assert gd_json["connected"] is True and gd_json["email"] == "me@example.com"
        assert "完整读写与共享" in gd_json["scope"] and gd_json["writable"] is True and gd_json["can_share"] is True
        assert [a["email"] for a in gd_json["accounts"]] == ["me@example.com"]
        r = tc.get("/api/connect/gmail/callback?code=x&state=forged", follow_redirects=False)
        assert "mail_error=" in r.headers["location"]                                                              # 不认识的 state 仍走 Gmail 那条，被拒
        # 用户在同意页点了取消
        state2 = parse_qs(urlparse(tc.get("/api/connect/gdrive/start", follow_redirects=False).headers["location"]).query)["state"][0]
        r = tc.get(f"/api/connect/gmail/callback?error=access_denied&state={state2}", follow_redirects=False)
        assert r.status_code == 200 and "谷歌网盘没连上" in r.text and "取消" in r.text
        assert tc.request("DELETE", "/api/connect/gdrive", headers=h).json()["connected"] is False
        # 回归（2026-11-15）：项目没启用 Drive API 时，原来跳回设置页、设置页不显示这条报错，用户以为连上了。现在给一页说明和启用的直达链接
        fake.api_enabled = False
        state3 = parse_qs(urlparse(tc.get("/api/connect/gdrive/start", follow_redirects=False).headers["location"]).query)["state"][0]
        r = tc.get(f"/api/connect/gmail/callback?code=x&state={state3}", follow_redirects=False)
        assert r.status_code == 200 and "谷歌网盘没连上" in r.text and "启用 Google Drive API" in r.text and "再连一次" in r.text
        assert "drive.googleapis.com/overview?project=123" in r.text
        assert tc.get("/api/connect/gdrive").json()["connected"] is False


def test_result_page_escapes_and_enable_url():
    page = gdrive.result_page(False, "<script>x</script>", link="https://example.com/?a=1&b=2", link_text="去")
    assert "<script>x" not in page and "&lt;script&gt;" in page and "a=1&amp;b=2" in page
    assert gdrive.enable_url("459-abc.apps.googleusercontent.com").endswith("?project=459") and "?" not in gdrive.enable_url("")


class _VirtualBlob:
    """流式大文件数据源（如 270 MiB），按需生成确定性字节片段，不占同等内存，同时提供精确 MD5 / SHA-256。"""

    def __init__(self, total_size: int, seed: bytes = b"HK-BIG-STREAM-CHUNK-") -> None:
        import hashlib
        self.total_size = int(total_size)
        unit = (seed * ((65536 // len(seed)) + 1))[:65536]
        self._unit = unit
        m, s = hashlib.md5(), hashlib.sha256()
        rem = self.total_size
        while rem > 0:
            take = min(rem, len(unit))
            blk = unit if take == len(unit) else unit[:take]
            m.update(blk)
            s.update(blk)
            rem -= take
        self.md5 = m.hexdigest()
        self.sha256 = s.hexdigest()

    def iter_range(self, start: int = 0, step: int = 256 * 1024):
        pos = max(0, int(start))
        u_len = len(self._unit)
        while pos < self.total_size:
            take = min(step, self.total_size - pos)
            out = bytearray()
            cur = pos
            left = take
            while left > 0:
                off = cur % u_len
                part = min(left, u_len - off)
                out.extend(self._unit[off:off + part])
                cur += part
                left -= part
            pos += take
            yield bytes(out)


class _MultiAccountFakeDrive:
    """模拟多个独立 Google Drive 账号（原生分页、流式 Resumable Upload、308 断点/部分确认、5xx 故障注入、MD5/SHA-256 校验）。"""

    def __init__(self) -> None:
        import hashlib

        self.active_auth_email = "primary@example.com"
        self.seq = 0
        self.token_to_email: dict[str, str] = {}
        self.refresh_to_email: dict[str, str] = {}
        self.trees: dict[str, dict[str, list[dict]]] = {
            "primary@example.com": {"root": []},
            "hiro@example.com": {
                "root": [
                    {"id": "d-work", "name": "工作资料", "mimeType": gdrive.FOLDER},
                    {"id": "f-pdf", "name": "简历.pdf", "mimeType": "application/pdf", "size": "11",
                     "md5Checksum": hashlib.md5(b"PDF-CONTENT").hexdigest(),
                     "sha256Checksum": hashlib.sha256(b"PDF-CONTENT").hexdigest()},
                    {"id": "f-doc", "name": "项目方案", "mimeType": "application/vnd.google-apps.document",
                     "modifiedTime": "2026-11-23T01:00:00Z"},
                    {"id": "f-short", "name": "快捷方式", "mimeType": "application/vnd.google-apps.shortcut"},
                ],
                "d-work": [
                    {"id": "f-note", "name": "备忘.txt", "mimeType": "text/plain", "size": "9",
                     "md5Checksum": hashlib.md5(b"NOTE-BODY").hexdigest(),
                     "sha256Checksum": hashlib.sha256(b"NOTE-BODY").hexdigest()},
                ],
            },
            "blue@example.com": {"root": []},
        }
        self.blobs: dict[str, bytes | _VirtualBlob] = {
            "f-pdf": b"PDF-CONTENT",
            "f-doc": b"DOCX-EXPORTED-BYTES",
            "f-note": b"NOTE-BODY",
        }
        self.sessions: dict[str, dict] = {}
        self.src_writes = 0
        self.permission_writes = 0
        self.deletes = 0
        self.patch_repairs = 0
        self.put_count = 0
        self.query_offsets: list[int] = []
        self.sent_ranges: list[str] = []
        self.created_folders: list[tuple[str, str, str]] = []
        # 故障注入钩子
        self.page_limit: int | None = None
        self.abort_after_puts: int | None = None
        self.partial_308_cap: int | None = None
        self.inject_503_partial: dict[int, int] = {}   # {第 N 次块 PUT (1-based): 服务端先落盘的字节数}
        self.inject_bad_range: str | None = None
        self.inject_zero_progress_308: bool = False
        self.inject_src_503_once: set[str] = set()
        self.inject_bad_206_range: str | None = None
        self.tamper_md5_names: set[str] = set()

    def _find_entry(self, em: str, fid: str) -> tuple[str | None, dict | None]:
        for pid, kids in self.trees.get(em, {}).items():
            for k in kids:
                if k.get("id") == fid:
                    return pid, k
        return None, None

    def _finalize_session(self, sid: str) -> dict:
        sess = self.sessions[sid]
        em = sess["email"]
        existing_id = sess.get("existing_dst_id") or ""
        size = sess["received"]
        md5_hex = sess["md5"].hexdigest()
        sha_hex = sess["sha256"].hexdigest()
        if sess["name"] in self.tamper_md5_names:
            md5_hex = "0" * 32
        props = dict(sess.get("appProperties") or {})
        if existing_id:
            self.patch_repairs += 1
            _, entry = self._find_entry(em, existing_id)
            assert entry is not None, f"PATCH target missing: {existing_id}"
            entry["name"] = sess["name"]
            entry["mimeType"] = sess["mimeType"]
            entry["size"] = str(size)
            entry["md5Checksum"] = md5_hex
            entry["sha256Checksum"] = sha_hex
            if props:
                entry["appProperties"] = props
            fid = existing_id
        else:
            self.seq += 1
            fid = f"{em}-u{self.seq}"
            entry = {
                "id": fid,
                "name": sess["name"],
                "mimeType": sess["mimeType"],
                "size": str(size),
                "md5Checksum": md5_hex,
                "sha256Checksum": sha_hex,
            }
            if props:
                entry["appProperties"] = props
            self.trees[em].setdefault(sess["parent"], []).append(entry)
        if sess.get("store_bytes"):
            self.blobs[fid] = bytes(sess["buf"])
        sess["finalized"] = entry
        return entry

    def handler(self, req: httpx.Request) -> httpx.Response:
        import hashlib
        import json as _json

        path = req.url.path
        if path == "/token":
            form = parse_qs(req.content.decode())
            if form["grant_type"] == ["authorization_code"]:
                em = self.active_auth_email
                rt, at = f"rt-{em}", f"at-{em}"
                self.refresh_to_email[rt] = em
                self.token_to_email[at] = em
                return httpx.Response(200, json={"access_token": at, "refresh_token": rt, "scope": gdrive.SCOPE, "expires_in": 3600})
            rt = form["refresh_token"][0]
            em = self.refresh_to_email[rt]
            at = f"at-{em}"
            self.token_to_email[at] = em
            return httpx.Response(200, json={"access_token": at, "expires_in": 3600})
        if path == "/revoke":
            return httpx.Response(200, json={})
        auth_h = req.headers.get("authorization", "")
        tok = auth_h.split(" ", 1)[1] if " " in auth_h else ""
        em = self.token_to_email.get(tok, "")
        if not em:
            return httpx.Response(401, json={"error": {"message": "unauthorized"}})
        if path == "/drive/v3/about":
            return httpx.Response(200, json={"user": {"emailAddress": em}})
        if req.method == "DELETE":
            self.deletes += 1
            return httpx.Response(204)
        if "/permissions" in path:
            self.permission_writes += 1
            return httpx.Response(403, json={"error": {"message": "forbidden"}})

        # 断点上传分块 PUT / 状态查询 PUT
        if path.startswith("/upload/session/") and req.method == "PUT":
            sid = path.rsplit("/", 1)[-1]
            sess = self.sessions.get(sid)
            if sess is None:
                return httpx.Response(404, json={"error": {"message": "session expired"}})
            if sess["email"] == "hiro@example.com":
                self.src_writes += 1
            cr = req.headers.get("content-range") or req.headers.get("Content-Range") or ""
            # 1) 状态查询 Content-Range: bytes */<total>
            if cr.startswith("bytes */"):
                if sess.get("finalized") is not None:
                    return httpx.Response(200, json=sess["finalized"])
                self.query_offsets.append(sess["received"])
                hdrs = {"Range": f"bytes=0-{sess['received'] - 1}"} if sess["received"] > 0 else {}
                return httpx.Response(308, headers=hdrs)

            # 2) 分块数据上传
            m = re.match(r"^bytes (\d+)-(\d+)/(\d+|\*)$", cr)
            assert m, f"invalid Content-Range: {cr}"
            start, end, total_s = int(m.group(1)), int(m.group(2)), m.group(3)
            chunk = bytes(req.content)
            assert len(chunk) == (end - start + 1), f"len mismatch {len(chunk)} vs {cr}"
            self.put_count += 1
            self.sent_ranges.append(cr)

            if self.abort_after_puts is not None and self.put_count >= self.abort_after_puts:
                raise httpx.ReadError("simulated crash during chunk PUT")
            if start != sess["received"]:
                return httpx.Response(400, json={"error": {"message": f"offset mismatch: got {start}, expected {sess['received']}"}})

            # 故障注入：格式非法 / 越界 Range
            if self.inject_bad_range is not None:
                bad = self.inject_bad_range
                self.inject_bad_range = None
                return httpx.Response(308, headers={"Range": bad})

            # 故障注入：连续确认 0 字节
            if self.inject_zero_progress_308:
                hdrs = {"Range": f"bytes=0-{sess['received'] - 1}"} if sess["received"] > 0 else {}
                return httpx.Response(308, headers=hdrs)

            # 故障注入：服务端先部分落盘（或全落盘），然后返回 503
            if self.put_count in self.inject_503_partial:
                partial_n = min(len(chunk), int(self.inject_503_partial.pop(self.put_count)))
                if partial_n > 0:
                    accepted_part = chunk[:partial_n]
                    sess["md5"].update(accepted_part)
                    sess["sha256"].update(accepted_part)
                    if sess.get("store_bytes"):
                        sess["buf"].extend(accepted_part)
                    sess["received"] += partial_n
                    if total_s != "*" and sess["received"] >= int(total_s):
                        self._finalize_session(sid)
                return httpx.Response(503, json={"error": {"message": "Backend Error after partial commit"}})

            # 正常或部分确认 308
            accept_n = len(chunk)
            if self.partial_308_cap is not None and accept_n > self.partial_308_cap:
                accept_n = self.partial_308_cap
            accepted_part = chunk[:accept_n]
            sess["md5"].update(accepted_part)
            sess["sha256"].update(accepted_part)
            if sess.get("store_bytes"):
                sess["buf"].extend(accepted_part)
            sess["received"] += accept_n

            if total_s != "*" and sess["received"] >= int(total_s):
                entry = self._finalize_session(sid)
                return httpx.Response(200, json=entry)
            return httpx.Response(308, headers={"Range": f"bytes=0-{sess['received'] - 1}"})

        # 列出下级（支持原生分页 nextPageToken）
        if path == "/drive/v3/files" and req.method == "GET":
            q = req.url.params["q"]
            m = re.match(r"^'([^']+)' in parents and trashed = false(?: and mimeType (=|!=) 'application/vnd\.google-apps\.folder')?$", q)
            assert m, f"unexpected q: {q}"
            parent, op = m.group(1), m.group(2)
            kids = list(self.trees.get(em, {}).get(parent, []))
            if op == "=":
                kids = [k for k in kids if k["mimeType"] == gdrive.FOLDER]
            elif op == "!=":
                kids = [k for k in kids if k["mimeType"] != gdrive.FOLDER]
            offset = int(req.url.params.get("pageToken") or 0)
            limit = self.page_limit or int(req.url.params.get("pageSize") or 1000)
            page_items = kids[offset:offset + limit]
            next_tok = str(offset + limit) if (offset + limit) < len(kids) else ""
            body: dict = {"files": page_items}
            if next_tok:
                body["nextPageToken"] = next_tok
            return httpx.Response(200, json=body)

        # 创建文件夹或 0 字节文件
        if path == "/drive/v3/files" and req.method == "POST":
            if em == "hiro@example.com":
                self.src_writes += 1
            meta = _json.loads(req.content.decode("utf-8"))
            parent = meta["parents"][0]
            self.seq += 1
            is_folder = meta.get("mimeType") == gdrive.FOLDER
            fid = f"{em}-f{self.seq}" if is_folder else f"{em}-u{self.seq}"
            entry: dict = {"id": fid, "name": meta["name"], "mimeType": meta["mimeType"]}
            if meta.get("appProperties"):
                entry["appProperties"] = dict(meta["appProperties"])
            if not is_folder:
                entry["size"] = "0"
                entry["md5Checksum"] = hashlib.md5(b"").hexdigest()
                entry["sha256Checksum"] = hashlib.sha256(b"").hexdigest()
                self.blobs[fid] = b""
            else:
                self.trees[em].setdefault(fid, [])
                self.created_folders.append((parent, meta["name"], fid))
            self.trees[em].setdefault(parent, []).append(entry)
            return httpx.Response(200, json=entry)

        # Resumable upload init (POST 新建 / PATCH 原地修复) 或 multipart PATCH (0 字节原地修复)
        if path.startswith("/upload/drive/v3/files") and req.method in ("POST", "PATCH"):
            if em == "hiro@example.com":
                self.src_writes += 1
            up_type = req.url.params.get("uploadType")
            existing_id = path.rsplit("/", 1)[-1] if req.method == "PATCH" else ""
            if up_type == "resumable":
                meta = _json.loads(req.content.decode("utf-8"))
                self.seq += 1
                sid = f"sess-{self.seq}"
                declared = int(req.headers.get("x-upload-content-length") or 0)
                self.sessions[sid] = {
                    "email": em,
                    "parent": (meta.get("parents") or [""])[0],
                    "existing_dst_id": existing_id,
                    "name": meta["name"],
                    "mimeType": meta.get("mimeType") or "application/octet-stream",
                    "appProperties": dict(meta.get("appProperties") or {}),
                    "received": 0,
                    "md5": hashlib.md5(),
                    "sha256": hashlib.sha256(),
                    "store_bytes": declared <= 4 * 1024 * 1024,
                    "buf": bytearray(),
                    "finalized": None,
                }
                return httpx.Response(200, headers={"Location": f"https://www.googleapis.com/upload/session/{sid}"})
            if up_type == "multipart":
                ct = req.headers.get("content-type", "")
                m_b = re.search(r"boundary=([^\s;]+)", ct)
                assert m_b
                boundary = ("--" + m_b.group(1)).encode("ascii")
                parts = req.content.split(boundary)
                meta = _json.loads(parts[1].split(b"\r\n\r\n", 1)[1].rstrip(b"\r\n").decode("utf-8"))
                data = parts[2].split(b"\r\n\r\n", 1)[1]
                if data.endswith(b"\r\n"):
                    data = data[:-2]
                md5_h = hashlib.md5(data).hexdigest()
                sha_h = hashlib.sha256(data).hexdigest()
                if req.method == "PATCH":
                    self.patch_repairs += 1
                    _, entry = self._find_entry(em, existing_id)
                    assert entry is not None
                    entry["name"] = meta["name"]
                    entry["mimeType"] = meta.get("mimeType") or entry["mimeType"]
                    entry["size"] = str(len(data))
                    entry["md5Checksum"] = md5_h
                    entry["sha256Checksum"] = sha_h
                    if meta.get("appProperties"):
                        entry["appProperties"] = dict(meta["appProperties"])
                    self.blobs[existing_id] = data
                    return httpx.Response(200, json=entry)
                parent = meta["parents"][0]
                self.seq += 1
                fid = f"{em}-u{self.seq}"
                entry = {"id": fid, "name": meta["name"], "mimeType": meta["mimeType"], "size": str(len(data)),
                         "md5Checksum": md5_h, "sha256Checksum": sha_h}
                if meta.get("appProperties"):
                    entry["appProperties"] = dict(meta["appProperties"])
                self.trees[em].setdefault(parent, []).append(entry)
                self.blobs[fid] = data
                return httpx.Response(200, json=entry)

        # 导出 Google 原生文档
        if path.endswith("/export") and req.method == "GET":
            fid = path.split("/")[-2]
            if fid in self.inject_src_503_once:
                self.inject_src_503_once.remove(fid)
                return httpx.Response(503, json={"error": {"message": "transient export 503"}})
            raw = self.blobs[fid]
            assert isinstance(raw, bytes)
            return httpx.Response(200, content=raw)

        # 文件元数据查询或下载（支持 Range 流式续传、206 Content-Range 与 _VirtualBlob）
        if path.startswith("/drive/v3/files/") and req.method == "GET":
            fid = path.rsplit("/", 1)[-1]
            if req.url.params.get("alt") == "media":
                if fid in self.inject_src_503_once:
                    self.inject_src_503_once.remove(fid)
                    return httpx.Response(503, json={"error": {"message": "transient media 503"}})
                blob = self.blobs[fid]
                rng = req.headers.get("range") or req.headers.get("Range") or ""
                m_r = re.match(r"^bytes=(\d+)-$", rng)
                start = int(m_r.group(1)) if m_r else 0
                total_len = blob.total_size if isinstance(blob, _VirtualBlob) else len(blob)
                resp_hdrs: dict[str, str] = {}
                if start > 0:
                    if self.inject_bad_206_range is not None:
                        bad_cr = self.inject_bad_206_range
                        self.inject_bad_206_range = None
                        if bad_cr:
                            resp_hdrs["Content-Range"] = bad_cr
                    else:
                        resp_hdrs["Content-Range"] = f"bytes {start}-{total_len - 1}/{total_len}"
                if isinstance(blob, _VirtualBlob):
                    status = 206 if start > 0 else 200
                    return httpx.Response(status, headers=resp_hdrs, stream=_SyncBytesStream(blob.iter_range(start)))
                part = blob[start:]
                return httpx.Response(206 if start > 0 else 200, headers=resp_hdrs, content=part)
            _, entry = self._find_entry(em, fid)
            if entry is None:
                return httpx.Response(404, json={"error": {"message": "not found"}})
            return httpx.Response(200, json=entry)
        return httpx.Response(404, json={"error": {"message": "not found"}})


class _SyncBytesStream(httpx.AsyncByteStream):
    def __init__(self, gen):
        self._gen = gen

    async def __aiter__(self):
        for chunk in self._gen:
            yield chunk

    async def aclose(self) -> None:
        return None


@pytest.mark.asyncio(loop_scope="session")
async def test_multi_account_oauth_and_cross_account_readonly_transfer(pool, clean, settings) -> None:
    """多账号独立授权不覆盖主账号；受控工具支持 auth_url / list / 只读复制转存 / 原生文档导出 / 幂等续传 / 权限闸门。"""
    from types import SimpleNamespace
    from hakoniwa import auth, gdrive_ops
    from test_exit_gate import _load_exit_gate

    sealer = Sealer(settings.seal_key.get_secret_value())
    fake = _MultiAccountFakeDrive()
    transport = httpx.MockTransport(fake.handler)
    st = SimpleNamespace(pool=pool, sealer=sealer, settings=settings, google_transport=transport)
    nijika_who = auth.Principal(kind="key", name="nijika", scopes=frozenset({"read", "sealed", "mail", "nijika"}))
    readonly_who = auth.Principal(kind="key", name="viewer", scopes=frozenset({"read"}))

    # 权限闸门：普通只读 key 不可调用
    with pytest.raises(auth.ScopeError):
        await gdrive_ops.nijika_drive_op(st, readonly_who, op="accounts")

    # exit_gate 不可信唤醒隔离必须拦 transfer，允许 accounts
    eg = _load_exit_gate()
    assert eg.check_tool_call("hakoniwa_nijika_drive", {"op": "accounts"}) is None
    with eg.wake_guard_context({"source": "inbound", "trusted_input": False}):
        assert eg.check_tool_call("hakoniwa_nijika_drive", {"op": "accounts"}) is None
        v_tr = eg.check_tool_call("hakoniwa_nijika_drive", {"op": "transfer", "src_email": "a", "dst_email": "b"})
        assert v_tr and v_tr["action"] == "block" and "防注入" in v_tr["message"]

    async with pool.acquire() as conn, httpx.AsyncClient(transport=transport) as http:
        await _client(conn, sealer)
        # 1. 先连主账号 primary@example.com
        fake.active_auth_email = "primary@example.com"
        s0 = parse_qs(urlparse(await gdrive.start(conn, sealer, settings, "owner", mode="primary")).query)["state"][0]
        assert await gdrive.finish(conn, sealer, settings, http, "c0", s0, "owner") == "primary@example.com"

        # 2. 通过 auth_url 获取给用户在自己 Chrome 打开的远程授权链接
        au = await gdrive_ops.nijika_drive_op(st, nijika_who, op="auth_url", email="hiro@example.com")
        assert au["ok"] is True and "mode=account" in au["auth_url"] and "login_hint=hiro%40example.com" in au["auth_url"]

        # 3. 附加绑定 hiro 和 blue（绝不覆盖 primary 主账号）
        for em in ("hiro@example.com", "blue@example.com"):
            fake.active_auth_email = em
            u = await gdrive.start(conn, sealer, settings, "owner", mode="account", login_hint=em)
            q = parse_qs(urlparse(u).query)
            assert q["login_hint"] == [em]
            assert await gdrive.finish(conn, sealer, settings, http, "c", q["state"][0], "owner") == em

        st_all = await gdrive.status(conn)
        assert st_all["email"] == "primary@example.com"
        assert {a["email"] for a in st_all["accounts"]} == {"primary@example.com", "hiro@example.com", "blue@example.com"}

    # 4. 清点 hiro 网盘
    listed = await gdrive_ops.nijika_drive_op(st, nijika_who, op="list", email="hiro@example.com", recursive=True)
    assert listed["ok"] is True and listed["folder_count"] == 1 and listed["file_count"] == 4
    assert listed["google_native_count"] == 1 and listed["shortcut_count"] == 1

    # 5. 执行跨账号只读复制转存（hiro -> blue）
    res = await gdrive_ops.nijika_drive_op(
        st, nijika_who, op="transfer", src_email="hiro@example.com", dst_email="blue@example.com", dest_folder="来自hiro",
    )
    assert res["ok"] is True and res["status"] == "done" and res["source_untouched"] is True
    assert res["copied"] == 3 and res["exported_native_count"] == 1 and res["skipped_count"] == 1 and res["failed_count"] == 0
    assert fake.src_writes == 0  # 源账号零写操作

    # 核对目标账号目录树与内容完整（含导出后的 .docx 和子文件夹文件）
    blue_root = fake.trees["blue@example.com"]["root"]
    assert len(blue_root) == 1 and blue_root[0]["name"] == "来自hiro"
    dest_id = blue_root[0]["id"]
    dest_kids = {k["name"]: k for k in fake.trees["blue@example.com"][dest_id]}
    assert {"简历.pdf", "项目方案.docx", "工作资料"} <= set(dest_kids)
    sub_kids = {k["name"]: k for k in fake.trees["blue@example.com"][dest_kids["工作资料"]["id"]]}
    assert "备忘.txt" in sub_kids and fake.blobs[sub_kids["备忘.txt"]["id"]] == b"NOTE-BODY"

    # 6. 二次重跑：全部同名同大小幂等跳过，不重复上传
    res2 = await gdrive_ops.nijika_drive_op(
        st, nijika_who, op="transfer", src_email="hiro@example.com", dst_email="blue@example.com", dest_folder="来自hiro",
    )
    assert res2["ok"] is True and res2["copied"] == 0 and res2["already_exists"] == 3 and res2["skipped_count"] == 1

    # 7. 解绑单个附加账号不影响主账号
    async with pool.acquire() as conn, httpx.AsyncClient(transport=transport) as http:
        assert await gdrive.disconnect(conn, sealer, http, email="hiro@example.com") is True
        st_after = await gdrive.status(conn)
        assert st_after["connected"] is True and st_after["email"] == "primary@example.com"
        assert {a["email"] for a in st_after["accounts"]} == {"primary@example.com", "blue@example.com"}


@pytest.mark.asyncio(loop_scope="session")
async def test_reconnect_primary_via_account_flow_refreshes_primary_copy(pool, clean, settings) -> None:
    """2026-12-04 回归：主账号授权失效后经「附加账号」入口重连，后台默认读的主副本也必须换成新授权。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    fake = _MultiAccountFakeDrive()
    transport = httpx.MockTransport(fake.handler)
    async with pool.acquire() as conn, httpx.AsyncClient(transport=transport) as http:
        await _client(conn, sealer)
        fake.active_auth_email = "primary@example.com"
        s0 = parse_qs(urlparse(await gdrive.start(conn, sealer, settings, "owner", mode="primary")).query)["state"][0]
        await gdrive.finish(conn, sealer, settings, http, "c0", s0, "owner")
        # 模拟主副本里的授权已被 Google 收回（线上现场：账号列表是新的，主副本还是旧的）
        await conn.execute("UPDATE settings SET value = $2 WHERE key = $1", gdrive.KEY_TOKEN, sealer.seal("rt-revoked"))

        u = await gdrive.start(conn, sealer, settings, "owner", mode="account", login_hint="primary@example.com")
        assert await gdrive.finish(conn, sealer, settings, http, "c1", parse_qs(urlparse(u).query)["state"][0], "owner") == "primary@example.com"

        main_copy = sealer.open(await conn.fetchval("SELECT value FROM settings WHERE key = $1", gdrive.KEY_TOKEN))
        listed = sealer.open(await conn.fetchval("SELECT refresh_token FROM gdrive_accounts WHERE email = $1", "primary@example.com"))
        assert main_copy == listed == "rt-primary@example.com"


@pytest.mark.asyncio(loop_scope="session")
async def test_mcp_direct_call_routes_hakoniwa_nijika_drive(pool, clean, settings, monkeypatch) -> None:
    """端到端回归：虹夏通过 /mcp 直接调用 hakoniwa_nijika_drive(accounts/auth_url) 必须成功，只读 key 应被拦。"""
    import json as _json
    from starlette.testclient import TestClient
    from fakes import FakeNenrin
    from hakoniwa import nenrin, server
    from hakoniwa.auth import create_key

    fake_n = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake_n.handler)))
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        await _client(c, sealer)
        her = await create_key(c, "nijika-drive-test", ["read", "sealed", "mail", "nijika"])
        ro = await create_key(c, "ro-drive-test", ["read"])

    def _call(tc: TestClient, key: str, args: dict) -> dict:
        r = tc.post(
            "/mcp",
            headers={"Accept": "application/json, text/event-stream", "Content-Type": "application/json", "Authorization": f"Bearer {key}"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "hakoniwa_nijika_drive", "arguments": args}},
        )
        assert r.status_code == 200
        return r.json()

    with TestClient(server.build_app(settings)) as tc:
        res_acc = _call(tc, her, {"op": "accounts"})
        assert res_acc["result"].get("isError") is not True, res_acc
        data_acc = _json.loads(res_acc["result"]["content"][0]["text"])
        assert data_acc["ok"] is True and data_acc["oauth_client_ready"] is True

        res_url = _call(tc, her, {"op": "auth_url", "email": "user@example.com"})
        assert res_url["result"].get("isError") is not True, res_url
        data_url = _json.loads(res_url["result"]["content"][0]["text"])
        assert data_url["ok"] is True and "mode=account" in data_url["auth_url"] and "snzw.hiro%40gmail.com" in data_url["auth_url"]

        res_ro = _call(tc, ro, {"op": "accounts"})
        assert res_ro["result"].get("isError") is True or "403" in str(res_ro)


async def _connect_multi_accounts(pool, sealer, settings, fake: _MultiAccountFakeDrive, transport: httpx.MockTransport):
    async with pool.acquire() as conn, httpx.AsyncClient(transport=transport) as http:
        await _client(conn, sealer)
        for idx, em in enumerate(("hiro@example.com", "blue@example.com")):
            fake.active_auth_email = em
            u = await gdrive.start(conn, sealer, settings, "owner", mode=("primary" if idx == 0 else "account"), login_hint=em)
            q = parse_qs(urlparse(u).query)
            assert await gdrive.finish(conn, sealer, settings, http, f"c-{idx}", q["state"][0], "owner") == em


def _make_drive_env(pool, settings, fake: _MultiAccountFakeDrive):
    from types import SimpleNamespace
    from hakoniwa import auth

    sealer = Sealer(settings.seal_key.get_secret_value())
    transport = httpx.MockTransport(fake.handler)
    st = SimpleNamespace(pool=pool, sealer=sealer, settings=settings, google_transport=transport)
    who = auth.Principal(kind="key", name="nijika", scopes=frozenset({"read", "sealed", "mail", "nijika"}))
    return st, sealer, transport, who


@pytest.mark.asyncio(loop_scope="session")
async def test_transfer_exceeds_2000_nodes_with_native_pagination(pool, clean, settings, monkeypatch) -> None:
    """验收 1a：超过旧 2,000 节点上限（25 目录 + 2,325 文件 = 2,350 节点）强制多页分页完整复制且二次重跑零重复。"""
    import hashlib
    from hakoniwa import gdrive_ops

    fake = _MultiAccountFakeDrive()
    fake.page_limit = 300
    fake.trees["hiro@example.com"] = {"root": []}
    fake.blobs.clear()
    payload = b"P" * 16
    p_md5, p_sha = hashlib.md5(payload).hexdigest(), hashlib.sha256(payload).hexdigest()
    for d in range(25):
        did = f"dir-{d:02d}"
        fake.trees["hiro@example.com"]["root"].append({"id": did, "name": f"分卷{d:02d}", "mimeType": gdrive.FOLDER})
        fake.trees["hiro@example.com"][did] = []
        for f in range(93):
            fid = f"f-{d:02d}-{f:03d}"
            fake.trees["hiro@example.com"][did].append({
                "id": fid, "name": f"item-{f:03d}.bin", "mimeType": "application/octet-stream",
                "size": str(len(payload)), "md5Checksum": p_md5, "sha256Checksum": p_sha,
            })
            fake.blobs[fid] = payload

    monkeypatch.setattr(gdrive_ops, "SYNC_MAX_FILES", 5000)
    st, sealer, transport, who = _make_drive_env(pool, settings, fake)
    await _connect_multi_accounts(pool, sealer, settings, fake, transport)

    listed = await gdrive_ops.nijika_drive_op(st, who, op="list", email="hiro@example.com", recursive=True)
    assert listed["ok"] is True and listed["truncated"] is False
    assert listed["folder_count"] == 25 and listed["file_count"] == 2325

    res = await gdrive_ops.nijika_drive_op(
        st, who, op="transfer", src_email="hiro@example.com", dst_email="blue@example.com", dest_folder="全量2350",
    )
    assert res["ok"] is True and res["status"] == "done"
    assert res["total_folders"] == 25 and res["total_files"] == 2325
    assert res["copied"] == 2325 and res["verified"] == 2325 and res["folders_created"] == 25
    assert res["failed_count"] == 0 and res["skipped_count"] == 0 and fake.src_writes == 0

    res2 = await gdrive_ops.nijika_drive_op(
        st, who, op="transfer", src_email="hiro@example.com", dst_email="blue@example.com", dest_folder="全量2350",
    )
    assert res2["ok"] is True and res2["status"] == "done"
    assert res2["copied"] == 0 and res2["already_exists"] == 2325 and res2["verified"] == 2325
    assert res2["folders_created"] == 0 and res2["folders_reused"] == 25


@pytest.mark.asyncio(loop_scope="session")
async def test_transfer_exceeds_256mb_streaming_resumable_and_hash_verified(pool, clean, settings, monkeypatch) -> None:
    """验收 1b：超过旧 256MB 上限（270 MiB 单文件）走流式 34 块 Resumable Upload 且字节/MD5/SHA-256 全校验通过。"""
    from hakoniwa import gdrive_ops

    size_270m = 270 * 1024 * 1024
    vblob = _VirtualBlob(size_270m)
    fake = _MultiAccountFakeDrive()
    fake.trees["hiro@example.com"] = {
        "root": [{
            "id": "f-big", "name": "archive-270m.tar", "mimeType": "application/x-tar",
            "size": str(size_270m), "md5Checksum": vblob.md5, "sha256Checksum": vblob.sha256,
        }],
    }
    fake.blobs = {"f-big": vblob}
    monkeypatch.setattr(gdrive_ops, "SYNC_MAX_BYTES", size_270m + 1)

    st, sealer, transport, who = _make_drive_env(pool, settings, fake)
    await _connect_multi_accounts(pool, sealer, settings, fake, transport)

    res = await gdrive_ops.nijika_drive_op(
        st, who, op="transfer", src_email="hiro@example.com", dst_email="blue@example.com", dest_folder="大文件测试",
    )
    assert res["ok"] is True and res["status"] == "done"
    assert res["copied"] == 1 and res["copied_bytes"] == size_270m and res["verified"] == 1
    assert res["skipped_count"] == 0 and res["failed_count"] == 0
    assert fake.put_count == 34 and fake.src_writes == 0
    dest_root = fake.trees["blue@example.com"]["root"][0]["id"]
    dst_file = fake.trees["blue@example.com"][dest_root][0]
    assert int(dst_file["size"]) == size_270m
    assert dst_file["md5Checksum"] == vblob.md5 and dst_file["sha256Checksum"] == vblob.sha256


@pytest.mark.asyncio(loop_scope="session")
async def test_transfer_checkpoint_resume_and_server_restart_recovery(pool, clean, settings, monkeypatch) -> None:
    """验收 2：单文件中途崩溃落盘 upload_url+uploaded_bytes；清空内存模拟服务重启后 transfer_status 可查、startup() 自动 308/Range 续传、job_id 手动续传零重复。"""
    import asyncio
    import hashlib
    from hakoniwa import gdrive_ops

    data = bytes((i * 31 + 7) % 251 for i in range(14 * 1024))
    fake = _MultiAccountFakeDrive()
    fake.trees["hiro@example.com"] = {
        "root": [
            {"id": "f-mid", "name": "checkpoint.bin", "mimeType": "application/octet-stream",
             "size": str(len(data)), "md5Checksum": hashlib.md5(data).hexdigest(),
             "sha256Checksum": hashlib.sha256(data).hexdigest()},
        ],
    }
    fake.blobs = {"f-mid": data}
    fake.abort_after_puts = 3  # 前 2 块（8192B）落盘，第 3 块抛出 ReadError
    monkeypatch.setattr(gdrive_ops, "RESUMABLE_CHUNK_BYTES", 4096)
    monkeypatch.setattr(gdrive_ops, "RETRY_BACKOFF_BASE", 0.0)

    st1, sealer, transport, who = _make_drive_env(pool, settings, fake)
    await _connect_multi_accounts(pool, sealer, settings, fake, transport)

    # 1. 首跑在第 3 块中断 -> 任务 done_with_errors，且 DB 保留 upload_url 与 uploaded_bytes == 8192
    r1 = await gdrive_ops.nijika_drive_op(
        st1, who, op="transfer", src_email="hiro@example.com", dst_email="blue@example.com", dest_folder="重启续传",
    )
    jid = r1["job_id"]
    assert r1["status"] == "done_with_errors" and r1["failed_count"] == 1 and r1["verified"] == 0
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT status, upload_url, uploaded_bytes FROM gdrive_transfer_items WHERE job_id=$1 AND src_id='f-mid'", jid)
        assert row["upload_url"].startswith("https://www.googleapis.com/upload/session/")
        assert int(row["uploaded_bytes"]) == 8192
        # 模拟进程在运行中直接被杀（任务仍为 running，项仍为 uploading）
        await conn.execute("UPDATE gdrive_transfer_jobs SET status='running', finished_at=NULL WHERE job_id=$1", jid)
        await conn.execute("UPDATE gdrive_transfer_items SET status='uploading' WHERE job_id=$1 AND src_id='f-mid'", jid)

    # 2. 清空内存协程表并新建状态对象模拟服务重启
    await gdrive_ops.shutdown()
    assert gdrive_ops._TRANSFER_TASKS == {}
    fake.abort_after_puts = None
    st2, _, _, _ = _make_drive_env(pool, settings, fake)

    # 重启后立即查旧任务仍存在，且 list_transfer_jobs 报告 alive=False
    st_before = await gdrive_ops.nijika_drive_op(st2, who, op="transfer_status", job_id=jid)
    assert st_before["ok"] is True and st_before["job_id"] == jid and st_before["alive"] is False
    async with pool.acquire() as conn:
        jobs_list = await gdrive_ops.list_transfer_jobs(conn, limit=5)
        assert any(j["job_id"] == jid and j["alive"] is False for j in jobs_list)

    # 3. startup() 自动按 Postgres 清单恢复，通过 308 查询偏移 8192 并从 Range: bytes=8192- 续传完成
    resumed = await gdrive_ops.startup(st2)
    assert jid in resumed
    task = gdrive_ops._TRANSFER_TASKS.get(jid)
    if task is not None:
        await asyncio.wait_for(task, timeout=15.0)

    st_after = await gdrive_ops.nijika_drive_op(st2, who, op="transfer_status", job_id=jid)
    assert st_after["status"] == "done" and st_after["copied"] == 1 and st_after["verified"] == 1 and st_after["failed_count"] == 0
    assert 8192 in fake.query_offsets
    dest_root = fake.trees["blue@example.com"]["root"][0]["id"]
    dst_files = fake.trees["blue@example.com"][dest_root]
    assert len(dst_files) == 1 and fake.blobs[dst_files[0]["id"]] == data

    # 4. 手动按 job_id 续传：不重复上传，目录仍仅 1 个文件
    r_manual = await gdrive_ops.nijika_drive_op(st2, who, op="transfer", job_id=jid)
    assert r_manual["ok"] is True and r_manual["resumed"] is True and r_manual["status"] == "done"
    assert len(fake.trees["blue@example.com"][dest_root]) == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_transfer_partial_308_range_preserves_unaccepted_bytes_and_rejects_bad_ranges(pool, clean, settings, monkeypatch) -> None:
    """回归：308 部分确认保留未确认尾部字节不丢；格式非法 Range、越界偏移与连续 0 字节确认均显式失败不死循环。"""
    import hashlib
    from hakoniwa import gdrive_ops

    data = bytes((i * 53 + 13) % 256 for i in range(11_000))
    fake = _MultiAccountFakeDrive()
    fake.trees["hiro@example.com"] = {
        "root": [
            {"id": "f-part", "name": "partial.bin", "mimeType": "application/octet-stream",
             "size": str(len(data)), "md5Checksum": hashlib.md5(data).hexdigest(),
             "sha256Checksum": hashlib.sha256(data).hexdigest()},
        ],
    }
    fake.blobs = {"f-part": data}
    fake.partial_308_cap = 1500
    monkeypatch.setattr(gdrive_ops, "RESUMABLE_CHUNK_BYTES", 4096)
    monkeypatch.setattr(gdrive_ops, "RETRY_BACKOFF_BASE", 0.0)

    st, sealer, transport, who = _make_drive_env(pool, settings, fake)
    await _connect_multi_accounts(pool, sealer, settings, fake, transport)

    # 1) 多次部分确认 308（含中间块与尾块）：未确认尾部保留在缓冲中，最终字节与双哈希完全一致
    res = await gdrive_ops.nijika_drive_op(
        st, who, op="transfer", src_email="hiro@example.com", dst_email="blue@example.com", dest_folder="部分308测试",
    )
    assert res["ok"] is True and res["status"] == "done" and res["copied"] == 1 and res["verified"] == 1
    assert fake.put_count >= 7
    dest_root = fake.trees["blue@example.com"]["root"][0]["id"]
    dst_file = fake.trees["blue@example.com"][dest_root][0]
    assert fake.blobs[dst_file["id"]] == data
    assert dst_file["md5Checksum"] == hashlib.md5(data).hexdigest()
    assert dst_file["sha256Checksum"] == hashlib.sha256(data).hexdigest()

    # 2) Range 格式非法 -> 明确报错
    fake.partial_308_cap = None
    fake.inject_bad_range = "bytes=not-a-range"
    r_bad = await gdrive_ops.nijika_drive_op(
        st, who, op="transfer", src_email="hiro@example.com", dst_email="blue@example.com", dest_folder="异常Range1",
    )
    assert r_bad["status"] == "done_with_errors" and r_bad["failed_count"] == 1
    assert "Range 格式异常" in r_bad["failed"][0]["error"]

    # 3) 偏移落在已发块之外 -> 明确报错
    fake.inject_bad_range = "bytes=0-99999"
    r_oob = await gdrive_ops.nijika_drive_op(
        st, who, op="transfer", src_email="hiro@example.com", dst_email="blue@example.com", dest_folder="异常Range2",
    )
    assert r_oob["status"] == "done_with_errors" and r_oob["failed_count"] == 1
    assert "偏移异常" in r_oob["failed"][0]["error"]

    # 4) 连续多轮确认 0 字节 -> 失败退出，不死循环
    fake.inject_zero_progress_308 = True
    r_stall = await gdrive_ops.nijika_drive_op(
        st, who, op="transfer", src_email="hiro@example.com", dst_email="blue@example.com", dest_folder="零进展308",
    )
    fake.inject_zero_progress_308 = False
    assert r_stall["status"] == "done_with_errors" and r_stall["failed_count"] == 1
    assert "连续未确认任何字节" in r_stall["failed"][0]["error"]


@pytest.mark.asyncio(loop_scope="session")
async def test_transfer_503_after_partial_commit_queries_offset_and_realigns(pool, clean, settings, monkeypatch) -> None:
    """复查回归：分块 PUT 在服务端部分落盘后返回 503，客户端不得盲重发旧偏移，必须先查服务端已确认偏移并对齐续传。"""
    import hashlib
    from hakoniwa import gdrive_ops

    data = bytes((i * 73 + 19) % 256 for i in range(11_000))
    fake = _MultiAccountFakeDrive()
    fake.trees["hiro@example.com"] = {
        "root": [
            {"id": "f-503", "name": "realign503.bin", "mimeType": "application/octet-stream",
             "size": str(len(data)), "md5Checksum": hashlib.md5(data).hexdigest(),
             "sha256Checksum": hashlib.sha256(data).hexdigest()},
        ],
    }
    fake.blobs = {"f-503": data}
    # 第 1 次 PUT(0..4095) 正常 308；
    # 第 2 次 PUT(4096..8191) 服务端先提交 1500B（到 5595）再返 503；
    # 对齐后第 3 次 PUT(5596..9691) 正常 308；
    # 第 4 次 PUT(9692..10999) 服务端先提交 1000B（到 10691）再返 503；
    # 对齐后第 5 次 PUT(10692..10999) 返回 200 完成。
    fake.inject_503_partial = {2: 1500, 4: 1000}
    monkeypatch.setattr(gdrive_ops, "RESUMABLE_CHUNK_BYTES", 4096)
    monkeypatch.setattr(gdrive_ops, "RETRY_BACKOFF_BASE", 0.0)

    st, sealer, transport, who = _make_drive_env(pool, settings, fake)
    await _connect_multi_accounts(pool, sealer, settings, fake, transport)

    res = await gdrive_ops.nijika_drive_op(
        st, who, op="transfer", src_email="hiro@example.com", dst_email="blue@example.com", dest_folder="503重齐测试",
    )
    assert res["ok"] is True and res["status"] == "done"
    assert res["copied"] == 1 and res["verified"] == 1 and res["failed_count"] == 0
    # 关键断言：服务端 503 后确实发起了状态查询并拿到精确已提交偏移 5596 与 10692
    assert 5596 in fake.query_offsets and 10692 in fake.query_offsets
    # 关键断言：绝未盲目重发旧字节段，发送顺序严格按已确认偏移重齐
    assert fake.sent_ranges == [
        "bytes 0-4095/11000",
        "bytes 4096-8191/11000",
        "bytes 5596-9691/11000",
        "bytes 9692-10999/11000",
        "bytes 10692-10999/11000",
    ]
    dest_root = fake.trees["blue@example.com"]["root"][0]["id"]
    dst_file = fake.trees["blue@example.com"][dest_root][0]
    assert fake.blobs[dst_file["id"]] == data
    assert dst_file["md5Checksum"] == hashlib.md5(data).hexdigest()
    assert dst_file["sha256Checksum"] == hashlib.sha256(data).hexdigest()

    # 附测：最后一块全部提交后返 503，状态查询直接返回 200 结案
    fake.sent_ranges.clear()
    fake.query_offsets.clear()
    fake.put_count = 0
    fake.inject_503_partial = {3: 2808}  # 第 3 块(8192..10999)全落盘后返 503
    res_fin = await gdrive_ops.nijika_drive_op(
        st, who, op="transfer", src_email="hiro@example.com", dst_email="blue@example.com", dest_folder="503尾块结案",
    )
    assert res_fin["ok"] is True and res_fin["status"] == "done" and res_fin["verified"] == 1
    assert len(fake.sent_ranges) == 3


@pytest.mark.asyncio(loop_scope="session")
async def test_transfer_same_name_different_files_and_folders(pool, clean, settings) -> None:
    """验收 3a：同名两目录、同名同大小不同内容两文件、同名同内容不同 ID 两文件、0 字节文件均独立无损复制，二次重跑零重复。"""
    import hashlib
    from hakoniwa import gdrive_ops

    def _f(fid: str, name: str, raw: bytes) -> dict:
        return {
            "id": fid, "name": name, "mimeType": "text/plain", "size": str(len(raw)),
            "md5Checksum": hashlib.md5(raw).hexdigest(), "sha256Checksum": hashlib.sha256(raw).hexdigest(),
        }

    fake = _MultiAccountFakeDrive()
    fake.trees["hiro@example.com"] = {
        "root": [
            {"id": "d-a", "name": "报告", "mimeType": gdrive.FOLDER},
            {"id": "d-b", "name": "报告", "mimeType": gdrive.FOLDER},
            _f("f-n1", "note.txt", b"AAAA1111"),
            _f("f-n2", "note.txt", b"BBBB2222"),
            _f("f-s1", "same.txt", b"IDENTICAL"),
            _f("f-s2", "same.txt", b"IDENTICAL"),
            _f("f-z0", "empty.txt", b""),
        ],
        "d-a": [_f("f-da", "a.txt", b"FROM-A")],
        "d-b": [_f("f-db", "b.txt", b"FROM-B")],
    }
    fake.blobs = {
        "f-n1": b"AAAA1111", "f-n2": b"BBBB2222", "f-s1": b"IDENTICAL",
        "f-s2": b"IDENTICAL", "f-z0": b"", "f-da": b"FROM-A", "f-db": b"FROM-B",
    }

    st, sealer, transport, who = _make_drive_env(pool, settings, fake)
    await _connect_multi_accounts(pool, sealer, settings, fake, transport)

    res = await gdrive_ops.nijika_drive_op(
        st, who, op="transfer", src_email="hiro@example.com", dst_email="blue@example.com", dest_folder="同名区分",
    )
    assert res["ok"] is True and res["status"] == "done"
    assert res["folders_created"] == 2 and res["copied"] == 7 and res["verified"] == 7 and res["failed_count"] == 0
    dest_root = fake.trees["blue@example.com"]["root"][0]["id"]
    root_kids = fake.trees["blue@example.com"][dest_root]
    sub_dirs = [k for k in root_kids if k["mimeType"] == gdrive.FOLDER]
    assert len(sub_dirs) == 2 and {k["appProperties"]["hk_src_id"] for k in sub_dirs} == {"d-a", "d-b"}
    notes = [k for k in root_kids if k["name"] == "note.txt"]
    assert len(notes) == 2 and {fake.blobs[k["id"]] for k in notes} == {b"AAAA1111", b"BBBB2222"}
    sames = [k for k in root_kids if k["name"] == "same.txt"]
    assert len(sames) == 2 and {k["appProperties"]["hk_src_id"] for k in sames} == {"f-s1", "f-s2"}

    res2 = await gdrive_ops.nijika_drive_op(
        st, who, op="transfer", src_email="hiro@example.com", dst_email="blue@example.com", dest_folder="同名区分",
    )
    assert res2["ok"] is True and res2["copied"] == 0 and res2["already_exists"] == 7 and res2["verified"] == 7
    assert res2["folders_created"] == 0 and res2["folders_reused"] == 2


@pytest.mark.asyncio(loop_scope="session")
async def test_transfer_continues_existing_partial_dest_folder_without_duplicates(pool, clean, settings) -> None:
    """验收 3b：接着复制旧版本产出的无 appProperties 半成品目标文件夹（支持 dest_folder 与 dest_folder_id），不新建重复文件夹、按内容校验复用、不破坏同名不同内容旧文件。"""
    import hashlib
    from hakoniwa import gdrive_ops

    ok_bytes = b"ALREADY-UPLOADED-OK"
    diff_src = b"SRC-VERSION-NEW1"
    diff_old = b"OLD-VERSION-DIFF"
    miss_bytes = b"MISSING-IN-OLD-RUN"

    fake = _MultiAccountFakeDrive()
    fake.trees["hiro@example.com"] = {
        "root": [
            {"id": "d-sub", "name": "相册", "mimeType": gdrive.FOLDER},
            {"id": "f-ok", "name": "ok.bin", "mimeType": "application/octet-stream",
             "size": str(len(ok_bytes)), "md5Checksum": hashlib.md5(ok_bytes).hexdigest(),
             "sha256Checksum": hashlib.sha256(ok_bytes).hexdigest()},
            {"id": "f-diff", "name": "clash.txt", "mimeType": "text/plain",
             "size": str(len(diff_src)), "md5Checksum": hashlib.md5(diff_src).hexdigest(),
             "sha256Checksum": hashlib.sha256(diff_src).hexdigest()},
        ],
        "d-sub": [
            {"id": "f-miss", "name": "new.jpg", "mimeType": "image/jpeg",
             "size": str(len(miss_bytes)), "md5Checksum": hashlib.md5(miss_bytes).hexdigest(),
             "sha256Checksum": hashlib.sha256(miss_bytes).hexdigest()},
        ],
    }
    fake.blobs = {"f-ok": ok_bytes, "f-diff": diff_src, "f-miss": miss_bytes}

    # 预置旧版本半成品目标目录（无 appProperties）
    fake.trees["blue@example.com"] = {
        "root": [{"id": "legacy-root", "name": "旧半成品目录", "mimeType": gdrive.FOLDER}],
        "legacy-root": [
            {"id": "legacy-sub", "name": "相册", "mimeType": gdrive.FOLDER},
            {"id": "legacy-ok", "name": "ok.bin", "mimeType": "application/octet-stream",
             "size": str(len(ok_bytes)), "md5Checksum": hashlib.md5(ok_bytes).hexdigest(),
             "sha256Checksum": hashlib.sha256(ok_bytes).hexdigest()},
            {"id": "legacy-diff", "name": "clash.txt", "mimeType": "text/plain",
             "size": str(len(diff_old)), "md5Checksum": hashlib.md5(diff_old).hexdigest(),
             "sha256Checksum": hashlib.sha256(diff_old).hexdigest()},
        ],
        "legacy-sub": [],
    }
    fake.blobs["legacy-ok"] = ok_bytes
    fake.blobs["legacy-diff"] = diff_old

    st, sealer, transport, who = _make_drive_env(pool, settings, fake)
    await _connect_multi_accounts(pool, sealer, settings, fake, transport)

    # dry_run 明确识别已有目标文件夹
    dry = await gdrive_ops.nijika_drive_op(
        st, who, op="transfer", src_email="hiro@example.com", dst_email="blue@example.com",
        dest_folder="旧半成品目录", dry_run=True,
    )
    assert dry["ok"] is True and dry["existing_dest_folder_id"] == "legacy-root" and dry["can_continue_existing_folder"] is True

    # 1) 按 dest_folder 名称接着复制
    res = await gdrive_ops.nijika_drive_op(
        st, who, op="transfer", src_email="hiro@example.com", dst_email="blue@example.com", dest_folder="旧半成品目录",
    )
    assert res["ok"] is True and res["status"] == "done" and res["dest_folder_id"] == "legacy-root"
    assert res["folders_created"] == 0 and res["folders_reused"] == 1
    assert res["already_exists"] == 1 and res["copied"] == 2 and res["verified"] == 3
    assert len(fake.trees["blue@example.com"]["root"]) == 1  # 未重复创建根目录
    assert fake.blobs["legacy-diff"] == diff_old  # 同名不同内容旧文件原样保留
    clashes = [k for k in fake.trees["blue@example.com"]["legacy-root"] if k["name"] == "clash.txt"]
    assert len(clashes) == 2 and {fake.blobs[k["id"]] for k in clashes} == {diff_old, diff_src}
    sub_files = fake.trees["blue@example.com"]["legacy-sub"]
    assert len(sub_files) == 1 and fake.blobs[sub_files[0]["id"]] == miss_bytes
    assert fake.src_writes == 0 and fake.permission_writes == 0 and fake.deletes == 0

    # 2) 按 dest_folder_id 再次续传：全部命中复用，零重复上传、零新建文件夹
    res_id = await gdrive_ops.nijika_drive_op(
        st, who, op="transfer", src_email="hiro@example.com", dst_email="blue@example.com", dest_folder_id="legacy-root",
    )
    assert res_id["ok"] is True and res_id["copied"] == 0 and res_id["already_exists"] == 3 and res_id["verified"] == 3
    assert res_id["folders_created"] == 0 and res_id["folders_reused"] == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_transfer_checksum_mismatch_blocks_done_and_patches_in_place_on_resume(pool, clean, settings) -> None:
    """验收 3c：目标返回内容哈希不符时阻断标 done；续传时原地 PATCH 修复而非制造重复文件。"""
    import hashlib
    from hakoniwa import gdrive_ops

    raw = b"INTEGRITY-GUARD-PAYLOAD"
    fake = _MultiAccountFakeDrive()
    fake.trees["hiro@example.com"] = {
        "root": [{
            "id": "f-int", "name": "verify.dat", "mimeType": "application/octet-stream",
            "size": str(len(raw)), "md5Checksum": hashlib.md5(raw).hexdigest(),
            "sha256Checksum": hashlib.sha256(raw).hexdigest(),
        }],
    }
    fake.blobs = {"f-int": raw}
    fake.tamper_md5_names.add("verify.dat")

    st, sealer, transport, who = _make_drive_env(pool, settings, fake)
    await _connect_multi_accounts(pool, sealer, settings, fake, transport)

    r1 = await gdrive_ops.nijika_drive_op(
        st, who, op="transfer", src_email="hiro@example.com", dst_email="blue@example.com", dest_folder="校验门禁",
    )
    assert r1["status"] == "done_with_errors" and r1["verified"] == 0 and r1["failed_count"] == 1
    assert "内容校验失败" in r1["failed"][0]["error"]

    fake.tamper_md5_names.clear()
    r2 = await gdrive_ops.nijika_drive_op(st, who, op="transfer", job_id=r1["job_id"])
    assert r2["ok"] is True and r2["status"] == "done" and r2["verified"] == 1 and r2["failed_count"] == 0
    assert fake.patch_repairs == 1
    dest_root = fake.trees["blue@example.com"]["root"][0]["id"]
    assert len(fake.trees["blue@example.com"][dest_root]) == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_transfer_google_native_strict_checksum_and_zero_byte_patch_keeps_identity(pool, clean, settings) -> None:
    """回归：Google 原生文档必须比对真实导出哈希（不凭同名非空跳过）；0 字节文件原地 PATCH 保留 hk_src_id 零重复。"""
    import hashlib
    from hakoniwa import gdrive_ops

    doc_real = b"REAL-DOCX-EXPORT-V2"
    doc_stale = b"WRONG-OLD-DOCX-DATA"
    sheet_real = b"REAL-XLSX-EXPORT-V1"

    fake = _MultiAccountFakeDrive()
    fake.trees["hiro@example.com"] = {
        "root": [
            {"id": "g-doc", "name": "计划书", "mimeType": "application/vnd.google-apps.document",
             "modifiedTime": "2026-11-23T05:00:00Z"},
            {"id": "g-sheet", "name": "预算表", "mimeType": "application/vnd.google-apps.spreadsheet",
             "modifiedTime": "2026-11-23T05:00:00Z"},
            {"id": "f-zero", "name": "placeholder.txt", "mimeType": "text/plain", "size": "0",
             "md5Checksum": hashlib.md5(b"").hexdigest(), "sha256Checksum": hashlib.sha256(b"").hexdigest()},
        ],
    }
    fake.blobs = {"g-doc": doc_real, "g-sheet": sheet_real, "f-zero": b""}
    fake.trees["blue@example.com"] = {
        "root": [{"id": "d-legacy", "name": "原生校验", "mimeType": gdrive.FOLDER}],
        "d-legacy": [
            # 同名非空但内容错误的旧 .docx -> 不可误判为 already_exists
            {"id": "old-docx", "name": "计划书.docx", "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
             "size": str(len(doc_stale)), "md5Checksum": hashlib.md5(doc_stale).hexdigest(),
             "sha256Checksum": hashlib.sha256(doc_stale).hexdigest()},
            # 真实导出哈希完全一致的旧 .xlsx -> 校验后复用不重传
            {"id": "old-xlsx", "name": "预算表.xlsx", "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
             "size": str(len(sheet_real)), "md5Checksum": hashlib.md5(sheet_real).hexdigest(),
             "sha256Checksum": hashlib.sha256(sheet_real).hexdigest()},
            # 已被破坏成非空的 0 字节绑定副本 -> 必须走 multipart PATCH 修复并保留 hk_src_id
            {"id": "bad-zero", "name": "placeholder.txt", "mimeType": "text/plain", "size": "4",
             "md5Checksum": hashlib.md5(b"JUNK").hexdigest(), "sha256Checksum": hashlib.sha256(b"JUNK").hexdigest(),
             "appProperties": {"hk_src_id": "f-zero", "hk_src_email": "hiro@example.com"}},
        ],
    }
    fake.blobs["old-docx"] = doc_stale
    fake.blobs["old-xlsx"] = sheet_real
    fake.blobs["bad-zero"] = b"JUNK"

    st, sealer, transport, who = _make_drive_env(pool, settings, fake)
    await _connect_multi_accounts(pool, sealer, settings, fake, transport)

    res = await gdrive_ops.nijika_drive_op(
        st, who, op="transfer", src_email="hiro@example.com", dst_email="blue@example.com", dest_folder_id="d-legacy",
    )
    assert res["ok"] is True and res["status"] == "done"
    assert res["copied"] == 2 and res["already_exists"] == 1 and res["verified"] == 3
    kids = fake.trees["blue@example.com"]["d-legacy"]
    docx_files = [k for k in kids if k["name"] == "计划书.docx"]
    assert len(docx_files) == 2 and {fake.blobs[k["id"]] for k in docx_files} == {doc_stale, doc_real}
    xlsx_files = [k for k in kids if k["name"] == "预算表.xlsx"]
    assert len(xlsx_files) == 1
    zero_entry = next(k for k in kids if k["id"] == "bad-zero")
    assert int(zero_entry["size"]) == 0 and zero_entry["appProperties"]["hk_src_id"] == "f-zero"

    # 二次续传零重复
    res2 = await gdrive_ops.nijika_drive_op(
        st, who, op="transfer", src_email="hiro@example.com", dst_email="blue@example.com", dest_folder_id="d-legacy",
    )
    assert res2["ok"] is True and res2["copied"] == 0 and res2["already_exists"] == 3 and res2["verified"] == 3


@pytest.mark.asyncio(loop_scope="session")
async def test_update_item_atomic_missing_row_raises_runtime_error(pool, clean) -> None:
    """回归：_update_item_atomic 更新不到目标清单行时必须显式抛 RuntimeError，不依赖 assert。"""
    from hakoniwa import gdrive_ops

    with pytest.raises(RuntimeError, match="missing during update"):
        await gdrive_ops._update_item_atomic(pool, "drv-nonexistent", "src-missing", status="failed")


@pytest.mark.asyncio(loop_scope="session")
async def test_transfer_source_download_5xx_retries_and_206_range_mismatch_rejected(pool, clean, settings, monkeypatch) -> None:
    """复查回归：源下载与导出遇临时 503 自动重试成功；断点续传收到 206 但 Content-Range 起始偏移不符时必须报错。"""
    import hashlib
    from hakoniwa import gdrive_ops

    bin_data = bytes((i * 41 + 5) % 256 for i in range(10 * 1024))
    doc_data = b"EXPORTED-DOC-AFTER-503-RETRY"
    fake = _MultiAccountFakeDrive()
    fake.trees["hiro@example.com"] = {
        "root": [
            {"id": "f-src503", "name": "src503.bin", "mimeType": "application/octet-stream",
             "size": str(len(bin_data)), "md5Checksum": hashlib.md5(bin_data).hexdigest(),
             "sha256Checksum": hashlib.sha256(bin_data).hexdigest()},
            {"id": "g-exp503", "name": "方案", "mimeType": "application/vnd.google-apps.document",
             "modifiedTime": "2026-11-23T08:00:00Z"},
        ],
    }
    fake.blobs = {"f-src503": bin_data, "g-exp503": doc_data}
    fake.inject_src_503_once = {"f-src503", "g-exp503"}
    monkeypatch.setattr(gdrive_ops, "RESUMABLE_CHUNK_BYTES", 4096)
    monkeypatch.setattr(gdrive_ops, "RETRY_BACKOFF_BASE", 0.0)

    st, sealer, transport, who = _make_drive_env(pool, settings, fake)
    await _connect_multi_accounts(pool, sealer, settings, fake, transport)

    # 1) 源普通下载与原生导出各遇一次 503，均重试成功并校验通过
    res = await gdrive_ops.nijika_drive_op(
        st, who, op="transfer", src_email="hiro@example.com", dst_email="blue@example.com", dest_folder="源503重试",
    )
    assert res["ok"] is True and res["status"] == "done" and res["copied"] == 2 and res["verified"] == 2 and res["failed_count"] == 0
    assert "active_in_process" not in res and "alive" in res

    # 2) 断点续传源下载返回 206 但 Content-Range 起始偏移与请求的 4096 不一致 -> 必须显式报错阻断
    fake.trees["hiro@example.com"]["root"] = [
        {"id": "f-206bad", "name": "bad206.bin", "mimeType": "application/octet-stream",
         "size": str(len(bin_data)), "md5Checksum": hashlib.md5(bin_data).hexdigest(),
         "sha256Checksum": hashlib.sha256(bin_data).hexdigest()},
    ]
    fake.blobs["f-206bad"] = bin_data
    fake.put_count = 0
    fake.abort_after_puts = 2  # 第 1 块(4096B)落盘，第 2 块中断
    r_mid = await gdrive_ops.nijika_drive_op(
        st, who, op="transfer", src_email="hiro@example.com", dst_email="blue@example.com", dest_folder="坏206校验",
    )
    assert r_mid["status"] == "done_with_errors" and r_mid["failed_count"] == 1

    fake.abort_after_puts = None
    fake.inject_bad_206_range = f"bytes 0-{len(bin_data) - 1}/{len(bin_data)}"  # 期望 4096，实际返 0
    r_bad206 = await gdrive_ops.nijika_drive_op(st, who, op="transfer", job_id=r_mid["job_id"])
    assert r_bad206["status"] == "done_with_errors" and r_bad206["failed_count"] == 1 and r_bad206["verified"] == 0
    assert "Content-Range 起始偏移异常" in r_bad206["failed"][0]["error"]


@pytest.mark.asyncio(loop_scope="session")
async def test_incremental_scan_resumes_after_mid_scan_interruption(pool, clean, settings, monkeypatch):
    """回归：整盘扫描逐目录边扫边落库；中途中断重启后从剩余未扫目录续扫，不再清零重扫根目录。"""
    import hashlib
    from hakoniwa import gdrive_ops
    fake = _MultiAccountFakeDrive()
    a_bytes = b"alpha-content"
    b_bytes = b"beta-content-2"
    fake.trees["hiro@example.com"] = {
        "root": [
            {"id": "dir-a", "name": "DirA", "mimeType": gdrive.FOLDER},
            {"id": "dir-b", "name": "DirB", "mimeType": gdrive.FOLDER},
        ],
        "dir-a": [
            {"id": "f-a1", "name": "a1.txt", "mimeType": "text/plain",
             "size": str(len(a_bytes)), "md5Checksum": hashlib.md5(a_bytes).hexdigest(),
             "sha256Checksum": hashlib.sha256(a_bytes).hexdigest()},
        ],
        "dir-b": [
            {"id": "f-b1", "name": "b1.txt", "mimeType": "text/plain",
             "size": str(len(b_bytes)), "md5Checksum": hashlib.md5(b_bytes).hexdigest(),
             "sha256Checksum": hashlib.sha256(b_bytes).hexdigest()},
        ],
    }
    fake.blobs = {"f-a1": a_bytes, "f-b1": b_bytes}
    monkeypatch.setattr(gdrive_ops, "RETRY_BACKOFF_BASE", 0.0)

    st, sealer, transport, who = _make_drive_env(pool, settings, fake)
    await _connect_multi_accounts(pool, sealer, settings, fake, transport)

    # 1) 构造扫完 root 与 dir-a、尚未扫 dir-b 就被重启打断的中间现场
    job_id = "drv-midscan-resume"
    await gdrive_ops._create_job_atomic(
        pool, job_id=job_id, src_email="hiro@example.com", dst_email="blue@example.com",
        src_folder_id="root", dest_folder="中途续扫测试", dest_folder_id="", tree=None,
    )
    async with pool.acquire() as conn, conn.transaction():
        await conn.executemany(
            """INSERT INTO gdrive_transfer_items(
                   job_id, seq, src_id, parent_src_id, item_type, name, target_name,
                   rel_path, dir_path, mime_type, src_size, src_md5, src_sha256, src_modified_time, can_download, note
               ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16)""",
            [
                (job_id, 1, "dir-a", "root", "folder", "DirA", "DirA", "DirA", "", gdrive.FOLDER, 0, "", "", "", True, "scanned"),
                (job_id, 2, "dir-b", "root", "folder", "DirB", "DirB", "DirB", "", gdrive.FOLDER, 0, "", "", "", True, ""),
                (job_id, 3, "f-a1", "dir-a", "file", "a1.txt", "a1.txt", "DirA/a1.txt", "DirA", "text/plain",
                 len(a_bytes), hashlib.md5(a_bytes).hexdigest(), hashlib.sha256(a_bytes).hexdigest(), "", True, ""),
            ],
        )

    # 2) 记录扫描请求，验证续扫只扫未扫的 dir-b，不会重复扫 root 或 dir-a
    listed_parents: list[str] = []
    orig_list = gdrive_ops._list_children_all

    async def spy_list(http, tok_box, parent, *, folders_only=None):
        if tok_box._email == "hiro@example.com":
            listed_parents.append(parent)
        return await orig_list(http, tok_box, parent, folders_only=folders_only)

    monkeypatch.setattr(gdrive_ops, "_list_children_all", spy_list)

    await gdrive_ops._run_job(st, job_id)
    assert listed_parents == ["dir-b"], f"应仅续扫未扫的 dir-b，实际扫了 {listed_parents}"

    res = await gdrive_ops.nijika_drive_op(st, who, op="transfer_status", job_id=job_id)
    assert res["ok"] is True and res["status"] == "done" and res["scan_complete"] is True
    assert res["total_folders"] == 2 and res["total_files"] == 2
    assert res["copied"] == 2 and res["verified"] == 2 and res["failed_count"] == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_transfer_cancel_zero_rescan_and_exclude_names(pool, clean, settings, monkeypatch) -> None:
    """2026-11-24 回归：
    1) exclude_names 跳过缓存目录（不递归子目录），list/dry_run 输出 top_folders_summary 与 cache_noise_files；
    2) 重启恢复时已建好的 done 目录零重扫（不发 GET 列目标子目录）；
    3) op='cancel' 彻底中止任务并置 status='cancelled'，startup() 不再自动恢复。
    """
    import asyncio
    import hashlib
    from hakoniwa import gdrive_ops

    keep_b = b"COLAB-MODEL-WEIGHTS"
    junk_b = b"UV-CACHE-BLOB"
    fake = _MultiAccountFakeDrive()
    fake.trees["hiro@example.com"] = {
        "root": [
            {"id": "d-colab", "name": "Colab", "mimeType": gdrive.FOLDER},
            {"id": "d-uv", "name": "uv-cache", "mimeType": gdrive.FOLDER},
        ],
        "d-colab": [
            {"id": "f-keep", "name": "model.bin", "mimeType": "application/octet-stream",
             "size": str(len(keep_b)), "md5Checksum": hashlib.md5(keep_b).hexdigest(),
             "sha256Checksum": hashlib.sha256(keep_b).hexdigest()},
        ],
        "d-uv": [
            {"id": "d-uv-sub", "name": "wheels", "mimeType": gdrive.FOLDER},
            {"id": "f-junk1", "name": "a.whl", "mimeType": "application/octet-stream",
             "size": str(len(junk_b)), "md5Checksum": hashlib.md5(junk_b).hexdigest(),
             "sha256Checksum": hashlib.sha256(junk_b).hexdigest()},
        ],
        "d-uv-sub": [
            {"id": "f-junk2", "name": "b.whl", "mimeType": "application/octet-stream",
             "size": str(len(junk_b)), "md5Checksum": hashlib.md5(junk_b).hexdigest(),
             "sha256Checksum": hashlib.sha256(junk_b).hexdigest()},
        ],
    }
    fake.blobs = {"f-keep": keep_b, "f-junk1": junk_b, "f-junk2": junk_b}
    monkeypatch.setattr(gdrive_ops, "RETRY_BACKOFF_BASE", 0.0)

    st, sealer, transport, who = _make_drive_env(pool, settings, fake)
    await _connect_multi_accounts(pool, sealer, settings, fake, transport)

    # 1) 不排除时，list 输出 top_folders_summary 与 cache_noise_files=2
    full_list = await gdrive_ops.nijika_drive_op(st, who, op="list", email="hiro@example.com", recursive=True)
    assert full_list["ok"] is True and full_list["file_count"] == 3 and full_list["cache_noise_files"] == 2
    top_names = {t["name"]: t for t in full_list["top_folders_summary"]}
    assert top_names["Colab"]["files"] == 1 and top_names["uv-cache"]["files"] == 2

    # 传 exclude_names=['uv-cache'] 时，完全不进入 uv-cache/wheels
    listed_src: list[str] = []
    orig_list = gdrive_ops._list_children_all

    async def spy_src(http, tok_box, parent, *, folders_only=None):
        if tok_box._email == "hiro@example.com":
            listed_src.append(parent)
        return await orig_list(http, tok_box, parent, folders_only=folders_only)

    monkeypatch.setattr(gdrive_ops, "_list_children_all", spy_src)
    filtered = await gdrive_ops.nijika_drive_op(
        st, who, op="list", email="hiro@example.com", recursive=True, exclude_names=["uv-cache"],
    )
    assert filtered["file_count"] == 1 and filtered["excluded_count"] == 1 and filtered["cache_noise_files"] == 0
    assert "d-uv" not in listed_src and "d-uv-sub" not in listed_src
    monkeypatch.setattr(gdrive_ops, "_list_children_all", orig_list)

    # 2) 重启恢复时已 done 目录零重扫（Pass 1 不对已完成目录调 _list_children_all）
    job_id = "drv-zero-rescan"
    fake.trees["blue@example.com"]["root"] = [{"id": "dst-root", "name": "零重扫", "mimeType": gdrive.FOLDER}]
    fake.trees["blue@example.com"]["dst-root"] = [{"id": "dst-colab", "name": "Colab", "mimeType": gdrive.FOLDER}]
    fake.trees["blue@example.com"]["dst-colab"] = []
    await gdrive_ops._create_job_atomic(
        pool, job_id=job_id, src_email="hiro@example.com", dst_email="blue@example.com",
        src_folder_id="root", dest_folder="零重扫", dest_folder_id="dst-root", tree=None,
    )
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("UPDATE gdrive_transfer_jobs SET scan_complete=true, status='running' WHERE job_id=$1", job_id)
        await conn.executemany(
            """INSERT INTO gdrive_transfer_items(
                   job_id, seq, src_id, parent_src_id, item_type, name, target_name,
                   rel_path, dir_path, mime_type, src_size, src_md5, src_sha256, src_modified_time,
                   can_download, status, dst_id, dst_parent_id
               ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18)""",
            [
                (job_id, 1, "d-colab", "root", "folder", "Colab", "Colab", "Colab", "", gdrive.FOLDER,
                 0, "", "", "", True, "done", "dst-colab", "dst-root"),
                (job_id, 2, "f-keep", "d-colab", "file", "model.bin", "model.bin", "Colab/model.bin", "Colab",
                 "application/octet-stream", len(keep_b), hashlib.md5(keep_b).hexdigest(), hashlib.sha256(keep_b).hexdigest(),
                 "", True, "pending", "", ""),
            ],
        )

    dst_folder_lists: list[str] = []

    async def spy_dst_folders(http, tok_box, parent, *, folders_only=None):
        if tok_box._email == "blue@example.com" and folders_only is True:
            dst_folder_lists.append(parent)
        return await orig_list(http, tok_box, parent, folders_only=folders_only)

    monkeypatch.setattr(gdrive_ops, "_list_children_all", spy_dst_folders)
    await gdrive_ops._run_job(st, job_id)
    assert dst_folder_lists == [], f"已完成目录不应在 Pass 1 再次列目标目录，实际：{dst_folder_lists}"
    st_done = await gdrive_ops.nijika_drive_op(st, who, op="transfer_status", job_id=job_id)
    assert st_done["status"] == "done" and st_done["copied"] == 1 and st_done["verified"] == 1
    monkeypatch.setattr(gdrive_ops, "_list_children_all", orig_list)

    # 3) op='cancel' 彻底中止后台任务，status='cancelled' 且 startup() 不再恢复
    gate = asyncio.Event()
    started = asyncio.Event()

    async def slow_list(http, tok_box, parent, *, folders_only=None):
        started.set()
        await gate.wait()
        return await orig_list(http, tok_box, parent, folders_only=folders_only)

    monkeypatch.setattr(gdrive_ops, "_list_children_all", slow_list)
    bg = await gdrive_ops.nijika_drive_op(
        st, who, op="transfer", src_email="hiro@example.com", dst_email="blue@example.com",
        dest_folder="可中止任务", background=True, exclude_names=["uv-cache"],
    )
    assert bg["background"] is True and bg["job_id"]
    await asyncio.wait_for(started.wait(), timeout=2.0)

    cancelled = await gdrive_ops.nijika_drive_op(st, who, op="cancel", job_id=bg["job_id"])
    assert cancelled["ok"] is True and cancelled["cancelled"] is True and cancelled["status"] == "cancelled"
    assert cancelled["alive"] is False and bg["job_id"] not in gdrive_ops._JOB_EXCLUDES
    monkeypatch.setattr(gdrive_ops, "_list_children_all", orig_list)
    resumed = await gdrive_ops.startup(st)
    assert bg["job_id"] not in resumed



@pytest.mark.asyncio(loop_scope="session")
async def test_drive_share_and_shortcut_ops_and_exit_gate(pool, clean, settings) -> None:
    """2026-12-07 方案 A 回归：完整 Drive OAuth 升权、op='share'（幂等/升角/URL 提取/旧权限阻断）与 op='shortcut'（自动沿用原名/幂等/未共享报错），且 exit_gate 不可信回合必拦。"""
    import json as _json
    from types import SimpleNamespace
    from hakoniwa import auth, gdrive_ops
    from test_exit_gate import _load_exit_gate

    eg = _load_exit_gate()
    with eg.wake_guard_context({"source": "inbound", "trusted_input": False}):
        for blocked_op in ("share", "shortcut", "transfer", "cancel"):
            v = eg.check_tool_call("hakoniwa_nijika_drive", {"op": blocked_op})
            assert v and v["action"] == "block" and "防注入" in v["message"], (blocked_op, v)

    class _ShareShortcutFakeDrive:
        def __init__(self) -> None:
            self.active_auth_email = ""
            self.active_scope = gdrive.SCOPE_FULL
            self.refresh_to_email: dict[str, str] = {}
            self.token_to_email: dict[str, str] = {}
            self.files: dict[str, dict[str, dict]] = {
                "user@example.com": {
                    "1KMX2D8jz6-XbZpJfYUw8hrf4Dl0ptW8U": {
                        "id": "1KMX2D8jz6-XbZpJfYUw8hrf4Dl0ptW8U",
                        "name": "ComfyUI-H3",
                        "mimeType": gdrive.FOLDER,
                        "trashed": False,
                        "webViewLink": "https://drive.google.com/drive/folders/1KMX2D8jz6-XbZpJfYUw8hrf4Dl0ptW8U",
                    },
                    "trashed-folder-id": {
                        "id": "trashed-folder-id",
                        "name": "已删目录",
                        "mimeType": gdrive.FOLDER,
                        "trashed": True,
                    },
                },
                "user@example.com": {},
            }
            self.perms: dict[str, list[dict]] = {}
            self.shortcuts: dict[str, list[dict]] = {"user@example.com": []}
            self.perm_posts = 0
            self.perm_patches = 0
            self.shortcut_posts = 0

        def handler(self, req: httpx.Request) -> httpx.Response:
            path = req.url.path
            if path == "/token":
                form = parse_qs(req.content.decode())
                if form["grant_type"] == ["authorization_code"]:
                    em = self.active_auth_email
                    rt, at = f"rt-{em}", f"at-{em}"
                    self.refresh_to_email[rt] = em
                    self.token_to_email[at] = em
                    return httpx.Response(200, json={"access_token": at, "refresh_token": rt, "scope": self.active_scope, "expires_in": 3600})
                rt = form["refresh_token"][0]
                em = self.refresh_to_email[rt]
                at = f"at-{em}"
                self.token_to_email[at] = em
                return httpx.Response(200, json={"access_token": at, "expires_in": 3600})
            tok = req.headers.get("authorization", "").split(" ", 1)[-1]
            em = self.token_to_email.get(tok, "")
            if not em:
                return httpx.Response(401, json={"error": {"message": "unauthorized"}})
            if path == "/drive/v3/about":
                return httpx.Response(200, json={"user": {"emailAddress": em}})
            if path == "/drive/v3/files" and req.method == "GET":
                return httpx.Response(200, json={"files": list(self.shortcuts.get(em, []))})
            if path == "/drive/v3/files" and req.method == "POST":
                body = _json.loads(req.content.decode("utf-8"))
                assert body["mimeType"] == gdrive.SHORTCUT
                self.shortcut_posts += 1
                entry = {
                    "id": f"sc-{self.shortcut_posts}",
                    "name": body["name"],
                    "mimeType": gdrive.SHORTCUT,
                    "parents": body["parents"],
                    "shortcutDetails": body["shortcutDetails"],
                }
                self.shortcuts.setdefault(em, []).append(entry)
                return httpx.Response(200, json=entry)
            m_perm_item = re.match(r"^/drive/v3/files/([^/]+)/permissions/([^/]+)$", path)
            if m_perm_item and req.method == "PATCH":
                fid, pid = m_perm_item.group(1), m_perm_item.group(2)
                body = _json.loads(req.content.decode("utf-8"))
                self.perm_patches += 1
                for p in self.perms.get(fid, []):
                    if p["id"] == pid:
                        p["role"] = body["role"]
                        return httpx.Response(200, json=p)
                return httpx.Response(404, json={"error": {"message": "perm not found"}})
            m_perms = re.match(r"^/drive/v3/files/([^/]+)/permissions$", path)
            if m_perms:
                fid = m_perms.group(1)
                if req.method == "GET":
                    return httpx.Response(200, json={"permissions": list(self.perms.get(fid, []))})
                if req.method == "POST":
                    body = _json.loads(req.content.decode("utf-8"))
                    assert body["type"] == "user"
                    self.perm_posts += 1
                    perm = {"id": f"perm-{self.perm_posts}", "type": "user", "role": body["role"], "emailAddress": body["emailAddress"]}
                    self.perms.setdefault(fid, []).append(perm)
                    # 模拟共享生效：接收方可见该文件夹元数据
                    src_meta = self.files.get(em, {}).get(fid)
                    if src_meta:
                        self.files.setdefault(body["emailAddress"].lower(), {})[fid] = dict(src_meta)
                    return httpx.Response(200, json=perm)
            m_file = re.match(r"^/drive/v3/files/([^/]+)$", path)
            if m_file and req.method == "GET":
                fid = m_file.group(1)
                meta = self.files.get(em, {}).get(fid)
                if meta is None:
                    return httpx.Response(404, json={"error": {"message": "File not found"}})
                return httpx.Response(200, json=meta)
            return httpx.Response(404, json={"error": {"message": f"unhandled {req.method} {path}"}})

    sealer = Sealer(settings.seal_key.get_secret_value())
    fake = _ShareShortcutFakeDrive()
    transport = httpx.MockTransport(fake.handler)
    st = SimpleNamespace(pool=pool, sealer=sealer, settings=settings, google_transport=transport)
    who = auth.Principal(kind="key", name="nijika", scopes=frozenset({"read", "sealed", "mail", "nijika"}))

    async with pool.acquire() as conn, httpx.AsyncClient(transport=transport) as http:
        await _client(conn, sealer)
        # 1) 旧授权（仅 drive.readonly + drive.file）连上 snzw：share 必须提示升权并给 auth_url
        fake.active_auth_email = "user@example.com"
        fake.active_scope = f"{gdrive.SCOPE_READ} {gdrive.SCOPE_FILE}"
        u0 = await gdrive.start(conn, sealer, settings, "owner", mode="account", login_hint="user@example.com")
        await gdrive.finish(conn, sealer, settings, http, "c0", parse_qs(urlparse(u0).query)["state"][0], "owner")

        r_old = await gdrive_ops.nijika_drive_op(
            st, who, op="share", email="user@example.com",
            file_id="https://drive.google.com/drive/folders/1KMX2D8jz6-XbZpJfYUw8hrf4Dl0ptW8U",
            target_email="user@example.com",
        )
        assert r_old["ok"] is False and r_old["needs_reauth"] is True and "snzw.hiro" in r_old["auth_url"]

        # 2) 升权为完整 SCOPE_FULL 重连 snzw，并连上 hajimi.cat
        fake.active_scope = gdrive.SCOPE_FULL
        for em in ("user@example.com", "user@example.com"):
            fake.active_auth_email = em
            u = await gdrive.start(conn, sealer, settings, "owner", mode="account", login_hint=em)
            await gdrive.finish(conn, sealer, settings, http, "c", parse_qs(urlparse(u).query)["state"][0], "owner")

    # 3) 未共享前 hajimi 创建快捷方式必须清晰报错
    sc_before = await gdrive_ops.nijika_drive_op(
        st, who, op="shortcut", email="user@example.com",
        target_id="https://drive.google.com/drive/folders/1KMX2D8jz6-XbZpJfYUw8hrf4Dl0ptW8U",
    )
    assert sc_before["ok"] is False and "先确认源账号已共享" in sc_before["error"]

    # 4) 拒绝非法 role（owner）、拒绝 root、拒绝回收站目录
    r_owner = await gdrive_ops.nijika_drive_op(
        st, who, op="share", email="user@example.com",
        file_id="1KMX2D8jz6-XbZpJfYUw8hrf4Dl0ptW8U", target_email="user@example.com", role="owner",
    )
    assert r_owner["ok"] is False and "role" in r_owner["error"]
    r_trash = await gdrive_ops.nijika_drive_op(
        st, who, op="share", email="user@example.com",
        file_id="trashed-folder-id", target_email="user@example.com",
    )
    assert r_trash["ok"] is False and "回收站" in r_trash["error"]

    # 5) 正常共享（支持完整 URL）→ 二次同角色幂等 → 升角 writer 走 PATCH
    r1 = await gdrive_ops.nijika_drive_op(
        st, who, op="share", email="user@example.com",
        file_id="https://drive.google.com/drive/folders/1KMX2D8jz6-XbZpJfYUw8hrf4Dl0ptW8U?usp=sharing",
        target_email="user@example.com", role="reader",
    )
    assert r1["ok"] is True and r1["already_shared"] is False and r1["file_name"] == "ComfyUI-H3" and fake.perm_posts == 1

    r2 = await gdrive_ops.nijika_drive_op(
        st, who, op="share", email="user@example.com",
        file_id="1KMX2D8jz6-XbZpJfYUw8hrf4Dl0ptW8U", target_email="user@example.com", role="reader",
    )
    assert r2["ok"] is True and r2["already_shared"] is True and fake.perm_posts == 1

    r3 = await gdrive_ops.nijika_drive_op(
        st, who, op="share", email="user@example.com",
        file_id="1KMX2D8jz6-XbZpJfYUw8hrf4Dl0ptW8U", target_email="user@example.com", role="writer",
    )
    assert r3["ok"] is True and r3["role"] == "writer" and fake.perm_patches == 1

    # 6) hajimi 添加快捷方式到我的云端硬盘（自动沿用原名）→ 二次幂等不重复创建
    sc1 = await gdrive_ops.nijika_drive_op(
        st, who, op="shortcut", email="user@example.com",
        target_id="https://drive.google.com/drive/folders/1KMX2D8jz6-XbZpJfYUw8hrf4Dl0ptW8U",
    )
    assert sc1["ok"] is True and sc1["already_exists"] is False and sc1["name"] == "ComfyUI-H3" and sc1["parent_id"] == "root"
    assert fake.shortcut_posts == 1

    sc2 = await gdrive_ops.nijika_drive_op(
        st, who, op="shortcut", email="user@example.com",
        target_id="1KMX2D8jz6-XbZpJfYUw8hrf4Dl0ptW8U",
    )
    assert sc2["ok"] is True and sc2["already_exists"] is True and sc2["shortcut_id"] == sc1["shortcut_id"]
    assert fake.shortcut_posts == 1
