import AVFoundation
import XCTest
@testable import Hibi

@MainActor
final class SpeakerDuplexAudioEngineTests: XCTestCase {

    private var defaultsSuiteName: String!
    private var testDefaults: UserDefaults!

    override func setUp() {
        super.setUp()
        defaultsSuiteName = "hibi.speakerDuplex.tests.\(UUID().uuidString)"
        testDefaults = UserDefaults(suiteName: defaultsSuiteName)!
    }

    override func tearDown() {
        if let suite = defaultsSuiteName {
            UserDefaults.standard.removePersistentDomain(forName: suite)
        }
        testDefaults = nil
        defaultsSuiteName = nil
        super.tearDown()
    }

    // MARK: - 1. 隔离开关默认关闭，绝不触碰现有会话与录音

    func testFeatureFlagDefaultDisabledPreventsStartAndTouchesNothing() async {
        XCTAssertFalse(SpeakerDuplexFeatureFlag.isEnabled(defaults: testDefaults))

        let session = MockAudioSessionController(outputs: [.builtInSpeaker])
        let backend = MockDuplexBackend()
        let recorder = MockPhoneRecorderCoordinator(isRecording: true)
        let engine = SpeakerDuplexAudioEngine(
            sessionController: session,
            backend: backend,
            synthesizer: MockSpeechSynthesizerWriter(),
            recorderCoordinator: recorder,
            featureDefaults: testDefaults
        )

        do {
            try await engine.start()
            XCTFail("开关关闭时 start() 必须抛出 featureDisabled")
        } catch let error as SpeakerDuplexError {
            XCTAssertEqual(error, .featureDisabled)
        } catch {
            XCTFail("未预期的错误类型: \(error)")
        }

        XCTAssertTrue(session.events.isEmpty, "开关关闭时不得改动 AVAudioSession")
        XCTAssertEqual(backend.startCount, 0)
        XCTAssertEqual(recorder.pauseCount, 0, "开关关闭时不得暂停 PhoneRecorder")
        XCTAssertEqual(engine.state, .idle)
    }

    // MARK: - 2. 音频会话模式与外放/耳机路由决策

    func testRoutingPolicyForSpeakerAndHeadphones() {
        let speakerPlan = SpeakerDuplexRoutingPolicy.plan(
            outputs: [.builtInReceiver],
            headphonePolicy: .yieldToPreserveA2DP
        )
        XCTAssertEqual(speakerPlan.category, .playAndRecord)
        XCTAssertEqual(speakerPlan.mode, .voiceChat)
        XCTAssertTrue(speakerPlan.options.contains(.defaultToSpeaker))
        XCTAssertTrue(speakerPlan.options.contains(.allowBluetoothHFP))
        XCTAssertEqual(speakerPlan.portOverride, .speaker, "非耳机态必须显式 overrideOutputAudioPort(.speaker) 防切听筒")
        XCTAssertFalse(speakerPlan.shouldYieldForHeadphones)

        for hpPort: AVAudioSession.Port in [.bluetoothA2DP, .bluetoothHFP, .bluetoothLE, .headphones, .usbAudio] {
            let yieldPlan = SpeakerDuplexRoutingPolicy.plan(
                outputs: [hpPort],
                headphonePolicy: .yieldToPreserveA2DP
            )
            XCTAssertEqual(yieldPlan.portOverride, .none)
            XCTAssertTrue(yieldPlan.shouldYieldForHeadphones, "插回 \(hpPort.rawValue) 默认应让出 .voiceChat 保护音栖 A2DP")

            let stayPlan = SpeakerDuplexRoutingPolicy.plan(
                outputs: [hpPort],
                headphonePolicy: .stayActiveOnHeadphones
            )
            XCTAssertEqual(stayPlan.portOverride, .none)
            XCTAssertFalse(stayPlan.shouldYieldForHeadphones)
        }
    }

    // MARK: - 3. TTS PCM 重采样对齐与增益钳位（<= 0.8 防削波，连续分块复用转换器）

