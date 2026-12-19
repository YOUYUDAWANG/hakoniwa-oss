import AVFoundation
import Foundation

// MARK: - 真实 AVAudioEngine + 硬件 VPIO + 同引擎 PlayerNode 后端

final class AVAudioEngineDuplexBackend: DuplexAudioGraphBackend {
    private var engine: AVAudioEngine?
    private var playerNode: AVAudioPlayerNode?
    private var activePlaybackFormat: AVAudioFormat = AVAudioFormat(standardFormatWithSampleRate: 48_000, channels: 1)!

    var isRunning: Bool {
        engine?.isRunning ?? false
    }

    var playbackFormat: AVAudioFormat {
        activePlaybackFormat
    }

    var observedEngineObject: AnyObject? {
        engine
    }

    func start(onMicFrame: @escaping @Sendable (MicPCMFrame) -> Void) throws {
        stop()

        let newEngine = AVAudioEngine()
        let input = newEngine.inputNode
        do {
            try input.setVoiceProcessingEnabled(true)
            input.isVoiceProcessingAGCEnabled = true
            input.isVoiceProcessingBypassed = false
        } catch {
            throw SpeakerDuplexError.voiceProcessingUnavailable(error.localizedDescription)
        }

        let player = AVAudioPlayerNode()
        newEngine.attach(player)

        let mixerFormat = newEngine.mainMixerNode.outputFormat(forBus: 0)
        let targetFormat: AVAudioFormat
        if mixerFormat.sampleRate > 0, mixerFormat.channelCount > 0 {
            targetFormat = AVAudioFormat(
                standardFormatWithSampleRate: mixerFormat.sampleRate,
                channels: min(mixerFormat.channelCount, 2)
            ) ?? mixerFormat
        } else {
            targetFormat = AVAudioFormat(standardFormatWithSampleRate: 48_000, channels: 1)!
        }
        activePlaybackFormat = targetFormat

        newEngine.connect(player, to: newEngine.mainMixerNode, format: targetFormat)
        // 仅在 PCM 缓冲单处施加 <= 0.8 增益与限幅，此处保持 1.0 避免双重衰减
        newEngine.mainMixerNode.outputVolume = 1.0

        let inputFormat = input.outputFormat(forBus: 0)
        if inputFormat.sampleRate > 0, inputFormat.channelCount > 0 {
            // 严格脱离 @MainActor：在音频回调线程完成轻量拷贝与非隔离 RMS 计算再封装 Sendable 帧
            input.installTap(onBus: 0, bufferSize: 1024, format: inputFormat) { buffer, time in
                let rms = SpeakerDuplexBargeInDetector.computeRMS(buffer: buffer)
                guard let copied = MicPCMFrame.deepCopy(buffer) else { return }
                onMicFrame(MicPCMFrame(buffer: copied, time: time, rms: rms))
            }
        }

        newEngine.prepare()
        try newEngine.start()

        engine = newEngine
        playerNode = player
    }

    func schedulePlaybackBuffer(_ buffer: AVAudioPCMBuffer, completion: @escaping @Sendable () -> Void) {
        guard let engine, engine.isRunning, let playerNode else {
            completion()
            return
        }
        playerNode.scheduleBuffer(buffer, completionCallbackType: .dataPlayedBack) { _ in
            completion()
        }
        if !playerNode.isPlaying {
            playerNode.play()
        }
    }

    func stopPlayback() {
        playerNode?.stop()
    }

    func stop() {
        if let engine {
            engine.inputNode.removeTap(onBus: 0)
            playerNode?.stop()
            engine.stop()
            engine.reset()
        }
        playerNode = nil
        engine = nil
    }
}

// MARK: - 系统原生 AVSpeechSynthesizer.write 适配器

final class SystemSpeechSynthesizerWriter: SpeechSynthesizerWriting {
    private let synthesizer = AVSpeechSynthesizer()

