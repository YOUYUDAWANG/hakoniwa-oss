import AVFoundation
import Combine
import Foundation
import os
#if os(watchOS)
import CoreMotion
import WatchKit
#endif
#if HIBI_UNIT_TESTS
@testable import Hibi
#endif

enum WatchUtteranceSource: String, Equatable {
    case raiseToSpeak = "raise_to_speak"
    case manualTalk = "manual_talk"
    case jpRescue = "jp_rescue"
    case memoryLookup = "memory_lookup"
    case memo
}

enum WatchTalkPhase: Equatable {
    case idle
    case armed        // 已亮屏且监测到嘴前姿态，等待开口
    case capturing(WatchUtteranceSource)
    case sending
}

/// 挂接在 24h 录音流旁路（或在未开 24h 录音时按需拉起临时单句麦克风）的「抬腕即说 / 手动对讲 / 日语急救 / 查记忆」截片引擎。
/// - 息屏垂腕且未说话时动作传感器与临时麦完全关闭（0 闲置耗电）
/// - 已经开口时，暗屏只停止姿态监测，收音继续到停顿、超时或停流。
@MainActor
final class WatchRaiseToSpeakEngine: ObservableObject {
    static let autoRaiseKey = "watch.autoRaiseToSpeak.v1"
    nonisolated private static let logger = Logger(subsystem: "org.hakoniwa.hibi", category: "WatchTalk")

    @Published private(set) var phase: WatchTalkPhase = .idle
    @Published private(set) var ambientFloorDB: Float = -52
    @Published var autoRaiseEnabled: Bool {
        didSet {
            UserDefaults.standard.set(autoRaiseEnabled, forKey: Self.autoRaiseKey)
            setScreenActive(screenActive, recordingActive: recordingActive)
        }
    }

    var isCapturing: Bool {
        if case .capturing = phase { return true }
        return false
    }

    var isSending: Bool {
        if case .sending = phase { return true }
        return false
    }

    /// 垂腕暗屏时是否应保持在第 2 页控制面板，避免等待回复中或刚收到回复就被强行弹回表盘吞掉回复。
    nonisolated static func shouldKeepControlPageOnDim(
        isCapturing: Bool,
        isSending: Bool,
        lastReplyReceivedAt: Date?,
        now: Date = Date(),
        holdSeconds: TimeInterval = 60
    ) -> Bool {
        if isCapturing || isSending { return true }
        if let receivedAt = lastReplyReceivedAt,
           now.timeIntervalSince(receivedAt) >= 0,
           now.timeIntervalSince(receivedAt) < holdSeconds {
            return true
        }
        return false
    }

    var onUtteranceReady: ((_ fileURL: URL, _ id: String, _ source: WatchUtteranceSource) -> Void)?
    /// 当短句被过滤/超时丢弃或写盘失败时回传简短提示给 UI
    var onCaptureDropped: ((_ reason: String) -> Void)?
    /// 当 24h 录音未开启时，由状态机通知 `WatchRecorder` 按需启停临时单句麦克风（用完即放，零常驻耗电）
    var onNeedTempMic: ((Bool) -> Void)?

    private let config: WatchRaiseToSpeakConfig
    #if os(watchOS)
    private let motionManager = CMMotionManager()
    private let motionQueue: OperationQueue = {
        let q = OperationQueue()
        q.maxConcurrentOperationCount = 1
        q.qualityOfService = .utility
        return q
    }()
    private var motionWindowTimer: Timer?
    #endif
    private let audioQueue = DispatchQueue(label: "org.hakoniwa.hibi.watch-utterance", qos: .userInitiated)

    private var screenActive = false
    private var recordingActive = false

    // 这些状态只在串行 audioQueue 上访问。
    nonisolated(unsafe) private var activeSendingClipID: String?
    nonisolated(unsafe) private var ringBuffer: [Float] = []
    nonisolated(unsafe) private var activeSamples: [Float] = []
    nonisolated(unsafe) private var activeSource: WatchUtteranceSource?
    nonisolated(unsafe) private var activeStartedAt: Date?
    nonisolated(unsafe) private var lastVoiceAt: Date?
    nonisolated(unsafe) private var lastFrameAt: ContinuousClock.Instant?
    nonisolated(unsafe) private var captureWatchdog: DispatchSourceTimer?
    nonisolated(unsafe) private var consecutiveSpeechFrames = 0
    nonisolated(unsafe) private var speechDurationSec: TimeInterval = 0
    nonisolated(unsafe) private var smoothedFloorDB: Float = -52
    nonisolated(unsafe) private var lockedAutoRaise = true
    nonisolated(unsafe) private var lockedScreenActive = false
    nonisolated(unsafe) private var lockedWristNearMouth = false
    nonisolated(unsafe) private var cooldownUntil: Date = .distantPast