    func testPCMConversionResamplesAndClampsGainBelowZeroPointEight() throws {
        XCTAssertEqual(SpeakerDuplexPCMProcessor.clampGain(1.5), 0.8, accuracy: 0.0001)
        XCTAssertEqual(SpeakerDuplexPCMProcessor.clampGain(-0.3), 0.0, accuracy: 0.0001)
        XCTAssertEqual(SpeakerDuplexPCMProcessor.clampGain(0.65), 0.65, accuracy: 0.0001)

        let srcFormat = AVAudioFormat(
            commonFormat: .pcmFormatInt16,
            sampleRate: 22_050,
            channels: 1,
            interleaved: false
        )!
        let srcFrames: AVAudioFrameCount = 2205
        let srcBuffer = AVAudioPCMBuffer(pcmFormat: srcFormat, frameCapacity: srcFrames)!
        srcBuffer.frameLength = srcFrames
        let int16Ptr = srcBuffer.int16ChannelData![0]
        for i in 0..<Int(srcFrames) {
            let sample = sin(Double(i) * 2.0 * .pi * 440.0 / 22_050.0)
            int16Ptr[i] = Int16(max(-32767.0, min(32767.0, sample * 32767.0)))
        }

        let targetFormat = AVAudioFormat(standardFormatWithSampleRate: 48_000, channels: 1)!
        let converter = SpeakerDuplexPCMConverter()
        converter.resetForNewUtterance()
        let chunk1 = try XCTUnwrap(converter.convertAndClamp(source: srcBuffer, to: targetFormat, gain: 1.6))
        let chunk2 = try XCTUnwrap(converter.convertAndClamp(source: srcBuffer, to: targetFormat, gain: 1.6))

        for converted in [chunk1, chunk2] {
            XCTAssertEqual(converted.format.sampleRate, 48_000, accuracy: 0.1)
            XCTAssertEqual(converted.format.channelCount, 1)
            XCTAssertGreaterThan(converted.frameLength, 4000)

            let outPtr = converted.floatChannelData![0]
            var peak: Float = 0
            for i in 0..<Int(converted.frameLength) {
                peak = max(peak, abs(outPtr[i]))
            }
            XCTAssertGreaterThan(peak, 0.5)
            XCTAssertLessThanOrEqual(peak, SpeakerDuplexPCMProcessor.maxSafePlaybackGain + 0.0001)
        }
    }

    // MARK: - 4. 同引擎 TTS 注入与真人插话打断（Barge-In）状态迁移

    func testSpeakSchedulesClampedPCMAndBargeInInterruptsImmediately() async throws {
        SpeakerDuplexFeatureFlag.setEnabled(true, defaults: testDefaults)

        let session = MockAudioSessionController(outputs: [.builtInSpeaker])
        let backend = MockDuplexBackend()
        let synth = MockSpeechSynthesizerWriter()
        let detector = SpeakerDuplexBargeInDetector(
            config: SpeakerDuplexBargeInConfig(rmsThreshold: 0.05, requiredConsecutiveFrames: 3)
        )
        let engine = SpeakerDuplexAudioEngine(
            sessionController: session,
            backend: backend,
            synthesizer: synth,
            bargeInDetector: detector,
            playbackGain: 0.95,
            featureDefaults: testDefaults
        )
        XCTAssertEqual(engine.playbackGain, 0.8, accuracy: 0.0001)

        var bargeInTriggeredCount = 0
        engine.onBargeIn = { bargeInTriggeredCount += 1 }

        try await engine.start()
        XCTAssertEqual(engine.state, .listening)

        engine.speak("测试箱庭外放双讲回声抵消")
        XCTAssertEqual(engine.state, .speaking)
        XCTAssertTrue(engine.isSpeaking)

        let ttsBuffer = makeFloatPCMBuffer(sampleRate: 48_000, frames: 512, amplitude: 1.0)
        synth.emitBuffer(ttsBuffer)
        try await Task.sleep(for: .milliseconds(30))

        XCTAssertEqual(backend.scheduledBuffers.count, 1)
        if let scheduled = backend.scheduledBuffers.first {
            XCTAssertLessThanOrEqual(maxAmplitude(scheduled), 0.8001)
        }

        let loudFrame = makeFloatPCMBuffer(sampleRate: 48_000, frames: 256, amplitude: 0.25)
        let quietFrame = makeFloatPCMBuffer(sampleRate: 48_000, frames: 256, amplitude: 0.005)
        let dummyTime = AVAudioTime(sampleTime: 0, atRate: 48_000)

        engine.processIncomingMicBuffer(loudFrame, time: dummyTime)
        engine.processIncomingMicBuffer(quietFrame, time: dummyTime)
        XCTAssertEqual(engine.state, .speaking)
        XCTAssertEqual(bargeInTriggeredCount, 0)

        engine.processIncomingMicBuffer(loudFrame, time: dummyTime)
        engine.processIncomingMicBuffer(loudFrame, time: dummyTime)
        engine.processIncomingMicBuffer(loudFrame, time: dummyTime)

        XCTAssertEqual(engine.state, .listening)
        XCTAssertFalse(engine.isSpeaking)
        XCTAssertEqual(bargeInTriggeredCount, 1)
        XCTAssertNotNil(engine.lastBargeInAt)
        XCTAssertGreaterThanOrEqual(backend.stopPlaybackCount, 1)
        XCTAssertGreaterThanOrEqual(synth.stopCount, 1)
    }

