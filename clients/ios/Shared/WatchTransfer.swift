import Foundation

/// 手表与手机共享的录音传输协议、Sidecar 元数据与离线防丢恢复逻辑。
enum WatchTransfer {
    static let id = "id"
    static let start = "start"       // 1970 以来的秒数
    static let end = "end"
    static let flagged = "flagged"
    static let bookmarks = "bookmarks" // 相对本段起点的秒级重点书签数组

    /// 手表向手机同步运行状态的键
    static let recording = "recording"
    static let recordingSince = "recordingSince"
    static let pendingCount = "pendingCount"
    static let sentTodayCount = "sentTodayCount"
    static let sentTodayDay = "sentTodayDay"
    static let pausedByLowBattery = "pausedByLowBattery"
    static let needsAttention = "needsAttention"
    static let currentBookmarksCount = "currentBookmarksCount"

    /// 手表 → 手机语音速记直发虹夏
    static let quickNoteText = "quickNoteText"
    static let quickNoteId = "quickNoteId"

    /// 手表 → 手机即时时间书签（操作按钮 / 双指互点触发，供后端优先切出 -45s..+30s 片段）
    static let bookmarkEventId = "bookmarkEventId"
    static let bookmarkRecordedAt = "bookmarkRecordedAt"
    static let bookmarkSegmentId = "bookmarkSegmentId"
    static let bookmarkOffsetSec = "bookmarkOffsetSec"

    /// 手表第 2 页无字能量锚点（仅传时间戳，零医学词）
    static let energyAnchorId = "energyAnchorId"
    static let energyAnchorAt = "energyAnchorAt"

    /// 手机 → 手表轻信息回推（虹夏最新一句、回执 ID、下一条日程、专注倒计时、首条拍板卡、实时天气、直连云端会话）
    static let herLatestReply = "herLatestReply"
    static let herReplyId = "herReplyId"
    static let nextScheduleSummary = "nextScheduleSummary"
    static let nextScheduleAt = "nextScheduleAt"
    static let scheduleData = "scheduleData"

    static func setSchedule(_ schedule: WatchSchedule?, in payload: inout [String: Any]) {
        payload[nextScheduleSummary] = schedule?.legacyLine ?? ""
        payload[nextScheduleAt] = schedule.flatMap { $0.allDay ? nil : $0.start.timeIntervalSince1970 } ?? 0
        payload[scheduleData] = schedule.flatMap { try? JSONEncoder().encode($0) }
    }

    /// 即时消息和激活回调可能带着旧副本。主线程落地时只从最新上下文取日程；
    /// 缺字段表示不更新，空摘要则明确清除（取消、撤权或暂时无法核实）。
    static func scheduleUpdate(
        triggeredBy packet: [String: Any],
        latestContext: @autoclosure () -> [String: Any]
    ) -> (summary: String, data: Data?)? {
        guard packet[nextScheduleSummary] != nil else { return nil }
        let current = latestContext()
        guard let summary = current[nextScheduleSummary] as? String else { return nil }
        return (summary, summary.isEmpty ? nil : current[scheduleData] as? Data)
    }

    static let focusSnapshotJSON = "focusSnapshotJSON"
    static let topDecisionJSON = "topDecisionJSON"
    static let weatherSnapshotJSON = "weatherSnapshotJSON"
    static let watchDirectServer = "watchDirectServer"
    static let watchDirectSession = "watchDirectSession"
    static let watchDirectAPIKey = "watchDirectAPIKey"

    /// 手表 → 手机并行对讲短音频（≤60KB 走 sendMessage 立即后台唤醒锁屏 iPhone；超长走 transferFile + 唤醒 ping）
    static let utteranceClip = "utteranceClip"
    static let utteranceAudioData = "utteranceAudioData"
    static let utteranceId = "utteranceId"
    static let utteranceSource = "utteranceSource"
    static let utteranceSensorSummary = "utteranceSensorSummary"
    static let wakePing = "wakePing"
    /// `WCSession.sendMessage` 单包内联音频上限（约 15 秒 32kbps AAC），确保锁屏 iPhone 毫秒级后台唤醒
    static let maxInlineUtteranceBytes: Int = 60_000

