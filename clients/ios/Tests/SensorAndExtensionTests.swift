import Network
import XCTest
@testable import Hibi

final class SensorAndExtensionTests: XCTestCase {
    private let tokyoTZ = TimeZone(identifier: "Asia/Tokyo")!

    private func date(_ iso: String) -> Date {
        ISO8601DateFormatter().date(from: iso)!
    }

    private func tempDir() -> URL {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("hibi-ext-\(UUID().uuidString)")
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }

    private func isolatedDefaults() -> UserDefaults {
        let suite = "org.hakoniwa.hibi.test.\(UUID().uuidString)"
        let ud = UserDefaults(suiteName: suite)!
        ud.removePersistentDomain(forName: suite)
        return ud
    }

    // MARK: - 1. PhotoSync 元数据映射与后端 photos 契约

    func testPhotoSyncMetadataMappingAndBatchEnvelope() throws {
        let t1 = date("2026-11-18T05:30:00Z")
        let t2 = date("2026-11-18T06:15:20Z")
        let photo = PhotoAssetDescriptor(
            localIdentifier: "A1B2C3D4-0001/L0/001",
            creationDate: t1,
            modificationDate: t1.addingTimeInterval(10),
            addedDate: t1.addingTimeInterval(5),
            isVideo: false,
            isLivePhoto: true,
            latitude: 35.70902,
            longitude: 139.71953,
            isFavorite: true,
            duration: 2.8,
            pixelWidth: 4032,
            pixelHeight: 3024,
            uti: "public.heic"
        )
        let video = PhotoAssetDescriptor(
            localIdentifier: "E5F6G7H8-0002/L0/001",
            creationDate: t2,
            modificationDate: nil,
            addedDate: nil,
            isVideo: true,
            isLivePhoto: false,
            latitude: nil,
            longitude: nil,
            isFavorite: false,
            duration: 14.376,
            pixelWidth: 1920,
            pixelHeight: 1080,
            uti: "com.apple.quicktime-movie"
        )

        let envelopes = PhotoSync.makeEnvelopes(from: [photo, video], batchSize: 150, tz: tokyoTZ)
        XCTAssertEqual(envelopes.count, 1)
        let env = envelopes[0]
        XCTAssertEqual(env.source, "iphone")
        XCTAssertEqual(env.kind, "photos")
        XCTAssertEqual(env.urgency, "quiet")
        XCTAssertEqual(env.external_id, "photos:E5F6G7H8-0002/L0/001:2")
        XCTAssertEqual(env.payload.library, "iphone")
        XCTAssertEqual(env.payload.items.count, 2)

        let rawJSON = try JSONEncoder().encode(env)
        let root = try XCTUnwrap(JSONSerialization.jsonObject(with: rawJSON) as? [String: Any])
        let payload = try XCTUnwrap(root["payload"] as? [String: Any])
        let items = try XCTUnwrap(payload["items"] as? [[String: Any]])
        XCTAssertEqual(items[0]["uuid"] as? String, "A1B2C3D4-0001/L0/001")
        XCTAssertEqual(items[0]["taken_at"] as? String, "2026-11-18T14:30:00+09:00")
        XCTAssertEqual(items[0]["tz_offset"] as? Int, 32400)
        XCTAssertEqual(items[0]["kind"] as? String, "photo")
        XCTAssertEqual(items[0]["live"] as? Bool, true)
        XCTAssertEqual(items[0]["favorite"] as? Bool, true)
        XCTAssertEqual(items[0]["duration"] as? Double, 0.0)
        XCTAssertEqual(items[0]["width"] as? Int, 4032)
        XCTAssertEqual(items[0]["height"] as? Int, 3024)
        XCTAssertEqual(items[0]["uti"] as? String, "public.heic")

        XCTAssertEqual(items[1]["kind"] as? String, "video")
        XCTAssertEqual(items[1]["duration"] as? Double, 14.38)
        XCTAssertNil(items[1]["lat"])

        // 验证超过单批上限时自动切批（每批 ≤ 150）
        let many = (0..<165).map { idx in
            var copy = photo
            copy.localIdentifier = "ASSET-\(idx)"
            return copy
        }
        let split = PhotoSync.makeEnvelopes(from: many, batchSize: 150, tz: tokyoTZ)
        XCTAssertEqual(split.map { $0.payload.items.count }, [150, 15])
        XCTAssertEqual(split[1].external_id, "photos:ASSET-164:15")
    }

    // MARK: - 2. CalendarReminderSync 指纹哈希幂等去重

