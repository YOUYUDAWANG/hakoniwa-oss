import Foundation
import XCTest
@testable import GalleryIOS

final class GalleryIOSTests: XCTestCase {
    func testBase64URLRoundTripAndPaddinglessEncoding() {
        let raw = Data([0xFB, 0xFF, 0xFE, 0x00, 0x01, 0x42])
        let encoded = GalleryIOSBase64URL.encode(raw)
        XCTAssertFalse(encoded.contains("+"))
        XCTAssertFalse(encoded.contains("/"))
        XCTAssertFalse(encoded.contains("="))
        XCTAssertEqual(GalleryIOSBase64URL.decode(encoded), raw)
    }

    func testOIDCCallbackParserValidatesSchemeAndError() throws {
        let code = try GalleryIOSOIDCParser.parseCallbackURL(URL(string: "hkgallery://auth/oidc?code=abc_123")!)
        XCTAssertEqual(code, "abc_123")

        XCTAssertThrowsError(try GalleryIOSOIDCParser.parseCallbackURL(URL(string: "hkgallery://auth/oidc?oidc_error=denied")!))
        XCTAssertThrowsError(try GalleryIOSOIDCParser.parseCallbackURL(URL(string: "other://auth/oidc?code=abc")!))
    }

    @MainActor
    func testSameOriginCookieIsolationAndPinterestProxyFallback() {
        let store = InMemoryGalleryIOSCredentialStore(initial: GalleryIOSStoredSession(token: "tok_ios_1", method: .passkey, deviceName: "iPhone"))
        let client = GalleryIOSClient(credentialStore: store)

        var sameOrigin = URLRequest(url: URL(string: "https://hakoniwa.example.com/api/gallery/prefs")!)
        client.decorateRequest(&sameOrigin)
        XCTAssertEqual(sameOrigin.value(forHTTPHeaderField: "Cookie"), "hk_session=tok_ios_1")

        var downgraded = URLRequest(url: URL(string: "http://hakoniwa.example.com/api/gallery/prefs")!)
        client.decorateRequest(&downgraded)
        XCTAssertNil(downgraded.value(forHTTPHeaderField: "Cookie"))

        var thirdParty = URLRequest(url: URL(string: "https://lh3.googleusercontent.com/sample=w600")!)
        client.decorateRequest(&thirdParty)
        XCTAssertNil(thirdParty.value(forHTTPHeaderField: "Cookie"))

        let pinURL = URL(string: "https://i.pinimg.com/originals/ab/cd/ef.jpg")!
        let fallback = client.proxyFallbackURL(for: pinURL)
        XCTAssertEqual(fallback?.path, "/api/gallery/px")
        XCTAssertTrue(fallback?.query?.contains("u=") == true)
        XCTAssertNil(client.proxyFallbackURL(for: URL(string: "https://example.com/a.jpg")!))
    }

    func testWallCatalogSingleSourceEvaluatesInJSC() throws {
        let bundle = Bundle(for: GalleryIOSClient.self)
        let loaded = try XCTUnwrap(GalleryIOSWallCatalog.loadBundled(bundle: bundle))
        XCTAssertEqual(loaded.themes.count, 7)
        XCTAssertGreaterThanOrEqual(loaded.walls.count, 100)
        let first = try XCTUnwrap(loaded.walls.first)
        let item = try XCTUnwrap(GalleryIOSItem(wall: first, galleryURLs: [:], directURLs: [:]))
        XCTAssertFalse(item.isRemote)
        XCTAssertEqual(item.mineKind, "wall")
    }

    func testRemoteItemAndMangaBookDecoding() throws {
        let item = try XCTUnwrap(GalleryIOSItem(remote: [
            "id": "12345",
            "source": "pixiv",
            "title": "虹夏",
            "author": "画师A",
            "w": 1600,
            "h": 1200,
            "thumb": "/api/gallery/px?u=t",
            "regular": "/api/gallery/px?u=r",
            "full": "/api/gallery/px?u=f",
            "faved": true,
            "tag_items": [["name": "ぼっち", "translated": "孤独摇滚"]],
        ]))
        XCTAssertTrue(item.isRemote)
        XCTAssertTrue(item.isFaved)
        XCTAssertEqual(item.tags.first?.displayText, "ぼっち · 孤独摇滚")

        let json = """
        {"id": 9, "title": "孤独摇滚", "lang": "copy", "pinned": true, "progress": {"chapter": {"id": 2, "title": "第2话"}, "page": 4, "count": 20}}
        """
        let book = try JSONDecoder().decode(GalleryIOSMangaBook.self, from: Data(json.utf8))
        XCTAssertEqual(book.id, 9)
        XCTAssertEqual(book.progress?.displayText, "第2话 · 5/20 页")
    }

