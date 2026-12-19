import XCTest
@testable import Hibi

final class LeavingHomeReminderTests: XCTestCase {
    @MainActor
    func testLeavingHomeUsesScheduleAtWeatherReturn() throws {
        let suite = "LeavingHome.\(UUID().uuidString)"
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let model = HakoniwaModel(deferStore: PhoneDeskDeferStore(defaults: defaults), appearanceMode: .light, appearanceDefaults: defaults)
        let end = try XCTUnwrap(ISO8601DateFormatter().date(from: "2031-01-02T10:00:00Z"))
        func pulse(_ source: String, local: Bool = false) throws -> CompanionPulse {
            let raw = #"{"calendar_source":"\#(source)","upcoming_schedule":[{"id":"s","title":"合成日程","start_at":"2031-01-02T09:00:00Z","end_at":"2031-01-02T10:00:00Z","all_day":false,"is_local":\#(local)}]}"#
            return try LifeJSON.decode(CompanionPulse.self, from: Data(raw.utf8))
        }
        let fresh = try pulse("current")
        let before = end.addingTimeInterval(-1)
        model.companionPulse = fresh
        XCTAssertEqual(model.leavingHomeReminder(rainHint: nil, at: before), "下一项：合成日程")
        XCTAssertNil(model.leavingHomeReminder(rainHint: nil, at: end))
        XCTAssertEqual(model.leavingHomeReminder(rainHint: "阵雨", at: end), "阵雨，出门别忘带伞")

        for stale in try [pulse("stale"), pulse("unknown"), fresh.cached(hasSession: true), fresh.cached(hasSession: false)] {
            model.companionPulse = stale
            XCTAssertNil(model.leavingHomeReminder(rainHint: nil, at: before))
        }
        model.companionPulse = try pulse("unknown", local: true)
        XCTAssertEqual(model.leavingHomeReminder(rainHint: "阵雨", at: before), "阵雨，出门别忘带伞；下一项：合成日程")
        model.companionPulse?.upcomingSchedule = []
        XCTAssertNil(model.leavingHomeReminder(rainHint: nil, at: before))
        model.spaceDesk = try LifeJSON.decode(SpaceDeskSnapshot.self, from: Data(
            #"{"manifest":{"lead_compass":{"id":"synthetic-home","title":"合成挂念"}}}"#.utf8))
        model.companionPulse = fresh
        XCTAssertEqual(model.leavingHomeReminder(rainHint: "阵雨", at: before), "阵雨，出门别忘带伞；今天挂念：合成挂念")
    }

    @MainActor
    func testRestoredLeadWaitsForCurrentDeskBeforeLeavingHome() throws {
        let suite = "LeavingHome.\(UUID().uuidString)"
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(suite)
        let cache = LocalSnapshotCache(directory: dir)
        defer {
            defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: dir)
        }
        let model = HakoniwaModel(deferStore: PhoneDeskDeferStore(defaults: defaults), snapshotCache: cache,
                                  appearanceMode: .light, appearanceDefaults: defaults)
        let desk = Data(#"{"version":7,"updated_at":"2029-01-01T12:00:00Z","manifest":{"lead_compass":{"id":"old","title":"旧日挂念"}}}"#.utf8)
        let pulse = Data(#"{"calendar_source":"current","upcoming_schedule":[{"id":"s","title":"合成日程","start_at":"2031-01-02T09:00:00Z","all_day":false}]}"#.utf8)
        cache.save(desk, for: "desk")
        cache.save(pulse, for: "pulse")
        let now = try XCTUnwrap(ISO8601DateFormatter().date(from: "2031-01-02T08:00:00Z"))
        model.hydrateFromCache(hasSession: false)
        XCTAssertEqual(model.visibleLeadCompass?.title, "旧日挂念") // 页面仍可用
        XCTAssertEqual(model.companionPulse?.fromSnapshot, true)
        XCTAssertNil(model.leavingHomeReminder(rainHint: nil, at: now))
        XCTAssertEqual(model.leavingHomeReminder(rainHint: "阵雨", at: now), "阵雨，出门别忘带伞")

        model.companionPulse = try LifeJSON.decode(CompanionPulse.self, from: pulse)
        XCTAssertEqual(model.leavingHomeReminder(rainHint: nil, at: now), "下一项：合成日程")
        // 同一版本、同一创建时间；服务端重新确认后仍有效，不用建档时间猜时效。
        model.spaceDesk = try LifeJSON.decode(SpaceDeskSnapshot.self, from: desk)
        XCTAssertEqual(model.leavingHomeReminder(rainHint: nil, at: now), "今天挂念：旧日挂念")
    }
}
