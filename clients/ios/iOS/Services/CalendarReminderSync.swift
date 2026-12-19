import CryptoKit
import EventKit
import Foundation

/// 系统原生日历与提醒事项增量同步：算确定性 SHA-256 指纹，仅在内容变化时推给箱庭 `POST /api/ingest`。
struct CalendarEventDTO: Codable, Equatable {
    let id: String
    let title: String
    let calendar: String
    let start_at: String
    let end_at: String
    let all_day: Bool
    let location: String?
    let notes: String?
}

struct ReminderItemDTO: Codable, Equatable {
    let id: String
    let title: String
    let list: String
    let due_at: String?
    let completed: Bool
    let completed_at: String?
    let priority: Int
}

struct CalendarEventsIngest: Encodable, Equatable {
    struct Payload: Encodable, Equatable {
        let installation_id: String
        let snapshot_seq: Int
        let captured_at: String
        let part: Int
        let total: Int
        let truncated: Bool
        let count: Int
        let items: [CalendarEventDTO]
    }
    let source: String
    let kind: String
    let urgency: String
    let external_id: String
    let payload: Payload
}

struct RemindersIngest: Encodable, Equatable {
    struct Payload: Encodable, Equatable {
        let installation_id: String
        let snapshot_seq: Int
        let captured_at: String
        let part: Int
        let total: Int
        let truncated: Bool
        let count: Int
        let items: [ReminderItemDTO]
    }
    let source: String
    let kind: String
    let urgency: String
    let external_id: String
    let payload: Payload
}

enum CalendarSyncStatus {
    static let eventsHashKey = "calendar.lastEventsHash"
    static let remindersHashKey = "calendar.lastRemindersHash"
    static let installationIdKey = "calendar.installationId"
    static let eventsSeqKey = "calendar.eventsSeq"
    static let remindersSeqKey = "calendar.remindersSeq"
    static let lastSyncKey = "calendar.lastSyncAt"
    static let eventCountKey = "calendar.eventCount"
    static let reminderCountKey = "calendar.reminderCount"
    static let lastErrorKey = "calendar.lastError"

    static var calendarAuth: EKAuthorizationStatus {
        EKEventStore.authorizationStatus(for: .event)
    }

    static var reminderAuth: EKAuthorizationStatus {
        EKEventStore.authorizationStatus(for: .reminder)
    }

    static var hasCalendarFullAccess: Bool { calendarAuth == .fullAccess }
    static var hasReminderFullAccess: Bool { reminderAuth == .fullAccess }
    static var hasAnyAccess: Bool { hasCalendarFullAccess || hasReminderFullAccess }
    static var hasAllAccess: Bool { hasCalendarFullAccess && hasReminderFullAccess }

    static var lastSyncAt: Date? {
        UserDefaults.standard.object(forKey: lastSyncKey) as? Date
    }

    static var eventCount: Int {
        UserDefaults.standard.integer(forKey: eventCountKey)
    }

    static var reminderCount: Int {
        UserDefaults.standard.integer(forKey: reminderCountKey)
    }

    static var lastError: String? {
        UserDefaults.standard.string(forKey: lastErrorKey)
    }
}

final class CalendarReminderSync {
    static let shared = CalendarReminderSync()

