import XCTest
@testable import Hibi

final class AppSwitchTests: XCTestCase {
    private func date(_ iso: String) -> Date { ISO8601DateFormatter().date(from: iso)! }
    private func tempDir() -> URL {
        let d = FileManager.default.temporaryDirectory.appendingPathComponent("appsw-\(UUID().uuidString)")
        try? FileManager.default.createDirectory(at: d, withIntermediateDirectories: true)
        return d
    }

    func testIngestItemCarriesOnlyNameAndTime() {
        let ev = AppSwitchEvent(app: "微信", action: .opened, at: date("2026-11-12T12:05:09Z"))
        let item = ev.ingestItem(tz: TimeZone(identifier: "Asia/Tokyo")!)
        XCTAssertEqual(item.source, "iphone")
        XCTAssertEqual(item.kind, "app_switch")
        XCTAssertEqual(item.urgency, "quiet")
        XCTAssertEqual(item.occurred_at, "2026-11-12T21:05:09+09:00")
        XCTAssertEqual(item.payload, .init(app: "微信", event: "opened", at: "2026-11-12T21:05:09+09:00"))
    }

    func testExternalIDIsStableAndTellsEventsApart() {
        let t = date("2026-11-12T12:05:09Z")
        let a = AppSwitchEvent(app: "微信", action: .opened, at: t)
        XCTAssertEqual(a.externalID, AppSwitchEvent(app: "微信", action: .opened, at: t).externalID)   // 重发时编号不变
        XCTAssertNotEqual(a.externalID, AppSwitchEvent(app: "微信", action: .closed, at: t).externalID)
        XCTAssertNotEqual(a.externalID, AppSwitchEvent(app: "Safari", action: .opened, at: t).externalID)
        XCTAssertNotEqual(a.externalID, AppSwitchEvent(app: "微信", action: .opened, at: t.addingTimeInterval(1)).externalID)
        XCTAssertTrue(a.externalID.hasPrefix("appsw:1794485109000:opened:"))
    }

    func testFailedSendKeepsEventsAndNextSendDeliversThemInOrder() async {
        let dir = tempDir()
        let log = AppSwitchLog(root: dir)
        struct Offline: Error {}
        let t = date("2026-11-12T12:00:00Z")
        await log.record(app: "微信", action: .opened, at: t, sender: { _ in throw Offline() })
        await log.record(app: "微信", action: .closed, at: t.addingTimeInterval(60), sender: { _ in throw Offline() })
        let kept = await log.pending
        XCTAssertEqual(kept.map(\.action), [.opened, .closed])

        // 应用被系统杀掉再起来：攒着的还在
        let again = AppSwitchLog(root: dir)
        var sent: [AppSwitchIngest.Item] = []
        let ok = await again.flush(sender: { items in sent.append(contentsOf: items) })
        XCTAssertTrue(ok)
        XCTAssertEqual(sent.map(\.payload.event), ["opened", "closed"])
        let left = await again.pending
        XCTAssertTrue(left.isEmpty)
        let reopened = await AppSwitchLog(root: dir).pending
        XCTAssertTrue(reopened.isEmpty)
    }

    func testDoubleFireWithinTwoSecondsIsOneEventAndBlankNamesAreDropped() async {
        let log = AppSwitchLog(root: tempDir())
        struct Offline: Error {}
        let t = date("2026-11-12T12:00:00Z")
        let offline: AppSwitchLog.Sender = { _ in throw Offline() }
        await log.record(app: " 微信 ", action: .opened, at: t, sender: offline)
        await log.record(app: "微信", action: .opened, at: t.addingTimeInterval(1), sender: offline)   // 自动化连着触发了两次
        await log.record(app: "   ", action: .opened, at: t.addingTimeInterval(5), sender: offline)    // 没传进名字
        await log.record(app: "", action: .locked, at: t.addingTimeInterval(9), sender: offline)       // 锁屏不需要名字
        let kept = await log.pending
        XCTAssertEqual(kept.map(\.app), ["微信", ""])
        XCTAssertEqual(kept.map(\.action), [.opened, .locked])
    }

    func testDeviceSignalsBufferOfflineAndDeduplicateBurst() async {
        let dir = tempDir()
        let store = DeviceSignalStore(root: dir)
        struct Offline: Error {}
        let offline: DeviceSignalStore.Sender = { _ in throw Offline() }
        let t = date("2026-11-18T18:30:00Z")
        await store.record(kind: "battery_state", state: "charging", levelPct: 42, at: t, sender: offline)
        await store.record(kind: "battery_state", state: "charging", levelPct: 42, at: t.addingTimeInterval(5), sender: offline)
        await store.record(kind: "audio_route", state: "connected", detail: "AirPods Pro", at: t.addingTimeInterval(10), sender: offline)
        let pendingCount = await store.pending.count
        XCTAssertEqual(pendingCount, 2)

        let reopened = DeviceSignalStore(root: dir)
        var sent: [DeviceSignalIngest.Item] = []
        let ok = await reopened.flush(sender: { sent.append(contentsOf: $0) })
        XCTAssertTrue(ok)
        XCTAssertEqual(sent.map(\.kind), ["battery_state", "audio_route"])
        XCTAssertEqual(sent[0].payload.level_pct, 42)
        XCTAssertEqual(sent[1].payload.detail, "AirPods Pro")
    }

    func testApplePayEventsPersistOfflineAndFlush() async {
        let dir = tempDir()
        let log = ApplePayLog(root: dir)
        struct Offline: Error {}
        let t = date("2026-11-18T00:15:00Z")
        await log.record(ApplePayEvent(merchant: "JR東日本", card: "Suica", amount: "¥178", currency: "JPY",
                                       locationName: "高田馬場駅", lat: 35.7128, lon: 139.7038, occurredAt: t),
                         sender: { _ in throw Offline() })
        let reopened = ApplePayLog(root: dir)
        var sent: [ApplePayIngest.Item] = []
        let ok = await reopened.flush(sender: { sent.append(contentsOf: $0) })
        XCTAssertTrue(ok)
        XCTAssertEqual(sent.count, 1)
        XCTAssertEqual(sent[0].card, "Suica")
        XCTAssertEqual(sent[0].amount, "¥178")
    }
}
