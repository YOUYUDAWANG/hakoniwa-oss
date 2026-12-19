import Foundation
import WatchConnectivity

/// 接收手表传来的 10 分钟录音片段、实时运行状态，并支持从手机远程通知手表开始/停止采集。
final class WatchReceiver: NSObject, ObservableObject, WCSessionDelegate {
    @Published private(set) var paired = false
    @Published private(set) var appInstalled = false
    @Published private(set) var watchRecording = false
    @Published private(set) var watchSince: Date?
    @Published private(set) var watchPendingTransfers: Int = 0
    @Published private(set) var watchSentToday: Int = 0
    @Published private(set) var watchPausedByLowBattery = false
    @Published private(set) var watchNeedsAttention = false
    @Published private(set) var watchBookmarksCount: Int = 0

    /// 收到一段已落入 Recordings 目录的录音
    var onSegment: ((Segment) -> Void)?
    /// 收到手表第 2 页「跟虹夏说一句」速记文本
    var onQuickNote: ((String) -> Void)?
    /// 收到带贴身感知摘要的手表速记
    var onQuickNoteWithSensor: ((_ text: String, _ sensorSummary: String?) -> Void)?
    /// 收到手表 24h 流并行切出的「抬腕即说 / 对讲」短语音文件
    var onUtteranceFile: ((_ url: URL, _ id: String, _ source: String, _ sensorSummary: String?) -> Void)?
    /// 收到手表专注/出门节拍器操作
    var onFocusAction: ((_ action: String, _ sessionId: String) -> Void)?
    /// 收到手表 1 秒拍板操作
    var onDecisionAction: ((_ kind: String, _ id: String, _ approve: Bool) -> Void)?
    /// 收到手表贴身感知实时快照
    var onSensorSnapshot: ((WatchSensorSnapshot) -> Void)?
    /// 收到手表静音快捷锚点（出门/干活/节律）
    var onQuickAnchor: ((_ kind: String, _ at: Date) -> Void)?
    /// 收到手表即时时间书签（操作按钮 / 双指互点）
    var onBookmark: ((_ id: String, _ recordedAt: Date, _ segmentId: String, _ offsetSec: Double) -> Void)?
    /// 收到手表第 2 页无字能量锚点
    var onEnergyAnchor: ((_ id: String, _ recordedAt: Date) -> Void)?
    /// 手表运行状态发生变化（供灵动岛与本地断录守护通知实时响应）
    var onStatusChanged: (() -> Void)?
    private let dir: URL
    private var handledQuickNoteIDs: Set<String> = []
    private var handledBookmarkIDs: Set<String> = []
    private var handledEnergyAnchorIDs: Set<String> = []
    private var handledUtteranceIDs: Set<String> = []
    private var handledFocusActionIDs: Set<String> = []
    private var handledDecisionActionIDs: Set<String> = []
    private var handledQuickAnchorIDs: Set<String> = []

    init(dir: URL) {
        self.dir = dir
        super.init()
    }

    #if DEBUG
    /// 设计验收截图用：摆出「手表正在运行」的样子，不碰真的手表。
    func applyDesignShot(recording: Bool, pending: Int = 0, sentToday: Int = 0) {
        paired = true
        watchRecording = recording
        watchSince = recording ? Date().addingTimeInterval(-3725) : nil
        watchPendingTransfers = pending
        watchSentToday = sentToday
    }
    #endif

    func activate() {
        guard WCSession.isSupported() else { return }
        WCSession.default.delegate = self
        WCSession.default.activate()
    }

    /// 从手机远程遥控手表开始或停止采集（实时可达时立即唤醒，不可达时写进最新上下文待手表唤醒执行）。
    func setWatchRecording(_ start: Bool) {
        sendRemoteCommand(start ? "start" : "stop")
    }

    /// 从手机为手表当前正在录的片段打秒级重点书签。
    func flagCurrentWatchSegment() {
        sendRemoteCommand("flag")
    }

    private var lastPushedReplyID: String = ""
    // 只标记激活期间错过的台面更新；不缓存第二份日程，也不重放聊天。
    @MainActor private var scheduleAwaitingActivation = false

