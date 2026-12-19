import Foundation
import XCTest

private final class MockAuthURLProtocol: URLProtocol {
    static let lock = NSLock()
    static var handler: ((URLRequest) throws -> (HTTPURLResponse, Data))?

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        let currentHandler = Self.lock.withLock { Self.handler }
        guard let currentHandler else {
            client?.urlProtocol(self, didFailWithError: URLError(.badServerResponse))
            return
        }
        do {
            let (resp, data) = try currentHandler(request)
            client?.urlProtocol(self, didReceive: resp, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: data)
            client?.urlProtocolDidFinishLoading(self)
        } catch {
            client?.urlProtocol(self, didFailWithError: error)
        }
    }

    override func stopLoading() {}
}

private final class MockPasskeyAuthorizer: GalleryPasskeyAuthorizer, @unchecked Sendable {
    var receivedRP: String?
    var receivedChallenge: Data?
    var result: Result<[String: Any], Error>

    init(result: Result<[String: Any], Error>) {
        self.result = result
    }

    func assert(relyingParty: String, challenge: Data, anchor: NSWindow?) async throws -> [String: Any] {
        receivedRP = relyingParty
        receivedChallenge = challenge
        return try result.get()
    }
}

private final class MockOIDCAuthorizer: GalleryOIDCAuthorizer, @unchecked Sendable {
    var receivedLoginURL: URL?
    var receivedCallbackScheme: String?
    var result: Result<URL, Error>

    init(result: Result<URL, Error>) {
        self.result = result
    }

    func authorize(loginURL: URL, callbackScheme: String, anchor: NSWindow?) async throws -> URL {
        receivedLoginURL = loginURL
        receivedCallbackScheme = callbackScheme
        return try result.get()
    }
}

final class GalleryMacTests: XCTestCase {
    private func makeMockSession() -> URLSession {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.protocolClasses = [MockAuthURLProtocol.self]
        cfg.httpShouldSetCookies = false
        cfg.httpCookieAcceptPolicy = .never
        return URLSession(configuration: cfg)
    }

    private func jsonResponse(url: URL, status: Int = 200, headers: [String: String] = [:], body: [String: Any]) -> (HTTPURLResponse, Data) {
        var all = headers
        all["Content-Type"] = "application/json"
        let resp = HTTPURLResponse(url: url, statusCode: status, httpVersion: "HTTP/1.1", headerFields: all)!
        let data = try! JSONSerialization.data(withJSONObject: body)
        return (resp, data)
    }

    private func bodyData(of request: URLRequest) -> Data {
        if let body = request.httpBody { return body }
        guard let stream = request.httpBodyStream else { return Data() }
        stream.open()
        defer { stream.close() }
        var out = Data()
        var buf = [UInt8](repeating: 0, count: 4096)
        while stream.hasBytesAvailable {
            let n = stream.read(&buf, maxLength: buf.count)
            if n > 0 { out.append(buf, count: n) } else { break }
        }
        return out
    }

    override func tearDown() {
        MockAuthURLProtocol.lock.withLock { MockAuthURLProtocol.handler = nil }
        super.tearDown()
    }

    // MARK: - 认证：Passkey、OIDC、Keychain 与同源隔离