    func testCalendarAndReminderFingerprintIdempotency() async throws {
        let ud = isolatedDefaults()
        let evA = CalendarEventDTO(
            id: "ev-1", title: "研究室ゼミ", calendar: "早稻田",
            start_at: "2026-11-19T15:00:00+09:00", end_at: "2026-11-19T17:00:00+09:00",
            all_day: false, location: "63号館", notes: "準備スライド"
        )
        let evB = CalendarEventDTO(
            id: "ev-2", title: "交房租", calendar: "个人",
            start_at: "2026-11-25T00:00:00+09:00", end_at: "2026-11-26T00:00:00+09:00",
            all_day: true, location: nil, notes: nil
        )
        let rem1 = ReminderItemDTO(
            id: "rem-1", title: "回复导师邮件", list: "待办",
            due_at: "2026-11-19T20:00:00+09:00", completed: false, completed_at: nil, priority: 1
        )

        // 乱序输入指纹也必须完全相同
        XCTAssertEqual(
            CalendarReminderSync.fingerprint(events: [evA, evB]),
            CalendarReminderSync.fingerprint(events: [evB, evA])
        )

        var sentEvents: [CalendarEventsIngest] = []
        var sentReminders: [RemindersIngest] = []

        // 第一次推送：双双发出
        let first = try await CalendarReminderSync.pushIfChanged(
            events: [evB, evA],
            reminders: [rem1],
            defaults: ud,
            sendEvents: { sentEvents.append($0) },
            sendReminders: { sentReminders.append($0) }
        )
        XCTAssertTrue(first.pushedEvents)
        XCTAssertTrue(first.pushedReminders)
        XCTAssertEqual(sentEvents.count, 1)
        XCTAssertEqual(sentEvents[0].source, "iphone")
        XCTAssertEqual(sentEvents[0].kind, "calendar_events")
        XCTAssertEqual(sentReminders[0].kind, "reminders")

        // 第二次相同内容（哪怕顺序颠倒）：幂等跳过，0 次网络发送
        let second = try await CalendarReminderSync.pushIfChanged(
            events: [evA, evB],
            reminders: [rem1],
            defaults: ud,
            sendEvents: { sentEvents.append($0) },
            sendReminders: { sentReminders.append($0) }
        )
        XCTAssertFalse(second.pushedEvents)
        XCTAssertFalse(second.pushedReminders)
        XCTAssertEqual(sentEvents.count, 1)
        XCTAssertEqual(sentReminders.count, 1)

        // 第三次提醒事项变为已完成：仅触发 reminders 上传，日历继续跳过
        let remDone = ReminderItemDTO(
            id: "rem-1", title: "回复导师邮件", list: "待办",
            due_at: "2026-11-19T20:00:00+09:00", completed: true, completed_at: "2026-11-19T18:10:00+09:00", priority: 1
        )
        let third = try await CalendarReminderSync.pushIfChanged(
            events: [evA, evB],
            reminders: [remDone],
            defaults: ud,
            sendEvents: { sentEvents.append($0) },
            sendReminders: { sentReminders.append($0) }
        )
        XCTAssertFalse(third.pushedEvents)
        XCTAssertTrue(third.pushedReminders)
        XCTAssertEqual(sentReminders.count, 2)
        XCTAssertEqual(sentReminders[0].payload.snapshot_seq, 1)
        XCTAssertEqual(sentReminders[1].payload.snapshot_seq, 2)
        XCTAssertEqual(sentReminders[1].payload.total, 1)
        XCTAssertFalse(sentReminders[1].payload.truncated)

        // 第四次 A -> B -> A 恢复回未完成：必须递增 snapshot_seq 并生成全新 external_id，绝不能被旧哈希吞掉！
        let fourth = try await CalendarReminderSync.pushIfChanged(
            events: [evA, evB],
            reminders: [rem1],
            defaults: ud,
            sendEvents: { sentEvents.append($0) },
            sendReminders: { sentReminders.append($0) }
        )
        XCTAssertTrue(fourth.pushedReminders)
        XCTAssertEqual(sentReminders.count, 3)
        XCTAssertEqual(sentReminders[2].payload.snapshot_seq, 3)
        XCTAssertNotEqual(sentReminders[2].external_id, sentReminders[0].external_id)
    }

    // MARK: - 2b. ReceiptWhiteboardOCR 端侧结构化解析与零原图字节保证