    private let store = EKEventStore()
    private let defaults: UserDefaults
    private let gate = CalendarSyncGate()
    private var observerToken: NSObjectProtocol?
    private var debounceTask: Task<Void, Never>?

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
    }

    func startObserving() {
        guard observerToken == nil else { return }
        observerToken = NotificationCenter.default.addObserver(forName: .EKEventStoreChanged, object: store, queue: .main) { [weak self] _ in
            guard let self else { return }
            guard self.defaults.object(forKey: "calendarOn") as? Bool ?? true else { return }
            self.debounceTask?.cancel()
            self.debounceTask = Task {
                try? await Task.sleep(nanoseconds: 2_500_000_000)
                guard !Task.isCancelled, self.defaults.object(forKey: "calendarOn") as? Bool ?? true, let api = APIClient.saved() else { return }
                await self.sync(api: api)
            }
        }
    }

    func stopObserving() {
        debounceTask?.cancel()
        debounceTask = nil
        if let token = observerToken {
            NotificationCenter.default.removeObserver(token)
            observerToken = nil
        }
    }

    func requestAccess() async -> (calendar: Bool, reminders: Bool) {
        let calOK = (try? await store.requestFullAccessToEvents()) ?? false
        let remOK = (try? await store.requestFullAccessToReminders()) ?? false
        if calOK || remOK { startObserving() }
        return (calOK, remOK)
    }

    // MARK: - 确定性排序与 SHA-256 指纹去重（纯函数，单测友好）

    static func normalizedEvents(_ raw: [CalendarEventDTO]) -> [CalendarEventDTO] {
        Array(
            raw.sorted {
                if $0.start_at != $1.start_at { return $0.start_at < $1.start_at }
                if $0.end_at != $1.end_at { return $0.end_at < $1.end_at }
                if $0.id != $1.id { return $0.id < $1.id }
                return $0.title < $1.title
            }.prefix(120)
        )
    }

    static func normalizedReminders(_ raw: [ReminderItemDTO]) -> [ReminderItemDTO] {
        Array(
            raw.sorted {
                if $0.completed != $1.completed { return !$0.completed && $1.completed }
                let d0 = $0.due_at ?? "9999"
                let d1 = $1.due_at ?? "9999"
                if d0 != d1 { return d0 < d1 }
                if $0.id != $1.id { return $0.id < $1.id }
                return $0.title < $1.title
            }.prefix(150)
        )
    }

    static func fingerprint(events: [CalendarEventDTO]) -> String {
        let sorted = normalizedEvents(events)
        return sha256Prefix(of: sorted)
    }

    static func fingerprint(reminders: [ReminderItemDTO]) -> String {
        let sorted = normalizedReminders(reminders)
        return sha256Prefix(of: sorted)
    }

    private static func sha256Prefix<T: Encodable>(of value: T) -> String {
        let enc = JSONEncoder()
        enc.outputFormatting = [.sortedKeys]
        let data = (try? enc.encode(value)) ?? Data()
        let digest = SHA256.hash(data: data)
        return digest.prefix(16).map { String(format: "%02x", $0) }.joined()
    }

    /// 幂等判重上传：按分代序号 (installation_id + snapshot_seq) 推送，彻底避免 A->B->A 哈希吞变；发送成功后才推进本地指纹与序号。
    @discardableResult
    static func pushIfChanged(
        events: [CalendarEventDTO]?,
        reminders: [ReminderItemDTO]?,
        defaults: UserDefaults,
        now: Date = Date(),
        tz: TimeZone = .current,
        sendEvents: (CalendarEventsIngest) async throws -> Void,
        sendReminders: (RemindersIngest) async throws -> Void
    ) async throws -> (pushedEvents: Bool, pushedReminders: Bool) {
        var didPushEvents = false
        var didPushReminders = false
        let installId: String = {
            if let existing = defaults.string(forKey: CalendarSyncStatus.installationIdKey), !existing.isEmpty {
                return existing
            }
            let fresh = "ios-" + UUID().uuidString.prefix(12).lowercased()
            defaults.set(fresh, forKey: CalendarSyncStatus.installationIdKey)
            return fresh
        }()
        let capturedISO = TimeFmt.iso(now, tz: tz)

        if let events {
            let truncated = events.count > 120
            let clean = normalizedEvents(events)
            let hash = fingerprint(events: clean)
            defaults.set(clean.count, forKey: CalendarSyncStatus.eventCountKey)
            if defaults.string(forKey: CalendarSyncStatus.eventsHashKey) != hash {
                let nextSeq = defaults.integer(forKey: CalendarSyncStatus.eventsSeqKey) + 1
                let chunks = Self.chunkByByteBudget(clean, maxBytes: 44_000)
                for (idx, chunk) in chunks.enumerated() {
                    let extID = "cal:\(installId):seq\(nextSeq):p\(idx)"
                    let body = CalendarEventsIngest(
                        source: "iphone",
                        kind: "calendar_events",
                        urgency: "quiet",
                        external_id: extID,
                        payload: .init(
                            installation_id: installId,
                            snapshot_seq: nextSeq,
                            captured_at: capturedISO,
                            part: idx,
                            total: chunks.count,
                            truncated: truncated,
                            count: chunk.count,
                            items: chunk
                        )
                    )
                    try await sendEvents(body)
                }
                defaults.set(nextSeq, forKey: CalendarSyncStatus.eventsSeqKey)
                defaults.set(hash, forKey: CalendarSyncStatus.eventsHashKey)
                didPushEvents = true
            }
        }

        if let reminders {
            let truncated = reminders.count > 150
            let clean = normalizedReminders(reminders)
            let hash = fingerprint(reminders: clean)
            defaults.set(clean.count, forKey: CalendarSyncStatus.reminderCountKey)
            if defaults.string(forKey: CalendarSyncStatus.remindersHashKey) != hash {
                let nextSeq = defaults.integer(forKey: CalendarSyncStatus.remindersSeqKey) + 1
                let chunks = Self.chunkByByteBudget(clean, maxBytes: 44_000)
                for (idx, chunk) in chunks.enumerated() {
                    let extID = "rem:\(installId):seq\(nextSeq):p\(idx)"
                    let body = RemindersIngest(
                        source: "iphone",
                        kind: "reminders",
                        urgency: "quiet",
                        external_id: extID,
                        payload: .init(
                            installation_id: installId,
                            snapshot_seq: nextSeq,
                            captured_at: capturedISO,
                            part: idx,
                            total: chunks.count,
                            truncated: truncated,
                            count: chunk.count,
                            items: chunk
                        )
                    )
                    try await sendReminders(body)
                }
                defaults.set(nextSeq, forKey: CalendarSyncStatus.remindersSeqKey)
                defaults.set(hash, forKey: CalendarSyncStatus.remindersHashKey)
                didPushReminders = true
            }
        }

        if events != nil || reminders != nil {
            defaults.set(now, forKey: CalendarSyncStatus.lastSyncKey)
            defaults.removeObject(forKey: CalendarSyncStatus.lastErrorKey)
        }
        return (didPushEvents, didPushReminders)
    }

    /// 按 JSON UTF-8 字节预算切分批次，确保单条 /api/ingest 事件远低于后端 64KB 硬上限。
    static func chunkByByteBudget<T: Encodable>(_ items: [T], maxBytes: Int) -> [[T]] {
        guard !items.isEmpty else { return [[]] }
        let encoder = JSONEncoder()
        var batches: [[T]] = []
        var current: [T] = []
        var currentBytes = 128
        for item in items {
            let size = ((try? encoder.encode(item).count) ?? 512) + 2
            if !current.isEmpty, currentBytes + size > maxBytes {
                batches.append(current)
                current = [item]
                currentBytes = 128 + size
            } else {
                current.append(item)
                currentBytes += size
            }
        }
        if !current.isEmpty { batches.append(current) }
        return batches
    }

    // MARK: - 线上同步入口

    func sync(api: APIClient, now: Date = Date(), tz: TimeZone = .current) async {
        guard CalendarSyncStatus.hasAnyAccess else { return }
        startObserving()
        guard await gate.enter() else { return }

        let eventsSnapshot = CalendarSyncStatus.hasCalendarFullAccess ? fetchCalendarEvents(now: now, tz: tz) : nil
        let remindersSnapshot = CalendarSyncStatus.hasReminderFullAccess ? await fetchReminders(now: now, tz: tz) : nil

        do {
            _ = try await Self.pushIfChanged(
                events: eventsSnapshot,
                reminders: remindersSnapshot,
                defaults: defaults,
                now: now,
                sendEvents: { try await api.post("api/ingest", $0) },
                sendReminders: { try await api.post("api/ingest", $0) }
            )
        } catch {
            defaults.set(error.localizedDescription, forKey: CalendarSyncStatus.lastErrorKey)
        }
        await gate.leave()
    }

    private func fetchCalendarEvents(now: Date, tz: TimeZone) -> [CalendarEventDTO] {
        let start = now.addingTimeInterval(-7 * 86400)
        let end = now.addingTimeInterval(14 * 86400)
        let pred = store.predicateForEvents(withStart: start, end: end, calendars: nil)
        let ekEvents = store.events(matching: pred)
        return ekEvents.map { ev in
            let loc = Self.trimmed(ev.location, max: 120)
            let notes = Self.squashedSummary(ev.notes, max: 140)
            return CalendarEventDTO(
                id: ev.eventIdentifier ?? "\(ev.title ?? ""):\(Int(ev.startDate.timeIntervalSince1970))",
                title: Self.trimmed(ev.title, max: 120) ?? "无标题日程",
                calendar: Self.trimmed(ev.calendar?.title, max: 60) ?? "日历",
                start_at: TimeFmt.iso(ev.startDate, tz: tz),
                end_at: TimeFmt.iso(ev.endDate, tz: tz),
                all_day: ev.isAllDay,
                location: loc,
                notes: notes
            )
        }
    }

    private func fetchReminders(now: Date, tz: TimeZone) async -> [ReminderItemDTO] {
        let openPred = store.predicateForIncompleteReminders(withDueDateStarting: nil, ending: nil, calendars: nil)
        let donePred = store.predicateForCompletedReminders(
            withCompletionDateStarting: now.addingTimeInterval(-7 * 86400),
            ending: now.addingTimeInterval(86400),
            calendars: nil
        )
        let openItems = await queryReminders(openPred)
        let doneItems = await queryReminders(donePred)

        var seen: Set<String> = []
        var merged: [ReminderItemDTO] = []
        let cal = Calendar(identifier: .gregorian)
        for rem in openItems + doneItems {
            let id = rem.calendarItemIdentifier
            guard seen.insert(id).inserted else { continue }
            var dueISO: String?
            if let comps = rem.dueDateComponents {
                var c = comps
                if c.timeZone == nil { c.timeZone = tz }
                if let dueDate = cal.date(from: c) {
                    dueISO = TimeFmt.iso(dueDate, tz: tz)
                }
            }
            merged.append(ReminderItemDTO(
                id: id,
                title: Self.trimmed(rem.title, max: 140) ?? "无标题提醒",
                list: Self.trimmed(rem.calendar?.title, max: 60) ?? "提醒事项",
                due_at: dueISO,
                completed: rem.isCompleted,
                completed_at: rem.completionDate.map { TimeFmt.iso($0, tz: tz) },
                priority: rem.priority
            ))
        }
        return merged
    }

    private func queryReminders(_ predicate: NSPredicate) async -> [EKReminder] {
        await withCheckedContinuation { cont in
            store.fetchReminders(matching: predicate) { items in
                cont.resume(returning: items ?? [])
            }
        }
    }

    private static func trimmed(_ s: String?, max: Int) -> String? {
        guard let t = s?.trimmingCharacters(in: .whitespacesAndNewlines), !t.isEmpty else { return nil }
        return String(t.prefix(max))
    }

    private static func squashedSummary(_ s: String?, max: Int) -> String? {
        guard let raw = s else { return nil }
        let compact = raw.components(separatedBy: .whitespacesAndNewlines).filter { !$0.isEmpty }.joined(separator: " ")
        guard !compact.isEmpty else { return nil }
        return String(compact.prefix(max))
    }
}

private actor CalendarSyncGate {
    private var running = false
    func enter() -> Bool {
        if running { return false }
        running = true
        return true
    }
    func leave() { running = false }
}