    func testPasskeySignInPersistsToKeychainDecoratesSameOriginAndSignsOut() async throws {
        let challengeBytes = Data([0x01, 0x02, 0xAB, 0xCD, 0xEF, 0x10, 0x20, 0x30])
        let challengeB64 = GalleryBase64URL.encode(challengeBytes)
        let assertion = GalleryWebAuthnJSON.assertion(
            credentialID: Data("cred-01".utf8),
            clientDataJSON: Data("{\"type\":\"webauthn.get\"}".utf8),
            authenticatorData: Data([0xAA, 0xBB]),
            signature: Data([0xCC, 0xDD]),
            userHandle: Data("hakoniwa-owner".utf8)
        )
        let passkeyMock = MockPasskeyAuthorizer(result: .success(assertion))
        let oidcMock = MockOIDCAuthorizer(result: .failure(GalleryError(message: "unused", status: 0)))
        let store = InMemoryGalleryCredentialStore()
        var logoutCalled = false

        MockAuthURLProtocol.lock.withLock {
            MockAuthURLProtocol.handler = { [self] req in
                let url = req.url!
                switch (req.httpMethod, url.path) {
                case ("POST", "/api/auth/login/options"):
                    XCTAssertEqual(req.value(forHTTPHeaderField: "Origin"), "https://hakoniwa.example.com")
                    return jsonResponse(url: url, body: [
                        "challenge_id": "ch_123",
                        "options": ["challenge": challengeB64, "rpId": "hakoniwa.example.com"],
                    ])
                case ("POST", "/api/auth/login/verify"):
                    XCTAssertEqual(req.value(forHTTPHeaderField: "Origin"), "https://hakoniwa.example.com")
                    let obj = (try? JSONSerialization.jsonObject(with: bodyData(of: req))) as? [String: Any]
                    XCTAssertEqual(obj?["challenge_id"] as? String, "ch_123")
                    XCTAssertNotNil(obj?["credential"] as? [String: Any])
                    return jsonResponse(
                        url: url,
                        headers: ["Set-Cookie": "hk_session=pk_tok_001; Max-Age=2592000; Path=/; HttpOnly; Secure; SameSite=Lax"],
                        body: ["ok": true]
                    )
                case ("GET", "/api/auth/state"):
                    let authed = req.value(forHTTPHeaderField: "Cookie") == "hk_session=pk_tok_001"
                    return jsonResponse(url: url, body: [
                        "logged_in": authed,
                        "device": authed ? "MacBook Pro" : NSNull(),
                        "has_passkeys": true,
                        "oidc_enabled": true,
                    ])
                case ("POST", "/api/auth/logout"):
                    logoutCalled = true
                    XCTAssertEqual(req.value(forHTTPHeaderField: "Cookie"), "hk_session=pk_tok_001")
                    XCTAssertEqual(req.value(forHTTPHeaderField: "Origin"), "https://hakoniwa.example.com")
                    return jsonResponse(url: url, body: ["ok": true])
                default:
                    XCTFail("Unexpected request: \(req.httpMethod ?? "") \(url.path)")
                    return jsonResponse(url: url, status: 404, body: ["error": "not_found"])
                }
            }
        }

        let manager = GalleryAuthManager(
            baseURL: galleryBase,
            store: store,
            passkeyAuthorizer: passkeyMock,
            oidcAuthorizer: oidcMock,
            urlSession: makeMockSession()
        )
        XCTAssertEqual(manager.status, .unauthenticated)
        XCTAssertEqual(manager.relyingParty, "hakoniwa.example.com")

        try await manager.signInWithPasskey()

        XCTAssertEqual(passkeyMock.receivedRP, "hakoniwa.example.com")
        XCTAssertEqual(passkeyMock.receivedChallenge, challengeBytes)
        XCTAssertEqual(manager.status, .authenticated(method: .passkey))
        XCTAssertEqual(manager.sessionToken, "pk_tok_001")
        XCTAssertEqual(manager.sessionCookieName, "hk_session")
        XCTAssertEqual(manager.accountDisplayName, "MacBook Pro")
        XCTAssertEqual(store.loadSession(), GalleryStoredSession(token: "pk_tok_001", method: .passkey, deviceName: "MacBook Pro"))

        // 严格同源隔离核对
        var firstParty = URLRequest(url: URL(string: "https://hakoniwa.example.com/api/gallery/prefs")!)
        manager.decorateRequest(&firstParty)
        XCTAssertEqual(firstParty.value(forHTTPHeaderField: "Cookie"), "hk_session=pk_tok_001")
        XCTAssertEqual(firstParty.value(forHTTPHeaderField: "User-Agent"), "HakoniwaGallery/1.0 (Macintosh; macOS)")

        var downgradedHTTP = URLRequest(url: URL(string: "http://hakoniwa.example.com/api/gallery/prefs")!)
        manager.decorateRequest(&downgradedHTTP)
        XCTAssertNil(downgradedHTTP.value(forHTTPHeaderField: "Cookie"))

        var wrongPort = URLRequest(url: URL(string: "https://hakoniwa.example.com:8443/api/gallery/prefs")!)
        manager.decorateRequest(&wrongPort)
        XCTAssertNil(wrongPort.value(forHTTPHeaderField: "Cookie"))

        var thirdParty = URLRequest(url: URL(string: "https://lh3.googleusercontent.com/sample=w600")!)
        manager.decorateRequest(&thirdParty)
        XCTAssertNil(thirdParty.value(forHTTPHeaderField: "Cookie"))

        await manager.signOut()
        XCTAssertTrue(logoutCalled)
        XCTAssertEqual(manager.status, .unauthenticated)
        XCTAssertNil(manager.sessionToken)
        XCTAssertNil(store.loadSession())
    }

