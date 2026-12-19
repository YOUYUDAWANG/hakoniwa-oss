import XCTest
import Observation
import UIKit
@testable import Hibi

private final class DeskOrderProtocol: URLProtocol {
    @MainActor static var respond: ((DeskOrderProtocol) -> Void)?
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() { Task { @MainActor in Self.respond?(self) } }
    override func stopLoading() {}
    func markBody() -> [String: Any]? {
        guard let stream = request.httpBody.map({ InputStream(data: $0) }) ?? request.httpBodyStream else {
            return nil
        }
        stream.open()
        defer { stream.close() }
        return try? JSONSerialization.jsonObject(with: stream, options: []) as? [String: Any]
    }

    func finish(_ json: String, status: Int = 200) {
        let response = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(json.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
}

@MainActor
final class DeskDoneOrderingTests: XCTestCase {
    func testEarlierWriteReturnsLast() async throws {
        try await checkOrdering(serverProcessedAFirst: true)
    }

    func testEarlierWriteCommitsLast() async throws {
        try await checkOrdering(serverProcessedAFirst: false)
    }

    func testReplacementBeforeFirstAck() async throws {
        try await checkOrdering(serverProcessedAFirst: true, replacement: 8)
        try await checkOrdering(serverProcessedAFirst: true, replacement: 7)
    }

    func testConflictKeepsReplacementWithoutResendingMark() async throws {
        try await checkOrdering(serverProcessedAFirst: false, replacement: 8)
        try await checkOrdering(serverProcessedAFirst: false, replacement: 7)
    }

    private func checkOrdering(serverProcessedAFirst: Bool, replacement: Int? = nil) async throws {
        let suite = "DeskOrder.\(UUID().uuidString)"
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(suite)
        let cache = LocalSnapshotCache(directory: dir)
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [DeskOrderProtocol.self]
        let session = URLSession(configuration: config)
        defer {
            DeskOrderProtocol.respond = nil
            session.invalidateAndCancel()
            defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: dir)
        }
        let model = HakoniwaModel(deferStore: PhoneDeskDeferStore(defaults: defaults), snapshotCache: cache,
                                  appearanceMode: .light, appearanceDefaults: defaults)
        model.owner = true
        model.client = try LifeClient(server: "https://desk.invalid", key: "", sessionToken: "test", session: session)
        func desk(_ ids: String, version: Int = 7, stamp: String = "2031-01-02T09:00:00Z") -> String {
            let cards = ids.map { #"{"id":"\#($0)","title":"合成\#($0)"}"# }.joined(separator: ",")
            return #"{"actor":"nijika","version":\#(version),"updated_at":"\#(stamp)","manifest":{"curated_cards":[\#(cards)]}}"#
        }
        func verify(_ ids: String, version: Int = 7, line: UInt = #line) {
            for snapshot in [model.spaceDesk, cache.load(SpaceDeskSnapshot.self, for: "desk")] {
                XCTAssertEqual(snapshot?.manifest.curatedCards.map(\.id), ids.map(String.init), line: line)
                XCTAssertEqual(snapshot?.version, version, line: line)
            }
        }
        cache.save(Data(desk("ABC").utf8), for: "desk")
        model.hydrateFromCache(hasSession: true)
        verify("ABC")

        let shown = try XCTUnwrap(model.spaceDesk)
        let firstMark = expectation(description: "A pending")
        let overlappingRead = expectation(description: "GET pending")
        var heldA: DeskOrderProtocol?
        var oldRead: DeskOrderProtocol?
        var current = desk("ABC")
        var marks = 0
        DeskOrderProtocol.respond = { request in
            switch request.request.url?.path {
            case "/api/space/desk/mark":
                let body = request.markBody()
                XCTAssertEqual(request.request.httpMethod, "POST")
                XCTAssertEqual(body?["card_id"] as? String, marks == 0 ? "A" : "B")
                XCTAssertEqual(body?["verdict"] as? String, "done")
                XCTAssertEqual(body?["expected_version"] as? Int, 7)
                XCTAssertEqual(body?["expected_updated_at"] as? String, "2031-01-02T09:00:00Z")
                marks += 1
                if marks == 1 {
                    heldA = request
                    firstMark.fulfill()
                } else {
                    current = desk(serverProcessedAFirst ? "C" : "AC")
                    request.finish(current)
                }
            case "/api/space/desk":
                if oldRead == nil {
                    oldRead = request
                    overlappingRead.fulfill()
                } else {
                    request.finish(current)
                }
            case "/api/space/decide", "/api/chat/side": request.finish("{}")
            default:
                XCTFail("Unexpected request")
                request.finish("{}")
            }
        }
        let markA = Task { await model.markDeskCardDone("A", shown: shown) }
        await fulfillment(of: [firstMark], timeout: 3)
        let read = Task { await model.refreshDecideAndDesk() }
        await fulfillment(of: [overlappingRead], timeout: 3)
        let first = try XCTUnwrap(heldA)
        let refresh = try XCTUnwrap(oldRead)
        if let replacement {
            // 第二台设备重新摆放了同一张 A；迟到的成功响应属于旧台面。
            current = desk("AD", version: replacement, stamp: "2031-01-03T09:00:00Z")
            refresh.finish(current)
            await read.value
            if serverProcessedAFirst {
                first.finish(desk("BC"))
            } else {
                first.finish(#"{"ok":false,"detail":"台面已更新"}"#, status: 409)
            }
            let accepted = await markA.value
            XCTAssertEqual(accepted, serverProcessedAFirst)
            verify("AD", version: replacement)
            XCTAssertEqual(model.spaceDesk?.updatedAt, "2031-01-03T09:00:00Z")
            XCTAssertEqual(cache.load(SpaceDeskSnapshot.self, for: "desk")?.updatedAt, "2031-01-03T09:00:00Z")
            // 用户点按时看到旧 A，切到主线程执行前台面已换；连请求都不能发出。
            let staleTap = await model.markDeskCardDone("A", shown: shown)
            XCTAssertFalse(staleTap)
            verify("AD", version: replacement)
            XCTAssertEqual(marks, 1)
            return
        }
        let acceptedB = await model.markDeskCardDone("B")
        XCTAssertTrue(acceptedB)
        current = desk("C")
        first.finish(serverProcessedAFirst ? desk("BC") : current)
        let acceptedA = await markA.value
        XCTAssertTrue(acceptedA)
        verify("C")
        refresh.finish(desk(serverProcessedAFirst ? "BC" : "ABC"))
        await read.value
        verify("C")
        XCTAssertEqual(marks, 2)
        // 台面新增内容不能被固定版本或永久按卡号屏蔽。
        current = desk("CD")
        await model.refreshDecideAndDesk()
        verify("CD")
        current = desk("AC", version: 8)
        await model.refreshDecideAndDesk()
        verify("AC", version: 8)
        // 回退会重新启用旧版本，下一次布置还可能复用 7 这个版本号。
        current = desk("E", version: 6, stamp: "2031-01-01T09:00:00Z")
        await model.refreshDecideAndDesk()
        verify("E", version: 6)
        current = desk("BA", version: 7, stamp: "2031-01-03T09:00:00Z")
        await model.refreshDecideAndDesk()
        verify("BA", version: 7)
    }
}

@MainActor
final class DeskPhoneReturnTests: XCTestCase {
    func testPromiseDoesNotDeferAnotherDossierAndCanReturnToPhone() async throws {
        try await checkReturn(offline: false)
    }

    func testTakingBackThenLosingNetworkKeepsConfirmedPinsOnColdStart() async throws {
        try await checkReturn(offline: true)
    }

    func testRejectedPinLeavesNoColdDeferral() async throws {
        try await checkReturn(offline: false, denied: true)
    }

    func testLateUnpinCannotOverwriteAReusedEdition() async throws {
        try await checkReturn(offline: false, replaced: true)
    }

    func testPrePinReadCannotRemoveAcknowledgedPin() async throws {
        try await checkReturn(offline: false, oldRead: true)
    }

    private func checkReturn(offline: Bool, denied: Bool = false, replaced: Bool = false, oldRead: Bool = false) async throws {
        let suite = "DeskReturn.\(UUID().uuidString)"
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(suite)
        let cache = LocalSnapshotCache(directory: dir)
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [DeskOrderProtocol.self]
        let session = URLSession(configuration: config)
        defer {
            DeskOrderProtocol.respond = nil
            session.invalidateAndCancel()
            defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: dir)
        }
        let desk = #"{"version":7,"updated_at":"2031-05-04T23:40:00+09:00","actor":"nijika","manifest":{"curated_cards":[{"id":"promise:51","title":"另一件事","kind":"dossier","action_payload":{"kind":"open_dossier","slug":"other"}}]}}"#
        let decisions = #"{"promises":[{"id":51,"what":"取件"},{"id":52,"what":"还书"}]}"#
        cache.save(Data(desk.utf8), for: "desk")
        cache.save(Data(decisions.utf8), for: "decide")
        func cold() -> HakoniwaModel {
            let life = HakoniwaModel(deferStore: PhoneDeskDeferStore(defaults: defaults),
                                       snapshotCache: LocalSnapshotCache(directory: dir),
                                       appearanceMode: .light, appearanceDefaults: defaults)
            life.hydrateFromCache(hasSession: true)
            return life
        }
        let life = cold()
        life.client = try LifeClient(server: "https://desk.invalid", key: "", sessionToken: "test", session: session)
        var writes: [Bool] = []
        let replacement = #"{"version":7,"updated_at":"2031-05-05T07:40:00+09:00","desktop_pins":[{"id":"promise:52","kind":"promise"}],"manifest":{}}"#
        let gate = replaced ? expectation(description: "拿回等待中") : nil
        let loading = oldRead ? expectation(description: "置顶前的读取") : nil
        var delayedRead: DeskOrderProtocol?
        var late: DeskOrderProtocol?
        DeskOrderProtocol.respond = { request in
            switch request.request.url?.path {
            case "/api/space/desk/defer-desktop":
                let body = request.markBody()
                XCTAssertEqual(body?["item_id"] as? String, "promise:51")
                let pin = body?["pinned"] as? Bool == true
                writes.append(pin)
                if denied { request.finish("{}", status: 403); return }
                if replaced && !pin { late = request; gate?.fulfill(); return }
                request.finish(pin
                    ? #"{"ok":true,"desktop_pins":[{"kind":"promise","id":"promise:51","title":"取件"}]}"#
                    : #"{"ok":true,"desktop_pins":[]}"#)
            case "/api/space/desk":
                if let loading, delayedRead == nil { delayedRead = request; loading.fulfill(); return }
                request.finish(replaced ? replacement : desk, status: offline ? 503 : 200)
            case "/api/space/decide": request.finish(decisions, status: offline ? 503 : 200)
            case "/api/chat/side": request.finish("{}")
            default: XCTFail("不得走 mark 或其他写入"); request.finish("{}", status: 500)
            }
        }
        var read: Task<Void, Never>?
        if let loading {
            read = Task { await life.refreshDecideAndDesk() }
            await fulfillment(of: [loading], timeout: 3)
        }
        let acknowledged = expectation(description: "留下约定")
        withObservationTracking {
            if denied { _ = life.error } else { _ = life.spaceDesk?.desktopPins }
        } onChange: { acknowledged.fulfill() }
        life.deferCardOnPhone("promise:51", kind: "promise", title: "取件")
        await fulfillment(of: [acknowledged], timeout: 3)
        if let read {
            try XCTUnwrap(delayedRead).finish(desk)
            await read.value
            for model in [life, cold()] {
                XCTAssertEqual(model.desktopPinnedIDs, ["promise:51"])
                XCTAssertEqual(model.actionablePromises.map(\.id), [52])
                XCTAssertEqual(model.deskWidgetSnapshot.pendingCount, 1)
            }
            return
        }
        if denied {
            XCTAssertEqual(writes, [true])
            for model in [life, cold()] {
                XCTAssertTrue(model.desktopPinnedIDs.isEmpty)
                XCTAssertEqual(model.actionablePromises.map(\.id), [51, 52])
                XCTAssertEqual(model.deskWidgetSnapshot.pendingCount, 2)
            }
            return
        }
        if let gate {
            let unpin = Task { await life.unpinDesktopCard("promise:51") }
            await fulfillment(of: [gate], timeout: 3)
            await life.refreshDecideAndDesk()
            life.actionNotice = "新台面"
            try XCTUnwrap(late).finish(#"{"ok":true,"desktop_pins":[]}"#)
            await unpin.value
            for model in [life, cold()] {
                XCTAssertEqual(model.desktopPinnedIDs, ["promise:52"])
                XCTAssertEqual(model.actionablePromises.map(\.id), [51])
            }
            XCTAssertEqual(life.actionNotice, "新台面")
            return
        }
        // 已安装过旧客户端的用户还会有这条本机暂缓。
        life.deferStore.deferOnPhone(version: 7, cardID: "promise:51")
        for model in [life, cold()] {
            XCTAssertEqual(model.desktopPinnedIDs, ["promise:51"])
            XCTAssertEqual(model.actionablePromises.map(\.id), [52])
            XCTAssertEqual(model.deskWidgetSnapshot.pendingCount, 1)
            XCTAssertEqual(model.visibleCuratedCards.first?.actionPayload?.slug, "other")
        }
        // 在拿回前已刷新过一次，若只改内存，断网冷启会恢复已撤销的置顶。
        let pinned = desk.dropLast() + #","desktop_pins":[{"kind":"promise","id":"promise:51","title":"取件"}]}"#
        cache.save(Data(pinned.utf8), for: "desk")
        await life.unpinDesktopCard("promise:51")
        XCTAssertEqual(writes, [true, false])
        for model in [life, cold()] {
            XCTAssertTrue(model.desktopPinnedIDs.isEmpty)
            XCTAssertEqual(model.actionablePromises.map(\.id), [51, 52])
            XCTAssertEqual(model.deskWidgetSnapshot.pendingCount, 2)
            XCTAssertEqual(model.visibleCuratedCards.first?.actionPayload?.slug, "other")
        }
    }
}

@MainActor
final class DeskCardBindingTests: XCTestCase {
    func testColdCardConflictReloadsOnceAndOnlyANewTapUsesNewBinding() async throws {
        try await check(legacy: false)
    }

    func testOldCacheDoesNotInventABinding() async throws {
        try await check(legacy: true)
    }

    func testLateConfirmationCannotEraseSameIDReplacement() async throws {
        try await check(legacy: false, replaceBeforeReply: true)
    }

    func testUnrelatedReplacementDoesNotBlockTapOrGetOverwrittenByAck() async throws {
        try await check(legacy: false, unrelated: true)
    }

    private func check(legacy: Bool, replaceBeforeReply: Bool = false, unrelated: Bool = false) async throws {
        let suite = "DeskBinding.\(UUID().uuidString)"
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(suite)
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [DeskOrderProtocol.self]
        let session = URLSession(configuration: config)
        defer {
            DeskOrderProtocol.respond = nil
            session.invalidateAndCancel()
            defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: dir)
        }
        let before = legacy ? nil : "fixture.one"
        let after = "fixture.two"
        // 完全相同的版本、标题、卡号和空时间。凭据只认服务端发给这一张卡的原值。
        func desk(_ token: String?) -> String {
            let field = token.map { #","mark_token":"\#($0)""# } ?? ""
            return #"{"ok":true,"actor":"system","version":7,"updated_at":null,"manifest":{"lead_compass":{"id":"dossier:other","title":"主卡","mark_token":"fixture.lead"},"curated_cards":[{"id":"dossier:due","kind":"dossier","title":"到期事项"\#(field)}]}}"#
        }
        let empty = #"{"ok":true,"actor":"system","version":7,"updated_at":null,"manifest":{}}"#
        LocalSnapshotCache(directory: dir).save(Data(desk(before).utf8), for: "desk")
        func cold() throws -> HakoniwaModel {
            let model = HakoniwaModel(deferStore: PhoneDeskDeferStore(defaults: defaults),
                                      snapshotCache: LocalSnapshotCache(directory: dir),
                                      appearanceMode: .light, appearanceDefaults: defaults)
            model.hydrateFromCache(hasSession: true)
            model.client = try LifeClient(server: "https://desk.invalid", key: "", sessionToken: "test", session: session)
            return model
        }
        let model = try cold()
        let shown = try XCTUnwrap(model.spaceDesk)
        let id = try XCTUnwrap(model.visibleCuratedCards.first?.id)
        var posts = 0, reads = 0
        var held: DeskOrderProtocol?
        let gate = replaceBeforeReply ? expectation(description: "首个请求已发出") : nil
        DeskOrderProtocol.respond = { request in
            switch request.request.url?.path {
            case "/api/space/desk/mark":
                let body = request.markBody()
                posts += 1
                XCTAssertEqual(request.request.httpMethod, "POST")
                XCTAssertEqual(body?["card_id"] as? String, id)
                XCTAssertEqual(body?["expected_version"] as? Int, 7)
                XCTAssertTrue(body?["expected_updated_at"] is NSNull)
                if legacy && posts == 1 {
                    XCTAssertNil(body?["expected_mark_token"])
                } else {
                    XCTAssertEqual(body?["expected_mark_token"] as? String, posts == 1 ? before : after)
                }
                if let gate, posts == 1 { held = request; gate.fulfill(); return }
                request.finish(posts == 1 ? #"{"detail":"已换项"}"# : empty, status: posts == 1 ? 409 : 200)
            case "/api/space/desk":
                reads += 1
                XCTAssertEqual(request.request.httpMethod, "GET")
                if !replaceBeforeReply { XCTAssertEqual(request.request.value(forHTTPHeaderField: "Cache-Control"), "no-cache") }
                request.finish(desk(after))
            case "/api/space/decide", "/api/chat/side":
                XCTAssertTrue(replaceBeforeReply)
                request.finish("{}")
            default: XCTFail("非预期请求"); request.finish("{}", status: 503)
            }
        }
        if unrelated {
            let changed = desk(before).replacingOccurrences(of: "fixture.lead", with: "fixture.changed")
            model.spaceDesk = try LifeJSON.decode(SpaceDeskSnapshot.self, from: Data(changed.utf8))
            let confirmed = #"{"ok":true,"version":7,"manifest":{"lead_compass":{"id":"dossier:other","title":"主卡","mark_token":"fixture.changed"},"curated_cards":[]}}"#
            DeskOrderProtocol.respond = { request in
                switch request.request.url?.path {
                case "/api/space/desk/mark":
                    posts += 1
                    XCTAssertEqual(request.markBody()?["expected_mark_token"] as? String, before)
                    request.finish(empty)
                case "/api/space/desk":
                    reads += 1
                    request.finish(confirmed)
                default: XCTFail("非预期请求"); request.finish("{}", status: 503)
                }
            }
            let accepted = await model.markDeskCardDone(id, shown: shown)
            XCTAssertTrue(accepted)
            XCTAssertEqual(posts, 1)
            XCTAssertEqual(reads, 1)
            for live in [model, try cold()] {
                XCTAssertTrue(live.visibleCuratedCards.isEmpty)
                XCTAssertEqual(live.visibleLeadCompass?.markToken, "fixture.changed")
            }
            return
        }
        let job = Task { await model.markDeskCardDone(id, shown: shown) }
        if let gate {
            await fulfillment(of: [gate], timeout: 3)
            await model.refreshDecideAndDesk()
            try XCTUnwrap(held).finish(empty)
        }
        let accepted = await job.value
        XCTAssertEqual(accepted, replaceBeforeReply)
        XCTAssertEqual(posts, 1)
        XCTAssertEqual(reads, 1)
        XCTAssertEqual(model.visibleCuratedCards.first?.id, id)
        let restarted = try cold()
        let fresh = try XCTUnwrap(restarted.spaceDesk)
        XCTAssertEqual(restarted.visibleCuratedCards.first?.id, id)
        let stale = await restarted.markDeskCardDone(id, shown: shown)
        XCTAssertFalse(stale)
        XCTAssertEqual(posts, 1)
        let ok = await restarted.markDeskCardDone(id, shown: fresh)
        XCTAssertTrue(ok)
        XCTAssertEqual(posts, 2)
        XCTAssertEqual(reads, 1)
        XCTAssertTrue(try cold().visibleCuratedCards.isEmpty)
    }
}

@MainActor
final class DeskDiscussionTests: XCTestCase {
    private func withDiscussionModel(_ check: (HakoniwaModel) async throws -> Void) async throws {
        let suite = "DeskDiscussion.\(UUID().uuidString)"
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(suite)
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [DeskOrderProtocol.self]
        let session = URLSession(configuration: config)
        defer {
            DeskOrderProtocol.respond = nil
            session.invalidateAndCancel()
            defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: dir)
        }
        let life = HakoniwaModel(deferStore: PhoneDeskDeferStore(defaults: defaults),
                                 snapshotCache: LocalSnapshotCache(directory: dir),
                                 appearanceMode: .light, appearanceDefaults: defaults)
        life.client = try LifeClient(server: "https://desk.invalid", key: "", sessionToken: "fixture", session: session)
        life.owner = true
        let main = ChatThreadSummary(id: 23, pin: "main")
        life.pinnedThreads = [main]
        life.currentThread = main
        life.messages = [ChatMessage(id: 123, role: "assistant")]
        try await check(life)
    }

    func testDiscussionUsesTheTappedItemAndDoesNotRebindAnUnsentDraft() async throws {
        try await withDiscussionModel { life in
            let sent = expectation(description: "只在明确发送后附带乙的上下文")
            var writes = 0
            DeskOrderProtocol.respond = { request in
                let body = request.markBody()
                writes += 1
                XCTAssertEqual(request.request.url?.path, "/api/chat/threads/23/messages")
                XCTAssertEqual(body?["scope"] as? [String: String], ["area": "desk", "object": "item:52"])
                let focus = body?["focus"] as? [String: String]
                XCTAssertEqual(focus?["title"], "相同标题")
                XCTAssertEqual(focus?["summary"], "乙材料")
                XCTAssertFalse(String(describing: body).contains("private-binding"))
                XCTAssertFalse(String(describing: body).contains("甲草稿"))
                life.client = nil  // 不让回包后的自动刷新逃出隔离测试。
                request.finish("{}", status: 503)
                sent.fulfill()
            }
            func discuss(_ id: Int, summary: String, title: String = "相同标题") async throws {
                let raw = #"{"id":"dossier:review","title":"\#(title)","summary":"\#(summary)","mark_token":"private-binding-\#(id)","action_payload":{"kind":"butler_item","item_id":\#(id)}}"#
                let card = try LifeJSON.decode(CuratedDeskCard.self, from: Data(raw.utf8))
                await life.askAboutDeskCard(id: card.id, title: card.title, action: card.actionPayload,
                                            summary: card.summary, prefill: "关于「\(card.title)」，", access: life.deskAccess)
            }
            try await discuss(51, summary: "甲材料")
            let first = try XCTUnwrap(life.pendingScope)
            XCTAssertEqual(first.object, "item:51")
            life.draft = "甲草稿"
            try await discuss(52, summary: "乙材料")
            XCTAssertEqual(life.draft, "甲草稿")
            XCTAssertEqual(life.pendingScope, first)
            XCTAssertNotNil(life.actionNotice)
            life.draft = ""
            life.pendingAttachments = [PendingAttachment(id: "a7", name: "甲.txt", thumbnail: nil, isImage: false, mime: "text/plain")]
            try await discuss(52, summary: "乙材料")
            XCTAssertEqual(life.pendingScope, first)
            XCTAssertEqual(life.pendingAttachments.first?.id, "a7")
            life.pendingAttachments = []
            try await discuss(51, summary: "新依据", title: "已改名")
            XCTAssertEqual(life.pendingScope?.object, first.object)
            life.draft = ""
            try await discuss(52, summary: "乙材料")
            XCTAssertNotEqual(life.pendingScope?.object, first.object)
            XCTAssertEqual(writes, 0)
            await life.sendInThread()
            await fulfillment(of: [sent], timeout: 3)
            await life.streamTask?.value
            XCTAssertEqual(writes, 1)
        }
    }

    func testSwitchingThreadsDoesNotSendTheMainDeskDecisionWithAnotherDraft() async throws {
        try await withDiscussionModel { life in
            life.threads = [ChatThreadSummary(id: 24, title: "其他对话")]
            let sent = expectation(description: "仅发旁聊本身")
            var writes = 0
            DeskOrderProtocol.respond = { request in
                switch request.request.url?.path {
                case "/api/chat/threads/24": request.finish("{}", status: 503)
                case "/api/chat/threads/24/messages":
                    writes += 1
                    let body = request.markBody()
                    XCTAssertEqual(body?["text"] as? String, "旁聊自己的话")
                    XCTAssertNil(body?["scope"])
                    XCTAssertNil(body?["focus"])
                    life.client = nil
                    request.finish("{}", status: 503)
                    sent.fulfill()
                default: XCTFail("不应有其他请求"); request.finish("{}", status: 503)
                }
            }
            let item = DeskActionPayload(kind: "butler_item", itemId: 51)
            await life.askAboutDeskCard(id: "dossier:review", title: "甲", action: item, summary: "甲材料",
                                        prefill: "甲草稿", access: life.deskAccess)
            XCTAssertEqual(life.pendingScope?.object, "item:51")
            await life.openThread(24)
            XCTAssertNil(life.pendingScope)
            XCTAssertEqual(life.draftsByThread[23], "甲草稿")
            life.draft = "旁聊自己的话"
            await life.sendInThread()
            await fulfillment(of: [sent], timeout: 3)
            await life.streamTask?.value
            XCTAssertEqual(writes, 1)
        }
    }

    func testExplicitDeskQuestionCannotSteerAnUnidentifiedLiveTurn() async throws {
        try await withDiscussionModel { life in
            let question = "上次那件事后来呢？"
            let turn = ChatLiveState(assistantID: 87, threadID: 23)
            life.liveTurn = turn
            life.running = true
            let item = DeskActionPayload(kind: "butler_item", itemId: 2)
            await life.askAboutDeskCard(id: "dossier:review", title: "同名提案", action: item, summary: "乙材料",
                                        prefill: question, access: life.deskAccess)
            let sent = XCTestExpectation(description: "仅在本轮结束后明确发送乙")
            var steers = 0, messages = 0
            DeskOrderProtocol.respond = { request in
                let body = request.markBody()
                switch request.request.url?.path {
                case "/api/chat/messages/87/steer":
                    steers += 1
                    request.finish(#"{"steers":["上次那件事后来呢？"]}"#)
                case "/api/chat/threads/23/messages":
                    messages += 1
                    XCTAssertEqual(body?["text"] as? String, question)
                    XCTAssertEqual(body?["file_ids"] as? [String], ["f2"])
                    XCTAssertEqual(body?["scope"] as? [String: String], ["area": "desk", "object": "item:2"])
                    XCTAssertEqual((body?["focus"] as? [String: String])?["id"], "item:2")
                    life.client = nil
                    request.finish("{}", status: 503)
                    sent.fulfill()
                default: XCTFail("不应有其他请求"); request.finish("{}", status: 503)
                }
            }
            life.pendingAttachments = [PendingAttachment(id: "f2", name: "乙.txt", thumbnail: nil, isImage: false, mime: "text/plain")]
            await life.sendMessageOrSteer()
            let accepted = await life.steerTurn(question, for: turn)
            XCTAssertFalse(accepted)
            XCTAssertEqual(steers, 0)
            XCTAssertEqual(messages, 0)
            XCTAssertEqual(life.draft, question)
            XCTAssertEqual(life.pendingAttachments.map(\.id), ["f2"])
            XCTAssertEqual(life.pendingScope?.object, "item:2")
            XCTAssertNotNil(life.actionNotice)
            life.running = false
            life.liveTurn = nil
            XCTAssertEqual(messages, 0)
            guard life.draft == question else { return }
            await life.sendMessageOrSteer()
            await fulfillment(of: [sent], timeout: 3)
            await life.streamTask?.value
            XCTAssertEqual(messages, 1)
        }
    }

    func testSecondDeviceCanDiscussANewItemWithoutTakingTheFirstDevicesDraft() async throws {
        try await withDiscussionModel { first in
            let item = DeskActionPayload(kind: "butler_item", itemId: 1)
            await first.askAboutDeskCard(id: "dossier:review", title: "同名提案", action: item, summary: "甲材料",
                                         prefill: "甲草稿", access: first.deskAccess)
            let old = try XCTUnwrap(first.pendingScope)
            try await withDiscussionModel { second in
                XCTAssertNil(second.pendingScope)
                let replacement = DeskActionPayload(kind: "butler_item", itemId: 2)
                await second.askAboutDeskCard(id: "dossier:review", title: "同名提案", action: replacement, summary: "乙材料",
                                              prefill: "上次那件事后来呢？", access: second.deskAccess)
                let sent = expectation(description: "另一端只问乙")
                DeskOrderProtocol.respond = { request in
                    XCTAssertEqual(request.request.url?.path, "/api/chat/threads/23/messages")
                    let body = request.markBody()
                    XCTAssertEqual(body?["scope"] as? [String: String], ["area": "desk", "object": "item:2"])
                    let focus = body?["focus"] as? [String: String]
                    XCTAssertEqual(focus?["id"], "item:2")
                    XCTAssertEqual(focus?["summary"], "乙材料")
                    second.client = nil
                    request.finish("{}", status: 503)
                    sent.fulfill()
                }
                await second.sendMessageOrSteer()
                await fulfillment(of: [sent], timeout: 3)
                await second.streamTask?.value
                XCTAssertEqual(second.pendingScope?.object, "item:2")
            }
            XCTAssertEqual(first.pendingScope, old)
            XCTAssertEqual(first.draft, "甲草稿")
        }
    }

    func testIndependentWatchSpeechDoesNotConsumeThePhoneDecisionDraft() async throws {
        try await withDiscussionModel { life in
            life.liveTurn = ChatLiveState(assistantID: 87, threadID: 23)
            life.running = true
            let item = DeskActionPayload(kind: "butler_item", itemId: 2)
            await life.askAboutDeskCard(id: "dossier:review", title: "同名提案", action: item, summary: "乙材料",
                                        prefill: "乙草稿", access: life.deskAccess)
            let phone = try XCTUnwrap(life.pendingScope)
            var requests = 0
            DeskOrderProtocol.respond = { request in
                requests += 1
                XCTAssertEqual(request.request.url?.path, "/api/chat/messages/87/steer")
                XCTAssertEqual(request.markBody() as? [String: String], ["text": "手表补充"])
                request.finish(#"{"steers":["手表补充"]}"#)
            }
            await life.sendQuickNoteFromWatch("手表补充")
            XCTAssertEqual(requests, 1)
            XCTAssertEqual(life.draft, "乙草稿")
            XCTAssertEqual(life.pendingScope, phone)
        }
    }

    func testIdleWatchNoteKeepsPhoneDecisionAndDoesNotSendItsAttachment() async throws {
        try await withDiscussionModel { life in
            let item = DeskActionPayload(kind: "butler_item", itemId: 2)
            await life.askAboutDeskCard(id: "dossier:review", title: "同名提案", action: item, summary: "乙材料",
                                        prefill: "乙草稿", access: life.deskAccess)
            life.pendingAttachments = [PendingAttachment(id: "f2", name: "乙.txt", thumbnail: nil, isImage: false)]
            let phone = try XCTUnwrap(life.pendingScope)
            var requests = 0
            DeskOrderProtocol.respond = { request in
                requests += 1
                XCTAssertEqual(request.request.url?.path, "/api/chat/threads/23/messages")
                let body = request.markBody()
                XCTAssertEqual(body?["scope"] as? [String: String], ["area": "watch_voice", "object": "manual_talk"])
                XCTAssertEqual(body?["text"] as? String, "手表新话")
                XCTAssertNil(body?["focus"])
                XCTAssertEqual(body?["file_ids"] as? [String], [])
                life.client = nil
                request.finish("{}", status: 503)
            }
            await life.sendQuickNoteFromWatch("手表新话")
            XCTAssertEqual(life.draft, "乙草稿")
            XCTAssertEqual(life.pendingScope, phone)
            XCTAssertEqual(life.pendingAttachments.first?.id, "f2")
            await life.streamTask?.value
            XCTAssertEqual(requests, 1)
            XCTAssertNil(life.error)
            XCTAssertNotNil(life.actionNotice)
            XCTAssertEqual(life.draft, "乙草稿")
            XCTAssertEqual(life.pendingScope, phone)
            XCTAssertEqual(life.pendingAttachments.first?.id, "f2")
        }
    }

    func testIdleWatchSuccessAndEmptyComposerFailureAreStillRecoverable() async throws {
        for success in [true, false] {
            try await withDiscussionModel { life in
                let pending = DeskActionPayload(kind: "butler_item", itemId: 2)
                if success {
                    await life.askAboutDeskCard(id: "dossier:review", title: "乙", action: pending, summary: "乙材料",
                                                prefill: "乙草稿", access: life.deskAccess)
                }
                var requests = 0
                DeskOrderProtocol.respond = { request in
                    requests += 1
                    XCTAssertEqual(request.request.url?.path, "/api/chat/threads/23/messages")
                    let body = request.markBody()
                    XCTAssertEqual(body?["scope"] as? [String: String], ["area": "watch_voice", "object": "manual_talk"])
                    XCTAssertEqual(body?["text"] as? String, "手表新话")
                    XCTAssertEqual(body?["file_ids"] as? [String], [])
                    life.client = nil
                    if success {
                        let response = """
                        event: start
                        data: {"thread":{"id":23,"pin":"main"},"user":{"id":127,"role":"user","status":"done"},"assistant":{"id":128,"role":"assistant","status":"streaming"}}

                        event: done
                        data: {"message":{"id":128,"role":"assistant","status":"done"}}

                        """
                        request.finish(response + "\n")
                    } else {
                        request.finish("{}", status: 503)
                    }
                }
                await life.sendQuickNoteFromWatch("手表新话")
                await life.streamTask?.value
                XCTAssertEqual(requests, 1)
                if success {
                    XCTAssertEqual(life.messages.last?.id, 128)
                    XCTAssertEqual(life.draft, "乙草稿")
                    XCTAssertEqual(life.pendingScope?.object, "item:2")
                } else {
                    XCTAssertEqual(life.draft, "手表新话")
                    XCTAssertEqual(life.pendingScope?.area, "watch_voice")
                    XCTAssertNotNil(life.error)
                }
            }
        }
    }
}

extension DeskDiscussionTests {
    func testReturnFromBooksKeepsReceiptAndDoesNotCarryAttachmentIntoOtherChat() async throws {
        try await withDiscussionModel { life in
            let sent = expectation(description: "只提交旁聊文字")
            let file = FileManager.default.temporaryDirectory.appendingPathComponent("\(UUID().uuidString).txt")
            try Data("test".utf8).write(to: file)
            defer { try? FileManager.default.removeItem(at:file) }
            var writes = 0, polls = 0
            let client = life.client
            DeskOrderProtocol.respond = { request in
                switch request.request.url?.path {
                case "/api/chat/files":
                    request.finish(#"{"file":{"id":"file-main","name":"甲.txt","kind":"file","size":4,"mime":"text/plain"}}"#)
                case "/api/chat/threads/23":
                    if request.request.url?.query?.contains("before_id=22") == true {
                        request.finish(#"{"thread":{"id":23,"pin":"main"},"messages":[{"id":21,"thread_id":23,"role":"user","parts":[{"type":"text","text":"同名工作・甲"}]}]}"#)
                    } else {
                        polls += 1
                        request.finish(#"{"thread":{"id":23,"pin":"main"},"messages":[{"id":25,"thread_id":23,"role":"user","parts":[{"type":"text","text":"同名工作・乙"}]},{"id":26,"role":"assistant","thread_id":23,"parent_id":25,"parts":[{"type":"reply_to","message_id":21},{"type":"text","text":"甲已完成"}]}]}"#)
                    }
                case "/api/chat/threads/24":
                    request.finish(#"{"thread":{"id":24},"messages":[]}"#)
                case "/api/chat/unread":
                    request.finish(#"{"threads":0}"#)
                case "/api/chat/threads/24/messages":
                    writes += 1
                    let body = request.markBody()
                    XCTAssertEqual(body?["text"] as? String, "旁聊")
                    XCTAssertEqual(body?["file_ids"] as? [String] ?? [], [])
                    life.client = nil
                    request.finish("{}", status: 503)
                    sent.fulfill()
                default:
                    XCTFail("unexpected request"); request.finish("{}", status: 503)
                }
            }
            life.pendingFollowupThreadID = 23
            life.draft = "留在主聊"
            await life.attachDocumentFile(url:file)
            XCTAssertEqual(life.pendingAttachments.map(\.id), ["file-main"])
            life.destination = .space(.economy)
            await life.pollActiveThreadSilently()
            XCTAssertEqual(polls, 0)
            life.destination = .chat
            await life.pollActiveThreadSilently()
            XCTAssertEqual(polls, 1)
            XCTAssertNil(life.pendingFollowupThreadID)
            let receipt = try XCTUnwrap(life.messages.last)
            let requestText = await life.originalRequestText(for: receipt)
            XCTAssertEqual(requestText, "同名工作・甲")
            XCTAssertEqual(life.draft, "留在主聊")
            XCTAssertEqual(life.pendingAttachments.map(\.id), ["file-main"])
            await life.openThread(24)
            XCTAssertTrue(life.pendingAttachments.isEmpty)
            life.draft = "旁聊"
            await life.sendInThread()
            await fulfillment(of: [sent], timeout: 3)
            await life.streamTask?.value
            XCTAssertEqual(writes, 1)
            life.client = client
            await life.openThread(23)
            XCTAssertEqual(life.draft, "留在主聊")
            XCTAssertEqual(life.pendingAttachments.map(\.id), ["file-main"])
        }
    }

    func testEarlierFailureNeverReplacesANewerDraftOrOffersRetryInAnotherThread() async throws {
        for (newText, newFile) in [("", false), ("下一条还没发", false), ("", true)] {
            try await withDiscussionModel { life in
                let started = expectation(description: "首帧前切到旁聊")
                var held: DeskOrderProtocol?
                var writes = 0
                DeskOrderProtocol.respond = { request in
                    switch request.request.url?.path {
                    case "/api/chat/threads/23/messages":
                        writes += 1
                        held = request
                        started.fulfill()
                    case "/api/chat/threads/24":
                        request.finish(#"{"thread":{"id":24},"messages":[]}"#)
                    case "/api/chat/unread":
                        request.finish(#"{"threads":0}"#)
                    default:
                        XCTFail("unexpected request"); request.finish("{}", status: 503)
                    }
                }
                let old = PendingAttachment(id: "old", name: "甲.txt", thumbnail: nil)
                let fresh = PendingAttachment(id: "fresh", name: "乙.txt", thumbnail: nil)
                life.draft = "先改标题"
                life.pendingAttachments = [old]
                await life.sendInThread()
                await fulfillment(of: [started], timeout: 3)
                if newFile { life.pendingAttachments = [fresh] }
                await life.openThread(24)
                life.draftsByThread[23] = newText  // 编辑器切话题时写回离开前的文字。
                life.draft = "旁聊未发"
                life.client = nil
                let request = try XCTUnwrap(held)
                request.finish("{}", status: 503)
                await life.streamTask?.value
                XCTAssertEqual(life.draft, "旁聊未发")
                XCTAssertTrue(life.pendingAttachments.isEmpty)
                XCTAssertNil(life.error)
                XCTAssertTrue(life.actionNotice?.contains("未重发") == true)
                await life.openThread(23)
                let restore = newText.isEmpty && !newFile
                XCTAssertEqual(life.draft, restore ? "先改标题" : newText)
                XCTAssertEqual(life.pendingAttachments.map(\.id), restore ? ["old"] : (newFile ? ["fresh"] : []))
                XCTAssertEqual(writes, 1)
            }
        }
    }

    func testPickerBatchSurvivesThreadSwitchButNeverCrossesLogin() async throws {
        let image = UIGraphicsImageRenderer(size: CGSize(width: 8, height: 8)).jpegData(withCompressionQuality: 0.8) {
            UIColor.black.setFill()
            $0.fill(CGRect(x: 0, y: 0, width: 8, height: 8))
        }
        for boundary in ["switch", "relogin", "session"] {
            try await withDiscussionModel { life in
                var uploads = 0
                var sent: [[String: Any]] = []
                DeskOrderProtocol.respond = { req in
                    switch req.request.url?.path {
                    case "/api/chat/files":
                        uploads += 1
                        req.finish(#"{"file":{"id":"A-\#(uploads)","name":"a.jpg","mime":"image/jpeg","size":64,"kind":"image"}}"#)
                    case "/api/chat/threads/24": req.finish(#"{"thread":{"id":24},"messages":[]}"#)
                    case "/api/chat/unread": req.finish(#"{"threads":0}"#)
                    case "/api/chat/threads/24/messages":
                        sent.append(req.markBody() ?? [:])
                        life.client = nil
                        req.finish("{}", status: 503)
                    default: XCTFail("unexpected request"); req.finish("{}", status: 503)
                    }
                }
                let batch = ChatPickerBatch(life)
                await batch.importSelection(2, into: life) { index in
                    if index == 1 { // 第二张还在转档，第一张已经上传。
                        XCTAssertEqual(life.pendingAttachments.map(\.id), ["A-1"])
                        if boundary == "switch" {
                            await life.openThread(24)
                            XCTAssertFalse(life.uploadingAttachment)
                            life.draft = "只发乙"
                            life.pendingAttachments = [PendingAttachment(id: "B", name: "b.txt", thumbnail: nil)]
                        } else if boundary == "relogin" {
                            life.owner = false
                            life.owner = true
                        } else {
                            life.client?.sessionToken = "other-fixture"
                        }
                    }
                    return .photo(image)
                }
                XCTAssertFalse(life.uploadingAttachment)
                XCTAssertTrue(sent.isEmpty)
                if boundary == "switch" {
                    XCTAssertEqual(uploads, 2)
                    XCTAssertEqual(life.pendingAttachments.map(\.id), ["B"])
                    await life.sendMessageOrSteer()
                    await life.streamTask?.value
                    XCTAssertEqual(sent.count, 1)
                    XCTAssertEqual(sent.first?["text"] as? String, "只发乙")
                    XCTAssertEqual(sent.first?["file_ids"] as? [String], ["B"])
                    await life.openThread(23)
                    XCTAssertEqual(life.pendingAttachments.map(\.id), ["A-1", "A-2"])
                } else {
                    XCTAssertEqual(uploads, 1)
                    XCTAssertTrue(life.pendingAttachments.isEmpty)
                }
            }
        }
    }

    func testQuickCaptureOnlySendsItsOwnImageInAnUnchangedEditor() async throws {
        for scenario in ["paper", "screen", "duringOCR", "duringUpload", "beforeUpload", "changed", "revoked", "failed", "erased"] {
            try await withDiscussionModel { life in
                var writes: [String] = []
                var bodies: [[String: Any]] = []
                @MainActor func switchTopic() async {
                    await life.openThread(24)
                    life.draft = "乙未发"
                    life.pendingAttachments = [PendingAttachment(id: "other", name: "other.txt", thumbnail: nil)]
                }
                DeskOrderProtocol.respond = { request in
                    let path = request.request.url?.path ?? ""
                    if request.request.httpMethod == "POST" { writes.append(path) }
                    switch path {
                    case "/api/chat/files":
                        Task { @MainActor in
                            if scenario == "duringUpload" { await switchTopic() }
                            request.finish(#"{"file":{"id":"image-a","name":"a.jpg","mime":"image/jpeg","size":32,"kind":"image"}}"#,
                                           status: scenario == "failed" ? 503 : 200)
                        }
                    case "/api/chat/threads/24":
                        request.finish(#"{"thread":{"id":24},"messages":[]}"#)
                    case "/api/chat/unread": request.finish(#"{"threads":0}"#)
                    case "/api/chat/threads/24/messages", "/api/chat/threads/23/messages":
                        bodies.append(request.markBody() ?? [:])
                        life.client = nil
                        request.finish("{}", status: 503)
                    default: XCTFail("unexpected \(path)"); request.finish("{}", status: 503)
                    }
                }
                let data = UIGraphicsImageRenderer(size: CGSize(width: 12, height: 9)).jpegData(withCompressionQuality: 0.85) { ctx in
                    UIColor.black.setFill()
                    ctx.fill(CGRect(x: 0, y: 0, width: 12, height: 9))
                }
                let capture = try XCTUnwrap(ChatQuickCapture(life))
                if scenario == "beforeUpload" { await switchTopic() }
                if ["screen", "duringUpload", "beforeUpload"].contains(scenario) {
                    await capture.submit(data, to: life)
                } else {
                    await capture.submit(data, to: life) {
                        if scenario == "duringOCR" { await switchTopic() }
                        if scenario == "changed" { life.draft = "同题未发" }
                        if scenario == "erased" { life.noteNextDraftEdit(editorText: "新稿"); life.noteNextDraftEdit(editorText: "") }
                        if scenario == "revoked" { life.owner = false; life.owner = true }
                        return ["模拟票据"]
                    }
                }
                await life.streamTask?.value
                let send = scenario == "paper" || scenario == "screen"
                let uploads = scenario == "beforeUpload" ? [] : ["/api/chat/files"]
                XCTAssertEqual(writes, send ? uploads + ["/api/chat/threads/23/messages"] : uploads, scenario)
                if send {
                    XCTAssertEqual(bodies.first?["file_ids"] as? [String], ["image-a"])
                    let prompt = try XCTUnwrap(bodies.first?["text"] as? String)
                    XCTAssertTrue(prompt.contains(scenario == "paper" ? "模拟票据" : "看看我刚截的这张图"))
                }
                if ["beforeUpload", "duringOCR", "duringUpload"].contains(scenario) {
                    XCTAssertEqual(life.draft, "乙未发")
                    XCTAssertEqual(life.pendingAttachments.map(\.id), ["other"])
                }
                if scenario == "changed" { XCTAssertEqual(life.draft, "同题未发") }
                if !send { XCTAssertFalse(life.pendingAttachments.contains { $0.id == "image-a" }) }
            }
        }
    }

    func testAttachmentCompletionUsesOriginalThreadAndRevokedDraftsStayGone() async throws {
        try await withDiscussionModel { life in
            let main = life.currentThread
            let side = ChatThreadSummary(id: 24)
            let file = PendingAttachment(id: "main-only", name: "甲.txt", thumbnail: nil)
            let origin = life.attachmentTarget
            life.currentThread = side
            life.addUploadedAttachment(file, to: origin)
            XCTAssertTrue(life.pendingAttachments.isEmpty)
            life.pendingAttachments = [PendingAttachment(id: "side-only", name: "乙.txt", thumbnail: nil)]
            life.currentThread = main
            XCTAssertEqual(life.pendingAttachments.map(\.id), ["main-only"])
            life.owner = false
            life.owner = true
            life.addUploadedAttachment(file, to: origin)
            XCTAssertTrue(life.pendingAttachments.isEmpty)
            life.currentThread = side
            XCTAssertTrue(life.pendingAttachments.isEmpty)
        }
    }
}

#if targetEnvironment(simulator)
import SwiftUI

extension DeskDiscussionTests {
    func testFocusedComposerOnFailedFirstFrame() async throws {
        for (newText, newFile) in [("下一条还没发", false), ("", true), ("下一条还没发", true), ("", false)] {
            try await withDiscussionModel { life in
                let started = expectation(description: "首帧前暂挂原发送")
                var held: DeskOrderProtocol?
                var posts: [[String: Any]] = []
                let client = life.client
                let scene = try XCTUnwrap(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
                let prior = scene.keyWindow
                let window = UIWindow(windowScene: scene)
                life.availableModels = ["test"]
                life.draft = "先改标题"
                life.pendingAttachments = [PendingAttachment(id: "old", name: "甲.txt", thumbnail: nil)]
                DeskOrderProtocol.respond = { request in
                    switch request.request.url?.path {
                    case "/api/chat/threads/23/messages":
                        posts.append(request.markBody() ?? [:])
                        if posts.count == 1 {
                            held = request
                            started.fulfill()
                        } else {
                            life.client = nil
                            request.finish("{}", status: 503)
                        }
                    case "/api/chat/files":
                        request.finish(#"{"file":{"id":"fresh","name":"乙.txt","kind":"file","size":4,"mime":"text/plain"}}"#)
                    default:
                        XCTFail("unexpected request"); request.finish("{}", status: 503)
                    }
                }
                window.rootViewController = UIHostingController(rootView: SpaceComposerBar().environment(life))
                window.makeKeyAndVisible()
                defer {
                    window.isHidden = true
                    window.rootViewController = nil
                    prior?.makeKey()
                }
                func input(in view: UIView) -> UITextView? {
                    if let field = view as? UITextView, field.isEditable { return field }
                    for subview in view.subviews {
                        if let field = input(in: subview) { return field }
                    }
                    return nil
                }
                try await Task.sleep(for: .milliseconds(300))
                let field = try XCTUnwrap(input(in: window))
                XCTAssertEqual(field.text, "先改标题")
                XCTAssertTrue(field.becomeFirstResponder())
                await life.sendMessageOrSteer()
                await fulfillment(of: [started], timeout: 5)
                try await Task.sleep(for: .milliseconds(300))
                XCTAssertTrue(field.isFirstResponder)
                XCTAssertEqual(field.text, "")
                if !newText.isEmpty { field.insertText(newText) }
                if newFile {
                    let url = FileManager.default.temporaryDirectory.appendingPathComponent("\(UUID().uuidString).txt")
                    try Data("test".utf8).write(to: url)
                    defer { try? FileManager.default.removeItem(at: url) }
                    await life.attachDocumentFile(url: url)
                }
                // 纯文字一组不等下次渲染，键入后立刻放行失败回包。
                XCTAssertEqual(field.text, newText)
                XCTAssertEqual(life.pendingAttachments.map(\.id), newFile ? ["fresh"] : [])
                life.client = nil
                try XCTUnwrap(held).finish("{}", status: 503)
                await life.streamTask?.value
                try await Task.sleep(for: .milliseconds(300))
                let restore = newText.isEmpty && !newFile
                let expectedText = restore ? "先改标题" : newText
                let expectedFiles = restore ? ["old"] : (newFile ? ["fresh"] : [])
                XCTAssertTrue(field.isFirstResponder)
                XCTAssertEqual(field.text, expectedText)
                XCTAssertEqual(life.pendingAttachments.map(\.id), expectedFiles)
                XCTAssertEqual(life.error != nil, restore)
                XCTAssertEqual(posts.count, 1)

                await life.openThread(24)
                try await Task.sleep(for: .milliseconds(200))
                XCTAssertEqual(field.text, "")
                XCTAssertTrue(life.pendingAttachments.isEmpty)
                await life.openThread(23)
                try await Task.sleep(for: .milliseconds(200))
                XCTAssertEqual(field.text, expectedText)
                XCTAssertEqual(life.pendingAttachments.map(\.id), expectedFiles)
                if restore {
                    life.client = client
                    await life.sendMessageOrSteer()
                    await life.streamTask?.value
                    XCTAssertEqual(posts.count, 2)
                    XCTAssertEqual(posts.last?["text"] as? String, "先改标题")
                    XCTAssertEqual(posts.last?["file_ids"] as? [String], ["old"])
                }
            }
        }
    }
}
#endif

extension DeskDiscussionTests {
    private var uploadedFileReply: String {
        #"{"file":{"id":"new-only","name":"new.txt","mime":"text/plain","size":3,"kind":"file"}}"#
    }

    func testUploadStaysInOriginalThread() async throws {
        for failed in [false, true] {
            try await withDiscussionModel { life in
                let url = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString + ".txt")
                try Data("new".utf8).write(to: url)
                defer { try? FileManager.default.removeItem(at: url) }
                let began = expectation(description: "甲已开始上传")
                var upload: DeskOrderProtocol?
                var posts: [String] = []
                DeskOrderProtocol.respond = { request in
                    let path = request.request.url?.path ?? "-"
                    if request.request.httpMethod == "POST" { posts.append(path) }
                    switch path {
                    case "/api/chat/files": upload = request; began.fulfill()
                    case "/api/chat/threads/24": request.finish(#"{"thread":{"id":24},"messages":[]}"#)
                    case "/api/chat/threads/23": request.finish(#"{"thread":{"id":23,"pin":"main"},"messages":[]}"#)
                    case "/api/chat/unread": request.finish(#"{"threads":0}"#)
                    default: request.finish("{}", status: 503)
                    }
                }
                life.draft = "甲待发"
                let work = Task { await life.attachDocumentFile(url: url) }
                await fulfillment(of: [began], timeout: 3)
                XCTAssertTrue(life.uploadingAttachment)
                await life.openThread(24)
                life.draft = "乙未发"
                life.pendingAttachments = [PendingAttachment(id: "other", name: "other.txt", thumbnail: nil)]
                let previous: String? = failed ? nil : "乙自己的错误"
                life.error = previous
                try XCTUnwrap(upload).finish(failed ? "{}" : uploadedFileReply, status: failed ? 503 : 200)
                await work.value
                XCTAssertEqual(life.draft, "乙未发")
                XCTAssertEqual(life.pendingAttachments.map(\.id), ["other"])
                XCTAssertEqual(life.error, previous, "甲上传回包不能擦掉乙的错误，也不能让乙在新稿上看到「重发」")
                await life.openThread(23)
                XCTAssertEqual(life.draft, "甲待发")
                XCTAssertEqual(life.pendingAttachments.map(\.id), failed ? [] : ["new-only"])
                XCTAssertEqual(posts, ["/api/chat/files"])
            }
        }
    }

    func testDelayedUploadBelongsToNewDraft() async throws {
        try await withDiscussionModel { life in
            let url = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString + ".txt")
            try Data("new".utf8).write(to: url)
            defer { try? FileManager.default.removeItem(at: url) }
            let begun = expectation(description: "原文已送出，尚未首帧")
            let uploading = expectation(description: "后选文件尚在途")
            var original: DeskOrderProtocol?
            var upload: DeskOrderProtocol?
            var posts: [String] = []
            DeskOrderProtocol.respond = { request in
                let path = request.request.url?.path ?? "-"
                if request.request.httpMethod == "POST" { posts.append(path) }
                switch path {
                case "/api/chat/threads/23/messages":
                    let body = request.markBody()
                    XCTAssertEqual(body?["file_ids"] as? [String], ["old-only"])
                    XCTAssertEqual(body?["text"] as? String, "上一句已按发送")
                    original = request; begun.fulfill()
                case "/api/chat/files":
                    upload = request; uploading.fulfill()
                default: request.finish("{}", status: 503)
                }
            }
            life.draft = "上一句已按发送"
            life.pendingAttachments = [PendingAttachment(id: "old-only", name: "old.txt", thumbnail: nil)]
            await life.sendMessageOrSteer()
            await fulfillment(of: [begun], timeout: 3)
            let work = Task { await life.attachDocumentFile(url: url) }
            await fulfillment(of: [uploading], timeout: 3)
            XCTAssertTrue(life.uploadingAttachment)
            XCTAssertTrue(life.pendingAttachments.isEmpty)
            try XCTUnwrap(original).finish("{}", status: 503)
            await life.streamTask?.value
            XCTAssertEqual(life.draft, "", "等待新稿首个附件时不能回填上次原文")
            XCTAssertTrue(life.pendingAttachments.isEmpty, "新附件未到，不能先把旧附件回填")
            try XCTUnwrap(upload).finish(uploadedFileReply)
            await work.value
            XCTAssertEqual(life.draft, "")
            XCTAssertEqual(life.pendingAttachments.map(\.id), ["new-only"], "下一次显式发送只应带上当前新选的附件")
            XCTAssertEqual(posts, ["/api/chat/threads/23/messages", "/api/chat/files"])
        }
    }
}