    /// 手表 → 手机专注控制、1 秒拍板、贴身感知快照与静音生活锚点
    static let focusAction = "focusAction"
    static let focusActionId = "focusActionId"
    static let focusSessionId = "focusSessionId"

    static let decisionAction = "decisionAction"
    static let decisionActionId = "decisionActionId"
    static let decisionId = "decisionId"
    static let decisionKind = "decisionKind"

    static let sensorSnapshotJSON = "sensorSnapshotJSON"
    static let quickAnchorKind = "quickAnchorKind"
    static let quickAnchorId = "quickAnchorId"
    static let quickAnchorAt = "quickAnchorAt"

    /// 手机遥控手表的指令键（start / stop / flag）
    static let command = "command"
    static let commandId = "commandId"

    /// 黄金切块时长：10 分钟（600 秒，16kHz 单声道 32kbps AAC 约 2.4MB）
    static let segmentSeconds: TimeInterval = 600

    /// 手表离线最多积压段数（96 段 ≈ 16 小时），防极端断连塞满手表存储
    static let maxBufferedSegments: Int = 96
}

/// 手表贴身传感器快照（心率 / HRV / 步数 / 动静状态 / 环境分贝），随抬腕对讲与心跳一起喂给箱庭。
struct WatchSensorSnapshot: Codable, Equatable {
    var heartRate: Int?
    var hrvMs: Int?
    var stepsToday: Int?
    var activityState: String
    var ambientDb: Int?
    var capturedAt: TimeInterval

    init(
        heartRate: Int? = nil,
        hrvMs: Int? = nil,
        stepsToday: Int? = nil,
        activityState: String = "",
        ambientDb: Int? = nil,
        capturedAt: TimeInterval = Date().timeIntervalSince1970
    ) {
        self.heartRate = heartRate
        self.hrvMs = hrvMs
        self.stepsToday = stepsToday
        self.activityState = activityState
        self.ambientDb = ambientDb
        self.capturedAt = capturedAt
    }

    var compactSummary: String {
        var parts: [String] = []
        if let hr = heartRate, hr > 0 { parts.append("心率 \(hr)") }
        if let hrv = hrvMs, hrv > 0 { parts.append("HRV \(hrv)ms") }
        if !activityState.isEmpty { parts.append(activityState) }
        if let steps = stepsToday, steps > 0 { parts.append("今日 \(steps) 步") }
        if let db = ambientDb {
            let envLabel = db >= -28 ? "环境较吵" : (db <= -46 ? "环境安静" : "环境适中")
            parts.append(envLabel)
        }
        return parts.joined(separator: " · ")
    }
}

/// 手机 ↔ 手表同步的专注 / 出门倒计时会话（供手表 Taptic 物理节拍器使用）。
struct WatchFocusSnapshot: Codable, Equatable {
    var sessionId: String
    var kind: String
    var title: String
    var targetAt: TimeInterval
    var totalSeconds: Int?

    enum CodingKeys: String, CodingKey {
        case sessionId, kind, title, targetAt, totalSeconds
    }

    init(
        sessionId: String,
        kind: String,
        title: String,
        targetAt: TimeInterval,
        totalSeconds: Int? = nil
    ) {
        self.sessionId = sessionId
        self.kind = kind
        self.title = title
        self.targetAt = targetAt
        self.totalSeconds = totalSeconds
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        sessionId = try c.decode(String.self, forKey: .sessionId)
        kind = try c.decode(String.self, forKey: .kind)
        title = try c.decode(String.self, forKey: .title)
        targetAt = try c.decode(TimeInterval.self, forKey: .targetAt)
        totalSeconds = try c.decodeIfPresent(Int.self, forKey: .totalSeconds)
    }

    var remainingSeconds: Int {
        max(0, Int((targetAt - Date().timeIntervalSince1970).rounded(.up)))
    }