    func testOIDCSignInUsesOIDCSessionCookieAndBlocksWhenDisabled() async throws {
        let store = InMemoryGalleryCredentialStore()
        let oidcMock = MockOIDCAuthorizer(result: .success(URL(string: "hkgallery://auth/oidc?code=handoff_code_123")!))
        let passkeyMock = MockPasskeyAuthorizer(result: .failure(GalleryError(message: "unused", status: 0)))
        var exchangedCode: String?
        var exchangedScheme: String?

        MockAuthURLProtocol.lock.withLock {
            MockAuthURLProtocol.handler = { [self] req in
                let url = req.url!
                if url.path == "/api/auth/state" {
                    let authed = req.value(forHTTPHeaderField: "Cookie") == "hk_oidc_session=oidc_tok_xyz"
                    return jsonResponse(url: url, body: [
                        "logged_in": authed,
                        "device": authed ? "oidc:minato" : NSNull(),
                        "has_passkeys": true,
                        "oidc_enabled": true,
                    ])
                }
                if url.path == "/api/auth/oidc/native-exchange" {
                    XCTAssertEqual(req.httpMethod, "POST")
                    let obj = (try? JSONSerialization.jsonObject(with: bodyData(of: req))) as? [String: Any]
                    exchangedCode = obj?["code"] as? String
                    exchangedScheme = obj?["scheme"] as? String
                    return jsonResponse(
                        url: url,
                        headers: ["Set-Cookie": "hk_oidc_session=oidc_tok_xyz; Path=/; HttpOnly; Secure; SameSite=Lax"],
                        body: ["ok": true, "cookie_name": "hk_oidc_session", "device": "oidc:minato"]
                    )
                }
                return jsonResponse(url: url, status: 404, body: [:])
            }
        }

        let manager = GalleryAuthManager(
            baseURL: galleryBase,
            store: store,
            passkeyAuthorizer: passkeyMock,
            oidcAuthorizer: oidcMock,
            urlSession: makeMockSession()
        )
        try await manager.signInWithOIDC()

        XCTAssertEqual(oidcMock.receivedLoginURL?.absoluteString, "https://hakoniwa.example.com/api/auth/oidc/login?native_scheme=hkgallery")
        XCTAssertEqual(oidcMock.receivedCallbackScheme, "hkgallery")
        XCTAssertEqual(exchangedCode, "handoff_code_123")
        XCTAssertEqual(exchangedScheme, "hkgallery")
        XCTAssertEqual(manager.status, .authenticated(method: .oidc))
        XCTAssertEqual(manager.sessionCookieName, "hk_oidc_session")
        XCTAssertEqual(manager.accountDisplayName, "oidc:minato")
        XCTAssertEqual(store.loadSession(), GalleryStoredSession(token: "oidc_tok_xyz", method: .oidc, deviceName: "oidc:minato"))

        var req = URLRequest(url: URL(string: "https://hakoniwa.example.com/api/gallery/media?kind=wall&limit=500&direct=1")!)
        manager.decorateRequest(&req)
        XCTAssertEqual(req.value(forHTTPHeaderField: "Cookie"), "hk_oidc_session=oidc_tok_xyz")

        // 回调带 oidc_error 或非法协议必须拒绝
        XCTAssertThrowsError(try GalleryOIDCCallbackParser.parseCallbackURL(URL(string: "hkgallery://auth/oidc?oidc_error=denied")!))
        XCTAssertThrowsError(try GalleryOIDCCallbackParser.parseCallbackURL(URL(string: "other://auth/oidc?code=abc")!))

        // 服务端关闭 OIDC 时应拒绝且不写入 Keychain
        let storeDisabled = InMemoryGalleryCredentialStore()
        MockAuthURLProtocol.lock.withLock {
            MockAuthURLProtocol.handler = { [self] req in
                jsonResponse(url: req.url!, body: ["logged_in": false, "has_passkeys": true, "oidc_enabled": false])
            }
        }
        let disabledMgr = GalleryAuthManager(
            baseURL: galleryBase,
            store: storeDisabled,
            passkeyAuthorizer: passkeyMock,
            oidcAuthorizer: oidcMock,
            urlSession: makeMockSession()
        )
        do {
            try await disabledMgr.signInWithOIDC()
            XCTFail("Should reject when OIDC is disabled")
        } catch let err as GalleryError {
            XCTAssertEqual(err.status, 404)
        }
        XCTAssertNil(storeDisabled.loadSession())
    }

