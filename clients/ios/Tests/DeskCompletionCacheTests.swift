import XCTest
@testable import Hibi

private final class DeskCacheReply: URLProtocol {
    @MainActor static var replies: [(Int, String)] = []
    @MainActor static var isRefresh = false
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}
    override func startLoading() {
        Task { @MainActor in
            guard !Self.replies.isEmpty else {
                XCTFail("多余请求")
                client?.urlProtocol(self, didFailWithError: URLError(.notConnectedToInternet))
                return
            }
            let (status, json) = Self.replies.removeFirst()
            if Self.isRefresh {
                XCTAssertEqual(request.httpMethod, "GET")
                XCTAssertEqual(request.url?.path, "/api/space/desk")
                XCTAssertEqual(request.value(forHTTPHeaderField: "Cache-Control"), "no-cache")
            } else {
                XCTAssertEqual(request.url?.path, "/api/space/desk/mark")
                XCTAssertEqual(request.httpMethod, "POST")
            }
            Self.isRefresh = true
            if status == 409 {
                let stream = request.httpBody.map { InputStream(data: $0) } ?? request.httpBodyStream
                if let stream {
                    stream.open()
                    defer { stream.close() }
                    let body = try? JSONSerialization.jsonObject(with: stream, options: []) as? [String: Any]
                    XCTAssertEqual(body?["card_id"] as? String, "A")
                    XCTAssertEqual(body?["verdict"] as? String, "done")
                    XCTAssertEqual(body?["expected_version"] as? Int, 7)
                    XCTAssertTrue(body?["expected_updated_at"] is NSNull)
                } else {
                    XCTFail("缺少提交时的台面依据")
                }
            }
            let response = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: nil, headerFields: nil)!
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: Data(json.utf8))
            client?.urlProtocolDidFinishLoading(self)
        }
    }
}

@MainActor
final class DeskCompletionCacheTests: XCTestCase {
    private let before = #"{"ok":true,"version":7,"manifest":{"curated_cards":[{"id":"A","title":"甲"},{"id":"B","title":"乙"}]}}"#
    private let after = #"{"ok":true,"version":7,"manifest":{"curated_cards":[{"id":"B","title":"乙·保留"}]}}"#

    private func check(_ status: Int, _ body: String, success: Bool, diskBlocked: Bool = false,
                       refresh: (Int, String)? = nil) async throws {
        let suite = "DeskCache.\(UUID().uuidString)"
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(suite)
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [DeskCacheReply.self]
        let session = URLSession(configuration: config)
        defer {
            DeskCacheReply.replies = []
            session.invalidateAndCancel()
            defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: dir)
        }

        func coldStart() -> HakoniwaModel {
            let model = HakoniwaModel(deferStore: PhoneDeskDeferStore(defaults: defaults),
                                      snapshotCache: LocalSnapshotCache(directory: dir),
                                      appearanceMode: .light, appearanceDefaults: defaults)
            model.hydrateFromCache(hasSession: true)
            return model
        }
        LocalSnapshotCache(directory: dir).save(Data(before.utf8), for: "desk")
        let model = coldStart()
        XCTAssertEqual(model.visibleCuratedCards.map(\.id), ["A", "B"])
        model.client = try LifeClient(server: "https://desk.invalid", key: "", sessionToken: "test", session: session)
        if diskBlocked {
            // Only the fixture's directory is replaced: saving desk.bin must fail.
            try FileManager.default.removeItem(at: dir)
            try Data("blocked".utf8).write(to: dir)
        }
        DeskCacheReply.isRefresh = false
        DeskCacheReply.replies = [(status, body)]
        if let refresh { DeskCacheReply.replies.append(refresh) }
        let saved = await model.markDeskCardDone("A")
        XCTAssertTrue(DeskCacheReply.replies.isEmpty, "409 后应主动拉取一次台面，不等推送")
        XCTAssertEqual(saved, success)
        XCTAssertEqual(model.error == nil, success)
        let expectedJSON = refresh?.0 == 200 ? refresh!.1 : (success ? after : before)
        let expected = try LifeJSON.decode(SpaceDeskSnapshot.self, from: Data(expectedJSON.utf8))
        XCTAssertEqual(model.spaceDesk?.updatedAt, expected.updatedAt)
        if refresh?.0 == 503 { XCTAssertTrue(model.error?.contains("离线") == true) }
        XCTAssertEqual(model.visibleCuratedCards, expected.manifest.curatedCards)
        if diskBlocked {
            XCTAssertEqual(try Data(contentsOf: dir), Data("blocked".utf8))
            return
        }
        // A different model and cache instance, same persisted data, no network client.
        let offline = coldStart()
        XCTAssertEqual(offline.spaceDesk?.version, expected.version)
        XCTAssertEqual(offline.spaceDesk?.updatedAt, expected.updatedAt)
        XCTAssertEqual(offline.spaceDesk?.fromSnapshot, true)
        XCTAssertEqual(offline.visibleCuratedCards, expected.manifest.curatedCards)
    }

    func testSameVersionConfirmationSurvivesOfflineColdStart() async throws {
        try await check(200, after, success: true)
    }

    func testFailedSaveDoesNotReplaceValidDeskWithErrorBody() async throws {
        try await check(503, after, success: false)
    }

    func testRejectionAndOfflineConflictKeepValidDesk() async throws {
        try await check(403, #"{"ok":false,"detail":"合成拒绝"}"#, success: false)
        try await check(409, #"{"detail":"版本冲突"}"#, success: false, refresh: (503, #"{"detail":"离线"}"#))
    }

    func testConflictFetchesReplacementOnceWithoutPushOrReplayingMark() async throws {
        // 新台面仍有同 ID 的 A；看到它不表示用户确认过新版。
        let fresh = #"{"version":7,"updated_at":"2031-02-02T01:00:00Z","manifest":{"curated_cards":[{"id":"A","title":"新甲"}]}}"#
        try await check(409, #"{"detail":"版本冲突"}"#, success: false, refresh: (200, fresh))
    }

    func testBlockedCacheDoesNotUndoAcceptedMarkInMemory() async throws {
        try await check(200, after, success: true, diskBlocked: true)
    }

    func testNegativeAcknowledgmentWithSnapshotIsNotSuccess() async throws {
        try await check(200, #"{"ok":false,"version":7,"manifest":{}}"#, success: false)
    }

    func testMalformedConfirmationKeepsLastValidDesk() async throws {
        try await check(200, #"{"ok":true,"version":7}"#, success: false)
        try await check(200, #"{"ok":true,"version":7,"manifest":{"curated_cards":[{"id":"B"}]}}"#, success: false)
    }
}
