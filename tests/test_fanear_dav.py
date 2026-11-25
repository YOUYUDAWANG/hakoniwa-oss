"""饭耳的 WebDAV 保存位置：密码是饭耳那把密钥、文件加密存库、目录按路径推出来、录音不收。"""

from __future__ import annotations

import pathlib
import sys

_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path or sys.path[0] != str(_ROOT):
    sys.path.insert(0, str(_ROOT))

import base64

import pytest
from starlette.testclient import TestClient

from hakoniwa import fanear_dav, server

from test_server import wired  # noqa: F401  年轮和中枢换成假的


def _auth(password: str, user: str = "fanear") -> dict[str, str]:
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


def test_paths_and_basic_auth():
    assert fanear_dav.clean("/dav/fanear/%E8%AE%B0%E5%BD%95/2026/11/") == "记录/2026/11" and fanear_dav.clean("/dav/fanear") == ""
    assert fanear_dav.clean("/dav/fanear/a/../b") is None
    assert fanear_dav.href("记录/a b.md", False) == "/dav/fanear/%E8%AE%B0%E5%BD%95/a%20b.md" and fanear_dav.href("", True) == "/dav/fanear/"
    assert fanear_dav.check_basic("k", _auth("k")["Authorization"]) and fanear_dav.check_basic("k:x", _auth("k:x", user="")["Authorization"])
    assert not fanear_dav.check_basic("k", _auth("no")["Authorization"]) and not fanear_dav.check_basic("k", "Basic !!!") and not fanear_dav.check_basic("", _auth("")["Authorization"])
    assert fanear_dav.destination("https://alife.example.org/dav/fanear/%E8%AE%B0%E5%BD%95/x.md") == "记录/x.md"


@pytest.mark.asyncio(loop_scope="session")
async def test_webdav_round_trip(pool, clean, settings, wired):  # noqa: F811
    s = settings.model_copy(update={"fanear_webhook_secret": type(settings.seal_key)("s3cret")})
    ok, d = _auth("s3cret"), "/dav/fanear"
    with TestClient(server.build_app(s)) as tc:
        assert tc.request("OPTIONS", d).headers["dav"] == "1"                       # 不带密码也能问支持什么
        assert tc.request("PROPFIND", d).status_code == 401 and tc.request("PROPFIND", d, headers=_auth("wrong")).status_code == 401
        root = tc.request("PROPFIND", d + "/", headers={**ok, "Depth": "1"})
        assert root.status_code == 207 and "<D:collection/>" in root.text and root.text.count("<D:response>") == 1   # 空的根目录
        assert tc.request("PROPFIND", d + "/%E8%AE%B0%E5%BD%95/", headers=ok).status_code == 404
        assert tc.request("MKCOL", d + "/%E8%AE%B0%E5%BD%95/", headers=ok).status_code == 201
        assert tc.request("MKCOL", d + "/%E8%AE%B0%E5%BD%95/", headers=ok).status_code == 405                      # 已经有了
        body = "# 2026-11-11\n示例联系人：下周把合同发你".encode()
        tmp, final = d + "/%E8%AE%B0%E5%BD%95/2026/11/11/.day.md.tmp", d + "/%E8%AE%B0%E5%BD%95/2026/11/11/day.md"
        assert tc.put(tmp, content=body, headers=ok).status_code == 201             # 上层目录没建过也能直接放
        assert tc.put(tmp, content=body, headers=ok).status_code == 204
        assert tc.request("MOVE", tmp, headers={**ok, "Destination": "https://testserver" + final}).status_code == 201   # 先传临时名再改名
        assert tc.get(tmp, headers=ok).status_code == 404
        got = tc.get(final, headers=ok)
        assert got.content == body and got.headers["etag"]
        assert tc.head(final, headers=ok).headers["content-length"] == str(len(body))
        assert tc.put(d + "/%E8%AE%B0%E5%BD%95/2026/11/11/track.json", content=b'{"points": []}', headers=ok).status_code == 201
        day = tc.request("PROPFIND", d + "/%E8%AE%B0%E5%BD%95/2026/11/11/", headers={**ok, "Depth": "1"}).text
        assert day.count("<D:response>") == 3 and "day.md" in day and "track.json" in day and f"<D:getcontentlength>{len(body)}</D:getcontentlength>" in day
        top = tc.request("PROPFIND", d + "/", headers={**ok, "Depth": "1"}).text
        assert top.count("<D:response>") == 2 and "%E8%AE%B0%E5%BD%95/" in top      # 根下面只列一层
        assert tc.request("PROPFIND", final, headers={**ok, "Depth": "0"}).text.count("<D:response>") == 1
        assert tc.request("MOVE", final, headers={**ok, "Destination": d + "/%E8%AE%B0%E5%BD%95/2026/11/11/track.json", "Overwrite": "F"}).status_code == 412
        assert tc.put(d + "/%E5%BD%95%E9%9F%B3/a.m4a", content=b"x", headers=ok).status_code == 507               # 录音不收
        assert tc.put(d + "/big.bin", content=b"x" * (fanear_dav.MAX_FILE + 1), headers=ok).status_code == 507
        # 2026-11-11 上线当天的漏洞：饭耳用临时名传录音（7MB 多，比上限小、没有录音后缀）再改名，61 段全存进来了
        m4a = b"\x00\x00\x00\x1cftypM4A " + b"\x00" * 64
        assert tc.put(d + "/%E5%BD%95%E9%9F%B3/.upload-1.tmp", content=m4a, headers=ok).status_code == 507           # 看文件开头认出是录音
        assert tc.put(d + "/%E5%BD%95%E9%9F%B3/.upload-2.tmp", content=b"\xff\xf1" + b"\x00" * 64, headers=ok).status_code == 507   # AAC
        assert tc.put(d + "/%E5%BD%95%E9%9F%B3/.upload-3.tmp", content=b"opaque bytes", headers=ok).status_code == 201
        assert tc.request("MOVE", d + "/%E5%BD%95%E9%9F%B3/.upload-3.tmp", headers={**ok, "Destination": d + "/%E5%BD%95%E9%9F%B3/18%E7%82%B9.m4a"}).status_code == 507
        assert tc.get(d + "/%E5%BD%95%E9%9F%B3/.upload-3.tmp", headers=ok).status_code == 404                        # 改名成录音：临时文件也不留
        assert tc.get(d + "/%E5%BD%95%E9%9F%B3/18%E7%82%B9.m4a", headers=ok).status_code == 404
        assert tc.put(d + "/a/%2e%2e/b.md", content=b"x", headers=ok).status_code in (400, 201)   # 客户端可能先把 .. 化简掉；没化简的由 clean 挡住
        assert tc.delete(d + "/%E8%AE%B0%E5%BD%95/2026/11/11/track.json", headers=ok).status_code == 204
        assert tc.delete(d + "/%E8%AE%B0%E5%BD%95/2026/11/11/track.json", headers=ok).status_code == 404
    async with pool.acquire() as c:
        row = await c.fetchrow("SELECT content, bytes, read_at FROM fanear_files WHERE path = '记录/2026/11/11/day.md'")
    assert row["bytes"] == len(body) and row["read_at"] is None and "合同" not in row["content"] and base64.b64encode(body).decode() not in row["content"]   # 库里是密文