    // MARK: - 5. 退出归还会话（含还原原 category/mode）与 PhoneRecorder 暂停/恢复协调

    func testPhoneRecorderPauseAndResumeCoordinationAndSessionDeactivation() async throws {
        SpeakerDuplexFeatureFlag.setEnabled(true, defaults: testDefaults)

        let originalSnapshot = AudioSessionSnapshot(
            category: .playAndRecord,
            mode: .default,
            options: [.defaultToSpeaker, .allowBluetoothA2DP, .mixWithOthers]
        )
        let session = MockAudioSessionController(outputs: [.builtInSpeaker], snapshot: originalSnapshot)
        let backend = MockDuplexBackend()
        let recorder = MockPhoneRecorderCoordinator(isRecording: true)

        let engine = SpeakerDuplexAudioEngine(
            sessionController: session,
            backend: backend,
            synthesizer: MockSpeechSynthesizerWriter(),
            recorderCoordinator: recorder,
            featureDefaults: testDefaults
        )

        try await engine.start()
        XCTAssertTrue(engine.wasPhoneRecorderActiveBeforeStart)
        XCTAssertEqual(recorder.pauseCount, 1)
        XCTAssertFalse(recorder.isRecording)
        XCTAssertEqual(session.lastPortOverride, .speaker)
        XCTAssertEqual(session.lastMode, .voiceChat)

        await engine.stop()
        XCTAssertEqual(engine.state, .idle)
        XCTAssertFalse(engine.wasPhoneRecorderActiveBeforeStart)
        XCTAssertEqual(backend.stopCount, 1)
        XCTAssertEqual(recorder.resumeCount, 1)
        XCTAssertTrue(recorder.isRecording)
        XCTAssertEqual(session.lastMode, .default, "退出时应先还原原 AVAudioSession mode")
        XCTAssertTrue(session.events.contains(.setActive(false, notifyOthers: true)))
    }

    func testStopDoesNotStartPhoneRecorderIfItWasNotRunningBefore() async throws {
        SpeakerDuplexFeatureFlag.setEnabled(true, defaults: testDefaults)

        let session = MockAudioSessionController(outputs: [.builtInSpeaker])
        let recorder = MockPhoneRecorderCoordinator(isRecording: false)
        let engine = SpeakerDuplexAudioEngine(
            sessionController: session,
            backend: MockDuplexBackend(),
            synthesizer: MockSpeechSynthesizerWriter(),
            recorderCoordinator: recorder,
            featureDefaults: testDefaults
        )

        try await engine.start()
        XCTAssertEqual(recorder.pauseCount, 0)
        await engine.stop()
        XCTAssertEqual(recorder.resumeCount, 0)
    }

    // MARK: - 6. 路由热插拔（插回耳机保音栖 A2DP）与引擎配置变更自动重建

