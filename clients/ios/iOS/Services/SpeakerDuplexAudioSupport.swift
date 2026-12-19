import AVFoundation
import Foundation

// MARK: - 隔离开关（默认关闭，绝不影响现有耳机按住说话路径）

enum SpeakerDuplexFeatureFlag {
    static let defaultsKey = "hibi.experimental.speakerDuplexAEC"

    static func isEnabled(defaults: UserDefaults = .standard) -> Bool {
        defaults.bool(forKey: defaultsKey)
    }

    static func setEnabled(_ enabled: Bool, defaults: UserDefaults = .standard) {
        defaults.set(enabled, forKey: defaultsKey)
    }
}

// MARK: - 状态与路由策略

enum SpeakerDuplexState: Equatable {
    case idle
    case listening
    case speaking
    case interrupted
    case yieldedToHeadphones
    case failed(String)
}

enum SpeakerDuplexHeadphonePolicy: Equatable {
    /// 检测到外接耳机（含 AirPods）时主动让出 `.voiceChat` 会话并归还焦点，避免强制切 HFP 劣化音栖 A2DP 立体声。
    case yieldToPreserveA2DP
    /// 保持双讲会话活跃，取消扬声器覆盖，跟随系统耳机路由。
    case stayActiveOnHeadphones
}

struct SpeakerDuplexSessionPlan: Equatable {
    let category: AVAudioSession.Category
    let mode: AVAudioSession.Mode
    let options: AVAudioSession.CategoryOptions
    let portOverride: AVAudioSession.PortOverride
    let shouldYieldForHeadphones: Bool
}

struct AudioSessionSnapshot: Equatable {
    let category: AVAudioSession.Category
    let mode: AVAudioSession.Mode
    let options: AVAudioSession.CategoryOptions
}

enum SpeakerDuplexRoutingPolicy {
    static let externalHeadphonePorts: Set<AVAudioSession.Port> = [
        .bluetoothA2DP,
        .bluetoothHFP,
        .bluetoothLE,
        .headphones,
        .usbAudio,
    ]

    static func hasExternalHeadphones(outputs: [AVAudioSession.Port]) -> Bool {
        outputs.contains { externalHeadphonePorts.contains($0) }
    }

    /// 决定 `.voiceChat` 会话配置与外放端口覆盖：
    /// - 无耳机外放态：`.playAndRecord` + `.voiceChat` + `[.defaultToSpeaker, .allowBluetoothHFP]` + 显式 `overrideOutputAudioPort(.speaker)` 防切听筒；
    /// - 有外接耳机态（含 `.bluetoothLE` / `.bluetoothA2DP` / `.bluetoothHFP` / 有线耳机）：默认按 `.yieldToPreserveA2DP` 让出双讲会话，不强迫降级音栖 A2DP。
    static func plan(
        outputs: [AVAudioSession.Port],
        headphonePolicy: SpeakerDuplexHeadphonePolicy = .yieldToPreserveA2DP
    ) -> SpeakerDuplexSessionPlan {
        let headphonesConnected = hasExternalHeadphones(outputs: outputs)
        let options: AVAudioSession.CategoryOptions = [
            .defaultToSpeaker,
            .allowBluetoothHFP,
        ]
        if headphonesConnected {
            return SpeakerDuplexSessionPlan(
                category: .playAndRecord,
                mode: .voiceChat,
                options: options,
                portOverride: .none,
                shouldYieldForHeadphones: headphonePolicy == .yieldToPreserveA2DP
            )
        }
        return SpeakerDuplexSessionPlan(
            category: .playAndRecord,
            mode: .voiceChat,
            options: options,
            portOverride: .speaker,
            shouldYieldForHeadphones: false
        )
    }
}

// MARK: - 跨线程安全的麦克风帧封装（脱离 @MainActor 拷贝与非隔离 RMS）

struct MicPCMFrame: @unchecked Sendable {
    let buffer: AVAudioPCMBuffer
    let time: AVAudioTime
    let rms: Float

    static func deepCopy(_ source: AVAudioPCMBuffer) -> AVAudioPCMBuffer? {
        guard source.frameLength > 0,
              let copy = AVAudioPCMBuffer(pcmFormat: source.format, frameCapacity: source.frameLength) else {
            return nil
        }
        copy.frameLength = source.frameLength
        let frames = Int(source.frameLength)
        let channels = Int(source.format.channelCount)
        if let src = source.floatChannelData, let dst = copy.floatChannelData {
            for ch in 0..<channels {
                dst[ch].update(from: src[ch], count: frames)
            }
            return copy
        }
        if let src = source.int16ChannelData, let dst = copy.int16ChannelData {
            for ch in 0..<channels {
                dst[ch].update(from: src[ch], count: frames)
            }
            return copy
        }
        return nil
    }
}

// MARK: - TTS PCM 流式重采样器（复用 AVAudioConverter，块间不断流无咔嗒声，单处限幅 <= 0.8）

final class SpeakerDuplexPCMConverter: @unchecked Sendable {
    private let lock = NSLock()
    private var converter: AVAudioConverter?
    private var cachedSourceFormat: AVAudioFormat?
    private var cachedTargetFormat: AVAudioFormat?