    /// 剩余比例 `0...1`（1 为刚开始，0 为到点），用于表盘细进度条与 Ultra 2 外圈进度环。
    func remainingProgress(at now: Date) -> Double {
        let rem = max(0, targetAt - now.timeIntervalSince1970)
        guard rem > 0 else { return 0 }
        let inferredTotal: Double = {
            if let totalSeconds, totalSeconds > 0 { return Double(totalSeconds) }
            switch kind {
            case "start_2m", "micro_start": return 120
            case "start_25m", "body_doubling", "focus": return 1500
            case "start_departure", "departure": return 1800
            default: return max(rem, 1500)
            }
        }()
        return min(1, max(0, rem / max(inferredTotal, rem)))
    }
}

/// 手表常驻表盘样式（支持多套随时切换，默认「极境模块」最适配 Ultra 2 49mm 平面屏）。
enum WatchFaceStyle: String, CaseIterable, Codable, Identifiable {
    case modular
    case sunNumerals
    case solarHorizon
    case seaside, fold, vinyl, luna, fuji

    static let storageKey = "watch.faceStyle"

    var id: String { rawValue }

    var title: String {
        switch self {
        case .modular: return "极境模块"
        case .sunNumerals: return "悬日精修"
        case .solarHorizon: return "日轨禅石"
        case .seaside: return "海街"
        case .fold: return "折页"
        case .vinyl: return "落针"
        case .luna: return "望月"
        case .fuji: return "赤富士"
        }
    }
}

struct WristEntry: Codable, Identifiable, Equatable {
    enum Kind: String, Codable { case bookmark, memo, reply, unsent }
    let id: String
    let date: Date
    let kind: Kind
    var text: String
    var archived: Bool?

    static func inserting(_ item: Self, into entries: [Self]) -> [Self] {
        let ordered = ([item] + entries.filter { $0.id != item.id }).sorted { $0.date > $1.date }
        // 最近仅保留二十条；未另存的本地速记和送达不明的口述不能被新回答挤掉。
        return ordered.enumerated().compactMap { index, entry in
            if index < 20 || (entry.archived != true && (entry.kind == .memo || entry.kind == .unsent)) {
                return entry
            }
            return nil
        }
    }
}

enum WatchFaceContextAccent: Equatable {
    case amber
    case bone
    case sand
}

/// 表盘动态主槽（每次只呈现此刻最该看的那 1 件事，避免卡片堆叠与折行挤压）。
struct WatchFaceContextCard: Equatable {
    enum Destination { case talk, decision, focus, agenda, recent }
    var leading: String?
    var title: String
    var subtitle: String?
    var progress: Double?
    var accent: WatchFaceContextAccent
    var isFocus: Bool
    var destination: Destination = .agenda
}