    func testRouteHotPlugYieldsOnHeadphonesToPreserveA2DPAndRebuildsOnSpeakerConfigChange() async throws {
        SpeakerDuplexFeatureFlag.setEnabled(true, defaults: testDefaults)

        let session = MockAudioSessionController(outputs: [.builtInSpeaker])
        let backend = MockDuplexBackend()
        let recorder = MockPhoneRecorderCoordinator(isRecording: true)
        let engine = SpeakerDuplexAudioEngine(
            sessionController: session,
            backend: backend,
            synthesizer: MockSpeechSynthesizerWriter(),
            recorderCoordinator: recorder,
            headphonePolicy: .yieldToPreserveA2DP,
            featureDefaults: testDefaults
        )

        try await engine.start()
        XCTAssertEqual(engine.rebuildCount, 0)

        await engine.handleEngineConfigurationChange()
        XCTAssertEqual(engine.state, .listening)
        XCTAssertEqual(engine.rebuildCount, 1)
        XCTAssertEqual(backend.startCount, 2)

        await engine.handleInterruption(type: .began)
        XCTAssertEqual(engine.state, .interrupted)
        await engine.handleInterruption(type: .ended, options: .shouldResume)
        XCTAssertEqual(engine.state, .listening)
        XCTAssertEqual(engine.rebuildCount, 2)

        session.currentOutputPortTypes = [.bluetoothA2DP]
        await engine.handleRouteChange(reason: .newDeviceAvailable)
        XCTAssertEqual(engine.state, .yieldedToHeadphones)
        XCTAssertEqual(recorder.resumeCount, 1)
        XCTAssertTrue(session.events.contains(.setActive(false, notifyOthers: true)))
    }

    // MARK: - 7. B1 回归：空态/已让出态调 stop() 绝不拔断共享 AVAudioSession 与 PhoneRecorder

    func testStopInIdleAndYieldedStateNeverDeactivatesSessionOrBreaksPhoneRecorder() async throws {
        SpeakerDuplexFeatureFlag.setEnabled(true, defaults: testDefaults)

        let session = MockAudioSessionController(outputs: [.bluetoothA2DP])
        let recorder = MockPhoneRecorderCoordinator(isRecording: true)
        let engine = SpeakerDuplexAudioEngine(
            sessionController: session,
            backend: MockDuplexBackend(),
            synthesizer: MockSpeechSynthesizerWriter(),
            recorderCoordinator: recorder,
            headphonePolicy: .yieldToPreserveA2DP,
            featureDefaults: testDefaults
        )

        // .idle 态调 stop()：不得调 setActive(false)，不得触碰 PhoneRecorder
        await engine.stop()
        XCTAssertTrue(session.events.isEmpty, ".idle 态 stop() 绝不可调用 AVAudioSession.setActive(false)")
        XCTAssertTrue(recorder.isRecording)

        // 耳机已连接时 start() 直接让出 -> .yieldedToHeadphones，再调 stop() 同样不得拔断会话
        try await engine.start()
        XCTAssertEqual(engine.state, .yieldedToHeadphones)
        await engine.stop()
        XCTAssertTrue(session.events.isEmpty, ".yieldedToHeadphones 态 stop() 绝不可停用共享会话")
        XCTAssertEqual(recorder.pauseCount, 0)
        XCTAssertTrue(recorder.isRecording)
    }

    // MARK: - 8. B2 回归：忽略自激路由事件，且 .interrupted（来电中）绝不强行重建 VPIO

    func testRouteChangeIgnoresSelfTriggeredReasonsAndInterruptedBlocksRebuild() async throws {
        SpeakerDuplexFeatureFlag.setEnabled(true, defaults: testDefaults)

        let session = MockAudioSessionController(outputs: [.builtInSpeaker])
        let backend = MockDuplexBackend()
        let engine = SpeakerDuplexAudioEngine(
            sessionController: session,
            backend: backend,
            synthesizer: MockSpeechSynthesizerWriter(),
            featureDefaults: testDefaults
        )

        try await engine.start()
        XCTAssertEqual(engine.rebuildCount, 0)

        // 自我触发的 .override / .categoryChange / .routeConfigurationChange 必须全部忽略，杜绝死循环
        await engine.handleRouteChange(reason: .override)
        await engine.handleRouteChange(reason: .categoryChange)
        await engine.handleRouteChange(reason: .routeConfigurationChange)
        XCTAssertEqual(engine.rebuildCount, 0)
        XCTAssertEqual(backend.startCount, 1)

        // 来电中断中：路由事件、引擎配置变化、以及无 .shouldResume 的 ended 均不得重建 VPIO
        await engine.handleInterruption(type: .began)
        XCTAssertEqual(engine.state, .interrupted)

        await engine.handleRouteChange(reason: .oldDeviceUnavailable)
        await engine.handleEngineConfigurationChange()
        await engine.handleInterruption(type: .ended, options: [])
        XCTAssertEqual(engine.state, .interrupted)
        XCTAssertEqual(engine.rebuildCount, 0)
        XCTAssertEqual(backend.startCount, 1)

        // 仅在收到 .ended + .shouldResume 后恢复重建
        await engine.handleInterruption(type: .ended, options: .shouldResume)
        XCTAssertEqual(engine.state, .listening)
        XCTAssertEqual(engine.rebuildCount, 1)
    }