    /// 每次新播报开始时重置重采样滤波器状态；同一播报的流式分块间严禁重置或发送 `.endOfStream`。
    func resetForNewUtterance() {
        lock.lock()
        converter?.reset()
        lock.unlock()
    }

    func convertAndClamp(
        source: AVAudioPCMBuffer,
        to targetFormat: AVAudioFormat,
        gain: Float = SpeakerDuplexPCMProcessor.defaultPlaybackGain
    ) throws -> AVAudioPCMBuffer? {
        guard source.frameLength > 0 else { return nil }
        let safeGain = SpeakerDuplexPCMProcessor.clampGain(gain)

        let aligned: AVAudioPCMBuffer
        if Self.formatsMatch(source.format, targetFormat), source.floatChannelData != nil {
            guard let copy = MicPCMFrame.deepCopy(source) else { return nil }
            aligned = copy
        } else {
            guard let converted = try runStatefulConverter(source: source, targetFormat: targetFormat) else {
                return nil
            }
            aligned = converted
        }

        SpeakerDuplexPCMProcessor.applyGainAndHardLimit(buffer: aligned, gain: safeGain)
        return aligned
    }

    private func runStatefulConverter(
        source: AVAudioPCMBuffer,
        targetFormat: AVAudioFormat
    ) throws -> AVAudioPCMBuffer? {
        lock.lock()
        defer { lock.unlock() }

        let activeConverter: AVAudioConverter
        if let existing = converter,
           let srcFmt = cachedSourceFormat,
           let dstFmt = cachedTargetFormat,
           Self.formatsMatch(srcFmt, source.format),
           Self.formatsMatch(dstFmt, targetFormat) {
            activeConverter = existing
        } else {
            guard let created = AVAudioConverter(from: source.format, to: targetFormat) else {
                throw SpeakerDuplexError.pcmFormatConversionFailed
            }
            converter = created
            cachedSourceFormat = source.format
            cachedTargetFormat = targetFormat
            activeConverter = created
        }

        let ratio = targetFormat.sampleRate / max(source.format.sampleRate, 1.0)
        let estimatedFrames = AVAudioFrameCount(ceil(Double(source.frameLength) * ratio)) + 64
        guard let output = AVAudioPCMBuffer(pcmFormat: targetFormat, frameCapacity: max(estimatedFrames, 64)) else {
            return nil
        }

        var supplied = false
        var conversionError: NSError?
        // 关键：流式块之间返回 `.noDataNow` 而非 `.endOfStream`，保持重采样滤波器连续性，避免块边界咔嗒声破坏线性 AEC
        let status = activeConverter.convert(to: output, error: &conversionError) { _, outStatus in
            if supplied {
                outStatus.pointee = .noDataNow
                return nil
            }
            supplied = true
            outStatus.pointee = .haveData
            return source
        }
        if let conversionError {
            throw conversionError
        }
        guard status != .error, output.frameLength > 0 else {
            return nil
        }
        return output
    }

    private static func formatsMatch(_ lhs: AVAudioFormat, _ rhs: AVAudioFormat) -> Bool {
        lhs.sampleRate == rhs.sampleRate
            && lhs.channelCount == rhs.channelCount
            && lhs.commonFormat == rhs.commonFormat
            && lhs.isInterleaved == rhs.isInterleaved
    }
}

enum SpeakerDuplexPCMProcessor {
    /// 硬件 AEC 线性区安全增益上限：单处限幅（`mainMixerNode.outputVolume = 1.0`），杜绝双重衰减与扬声器削波。
    static let maxSafePlaybackGain: Float = 0.8
    static let defaultPlaybackGain: Float = 0.75

    static func clampGain(_ gain: Float) -> Float {
        min(max(gain, 0.0), maxSafePlaybackGain)
    }

    static func convertAndClamp(
        source: AVAudioPCMBuffer,
        to targetFormat: AVAudioFormat,
        gain: Float = defaultPlaybackGain
    ) throws -> AVAudioPCMBuffer? {
        try SpeakerDuplexPCMConverter().convertAndClamp(source: source, to: targetFormat, gain: gain)
    }

    static func applyGainAndHardLimit(buffer: AVAudioPCMBuffer, gain: Float) {
        let safeGain = clampGain(gain)
        let frames = Int(buffer.frameLength)
        guard frames > 0, let channels = buffer.floatChannelData else { return }
        let channelCount = Int(buffer.format.channelCount)
        for ch in 0..<channelCount {
            let ptr = channels[ch]
            for i in 0..<frames {
                let scaled = ptr[i] * safeGain
                ptr[i] = min(max(scaled, -maxSafePlaybackGain), maxSafePlaybackGain)
            }
        }
    }
}

// MARK: - 真实话音插话打断检测器（Barge-In Detector）

struct SpeakerDuplexBargeInConfig: Equatable {
    var rmsThreshold: Float = 0.045
    var requiredConsecutiveFrames: Int = 3
}

final class SpeakerDuplexBargeInDetector {
    let config: SpeakerDuplexBargeInConfig
    private(set) var consecutiveHitFrames: Int = 0