    func testRemoteItemReadsBackendNameFieldAndEmptyRegularFallback() throws {
        // 后端 gallery_sources.py 返回 "name" 而非 "title"，且部分拼趣条目 regular 为空串
        let item = try XCTUnwrap(GalleryIOSItem(remote: [
            "id": "778899",
            "source": "pinterest",
            "name": "黄昏下北泽",
            "author": "pinnerA",
            "src": "https://i.pinimg.com/474x/aa/bb/cc.jpg",
            "regular": "",
            "full": "https://i.pinimg.com/originals/aa/bb/cc.jpg",
            "w": 1200,
            "h": 800,
        ]))
        XCTAssertEqual(item.title, "黄昏下北泽")
        XCTAssertEqual(item.regular, "https://i.pinimg.com/474x/aa/bb/cc.jpg")
        XCTAssertEqual(item.full, "https://i.pinimg.com/originals/aa/bb/cc.jpg")
        XCTAssertEqual(item.aspectRatio, 1.5, accuracy: 0.001)
    }

    func testAtelierItemRecognizesSongArtAuthorAndUsesThumbURL() throws {
        let songArt = try XCTUnwrap(GalleryIOSItem(atelier: [
            "id": 42,
            "url": "/api/atelier/images/42/image",
            "thumb_url": "/api/atelier/images/42/image?thumb=1",
            "title": "星座になれたら",
            "author": "song_art",
            "width": 1536,
            "height": 1024,
            "starred": true,
        ]))
        XCTAssertEqual(songArt.themeLabel, "曲绘")
        XCTAssertEqual(songArt.thumb, "/api/atelier/images/42/image?thumb=1")
        XCTAssertEqual(songArt.thumbFallback, "/api/atelier/images/42/image")
        XCTAssertEqual(songArt.full, "/api/atelier/images/42/image")
        XCTAssertTrue(songArt.isFaved)
        XCTAssertEqual(songArt.cacheID("t"), "atelier:42:t")

        let directWork = try XCTUnwrap(GalleryIOSItem(atelier: [
            "id": 43,
            "url": "/api/atelier/images/43/image",
            "thumb_url": "/api/atelier/images/43/image?thumb=1",
            "direct_base_url": "https://lh3.googleusercontent.com/token123",
            "title": "午后画室",
            "author": "nijika",
        ]))
        XCTAssertEqual(directWork.themeLabel, "画作")
        XCTAssertEqual(directWork.author, "虹夏")
        XCTAssertEqual(directWork.thumb, "https://lh3.googleusercontent.com/token123=w600")
        XCTAssertEqual(directWork.thumbFallback, "/api/atelier/images/43/image?thumb=1")
    }

    func testWallItemAvoidsFakeDimensionsAndPreservesNaturalAspect() throws {
        let land = try XCTUnwrap(GalleryIOSItem(
            wall: ["id": "w1", "src": "/static/nijika/1.webp", "name": "日落", "portrait": false],
            galleryURLs: [:],
            directURLs: [:]
        ))
        XCTAssertFalse(land.hasKnownDimensions)
        XCTAssertEqual(land.aspectRatio, 1.5, accuracy: 0.001)
        XCTAssertEqual(land.cacheID("t"), "wall:w1:t")

        let port = try XCTUnwrap(GalleryIOSItem(
            wall: ["id": "w2", "src": "/static/nijika/2.webp", "name": "竖图", "portrait": true],
            galleryURLs: [:],
            directURLs: [:]
        ))
        XCTAssertFalse(port.hasKnownDimensions)
        XCTAssertEqual(port.aspectRatio, 2.0 / 3.0, accuracy: 0.001)
    }