    func testRestoreSessionHandlesValidExpiredAndOfflineStates() async {
        let passkeyMock = MockPasskeyAuthorizer(result: .failure(GalleryError(message: "unused", status: 0)))
        let oidcMock = MockOIDCAuthorizer(result: .failure(GalleryError(message: "unused", status: 0)))

        // 1. 服务端确认有效：刷新 device 名
        let validStore = InMemoryGalleryCredentialStore(initial: GalleryStoredSession(token: "tok_ok", method: .passkey, deviceName: nil))
        MockAuthURLProtocol.lock.withLock {
            MockAuthURLProtocol.handler = { [self] req in
                XCTAssertEqual(req.value(forHTTPHeaderField: "Cookie"), "hk_session=tok_ok")
                return jsonResponse(url: req.url!, body: ["logged_in": true, "device": "MacBook", "has_passkeys": true, "oidc_enabled": true])
            }
        }
        let validMgr = GalleryAuthManager(baseURL: galleryBase, store: validStore, passkeyAuthorizer: passkeyMock, oidcAuthorizer: oidcMock, urlSession: makeMockSession())
        let s1 = await validMgr.restoreSession()
        XCTAssertEqual(s1, .authenticated(method: .passkey))
        XCTAssertEqual(validMgr.accountDisplayName, "MacBook")
        XCTAssertEqual(validStore.loadSession()?.deviceName, "MacBook")

        // 2. 服务端明确失效：清理 Keychain 并置为 unauthenticated
        let expiredStore = InMemoryGalleryCredentialStore(initial: GalleryStoredSession(token: "tok_old", method: .oidc, deviceName: "minato"))
        MockAuthURLProtocol.lock.withLock {
            MockAuthURLProtocol.handler = { [self] req in
                XCTAssertEqual(req.value(forHTTPHeaderField: "Cookie"), "hk_oidc_session=tok_old")
                return jsonResponse(url: req.url!, body: ["logged_in": false, "device": NSNull(), "has_passkeys": true, "oidc_enabled": true])
            }
        }
        let expiredMgr = GalleryAuthManager(baseURL: galleryBase, store: expiredStore, passkeyAuthorizer: passkeyMock, oidcAuthorizer: oidcMock, urlSession: makeMockSession())
        let s2 = await expiredMgr.restoreSession()
        XCTAssertEqual(s2, .unauthenticated)
        XCTAssertNil(expiredStore.loadSession())

        // 3. 离线断网：保守保留本地 Keychain 凭据，不误清登录态
        let offlineStore = InMemoryGalleryCredentialStore(initial: GalleryStoredSession(token: "tok_offline", method: .passkey, deviceName: "MacBook"))
        MockAuthURLProtocol.lock.withLock {
            MockAuthURLProtocol.handler = { _ in throw URLError(.notConnectedToInternet) }
        }
        let offlineMgr = GalleryAuthManager(baseURL: galleryBase, store: offlineStore, passkeyAuthorizer: passkeyMock, oidcAuthorizer: oidcMock, urlSession: makeMockSession())
        let s3 = await offlineMgr.restoreSession()
        XCTAssertEqual(s3, .authenticated(method: .passkey))
        XCTAssertEqual(offlineStore.loadSession()?.token, "tok_offline")
    }

    func testBase64URLAndWebAuthnJSONEncoding() {
        let raw = Data([0xFB, 0xFF, 0xFE, 0x00, 0x01])
        let encoded = GalleryBase64URL.encode(raw)
        XCTAssertFalse(encoded.contains("+"))
        XCTAssertFalse(encoded.contains("/"))
        XCTAssertFalse(encoded.contains("="))
        XCTAssertEqual(GalleryBase64URL.decode(encoded), raw)

        let payload = GalleryWebAuthnJSON.assertion(
            credentialID: Data("id1".utf8),
            clientDataJSON: Data("cdj".utf8),
            authenticatorData: Data("auth".utf8),
            signature: Data("sig".utf8),
            userHandle: Data("uh".utf8)
        )
        XCTAssertEqual(payload["type"] as? String, "public-key")
        XCTAssertEqual(payload["id"] as? String, payload["rawId"] as? String)
        let resp = payload["response"] as? [String: Any]
        XCTAssertEqual(resp?["userHandle"] as? String, GalleryBase64URL.encode(Data("uh".utf8)))
    }

    // MARK: - 壁纸单一真源：7 主题结构不变量、直连换链 + 回退 + 永久缓存键