    init(config: SpeakerDuplexBargeInConfig = SpeakerDuplexBargeInConfig()) {
        self.config = config
    }

    func reset() {
        consecutiveHitFrames = 0
    }

    /// 非隔离纯函数：可在 CoreAudio tap 线程直接计算单帧 RMS 能量。
    nonisolated static func computeRMS(buffer: AVAudioPCMBuffer) -> Float {
        let frames = Int(buffer.frameLength)
        guard frames > 0 else { return 0 }
        if let floatData = buffer.floatChannelData {
            let ptr = floatData[0]
            var sumSq: Float = 0
            for i in 0..<frames {
                let s = ptr[i]
                sumSq += s * s
            }
            return sqrt(sumSq / Float(frames))
        }
        if let int16Data = buffer.int16ChannelData {
            let ptr = int16Data[0]
            var sumSq: Float = 0
            let norm: Float = 32768.0
            for i in 0..<frames {
                let s = Float(ptr[i]) / norm
                sumSq += s * s
            }
            return sqrt(sumSq / Float(frames))
        }
        return 0
    }

    func process(rms: Float, isCurrentlySpeaking: Bool) -> Bool {
        guard isCurrentlySpeaking else {
            consecutiveHitFrames = 0
            return false
        }
        if rms >= config.rmsThreshold {
            consecutiveHitFrames += 1
            if consecutiveHitFrames >= max(config.requiredConsecutiveFrames, 1) {
                consecutiveHitFrames = 0
                return true
            }
        } else {
            consecutiveHitFrames = 0
        }
        return false
    }

    func process(buffer: AVAudioPCMBuffer, isCurrentlySpeaking: Bool) -> Bool {
        process(rms: Self.computeRMS(buffer: buffer), isCurrentlySpeaking: isCurrentlySpeaking)
    }
}

// MARK: - 依赖注入抽象与协作钩子

enum SpeakerDuplexError: LocalizedError, Equatable {
    case featureDisabled
    case pcmFormatConversionFailed
    case voiceProcessingUnavailable(String)

    var errorDescription: String? {
        switch self {
        case .featureDisabled:
            return "外放双讲实验开关未开启"
        case .pcmFormatConversionFailed:
            return "TTS 音频格式对齐失败"
        case .voiceProcessingUnavailable(let detail):
            return "硬件回声抵消启动失败：\(detail)"
        }
    }
}

@MainActor
protocol PhoneRecorderCoordinating: AnyObject {
    var isRecording: Bool { get }
    func pauseForSpeakerDuplex()
    func resumeAfterSpeakerDuplex() async throws
}

extension PhoneRecorder: PhoneRecorderCoordinating {
    func pauseForSpeakerDuplex() {
        stop()
    }

    func resumeAfterSpeakerDuplex() async throws {
        try await start()
    }
}

protocol AudioSessionControlling: AnyObject {
    var currentOutputPortTypes: [AVAudioSession.Port] { get }
    var currentSnapshot: AudioSessionSnapshot { get }
    func setCategory(
        _ category: AVAudioSession.Category,
        mode: AVAudioSession.Mode,
        options: AVAudioSession.CategoryOptions
    ) throws
    func overrideOutputAudioPort(_ portOverride: AVAudioSession.PortOverride) throws
    func setActive(_ active: Bool, options: AVAudioSession.SetActiveOptions) throws
}

final class SystemAudioSessionController: AudioSessionControlling {
    private let session: AVAudioSession

    init(session: AVAudioSession = .sharedInstance()) {
        self.session = session
    }

    var currentOutputPortTypes: [AVAudioSession.Port] {
        session.currentRoute.outputs.map(\.portType)
    }

    var currentSnapshot: AudioSessionSnapshot {
        AudioSessionSnapshot(
            category: session.category,
            mode: session.mode,
            options: session.categoryOptions
        )
    }

    func setCategory(
        _ category: AVAudioSession.Category,
        mode: AVAudioSession.Mode,
        options: AVAudioSession.CategoryOptions
    ) throws {
        try session.setCategory(category, mode: mode, options: options)
    }

    func overrideOutputAudioPort(_ portOverride: AVAudioSession.PortOverride) throws {
        try session.overrideOutputAudioPort(portOverride)
    }

    func setActive(_ active: Bool, options: AVAudioSession.SetActiveOptions) throws {
        try session.setActive(active, options: options)
    }
}

protocol DuplexAudioGraphBackend: AnyObject {
    var isRunning: Bool { get }
    var playbackFormat: AVAudioFormat { get }
    var observedEngineObject: AnyObject? { get }
    func start(onMicFrame: @escaping @Sendable (MicPCMFrame) -> Void) throws
    func schedulePlaybackBuffer(_ buffer: AVAudioPCMBuffer, completion: @escaping @Sendable () -> Void)
    func stopPlayback()
    func stop()
}

protocol SpeechSynthesizerWriting: AnyObject {
    func write(
        utterance: AVSpeechUtterance,
        onBuffer: @escaping @Sendable (AVAudioPCMBuffer) -> Void,
        onFinish: @escaping @Sendable () -> Void
    )
    func stopSpeakingImmediately()
}
