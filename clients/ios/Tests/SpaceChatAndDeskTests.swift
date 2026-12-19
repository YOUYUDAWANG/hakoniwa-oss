import XCTest
import MapKit
import SwiftUI
import WebKit
@testable import Hibi

final class SpaceChatAndDeskTests: XCTestCase {
    func testHomeOnThisPhonePrecedesEstimatesButNotSavedMapPins() throws {
        let home = SavedGeofencePlace(id: "test", name: "家", latitude: 35.6821, longitude: 139.763)
        let work = SavedGeofencePlace(id: "other", name: "研究室", latitude: 31, longitude: 130)
        let empty = HomeReference(available: false, lat: nil, lon: nil)
        XCTAssertNil(empty.resolved(with: [work]).coordinate)
        XCTAssertEqual(empty.resolved(with: [work, home]).coordinate?.latitude, home.latitude)
        let estimate = HomeReference(available: true, lat: 35.68, lon: 139.76, estimated: true)
        XCTAssertEqual(estimate.resolved(with: [home]).coordinate?.latitude, home.latitude)
        XCTAssertNil(estimate.resolved(with: [home]).estimated)
        XCTAssertEqual(estimate.resolved(with: []).estimated, true)
        let manual = HomeReference(available: true, lat: 35.69, lon: 139.70)
        XCTAssertEqual(manual.resolved(with: [home]).coordinate?.latitude, manual.lat)
    }