    func testReceiptAndWhiteboardOCRExtractionHasZeroImageBytes() throws {
        let taken = date("2026-11-26T05:10:00Z")
        let receipt = try XCTUnwrap(ReceiptWhiteboardOCR.extractStructuredNote(
            from: ["セブン-イレブン 西早稲田店", "おにぎり 160", "コーヒー 140", "合計 ¥300"],
            confidence: 0.94,
            assetID: "ASSET-RCP-1",
            takenAt: taken,
            tz: tokyoTZ
        ))
        XCTAssertEqual(receipt.source, "iphone")
        XCTAssertEqual(receipt.kind, "photo_ocr")
        XCTAssertEqual(receipt.payload.note_kind, "receipt")
        XCTAssertEqual(receipt.payload.amount, 300)
        XCTAssertEqual(receipt.payload.currency, "JPY")
        XCTAssertEqual(receipt.payload.merchant, "セブン-イレブン 西早稲田店")

        // 验证序列化后的 JSON 绝不含原图字节/base64 键
        let raw = try JSONEncoder().encode(receipt)
        let text = String(decoding: raw, as: UTF8.self)
        XCTAssertFalse(text.contains("image_base64"))
        XCTAssertFalse(text.contains("image_bytes"))
        XCTAssertFalse(text.contains("thumbnail"))

        // 白板多行文字识别为 whiteboard
        let board = try XCTUnwrap(ReceiptWhiteboardOCR.extractStructuredNote(
            from: ["及川研 ゼミメモ", "1. 実験データの前処理を見直す", "2. 来週火曜までにスライド提出", "3. 比較ベースラインを追加"],
            confidence: 0.89,
            assetID: "ASSET-WB-1",
            takenAt: taken,
            tz: tokyoTZ
        ))
        XCTAssertEqual(board.payload.note_kind, "whiteboard")

        // 休闲风景图（无小票线索且少于 4 行）直接跳过
        XCTAssertNil(ReceiptWhiteboardOCR.extractStructuredNote(
            from: ["CAFE"],
            confidence: 0.9,
            assetID: "ASSET-SKIP-1",
            takenAt: taken,
            tz: tokyoTZ
        ))
    }

    // MARK: - 3. 网络状态分类 + SharedSpaceBridge App Group 读写与 URL 路由

    func testNetworkStateClassificationAndSharedBridgeRoutes() {
        XCTAssertEqual(
            DeviceSignalLogger.classifyNetworkPath(status: .satisfied, usesWifi: true, usesCellular: false, usesWired: false, isConstrained: false, isExpensive: false).state,
            "wifi"
        )
        XCTAssertEqual(
            DeviceSignalLogger.classifyNetworkPath(status: .satisfied, usesWifi: false, usesCellular: true, usesWired: false, isConstrained: true, isExpensive: true).state,
            "cellular"
        )
        XCTAssertEqual(
            DeviceSignalLogger.classifyNetworkPath(status: .unsatisfied, usesWifi: false, usesCellular: false, usesWired: false, isConstrained: false, isExpensive: false).state,
            "offline"
        )

        let bridge = SharedSpaceBridge(containerURL: tempDir(), defaults: isolatedDefaults())
        bridge.saveCredentials(server: "https://hakoniwa.example.com ", apiKey: " hk_test_123 ", sessionToken: " sess_abc ")
        let loaded = bridge.loadCredentials()
        XCTAssertEqual(loaded?.server, "https://hakoniwa.example.com")
        XCTAssertEqual(loaded?.apiKey, "hk_test_123")
        XCTAssertEqual(loaded?.sessionToken, "sess_abc")

        let snap = SharedDeskWidgetSnapshot(
            reasonNote: "早点休息，明天上午有课。",
            pendingCount: 3,
            nextScheduleTitle: "高级软件工程",
            nextScheduleStartAt: "2026-11-19T10:40:00+09:00",
            nextScheduleEndAt: nil, nextScheduleAllDay: false, calendarNote: nil,
            nextScheduleLocation: "西早稻田",
            herLine: "在线",
            updatedAt: date("2026-11-18T22:00:00Z")
        )
        XCTAssertTrue(bridge.saveDeskSnapshot(snap, reloadWidgets: false))
        XCTAssertFalse(bridge.saveDeskSnapshot(snap, reloadWidgets: false))
        XCTAssertEqual(bridge.loadDeskSnapshot(), snap)

        XCTAssertEqual(SharedSpaceBridge.parseRoute(from: URL(string: "hakoniwa://desk")!), .desk)
        XCTAssertEqual(SharedSpaceBridge.parseRoute(from: URL(string: "hakoniwa://chat")!), .chat)
        XCTAssertEqual(SharedSpaceBridge.parseRoute(from: URL(string: "HAKONIWA:///chat")!), .chat)
        XCTAssertNil(SharedSpaceBridge.parseRoute(from: URL(string: "hakoniwa://music")!))
        XCTAssertNil(SharedSpaceBridge.parseRoute(from: URL(string: "https://hakoniwa.example.com/desk")!))
        XCTAssertNil(SharedSpaceBridge.parseRoute(from: URL(string: "hakoniwa://unknown")!))
    }