    private let clipsDir: URL = {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("WatchUtterances", isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }()

    init(config: WatchRaiseToSpeakConfig = .init()) {
        self.config = config
        if UserDefaults.standard.object(forKey: Self.autoRaiseKey) == nil {
            self.autoRaiseEnabled = true
        } else {
            self.autoRaiseEnabled = UserDefaults.standard.bool(forKey: Self.autoRaiseKey)
        }
        let enabled = self.autoRaiseEnabled
        audioQueue.sync { self.lockedAutoRaise = enabled }
    }

    /// 暗屏时停止姿态监测。是否可释放麦克风由音频队列判断，界面上的 phase 可能还没更新。
    func setScreenActive(_ active: Bool, recordingActive: Bool) {
        self.screenActive = active
        self.recordingActive = recordingActive
        let enabled = autoRaiseEnabled
        audioQueue.sync {
            lockedScreenActive = active
            lockedAutoRaise = enabled
        }
        if active && autoRaiseEnabled {
            startMotionWindow(seconds: 8.0)
        } else {
            stopMotionWindow()
        }
    }

    /// 手动对讲 / 日语急救 / 查记忆 / 双指互点触发：
    /// 24h 录音运行时零延迟从主音轨旁路截句；未开 24h 录音时自动拉起临时单句麦克风，全程走中文/日文/英文多语识别。
    func beginManualCapture(source: WatchUtteranceSource = .manualTalk) {
        guard !isSending, !isCapturing else { return }
        let started = audioQueue.sync {
            guard activeSource == nil, activeSendingClipID == nil else { return false }
            beginCaptureLocked(source: source, now: Date(), spokenSec: 0)
            return true
        }
        guard started else { return }
        #if os(watchOS)
        WKInterfaceDevice.current().play(.click)
        #endif
        phase = .capturing(source)
        if !recordingActive {
            onNeedTempMic?(true)
        }
    }

    /// 由 `WatchRecorder` 在云端直连返回或降级交接完成后显式结束 `.sending` 态。
    func completeSending(clipID: String) {
        let finished = audioQueue.sync {
            guard activeSendingClipID == clipID else { return false }
            activeSendingClipID = nil
            return true
        }
        if finished, case .sending = phase {
            phase = .idle
        }
    }

    func finishCapture(reason: WatchRaiseToSpeakConfig.EndReason = .manual) {
        if case .armed = phase { phase = .idle }
        audioQueue.async { [weak self] in
            self?.finalizeLocked(now: Date(), reason: reason)
        }
    }

    func cancelCapture() {
        #if os(watchOS)
        WKInterfaceDevice.current().play(.directionDown)
        #endif
        audioQueue.async { [weak self] in
            guard let self else { return }
            self.resetCaptureLocked(cooldownUntil: Date().addingTimeInterval(2.0))
        }
        phase = .idle
        onNeedTempMic?(false)
        if !screenActive {
            stopMotionWindow()
        }
    }

    /// 供 `SeamlessAudioSegmentWriter.onPCM16kFrame` 或临时单句麦克风实时投递 16kHz 单声道帧（非主线程安全调用）。
    nonisolated func ingestPCM16k(samples: [Float], db: Float, now: Date) {
        audioQueue.async { [weak self] in
            self?.processFrameLocked(samples: samples, db: db, now: now)
        }
    }

    // MARK: - 轻功耗姿态窗口

    private func startMotionWindow(seconds: TimeInterval) {
        #if os(watchOS)
        guard motionManager.isDeviceMotionAvailable else { return }
        motionWindowTimer?.invalidate()
        motionManager.deviceMotionUpdateInterval = 0.1 // 10Hz，仅亮屏数秒内运行
        if !motionManager.isDeviceMotionActive {
            motionManager.startDeviceMotionUpdates(to: motionQueue) { [weak self] motion, _ in
                guard let motion else { return }
                let g = motion.gravity
                let nearMouth = WatchRaiseToSpeakConfig.isNearMouthPose(gravityX: g.x, gravityY: g.y, gravityZ: g.z)
                Task { @MainActor [weak self] in
                    guard let self, self.motionManager.isDeviceMotionActive else { return }
                    self.updateWristPose(nearMouth: nearMouth)
                }
            }
        }
        motionWindowTimer = Timer.scheduledTimer(withTimeInterval: seconds, repeats: false) { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.stopMotionWindow()
            }
        }
        #endif
    }

