import Foundation

struct SharedDeskWidgetSnapshot: Codable, Equatable {
    var reasonNote: String?
    var pendingCount: Int
    var nextScheduleTitle: String?
    // 保存原始时间而非「明天」。老快照没有 allDay 字段，不能判为当前日程。
    var nextScheduleStartAt: String?
    var nextScheduleEndAt: String?
    var nextScheduleAllDay: Bool?
    var calendarNote: String?
    var nextScheduleLocation: String?
    var herLine: String?
    var updatedAt: Date

    func hasSameContent(as other: SharedDeskWidgetSnapshot) -> Bool {
        reasonNote == other.reasonNote
            && pendingCount == other.pendingCount
            && nextScheduleTitle == other.nextScheduleTitle
            && nextScheduleStartAt == other.nextScheduleStartAt
            && nextScheduleEndAt == other.nextScheduleEndAt
            && nextScheduleAllDay == other.nextScheduleAllDay
            && calendarNote == other.calendarNote
            && Calendar.current.isDate(updatedAt, inSameDayAs: other.updatedAt)
            && nextScheduleLocation == other.nextScheduleLocation
            && herLine == other.herLine
    }

    static var placeholder: SharedDeskWidgetSnapshot {
        SharedDeskWidgetSnapshot(
            reasonNote: nil,
            pendingCount: 0,
            nextScheduleTitle: nil,
            nextScheduleStartAt: nil, nextScheduleEndAt: nil, nextScheduleAllDay: nil,
            calendarNote: "日程尚未刷新",
            nextScheduleLocation: nil,
            herLine: nil,
            updatedAt: Date()
        )
    }
}

// 聊天空态、小组件和表盘共用同一份日程时效判断；不传递登录信息。
extension SharedDeskWidgetSnapshot {
    func scheduleChangeDates(from now: Date) -> [Date] {
        let start = nextScheduleStartAt.flatMap(Self.scheduleDate)
        return Self.scheduleChangeDates(from: now, start: start, expires: scheduleExpiresAt)
    }

    // 系统可能迟于约定时间刷新；先排好任意未来日程从绝对日期转成明天、当天的边界。
    static func scheduleChangeDates(from now: Date, start: Date?, expires: Date?) -> [Date] {
        let calendar = Calendar.current
        var dates = [now]
        if let start {
            let day = calendar.startOfDay(for: start)
            if let eve = calendar.date(byAdding: .day, value: -1, to: day), eve > now { dates.append(eve) }
            if day > now { dates.append(day) }
            if let end = expires, let past = calendar.date(byAdding: .day, value: 1, to: day),
               past > now, past < end { dates.append(past) } // 跨夜仍在进行，要带回开始日期。
        } else if let midnight = calendar.dateInterval(of: .day, for: now)?.end {
            dates.append(midnight) // 今天确实为空，不等于明天仍为空。
        }
        if let end = expires, end > now { dates.append(end) }
        return Set(dates).sorted()
    }

    func scheduleTime(at date: Date) -> String? {
        guard scheduleNote(at: date) == nil, let start = nextScheduleStartAt else { return nil }
        return Self.formatScheduleTime(startAt: start, allDay: nextScheduleAllDay == true, now: date, dateAllDay: true)
    }

    func scheduleNote(at date: Date) -> String? {
        if let note = calendarNote { return note }
        guard nextScheduleAllDay != nil else { return "日程尚未刷新" }
        if let start = nextScheduleStartAt, Self.scheduleDate(start) != nil {
            return scheduleExpiresAt.map { $0 > date } == true ? nil : "日程待刷新"
        }
        return nextScheduleTitle == nil && Calendar.current.isDate(updatedAt, inSameDayAs: date)
            ? nil : "日程待刷新"
    }

    var scheduleExpiresAt: Date? {
        (nextScheduleEndAt.flatMap(Self.scheduleDate)
         ?? nextScheduleStartAt.flatMap(Self.scheduleDate))
    }

    static func scheduleDate(_ startAt: String) -> Date? {
        let isoFrac = ISO8601DateFormatter()
        isoFrac.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        let isoPlain = ISO8601DateFormatter()
        isoPlain.formatOptions = [.withInternetDateTime]
        return isoFrac.date(from: startAt) ?? isoPlain.date(from: startAt)
    }

    static func formatScheduleTime(startAt: String, allDay: Bool, now: Date = Date(), tz: TimeZone = .current, dateAllDay: Bool = false) -> String {
        if allDay && !dateAllDay { return "全天" }
        guard let date = scheduleDate(startAt) else {
            return String(startAt.prefix(16))
        }
        return formatScheduleTime(date: date, allDay: allDay, now: now, tz: tz)
    }

    static func formatScheduleTime(date: Date, allDay: Bool, now: Date = Date(), tz: TimeZone = .current) -> String {
        var cal = Calendar(identifier: .gregorian)
        cal.timeZone = tz
        let hm = DateFormatter()
        hm.locale = Locale(identifier: "zh_CN")
        hm.timeZone = tz
        hm.dateFormat = "HH:mm"
        let time = allDay ? "全天" : hm.string(from: date)
        if cal.isDate(date, inSameDayAs: now) {
            return time
        }
        if let tomorrow = cal.date(byAdding: .day, value: 1, to: now), cal.isDate(date, inSameDayAs: tomorrow) {
            return "明天 \(time)"
        }
        let md = DateFormatter()
        md.locale = Locale(identifier: "zh_CN")
        md.timeZone = tz
        md.dateFormat = "M/d"
        return "\(md.string(from: date)) \(time)"
    }
}
