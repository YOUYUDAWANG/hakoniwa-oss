import AVFoundation
import Foundation
import os
import WatchConnectivity
import WatchKit
#if canImport(WidgetKit)
import WidgetKit
#endif

/// Apple Watch Ultra 2 全天随身录音单例：
/// - 脱离 View 生命周期，采用 `UIBackgroundModes: [audio]` + 常驻 `AVAudioEngine` 无缝分段写盘保活，
///   **零 `HKWorkoutSession`、零健康权限打扰、零锻炼圆环污染**
/// - `Documents/Segments` 持久化 + `.json` sidecar（含精确秒级书签）+ 10 分钟不断流原子切段 + 传输确认后才删
/// - 通话/闹钟/Siri 中断 3 秒退避自愈 + 低电 `<15%` 自动保命暂停 / `≥30%` 充电自动续录
@MainActor
final class WatchRecorder: NSObject, ObservableObject {
    static let shared = WatchRecorder()

    static let shouldBeRecordingKey = "watch.shouldBeRecording"
    private static let sentTodayCountKey = "watch.sentTodayCount"
    private static let sentTodayDayKey = "watch.sentTodayDay"
    private static let lastCommandIdKey = "watch.lastHandledCommandId"
    private static let herReplyKey = "watch.herLatestReply"
    private static let herReplyIdKey = "watch.herLatestReplyId"
    private static let nextScheduleKey = "watch.nextScheduleSummary"
    private static let focusSnapshotKey = "watch.activeFocusJSON"
    private static let topDecisionKey = "watch.topDecisionJSON"
    private static let weatherSnapshotKey = "watch.weatherSnapshotJSON"

    @Published private(set) var isRecording = false {
        didSet {
            #if DEBUG
            traceScreen(isRecording ? "全天开" : "全天关")
            #endif
        }
    }
    @Published private(set) var since: Date?
    @Published private(set) var currentFlagged = false
    @Published private(set) var currentBookmarksCount = 0
    @Published private(set) var pendingTransfers = 0
    @Published private(set) var sentTodayCount = 0
    @Published private(set) var micLevel: Float = 0
    @Published private(set) var pausedByLowBattery = false
    @Published private(set) var herLatestReply: String?
    @Published private(set) var lastReplyReceivedAt: Date?
    @Published private(set) var schedule: WatchSchedule?
    @Published private(set) var previousSchedule: String?
    @Published private(set) var spoken: String?
    @Published private(set) var recent: [WristEntry] = []
    @Published private(set) var decisionStatus: String?
    private let journal = URL.documentsDirectory.appendingPathComponent("wrist.json")
    @Published private(set) var savedAudio: [URL] = []
    private let outbox = URL.documentsDirectory.appendingPathComponent("WristNotes", isDirectory: true)

    private func keepAudio(_ url: URL) {
        do {
            try FileManager.default.createDirectory(at: outbox, withIntermediateDirectories: true)
            let destination = outbox.appendingPathComponent(url.lastPathComponent)
            let data = try Data(contentsOf: url)
            guard !data.isEmpty else { throw CocoaError(.fileReadCorruptFile) }
            try data.write(to: destination, options: [.atomic, .completeFileProtection])
            try? FileManager.default.removeItem(at: url)
            savedAudio.insert(destination, at: 0)
            lastQuickNoteStatus = "语音留在手表，可在最近重试"
        } catch { lastQuickNoteStatus = "语音未能保存" }
        WKInterfaceDevice.current().play(.failure)
    }

    func transcribeSaved(_ url: URL) async throws {
        guard savedAudio.contains(url),
              let text = await WatchDirectClient.shared.transcribe(try Data(contentsOf: url)),
              !text.isEmpty else { throw URLError(.cannotDecodeContentData) }
        let id = url.deletingPathExtension().lastPathComponent
        let date = try url.resourceValues(forKeys: [.creationDateKey]).creationDate ?? .now
        remember(.init(id: id, date: date, kind: .memo, text: text))
        guard recent.contains(where: { $0.id == id }) else { throw CocoaError(.fileWriteUnknown) }
        try removeSaved(url)
        lastQuickNoteStatus = nil
    }

    func removeSaved(_ url: URL) throws {
        guard savedAudio.contains(url) else { return }
        try FileManager.default.removeItem(at: url)
        savedAudio.removeAll { $0 == url }
    }

    private func remember(_ entry: WristEntry) {
        do {
            let previous = FileManager.default.fileExists(atPath: journal.path)
                ? try JSONDecoder().decode([WristEntry].self, from: Data(contentsOf: journal)) : []
            let updated = WristEntry.inserting(entry, into: previous)
            try JSONEncoder().encode(updated).write(to: journal, options: [.atomic, .completeFileProtection])
            recent = updated
        } catch {
            lastQuickNoteStatus = "手表未保存，请解锁后重试"
        }
    }

    func forget(_ entry: WristEntry) throws {
        let kept = recent.filter { $0.id != entry.id }
        try JSONEncoder().encode(kept).write(to: journal, options: [.atomic, .completeFileProtection])
        recent = kept
    }

    func archive(_ entry: WristEntry, text: String) async throws {
        guard entry.archived != true, recent.contains(entry) else { return }
        try await WatchDirectClient.shared.archive(entry, text: text)
        guard let index = recent.firstIndex(of: entry) else { return }
        var updated = recent
        updated[index].archived = true
        try JSONEncoder().encode(updated).write(to: journal, options: [.atomic, .completeFileProtection])
        recent = updated
    }

    private func receiveReply(_ text: String, id: String) {
        guard !id.isEmpty, id != lastHandledReplyID,
              !recent.contains(where: { $0.id == id }) else { return }
        if id.hasPrefix("msg-"), let number = Int(id.dropFirst(4)),
           lastHandledReplyID.hasPrefix("msg-"), let last = Int(lastHandledReplyID.dropFirst(4)),
           number < last { return }
        lastHandledReplyID = id
        herLatestReply = text
        lastReplyReceivedAt = Date()
        lastQuickNoteStatus = nil
        UserDefaults.standard.set(text, forKey: Self.herReplyKey)
        UserDefaults.standard.set(id, forKey: Self.herReplyIdKey)
        if id.hasPrefix("msg-") || id.hasPrefix("direct-") {
            remember(.init(id: id, date: .now, kind: .reply, text: text))
        }
        WatchVoiceSpeaker.shared.handleNewReply(text)
    }
    @Published private(set) var lastQuickNoteStatus: String?
    @Published private(set) var activeFocus: WatchFocusSnapshot?
    @Published private(set) var topDecision: WatchDecisionCard?
    @Published private(set) var weather: WatchWeatherSnapshot?
    @Published var error: String?

