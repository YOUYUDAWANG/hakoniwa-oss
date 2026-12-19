import Foundation
import XCTest
@testable import Hibi

final class WatchScheduleFreshnessTests: XCTestCase {
    private func time(_ day: Int, _ hour: Int, _ minute: Int = 0) -> Date {
        Calendar.current.date(from: DateComponents(year: 2026, month: 12, day: day, hour: hour, minute: minute))!
    }

    private func desk(allDay: Bool = false) -> SharedDeskWidgetSnapshot {
        let iso = ISO8601DateFormatter()
        return .init(reasonNote: "NOT_SHARED", pendingCount: 7, nextScheduleTitle: "会面",
                     nextScheduleStartAt: iso.string(from: allDay ? time(13, 0) : time(13, 8, 30)),
                     nextScheduleEndAt: iso.string(from: allDay ? time(14, 0) : time(13, 9)),
                     nextScheduleAllDay: allDay, nextScheduleLocation: "三楼",
                     herLine: "NOT_SHARED", updatedAt: time(12, 23, 51))
    }

    func testMidnightCountdownAndExpiredSnapshot() throws {
        let before = time(12, 23, 51), now = time(13, 8, 20)
        let schedule = try XCTUnwrap(WatchSchedule.from(desk()))
        var snap = WatchWidgetSnapshot.idle
        snap.schedule = schedule
        let restored = try JSONDecoder().decode(WatchWidgetSnapshot.self, from: JSONEncoder().encode(snap))
        XCTAssertEqual(restored.scheduleLine(at: before), "明天 08:30 会面 · 三楼")
        XCTAssertEqual(restored.scheduleLine(at: now), "08:30 会面 · 三楼")
        let card = WatchFaceContextResolver.resolve(now: now, focus: nil, topDecision: nil,
            schedule: restored.scheduleLine(at: now), rainHint: nil, latestReply: nil,
            appointment: schedule.appointment(at: now))
        XCTAssertEqual(card?.leading, "10分后")
        XCTAssertEqual(card?.title, "会面 · 三楼")
        XCTAssertNotNil(restored.scheduleLine(at: time(13, 8, 45)))
        XCTAssertNil(schedule.appointment(at: time(13, 8, 45)))
        XCTAssertNil(restored.scheduleLine(at: time(13, 9)))
        let earlier = time(11, 12)
        let dates = desk().scheduleChangeDates(from: earlier)
        XCTAssertEqual(dates, [earlier, time(12, 0), time(13, 0), time(13, 9)])
        XCTAssertEqual(dates.map { desk().scheduleTime(at: $0) }, ["12/13 08:30", "明天 08:30", "08:30", nil])
        XCTAssertEqual(schedule.boundaryDates(after: earlier), Array(dates.dropFirst()))
        XCTAssertEqual(schedule.boundaryDates(after: time(13, 9)), [])
    }

    func testAllDaySourceAndLegacyText() throws {
        var input = desk(allDay: true)
        let schedule = try XCTUnwrap(WatchSchedule.from(input))
        XCTAssertEqual(schedule.line(at: input.updatedAt), "明天 全天 会面 · 三楼")
        XCTAssertEqual(schedule.line(at: time(13, 8)), "全天 会面 · 三楼")
        XCTAssertNil(schedule.appointment(at: input.updatedAt))
        XCTAssertNil(schedule.line(at: time(14, 0)))
        for note in ["上次日程，尚未刷新", "Google 日历暂未核实", "Google 日历暂用上次记录"] {
            input.calendarNote = note
            XCTAssertNil(WatchSchedule.from(input))
        }
        let overnight = WatchSchedule(start: time(12, 23), expires: time(13, 6), allDay: false, detail: "跨夜")
        XCTAssertEqual(overnight.boundaryDates(after: time(12, 23, 1)), [time(13, 0), time(13, 6)])
        XCTAssertEqual(overnight.line(at: time(13, 1)), "12/12 23:00 跨夜")
        var legacy = WatchWidgetSnapshot.idle
        legacy.nextSchedule = "明天 08:30 会面"
        XCTAssertEqual(legacy.scheduleLine(at: time(14, 9)), "日程待刷新")
        input.calendarNote = nil
        input.nextScheduleStartAt = "invalid"
        XCTAssertNil(WatchSchedule.from(input))
    }

