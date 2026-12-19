import Foundation

// MARK: - 一天的记录（POST /api/connectors/day-log）
// 注：TimeFmt 与 HealthKind / HealthPoint / HealthMetric / HealthBody / HealthPayload 已提升至 Shared/HealthModels.swift，供 iPhone 与 Apple Watch 共享。

struct RecordingDTO: Encodable, Equatable {
    let id: String
    let device: String
    let started_at: String
    let ended_at: String
    let on_date: String
    let lang: String
    let transcript: String
    let flagged: Bool
}

struct VisitDTO: Encodable, Equatable {
    let id: String
    let arrived_at: String
    let departed_at: String?
    let on_date: String
    let name: String
    let area: String
}

struct DayLogBody: Encodable {
    let recordings: [RecordingDTO]
    let visits: [VisitDTO]
}

enum DayLog {
    /// 「箱庭」一次最多收 500 条
    static let batchSize = 200

    static func recording(_ s: Segment, tz: TimeZone = .current) -> RecordingDTO {
        RecordingDTO(id: s.id, device: s.device.rawValue, started_at: TimeFmt.iso(s.startedAt, tz: tz),
                     ended_at: TimeFmt.iso(s.endedAt, tz: tz), on_date: TimeFmt.day(s.startedAt, tz: tz),
                     lang: s.lang, transcript: s.transcript ?? "", flagged: s.flagged)
    }

    static func visit(_ v: Visit, tz: TimeZone = .current) -> VisitDTO {
        VisitDTO(id: v.id, arrived_at: TimeFmt.iso(v.arrivedAt, tz: tz), departed_at: v.departedAt.map { TimeFmt.iso($0, tz: tz) },
                 on_date: TimeFmt.day(v.arrivedAt, tz: tz), name: v.name, area: v.area)
    }

    static func batches<T>(_ items: [T], size: Int = batchSize) -> [[T]] {
        stride(from: 0, to: items.count, by: size).map { Array(items[$0..<min($0 + size, items.count)]) }
    }
}