    @MainActor
    func testExtractCookieUsesStandardHTTPCookieParserWithCommaExpires() {
        let url = URL(string: "https://hakoniwa.example.com/api/auth/login/verify")!
        let resp = HTTPURLResponse(
            url: url,
            statusCode: 200,
            httpVersion: "HTTP/1.1",
            headerFields: [
                "Set-Cookie": "hk_session=tok_comma_safe; Expires=Wed, 21 Oct 2026 07:28:00 GMT; Path=/; HttpOnly; Secure; SameSite=Lax"
            ]
        )
        XCTAssertEqual(GalleryIOSClient.extractCookie(named: "hk_session", from: resp, for: url), "tok_comma_safe")
    }

    func testStableDiskCachePersistsAcrossRotatingDirectURLs() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("ios-stable-cache-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let cache = GalleryIOSStableDiskCache(rootOverride: dir)
        let payload = Data("cached-wallpaper-bytes".utf8)
        cache.write(payload, cacheID: "wall:nijika_01:t")
        // 等待异步落盘队列排空
        let deadline = Date().addingTimeInterval(2.0)
        while cache.read(cacheID: "wall:nijika_01:t") == nil && Date() < deadline {
            Thread.sleep(forTimeInterval: 0.02)
        }
        XCTAssertEqual(cache.read(cacheID: "wall:nijika_01:t"), payload)
        XCTAssertGreaterThan(cache.totalBytes(), 0)
        cache.clear()
        XCTAssertNil(cache.read(cacheID: "wall:nijika_01:t"))
    }

    @MainActor
    func testPinterestSanitizationAndMangaProtocolPaths() {
        let store = GalleryIOSStore(client: GalleryIOSClient(credentialStore: InMemoryGalleryIOSCredentialStore()))
        XCTAssertTrue(store.shouldRefreshDirectURLs())
        XCTAssertEqual(GalleryIOSStore.mangaCatalogPath(lang: "copy", page: 1, query: "孤独摇滚"), "/api/books/manga/catalog/copy/1?q=%E5%AD%A4%E7%8B%AC%E6%91%87%E6%BB%9A")
        XCTAssertEqual(GalleryIOSStore.mangaPageCountPath(bookID: 12, chapterID: 34), "/api/books/manga/12/34")
        XCTAssertEqual(GalleryIOSStore.mangaShelfSavePath(bookID: 12), "/api/books/manga/shelf/12")
    }

    @MainActor
    func testRecentSearchesAuthorInfoAndPixivSubModes() throws {
        let store = GalleryIOSStore(client: GalleryIOSClient(credentialStore: InMemoryGalleryIOSCredentialStore()))
        store.recentSearches = []
        store.recordSearch(source: "pixiv", query: "ぼっち")
        store.recordSearch(source: "mine", query: "虹夏")
        store.recordSearch(source: "pixiv", query: "喜多")
        store.recordSearch(source: "pixiv", query: "ぼっち") // 去重并提前

        XCTAssertEqual(store.recentQueries(for: "pixiv"), ["ぼっち", "喜多"])
        XCTAssertEqual(store.recentQueries(for: "mine"), ["虹夏"])

        store.deleteRecentSearch(source: "pixiv", query: "喜多")
        XCTAssertEqual(store.recentQueries(for: "pixiv"), ["ぼっち"])

        let rankIDs = GalleryIOSStore.pixivRankModes.map(\.id)
        XCTAssertTrue(rankIDs.contains("day"))
        XCTAssertTrue(rankIDs.contains("week"))
        XCTAssertTrue(rankIDs.contains("month"))
        XCTAssertTrue(rankIDs.contains("week_original"))

        let author = try XCTUnwrap(GalleryIOSAuthorInfo(dict: [
            "id": "888",
            "name": "测试画师",
            "followed": true,
            "total_illusts": 42,
            "total_manga": 3,
        ]))
        XCTAssertEqual(author.name, "测试画师")
        XCTAssertTrue(author.followed)
        XCTAssertEqual(author.totalIllusts, 42)

        let info = GalleryIOSMangaBookInfo(dict: [
            "description": "摇滚少女日常",
            "authors": ["はまじあき"],
            "status": "连载中",
        ])
        XCTAssertEqual(info.description, "摇滚少女日常")
        XCTAssertEqual(info.subtitleText, "はまじあき · 连载中")
    }
}