    // MARK: - 9. I1/I3 回归：TTS 流式分块间隙不早退 .speaking；重建失败必恢复 PhoneRecorder

    func testStreamingTTSChunkGapKeepsSpeakingStateUntilFinishAndRebuildFailureRestoresRecorder() async throws {
        SpeakerDuplexFeatureFlag.setEnabled(true, defaults: testDefaults)

        let session = MockAudioSessionController(outputs: [.builtInSpeaker])
        let backend = MockDuplexBackend()
        let synth = MockSpeechSynthesizerWriter()
        let recorder = MockPhoneRecorderCoordinator(isRecording: true)
        let engine = SpeakerDuplexAudioEngine(
            sessionController: session,
            backend: backend,
            synthesizer: synth,
            recorderCoordinator: recorder,
            featureDefaults: testDefaults
        )

        try await engine.start()
        engine.speak("第一块和第二块之间有流式合成间隙")
        XCTAssertEqual(engine.state, .speaking)

        // 块 1 推入并播完（pendingScheduledBuffers 归零），但流式合成尚未结束（onFinish 未到）
        synth.emitBuffer(makeFloatPCMBuffer(sampleRate: 48_000, frames: 256, amplitude: 0.5))
        try await Task.sleep(for: .milliseconds(25))
        backend.completeAllPendingBuffers()
        try await Task.sleep(for: .milliseconds(25))

        XCTAssertEqual(engine.state, .speaking, "流式合成未结束前，块间缓冲归零不得提前退回 .listening")
        XCTAssertTrue(engine.isSpeaking)

        // 收到 onFinish 后且缓冲已播空，才正常切回 .listening
        synth.emitFinish()
        try await Task.sleep(for: .milliseconds(25))
        XCTAssertEqual(engine.state, .listening)
        XCTAssertFalse(engine.isSpeaking)

        // 模拟重建引擎失败：必须清掉会话占用并恢复 PhoneRecorder
        backend.failNextStart = true
        await engine.handleEngineConfigurationChange()
        if case .failed = engine.state {
            // expected
        } else {
            XCTFail("重建失败应进入 .failed 状态，实际为 \(engine.state)")
        }
        XCTAssertEqual(recorder.resumeCount, 1, "rebuildGraph 失败必须恢复被暂停的 PhoneRecorder")
        XCTAssertTrue(recorder.isRecording)
    }

    // MARK: - Helpers

    private func makeFloatPCMBuffer(sampleRate: Double, frames: AVAudioFrameCount, amplitude: Float) -> AVAudioPCMBuffer {
        let format = AVAudioFormat(standardFormatWithSampleRate: sampleRate, channels: 1)!
        let buf = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: frames)!
        buf.frameLength = frames
        let ptr = buf.floatChannelData![0]
        for i in 0..<Int(frames) {
            ptr[i] = amplitude * sin(Float(i) * 2.0 * .pi * 300.0 / Float(sampleRate))
        }
        return buf
    }

    private func maxAmplitude(_ buffer: AVAudioPCMBuffer) -> Float {
        guard let ptr = buffer.floatChannelData?[0] else { return 0 }
        var peak: Float = 0
        for i in 0..<Int(buffer.frameLength) {
            peak = max(peak, abs(ptr[i]))
        }
        return peak
    }
}

// MARK: - Deterministic Test Doubles

private final class MockAudioSessionController: AudioSessionControlling {
    enum Event: Equatable {
        case setCategory(AVAudioSession.Category, AVAudioSession.Mode)
        case overridePort(AVAudioSession.PortOverride)
        case setActive(Bool, notifyOthers: Bool)
    }