    /// 挂接在 24h 录音流（或未开 24h 录音时的临时单句麦）上的并行「抬腕即说 / 手动对讲」截片引擎
    let raiseToSpeak = WatchRaiseToSpeakEngine()

    /// 仅在真正停摆（低电暂停或本应运行却已中断）时亮起表盘隐蔽提醒态；正常待传排队不再报警
    var needsAttention: Bool {
        if pausedByLowBattery { return true }
        return !isRecording && UserDefaults.standard.bool(forKey: Self.shouldBeRecordingKey)
    }

    private var engine: AVAudioEngine?
    private var tempTalkActive = false {
        didSet {
            #if DEBUG
            traceScreen(tempTalkActive ? "临时麦请求" : "临时麦释放")
            #endif
        }
    }
    #if DEBUG
    static let probeKey = "watch.frontmostProbe"
    static let eventsKey = "watch.frontmostEvents"

    // 只在事件发生时采样，不启动定时器、后台任务或音频会话。
    func traceScreen(_ event: String) {
        let store = UserDefaults.standard
        guard store.bool(forKey: Self.probeKey) else { return }
        let battery = WKInterfaceDevice.current().batteryLevel
        let charge = battery < 0 ? "—" : "\(Int((battery * 100).rounded()))%"
        let mic = isRecording ? "全天" : tempTalkActive ? "临时" : "关"
        let stamp = Date.now.formatted(.dateTime.hour().minute().second())
        var rows = store.stringArray(forKey: Self.eventsKey) ?? []
        rows.append("\(stamp) \(event) \(charge) 麦:\(mic)")
        store.set(Array(rows.suffix(200)), forKey: Self.eventsKey)
    }
    #endif
    private var tempTalkStarting = false
    private let meteringLock = OSAllocatedUnfairLock(initialState: false)
    private var activeSegmentID: String?
    private var interruptedWhileRecording = false
    private var resumeTask: Task<Void, Never>?
    private var configChangeTask: Task<Void, Never>?
    private var watchdogTimer: Timer?
    private var didRestoreOnce = false
    private let link = WatchLink()