    func testSingleSourceWallCatalogLoadsWallpapersAnd7Themes() throws {
        let testBundle = Bundle(for: GalleryMacTests.self)
        let loader = GalleryWallCatalogLoader(bundle: testBundle)
        let loaded = try XCTUnwrap(loader.loadBundled(), "应能直接从仓库单一真源 os-skin.js + wallpaper-data.js 解析壁纸目录")

        XCTAssertEqual(loaded.source, .bundled)
        XCTAssertEqual(loaded.themes.count, 7)
        XCTAssertEqual(loaded.themes.map(\.id), ["nijika", "kessoku", "mutsumi", "time", "scenery", "film", "portrait"])
        XCTAssertGreaterThanOrEqual(loaded.walls.count, 100)

        var countsByTheme: [String: Int] = [:]
        var uniqueIDs = Set<String>()
        for raw in loaded.walls {
            let item = try XCTUnwrap(GalleryItem(wall: raw, galleryURLs: [:], directURLs: [:]))
            XCTAssertTrue(uniqueIDs.insert(item.localKey).inserted, "壁纸 id 不应重复：\(item.localKey)")
            XCTAssertEqual(item.stableKey, "wall:\(item.localKey)")
            XCTAssertEqual(item.cacheID("t"), "wall:\(item.localKey):t")
            XCTAssertEqual(item.cacheID("r"), "wall:\(item.localKey):r")
            XCTAssertEqual(item.cacheID("f"), "wall:\(item.localKey):f")
            countsByTheme[item.themeID, default: 0] += 1
        }
        XCTAssertEqual(countsByTheme.values.reduce(0, +), loaded.walls.count)
        for theme in loaded.themes {
            XCTAssertGreaterThan(countsByTheme[theme.id] ?? 0, 0, "主题 \(theme.id) 应至少包含 1 张壁纸")
        }
    }

    func testWallCatalogRemoteFirstWithBundledFallbackAndDirectURLFallbackStrategy() async throws {
        let testBundle = Bundle(for: GalleryMacTests.self)

        // 远端失败时自动回退到打包真源（7 主题）
        MockAuthURLProtocol.lock.withLock {
            MockAuthURLProtocol.handler = { req in
                let resp = HTTPURLResponse(url: req.url!, statusCode: 503, httpVersion: "HTTP/1.1", headerFields: nil)!
                return (resp, Data())
            }
        }
        let loader = GalleryWallCatalogLoader(urlSession: makeMockSession(), bundle: testBundle)
        let loaded = await loader.load(forceRefresh: true)
        let result = try XCTUnwrap(loaded)
        XCTAssertEqual(result.source, .bundled)
        XCTAssertGreaterThanOrEqual(result.walls.count, 100)
        XCTAssertEqual(result.themes.count, 7)

        // 直连谷歌图床 + 失败回退 OCI 中转 + 永久缓存键 hk-img://wall:*
        let firstRaw = try XCTUnwrap(result.walls.first)
        let firstID = try XCTUnwrap(firstRaw["id"] as? String)
        let directBase = "https://lh3.googleusercontent.com/lr/example-token"
        let ociMedia = "/api/gallery/media/42/image"

        let directItem = try XCTUnwrap(GalleryItem(
            wall: firstRaw,
            galleryURLs: [firstID: ociMedia],
            directURLs: [firstID: directBase]
        ))
        XCTAssertEqual(directItem.thumb, directBase + "=w600")
        XCTAssertEqual(directItem.thumbFallback, ociMedia + "?w=600")
        XCTAssertEqual(directItem.regular, directBase + "=w2400")
        XCTAssertEqual(directItem.regularFallback, ociMedia + "?w=2400")
        XCTAssertEqual(directItem.full, directBase + "=d")
        XCTAssertEqual(directItem.fullFallback, ociMedia)
        XCTAssertEqual(directItem.stableKey, "wall:\(firstID)")

        // 未迁移静态壁纸：缩略图走 /api/gallery/static-thumb，失败回退静态原图
        let staticOnlyItem = try XCTUnwrap(GalleryItem(wall: firstRaw, galleryURLs: [:], directURLs: [:]))
        XCTAssertTrue(staticOnlyItem.thumb.hasPrefix("/api/gallery/static-thumb?src="))
        XCTAssertEqual(staticOnlyItem.thumbFallback, staticOnlyItem.localSrc)
    }