enum WatchFaceContextResolver {
    /// 刚收到的回答和即将开始的日程暂时优先，过后自动还给倒计时和待办。
    static func resolve(
        now: Date,
        focus: WatchFocusSnapshot?,
        topDecision: WatchDecisionCard?,
        schedule: String?,
        rainHint: String?,
        latestReply: String?,
        replyAt: Date? = nil,
        appointment: Date? = nil,
        dimmed: Bool = false
    ) -> WatchFaceContextCard? {
        let cleanRain = sanitizeLine(rainHint)
        let reply = dimmed ? nil : shortReply(latestReply)
        if let replyAt, (0..<45).contains(now.timeIntervalSince(replyAt)), let reply {
            return .init(leading: "虹夏", title: reply, subtitle: nil, progress: nil,
                         accent: .sand, isFocus: false, destination: .talk)
        }
        let until = appointment?.timeIntervalSince(now)
        let rawSchedule = sanitizeLine(schedule)
        let parts = rawSchedule?.split(separator: " ", maxSplits: 1).map(String.init) ?? []
        let hasTime = parts.count == 2 && (parts[0].contains(":") || parts[0].contains("："))
        let title = hasTime ? parts[1] : rawSchedule
        if let until, (0...900).contains(until), let title {
            let minutes = Int(ceil(until / 60))
            return .init(leading: minutes == 0 ? "现在" : "\(minutes)分后",
                         title: dimmed ? "日程" : title, subtitle: cleanRain,
                         progress: nil, accent: .amber, isFocus: false, destination: .agenda)
        }

        if let focus {
            let rem = max(0, Int((focus.targetAt - now.timeIntervalSince1970).rounded(.up)))
            if rem > 0 {
                let timeLabel = String(format: "%02d:%02d", rem / 60, rem % 60)
                let title = sanitizeLine(focus.title) ?? "专注中"
                return WatchFaceContextCard(
                    leading: timeLabel,
                    title: dimmed ? "专注中" : title,
                    subtitle: cleanRain,
                    progress: focus.remainingProgress(at: now),
                    accent: .amber,
                    isFocus: true, destination: .focus
                )
            }
        }

        if let card = topDecision, let title = sanitizeLine(card.title) {
            let badge = card.kind == "apple_pay" ? "分账" : "拍板"
            let sub = sanitizeLine(card.detail) ?? cleanRain
            return WatchFaceContextCard(
                leading: badge,
                title: dimmed ? "有待处理事项" : title,
                subtitle: dimmed ? nil : sub,
                progress: nil,
                accent: .amber,
                isFocus: false, destination: .decision
            )
        }

        if (until ?? 0) >= 0, let title {
            return WatchFaceContextCard(
                leading: hasTime ? parts[0] : nil,
                title: dimmed ? "日程" : title,
                subtitle: cleanRain,
                progress: nil,
                accent: .bone,
                isFocus: false
            )
        }

        if let cleanRain {
            return WatchFaceContextCard(
                leading: nil,
                title: cleanRain,
                subtitle: nil,
                progress: nil,
                accent: .amber,
                isFocus: false
            )
        }

        if let reply, replyAt == nil {
            return WatchFaceContextCard(
                leading: "虹夏",
                title: reply,
                subtitle: nil,
                progress: nil,
                accent: .sand,
                isFocus: false, destination: .talk
            )
        }

        return nil
    }

    static func formatSteps(_ steps: Int?) -> String? {
        guard let steps, steps > 0 else { return nil }
        if steps >= 1000 {
            let k = Double(steps) / 1000.0
            return String(format: "%.1fk步", k)
        }
        return "\(steps)步"
    }

    private static func sanitizeLine(_ raw: String?) -> String? {
        guard let raw else { return nil }
        let collapsed = raw
            .replacingOccurrences(of: "\n", with: " ")
            .replacingOccurrences(of: "\r", with: " ")
            .split(whereSeparator: \.isWhitespace)
            .joined(separator: " ")
        return collapsed.isEmpty ? nil : collapsed
    }

    private static func shortReply(_ raw: String?) -> String? {
        guard let clean = sanitizeLine(raw) else { return nil }
        if clean.count <= 18 { return clean }
        return String(clean.prefix(17)) + "…"
    }
}

/// 抬腕姿态 + 近场人声判定规则（手表与单测共享，纯值逻辑）：
/// - 严格区分「普通低头看表」与「抬到嘴边说话」（需明显竖起朝脸 ≥38° + 近场清晰持续人声 ≥0.5s），杜绝日常误触耗电与费 token；
/// - 姿态只用于触发。开始收音后按静音、超时或停流收口。
struct WatchRaiseToSpeakConfig: Equatable, Sendable {
    enum EndReason: String, Sendable {
        case silence, timeout, manual, interruption, stalled
    }

    enum DoubleTapTalkAction: Equatable, Sendable {
        case startTalk
        case finishCapture
        case ignore
    }

    /// 双指互点（Double Tap）统一优先路由：无论是否开启 24h 录音或抬腕即说，
    /// 空闲/预备态捏两下立刻开始跟虹夏说，收音中捏两下立刻结束并发送，发送中忽略防重。
    static func doubleTapTalkAction(isCapturing: Bool, isSending: Bool) -> DoubleTapTalkAction {
        if isCapturing { return .finishCapture }
        if isSending { return .ignore }
        return .startTalk
    }