    func write(
        utterance: AVSpeechUtterance,
        onBuffer: @escaping @Sendable (AVAudioPCMBuffer) -> Void,
        onFinish: @escaping @Sendable () -> Void
    ) {
        synthesizer.write(utterance) { audioBuffer in
            guard let pcm = audioBuffer as? AVAudioPCMBuffer else {
                onFinish()
                return
            }
            // iOS AVSpeechSynthesizer.write 以 0 帧缓冲作为流式合成结束信号
            if pcm.frameLength == 0 {
                onFinish()
            } else {
                onBuffer(pcm)
            }
        }
    }

    func stopSpeakingImmediately() {
        if synthesizer.isSpeaking {
            synthesizer.stopSpeaking(at: .immediate)
        }
    }
}

// MARK: - iOS 原生外放全双工 AEC 引擎（独立隔离原型）

@MainActor
final class SpeakerDuplexAudioEngine: ObservableObject {
    @Published private(set) var state: SpeakerDuplexState = .idle
    @Published private(set) var isSpeaking: Bool = false
    @Published private(set) var lastBargeInAt: Date?
    @Published private(set) var rebuildCount: Int = 0
    @Published private(set) var wasPhoneRecorderActiveBeforeStart: Bool = false
    @Published var lastError: String?

    var onMicPCMBuffer: ((AVAudioPCMBuffer, AVAudioTime) -> Void)?
    var onBargeIn: (() -> Void)?

    let headphonePolicy: SpeakerDuplexHeadphonePolicy
    let playbackGain: Float

    var bargeInThreshold: Float {
        bargeInDetector.config.rmsThreshold
    }

    private let sessionController: AudioSessionControlling
    private let backend: DuplexAudioGraphBackend
    private let synthesizer: SpeechSynthesizerWriting
    private let pcmConverter: SpeakerDuplexPCMConverter
    private let bargeInDetector: SpeakerDuplexBargeInDetector
    private let featureDefaults: UserDefaults
    private let notificationCenter: NotificationCenter
    private weak var recorderCoordinator: PhoneRecorderCoordinating?

    private var isActiveSession = false
    private var ownsAudioSession = false
    private var isRebuilding = false
    private var isSpeakingStream = false
    private var previousSessionSnapshot: AudioSessionSnapshot?
    private var playbackGeneration: UInt64 = 0
    private var pendingScheduledBuffers: Int = 0
    private var observerTokens: [NSObjectProtocol] = []

    init(
        sessionController: AudioSessionControlling = SystemAudioSessionController(),
        backend: DuplexAudioGraphBackend? = nil,
        synthesizer: SpeechSynthesizerWriting = SystemSpeechSynthesizerWriter(),
        pcmConverter: SpeakerDuplexPCMConverter = SpeakerDuplexPCMConverter(),
        bargeInDetector: SpeakerDuplexBargeInDetector = SpeakerDuplexBargeInDetector(),
        recorderCoordinator: PhoneRecorderCoordinating? = nil,
        headphonePolicy: SpeakerDuplexHeadphonePolicy = .yieldToPreserveA2DP,
        playbackGain: Float = SpeakerDuplexPCMProcessor.defaultPlaybackGain,
        featureDefaults: UserDefaults = .standard,
        notificationCenter: NotificationCenter = .default
    ) {
        let clampedGain = SpeakerDuplexPCMProcessor.clampGain(playbackGain)
        self.sessionController = sessionController
        self.backend = backend ?? AVAudioEngineDuplexBackend()
        self.synthesizer = synthesizer
        self.pcmConverter = pcmConverter
        self.bargeInDetector = bargeInDetector
        self.recorderCoordinator = recorderCoordinator
        self.headphonePolicy = headphonePolicy
        self.playbackGain = clampedGain
        self.featureDefaults = featureDefaults
        self.notificationCenter = notificationCenter
    }

    deinit {
        for token in observerTokens {
            notificationCenter.removeObserver(token)
        }
    }

    func attachRecorderCoordinator(_ coordinator: PhoneRecorderCoordinating?) {
        recorderCoordinator = coordinator
    }