    func testWallCatalogRemoteSuccessAndMemoryCacheHit() async throws {
        let testBundle = Bundle(for: GalleryMacTests.self)
        let skinURL = try XCTUnwrap(testBundle.url(forResource: "os-skin", withExtension: "js"))
        let dataURL = try XCTUnwrap(testBundle.url(forResource: "wallpaper-data", withExtension: "js"))
        let skinData = try Data(contentsOf: skinURL)
        let wallData = try Data(contentsOf: dataURL)

        let counterLock = NSLock()
        var requestCount = 0
        MockAuthURLProtocol.lock.withLock {
            MockAuthURLProtocol.handler = { req in
                counterLock.withLock { requestCount += 1 }
                let url = req.url!
                if url.path == "/static/views/os-skin.js" {
                    let resp = HTTPURLResponse(url: url, statusCode: 200, httpVersion: "HTTP/1.1", headerFields: ["Content-Type": "text/javascript"])!
                    return (resp, skinData)
                }
                if url.path == "/static/space/wallpaper-data.js" {
                    let resp = HTTPURLResponse(url: url, statusCode: 200, httpVersion: "HTTP/1.1", headerFields: ["Content-Type": "text/javascript"])!
                    return (resp, wallData)
                }
                let resp = HTTPURLResponse(url: url, statusCode: 404, httpVersion: "HTTP/1.1", headerFields: nil)!
                return (resp, Data())
            }
        }

        let loader = GalleryWallCatalogLoader(urlSession: makeMockSession(), bundle: testBundle)
        let firstLoaded = await loader.load(forceRefresh: true)
        let first = try XCTUnwrap(firstLoaded)
        XCTAssertEqual(first.source, .remote)
        XCTAssertGreaterThanOrEqual(first.walls.count, 100)
        XCTAssertEqual(first.themes.count, 7)
        XCTAssertEqual(counterLock.withLock { requestCount }, 2)

        // 第二次命中内存缓存，不再发网络请求
        let secondLoaded = await loader.load()
        let second = try XCTUnwrap(secondLoaded)
        XCTAssertEqual(second.source, .remote)
        XCTAssertEqual(second.walls.count, first.walls.count)
        XCTAssertEqual(counterLock.withLock { requestCount }, 2)
    }

    // MARK: - 既有共享核心行为回归

    func testGalleryAPIQueryStringAndURLResolution() {
        let qs = GalleryAPI.qs([("scope", "song_art"), ("before_id", "128"), ("q", "虹夏 & 乐队"), ("featured", "1")])
        XCTAssertTrue(qs.contains("scope=song_art"))
        XCTAssertTrue(qs.contains("before_id=128"))
        XCTAssertTrue(qs.contains("featured=1"))
        XCTAssertTrue(qs.contains("q=%E8%99%B9%E5%A4%8F"))
        XCTAssertEqual(
            GalleryAPI.shared.url("/api/gallery/prefs")?.absoluteString,
            "https://hakoniwa.example.com/api/gallery/prefs"
        )
    }

    func testGalleryPrefsSpreadsAndHiding() {
        let prefs = GalleryPrefs([
            "hide_ai": true,
            "show_sensitive": false,
            "reader_mode": "double",
            "reader_first_alone": true,
        ])
        let aiItem = GalleryItem(remote: [
            "id": "1",
            "src": "/img/1.jpg",
            "ai": true,
            "pages": 4,
            "page_reg": ["/1.jpg", "/2.jpg", "/3.jpg", "/4.jpg"],
        ])!
        XCTAssertTrue(prefs.hides(aiItem, inR18: false))
        XCTAssertTrue(prefs.readsAsDouble(aiItem))
        XCTAssertEqual(prefs.spreads(aiItem), [[0], [1, 2], [3]])
    }

    func testMineOrganizerDeterministicShuffleAndMerge() {
        let w1 = GalleryItem(wall: ["id": "a", "src": "/static/nijika/a.jpg", "name": "虹夏", "theme_id": "nijika"], galleryURLs: [:])!
        let w2 = GalleryItem(wall: ["id": "b", "src": "/static/nijika/b.jpg", "name": "风景", "theme_id": "scenery"], galleryURLs: [:])!
        let s1 = GalleryMineOrganizer.seededShuffle([w1, w2], seed: 42)
        let s2 = GalleryMineOrganizer.seededShuffle([w1, w2], seed: 42)
        XCTAssertEqual(s1.map(\.id), s2.map(\.id))
        XCTAssertTrue(GalleryMineOrganizer.match(w1, query: "虹夏"))
        XCTAssertFalse(GalleryMineOrganizer.match(w1, query: "不存在"))
    }