    func testTransferAndClearDoNotReplicateDesk() throws {
        var payload: [String: Any] = ["unrelated": 1]
        WatchTransfer.setSchedule(WatchSchedule.from(desk()), in: &payload)
        let value = try XCTUnwrap(payload[WatchTransfer.scheduleData] as? Data)
        XCTAssertEqual(try JSONDecoder().decode(WatchSchedule.self, from: value), WatchSchedule.from(desk()))
        XCTAssertFalse(String(decoding: value, as: UTF8.self).contains("NOT_SHARED"))
        XCTAssertEqual(payload[WatchTransfer.nextScheduleSummary] as? String, "12/13 08:30 会面 · 三楼")
        XCTAssertEqual(payload[WatchTransfer.nextScheduleAt] as? Double, time(13, 8, 30).timeIntervalSince1970)
        WatchTransfer.setSchedule(nil, in: &payload)
        XCTAssertNil(payload[WatchTransfer.scheduleData])
        XCTAssertEqual(payload[WatchTransfer.nextScheduleSummary] as? String, "")
        XCTAssertEqual(payload["unrelated"] as? Int, 1)
    }

    func testActivationRechecksTheLatestDeskAtDelivery() {
        var latest = desk()
        XCTAssertNotNil(WatchSchedule.from(latest, at: time(13, 8, 50)))
        XCTAssertNil(WatchSchedule.from(latest, at: time(13, 9)))
        latest.calendarNote = "日程尚未刷新"
        XCTAssertNil(WatchSchedule.from(latest, at: time(13, 8)))
        latest.calendarNote = nil
        latest.nextScheduleTitle = nil
        XCTAssertNil(WatchSchedule.from(latest, at: time(13, 8)))
    }

    func testLatePacketUsesCurrentContextAfterReconnect() throws {
        let original = try XCTUnwrap(WatchSchedule.from(desk()))
        var old: [String: Any] = [:]
        WatchTransfer.setSchedule(original, in: &old)

        // 旧启动快照、实时消息都只能触发重读，不按日程开始时间或包到达顺序取舍。
        for shift in [-3600.0, 3600.0] {
            let moved = WatchSchedule(start: original.start.addingTimeInterval(shift),
                                      expires: original.expires.addingTimeInterval(shift),
                                      allDay: false, detail: original.detail)
            var latest = old
            WatchTransfer.setSchedule(moved, in: &latest)
            let update = try XCTUnwrap(WatchTransfer.scheduleUpdate(triggeredBy: old, latestContext: latest))
            XCTAssertEqual(update.summary, moved.legacyLine)
            XCTAssertEqual(try JSONDecoder().decode(WatchSchedule.self, from: XCTUnwrap(update.data)), moved)
            let reassigned = latest
            WatchTransfer.setSchedule(nil, in: &latest)
            for late in [old, reassigned] {
                let clear = try XCTUnwrap(WatchTransfer.scheduleUpdate(triggeredBy: late, latestContext: latest))
                XCTAssertEqual(clear.summary, "")
                XCTAssertNil(clear.data)
            }
            let restored = try XCTUnwrap(WatchTransfer.scheduleUpdate(triggeredBy: latest, latestContext: reassigned))
            XCTAssertEqual(restored.summary, moved.legacyLine)
        }
        XCTAssertNil(WatchTransfer.scheduleUpdate(triggeredBy: old, latestContext: [:]))
        XCTAssertNil(WatchTransfer.scheduleUpdate(triggeredBy: [WatchTransfer.herReplyId: "A"], latestContext: old))
        let legacy = [WatchTransfer.nextScheduleSummary: "明天 08:30 会面"]
        let update = try XCTUnwrap(WatchTransfer.scheduleUpdate(triggeredBy: old, latestContext: legacy))
        XCTAssertEqual(update.summary, "明天 08:30 会面")
        XCTAssertNil(update.data)
    }
}