    var minSpeechFrames: Int = 5
    var silenceTimeoutSec: TimeInterval = 2.4
    var maxCaptureSec: TimeInterval = 60.0
    var maxFrameGapSec: TimeInterval = 3.0
    var minValidSpeechSec: TimeInterval = 0.75
    var preRollSamples: Int = 9_600 // 0.6s @ 16kHz
    var minNearFieldDB: Float = -23.0
    var speechAboveFloorDB: Float = 14.0
    var minKeepSpeechDB: Float = -38.0
    var silenceMarginDB: Float = 6.0

    func triggerThreshold(ambientFloorDB: Float) -> Float {
        max(minNearFieldDB, ambientFloorDB + speechAboveFloorDB)
    }

    /// 说话进行中的续听门限：安静房间里轻声细语（如 -35 dB）仍算在说话，绝不误判成静音提前截断。
    func keepThreshold(ambientFloorDB: Float) -> Float {
        max(minKeepSpeechDB, ambientFloorDB + silenceMarginDB)
    }

    /// 根据当前重力分量判断是否处于「抬腕靠近嘴边说话」姿态（左右手通用）。
    /// 普通平举/低头看时间通常 `gravityZ < -0.78`；真正抬到嘴边说话时表盘明显竖起朝脸（倾角 ≥ ~38°）。
    static func isNearMouthPose(gravityX: Double, gravityY: Double, gravityZ: Double) -> Bool {
        let faceTilted = gravityZ <= -0.05 && gravityZ >= -0.76
        let tiltMag = hypot(gravityX, gravityY)
        return faceTilted && tiltMag >= 0.62
    }

    func frameEndReason(
        isManual: Bool,
        elapsed: TimeInterval,
        silentFor: TimeInterval,
        speechDurationSec: TimeInterval
    ) -> EndReason? {
        if elapsed >= maxCaptureSec { return .timeout }
        if isManual && speechDurationSec < 0.2 {
            return elapsed >= 5.0 ? .silence : nil
        }
        return silentFor >= silenceTimeoutSec ? .silence : nil
    }
}

/// 手机 → 手表同步的轻天气快照（供「悬日」表盘常显天气图标、温度与近期降雨提示）。
struct WatchWeatherSnapshot: Codable, Equatable {
    var tempC: Int
    var symbol: String
    var condition: String
    var rainHint: String?
    var updatedAt: TimeInterval

    init(
        tempC: Int,
        symbol: String,
        condition: String,
        rainHint: String? = nil,
        updatedAt: TimeInterval = Date().timeIntervalSince1970
    ) {
        self.tempC = tempC
        self.symbol = symbol
        self.condition = condition
        self.rainHint = rainHint
        self.updatedAt = updatedAt
    }

    var isFresh: Bool {
        Date().timeIntervalSince1970 - updatedAt < 6 * 3600
    }
}

/// 手机 → 手表同步的首条极简拍板卡（供手表 1 秒拍板或 Apple Pay 个人/代购 2 选 1 分账使用）。
struct WatchDecisionCard: Codable, Equatable, Identifiable {
    var id: String
    var kind: String // "butler" | "draft" | "handoff" | "apple_pay"
    var title: String
    var detail: String
    var confirmLabel: String
    var secondaryLabel: String

    enum CodingKeys: String, CodingKey {
        case id, kind, title, detail, confirmLabel, secondaryLabel
    }

    init(
        id: String,
        kind: String,
        title: String,
        detail: String,
        confirmLabel: String,
        secondaryLabel: String = "留电脑"
    ) {
        self.id = id
        self.kind = kind
        self.title = title
        self.detail = detail
        self.confirmLabel = confirmLabel
        self.secondaryLabel = secondaryLabel
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        kind = try c.decode(String.self, forKey: .kind)
        title = try c.decode(String.self, forKey: .title)
        detail = try c.decodeIfPresent(String.self, forKey: .detail) ?? ""
        confirmLabel = try c.decodeIfPresent(String.self, forKey: .confirmLabel) ?? "确认"
        secondaryLabel = try c.decodeIfPresent(String.self, forKey: .secondaryLabel) ?? "留电脑"
    }
}