    /// 启动外放全双工引擎（严格受实验开关门控，默认关闭不触碰现有音频链路）。
    func start() async throws {
        guard SpeakerDuplexFeatureFlag.isEnabled(defaults: featureDefaults) else {
            lastError = SpeakerDuplexError.featureDisabled.errorDescription
            throw SpeakerDuplexError.featureDisabled
        }
        guard !isActiveSession else { return }

        lastError = nil
        let outputs = sessionController.currentOutputPortTypes
        let plan = SpeakerDuplexRoutingPolicy.plan(outputs: outputs, headphonePolicy: headphonePolicy)
        if plan.shouldYieldForHeadphones {
            state = .yieldedToHeadphones
            return
        }

        // 启动前记录原 AVAudioSession 快照并显式暂停 PhoneRecorder
        previousSessionSnapshot = sessionController.currentSnapshot
        if recorderCoordinator?.isRecording == true {
            wasPhoneRecorderActiveBeforeStart = true
            recorderCoordinator?.pauseForSpeakerDuplex()
        } else {
            wasPhoneRecorderActiveBeforeStart = false
        }

        do {
            try applySessionPlan(plan)
            ownsAudioSession = true
            try startAudioGraph()
            installObservers()
            isActiveSession = true
            state = .listening
        } catch {
            lastError = error.localizedDescription
            state = .failed(error.localizedDescription)
            await cleanupAndRestoreRecorder(deactivateSession: true)
            throw error
        }
    }

    /// 将文本通过原生 `AVSpeechSynthesizer.write` 合成 PCM，经复用重采样器格式对齐并限幅后送入同一 `AVAudioEngine` 播放。
    func speak(_ text: String, language: String = "zh-CN") {
        guard isActiveSession, state == .listening || state == .speaking else { return }
        let cleaned = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleaned.isEmpty else { return }

        interruptPlayback(transitionToListening: false)
        playbackGeneration &+= 1
        let activeGen = playbackGeneration
        pendingScheduledBuffers = 0
        isSpeakingStream = true
        pcmConverter.resetForNewUtterance()
        bargeInDetector.reset()
        isSpeaking = true
        state = .speaking

        let utterance = AVSpeechUtterance(string: cleaned)
        utterance.voice = AVSpeechSynthesisVoice(language: language)
        utterance.rate = AVSpeechUtteranceDefaultSpeechRate * 1.02

        let targetFormat = backend.playbackFormat
        let gain = playbackGain
        let converter = pcmConverter

        synthesizer.write(
            utterance: utterance,
            onBuffer: { [weak self] sourceBuffer in
                guard let self else { return }
                let converted: AVAudioPCMBuffer?
                do {
                    converted = try converter.convertAndClamp(
                        source: sourceBuffer,
                        to: targetFormat,
                        gain: gain
                    )
                } catch {
                    Task { @MainActor [weak self] in
                        guard let self, self.playbackGeneration == activeGen else { return }
                        self.lastError = error.localizedDescription
                        self.interruptPlayback(transitionToListening: true)
                    }
                    return
                }
                guard let converted else { return }
                Task { @MainActor [weak self] in
                    guard let self, self.isActiveSession, self.playbackGeneration == activeGen else { return }
                    self.pendingScheduledBuffers += 1
                    self.backend.schedulePlaybackBuffer(converted) { [weak self] in
                        Task { @MainActor [weak self] in
                            guard let self, self.playbackGeneration == activeGen else { return }
                            self.pendingScheduledBuffers = max(0, self.pendingScheduledBuffers - 1)
                            self.finishSpeakingIfDrained(generation: activeGen)
                        }
                    }
                }
            },
            onFinish: { [weak self] in
                Task { @MainActor [weak self] in
                    guard let self, self.playbackGeneration == activeGen else { return }
                    self.isSpeakingStream = false
                    self.finishSpeakingIfDrained(generation: activeGen)
                }
            }
        )
    }

    private func finishSpeakingIfDrained(generation: UInt64) {
        guard playbackGeneration == generation,
              !isSpeakingStream,
              pendingScheduledBuffers == 0,
              state == .speaking else {
            return
        }
        isSpeaking = false
        state = .listening
    }