    private func stopMotionWindow() {
        #if os(watchOS)
        motionWindowTimer?.invalidate()
        motionWindowTimer = nil
        if motionManager.isDeviceMotionActive {
            motionManager.stopDeviceMotionUpdates()
        }
        #endif
        updateWristPose(nearMouth: false)
    }

    func updateWristPose(nearMouth: Bool) {
        let hasActiveAudio = audioQueue.sync {
            lockedWristNearMouth = nearMouth
            return activeSource != nil
        }
        guard !hasActiveAudio else { return }
        if nearMouth, case .idle = phase, screenActive, autoRaiseEnabled {
            phase = .armed
            if !recordingActive { onNeedTempMic?(true) }
        } else if !nearMouth, case .armed = phase {
            phase = .idle
            onNeedTempMic?(false)
        }
    }

    // MARK: - 音频队列核心逻辑

    nonisolated private func processFrameLocked(samples: [Float], db: Float, now: Date) {
        // 1. 维护 0.6s 预录环形缓冲
        ringBuffer.append(contentsOf: samples)
        if ringBuffer.count > config.preRollSamples {
            ringBuffer.removeFirst(ringBuffer.count - config.preRollSamples)
        }

        // 2. 平滑估算环境底噪（仅在非讲话态慢追踪，避免把自己的说话算进底噪）
        let frameSec = Double(samples.count) / SeamlessAudioSegmentWriter.targetSampleRate
        if activeSource == nil && db < -24 {
            smoothedFloorDB = smoothedFloorDB * 0.94 + db * 0.06
            let publishedFloor = smoothedFloorDB
            Task { @MainActor [weak self] in
                if let self, abs(self.ambientFloorDB - publishedFloor) >= 1.5 {
                    self.ambientFloorDB = publishedFloor
                }
            }
        }

        let triggerThreshold = config.triggerThreshold(ambientFloorDB: smoothedFloorDB)
        let keepThreshold = config.keepThreshold(ambientFloorDB: smoothedFloorDB)

        // 3. 若当前正在截片，持续追加并检测停顿或超时（绝不因屏幕变暗中断）
        if let src = activeSource {
            lastFrameAt = .now
            activeSamples.append(contentsOf: samples)
            if db >= keepThreshold {
                lastVoiceAt = now
                speechDurationSec += frameSec
            }
            let elapsed = now.timeIntervalSince(activeStartedAt ?? now)
            let silentFor = now.timeIntervalSince(lastVoiceAt ?? now)
            if let reason = config.frameEndReason(
                isManual: src != .raiseToSpeak,
                elapsed: elapsed,
                silentFor: silentFor,
                speechDurationSec: speechDurationSec
            ) {
                finalizeLocked(now: now, reason: reason)
            }
            return
        }

        // 4. 空闲态检测：亮屏 + 开启抬腕对讲 + 处于嘴前姿态 + 连续近场清晰人声
        guard activeSendingClipID == nil, lockedAutoRaise, lockedScreenActive, lockedWristNearMouth, now >= cooldownUntil else {
            consecutiveSpeechFrames = 0
            return
        }
        if db >= triggerThreshold {
            consecutiveSpeechFrames += 1
            if consecutiveSpeechFrames >= config.minSpeechFrames {
                beginCaptureLocked(source: .raiseToSpeak, now: now, spokenSec: Double(consecutiveSpeechFrames) * frameSec)
                DispatchQueue.main.async { [weak self] in
                    #if os(watchOS)
                    WKInterfaceDevice.current().play(.click)
                    #endif
                    self?.phase = .capturing(.raiseToSpeak)
                }
            }
        } else {
            consecutiveSpeechFrames = max(0, consecutiveSpeechFrames - 1)
        }
    }