    func testGalleryErrorLocalizedDescriptionAndQueryEncoding() {
        let err: Error = GalleryError(message: "还没登录箱庭", status: 401)
        XCTAssertEqual(err.localizedDescription, "还没登录箱庭")
        let encoded = GalleryAPI.encodeQueryComponent("Spice & Wolf + 1=2")
        XCTAssertFalse(encoded.contains("&"))
        XCTAssertFalse(encoded.contains("+"))
        XCTAssertFalse(encoded.contains("="))
    }

    func testMangaDefaultSettingsRespectsWebtoonVsStandardHorizontal() {
        let webtoon = MangaBookSummary(id: 1, title: "示例条漫作品", lang: "zh")
        let standard = MangaBookSummary(id: 2, title: "ぼっち・ざ・ろっく！", lang: "ja")
        XCTAssertEqual(MangaReaderSettings.defaultSettings(for: webtoon).layout, .verticalStrip)
        XCTAssertEqual(MangaReaderSettings.defaultSettings(for: standard).layout, .horizontalStrip)
        XCTAssertTrue(MangaReaderSettings.defaultSettings(for: standard).rtl)
    }

    func testLocalFileURLItemReadsPixelDimensions() throws {
        let tmp = FileManager.default.temporaryDirectory.appendingPathComponent("gallery-local-\(UUID().uuidString).png")
        defer { try? FileManager.default.removeItem(at: tmp) }
        let png = MangaTests.makeValidPNG(width: 24, height: 16)
        try png.write(to: tmp)

        let item = try XCTUnwrap(GalleryItem(localFileURL: tmp))
        XCTAssertFalse(item.isRemote)
        XCTAssertEqual(item.w, 24)
        XCTAssertEqual(item.h, 16)
        XCTAssertEqual(item.full, tmp.absoluteString)
        XCTAssertEqual(item.mineKind, "local")
    }

    func testProxyFallbackURLOnlyWrapsPinterestCDN() {
        let pin = GalleryAPI.shared.proxyFallbackURL(for: "https://i.pinimg.com/originals/ab/cd/ef.jpg")
        XCTAssertNotNil(pin)
        XCTAssertEqual(pin?.path, "/api/gallery/px")
        XCTAssertTrue(pin?.query?.contains("pinimg.com") == true)

        XCTAssertNil(GalleryAPI.shared.proxyFallbackURL(for: "/api/gallery/px?u=https://i.pximg.net/foo.jpg"))
        XCTAssertNil(GalleryAPI.shared.proxyFallbackURL(for: "file:///tmp/a.png"))
        XCTAssertNil(GalleryAPI.shared.proxyFallbackURL(for: "https://example.com/a.jpg"))
    }

    func testPinterestRemoteItemWiresProxyFallbackAndCandidateOrder() throws {
        let pinThumb = "https://i.pinimg.com/474x/ab/cd/ef.jpg"
        let pinOrig = "https://i.pinimg.com/originals/ab/cd/ef.jpg"
        let item = try XCTUnwrap(GalleryItem(remote: [
            "id": "998877",
            "source": "pinterest",
            "src": pinThumb,
            "regular": "",
            "full": pinOrig,
            "name": "海边夕阳",
        ]))
        XCTAssertTrue(item.thumbFallback.contains("/api/gallery/px?u="))
        XCTAssertTrue(item.fullFallback.contains("/api/gallery/px?u="))

        let candidates = GalleryImages.candidatePaths(primary: pinOrig, fallback: item.fullFallback)
        XCTAssertEqual(candidates.count, 2)
        XCTAssertEqual(candidates[0], pinOrig)
        XCTAssertTrue(candidates[1].contains("/api/gallery/px?u="))
    }

    func testLandscapeWallpaperRespectsNaturalAspectWithoutViolentCrop() throws {
        let landscape = try XCTUnwrap(GalleryItem(
            wall: ["id": "w_land_01", "src": "/static/nijika/a.webp", "name": "横屏风景", "portrait": false],
            galleryURLs: [:]
        ))
        XCTAssertNil(landscape.tileAspectOverride)
        XCTAssertEqual(landscape.aspect, 1024.0 / 1536.0, accuracy: 0.001)

        let portrait = try XCTUnwrap(GalleryItem(
            wall: ["id": "w_port_01", "src": "/static/nijika/b.webp", "name": "竖屏写真", "portrait": true],
            galleryURLs: [:]
        ))
        XCTAssertNil(portrait.tileAspectOverride)
        XCTAssertEqual(portrait.aspect, 1536.0 / 1024.0, accuracy: 0.001)
    }