/// 与已完成 `.m4a` 同名落盘的 `.json` 元数据，确保手表重启或断连重传时不丢时间戳、重点标记与秒级书签。
struct WatchSegmentSidecar: Codable, Equatable {
    var id: String
    var start: TimeInterval
    var end: TimeInterval
    var flagged: Bool
    var bookmarks: [Double] = []

    enum CodingKeys: String, CodingKey {
        case id, start, end, flagged, bookmarks
    }

    init(id: String, start: TimeInterval, end: TimeInterval, flagged: Bool, bookmarks: [Double] = []) {
        self.id = id
        self.start = start
        self.end = end
        self.flagged = flagged
        self.bookmarks = bookmarks
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        start = try c.decode(TimeInterval.self, forKey: .start)
        end = try c.decode(TimeInterval.self, forKey: .end)
        flagged = try c.decodeIfPresent(Bool.self, forKey: .flagged) ?? false
        bookmarks = try c.decodeIfPresent([Double].self, forKey: .bookmarks) ?? []
    }

    var metadataDict: [String: Any] {
        var dict: [String: Any] = [
            WatchTransfer.id: id,
            WatchTransfer.start: start,
            WatchTransfer.end: end,
            WatchTransfer.flagged: flagged,
        ]
        if !bookmarks.isEmpty {
            dict[WatchTransfer.bookmarks] = bookmarks
        }
        return dict
    }

    static func from(metadata: [String: Any]) -> WatchSegmentSidecar? {
        guard let id = metadata[WatchTransfer.id] as? String,
              let start = metadata[WatchTransfer.start] as? Double,
              let end = metadata[WatchTransfer.end] as? Double else {
            return nil
        }
        let flagged = (metadata[WatchTransfer.flagged] as? Bool) ?? false
        let bookmarks = (metadata[WatchTransfer.bookmarks] as? [Double]) ?? []
        return WatchSegmentSidecar(id: id, start: start, end: end, flagged: flagged, bookmarks: bookmarks)
    }
}

/// 手表 `Documents/Segments` 目录的持久化管理、补传恢复与容量上限保护。
enum WatchSegmentRecovery {
    static func audioURL(for id: String, in dir: URL) -> URL {
        dir.appendingPathComponent(id + ".m4a")
    }

    static func sidecarURL(for id: String, in dir: URL) -> URL {
        dir.appendingPathComponent(id + ".json")
    }

    static func sidecarURL(forAudio audioURL: URL) -> URL {
        audioURL.deletingPathExtension().appendingPathExtension("json")
    }

    static func writeSidecar(_ sidecar: WatchSegmentSidecar, in dir: URL) throws {
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let data = try JSONEncoder().encode(sidecar)
        try data.write(to: sidecarURL(for: sidecar.id, in: dir), options: [.atomic])
    }

    static func readSidecar(forAudio audioURL: URL) -> WatchSegmentSidecar? {
        guard let data = try? Data(contentsOf: sidecarURL(forAudio: audioURL)) else { return nil }
        return try? JSONDecoder().decode(WatchSegmentSidecar.self, from: data)
    }