    nonisolated private func beginCaptureLocked(source: WatchUtteranceSource, now: Date, spokenSec: TimeInterval) {
        activeSource = source
        activeSamples = ringBuffer
        activeStartedAt = now
        lastVoiceAt = now
        let startedAt = ContinuousClock.now
        // 自动抬腕在收到触发帧时开录，手动截片则要等待首帧。
        lastFrameAt = spokenSec > 0 ? startedAt : nil
        speechDurationSec = spokenSec
        consecutiveSpeechFrames = 0

        let watchdog = DispatchSource.makeTimerSource(queue: audioQueue)
        let frameGap = Duration.seconds(config.maxFrameGapSec)
        let startupDeadline = startedAt + .seconds(6)
        let maxDuration = Duration.seconds(config.maxCaptureSec)
        watchdog.schedule(deadline: .now() + .milliseconds(500), repeating: .milliseconds(500), leeway: .milliseconds(100))
        watchdog.setEventHandler { [weak self] in
            guard let self, self.activeSource != nil else { return }
            let now = ContinuousClock.now
            let stallDeadline = self.lastFrameAt.map { $0 + frameGap } ?? startupDeadline
            if startedAt.duration(to: now) >= maxDuration {
                self.finalizeLocked(now: Date(), reason: .timeout)
            } else if now >= stallDeadline {
                self.finalizeLocked(now: Date(), reason: .stalled)
            }
        }
        captureWatchdog = watchdog
        watchdog.resume()
    }

    nonisolated private func resetCaptureLocked(cooldownUntil: Date) {
        captureWatchdog?.cancel()
        captureWatchdog = nil
        activeSource = nil
        activeSamples.removeAll(keepingCapacity: false)
        activeStartedAt = nil
        lastVoiceAt = nil
        speechDurationSec = 0
        consecutiveSpeechFrames = 0
        self.cooldownUntil = cooldownUntil
    }

    nonisolated private func finalizeLocked(now: Date, reason: WatchRaiseToSpeakConfig.EndReason) {
        guard let source = activeSource else { return }
        let samples = activeSamples
        let spokenSec = speechDurationSec
        resetCaptureLocked(cooldownUntil: now.addingTimeInterval(2.5))
        Self.logger.info("Capture ended: \(reason.rawValue, privacy: .public)")

        // 手动对讲要求 0.25s 人声，主动点「说完了」时允许提交等长的原音。
        let minReq = (source != .raiseToSpeak) ? 0.25 : config.minValidSpeechSec
        let hasUsableAudio = spokenSec >= minReq || (reason == .manual && source != .raiseToSpeak && samples.count >= 4000)
        guard hasUsableAudio, !samples.isEmpty else {
            DispatchQueue.main.async { [weak self] in
                guard let self else { return }
                self.phase = .idle
                self.onNeedTempMic?(false)
                if !self.screenActive { self.stopMotionWindow() }
                #if os(watchOS)
                WKInterfaceDevice.current().play(.failure)
                #endif
                self.onCaptureDropped?("没听清，再说一句")
            }
            return
        }

        let clipID = "utt-" + UUID().uuidString.prefix(12).lowercased()
        let outURL = clipsDir.appendingPathComponent("\(clipID).m4a")
        do {
            try Self.writeAAC(samples: samples, to: outURL)
            activeSendingClipID = clipID
            DispatchQueue.main.async { [weak self] in
                guard let self else { return }
                self.onNeedTempMic?(false)
                if !self.screenActive { self.stopMotionWindow() }
                #if os(watchOS)
                WKInterfaceDevice.current().play(.directionUp)
                #endif
                self.phase = .sending
                self.onUtteranceReady?(outURL, clipID, source)
            }
        } catch {
            try? FileManager.default.removeItem(at: outURL)
            DispatchQueue.main.async { [weak self] in
                guard let self else { return }
                self.phase = .idle
                self.onNeedTempMic?(false)
                if !self.screenActive { self.stopMotionWindow() }
                #if os(watchOS)
                WKInterfaceDevice.current().play(.failure)
                #endif
                self.onCaptureDropped?("语音保存失败，请重试")
            }
        }
    }

    nonisolated private static func writeAAC(samples: [Float], to url: URL) throws {
        try? FileManager.default.removeItem(at: url)
        let format = AVAudioFormat(
            commonFormat: .pcmFormatFloat32,
            sampleRate: SeamlessAudioSegmentWriter.targetSampleRate,
            channels: 1,
            interleaved: false
        )!
        let file = try AVAudioFile(
            forWriting: url,
            settings: SeamlessAudioSegmentWriter.aacSettings,
            commonFormat: .pcmFormatFloat32,
            interleaved: false
        )
        let chunkSize = 4096
        var offset = 0
        while offset < samples.count {
            let count = min(chunkSize, samples.count - offset)
            guard let buf = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(count)) else { break }
            buf.frameLength = AVAudioFrameCount(count)
            if let dst = buf.floatChannelData?[0] {
                samples.withUnsafeBufferPointer { src in
                    guard let base = src.baseAddress else { return }
                    dst.update(from: base.advanced(by: offset), count: count)
                }
            }
            try file.write(from: buf)
            offset += count
        }
    }
}