    func testWallpaperStorageSniffTranscodeAndPrune() throws {
        let png = MangaTests.makeValidPNG(width: 16, height: 12)
        XCTAssertEqual(GalleryWallpaperStorage.sniffFormat(png), "png")
        let preparedPNG = try GalleryWallpaperStorage.prepareWallpaperData(png)
        XCTAssertEqual(preparedPNG.ext, "png")
        XCTAssertEqual(preparedPNG.data, png)

        // GIF 输入经转码输出为 macOS 桌面稳妥兼容的 PNG
        let gifBytes = Data([
            0x47, 0x49, 0x46, 0x38, 0x39, 0x61, 0x01, 0x00, 0x01, 0x00,
            0x80, 0x00, 0x00, 0xFF, 0xFF, 0xFF, 0x00, 0x00, 0x00, 0x2C,
            0x00, 0x00, 0x00, 0x00, 0x01, 0x00, 0x01, 0x00, 0x00, 0x02,
            0x02, 0x44, 0x01, 0x00, 0x3B,
        ])
        XCTAssertEqual(GalleryWallpaperStorage.sniffFormat(gifBytes), "gif")
        let transcoded = try GalleryWallpaperStorage.prepareWallpaperData(gifBytes)
        XCTAssertEqual(transcoded.ext, "png")
        XCTAssertEqual(GalleryWallpaperStorage.sniffFormat(transcoded.data), "png")

        // 清理旧壁纸目录：只留最近 3 张 + 受保护当前屏壁纸
        let tmpDir = FileManager.default.temporaryDirectory.appendingPathComponent("wall-prune-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tmpDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tmpDir) }

        var urls: [URL] = []
        let baseDate = Date(timeIntervalSince1970: 1_700_000_000)
        for i in 0..<7 {
            let u = tmpDir.appendingPathComponent("wallpaper-\(i).png")
            try png.write(to: u)
            try FileManager.default.setAttributes([.modificationDate: baseDate.addingTimeInterval(Double(i) * 60)], ofItemAtPath: u.path)
            urls.append(u)
        }
        GalleryWallpaperStorage.pruneOldWallpapers(in: tmpDir, keeping: 3, protectedURLs: [urls[0]])
        let remaining = Set((try FileManager.default.contentsOfDirectory(at: tmpDir, includingPropertiesForKeys: nil)).map(\.lastPathComponent))
        XCTAssertTrue(remaining.contains("wallpaper-0.png"), "当前屏幕正在使用的受保护壁纸不应被删")
        XCTAssertTrue(remaining.contains("wallpaper-6.png"))
        XCTAssertTrue(remaining.contains("wallpaper-5.png"))
        XCTAssertEqual(remaining.count, 3)
    }

    func testAnimatedMediaDetectionAndJargonFreeAuthLabels() throws {
        let gifRemote = try XCTUnwrap(GalleryItem(remote: [
            "id": "555",
            "source": "pinterest",
            "src": "https://i.pinimg.com/originals/11/22/33.gif",
            "full": "https://i.pinimg.com/originals/11/22/33.gif",
            "name": "动图测试",
        ]))
        XCTAssertTrue(gifRemote.isGIF)
        XCTAssertTrue(gifRemote.isAnimatedMedia)

        XCTAssertNotEqual(GalleryAuthStatus.authenticated(method: .oidc).shortLabel, "OIDC")
    }

    func testRedesignDefaultsDoubleClickZoomAndSubtleLightScrim() {
        let defaultPrefs = GalleryPrefs()
        XCTAssertFalse(defaultPrefs.dblFav, "默认双击应为顺滑放大而非劫持收藏")
        let emptyServerPrefs = GalleryPrefs([:])
        XCTAssertFalse(emptyServerPrefs.dblFav)
        let explicitFavPrefs = GalleryPrefs(["dbl_fav": true])
        XCTAssertTrue(explicitFavPrefs.dblFav)

        let prevLight = GalleryTheme.isLight
        defer { GalleryTheme.isLight = prevLight }
        GalleryTheme.isLight = true
        XCTAssertLessThanOrEqual(GalleryTheme.scrimTop.alphaComponent, 0.4, "浅色顶栏渐变应足够清淡，不产生白雾感")
        XCTAssertGreaterThan(GalleryTheme.glassBorder.alphaComponent, 0.08, "浅色毛玻璃胶囊应保留清晰轮廓")
    }
}
