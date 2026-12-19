import httpx
from starlette.testclient import TestClient

from hakoniwa import books_manga, server


def test_manga_reader(settings, monkeypatch):
    app = server.build_app(settings.model_copy(update={"dev_owner": True}))
    base = "/api/books/manga/"
    source = books_manga.SOURCES["ja"]

    async def get(self, url, **kwargs):
        req = self.build_request("GET", url, **kwargs)
        assert req.url.host == "127.0.0.1" and "Authorization" not in req.headers
        if url == "source/6696312508930833206/search":
            assert req.url.params["searchTerm"] == "终将成为你"
            payload = {"mangaList": [{"id": 8, "title": "終將成為你", "sourceId": "6696312508930833206"}],
                       "hasNextPage": False}
        elif url == f"source/{source}/search":
            assert req.url.params["searchTerm"] == "作品 & 1"
            payload = {"mangaList": [{"id": 7, "title": "作品", "sourceId": source, "url": "private"}],
                       "hasNextPage": False}
        elif url == "manga/7":
            payload = {"author": "测试作者", "description": "简介", "status": "COMPLETED", "url": "private"}
        elif url == "manga/7/chapters":
            payload = [{"index": 2, "name": "🔒 2"}, {"index": 1, "name": "第一话"}]
        elif url == "manga/7/chapter/1":
            payload = {"pageCount": 20}
        elif url == "manga/7/chapter/1/page/0?updateProgress=false":
            return httpx.Response(200, request=req, content=b"avif", headers={"content-type": "image/avif"})
        elif url in {"manga/8/thumbnail", "manga/8/chapter/29/page/18?updateProgress=false"}:
            return httpx.Response(200, request=req, content=b"jpeg", headers={"content-type": "image/jpg"})
        elif url == "manga/7/thumbnail":
            return httpx.Response(200, request=req, text="<script></script>")
        else:
            return httpx.Response(500, request=req)
        return httpx.Response(200, request=req, json=payload)

    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        monkeypatch.setattr(httpx.AsyncClient, "get", get)
        assert tc.get(base + "catalog/copy/1", params={"q": "终将成为你"}).json() == {
            "items": [{"id": 8, "title": "終將成為你"}], "more": False}
        assert tc.get(base + "catalog/ja/1", params={"q": "作品 & 1"}).json() == {
            "items": [{"id": 7, "title": "作品"}], "more": False}
        assert tc.get(base + "7/info").json() == {"author": "测试作者", "description": "简介", "status": "COMPLETED"}
        assert tc.get(base + "7/chapters").json()["items"] == [
            {"id": 1, "title": "第一话", "locked": False}, {"id": 2, "title": "🔒 2", "locked": True}]
        assert tc.get(base + "7/1").json() == {"count": 20}
        assert tc.get(base + "7/1/0").content == b"avif"
        for path in ("8/cover", "8/29/18"):
            image = tc.get(base + path)
            assert image.status_code == 200 and image.headers["content-type"] == "image/jpeg"
        assert tc.get(base + "7/cover").status_code == 502
        assert tc.get(base + "7/2").status_code == 502
        assert tc.get(base + "catalog/other/1").status_code == 400
        assert tc.get(base + "extension/install").status_code == 404


def test_manga_sync_merges_actions_and_preserves_newer_page(settings, fresh_schema):
    app = server.build_app(settings.model_copy(update={"dev_owner": True}))
    url = "/api/books/manga/shelf"
    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        book = {"title": "书", "lang": "copy", "chapter": {"title": "第一话", "id": 4},
                "count": 10, "page": 6, "at": 1234}

        def change(action, **values):
            return tc.post(url + "/9578", json={**book, "action": action, **values})

        assert change("read").is_success
        assert change("mark", enabled=True).is_success
        assert change("pin", enabled=True).is_success
        assert change("read", page=2, at=1000).is_success
        assert change("read", page=10).status_code == 400
        item = next(x for x in tc.get(url).json()["items"] if x["id"] == 9578)
        assert item["addedAt"] > 0
        added = item["addedAt"]
        assert item["progress"]["page"] == 6 and item["pinned"] and "4-6" in item["marks"]
        assert change("read", page=1, at=1250, chapter={"title": "第二话", "id": 5}).is_success
        assert change("mark", enabled=False).is_success
        item = next(x for x in tc.get(url).json()["items"] if x["id"] == 9578)
        assert item["addedAt"] == added
        assert item["positions"] == {"4": [6, 10], "5": [1, 10]} and not item["marks"]
