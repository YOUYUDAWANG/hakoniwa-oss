import XCTest
@testable import Hibi

private final class DeskScopeProtocol: URLProtocol {
    @MainActor static var respond: ((DeskScopeProtocol) -> Void)?
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() { Task { @MainActor in Self.respond?(self) } }
    override func stopLoading() {}
    func finish(_ json: String, status: Int = 200) {
        let response = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(json.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
}

@MainActor
final class DeskScope25Tests: XCTestCase {
    private enum Boundary: CaseIterable { case logout, reconnect, rejectedToken, readOnly }

    private enum Operation: String {
        case mark = "/api/space/desk/mark"
        case unpin = "/api/space/desk/defer-desktop"
        case read = "/api/space/desk"
        case refresh = "full"
        case conflictRead

        var path: String { self == .refresh || self == .conflictRead ? Operation.read.rawValue : rawValue }
    }

    func testLateUnpinCannotChangeCurrentPinsOrTriggerNewClientRefresh() async throws {
        try await exercise(.reconnect, .unpin)
    }

    func testFullRefreshAfterReconnectCannotReplaceCurrentDesk() async throws {
        try await exercise(.reconnect, .refresh)
    }

    func testLateMarkCannotReplaceAnotherScope() async throws {
        for boundary in Boundary.allCases { try await exercise(boundary, .mark) }
    }

    func testConflictReadCannotReplaceAnotherScope() async throws {
        for boundary in Boundary.allCases { try await exercise(boundary, .conflictRead) }
    }

    func testLateDeskRefreshCannotReplaceAnotherScope() async throws {
        for boundary in Boundary.allCases { try await exercise(boundary, .read) }
    }

    func testExpiredFailureCannotOverwriteCurrentError() async throws {
        try await exercise(.reconnect, .mark, status: 403)
    }

    func testOnlyDeniedDeskReadRetiresPendingMarkWithoutLogout() async throws {
        for code in [401, 403, 503] { try await exercise(.readOnly, .mark, overlappingRead: code) }
    }

    private func exercise(_ boundary: Boundary, _ operation: Operation, status: Int = 200, overlappingRead: Int? = nil) async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let defaults = try XCTUnwrap(UserDefaults(suiteName: UUID().uuidString))
        let cache = LocalSnapshotCache(directory: dir)
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [DeskScopeProtocol.self]
        let session = URLSession(configuration: config)
        defer {
            DeskScopeProtocol.respond = nil
            session.invalidateAndCancel()
            try? FileManager.default.removeItem(at: dir)
        }
        let model = HakoniwaModel(deferStore: PhoneDeskDeferStore(defaults: defaults), snapshotCache: cache, appearanceMode: .light)
        let client = try LifeClient(server: "https://old.invalid", key: "", sessionToken: "test", session: session)
        model.client = client
        model.owner = true
        let old = operation == .unpin
            ? #"{"version":7,"desktop_pins":[{"id":"A"},{"id":"stale"}],"manifest":{}}"#
            : #"{"version":7,"reason_note":"old","actor":"nijika","manifest":{"curated_cards":[{"id":"A","title":"A"}]}}"#
        let late = operation == .unpin
            ? #"{"ok":true,"desktop_pins":[{"id":"stale"}]}"#
            : #"{"version":7,"reason_note":"late","actor":"nijika","manifest":{}}"#
        let fresh = Data(#"{"version":7,"reason_note":"new","actor":"nijika","manifest":{}}"#.utf8)
        model.spaceDesk = try LifeJSON.decode(SpaceDeskSnapshot.self, from: Data(old.utf8))
        cache.save(Data(old.utf8), for: "desk")
        let gate = expectation(description: "desk request started")
        var pending: DeskScopeProtocol?
        var reads = 0
        DeskScopeProtocol.respond = { request in
            if request.request.url?.host == "new.invalid" { XCTFail("旧回包不应触发新身份刷新") }
            if operation == .conflictRead, request.request.url?.path == Operation.mark.rawValue {
                request.finish(#"{"detail":"已换版"}"#, status: 409)
            } else if pending == nil, request.request.url?.path == operation.path {
                pending = request
                gate.fulfill()
            } else if let overlappingRead, request.request.url?.path == "/api/space/desk" {
                reads += 1
                request.finish("{}", status: overlappingRead)
            } else {
                request.finish("{}", status: 503)
            }
        }
        let task = Task {
            switch operation {
            case .mark, .conflictRead: return await model.markDeskCardDone("A")
            case .unpin: await model.unpinDesktopCard("A")
            case .read: await model.refreshDecideAndDesk()
            case .refresh: await model.refresh()
            }
            return false
        }
        await fulfillment(of: [gate], timeout: 3)
        let held = try XCTUnwrap(pending)
        if let overlappingRead {
            // 只有台面 GET 被明确拒绝，不模拟 /me 或登出；不能依赖 owner 恰好已改变。
            await model.refreshDecideAndDesk()
            XCTAssertEqual(reads, 1)
            held.finish(late)
            let accepted = await task.value
            let shouldApply = overlappingRead == 503  // 临时离线不是撤权
            XCTAssertEqual(accepted, shouldApply)
            XCTAssertEqual(model.spaceDesk?.reasonNote == "late", shouldApply)
            XCTAssertEqual(cache.load(SpaceDeskSnapshot.self, for: "desk")?.reasonNote == "late", shouldApply)
            XCTAssertEqual(model.deskWidgetSnapshot.reasonNote == "late", shouldApply)
            return
        }
        // 只模拟身份边界，不动真实钥匙串。connect 重建客户端但不一定推进 epoch；
        // /api/me 拒绝令牌后，若只读探测离线，owner 可能还没更新。
        switch boundary {
        case .logout:
            model.authEpoch += 1
            model.owner = false
        case .reconnect:
            model.client = try LifeClient(server: "https://new.invalid", key: "", sessionToken: "test", session: session)
        case .rejectedToken:
            client.sessionToken = nil
        case .readOnly:
            model.owner = false
        }
        cache.clearAll()
        model.spaceDesk = nil
        if boundary != .logout {
            model.spaceDesk = try LifeJSON.decode(SpaceDeskSnapshot.self, from: fresh)
            cache.save(fresh, for: "desk")
        }
        model.error = "current"
        var published: [String] = []
        model.onWatchSummaryReady = { [weak model] _, _, _, _, _, _ in
            published.append(model?.deskWidgetSnapshot.reasonNote ?? "")
        }
        held.finish(late, status: status)
        let accepted = await task.value
        let expected: String? = boundary == .logout ? nil : "new"
        let context = String(describing: boundary)
        XCTAssertFalse(accepted, context)
        XCTAssertTrue(model.desktopPinnedIDs.isEmpty, context)
        XCTAssertNil(model.actionNotice, context)
        XCTAssertEqual(model.spaceDesk?.reasonNote, expected, context)
        XCTAssertEqual(cache.load(SpaceDeskSnapshot.self, for: "desk")?.reasonNote, expected, context)
        XCTAssertEqual(model.deskWidgetSnapshot.reasonNote, expected, context)
        XCTAssertFalse(published.contains("late"), context)
        XCTAssertEqual(model.error, "current", context)
    }
}

// GET desk 允许 read；只拦已失效的旧身份，不应把现有只读入口一起关掉。
@MainActor
final class DeskIdentity25Tests: XCTestCase {
    func testLateReadOnlyIdentityCannotDowngradeReplacementClient() async throws {
        try await exercise(reconnect: true)
    }

    func testCurrentReadOnlyClientCanStillLoadDesk() async throws {
        try await exercise(reconnect: false)
    }

    private func exercise(reconnect: Bool) async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let defaults = try XCTUnwrap(UserDefaults(suiteName: UUID().uuidString))
        let cache = LocalSnapshotCache(directory: dir)
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [DeskScopeProtocol.self]
        let session = URLSession(configuration: config)
        defer {
            DeskScopeProtocol.respond = nil
            session.invalidateAndCancel()
            try? FileManager.default.removeItem(at: dir)
        }
        let model = HakoniwaModel(deferStore: PhoneDeskDeferStore(defaults: defaults), snapshotCache: cache, appearanceMode: .light)
        model.client = try LifeClient(server: "https://reader.invalid", key: "test", sessionToken: nil, session: session)
        let replacement = try LifeClient(server: "https://new.invalid", key: "", sessionToken: "test", session: session)
        let fresh = Data(#"{"version":7,"reason_note":"new","actor":"nijika","manifest":{}}"#.utf8)
        let desk = try LifeJSON.decode(SpaceDeskSnapshot.self, from: fresh)
        var readCount = 0
        DeskScopeProtocol.respond = { packet in
            switch packet.request.url?.path {
            case "/api/me":
                if reconnect {
                    model.client = replacement
                    model.owner = true
                    model.spaceDesk = desk
                    cache.save(fresh, for: "desk")
                }
                packet.finish(#"{"kind":"key","name":"test","scopes":["read"]}"#)
            case "/api/space/desk":
                readCount += 1
                packet.finish(#"{"version":7,"reason_note":"reader","actor":"nijika","manifest":{}}"#)
            default:
                packet.finish("{}", status: 503)
            }
        }
        await model.refresh()
        let expected = reconnect ? "new" : "reader"
        XCTAssertEqual(readCount, reconnect ? 0 : 1)
        XCTAssertEqual(model.owner, reconnect)
        XCTAssertEqual(model.spaceDesk?.reasonNote, expected)
        XCTAssertEqual(cache.load(SpaceDeskSnapshot.self, for: "desk")?.reasonNote, expected)
        XCTAssertEqual(model.deskWidgetSnapshot.reasonNote, expected)
    }
}