    let segmentsDir: URL = {
        let docs = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
        let dir = docs.appendingPathComponent("Segments", isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }()

    private lazy var writer: SeamlessAudioSegmentWriter = {
        let w = SeamlessAudioSegmentWriter(segmentsDir: segmentsDir, maxSegmentSeconds: WatchTransfer.segmentSeconds)
        w.onAutoRotated = { [weak self] _, next in
            Task { @MainActor [weak self] in
                guard let self else { return }
                self.activeSegmentID = next.id
                self.currentFlagged = next.flagged
                self.currentBookmarksCount = next.bookmarks.count
                self.evaluateBatteryGuard()
                self.enqueuePendingSegments()
                self.syncWidgetSnapshot(reload: true)
                Task { await WatchHealthSync.shared.syncNow(force: false) }
            }
        }
        w.onWriteError = { [weak self] err in
            Task { @MainActor [weak self] in
                self?.error = err.localizedDescription
            }
        }
        w.onPCM16kFrame = { [weak self] samples, db, now in
            self?.raiseToSpeak.ingestPCM16k(samples: samples, db: db, now: now)
        }
        return w
    }()

    static let audioSettings: [String: Any] = SeamlessAudioSegmentWriter.aacSettings

    private var lastHandledReplyID: String = UserDefaults.standard.string(forKey: WatchRecorder.herReplyIdKey) ?? ""
    private var lastSensorPushAt: Date = .distantPast
    private var lastPushedSensorSnapshot: WatchSensorSnapshot?

    private override init() {
        super.init()
        WKInterfaceDevice.current().isBatteryMonitoringEnabled = true
        herLatestReply = UserDefaults.standard.string(forKey: Self.herReplyKey)
        savedAudio = (try? FileManager.default.contentsOfDirectory(at: outbox, includingPropertiesForKeys: nil)) ?? []
        if let data = try? Data(contentsOf: journal) {
            recent = (try? JSONDecoder().decode([WristEntry].self, from: data)) ?? []
        }
        if let data = UserDefaults.standard.data(forKey: Self.nextScheduleKey) {
            schedule = try? JSONDecoder().decode(WatchSchedule.self, from: data)
        } else {
            previousSchedule = UserDefaults.standard.string(forKey: Self.nextScheduleKey)
        }
        if let rawFocus = UserDefaults.standard.data(forKey: Self.focusSnapshotKey),
           let focus = try? JSONDecoder().decode(WatchFocusSnapshot.self, from: rawFocus),
           focus.remainingSeconds > 0 {
            activeFocus = focus
        }
        if let rawDec = UserDefaults.standard.data(forKey: Self.topDecisionKey),
           let dec = try? JSONDecoder().decode(WatchDecisionCard.self, from: rawDec) {
            topDecision = dec
        }
        if let rawWeather = UserDefaults.standard.data(forKey: Self.weatherSnapshotKey),
           let w = try? JSONDecoder().decode(WatchWeatherSnapshot.self, from: rawWeather),
           w.isFresh {
            weather = w
        }
        refreshTodayCounterIfNeeded()
        raiseToSpeak.onUtteranceReady = { [weak self] fileURL, clipID, source in
            self?.sendUtteranceClip(fileURL: fileURL, clipID: clipID, source: source)
        }
        raiseToSpeak.onCaptureDropped = { [weak self] reason in
            self?.lastQuickNoteStatus = reason
        }
        raiseToSpeak.onNeedTempMic = { [weak self] needed in
            self?.setTemporaryTalkMic(needed: needed)
        }
        WatchSensorHub.shared.startIfNeeded()
        NotificationCenter.default.addObserver(
            self,
            selector: #selector(handleAudioInterruption(_:)),
            name: AVAudioSession.interruptionNotification,
            object: nil
        )
        NotificationCenter.default.addObserver(
            self,
            selector: #selector(handleEngineConfigChange(_:)),
            name: .AVAudioEngineConfigurationChange,
            object: nil
        )
        link.onSessionReady = { [weak self] in
            Task { @MainActor in
                self?.enqueuePendingSegments()
                self?.pushSensorSnapshotToPhone(force: false)
            }
        }
        link.onTransferFinished = { [weak self] fileURL, transferError in
            Task { @MainActor in self?.didFinishTransfer(url: fileURL, error: transferError) }
        }
        link.onRemoteCommand = { [weak self] cmd, cmdId in
            Task { @MainActor in await self?.handleRemoteCommand(cmd, commandId: cmdId) }
        }
        link.onPhoneSummary = { [weak self] dict in
            Task { @MainActor in self?.applyPhoneCompanionPayload(dict) }
        }
        link.activate()
        startWatchdogTimer()
    }

    #if DEBUG
    /// 设计验收：不碰麦克风，直接摆出截图要的状态。
    private func applyDesignShotState(_ state: String) {
        if state.contains("rec") {
            isRecording = true
            since = Date().addingTimeInterval(-3725)
            sentTodayCount = 21
            micLevel = 0.55
            herLatestReply = "记好了：晚饭 4500 日元记在今天，和华维的这次见面也写进他的档案了。"
        }
        if state.contains("mark") { currentFlagged = true; currentBookmarksCount = 2 }
        if state.contains("pend") { pendingTransfers = 3 }
        if state.contains("warn") { pausedByLowBattery = true }
        if state.contains("err") { error = "麦克风被别的应用占用，录音已暂停。回到表盘后会自动续录。" }
        let start = WatchDesignShot.date(Date()).addingTimeInterval(3600)
        schedule = state.contains("sched") ? WatchSchedule(start: start, expires: start, allDay: false, detail: "及川研组会汇报") : nil
        previousSchedule = nil
    }
    #endif

    func restoreIfNeeded() async {
        #if DEBUG
        if let state = WatchDesignShot.state {
            applyDesignShotState(state)
            return
        }
        #endif
        WatchSegmentRecovery.cleanupLegacyTempFiles(in: FileManager.default.temporaryDirectory)
        enqueuePendingSegments()
        guard !didRestoreOnce else { return }
        didRestoreOnce = true
        if UserDefaults.standard.bool(forKey: Self.shouldBeRecordingKey), !isRecording {
            await start()
        } else {
            syncWidgetSnapshot(reload: true)
        }
    }

    func handleIncomingURL(_ url: URL) async {
        guard WatchComplicationStore.parseRoute(from: url) == .start else { return }
        if !isRecording {
            await start()
        }
    }

    func start() async {
        guard !isRecording else { return }
        stopTemporaryTalkMic()
        error = nil
        pausedByLowBattery = false
        resumeTask?.cancel()
        configChangeTask?.cancel()
        interruptedWhileRecording = false
        UserDefaults.standard.set(true, forKey: Self.shouldBeRecordingKey)
        do {
            guard await AVAudioApplication.requestRecordPermission() else { throw WatchError.noMic }
            try activateAudioSession()
            let seg = try writer.startNewSession()
            activeSegmentID = seg.id
            currentFlagged = false
            currentBookmarksCount = 0
            try startEngineAndTap()
            isRecording = true
            since = Date()
            enqueuePendingSegments()
            publishStateToPhone()
            syncWidgetSnapshot(reload: true)
        } catch {
            self.error = error.localizedDescription
            stop(clearIntent: false)
        }
    }

    func stop(clearIntent: Bool = true) {
        if clearIntent {
            UserDefaults.standard.set(false, forKey: Self.shouldBeRecordingKey)
            pausedByLowBattery = false
        }
        interruptedWhileRecording = false
        resumeTask?.cancel()
        resumeTask = nil
        configChangeTask?.cancel()
        configChangeTask = nil
        stopEngineOnly()
        _ = writer.stopSession()
        activeSegmentID = nil
        currentFlagged = false
        currentBookmarksCount = 0
        if micLevel != 0 { micLevel = 0 }
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
        isRecording = false
        since = nil
        enqueuePendingSegments()
        publishStateToPhone()
        syncWidgetSnapshot(reload: true)
    }

    /// 切换或追加秒级书签（UI 点击 / 表盘双击 / Ultra 2 双指互点 / 操作按钮）
    func flag() {
        addBookmark(playHaptic: false)
    }

    /// 强制打上精确到秒的重点书签（幂等置 `flagged = true` 并追加相对当前段起点的秒级偏移）。
    @discardableResult
    func addBookmark(playHaptic: Bool = true) -> Double? {
        guard isRecording else { return nil }
        guard let offset = writer.addBookmark() else {
            WKInterfaceDevice.current().play(.failure)
            lastQuickNoteStatus = "没有可标记的录音"
            return nil
        }
        currentFlagged = true
        currentBookmarksCount += 1
        let bmId = "wbm-\(UUID().uuidString.prefix(12).lowercased())"
        let date = Date()
        let queued = link.sendBookmark(id: bmId, recordedAt: date.timeIntervalSince1970,
                                       segmentId: activeSegmentID ?? "", offsetSec: offset)
        remember(.init(id: bmId, date: date, kind: .bookmark, text: queued ? "等待转写" : "仅在手表标记"))
        if playHaptic {
            WKInterfaceDevice.current().play(.success)
        }
        publishStateToPhone()
        syncWidgetSnapshot(reload: true)
        return offset
    }

    /// 强制打上重点星标（供 Ultra 2 操作按钮与远程指令调用）
    func markImportant() {
        addBookmark(playHaptic: false)
    }

    /// 无论 24h 录音是否开启，一键开启中文/日文/英文真实音频对讲（支持常规对话 / 日语急救 / 查记忆）。
    func beginTalk(source: WatchUtteranceSource = .manualTalk) {
        guard !raiseToSpeak.isSending, !raiseToSpeak.isCapturing else { return }
        if !isRecording, AVAudioApplication.shared.recordPermission == .undetermined {
            Task { @MainActor [weak self] in
                let granted = await AVAudioApplication.requestRecordPermission()
                if granted {
                    self?.beginTalk(source: source)
                } else {
                    self?.error = WatchError.noMic.localizedDescription
                }
            }
            return
        }
        error = nil
        spoken = nil
        lastQuickNoteStatus = nil
        raiseToSpeak.beginManualCapture(source: source)
    }

    private func setTemporaryTalkMic(needed: Bool) {
        if needed {
            guard !isRecording, !tempTalkActive, !tempTalkStarting else { return }
            tempTalkStarting = true
            Task { @MainActor [weak self] in
                await self?.startTemporaryTalkMic()
            }
        } else {
            stopTemporaryTalkMic()
        }
    }

    private func startTemporaryTalkMic() async {
        defer { tempTalkStarting = false }
        guard !isRecording, !tempTalkActive else { return }
        guard await AVAudioApplication.requestRecordPermission() else {
            self.error = WatchError.noMic.localizedDescription
            self.raiseToSpeak.cancelCapture()
            return
        }
        guard raiseToSpeak.phase == .armed || raiseToSpeak.isCapturing else { return }
        guard !isRecording else { return }
        tempTalkActive = true
        do {
            try activateAudioSession()
            writer.startStreamOnly()
            try startEngineAndTap()
        } catch {
            self.error = error.localizedDescription
            stopTemporaryTalkMic()
            raiseToSpeak.finishCapture(reason: .stalled)
        }
    }

    private func stopTemporaryTalkMic() {
        guard tempTalkActive, !isRecording else { return }
        configChangeTask?.cancel()
        stopEngineOnly()
        writer.stopStreamOnly()
        tempTalkActive = false
        if micLevel != 0 { micLevel = 0 }
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    }

    /// 先展示转写。只有尚未提交对话时才能改走手机；速记不执行对话指令。
    private func sendUtteranceClip(fileURL: URL, clipID: String, source: WatchUtteranceSource) {
        WatchSensorHub.shared.updateAmbientDB(raiseToSpeak.ambientFloorDB)
        let sensorLine = WatchSensorHub.shared.snapshot.compactSummary
        let meta: [String: Any] = [
            WatchTransfer.utteranceClip: true,
            WatchTransfer.utteranceId: clipID,
            WatchTransfer.utteranceSource: source.rawValue,
            WatchTransfer.utteranceSensorSummary: sensorLine,
        ]
        spoken = nil
        if (WatchDirectClient.shared.isConfigured || source == .memo),
           let audioData = try? Data(contentsOf: fileURL),
           !audioData.isEmpty {
            lastQuickNoteStatus = "正在识别…"
            Task { @MainActor [weak self] in
                guard let self else { return }
                guard let text = await WatchDirectClient.shared.transcribe(audioData), !text.isEmpty else {
                    if source == .memo {
                        self.keepAudio(fileURL)
                        self.raiseToSpeak.completeSending(clipID: clipID)
                    } else {
                        self.fallbackRelayUtteranceToPhone(fileURL: fileURL, clipID: clipID, audioData: audioData, meta: meta)
                    }
                    return
                }
                self.spoken = text
                defer { self.raiseToSpeak.completeSending(clipID: clipID) }
                if source == .memo {
                    self.lastQuickNoteStatus = "已存到手表"
                    self.remember(.init(id: clipID, date: .now, kind: .memo, text: text))
                    if self.recent.contains(where: { $0.id == clipID }) {
                        try? FileManager.default.removeItem(at: fileURL)
                        WKInterfaceDevice.current().play(.success)
                    } else { self.keepAudio(fileURL) }
                    return
                }
                self.lastQuickNoteStatus = "等待回答…"
                if let resp = await WatchDirectClient.shared.sendVoiceTalk(
                    text: text,
                    source: source.rawValue,
                    sensorSummary: sensorLine
                ) {
                    try? FileManager.default.removeItem(at: fileURL)
                    if resp.ok && !["failed", "error", "cancelled"].contains(resp.status ?? "") {
                        let replyText = (resp.reply ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                        if !replyText.isEmpty {
                            let rid = resp.reply_id ?? "direct-\(clipID)"
                            self.lastQuickNoteStatus = nil
                            self.receiveReply(replyText, id: rid)
                        } else {
                            self.lastQuickNoteStatus = "虹夏已在后台处理…"
                            WKInterfaceDevice.current().play(.click)
                        }
                    } else {
                        self.lastQuickNoteStatus = resp.error ?? "未完成，请查看对话"
                        WKInterfaceDevice.current().play(.failure)
                    }
                    return
                }
                // 请求有可能已经执行，不能再通过手机提交第二遍。
                self.lastQuickNoteStatus = "送达未确认，请核对对话"
                self.remember(.init(id: clipID, date: .now, kind: .unsent, text: text))
                if self.recent.contains(where: { $0.id == clipID }) { try? FileManager.default.removeItem(at: fileURL) }
            }
            return
        }
        if source == .memo {
            keepAudio(fileURL)
            raiseToSpeak.completeSending(clipID: clipID)
            return
        }
        let audioData = try? Data(contentsOf: fileURL)
        fallbackRelayUtteranceToPhone(fileURL: fileURL, clipID: clipID, audioData: audioData, meta: meta)
    }

    private func fallbackRelayUtteranceToPhone(fileURL: URL, clipID: String, audioData: Data?, meta: [String: Any]) {
        lastQuickNoteStatus = "等待手机接收…"
        if let audioData,
           !audioData.isEmpty,
           audioData.count <= WatchTransfer.maxInlineUtteranceBytes,
           link.isReachable {
            var inlinePayload = meta
            inlinePayload[WatchTransfer.utteranceAudioData] = audioData
            link.sendImmediateMessage(
                inlinePayload,
                onAccepted: { [weak self] in
                    try? FileManager.default.removeItem(at: fileURL)
                    Task { @MainActor [weak self] in
                        self?.lastQuickNoteStatus = "手机已接收"
                        self?.raiseToSpeak.completeSending(clipID: clipID)
                    }
                },
                onFallbackNeeded: { [weak self] in
                    Task { @MainActor [weak self] in
                        if self?.link.transfer(file: fileURL, metadata: meta) != true { self?.keepAudio(fileURL) }
                        self?.raiseToSpeak.completeSending(clipID: clipID)
                    }
                }
            )
            return
        }
        if !link.transfer(file: fileURL, metadata: meta) { keepAudio(fileURL) }
        link.sendWakePing(clipID)
        raiseToSpeak.completeSending(clipID: clipID)
    }

    func endFocus() {
        guard let focus = activeFocus else { return }
        link.sendReliablePayload([
            WatchTransfer.focusAction: "end",
            WatchTransfer.focusActionId: UUID().uuidString,
            WatchTransfer.focusSessionId: focus.sessionId
        ]) { [weak self] delivered in
            Task { @MainActor in
                guard let self, self.activeFocus?.sessionId == focus.sessionId else { return }
                self.decisionStatus = delivered ? "收尾请求已交给手机" : "未确认，请在手机核对"
                WKInterfaceDevice.current().play(delivered ? .click : .failure)
            }
        }
    }

    /// 腕上 1 秒拍板（确认放行 / 留到电脑）；投递失败时回滚恢复原卡片并给出 `.failure` 震动反馈，杜绝静默假成功。
    func triggerDecisionAction(_ card: WatchDecisionCard, approve: Bool) {
        guard topDecision == card else { return }
        decisionStatus = "正在交给手机…"
        let actionID = "da-" + UUID().uuidString.prefix(10).lowercased()
        let previous = topDecision
        topDecision = nil
        UserDefaults.standard.removeObject(forKey: Self.topDecisionKey)

        let payload: [String: Any] = [
            WatchTransfer.decisionAction: approve ? "approve" : "defer",
            WatchTransfer.decisionActionId: actionID,
            WatchTransfer.decisionId: card.id,
            WatchTransfer.decisionKind: card.kind,
        ]
        link.sendReliablePayload(payload) { [weak self] delivered in
            Task { @MainActor [weak self] in
                guard let self else { return }
                if delivered {
                    self.decisionStatus = "手机已接收"
                    // WCSession 只确认手机收到，不能代表记账或审批成功。
                    WKInterfaceDevice.current().play(.click)
                } else {
                    self.decisionStatus = "未确认，请在手机核对"
                    if self.topDecision == nil {
                        let restored = previous ?? card
                        self.topDecision = restored
                        if let data = try? JSONEncoder().encode(restored) {
                            UserDefaults.standard.set(data, forKey: Self.topDecisionKey)
                        }
                    }
                    WKInterfaceDevice.current().play(.failure)
                }
            }
        }
    }

    /// 将手表贴身传感器快照推送给箱庭（每 3 分钟节流 + 变化检测，优先手表直连云端，失败则回退给手机中转）。
    func pushSensorSnapshotToPhone(force: Bool = false) {
        let now = Date()
        let elapsed = now.timeIntervalSince(lastSensorPushAt)
        guard force || elapsed >= 180 else { return }
        WatchSensorHub.shared.updateAmbientDB(raiseToSpeak.ambientFloorDB)
        let snap = WatchSensorHub.shared.snapshot
        if !force, !Self.shouldSendSensorSnapshot(previous: lastPushedSensorSnapshot, current: snap, elapsed: elapsed) {
            return
        }
        lastSensorPushAt = now
        lastPushedSensorSnapshot = snap
        let fallbackRelay: () -> Void = { [weak self] in
            guard let data = try? JSONEncoder().encode(snap),
                  let json = String(data: data, encoding: .utf8) else { return }
            self?.link.sendPayload([WatchTransfer.sensorSnapshotJSON: json])
        }
        if WatchDirectClient.shared.isHealthDirectConfigured {
            Task {
                let ok = await WatchDirectClient.shared.pushSensorSnapshot(snap)
                if !ok {
                    await MainActor.run { fallbackRelay() }
                }
            }
        } else {
            fallbackRelay()
        }
    }

    static func shouldSendSensorSnapshot(
        previous: WatchSensorSnapshot?,
        current: WatchSensorSnapshot,
        elapsed: TimeInterval,
        heartbeatInterval: TimeInterval = 600
    ) -> Bool {
        guard let prev = previous else { return true }
        if elapsed >= heartbeatInterval { return true }
        if prev.heartRate != current.heartRate { return true }
        if prev.hrvMs != current.hrvMs { return true }
        if prev.stepsToday != current.stepsToday { return true }
        if prev.activityState != current.activityState { return true }
        if let a = prev.ambientDb, let b = current.ambientDb, abs(a - b) >= 3 { return true }
        if (prev.ambientDb == nil) != (current.ambientDb == nil) { return true }
        return false
    }

    /// 前台亮屏且位于第 2 页时按需开启实时分贝计算；第 1 页表盘、垂腕或后台 0 主线程派发。
    func setMeteringActive(_ active: Bool) {
        meteringLock.withLock { $0 = active }
        if !active, micLevel != 0 {
            micLevel = 0
        }
    }

    // MARK: - 电量自适应与防哑火守护

    private func startWatchdogTimer() {
        watchdogTimer?.invalidate()
        watchdogTimer = Timer.scheduledTimer(withTimeInterval: 60, repeats: true) { [weak self] _ in
            Task { @MainActor [weak self] in
                guard let self else { return }
                self.evaluateBatteryGuard()
                if let focus = self.activeFocus, focus.remainingSeconds == 0 {
                    self.activeFocus = nil
                    UserDefaults.standard.removeObject(forKey: Self.focusSnapshotKey)
                }
                self.pushSensorSnapshotToPhone(force: false)
            }
        }
    }

    func evaluateBatteryGuard() {
        let dev = WKInterfaceDevice.current()
        dev.isBatteryMonitoringEnabled = true
        let raw = dev.batteryLevel
        guard raw >= 0 else { return }
        let pct = Int((raw * 100).rounded())
        let isCharging = dev.batteryState == .charging || dev.batteryState == .full

        if isRecording, !isCharging, pct < 15 {
            pausedByLowBattery = true
            error = "电量低于 15% 已暂停，充电至 30% 自动续录"
            stop(clearIntent: false)
            WKInterfaceDevice.current().play(.notification)
            return
        }
        if pausedByLowBattery, (isCharging || pct >= 30), !isRecording,
           UserDefaults.standard.bool(forKey: Self.shouldBeRecordingKey) {
            pausedByLowBattery = false
            error = nil
            Task { await self.start() }
        }
    }

    private func applyPhoneCompanionPayload(_ dict: [String: Any]) {
        if let herReply = dict[WatchTransfer.herLatestReply] as? String, !herReply.isEmpty {
            let replyID = (dict[WatchTransfer.herReplyId] as? String) ?? herReply
            receiveReply(herReply, id: replyID)
        }
        if let (summary, data) = WatchTransfer.scheduleUpdate(
            triggeredBy: dict, latestContext: WCSession.default.receivedApplicationContext
        ) {
            schedule = data.flatMap { try? JSONDecoder().decode(WatchSchedule.self, from: $0) }
            previousSchedule = schedule == nil && !summary.isEmpty ? summary : nil
            if let previousSchedule {
                UserDefaults.standard.set(previousSchedule, forKey: Self.nextScheduleKey)
            } else {
                UserDefaults.standard.set(data, forKey: Self.nextScheduleKey)
            }
            syncWidgetSnapshot(reload: true)
        }
        if let focusJSON = dict[WatchTransfer.focusSnapshotJSON] as? String {
            if focusJSON.isEmpty {
                activeFocus = nil
                UserDefaults.standard.removeObject(forKey: Self.focusSnapshotKey)
                WatchFocusPacer.shared.sync(nil)
            } else if let data = focusJSON.data(using: .utf8),
                      let decoded = try? JSONDecoder().decode(WatchFocusSnapshot.self, from: data),
                      decoded.remainingSeconds > 0 {
                activeFocus = decoded
                UserDefaults.standard.set(data, forKey: Self.focusSnapshotKey)
                WatchFocusPacer.shared.sync(decoded)
            }
        }
        if let decJSON = dict[WatchTransfer.topDecisionJSON] as? String {
            if decJSON.isEmpty {
                topDecision = nil
                UserDefaults.standard.removeObject(forKey: Self.topDecisionKey)
            } else if let data = decJSON.data(using: .utf8),
                      let decoded = try? JSONDecoder().decode(WatchDecisionCard.self, from: data) {
                topDecision = decoded
                UserDefaults.standard.set(data, forKey: Self.topDecisionKey)
            }
        }
        if let weatherJSON = dict[WatchTransfer.weatherSnapshotJSON] as? String {
            if weatherJSON.isEmpty {
                weather = nil
                UserDefaults.standard.removeObject(forKey: Self.weatherSnapshotKey)
            } else if let data = weatherJSON.data(using: .utf8),
                      let decoded = try? JSONDecoder().decode(WatchWeatherSnapshot.self, from: data) {
                weather = decoded
                UserDefaults.standard.set(data, forKey: Self.weatherSnapshotKey)
            }
        }
        let srv = dict[WatchTransfer.watchDirectServer] as? String
        let tok = dict[WatchTransfer.watchDirectSession] as? String
        let key = dict[WatchTransfer.watchDirectAPIKey] as? String
        if srv != nil || tok != nil || key != nil {
            WatchDirectClient.shared.saveCredentials(server: srv, sessionToken: tok, apiKey: key)
            Task { await WatchHealthSync.shared.syncNow(force: false) }
        }
    }

    // MARK: - 内部音频引擎管线

    private func activateAudioSession() throws {
        let session = AVAudioSession.sharedInstance()
        // 使用机身三麦克风阵列采集，不声明 .allowBluetoothHFP 以免抢占用户耳机通话声道
        try session.setCategory(.playAndRecord, mode: .default, options: [])
        try session.setActive(true)
    }

    private func startEngineAndTap() throws {
        stopEngineOnly()
        let eng = AVAudioEngine()
        let input = eng.inputNode
        let hwFormat = input.outputFormat(forBus: 0)
        guard hwFormat.sampleRate > 0, hwFormat.channelCount > 0 else {
            throw WatchError.cannotStart
        }
        let writerRef = writer
        let meterLock = meteringLock
        input.installTap(onBus: 0, bufferSize: 4096, format: hwFormat) { buffer, _ in
            let wantLevel = meterLock.withLock { $0 }
            writerRef.append(buffer: buffer, computeLevel: wantLevel) { normalized in
                Task { @MainActor in
                    WatchRecorder.shared.micLevel = normalized
                }
            }
        }
        eng.prepare()
        do {
            try eng.start()
        } catch {
            input.removeTap(onBus: 0)
            throw error
        }
        engine = eng
    }

    private func stopEngineOnly() {
        if let eng = engine {
            eng.inputNode.removeTap(onBus: 0)
            eng.stop()
        }
        engine = nil
    }

    func enqueuePendingSegments() {
        let activeID = activeSegmentID
        WatchSegmentRecovery.enforceStorageCap(in: segmentsDir, activeSegmentID: activeID)
        let outstanding = link.outstandingURLs()
        let toSend = WatchSegmentRecovery.pendingSegmentsToEnqueue(
            in: segmentsDir,
            activeSegmentID: activeID,
            outstandingFileURLs: outstanding
        )
        for item in toSend {
            link.transfer(file: item.audioURL, metadata: item.sidecar.metadataDict)
        }
        pendingTransfers = WatchSegmentRecovery.countCompletedSegments(in: segmentsDir, activeSegmentID: activeID)
        publishStateToPhone()
    }

    private func didFinishTransfer(url: URL, error: Error?) {
        if url.lastPathComponent.hasPrefix("utt-") {
            if error != nil { keepAudio(url); return }
            try? FileManager.default.removeItem(at: url)
            return
        }
        if error == nil {
            WatchSegmentRecovery.removeCompletedSegment(audioURL: url)
            incrementTodaySentCount()
        }
        pendingTransfers = WatchSegmentRecovery.countCompletedSegments(in: segmentsDir, activeSegmentID: activeSegmentID)
        publishStateToPhone()
        syncWidgetSnapshot(reload: error == nil)
    }

    // MARK: - 中断与音频路由变更自愈（闹钟 / Siri / 通话 / 硬件采样率切换）

    @objc private func handleAudioInterruption(_ note: Notification) {
        guard let raw = note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt,
              let type = AVAudioSession.InterruptionType(rawValue: raw) else { return }
        Task { @MainActor [weak self] in
            guard let self else { return }
            switch type {
            case .began:
                if !self.isRecording, self.tempTalkActive {
                    self.stopTemporaryTalkMic()
                    self.raiseToSpeak.finishCapture(reason: .interruption)
                    return
                }
                guard self.isRecording || self.engine != nil else { return }
                self.interruptedWhileRecording = true
                self.configChangeTask?.cancel()
                self.stopEngineOnly()
                _ = self.writer.stopSession()
                self.activeSegmentID = nil
                self.currentFlagged = false
                if self.micLevel != 0 { self.micLevel = 0 }
                self.enqueuePendingSegments()
            case .ended:
                let shouldResume = self.interruptedWhileRecording || UserDefaults.standard.bool(forKey: Self.shouldBeRecordingKey)
                guard shouldResume else { return }
                self.resumeTask?.cancel()
                self.resumeTask = Task { @MainActor [weak self] in
                    await self?.resumeAfterInterruption(maxAttempts: 3)
                }
            @unknown default:
                break
            }
        }
    }

    @objc private func handleEngineConfigChange(_: Notification) {
        Task { @MainActor [weak self] in
            guard let self, self.isRecording || self.tempTalkActive,
                  !self.interruptedWhileRecording else { return }
            self.configChangeTask?.cancel()
            self.configChangeTask = Task { @MainActor [weak self] in
                try? await Task.sleep(for: .milliseconds(450))
                guard let self, !Task.isCancelled,
                      self.isRecording || self.tempTalkActive, !self.interruptedWhileRecording,
                      self.engine?.isRunning != true else { return }
                do {
                    try self.activateAudioSession()
                    if self.isRecording, self.writer.activeSegmentSnapshot == nil {
                        let seg = try self.writer.startNewSession()
                        self.activeSegmentID = seg.id
                        self.currentFlagged = false
                    }
                    try self.startEngineAndTap()
                    self.error = nil
                } catch {
                    self.error = error.localizedDescription
                    if self.tempTalkActive {
                        self.stopTemporaryTalkMic()
                        self.raiseToSpeak.finishCapture(reason: .stalled)
                    }
                }
            }
        }
    }

    private func resumeAfterInterruption(maxAttempts: Int) async {
        for attempt in 1...maxAttempts {
            if Task.isCancelled { return }
            guard UserDefaults.standard.bool(forKey: Self.shouldBeRecordingKey) else { return }
            do {
                try activateAudioSession()
                if writer.activeSegmentSnapshot == nil {
                    let seg = try writer.startNewSession()
                    activeSegmentID = seg.id
                    currentFlagged = false
                }
                try startEngineAndTap()
                isRecording = true
                if since == nil { since = Date() }
                interruptedWhileRecording = false
                error = nil
                enqueuePendingSegments()
                publishStateToPhone()
                syncWidgetSnapshot(reload: true)
                return
            } catch {
                self.error = error.localizedDescription
                if attempt < maxAttempts {
                    try? await Task.sleep(for: .seconds(3))
                }
            }
        }
    }

    // MARK: - 双向同步与远程控制

    private func handleRemoteCommand(_ cmd: String, commandId: String) async {
        if !commandId.isEmpty {
            let last = UserDefaults.standard.string(forKey: Self.lastCommandIdKey) ?? ""
            guard last != commandId else { return }
            UserDefaults.standard.set(commandId, forKey: Self.lastCommandIdKey)
        }
        switch cmd {
        case "start":
            await start()
        case "stop":
            stop(clearIntent: true)
        case "flag":
            if isRecording { markImportant() }
        default:
            break
        }
    }

    private func publishStateToPhone() {
        refreshTodayCounterIfNeeded()
        let day = Self.todayKey()
        var payload: [String: Any] = [
            WatchTransfer.recording: isRecording,
            WatchTransfer.pendingCount: pendingTransfers,
            WatchTransfer.sentTodayCount: sentTodayCount,
            WatchTransfer.sentTodayDay: day,
            WatchTransfer.pausedByLowBattery: pausedByLowBattery,
            WatchTransfer.needsAttention: needsAttention,
            WatchTransfer.currentBookmarksCount: currentBookmarksCount,
        ]
        if let since, isRecording {
            payload[WatchTransfer.recordingSince] = since.timeIntervalSince1970
        }
        link.sendState(payload)
    }

    private func refreshTodayCounterIfNeeded() {
        let today = Self.todayKey()
        let savedDay = UserDefaults.standard.string(forKey: Self.sentTodayDayKey)
        if savedDay != today {
            UserDefaults.standard.set(today, forKey: Self.sentTodayDayKey)
            UserDefaults.standard.set(0, forKey: Self.sentTodayCountKey)
            sentTodayCount = 0
        } else {
            sentTodayCount = UserDefaults.standard.integer(forKey: Self.sentTodayCountKey)
        }
    }

    private func incrementTodaySentCount() {
        refreshTodayCounterIfNeeded()
        sentTodayCount += 1
        UserDefaults.standard.set(sentTodayCount, forKey: Self.sentTodayCountKey)
    }

    private static func todayKey(now: Date = Date()) -> String {
        let f = DateFormatter()
        f.calendar = Calendar(identifier: .gregorian)
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "yyyy-MM-dd"
        return f.string(from: now)
    }

    private func syncWidgetSnapshot(reload: Bool) {
        refreshTodayCounterIfNeeded()
        let snapshot = WatchWidgetSnapshot(
            isRecording: isRecording,
            since: isRecording ? since : nil,
            sentToday: sentTodayCount,
            pendingTransfers: pendingTransfers,
            flagged: isRecording ? currentFlagged : false,
            updatedAt: Date(),
            needsAttention: needsAttention,
            nextSchedule: previousSchedule, schedule: schedule
        )
        WatchComplicationStore.shared.save(snapshot, reloadTimelines: reload)
    }
}

/// WCSession 桥接委托
private final class WatchLink: NSObject, WCSessionDelegate {
    var onSessionReady: (() -> Void)?
    var onTransferFinished: ((URL, Error?) -> Void)?
    var onRemoteCommand: ((String, String) -> Void)?
    var onPhoneSummary: (([String: Any]) -> Void)?

    func activate() {
        guard WCSession.isSupported() else { return }
        WCSession.default.delegate = self
        WCSession.default.activate()
    }

    func outstandingURLs() -> [URL] {
        guard WCSession.isSupported(), WCSession.default.activationState == .activated else { return [] }
        return WCSession.default.outstandingFileTransfers.map { $0.file.fileURL }
    }

    var isReachable: Bool {
        WCSession.isSupported() && WCSession.default.activationState == .activated && WCSession.default.isReachable
    }

    func sendImmediateMessage(
        _ payload: [String: Any],
        onAccepted: @escaping () -> Void,
        onFallbackNeeded: @escaping () -> Void
    ) {
        guard isReachable else {
            onFallbackNeeded()
            return
        }
        WCSession.default.sendMessage(
            payload,
            replyHandler: { reply in
                if reply["accepted"] as? Bool == true { onAccepted() }
                else { onFallbackNeeded() }
            },
            errorHandler: { _ in onFallbackNeeded() }
        )
    }

    func sendWakePing(_ clipID: String) {
        guard isReachable else { return }
        WCSession.default.sendMessage([WatchTransfer.wakePing: clipID], replyHandler: { _ in }, errorHandler: nil)
    }

    @discardableResult
    func transfer(file: URL, metadata: [String: Any]) -> Bool {
        guard WCSession.isSupported(), WCSession.default.activationState == .activated else { return false }
        WCSession.default.transferFile(file, metadata: metadata)
        return true
    }

    func sendState(_ payload: [String: Any]) {
        guard WCSession.isSupported(), WCSession.default.activationState == .activated else { return }
        try? WCSession.default.updateApplicationContext(payload)
        if WCSession.default.isReachable {
            WCSession.default.sendMessage(payload, replyHandler: nil, errorHandler: nil)
        }
    }

    @discardableResult
    func sendPayload(_ payload: [String: Any]) -> Bool {
        guard WCSession.isSupported(), WCSession.default.activationState == .activated else { return false }
        if WCSession.default.isReachable {
            WCSession.default.sendMessage(payload, replyHandler: nil, errorHandler: { _ in
                WCSession.default.transferUserInfo(payload)
            })
        } else {
            WCSession.default.transferUserInfo(payload)
        }
        return true
    }

    /// 拍板只允许实时交接，离线时保留原卡，不排队执行过期决定。
    func sendReliablePayload(_ payload: [String: Any], completion: @escaping @Sendable (Bool) -> Void) {
        guard WCSession.isSupported(), WCSession.default.activationState == .activated,
              WCSession.default.isReachable else {
            completion(false)
            return
        }
        WCSession.default.sendMessage(
            payload,
            replyHandler: { completion($0["ok"] as? Bool == true) },
            errorHandler: { _ in completion(false) }
        )
    }

    func sendBookmark(id: String, recordedAt: TimeInterval, segmentId: String, offsetSec: Double) -> Bool {
        sendPayload([
            WatchTransfer.bookmarkEventId: id,
            WatchTransfer.bookmarkRecordedAt: recordedAt,
            WatchTransfer.bookmarkSegmentId: segmentId,
            WatchTransfer.bookmarkOffsetSec: offsetSec,
        ])
    }

    func session(_ session: WCSession, activationDidCompleteWith state: WCSessionActivationState, error: Error?) {
        if state == .activated {
            inspectIncoming(session.receivedApplicationContext)
            onSessionReady?()
        }
    }

    func session(_ session: WCSession, didFinish fileTransfer: WCSessionFileTransfer, error: Error?) {
        onTransferFinished?(fileTransfer.file.fileURL, error)
    }

    func session(_ session: WCSession, didReceiveApplicationContext applicationContext: [String: Any]) {
        inspectIncoming(applicationContext)
    }

    func session(_ session: WCSession, didReceiveMessage message: [String: Any]) {
        inspectIncoming(message)
    }

    func session(_ session: WCSession, didReceiveMessage message: [String: Any], replyHandler: @escaping ([String: Any]) -> Void) {
        inspectIncoming(message)
        replyHandler(["ok": true])
    }

    func session(_ session: WCSession, didReceiveUserInfo userInfo: [String: Any] = [:]) {
        inspectIncoming(userInfo)
    }

    private func inspectIncoming(_ dict: [String: Any]) {
        if dict[WatchTransfer.herLatestReply] != nil
            || dict[WatchTransfer.nextScheduleSummary] != nil
            || dict[WatchTransfer.focusSnapshotJSON] != nil
            || dict[WatchTransfer.topDecisionJSON] != nil
            || dict[WatchTransfer.weatherSnapshotJSON] != nil
            || dict[WatchTransfer.watchDirectServer] != nil
            || dict[WatchTransfer.watchDirectSession] != nil
            || dict[WatchTransfer.watchDirectAPIKey] != nil {
            onPhoneSummary?(dict)
        }
        guard let cmd = dict[WatchTransfer.command] as? String, !cmd.isEmpty else { return }
        let cmdId = (dict[WatchTransfer.commandId] as? String) ?? ""
        onRemoteCommand?(cmd, cmdId)
    }
}

enum WatchError: LocalizedError {
    case noMic, cannotStart
    var errorDescription: String? {
        switch self {
        case .noMic: return "没有麦克风权限"
        case .cannotStart: return "录音没能开始"
        }
    }
}