    var currentOutputPortTypes: [AVAudioSession.Port]
    var currentSnapshot: AudioSessionSnapshot
    var events: [Event] = []
    var lastMode: AVAudioSession.Mode?
    var lastPortOverride: AVAudioSession.PortOverride?

    init(
        outputs: [AVAudioSession.Port],
        snapshot: AudioSessionSnapshot = AudioSessionSnapshot(category: .ambient, mode: .default, options: [])
    ) {
        self.currentOutputPortTypes = outputs
        self.currentSnapshot = snapshot
    }

    func setCategory(
        _ category: AVAudioSession.Category,
        mode: AVAudioSession.Mode,
        options: AVAudioSession.CategoryOptions
    ) throws {
        lastMode = mode
        currentSnapshot = AudioSessionSnapshot(category: category, mode: mode, options: options)
        events.append(.setCategory(category, mode))
    }

    func overrideOutputAudioPort(_ portOverride: AVAudioSession.PortOverride) throws {
        lastPortOverride = portOverride
        events.append(.overridePort(portOverride))
    }

    func setActive(_ active: Bool, options: AVAudioSession.SetActiveOptions) throws {
        events.append(.setActive(active, notifyOthers: options.contains(.notifyOthersOnDeactivation)))
    }
}

private final class MockDuplexBackend: DuplexAudioGraphBackend {
    var isRunning: Bool = false
    var playbackFormat: AVAudioFormat = AVAudioFormat(standardFormatWithSampleRate: 48_000, channels: 1)!
    var observedEngineObject: AnyObject? { nil }
    var startCount: Int = 0
    var stopCount: Int = 0
    var stopPlaybackCount: Int = 0
    var failNextStart: Bool = false
    var scheduledBuffers: [AVAudioPCMBuffer] = []
    var pendingCompletions: [@Sendable () -> Void] = []

    func start(onMicFrame: @escaping @Sendable (MicPCMFrame) -> Void) throws {
        if failNextStart {
            failNextStart = false
            throw SpeakerDuplexError.voiceProcessingUnavailable("simulated rebuild failure")
        }
        startCount += 1
        isRunning = true
    }

    func schedulePlaybackBuffer(_ buffer: AVAudioPCMBuffer, completion: @escaping @Sendable () -> Void) {
        scheduledBuffers.append(buffer)
        pendingCompletions.append(completion)
    }

    func completeAllPendingBuffers() {
        let callbacks = pendingCompletions
        pendingCompletions.removeAll()
        for cb in callbacks {
            cb()
        }
    }

    func stopPlayback() {
        stopPlaybackCount += 1
        pendingCompletions.removeAll()
    }

    func stop() {
        stopCount += 1
        isRunning = false
        pendingCompletions.removeAll()
    }
}

private final class MockSpeechSynthesizerWriter: SpeechSynthesizerWriting {
    var stopCount: Int = 0
    private var activeBufferCallback: (@Sendable (AVAudioPCMBuffer) -> Void)?
    private var activeFinishCallback: (@Sendable () -> Void)?

    func write(
        utterance: AVSpeechUtterance,
        onBuffer: @escaping @Sendable (AVAudioPCMBuffer) -> Void,
        onFinish: @escaping @Sendable () -> Void
    ) {
        activeBufferCallback = onBuffer
        activeFinishCallback = onFinish
    }

    func emitBuffer(_ buffer: AVAudioPCMBuffer) {
        activeBufferCallback?(buffer)
    }

    func emitFinish() {
        activeFinishCallback?()
    }

    func stopSpeakingImmediately() {
        stopCount += 1
        activeBufferCallback = nil
        activeFinishCallback = nil
    }
}

@MainActor
private final class MockPhoneRecorderCoordinator: PhoneRecorderCoordinating {
    var isRecording: Bool
    var pauseCount: Int = 0
    var resumeCount: Int = 0

    init(isRecording: Bool) {
        self.isRecording = isRecording
    }

    func pauseForSpeakerDuplex() {
        pauseCount += 1
        isRecording = false
    }

    func resumeAfterSpeakerDuplex() async throws {
        resumeCount += 1
        isRecording = true
    }
}