    /// 把虹夏最新回复、下一条日程、进行中的专注节拍、首条拍板卡与实时天气轻推给手表。
    /// 若手表此刻暗屏不可直达，全新回复额外走 `transferUserInfo` 队列保送，确保手表后台及时收达并播报。
    @MainActor
    func pushPhoneSummary(
        herLatestReply: String?,
        herReplyId: String? = nil,
        schedule: WatchSchedule? = nil,
        updateSchedule: Bool = true,
        focus: WatchFocusSnapshot? = nil,
        topDecision: WatchDecisionCard? = nil,
        weather: WatchWeatherSnapshot? = nil
    ) {
        guard WCSession.isSupported() else { return }
        guard WCSession.default.activationState == .activated else {
            if updateSchedule { scheduleAwaitingActivation = true }
            return
        }
        var payload = WCSession.default.applicationContext
        var isNewReply = false
        if let herLatestReply, !herLatestReply.isEmpty {
            payload[WatchTransfer.herLatestReply] = String(herLatestReply.prefix(140))
            let rid = (herReplyId?.isEmpty == false ? herReplyId! : herLatestReply)
            payload[WatchTransfer.herReplyId] = rid
            if rid != lastPushedReplyID {
                lastPushedReplyID = rid
                isNewReply = true
            }
        }
        if updateSchedule { WatchTransfer.setSchedule(schedule, in: &payload) }
        if let focus, let data = try? JSONEncoder().encode(focus), let json = String(data: data, encoding: .utf8) {
            payload[WatchTransfer.focusSnapshotJSON] = json
        } else {
            payload[WatchTransfer.focusSnapshotJSON] = ""
        }
        if let topDecision, let data = try? JSONEncoder().encode(topDecision), let json = String(data: data, encoding: .utf8) {
            payload[WatchTransfer.topDecisionJSON] = json
        } else {
            payload[WatchTransfer.topDecisionJSON] = ""
        }
        if let weather, let data = try? JSONEncoder().encode(weather), let json = String(data: data, encoding: .utf8) {
            payload[WatchTransfer.weatherSnapshotJSON] = json
        }
        // 同步服务器地址、本人会话与长期 API Key 给手表钥匙串，让手表脱离锁屏 iPhone 也能直接对话虹夏并直传健康数据
        if let srv = UserDefaults.standard.string(forKey: "server"), !srv.isEmpty {
            payload[WatchTransfer.watchDirectServer] = srv
        } else if let infoSrv = Bundle.main.object(forInfoDictionaryKey: "HibiServer") as? String, !infoSrv.isEmpty {
            payload[WatchTransfer.watchDirectServer] = infoSrv
        }
        if let tok = Keychain.get("hk_session"), !tok.isEmpty {
            payload[WatchTransfer.watchDirectSession] = tok
        }
        let apiKey = (Keychain.get("apiKey") ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let resolvedKey = !apiKey.isEmpty
            ? apiKey
            : ((Bundle.main.object(forInfoDictionaryKey: "HibiAPIKey") as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if !resolvedKey.isEmpty {
            payload[WatchTransfer.watchDirectAPIKey] = resolvedKey
        }
        let sent = (try? WCSession.default.updateApplicationContext(payload)) != nil
        if updateSchedule { scheduleAwaitingActivation = !sent }
        if WCSession.default.isReachable {
            WCSession.default.sendMessage(payload, replyHandler: nil, errorHandler: nil)
        } else if isNewReply, let herLatestReply, !herLatestReply.isEmpty {
            WCSession.default.transferUserInfo([
                WatchTransfer.herLatestReply: String(herLatestReply.prefix(140)),
                WatchTransfer.herReplyId: lastPushedReplyID,
            ])
        }
    }

    private func sendRemoteCommand(_ command: String) {
        guard WCSession.isSupported(), WCSession.default.activationState == .activated else { return }
        var payload = WCSession.default.applicationContext
        payload[WatchTransfer.command] = command
        payload[WatchTransfer.commandId] = UUID().uuidString
        if WCSession.default.isReachable {
            WCSession.default.sendMessage(payload, replyHandler: nil, errorHandler: nil)
        }
        try? WCSession.default.updateApplicationContext(payload)
    }

    func session(_ session: WCSession, activationDidCompleteWith state: WCSessionActivationState, error: Error?) {
        refresh(session)
        apply(session.receivedApplicationContext)
        if state == .activated {
            // 与日程推送串行读改写 applicationContext，避免激活时把旧日程写回。
            Task { @MainActor [weak self] in
                guard let self else { return }
                self.pushDirectCredentialsIfAvailable()
                guard self.scheduleAwaitingActivation, WCSession.default.activationState == .activated else { return }
                let desk = SharedSpaceBridge.shared.loadDeskSnapshot()
                var payload = WCSession.default.applicationContext
                WatchTransfer.setSchedule(desk.flatMap { WatchSchedule.from($0, at: Date()) }, in: &payload)
                if (try? WCSession.default.updateApplicationContext(payload)) != nil {
                    self.scheduleAwaitingActivation = false
                }
            }
        }
    }

    /// 激活瞬间立即把当前服务器地址、本人会话与长期 API Key 同步到手表钥匙串，无需等前台全部接口刷完。
    @MainActor
    func pushDirectCredentialsIfAvailable() {
        guard WCSession.isSupported(), WCSession.default.activationState == .activated else { return }
        let srv = (UserDefaults.standard.string(forKey: "server")
            ?? (Bundle.main.object(forInfoDictionaryKey: "HibiServer") as? String)
            ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let tok = (Keychain.get("hk_session") ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let savedKey = (Keychain.get("apiKey") ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let key = !savedKey.isEmpty
            ? savedKey
            : ((Bundle.main.object(forInfoDictionaryKey: "HibiAPIKey") as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !srv.isEmpty, (!tok.isEmpty || !key.isEmpty) else { return }
        var payload = WCSession.default.applicationContext
        var directMsg: [String: Any] = [WatchTransfer.watchDirectServer: srv]
        payload[WatchTransfer.watchDirectServer] = srv
        if !tok.isEmpty {
            payload[WatchTransfer.watchDirectSession] = tok
            directMsg[WatchTransfer.watchDirectSession] = tok
        }
        if !key.isEmpty {
            payload[WatchTransfer.watchDirectAPIKey] = key
            directMsg[WatchTransfer.watchDirectAPIKey] = key
        }
        try? WCSession.default.updateApplicationContext(payload)
        if WCSession.default.isReachable {
            WCSession.default.sendMessage(directMsg, replyHandler: nil, errorHandler: nil)
        }
    }

    func sessionWatchStateDidChange(_ session: WCSession) { refresh(session) }
    func sessionDidBecomeInactive(_ session: WCSession) {}
    func sessionDidDeactivate(_ session: WCSession) { session.activate() }

    func session(_ session: WCSession, didReceiveApplicationContext ctx: [String: Any]) { apply(ctx) }
    func session(_ session: WCSession, didReceiveMessage message: [String: Any]) {
        if handleInlineUtteranceIfPresent(message) { return }
        apply(message)
    }
    func session(_ session: WCSession, didReceiveMessage message: [String: Any], replyHandler: @escaping ([String: Any]) -> Void) {
        if message[WatchTransfer.utteranceAudioData] != nil {
            let saved = handleInlineUtteranceIfPresent(message)
            replyHandler(["ok": saved, "accepted": saved])
            return
        }
        apply(message)
        replyHandler(["ok": true])
    }
    func session(_ session: WCSession, didReceiveUserInfo userInfo: [String: Any] = [:]) {
        apply(userInfo)
    }

    /// 供锁屏后台唤醒时接收手表 `sendMessage` 内联短音频（写入临时箱后直接触发 `onUtteranceFile` 并幂等去重）。
    @discardableResult
    func handleInlineUtteranceIfPresent(_ message: [String: Any]) -> Bool {
        guard let audioData = message[WatchTransfer.utteranceAudioData] as? Data, !audioData.isEmpty else {
            return false
        }
        let uttId = (message[WatchTransfer.utteranceId] as? String) ?? UUID().uuidString
        let source = (message[WatchTransfer.utteranceSource] as? String) ?? "raise_to_speak"
        let sensor = message[WatchTransfer.utteranceSensorSummary] as? String
        let uttDir = FileManager.default.temporaryDirectory.appendingPathComponent("WatchUtterancesInbox", isDirectory: true)
        try? FileManager.default.createDirectory(at: uttDir, withIntermediateDirectories: true)
        // 内联与文件投递可能同时到达。重复件只能删除自己的副本。
        let dest = uttDir.appendingPathComponent("\(UUID().uuidString).m4a")
        do {
            try audioData.write(to: dest, options: [.atomic])
        } catch {
            return false
        }
        DispatchQueue.main.async {
            guard !self.handledUtteranceIDs.contains(uttId) else {
                try? FileManager.default.removeItem(at: dest)
                return
            }
            self.handledUtteranceIDs.insert(uttId)
            self.onUtteranceFile?(dest, uttId, source, sensor)
        }
        return true
    }

    func session(_ session: WCSession, didReceive file: WCSessionFile) {
        // 这个回调返回后系统就会删掉临时文件，必须当场挪走
        let meta = file.metadata ?? [:]
        if (meta[WatchTransfer.utteranceClip] as? Bool) == true {
            let uttId = (meta[WatchTransfer.utteranceId] as? String) ?? UUID().uuidString
            let source = (meta[WatchTransfer.utteranceSource] as? String) ?? "raise_to_speak"
            let sensor = meta[WatchTransfer.utteranceSensorSummary] as? String
            let uttDir = FileManager.default.temporaryDirectory.appendingPathComponent("WatchUtterancesInbox", isDirectory: true)
            try? FileManager.default.createDirectory(at: uttDir, withIntermediateDirectories: true)
            let dest = uttDir.appendingPathComponent("\(UUID().uuidString).m4a")
            do {
                try FileManager.default.moveItem(at: file.fileURL, to: dest)
            } catch {
                return
            }
            DispatchQueue.main.async {
                guard !self.handledUtteranceIDs.contains(uttId) else {
                    try? FileManager.default.removeItem(at: dest)
                    return
                }
                self.handledUtteranceIDs.insert(uttId)
                self.onUtteranceFile?(dest, uttId, source, sensor)
            }
            return
        }

        guard let sidecar = WatchSegmentSidecar.from(metadata: meta) else { return }
        let name = sidecar.id + ".m4a"
        let dest = dir.appendingPathComponent(name)
        try? FileManager.default.removeItem(at: dest)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        do {
            try FileManager.default.moveItem(at: file.fileURL, to: dest)
        } catch {
            return
        }
        let seg = Segment(
            id: sidecar.id,
            device: .watch,
            startedAt: Date(timeIntervalSince1970: sidecar.start),
            endedAt: Date(timeIntervalSince1970: sidecar.end),
            fileName: name,
            flagged: sidecar.flagged,
            bookmarks: sidecar.bookmarks
        )
        DispatchQueue.main.async { self.onSegment?(seg) }
    }

    private func refresh(_ s: WCSession) {
        let p = s.isPaired, i = s.isWatchAppInstalled
        DispatchQueue.main.async {
            self.paired = p
            self.appInstalled = i
        }
    }

    private func apply(_ ctx: [String: Any]) {
        if let rawNote = ctx[WatchTransfer.quickNoteText] as? String {
            let note = rawNote.trimmingCharacters(in: .whitespacesAndNewlines)
            let noteId = (ctx[WatchTransfer.quickNoteId] as? String) ?? note
            let sensor = ctx[WatchTransfer.utteranceSensorSummary] as? String
            if !note.isEmpty {
                DispatchQueue.main.async {
                    guard !self.handledQuickNoteIDs.contains(noteId) else { return }
                    self.handledQuickNoteIDs.insert(noteId)
                    if let handler = self.onQuickNoteWithSensor {
                        handler(note, sensor)
                    } else {
                        self.onQuickNote?(note)
                    }
                }
            }
        }

        if let fAct = ctx[WatchTransfer.focusAction] as? String, !fAct.isEmpty {
            let fid = (ctx[WatchTransfer.focusActionId] as? String) ?? "\(fAct)-\(Date().timeIntervalSince1970)"
            let sid = (ctx[WatchTransfer.focusSessionId] as? String) ?? ""
            DispatchQueue.main.async {
                guard !self.handledFocusActionIDs.contains(fid) else { return }
                self.handledFocusActionIDs.insert(fid)
                self.onFocusAction?(fAct, sid)
            }
        }

        if let dAct = ctx[WatchTransfer.decisionAction] as? String,
           let dKind = ctx[WatchTransfer.decisionKind] as? String,
           let dId = ctx[WatchTransfer.decisionId] as? String,
           !dAct.isEmpty, !dId.isEmpty {
            let aid = (ctx[WatchTransfer.decisionActionId] as? String) ?? "\(dKind)-\(dId)-\(dAct)"
            let approve = (dAct == "approve")
            DispatchQueue.main.async {
                guard !self.handledDecisionActionIDs.contains(aid) else { return }
                self.handledDecisionActionIDs.insert(aid)
                self.onDecisionAction?(dKind, dId, approve)
            }
        }

        if let sensorJSON = ctx[WatchTransfer.sensorSnapshotJSON] as? String,
           let data = sensorJSON.data(using: .utf8),
           let snap = try? JSONDecoder().decode(WatchSensorSnapshot.self, from: data) {
            DispatchQueue.main.async {
                self.onSensorSnapshot?(snap)
            }
        }

        if let anchorKind = ctx[WatchTransfer.quickAnchorKind] as? String, !anchorKind.isEmpty,
           let anchorTs = ctx[WatchTransfer.quickAnchorAt] as? Double {
            let aid = (ctx[WatchTransfer.quickAnchorId] as? String) ?? "\(anchorKind)-\(anchorTs)"
            DispatchQueue.main.async {
                guard !self.handledQuickAnchorIDs.contains(aid) else { return }
                self.handledQuickAnchorIDs.insert(aid)
                self.onQuickAnchor?(anchorKind, Date(timeIntervalSince1970: anchorTs))
            }
        }

        if let bmId = ctx[WatchTransfer.bookmarkEventId] as? String, !bmId.isEmpty,
           let recTs = ctx[WatchTransfer.bookmarkRecordedAt] as? Double {
            let segId = (ctx[WatchTransfer.bookmarkSegmentId] as? String) ?? ""
            let offSec = (ctx[WatchTransfer.bookmarkOffsetSec] as? Double) ?? 0.0
            DispatchQueue.main.async {
                guard !self.handledBookmarkIDs.contains(bmId) else { return }
                self.handledBookmarkIDs.insert(bmId)
                self.onBookmark?(bmId, Date(timeIntervalSince1970: recTs), segId, offSec)
            }
        }

        if let eaId = ctx[WatchTransfer.energyAnchorId] as? String, !eaId.isEmpty,
           let eaTs = ctx[WatchTransfer.energyAnchorAt] as? Double {
            DispatchQueue.main.async {
                guard !self.handledEnergyAnchorIDs.contains(eaId) else { return }
                self.handledEnergyAnchorIDs.insert(eaId)
                self.onEnergyAnchor?(eaId, Date(timeIntervalSince1970: eaTs))
            }
        }

        guard ctx[WatchTransfer.recording] != nil
                || ctx[WatchTransfer.pendingCount] != nil
                || ctx[WatchTransfer.sentTodayCount] != nil
                || ctx[WatchTransfer.pausedByLowBattery] != nil
                || ctx[WatchTransfer.needsAttention] != nil
                || ctx[WatchTransfer.currentBookmarksCount] != nil else { return }
        let rec = ctx[WatchTransfer.recording] as? Bool
        let since = (ctx[WatchTransfer.recordingSince] as? Double).map { Date(timeIntervalSince1970: $0) }
        let pending = ctx[WatchTransfer.pendingCount] as? Int
        let pausedBattery = ctx[WatchTransfer.pausedByLowBattery] as? Bool
        let attention = ctx[WatchTransfer.needsAttention] as? Bool
        let bookmarksCount = ctx[WatchTransfer.currentBookmarksCount] as? Int
        let sentToday: Int? = {
            guard let count = ctx[WatchTransfer.sentTodayCount] as? Int else { return nil }
            if let day = ctx[WatchTransfer.sentTodayDay] as? String, day != TimeFmt.day(Date()) {
                return 0
            }
            return count
        }()
        DispatchQueue.main.async {
            if let rec {
                self.watchRecording = rec
                self.watchSince = rec ? since : nil
            }
            if let pending { self.watchPendingTransfers = pending }
            if let sentToday { self.watchSentToday = sentToday }
            if let pausedBattery { self.watchPausedByLowBattery = pausedBattery }
            if let attention { self.watchNeedsAttention = attention }
            if let bookmarksCount { self.watchBookmarksCount = bookmarksCount }
            self.onStatusChanged?()
        }
    }
}