    // MARK: - 4. Share Extension 优先走对话气泡、401/无会话自动降级 ingest

    func testQuickShareChatDeliveryAndIngestFallback() async throws {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.protocolClasses = [MockShareURLProtocol.self]
        let session = URLSession(configuration: cfg)
        let service = SharedQuickShareService(session: session)

        // 场景 A：有有效 sessionToken -> 传图 /api/chat/files + /api/chat/bubble 读到 start 即成功返回
        var hitPathsA: [String] = []
        MockShareURLProtocol.handler = { req in
            let path = req.url?.path ?? ""
            hitPathsA.append(path)
            if path == "/api/chat/files" {
                let data = Data(#"{"file":{"id":"f_99","name":"share.jpg","mime":"image/jpeg","size":12,"kind":"image"}}"#.utf8)
                return (HTTPURLResponse(url: req.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, data)
            }
            let sse = Data("id: 1\nevent: start\ndata: {\"thread\":{\"id\":7}}\n\n".utf8)
            return (HTTPURLResponse(url: req.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, sse)
        }
        let draftA = QuickShareDraft(note: "帮我看看这篇", sharedURL: "https://example.com/a", imagesJPEG: [Data([0xFF, 0xD8, 0xFF])])
        let credsA = SharedCredentials(server: "https://hakoniwa.example.com", apiKey: "hk_k1", sessionToken: "valid_sess", updatedAt: Date())
        let outA = try await service.deliver(draftA, credentials: credsA)
        XCTAssertEqual(outA, .deliveredToChat)
        XCTAssertEqual(hitPathsA, ["/api/chat/files", "/api/chat/bubble"])

        // 场景 B：sessionToken 401 过期 -> 自动降级走 Bearer API Key 的 POST /api/ingest (shortcut/note)
        var ingestAuthHeader: String?
        var ingestPayload: [String: Any]?
        MockShareURLProtocol.handler = { req in
            let path = req.url?.path ?? ""
            if path == "/api/chat/bubble" {
                return (HTTPURLResponse(url: req.url!, statusCode: 401, httpVersion: nil, headerFields: nil)!, Data("unauthorized".utf8))
            }
            ingestAuthHeader = req.value(forHTTPHeaderField: "Authorization")
            if let body = Self.readBody(from: req) {
                ingestPayload = try? JSONSerialization.jsonObject(with: body) as? [String: Any]
            }
            return (HTTPURLResponse(url: req.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, Data(#"{"id":1,"created":true}"#.utf8))
        }
        let draftB = QuickShareDraft(note: "随手记一下", sharedText: "重点段落", sharedURL: "https://example.com/b")
        let outB = try await service.deliver(draftB, credentials: credsA)
        XCTAssertEqual(outB, .fallbackToIngest)
        XCTAssertEqual(ingestAuthHeader, "Bearer hk_k1")
        XCTAssertEqual(ingestPayload?["source"] as? String, "shortcut")
        XCTAssertEqual(ingestPayload?["kind"] as? String, "note")
        let inner = ingestPayload?["payload"] as? [String: Any]
        XCTAssertEqual(inner?["url"] as? String, "https://example.com/b")
        XCTAssertTrue((inner?["text"] as? String ?? "").contains("随手记一下"))
    }

    private static func readBody(from request: URLRequest) -> Data? {
        if let body = request.httpBody { return body }
        guard let stream = request.httpBodyStream else { return nil }
        stream.open()
        defer { stream.close() }
        var out = Data()
        var buf = [UInt8](repeating: 0, count: 1024)
        while stream.hasBytesAvailable {
            let n = stream.read(&buf, maxLength: buf.count)
            if n > 0 { out.append(buf, count: n) } else { break }
        }
        return out
    }
}

private final class MockShareURLProtocol: URLProtocol {
    static var handler: ((URLRequest) throws -> (HTTPURLResponse, Data))?

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let handler = Self.handler else {
            client?.urlProtocol(self, didFailWithError: URLError(.badServerResponse))
            return
        }
        do {
            let (resp, data) = try handler(request)
            client?.urlProtocol(self, didReceive: resp, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: data)
            client?.urlProtocolDidFinishLoading(self)
        } catch {
            client?.urlProtocol(self, didFailWithError: error)
        }
    }

    override func stopLoading() {}
}