    /// 主动打断当前外放播报（或由近端人声插话检测触发）。
    func interruptPlayback(transitionToListening: Bool = true) {
        playbackGeneration &+= 1
        pendingScheduledBuffers = 0
        isSpeakingStream = false
        synthesizer.stopSpeakingImmediately()
        backend.stopPlayback()
        bargeInDetector.reset()
        isSpeaking = false
        if transitionToListening, isActiveSession {
            state = .listening
        }
    }

    /// 退出外放双讲，完整还原并归还音频会话，按需恢复原有的 `PhoneRecorder` 24h 录音。
    /// 若当前未持有会话（`.idle` / `.yieldedToHeadphones`），严格空操作，绝不误拔共享 `AVAudioSession`。
    func stop() async {
        guard isActiveSession || ownsAudioSession else {
            removeObservers()
            return
        }
        removeObservers()
        isActiveSession = false
        interruptPlayback(transitionToListening: false)
        await cleanupAndRestoreRecorder(deactivateSession: true)
        state = .idle
    }

    // MARK: - 麦克风 PCM 与插话检测入口

    func processIncomingMicFrame(_ frame: MicPCMFrame) {
        onMicPCMBuffer?(frame.buffer, frame.time)
        if bargeInDetector.process(rms: frame.rms, isCurrentlySpeaking: state == .speaking) {
            triggerBargeIn()
        }
    }

    func processIncomingMicBuffer(_ buffer: AVAudioPCMBuffer, time: AVAudioTime) {
        let rms = SpeakerDuplexBargeInDetector.computeRMS(buffer: buffer)
        processIncomingMicFrame(MicPCMFrame(buffer: buffer, time: time, rms: rms))
    }

    private func triggerBargeIn() {
        guard state == .speaking else { return }
        interruptPlayback(transitionToListening: true)
        lastBargeInAt = Date()
        onBargeIn?()
    }

    // MARK: - 路由热插拔 / 引擎配置变更 / 系统中断处理

    func handleRouteChange(reason: AVAudioSession.RouteChangeReason, currentOutputs: [AVAudioSession.Port]? = nil) async {
        guard isActiveSession, !isRebuilding, state != .interrupted else { return }
        // 仅响应物理设备插拔，严禁订阅自我触发的 .override / .categoryChange / .routeConfigurationChange 防止死循环
        switch reason {
        case .newDeviceAvailable, .oldDeviceUnavailable:
            break
        default:
            return
        }

        let outputs = currentOutputs ?? sessionController.currentOutputPortTypes
        let plan = SpeakerDuplexRoutingPolicy.plan(outputs: outputs, headphonePolicy: headphonePolicy)
        if plan.shouldYieldForHeadphones {
            // 插回耳机时优雅退出 `.voiceChat`，还原并归还会话，不强迫降级音栖 A2DP
            removeObservers()
            isActiveSession = false
            interruptPlayback(transitionToListening: false)
            await cleanupAndRestoreRecorder(deactivateSession: true)
            state = .yieldedToHeadphones
            return
        }

        await rebuildGraph(with: plan)
    }

    func handleEngineConfigurationChange() async {
        guard isActiveSession, !isRebuilding, state != .interrupted else { return }
        let plan = SpeakerDuplexRoutingPolicy.plan(
            outputs: sessionController.currentOutputPortTypes,
            headphonePolicy: headphonePolicy
        )
        if plan.shouldYieldForHeadphones {
            removeObservers()
            isActiveSession = false
            interruptPlayback(transitionToListening: false)
            await cleanupAndRestoreRecorder(deactivateSession: true)
            state = .yieldedToHeadphones
            return
        }
        await rebuildGraph(with: plan)
    }

    func handleInterruption(
        type: AVAudioSession.InterruptionType,
        options: AVAudioSession.InterruptionOptions = .shouldResume
    ) async {
        guard isActiveSession else { return }
        switch type {
        case .began:
            interruptPlayback(transitionToListening: false)
            backend.stop()
            state = .interrupted
        case .ended:
            // 系统未允许恢复时保持中断态，绝不强行抢占来电/闹钟会话
            guard options.contains(.shouldResume) else { return }
            let plan = SpeakerDuplexRoutingPolicy.plan(
                outputs: sessionController.currentOutputPortTypes,
                headphonePolicy: headphonePolicy
            )
            if plan.shouldYieldForHeadphones {
                removeObservers()
                isActiveSession = false
                await cleanupAndRestoreRecorder(deactivateSession: true)
                state = .yieldedToHeadphones
            } else {
                state = .listening
                await rebuildGraph(with: plan)
            }
        @unknown default:
            break
        }
    }