    /// 扫描目录中已完成但尚未在 `WCSession.outstandingFileTransfers` 排队的录音段。
    static func pendingSegmentsToEnqueue(
        in dir: URL,
        activeSegmentID: String?,
        outstandingFileURLs: [URL]
    ) -> [(audioURL: URL, sidecar: WatchSegmentSidecar)] {
        let fm = FileManager.default
        guard let files = try? fm.contentsOfDirectory(
            at: dir,
            includingPropertiesForKeys: [.fileSizeKey, .creationDateKey, .contentModificationDateKey],
            options: [.skipsHiddenFiles]
        ) else {
            return []
        }
        let inFlightPaths = Set(outstandingFileURLs.map { $0.standardizedFileURL.path })
        var ready: [(audioURL: URL, sidecar: WatchSegmentSidecar)] = []

        for url in files where url.pathExtension.lowercased() == "m4a" {
            let id = url.deletingPathExtension().lastPathComponent
            if id == activeSegmentID { continue }
            if inFlightPaths.contains(url.standardizedFileURL.path) { continue }

            if let sidecar = readSidecar(forAudio: url) {
                ready.append((url, sidecar))
                continue
            }

            // 异常断电缺少 sidecar：有效音频则按文件时间戳兜底重建 sidecar，空壳残片直接清理
            let vals = try? url.resourceValues(forKeys: [.fileSizeKey, .creationDateKey, .contentModificationDateKey])
            let size = vals?.fileSize ?? 0
            if size > 1024 {
                let end = vals?.contentModificationDate ?? Date()
                let start = vals?.creationDate ?? end.addingTimeInterval(-WatchTransfer.segmentSeconds)
                let rebuilt = WatchSegmentSidecar(
                    id: id,
                    start: min(start.timeIntervalSince1970, end.timeIntervalSince1970 - 2),
                    end: end.timeIntervalSince1970,
                    flagged: false
                )
                try? writeSidecar(rebuilt, in: dir)
                ready.append((url, rebuilt))
            } else {
                try? fm.removeItem(at: url)
            }
        }

        return ready.sorted { $0.sidecar.start < $1.sidecar.start }
    }

    /// 统计目录中所有待传的已完成片段总数（含正在传输中和等待入队的）。
    static func countCompletedSegments(in dir: URL, activeSegmentID: String?) -> Int {
        guard let files = try? FileManager.default.contentsOfDirectory(at: dir, includingPropertiesForKeys: nil, options: [.skipsHiddenFiles]) else {
            return 0
        }
        return files.filter {
            $0.pathExtension.lowercased() == "m4a" && $0.deletingPathExtension().lastPathComponent != activeSegmentID
        }.count
    }

    /// 传输成功（error == nil）后同时删除 `.m4a` 与同名 `.json` sidecar。
    static func removeCompletedSegment(audioURL: URL) {
        let fm = FileManager.default
        try? fm.removeItem(at: audioURL)
        try? fm.removeItem(at: sidecarURL(forAudio: audioURL))
    }

    /// 限制手表积压上限（默认 96 段 ≈ 16 小时），超限时优先淘汰最旧的非星标段。
    static func enforceStorageCap(
        in dir: URL,
        activeSegmentID: String?,
        maxSegments: Int = WatchTransfer.maxBufferedSegments
    ) {
        guard maxSegments > 0 else { return }
        let fm = FileManager.default
        guard let files = try? fm.contentsOfDirectory(at: dir, includingPropertiesForKeys: [.contentModificationDateKey], options: [.skipsHiddenFiles]) else {
            return
        }
        let m4aFiles = files.filter {
            $0.pathExtension.lowercased() == "m4a" && $0.deletingPathExtension().lastPathComponent != activeSegmentID
        }
        guard m4aFiles.count > maxSegments else { return }

        let entries: [(url: URL, start: TimeInterval, flagged: Bool)] = m4aFiles.map { url in
            if let sc = readSidecar(forAudio: url) {
                return (url, sc.start, sc.flagged)
            }
            let mod = (try? url.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate) ?? .distantPast
            return (url, mod.timeIntervalSince1970, false)
        }
        // 非星标排前面、时间越早排越前
        let sorted = entries.sorted { lhs, rhs in
            if lhs.flagged != rhs.flagged { return !lhs.flagged }
            return lhs.start < rhs.start
        }
        let excess = m4aFiles.count - maxSegments
        for victim in sorted.prefix(excess) {
            removeCompletedSegment(audioURL: victim.url)
        }
    }

    /// 启动时顺手清理旧版残留在 `temporaryDirectory` 里的 `watch-*.m4a`。
    static func cleanupLegacyTempFiles(in tempDir: URL) {
        let fm = FileManager.default
        guard let files = try? fm.contentsOfDirectory(at: tempDir, includingPropertiesForKeys: nil, options: [.skipsHiddenFiles]) else {
            return
        }
        for url in files where url.lastPathComponent.hasPrefix("watch-") && url.pathExtension.lowercased() == "m4a" {
            try? fm.removeItem(at: url)
        }
    }
}