    @MainActor
    func testChatMapRendersInActualReplyWithSeparateHome() async throws {
        let json = #"{"id":22,"role":"assistant","status":"done","parts":[{"type":"text","text":"在丸之内这边出站，过马路就到广场。"},{"type":"place_map","id":"tokyo","places":[{"id":"p1","name":"东京站","lat":35.6812,"lon":139.7671}],"show_home":true}]}"#
        let message = try LifeJSON.decode(ChatMessage.self, from: Data(json.utf8))
        let point = try XCTUnwrap(message.placeMaps.first?.points.first)
        XCTAssertEqual(point.directions?.absoluteString, "https://maps.apple.com/?daddr=35.6812,139.7671&dirflg=w")
        var other = message
        other.role = "user"
        XCTAssertTrue(other.placeMaps.isEmpty)
        other = message
        other.status = "streaming"
        XCTAssertTrue(other.placeMaps.isEmpty)
        let invalid = json.replacingOccurrences(of: "35.6812", with: "97")
        XCTAssertTrue(try LifeJSON.decode(ChatMessage.self, from: Data(invalid.utf8)).placeMaps.isEmpty)
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [WidgetRefreshURLProtocol.self]
        let model = HakoniwaModel(appearanceMode: .light)
        model.owner = true
        model.client = try LifeClient(server: "https://kit.test", key: "", sessionToken: "test",
                                      session: URLSession(configuration: config))
        model.currentThread = ChatThreadSummary(id: 42)
        model.messages = [ChatMessage(id: 21, role: "user", parts: [ChatPart(type: "text", text: "东京站从哪边出去？")]), message]
        let host = UIHostingController(rootView: SpaceChatView().environment(model))
        let scene = try XCTUnwrap(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
        let window = UIWindow(windowScene: scene)
        window.rootViewController = host
        window.makeKeyAndVisible()
        defer { window.isHidden = true }
        func mapIn(_ view: UIView) -> MKMapView? {
            if let map = view as? MKMapView { return map }
            for sub in view.subviews { if let map = mapIn(sub) { return map } }
            return nil
        }
        for _ in 0..<60 {
            if let map = mapIn(host.view), map.annotations.count >= 2 { break }
            try await Task.sleep(for: .milliseconds(70))
        }
        let map = try XCTUnwrap(mapIn(host.view))
        XCTAssertTrue(map.isScrollEnabled && map.isZoomEnabled)
        XCTAssertFalse(map.showsUserLocation)
        let points = map.annotations.map(\.coordinate)
        XCTAssertTrue(points.contains { abs($0.latitude - 35.6812) < 0.00001 })
        XCTAssertTrue(points.contains { abs($0.longitude - 139.763) < 0.00001 })
        try await Task.sleep(for: .seconds(4))
        let image = UIGraphicsImageRenderer(bounds: window.bounds).image { _ in
            window.drawHierarchy(in: window.bounds, afterScreenUpdates: true)
        }
        let shot = XCTAttachment(image: image)
        shot.name = "Chat map"
        shot.lifetime = .keepAlways
        add(shot)
        map.setCenter(.init(latitude: 35.6801, longitude: 139.76), animated: false)
        XCTAssertEqual(map.centerCoordinate.longitude, 139.76, accuracy: 0.0001)
    }

    @MainActor
    func testChatInteractionsNeedOwnReceiptAndStandaloneLink() {
        let link = "[试一试](hakoniwa://creation/swing)"
        let body = "开头\n\n" + link + "\n\n说明\n\n" + link
        XCTAssertTrue(ChatMarkdown.interactions(body, matching: ["other"]).isEmpty)
        let matches = ChatMarkdown.interactions(body, matching: ["swing"])
        XCTAssertEqual(matches.count, 1)
        XCTAssertEqual(matches[1]?.slug, "swing")
        XCTAssertEqual(matches[1]?.title, "试一试")
        for other in ["句中" + link, "引用\n" + link, "> " + link, "~~~\n" + link + "\n~~~", "    " + link] {
            XCTAssertTrue(ChatMarkdown.interactions(other, matching: ["swing"]).isEmpty)
        }
    }

    @MainActor
    func testChatWorkFollowsConversationAndProtectsNewerVersion() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [WidgetRefreshURLProtocol.self]
        let model = HakoniwaModel(appearanceMode: .light)
        model.owner = true
        model.client = try LifeClient(server: "https://kit.test", key: "", sessionToken: "test",
                                      session: URLSession(configuration: config))
        model.currentThread = ChatThreadSummary(id: 42)
        model.messages = [
            ChatMessage(id: 21, role: "user", parts: [ChatPart(type: "text", text: "怎么听出来第二下晚了？")]),
            ChatMessage(id: 22, role: "assistant", parts: [ChatPart(type: "text", text: "先听一遍，再把第二下往后挪一点。")])
        ]
        model.draft = "把第二下再往后挪"
        let item = try await model.fetchSanctuaryDetail(slug: "swing", markSeen: false)
        model.openChatWork(item)
        XCTAssertEqual(model.pendingScope?.object, "slug:swing")
        XCTAssertEqual(model.draft, "把第二下再往后挪")
        try await model.saveChatWork(item, heart: true, area: "music")
        let saved = try await model.savedChatWorks()
        XCTAssertEqual(saved.map(\.slug), ["swing"])
        XCTAssertEqual(model.workingCreation?.shelfArea, "music")
        XCTAssertEqual(model.workingCreation?.heart, true)
        let previous = try await model.fetchSanctuaryDetail(slug: "swing", previous: true)
        XCTAssertTrue(previous.preview)
        model.openChatWork(previous)
        XCTAssertEqual(model.workingCreation?.version, 2)

        let host = UIHostingController(rootView: SpaceChatView().environment(model))
        let scene = try XCTUnwrap(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
        let window = UIWindow(windowScene: scene)
        window.rootViewController = host
        window.makeKeyAndVisible()
        defer { window.isHidden = true }
        func findWeb(_ v: UIView) -> WKWebView? {
            if let w = v as? WKWebView { return w }
            return v.subviews.compactMap { findWeb($0) }.first
        }
        for _ in 0..<100 {
            if let w = findWeb(host.view), !w.isLoading,
               (try? await w.evaluateJavaScript("!!document.querySelector('button')")) as? Bool == true { break }
            try await Task.sleep(for: .milliseconds(50))
        }
        let sandbox = try XCTUnwrap(findWeb(host.view))
        _ = try await sandbox.evaluateJavaScript("document.querySelector('button').click()")
        for _ in 0..<50 where model.pendingScope?.kitSnapshot == nil {
            try await Task.sleep(for: .milliseconds(50))
        }
        XCTAssertNotNil(model.pendingScope?.kitSnapshot)
        try await Task.sleep(for: .milliseconds(250))
        window.layoutIfNeeded()
        let image = UIGraphicsImageRenderer(bounds: window.bounds).image { _ in
            window.drawHierarchy(in: window.bounds, afterScreenUpdates: true)
        }
        let shot = XCTAttachment(image: image)
        shot.name = "Chat work"
        shot.lifetime = .keepAlways
        add(shot)
        model.currentThread = ChatThreadSummary(id: 43)
        XCTAssertNil(model.workingCreation)
        XCTAssertNil(model.pendingScope)
    }

    @MainActor
    func testInteractionRendersInReplyAndSharesItsSnapshot() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [WidgetRefreshURLProtocol.self]
        let model = HakoniwaModel(appearanceMode: .light)
        model.owner = true
        model.client = try LifeClient(server: "https://kit.test", key: "", sessionToken: "test",
                                      session: URLSession(configuration: config))
        let text = "听每拍的第二下，稍微往后拖一点。\n\n[听一听第二下](hakoniwa://creation/swing)\n\n调回零，就又均匀了。"
        let view = ChatMarkdownView(text: text, interactions: ChatMarkdown.interactions(text, matching: ["swing"]))
            .environment(model).padding(18).background(Color.white)
        let host = UIHostingController(rootView: view)
        let scene = try XCTUnwrap(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
        let window = UIWindow(windowScene: scene)
        window.rootViewController = host
        window.makeKeyAndVisible()
        defer { window.isHidden = true }
        func web(_ v: UIView) -> WKWebView? {
            if let w = v as? WKWebView { return w }
            return v.subviews.compactMap { web($0) }.first
        }
        for _ in 0..<100 {
            if let w = web(host.view), !w.isLoading,
               (try? await w.evaluateJavaScript("!!document.querySelector('button')")) as? Bool == true { break }
            try await Task.sleep(for: .milliseconds(50))
        }
        let sandbox = try XCTUnwrap(web(host.view))
        _ = try await sandbox.evaluateJavaScript("document.querySelector('button').click()")
        for _ in 0..<50 where model.pendingScope?.kitSnapshot == nil {
            try await Task.sleep(for: .milliseconds(50))
        }
        let values = try XCTUnwrap(model.pendingScope?.kitSnapshot)
        let snapshot = try XCTUnwrap(JSONSerialization.jsonObject(with: values) as? [String: Any])
        XCTAssertEqual(model.pendingScope?.object, "slug:swing")
        XCTAssertEqual((snapshot["state"] as? [String: Int])?["delayMs"], 150)
        try await Task.sleep(for: .milliseconds(350))
        window.layoutIfNeeded()
        let image = UIGraphicsImageRenderer(bounds: window.bounds).image { _ in
            window.drawHierarchy(in: window.bounds, afterScreenUpdates: true)
        }
        let shot = XCTAttachment(image: image)
        shot.name = "Inline interaction"
        shot.lifetime = .keepAlways
        add(shot)
    }

    @MainActor
    func testPresentationUpdatesSameMessageWithoutStartingAnotherTurn() throws {
        let model = HakoniwaModel(appearanceMode: .light)
        model.currentThread = ChatThreadSummary(id: 42)
        let first = #"{"thread":{"id":42},"messages":[{"id":8,"role":"assistant","parts":[{"type":"text","text":"先看看"}]}],"presentation_pending":true}"#
        let last = #"{"thread":{"id":42},"messages":[{"id":8,"role":"assistant","parts":[{"type":"text","text":"先看看\n\n[动手试](hakoniwa://creation/demo)"},{"type":"page","slug":"demo"}]}]}"#
        XCTAssertTrue(model.applyLatestChatPage(try LifeJSON.decode(ChatThreadDetailResponse.self, from: Data(first.utf8))))
        XCTAssertEqual(model.presentationThreadID, 42)
        XCTAssertNil(model.pendingFollowupThreadID)
        XCTAssertTrue(model.applyLatestChatPage(try LifeJSON.decode(ChatThreadDetailResponse.self, from: Data(last.utf8))))
        XCTAssertNil(model.presentationThreadID)
        XCTAssertEqual(model.messages.map(\.id), [8])
        XCTAssertEqual(model.messages.first?.parts.count, 2)
        XCTAssertFalse(model.running)
    }

    @MainActor
    func testLatestPagePreservesEarlierReceiptAndResetsCursorOnlyOnGap() throws {
        let model = HakoniwaModel(appearanceMode: .light)
        model.currentThread = ChatThreadSummary(id: 42)
        model.messages = (1...160).map { ChatMessage(id: $0, role: "assistant") }
        model.earliestMessageID = 1
        let receipt = try LifeJSON.decode(ChatMessage.self, from: Data(#"{"id":22,"parts":[{"type":"reply_to","message_id":21},{"type":"text","text":"[打开同名研究](/api/chat/files/age-fixture-file)"}]}"#.utf8))
        model.messages[21] = receipt
        func page(_ first: Int, _ thread: Int = 42) throws -> ChatThreadDetailResponse {
            let rows = (first..<(first + 80)).map { ["id": $0] }
            let raw = try JSONSerialization.data(withJSONObject: ["thread":["id":thread], "messages":rows, "earliest_id":first, "has_more":true])
            return try LifeJSON.decode(ChatThreadDetailResponse.self, from: raw)
        }
        XCTAssertFalse(model.applyLatestChatPage(try page(81)))
        XCTAssertTrue(model.applyLatestChatPage(try page(82)))
        XCTAssertEqual(model.messages[21], receipt)
        XCTAssertFalse(model.hasMoreMessages)
        XCTAssertEqual(model.earliestMessageID, 1)
        XCTAssertFalse(model.applyLatestChatPage(try page(300, 43)))
        XCTAssertTrue(model.applyLatestChatPage(try page(300)))
        XCTAssertEqual(model.messages.count, 80)
        XCTAssertTrue(model.hasMoreMessages)
        XCTAssertEqual(model.earliestMessageID, 300)
        model.selectedTab = .today
        XCTAssertFalse(model.chatTimelineVisible)
    }

    @MainActor
    func testOldAttachmentPreviewDoesNotReadNewChatReceipt() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [WidgetRefreshURLProtocol.self]
        let session = URLSession(configuration: config)
        defer { session.invalidateAndCancel() }
        let model = HakoniwaModel(appearanceMode: .light)
        model.owner = true
        model.client = try LifeClient(server: "http://localhost", key: "", sessionToken: nil, session: session)
        model.selectedTab = .chat
        model.currentThread = ChatThreadSummary(id: 42)
        model.messages = [ChatMessage(id: 22, role: "assistant")]
        model.presentLightbox(image: UIImage(), sourcePath: "/api/chat/files/older")
        await model.pollActiveThreadSilently()
        XCTAssertEqual(model.messages.last?.id, 22)
        model.activeLightbox = nil
        model.activeChatSpacePeek = .atelier
        await model.pollActiveThreadSilently()
        XCTAssertEqual(model.messages.last?.id, 22)
        model.activeChatSpacePeek = nil
        await model.pollActiveThreadSilently()
        XCTAssertEqual(model.messages.last?.id, 100)
    }

    func testWorkshopStartLocksDeviceAndReusesIDWhenTheReceiptIsLost() throws {
        let firstDraft = T3StartDraft(project: "箱庭", prompt: "核对交付", environmentID: "env-mac")
        var otherDraft = firstDraft
        otherDraft.environmentID = "env-wsl"

        for error in [
            URLError(.networkConnectionLost) as Error,
            URLError(.timedOut),
            LifeDetail.failure(code: 503, body: Data("gateway outage".utf8), isT3Start: true),
            LifeDetail.failure(code: 403, body: Data(#"{"error":"forbidden"}"#.utf8), isT3Start: true),
            LifeDetail.failure(code: 404, body: Data(#"{"accepted":true}"#.utf8), isT3Start: true),
            LifeFailure.http(400, ""),
            LifeFailure.http(401, ""),
            LifeDetail.failure(code: 502, body: Data(#"{"accepted":0}"#.utf8), isT3Start: true),
            LifeDetail.failure(code: 502, body: Data(#"{"error":"uncertain_delivery"}"#.utf8), isT3Start: true),
        ] {
            var attempt = T3StartAttempt()
            let first = try XCTUnwrap(attempt.begin(firstDraft))
            attempt.recordFailure(error)
            attempt.recordFailure(LifeFailure.notConfigured)
            XCTAssertTrue(attempt.uncertain)
            XCTAssertNil(attempt.begin(otherDraft))
            let retryDraft = try XCTUnwrap(attempt.pendingDraft)
            let retryID = try XCTUnwrap(attempt.begin(retryDraft))
            XCTAssertEqual(retryID, first)
            XCTAssertEqual(retryDraft.payload(initialMessageID: retryID)["environment_id"] as? String, "env-mac")
            XCTAssertEqual(retryDraft.payload(initialMessageID: retryID)["initial_message_id"] as? String, first)
        }
    }

    func testWorkshopStartUnlocksOnlyAfterAConfirmedRejection() throws {
        let draft = T3StartDraft(project: "箱庭", prompt: "核对交付", environmentID: "env-mac")
        var changed = draft
        changed.environmentID = "env-wsl"
        let body = Data(#"{"error":"t3_start","accepted":false,"detail":"模型通道停用"}"#.utf8)

        for status in [400, 401, 403, 404, 502] {
            let rejection = LifeDetail.failure(code: status, body: body, isT3Start: true)
            var attempt = T3StartAttempt()
            let first = try XCTUnwrap(attempt.begin(draft))
            attempt.recordFailure(URLError(.timedOut))
            XCTAssertNil(attempt.begin(changed))
            attempt.recordFailure(rejection)
            XCTAssertFalse(attempt.uncertain)
            XCTAssertNil(attempt.pendingDraft)
            let redirected = try XCTUnwrap(attempt.begin(changed))
            XCTAssertEqual(attempt.begin(changed), redirected)
            XCTAssertNotEqual(redirected, first)
        }
    }

    func testQuickLookSameNameDoesNotOverwriteOrReuseAfterFailure() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: false)
        defer { try? FileManager.default.removeItem(at: root) }
        let first = try ChatDocumentPreview(data: Data("a".utf8), name: "同名研究.txt", mime: "text/plain", root: root)
        let second = try ChatDocumentPreview(data: Data("b".utf8), name: "同名研究.txt", mime: "text/plain", root: root)
        XCTAssertNotEqual(first.url, second.url)
        XCTAssertEqual(first.url.lastPathComponent, "同名研究.txt")
        XCTAssertThrowsError(try ChatDocumentPreview(data: Data(), name: String(repeating: "a", count: 300), mime: "text/plain", root: root))
        XCTAssertEqual(try Data(contentsOf: first.url), Data("a".utf8))
        XCTAssertEqual(try Data(contentsOf: second.url), Data("b".utf8))
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: root.path).count, 2)
        var pdf: ChatDocumentPreview? = try ChatDocumentPreview(data: Data(), name: "无后缀", mime: "application/pdf", root: root)
        let url = try XCTUnwrap(pdf?.url)
        XCTAssertEqual(url.pathExtension, "pdf")
        pdf = nil
        XCTAssertFalse(FileManager.default.fileExists(atPath: url.path))
        withExtendedLifetime((first, second)) {}
    }

    func testChatSSESequenceParsesStartNijikaDoneKeepaliveAndTitle() throws {
        let rawStream = """
        : keepalive

        id: 1
        event: start
        data: {"thread":{"id":42,"title":"","archived":false,"unread":false},"user":{"id":100,"role":"user","parts":[{"type":"text","text":"帮我看下今天的台面"}],"status":"done"},"assistant":{"id":101,"parent_id":100,"role":"assistant","parts":[],"status":"streaming"}}

        : keepalive

        id: 2
        event: nijika
        data: {"message_id":101,"said":"先查一下","status":"在翻今天的日程","text":"","steps":[{"label":"看日程","ok":true}],"steers":[],"screen":false}

        id: 3
        event: nijika
        data: {"message_id":101,"said":"","status":"","text":"下午三点有导师面谈","steps":[{"label":"看日程","ok":true}],"steers":["顺便看邮件"],"screen":false}

        id: 4
        event: done
        data: {"message":{"id":101,"parent_id":100,"role":"assistant","speaker":"nijika","parts":[{"type":"tool","label":"看日程","ok":true,"steps":[{"label":"看日程","ok":true}]},{"type":"steer","text":"顺便看邮件"},{"type":"text","text":"下午三点有导师面谈，信箱里没有新急件。"}],"status":"done"},"usage":{"in":320,"out":48}}

        id: 5
        event: title
        data: {"thread_id":42,"title":"下午面谈与信箱"}

        """

        let frames = try ChatSSEDecoder.parseAll(rawStream)
        XCTAssertEqual(frames.count, 5)

        guard case let .start(seq1, startPayload) = frames[0] else {
            return XCTFail("第 1 帧应为 start")
        }
        XCTAssertEqual(seq1, 1)
        XCTAssertEqual(startPayload.thread.id, 42)
        XCTAssertEqual(startPayload.assistant.id, 101)
        XCTAssertEqual(startPayload.user?.plainText, "帮我看下今天的台面")

        guard case let .nijika(seq2, snap1) = frames[1] else {
            return XCTFail("第 2 帧应为 nijika 状态帧")
        }
        XCTAssertEqual(seq2, 2)
        XCTAssertEqual(snap1.status, "在翻今天的日程")
        XCTAssertEqual(snap1.steps, [ChatStep(label: "看日程", ok: true)])
        XCTAssertEqual(snap1.text, "")

        guard case let .nijika(seq3, snap2) = frames[2] else {
            return XCTFail("第 3 帧应为 nijika 流式正文帧")
        }
        XCTAssertEqual(seq3, 3)
        XCTAssertEqual(snap2.text, "下午三点有导师面谈")
        XCTAssertEqual(snap2.steers, ["顺便看邮件"])

        guard case let .done(seq4, finalMsg) = frames[3] else {
            return XCTFail("第 4 帧应为 done")
        }
        XCTAssertEqual(seq4, 4)
        XCTAssertEqual(finalMsg.plainText, "下午三点有导师面谈，信箱里没有新急件。")
        XCTAssertEqual(finalMsg.toolLabel, "看日程")
        XCTAssertEqual(finalMsg.steers, ["顺便看邮件"])

        guard case let .title(seq5, tid, title) = frames[4] else {
            return XCTFail("第 5 帧应为 title")
        }
        XCTAssertEqual(seq5, 5)
        XCTAssertEqual(tid, 42)
        XCTAssertEqual(title, "下午面谈与信箱")
    }

    @MainActor
    func testKitSnapshotSentWithTextAndEditedObjectRestoredOnColdOpen() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [WidgetRefreshURLProtocol.self]
        let client = try LifeClient(server: "https://kit.test", key: "", sessionToken: "test",
                                    session: URLSession(configuration: config))
        let live = HakoniwaModel()
        live.client = client
        live.owner = true
        let opened = await live.openThread(42)
        XCTAssertTrue(opened)
        live.draft = "沿用这个选择"
        live.pendingScope = ChatScopeContext(area: "desk", object: "kit:board", label: "选项",
            kitSnapshot: Data(#"{"id":1,"slug":"board","version":1,"state":{"selected":"b"}}"#.utf8))
        await live.sendInThread()
        await live.streamTask?.value
        XCTAssertNil(live.error)
        let reopened = HakoniwaModel()
        reopened.owner = true
        reopened.client = client
        let restored = await reopened.openThread(42)
        XCTAssertTrue(restored)
        let slug = try XCTUnwrap(reopened.messages.last?.pageSlugs.first?.slug)
        let object = try await reopened.fetchSanctuaryDetail(slug: slug, markSeen: false)
        XCTAssertEqual(object.version, 2)
        XCTAssertTrue(object.isDeskKit)
        let raw = await reopened.sanctuaryKvGet(slug: slug, key: "kit_state")
        let state = try JSONDecoder().decode(DeskKitState.self, from: Data(try XCTUnwrap(raw).utf8))
        XCTAssertEqual(state.selected, "b")
    }

    @MainActor
    func testOpeningExistingKitInSanctuarySheetRendersNativeState() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [WidgetRefreshURLProtocol.self]
        let model = HakoniwaModel()
        model.owner = true
        model.client = try LifeClient(server: "https://kit.test", key: "", sessionToken: "test",
                                      session: URLSession(configuration: config))
        model.pendingScope = ChatScopeContext(area: "desk", object: "kit:board", label: "上次选择")
        let host = UIHostingController(rootView: SanctuaryRunnerSheet(slug: "board").environment(model))
        let scene = try XCTUnwrap(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
        let window = UIWindow(windowScene: scene)
        window.rootViewController = host
        window.makeKeyAndVisible()
        defer { window.isHidden = true }
        for _ in 0..<60 where model.pendingScope?.kitSnapshot == nil {
            try await Task.sleep(for: .milliseconds(50))
        }
        let data = try XCTUnwrap(model.pendingScope?.kitSnapshot)
        let snap = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        XCTAssertEqual(snap["version"] as? Int, 2)
        XCTAssertEqual((snap["state"] as? [String: Any])?["selected"] as? String, "b")
        func containsWebView(_ v: UIView) -> Bool { v is WKWebView || v.subviews.contains(where: containsWebView) }
        XCTAssertFalse(containsWebView(host.view))
        try await Task.sleep(for: .milliseconds(350))
        window.layoutIfNeeded()
        let image = UIGraphicsImageRenderer(bounds: window.bounds).image { _ in
            window.drawHierarchy(in: window.bounds, afterScreenUpdates: true)
        }
        let screenshot = XCTAttachment(image: image)
        screenshot.name = "Native kit in creation sheet"
        screenshot.lifetime = .keepAlways
        add(screenshot)
    }

    @MainActor
    func testRestoreSandboxSelectionFromBrowser() async throws {
        guard let port = ProcessInfo.processInfo.environment["KIT_TEST_PORT"] else { throw XCTSkip("需要共同测试服务") }
        let model = HakoniwaModel()
        model.owner = true
        model.client = try LifeClient(server: "http://127.0.0.1:\(port)", key: "", sessionToken: nil)
        let detail = try await model.fetchSanctuaryDetail(slug: "price-a", markSeen: false)
        XCTAssertNotNil(detail.readerScript)
        model.openChatWork(detail)
        try await model.saveChatWork(detail, heart: true, area: "economy")
        let saved = try await model.savedChatWorks()
        XCTAssertEqual(saved.first(where: { $0.id == detail.id })?.shelfArea, "economy")
        let old = try await model.fetchSanctuaryDetail(slug: "price-b", previous: true)
        XCTAssertEqual(old.version, 1)
        XCTAssertNil(old.readerScript)
        model.openChatWork(old)
        XCTAssertEqual(model.workingCreation?.slug, "price-a")
        model.closeChatWork()
        let scene = try XCTUnwrap(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
        let window = UIWindow(windowScene: scene)
        window.rootViewController = UIHostingController(rootView: SanctuaryRunnerSheet(slug: detail.slug).environment(model))
        window.makeKeyAndVisible()
        defer { window.isHidden = true }
        func web(_ v: UIView) -> WKWebView? {
            if let w = v as? WKWebView { return w }
            return v.subviews.lazy.compactMap { web($0) }.first
        }
        var loaded: WKWebView?
        for _ in 0..<100 {
            if let w = web(window), let n = try? await w.evaluateJavaScript("document.getElementById('people')?.value"), n as? String == "9" {
                loaded = w
                break
            }
            try await Task.sleep(for: .milliseconds(50))
        }
        let w = try XCTUnwrap(loaded)
        // Exercise the same native message path as custom app controls, without simulating a physical touch.
        let command = "window.webkit.messageHandlers.hakoniwaBridge.postMessage({type:'kv.set',key:'chat_controls',value:JSON.stringify({id:\(detail.id),slug:'price-a',version:1,controls:{people:10}})});true"
        _ = try await w.evaluateJavaScript(command)
        for _ in 0..<80 where model.pendingScope?.kitSnapshot == nil { try await Task.sleep(for:.milliseconds(25)) }
        let snap = try XCTUnwrap(model.pendingScope?.kitSnapshot)
        let value = try XCTUnwrap(JSONSerialization.jsonObject(with:snap) as? [String:Any])
        XCTAssertEqual(value["slug"] as? String, "price-a")
        XCTAssertEqual((value["state"] as? [String:Int])?["people"], 10)
        for _ in 0..<50 {
            if let raw = await model.sanctuaryKvGet(slug:detail.slug,key:"chat_controls"),
               let obj = try JSONSerialization.jsonObject(with:Data(raw.utf8)) as? [String:Any],
               (obj["controls"] as? [String:Int])?["people"] == 10 { return }
            try await Task.sleep(for:.milliseconds(40))
        }
        XCTFail("原生端的变更未保存")
    }

    @MainActor
    func testResumeBrowserKitAgainstSharedLoopbackServer() async throws {
        let env = ProcessInfo.processInfo.environment
        let port = try XCTUnwrap(Int(env["KIT_TEST_PORT"] ?? "0"))
        try XCTSkipIf(port == 0, "仅在同一数据库的 Web/iOS 联调中运行")
        let tid = try XCTUnwrap(Int(env["KIT_TEST_THREAD"] ?? ""))
        let model = HakoniwaModel()
        model.owner = true
        model.client = try LifeClient(server: "http://127.0.0.1:\(port)", key: "", sessionToken: nil)
        let opened = await model.openThread(tid)
        XCTAssertTrue(opened)
        let slug = try XCTUnwrap(model.messages.last?.pageSlugs.first?.slug)
        let object = try await model.fetchSanctuaryDetail(slug: slug, markSeen: false)
        XCTAssertEqual(object.version, 2)
        XCTAssertTrue(object.isDeskKit)
        let raw = await model.sanctuaryKvGet(slug: slug, key: "kit_state")
        let state = try JSONDecoder().decode(DeskKitState.self, from: Data(try XCTUnwrap(raw).utf8))
        XCTAssertEqual(state.checked?["read"], true)
        let saved = await model.sanctuaryKvSet(slug: slug, key: "kit_state", value: #"{"checked":{"read":false}}"#)
        XCTAssertTrue(saved)
    }

    @MainActor
    func testWidgetRemainsDisabledUntilThreadRefreshSucceeds() async throws {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [WidgetRefreshURLProtocol.self]
        let session = URLSession(configuration: configuration)
        let online = try LifeClient(server: "http://localhost", key: "", sessionToken: "test", session: session)
        let offline = try LifeClient(server: "http://127.0.0.1", key: "", sessionToken: "test", session: session)
        let model = HakoniwaModel()
        model.owner = true
        model.client = online
        let loaded = await model.openThread(42)
        XCTAssertTrue(loaded)
        XCTAssertEqual(model.messages.first?.parts.first?.state, "open")

        model.client = offline
        model.submitChatWidget(messageID: 100, widgetID: "widget-1", body: ["value": "a"])
        await model.streamTask?.value
        XCTAssertFalse(model.running)
        XCTAssertEqual(model.submittingWidgetID, "100:widget-1")
        XCTAssertEqual(model.error, "暂时无法核对提交结果，请刷新对话或到工坊查看")

        model.client = online
        let refreshed = await model.openThread(42)
        XCTAssertTrue(refreshed)
        XCTAssertNil(model.submittingWidgetID)
        XCTAssertEqual(model.messages.first?.parts.first?.state, "open")
    }

    @MainActor
    func testDeferOnPhoneFiltersLocallyIsolatesByVersionAndNeverCallsServerHide() throws {
        let suiteName = "org.hakoniwa.hibi.tests.defer.\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suiteName)!
        defer { defaults.removePersistentDomain(forName: suiteName) }

        let store = PhoneDeskDeferStore(defaults: defaults)
        let model = HakoniwaModel(deferStore: store) // 未连接 LifeClient：若误发网络请求会报错

        let deskV7 = try LifeJSON.decode(SpaceDeskSnapshot.self, from: Data("""
        {
          "ok": true,
          "version": 7,
          "reason_note": "今晚只把立牌寄掉就行",
          "curated_by": "nijika",
          "reason_hidden": false,
          "awaiting_handoffs": [{"id": 88, "deliverable_id": 88, "title": "修歌词动效", "files_count": 2}],
          "manifest": {
            "lead_compass": {"id": "lead-1", "title": "寄出立牌包裹", "why_now": "便利店今晚截单"},
            "curated_cards": [
              {"id": "card-a", "title": "核对煤炉库存", "summary": "两件待补"},
              {"id": "card-b", "title": "早稻田报告草稿", "summary": "周五前定稿"}
            ]
          }
        }
        """.utf8))

        model.spaceDesk = deskV7
        XCTAssertEqual(model.visibleLeadCompass?.id, "lead-1")
        XCTAssertEqual(model.visibleCuratedCards.map(\.id), ["card-a", "card-b"])
        XCTAssertEqual(model.visibleHandoffs.map(\.deliverableId), [88])

        // 点「留回电脑看」收起 card-a 与交付 88：仅写本地 UserDefaults，不触发网络错误
        model.deferCardOnPhone("card-a")
        model.deferCardOnPhone("ws:88")
        XCTAssertNil(model.error)
        XCTAssertEqual(Set(defaults.stringArray(forKey: "desk.deferredOnPhone") ?? []), ["7:card-a", "7:ws:88"])
        XCTAssertEqual(model.visibleCuratedCards.map(\.id), ["card-b"])
        XCTAssertEqual(model.visibleLeadCompass?.id, "lead-1")
        XCTAssertTrue(model.visibleHandoffs.isEmpty)

        // 服务端 desk.version 升级到 8 后，新版本同名卡片自动释放，不再被旧版本记录误杀
        var deskV8 = deskV7
        deskV8.version = 8
        model.spaceDesk = deskV8
        XCTAssertEqual(model.visibleCuratedCards.map(\.id), ["card-a", "card-b"])
        XCTAssertEqual(model.visibleHandoffs.map(\.deliverableId), [88])
    }

    func testSpaceDeskAndDecideRealPayloadsDecode() throws {
        let systemDesk = try LifeJSON.decode(SpaceDeskSnapshot.self, from: Data("""
        {
          "version": 1,
          "reason_note": "系统合成默认说明",
          "curated_by": "system",
          "reason_hidden": false,
          "awaiting_handoffs": [],
          "manifest": {
            "lead_compass": {"id": "empty", "title": "现在没有等你定的事"},
            "curated_cards": []
          }
        }
        """.utf8))
        XCTAssertNil(systemDesk.visibleReasonNote, "curated_by == system 时不展示 reason_note")
        XCTAssertTrue(systemDesk.manifest.leadCompass?.isPlaceholder == true)

        let hiddenReasonDesk = try LifeJSON.decode(SpaceDeskSnapshot.self, from: Data("""
        {
          "version": 5,
          "reason_note": "虹夏留的一句话",
          "curated_by": "nijika",
          "reason_hidden": true,
          "manifest": {"curated_cards": []}
        }
        """.utf8))
        XCTAssertNil(hiddenReasonDesk.visibleReasonNote, "reason_hidden == true 时不展示 reason_note")

        let decide = try LifeJSON.decode(SpaceDecideSnapshot.self, from: Data("""
        {
          "sampled_at": "2026-11-19T07:00:00+09:00",
          "pending": [
            {
              "id": 9001,
              "key": "diary:dup",
              "kind": "整理",
              "title": "两篇重复的日记，建议留完整那篇",
              "did": "比对过了",
              "options": [{"label": "留完整那篇", "does": "accept", "recommended": true}],
              "action": {"type": "none"}
            },
            {
              "id": 9002,
              "key": "ask:prof",
              "kind": "叩问",
              "title": "导师问周四下午能不能见面",
              "options": ["能，三点见", "这周不行"],
              "action": {"type": "inquire"}
            }
          ],
          "cards": [
            {"id": 134, "kind": "ask", "state": "open", "title": "画图服务还没开", "options": ["已打开，继续画", "先不做"], "recommend": 0}
          ],
          "drafts": [
            {"id": 77, "subject": "周四面谈的时间", "to": ["老师 <sensei@example.com>"], "cc": [], "why": "答复面谈", "body": "先生\\n15時でお願いします。"}
          ]
        }
        """.utf8))
        XCTAssertEqual(decide.pending.count, 2)
        XCTAssertFalse(decide.pending[0].isQuestion)
        XCTAssertTrue(decide.pending[1].isQuestion)
        XCTAssertEqual(decide.pending[1].options?.first?.label, "能，三点见")
        XCTAssertEqual(decide.cards.first?.id, 134)
        XCTAssertEqual(decide.drafts.first?.id, 77)
    }

    @MainActor
    func testArchiveSearchPreservesTimeTiesAndQueryBoundaries() throws {
        let cursor = ChatThreadSummary(id: 44, updatedAt: "2026-11-30T20:31:27.123456+00:00")
        let path = HakoniwaModel.threadListPath(query: "  档案C++&99  ", archived: true, after: cursor)
        let items = try XCTUnwrap(URLComponents(string: path)?.queryItems)
        XCTAssertEqual(items.first { $0.name == "q" }?.value, "档案C++&99")
        XCTAssertEqual(items.first { $0.name == "before" }?.value, cursor.updatedAt)
        XCTAssertEqual(items.first { $0.name == "before_id" }?.value, "44")
        XCTAssertFalse(path.contains("+"))
        let plain = HakoniwaModel.threadListPath(query: "旧事", archived: false)
        XCTAssertFalse(plain.contains("archived"))
        XCTAssertFalse(plain.contains("before"))
        XCTAssertFalse(HakoniwaModel.threadListPath(query: "", archived: true).contains("q="))
    }

    @MainActor
    func testChatAttachmentsRecheckBeforeReusingImageOrFile() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AttachmentCheckProtocol.self]
        let session = URLSession(configuration: config)
        defer { session.invalidateAndCancel() }
        let model = HakoniwaModel()
        model.owner = true
        let client = try LifeClient(server: "https://fixture.test", key: "", sessionToken: "ok", session: session)
        model.client = client
        for path in ["/api/chat/files/photo", "/api/atelier/images/8/image?thumb=1"] {
            client.sessionToken = "ok"
            let warm = await model.loadAnyOwnImage(path)
            model.seedCachedOwnImage(try XCTUnwrap(warm), forPath: path)
            for token in ["expired", "missing"] {
                client.sessionToken = token
                let stale = await model.loadAnyOwnImage(path)
                XCTAssertNil(stale)
                let file = await model.fetchOwnMedia("api/chat/files/doc")
                XCTAssertNil(file)
            }
            client.sessionToken = "ok"
            let fresh = await model.loadAnyOwnImage(path)
            XCTAssertNotNil(fresh)
        }
    }

    func testMutatingRequestsWithSessionCookieAlwaysIncludeOriginHeader() throws {
        let client = try LifeClient(server: "https://hakoniwa.example.com/", key: "", sessionToken: "tok_abc")
        for method in ["POST", "PATCH", "DELETE"] {
            let req = try client.buildRequest("api/chat/threads/1", method: method, body: Data("{}".utf8), owner: true)
            XCTAssertEqual(req.value(forHTTPHeaderField: "Origin"), "https://hakoniwa.example.com")
            XCTAssertEqual(req.value(forHTTPHeaderField: "Cookie"), "hk_session=tok_abc")
        }
        let uploadReq = try client.buildRequest("api/chat/files?name=photo.jpg", method: "POST", body: Data([0xFF, 0xD8]), owner: true, contentType: "application/octet-stream")
        XCTAssertEqual(uploadReq.value(forHTTPHeaderField: "Origin"), "https://hakoniwa.example.com")
        XCTAssertEqual(uploadReq.value(forHTTPHeaderField: "Content-Type"), "application/octet-stream")
    }
}

extension SpaceChatAndDeskTests {
    @MainActor
    func testNativeArtworkExportUsesFreshOriginalBytesAndNotThePreview() async throws {
        let original = Data([0xff, 0xd8, 0xff, 0xe0, 0x13, 0xff, 0xd9])
        let preview = Data([0x89, 0x50, 0x4e, 0x47])
        let path = "/api/atelier/images/1803/image"
        var didUsePreview = false
        var paths: [String] = []
        let fetch: (String) async -> (data: Data, mime: String)? = {
            paths.append($0)
            return paths.count == 1 ? (original, "image/jpeg") : nil
        }
        let local: () -> (data: Data, mime: String)? = {
            didUsePreview = true
            return (preview, "image/png")
        }

        let exact = await HakoniwaImageOriginal.load(sourcePath: path, local: local, fetch: fetch)
        XCTAssertEqual(exact?.data, original)
        XCTAssertTrue(["jpg", "jpeg"].contains(exact?.fileExtension ?? ""))
        let revoked = await HakoniwaImageOriginal.load(sourcePath: path, local: local, fetch: fetch)
        XCTAssertNil(revoked)
        XCTAssertEqual(paths, [path, path])
        XCTAssertFalse(didUsePreview)
        let unsupported = await HakoniwaImageOriginal.load(sourcePath: path, local: local, fetch: { _ in
            (Data([0]), "application/json")
        })
        XCTAssertNil(unsupported)
        XCTAssertFalse(didUsePreview)

        let embedded = await HakoniwaImageOriginal.load(
            sourcePath: "data:image/gif;base64,\(preview.base64EncodedString())", local: local, fetch: fetch
        )
        XCTAssertEqual(embedded?.data, preview)
        XCTAssertEqual(embedded?.fileExtension, "gif")
        XCTAssertFalse(didUsePreview)

        let unprotected = await HakoniwaImageOriginal.load(sourcePath: nil, local: local, fetch: fetch)
        XCTAssertEqual(unprotected?.data, preview)
        XCTAssertTrue(didUsePreview)
        XCTAssertEqual(paths, [path, path])
    }

    func testLateReceiptUsesExplicitOriginalInsteadOfParentOrQuoteText() throws {
        func target(_ id: String) throws -> Int? {
            let data = Data(#"{"id":309,"parent_id":308,"role":"assistant","parts":[{"type":"reply_to","message_id":\#(id),"text":"同名原话"}]}"#.utf8)
            return try LifeJSON.decode(ChatMessage.self, from: data).originalRequestID
        }
        XCTAssertEqual(try target("23"), 23)
        XCTAssertEqual(try target("29"), 29)
        XCTAssertNil(try target("309"))
        XCTAssertNil(try target("0"))
        XCTAssertNil(try target(#""不是编号""#))
    }

    func testMixedQuestionnaireCollectsAllAnswersBeforeSubmitting() throws {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "MixedQuestionnaire", withExtension: "json"))
        let data = try Data(contentsOf: url)
        struct Sample: Decodable { var card: ChatPart }
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        let card = try decoder.decode(Sample.self, from: data).card
        XCTAssertEqual(card.widgetQuestions.count, 2)
        let questions = card.widgetQuestions
        guard questions.count == 2 else { return }
        var draft = ChatQuestionAnswers()
        draft.select("web", for: questions[0])
        XCTAssertNil(draft.body(for: card))
        draft.select("queue", for: questions[1])
        draft.select("isolation", for: questions[1])
        draft.select("ios", for: questions[0])
        let fixture = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? NSDictionary)
        let expected = try XCTUnwrap(fixture["submission"] as? NSDictionary)
        let actual = try XCTUnwrap(draft.body(for: card))
        XCTAssertEqual(actual as NSDictionary, expected)
    }
}

private final class AttachmentCheckProtocol: URLProtocol {
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        XCTAssertEqual(request.httpMethod, "GET")
        XCTAssertEqual(request.cachePolicy, .reloadIgnoringLocalCacheData)
        XCTAssertEqual(request.value(forHTTPHeaderField: "Cache-Control"), "no-cache")
        let cookie = request.value(forHTTPHeaderField: "Cookie")
        let code = cookie == "hk_session=ok" ? 200 : cookie == "hk_session=missing" ? 404 : 401
        let response = HTTPURLResponse(url: request.url!, statusCode: code, httpVersion: nil,
                                      headerFields: ["Content-Type": "image/png"])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        if code == 200 {
            client?.urlProtocol(self, didLoad: Data(base64Encoded: "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")!)
        }
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}

private final class WidgetRefreshURLProtocol: URLProtocol {
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        if let url = request.url, url.host == "kit.test" {
            let message = #"{"id":102,"role":"assistant","status":"done","parts":[{"type":"page","slug":"board"}]}"#
            let result: String
            switch url.path {
            case "/api/map/home-ref":
                result = #"{"available":true,"label":"家附近","estimated":true,"lat":35.6821,"lon":139.763}"#
            case "/api/chat/threads/42":
                result = #"{"thread":{"id":42,"title":"Lab"},"messages":["# + message + "]}"
            case "/api/chat/threads/42/messages":
                var data = request.httpBody
                if data == nil, let stream = request.httpBodyStream {
                    stream.open()
                    defer { stream.close() }
                    var bytes = [UInt8](repeating: 0, count: 1024)
                    var body = Data()
                    var n = stream.read(&bytes, maxLength: bytes.count)
                    while n > 0 {
                        body.append(contentsOf: bytes.prefix(n))
                        n = stream.read(&bytes, maxLength: bytes.count)
                    }
                    data = body
                }
                let body = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
                XCTAssertEqual(body?["text"] as? String, "沿用这个选择")
                let snapshot = body?["kit_snapshot"] as? [String: Any]
                XCTAssertEqual(snapshot?["version"] as? Int, 1)
                XCTAssertEqual((snapshot?["state"] as? [String: String])?["selected"], "b")
                result = "event: done\ndata: {\"seq\":1,\"message\":" + message + "}\n\n"
            case "/api/sanctuary/creations/7/heart":
                result = #"{"id":7,"slug":"swing","title":"第二下","version":2,"user_heart":1,"shelf_area":"music"}"#
            case "/api/sanctuary/creations":
                result = #"[{"id":7,"slug":"swing","title":"第二下","version":2,"user_heart":1,"shelf_area":"music"}]"#
            case "/api/sanctuary/creations/swing":
                if url.query == "preview=previous" {
                    result = #"{"id":7,"slug":"swing","title":"旧版","version":1,"code_html":"<p>旧版</p>","preview":true}"#
                    break
                }
                let html = """
                <button class="hk-primary" onclick="choose()">试一下</button> <output id="ms">0</output> 毫秒
                <script>function choose(){ms.value=150;webkit.messageHandlers.hakoniwaBridge.postMessage({
                type:'kv.set',key:'chat_controls',value:JSON.stringify({id:7,slug:'swing',version:2,controls:{delayMs:150}})})}</script>
                """
                let data = try! JSONSerialization.data(withJSONObject: ["id": 7, "slug": "swing", "title": "第二下",
                     "version": 2, "placement": "library", "code_html": html, "reader_script": "<script></script>"])
                result = String(decoding: data, as: UTF8.self)
            case "/api/sanctuary/creations/swing/kv/chat_controls":
                result = #"{"ok":true}"#
            case "/api/sanctuary/creations/board":
                result = #"{"id":1,"slug":"board","version":2,"placement":"desk","code_html":"<!-- desk-kit:compare -->","widget_type":"compare","widget_spec":{"title":"新版","options":[{"id":"b","title":"已选择"}]}}"#
            case "/api/sanctuary/creations/board/kv/kit_state":
                result = #"{"value":"{\"selected\":\"b\"}"}"#
            default:
                client?.urlProtocol(self, didFailWithError: URLError(.unsupportedURL))
                return
            }
            client?.urlProtocol(self, didReceive: HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: Data(result.utf8))
            client?.urlProtocolDidFinishLoading(self)
            return
        }
        guard let url = request.url, url.host == "localhost", url.path == "/api/chat/threads/42" else {
            client?.urlProtocol(self, didFailWithError: URLError(.notConnectedToInternet))
            return
        }
        let response = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!
        let data = Data("""
        {"thread":{"id":42,"title":"Work"},"messages":[{"id":100,"role":"assistant","status":"done",
        "parts":[{"type":"widget","id":"widget-1","state":"open","prompt":"Choose","options":[]}]}]}
        """.utf8)
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: data)
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}