    // MARK: - 内部辅助

    private func applySessionPlan(_ plan: SpeakerDuplexSessionPlan) throws {
        try sessionController.setCategory(plan.category, mode: plan.mode, options: plan.options)
        try sessionController.setActive(true, options: [])
        try sessionController.overrideOutputAudioPort(plan.portOverride)
    }

    private func startAudioGraph() throws {
        try backend.start { [weak self] frame in
            Task { @MainActor [weak self] in
                self?.processIncomingMicFrame(frame)
            }
        }
    }

    private func rebuildGraph(with plan: SpeakerDuplexSessionPlan) async {
        guard !isRebuilding, isActiveSession, state != .interrupted else { return }
        isRebuilding = true
        defer { isRebuilding = false }

        interruptPlayback(transitionToListening: false)
        backend.stop()
        do {
            try applySessionPlan(plan)
            try startAudioGraph()
            // 重新绑定新 AVAudioEngine 实例的 ConfigurationChange 监听
            installObservers()
            rebuildCount += 1
            state = .listening
            lastError = nil
        } catch {
            // 重建失败时必须彻底重置会话状态并恢复 PhoneRecorder
            removeObservers()
            isActiveSession = false
            lastError = error.localizedDescription
            state = .failed(error.localizedDescription)
            await cleanupAndRestoreRecorder(deactivateSession: true)
        }
    }

    private func cleanupAndRestoreRecorder(deactivateSession: Bool) async {
        backend.stop()
        if deactivateSession, ownsAudioSession {
            ownsAudioSession = false
            try? sessionController.overrideOutputAudioPort(.none)
            if let snapshot = previousSessionSnapshot {
                try? sessionController.setCategory(snapshot.category, mode: snapshot.mode, options: snapshot.options)
                previousSessionSnapshot = nil
            }
            try? sessionController.setActive(false, options: .notifyOthersOnDeactivation)
        } else {
            previousSessionSnapshot = nil
        }
        if wasPhoneRecorderActiveBeforeStart {
            wasPhoneRecorderActiveBeforeStart = false
            try? await recorderCoordinator?.resumeAfterSpeakerDuplex()
        }
    }

    private func installObservers() {
        removeObservers()

        let routeToken = notificationCenter.addObserver(
            forName: AVAudioSession.routeChangeNotification,
            object: nil,
            queue: .main
        ) { [weak self] note in
            let raw = note.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt ?? 0
            let reason = AVAudioSession.RouteChangeReason(rawValue: raw) ?? .unknown
            Task { @MainActor [weak self] in
                await self?.handleRouteChange(reason: reason)
            }
        }

        // 严格绑定当前 AVAudioEngine 实例，避免响应进程内其他引擎配置变化
        let configToken = notificationCenter.addObserver(
            forName: .AVAudioEngineConfigurationChange,
            object: backend.observedEngineObject,
            queue: .main
        ) { [weak self] _ in
            Task { @MainActor [weak self] in
                await self?.handleEngineConfigurationChange()
            }
        }

        let interruptToken = notificationCenter.addObserver(
            forName: AVAudioSession.interruptionNotification,
            object: nil,
            queue: .main
        ) { [weak self] note in
            guard let raw = note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt,
                  let type = AVAudioSession.InterruptionType(rawValue: raw) else { return }
            let optRaw = note.userInfo?[AVAudioSessionInterruptionOptionKey] as? UInt ?? 0
            let options = AVAudioSession.InterruptionOptions(rawValue: optRaw)
            Task { @MainActor [weak self] in
                await self?.handleInterruption(type: type, options: options)
            }
        }

        observerTokens = [routeToken, configToken, interruptToken]
    }

    private func removeObservers() {
        for token in observerTokens {
            notificationCenter.removeObserver(token)
        }
        observerTokens.removeAll()
    }
}
