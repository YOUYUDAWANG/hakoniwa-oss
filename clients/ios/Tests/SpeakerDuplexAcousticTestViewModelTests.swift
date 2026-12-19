import AVFoundation
import SwiftUI
import UIKit
import XCTest
@testable import Hibi

@MainActor
final class SpeakerDuplexAcousticTestViewModelTests: XCTestCase {

    private var defaultsSuiteName: String!
    private var testDefaults: UserDefaults!
    private var testCenter: NotificationCenter!

    override func setUp() {
        super.setUp()
        defaultsSuiteName = "hibi.speakerDuplex.guidedTest.\(UUID().uuidString)"
        testDefaults = UserDefaults(suiteName: defaultsSuiteName)!
        testCenter = NotificationCenter()
    }

    override func tearDown() {
        if let suite = defaultsSuiteName {
            UserDefaults.standard.removePersistentDomain(forName: suite)
        }
        testDefaults = nil
        defaultsSuiteName = nil
        testCenter = nil
        super.tearDown()
    }

    func testFeatureFlagDefaultsFalseAndBlocksStartWithoutTouchingSession() async {
        let session = StubAudioSessionController(outputs: [.builtInSpeaker])
        let backend = StubDuplexBackend()
        let recorder = StubPhoneRecorderCoordinator(isRecording: true)
        let engine = SpeakerDuplexAudioEngine(
            sessionController: session,
            backend: backend,
            synthesizer: StubSpeechSynthesizerWriter(),
            recorderCoordinator: recorder,
            featureDefaults: testDefaults,
            notificationCenter: testCenter
        )

        let vm = SpeakerDuplexAcousticTestViewModel(
            engine: engine,
            recorderCoordinator: recorder,
            routeReader: StubAudioRouteReader(ports: [.builtInSpeaker]),
            featureDefaults: testDefaults,
            notificationCenter: testCenter,
            requestMicPermission: { true }
        )

        XCTAssertFalse(vm.isFeatureEnabled)
        XCTAssertEqual(vm.engineState, .idle)
        XCTAssertEqual(vm.recorderStatus, .recording)
        XCTAssertEqual(vm.checks.count, 6)
        XCTAssertEqual(vm.passedCount, 0)

        await vm.startAndSpeakTestSentence()

        XCTAssertEqual(vm.statusNotice, "请先开启上方的实验开关")
        XCTAssertEqual(vm.engineState, .idle)
        XCTAssertEqual(backend.startCount, 0)
        XCTAssertEqual(recorder.pauseCount, 0)
        XCTAssertTrue(session.events.isEmpty)
    }

    func testMicPermissionDeniedPreventsStartAndSurfacesError() async {
        let session = StubAudioSessionController(outputs: [.builtInSpeaker])
        let backend = StubDuplexBackend()
        let engine = SpeakerDuplexAudioEngine(
            sessionController: session,
            backend: backend,
            synthesizer: StubSpeechSynthesizerWriter(),
            featureDefaults: testDefaults,
            notificationCenter: testCenter
        )
        let vm = SpeakerDuplexAcousticTestViewModel(
            engine: engine,
            routeReader: StubAudioRouteReader(ports: [.builtInSpeaker]),
            featureDefaults: testDefaults,
            notificationCenter: testCenter,
            requestMicPermission: { false }
        )

        await vm.setFeatureEnabled(true)
        await vm.startAndSpeakTestSentence()

        XCTAssertEqual(backend.startCount, 0)
        XCTAssertEqual(vm.engineState, .idle)
        XCTAssertEqual(vm.errorMessage, "没有麦克风权限（设置 → 箱庭 → 麦克风）")
    }

    func testRouteFormattingAndLiveRouteChangeNotification() async {
        XCTAssertEqual(
            SpeakerDuplexAcousticTestViewModel.formatOutputPorts([.builtInSpeaker]),
            "扬声器 (Speaker)"
        )
        XCTAssertEqual(
            SpeakerDuplexAcousticTestViewModel.formatOutputPorts([.builtInReceiver]),
            "听筒 (Receiver)"
        )
        XCTAssertEqual(
            SpeakerDuplexAcousticTestViewModel.formatOutputPorts([.bluetoothA2DP]),
            "AirPods / 蓝牙 A2DP"
        )
        XCTAssertEqual(
            SpeakerDuplexAcousticTestViewModel.formatOutputPorts([.bluetoothHFP]),
            "AirPods / 蓝牙 HFP"
        )
        XCTAssertEqual(
            SpeakerDuplexAcousticTestViewModel.formatOutputPorts([]),
            "未检测到输出路由"
        )

        let routeReader = StubAudioRouteReader(ports: [.builtInSpeaker])
        let engine = SpeakerDuplexAudioEngine(
            sessionController: StubAudioSessionController(outputs: [.builtInSpeaker]),
            backend: StubDuplexBackend(),
            synthesizer: StubSpeechSynthesizerWriter(),
            featureDefaults: testDefaults,
            notificationCenter: testCenter
        )
        let vm = SpeakerDuplexAcousticTestViewModel(
            engine: engine,
            routeReader: routeReader,
            featureDefaults: testDefaults,
            notificationCenter: testCenter,
            requestMicPermission: { true }
        )
        XCTAssertEqual(vm.routeDescription, "扬声器 (Speaker)")

        routeReader.ports = [.bluetoothA2DP]
        testCenter.post(name: AVAudioSession.routeChangeNotification, object: nil)
        for _ in 0..<20 {
            if vm.routeDescription == "AirPods / 蓝牙 A2DP" { break }
            await Task.yield()
        }
        XCTAssertEqual(vm.routeDescription, "AirPods / 蓝牙 A2DP")
    }

    func testGuidedCycleTracksRMSBargeInLatencyAndRestoresRecorder() async {
        let session = StubAudioSessionController(outputs: [.builtInSpeaker])
        let backend = StubDuplexBackend()
        let synth = StubSpeechSynthesizerWriter()
        let recorder = StubPhoneRecorderCoordinator(isRecording: true)
        let detector = SpeakerDuplexBargeInDetector(
            config: SpeakerDuplexBargeInConfig(rmsThreshold: 0.045, requiredConsecutiveFrames: 3)
        )
        let engine = SpeakerDuplexAudioEngine(
            sessionController: session,
            backend: backend,
            synthesizer: synth,
            bargeInDetector: detector,
            recorderCoordinator: recorder,
            featureDefaults: testDefaults,
            notificationCenter: testCenter
        )

        var simulatedNowNs: UInt64 = 1_000_000_000
        let vm = SpeakerDuplexAcousticTestViewModel(
            engine: engine,
            recorderCoordinator: recorder,
            routeReader: StubAudioRouteReader(ports: [.builtInSpeaker]),
            featureDefaults: testDefaults,
            notificationCenter: testCenter,
            bargeInRMSThreshold: 0.045,
            requestMicPermission: { true },
            clockNowNs: { simulatedNowNs }
        )

        await vm.setFeatureEnabled(true)
        await vm.startAndSpeakTestSentence()

        XCTAssertEqual(vm.engineState, .speaking)
        XCTAssertTrue(vm.isSpeaking)
        XCTAssertEqual(vm.recorderStatus, .pausedForDuplex)
        XCTAssertEqual(recorder.pauseCount, 1)
        XCTAssertEqual(synth.spokenTexts, [SpeakerDuplexAcousticTestViewModel.defaultTestSentence])

        let time = AVAudioTime(sampleTime: 0, atRate: 48_000)
        // 静听阶段：低能量帧不触发打断
        let quietBuffer = makeSineBuffer(amplitude: 0.01)
        engine.processIncomingMicBuffer(quietBuffer, time: time)
        XCTAssertEqual(vm.bargeInCount, 0)
        XCTAssertEqual(vm.engineState, .speaking)
        XCTAssertGreaterThan(vm.currentRMS, 0.005)

        // 开口打断：连续 3 帧高能量，模拟经过 46ms
        let loudBuffer = makeSineBuffer(amplitude: 0.20)
        engine.processIncomingMicBuffer(loudBuffer, time: time)
        simulatedNowNs += 23_000_000
        engine.processIncomingMicBuffer(loudBuffer, time: time)
        simulatedNowNs += 23_000_000
        engine.processIncomingMicBuffer(loudBuffer, time: time)

        XCTAssertEqual(vm.bargeInCount, 1)
        XCTAssertEqual(vm.lastBargeInLatencyMs, 46)
        XCTAssertEqual(vm.engineState, .listening)
        XCTAssertGreaterThan(vm.peakRMS, 0.12)

        // 停止并归还音频会话
        await vm.stopAndReleaseSession()
        XCTAssertEqual(vm.engineState, .idle)
        XCTAssertEqual(vm.currentRMS, 0)
        XCTAssertEqual(vm.recorderStatus, .resumedAfterDuplex)
        XCTAssertEqual(recorder.resumeCount, 1)
    }

    func testDisablingToggleWhileActiveStopsEngineAndRestoresRecorder() async {
        let session = StubAudioSessionController(outputs: [.builtInSpeaker])
        let backend = StubDuplexBackend()
        let recorder = StubPhoneRecorderCoordinator(isRecording: true)
        let engine = SpeakerDuplexAudioEngine(
            sessionController: session,
            backend: backend,
            synthesizer: StubSpeechSynthesizerWriter(),
            recorderCoordinator: recorder,
            featureDefaults: testDefaults,
            notificationCenter: testCenter
        )
        let vm = SpeakerDuplexAcousticTestViewModel(
            engine: engine,
            recorderCoordinator: recorder,
            routeReader: StubAudioRouteReader(ports: [.builtInSpeaker]),
            featureDefaults: testDefaults,
            notificationCenter: testCenter,
            requestMicPermission: { true }
        )

        await vm.setFeatureEnabled(true)
        await vm.startAndSpeakTestSentence()
        XCTAssertEqual(vm.engineState, .speaking)

        await vm.setFeatureEnabled(false)
        XCTAssertFalse(vm.isFeatureEnabled)
        XCTAssertEqual(vm.engineState, .idle)
        XCTAssertEqual(vm.recorderStatus, .resumedAfterDuplex)
        XCTAssertEqual(recorder.resumeCount, 1)
    }

    func testChecklistAndAcceptanceSummaryContainMeasuredTelemetry() async {
        let session = StubAudioSessionController(outputs: [.builtInSpeaker])
        let backend = StubDuplexBackend()
        let recorder = StubPhoneRecorderCoordinator(isRecording: false)
        let engine = SpeakerDuplexAudioEngine(
            sessionController: session,
            backend: backend,
            synthesizer: StubSpeechSynthesizerWriter(),
            recorderCoordinator: recorder,
            featureDefaults: testDefaults,
            notificationCenter: testCenter
        )
        var clockNs: UInt64 = 500_000_000
        let vm = SpeakerDuplexAcousticTestViewModel(
            engine: engine,
            recorderCoordinator: recorder,
            routeReader: StubAudioRouteReader(ports: [.builtInSpeaker]),
            featureDefaults: testDefaults,
            notificationCenter: testCenter,
            requestMicPermission: { true },
            clockNowNs: { clockNs }
        )

        await vm.setFeatureEnabled(true)
        await vm.startAndSpeakTestSentence()

        let time = AVAudioTime(sampleTime: 0, atRate: 48_000)
        let loud = makeSineBuffer(amplitude: 0.22)
        engine.processIncomingMicBuffer(loud, time: time)
        clockNs += 21_000_000
        engine.processIncomingMicBuffer(loud, time: time)
        clockNs += 21_000_000
        engine.processIncomingMicBuffer(loud, time: time)

        vm.setCheck(.speakerRoute, checked: true)
        vm.setCheck(.noSelfTrigger, checked: true)
        vm.toggleCheck(.bargeInInterrupt)

        let freshSuite = "hibi.speakerDuplex.fresh.\(UUID().uuidString)"
        let freshDefaults = UserDefaults(suiteName: freshSuite)!
        XCTAssertFalse(SpeakerDuplexFeatureFlag.isEnabled(defaults: freshDefaults))
        UserDefaults.standard.removePersistentDomain(forName: freshSuite)
        XCTAssertEqual(vm.passedCount, 3)

        let summary = vm.buildAcceptanceSummary()
        XCTAssertTrue(summary.contains("实验开关：开启"))
        XCTAssertTrue(summary.contains("当前路由：扬声器 (Speaker)"))
        XCTAssertTrue(summary.contains("插话打断：1 次 · 最近响应 42 ms"))
        XCTAssertTrue(summary.contains("验收勾选（3/6）："))
        XCTAssertTrue(summary.contains("[✓] 1. 外放走底部扬声器"))
        XCTAssertTrue(summary.contains("[✓] 3. 说话即刻打断播报"))
        XCTAssertTrue(summary.contains("[ ] 6. 退出归还不断录"))
    }

    func testBackgroundScheduleStopResumesRecorderAndCancelledStartDoesNotLeakSession() async {
        let session = StubAudioSessionController(outputs: [.builtInSpeaker])
        let backend = StubDuplexBackend()
        let recorder = StubPhoneRecorderCoordinator(isRecording: true)
        let engine = SpeakerDuplexAudioEngine(
            sessionController: session,
            backend: backend,
            synthesizer: StubSpeechSynthesizerWriter(),
            recorderCoordinator: recorder,
            featureDefaults: testDefaults,
            notificationCenter: testCenter
        )

        var calledPermission = false
        var triggerStopDuringPermission: (@MainActor () -> Void)?
        let vm = SpeakerDuplexAcousticTestViewModel(
            engine: engine,
            recorderCoordinator: recorder,
            routeReader: StubAudioRouteReader(ports: [.builtInSpeaker]),
            featureDefaults: testDefaults,
            notificationCenter: testCenter,
            requestMicPermission: {
                calledPermission = true
                await MainActor.run {
                    triggerStopDuringPermission?()
                }
                return true
            }
        )
        triggerStopDuringPermission = { [weak vm] in
            _ = vm?.scheduleStopAndReleaseSession()
        }

        await vm.setFeatureEnabled(true)
        await vm.startAndSpeakTestSentence()

        XCTAssertTrue(calledPermission)
        XCTAssertEqual(backend.startCount, 0)
        XCTAssertEqual(recorder.pauseCount, 0)
        XCTAssertEqual(vm.engineState, .idle)

        // 切换到真实授权再测后台停止归还录音
        let vm2 = SpeakerDuplexAcousticTestViewModel(
            engine: engine,
            recorderCoordinator: recorder,
            routeReader: StubAudioRouteReader(ports: [.builtInSpeaker]),
            featureDefaults: testDefaults,
            notificationCenter: testCenter,
            requestMicPermission: { true }
        )
        await vm2.startAndSpeakTestSentence()
        XCTAssertEqual(vm2.engineState, .speaking)
        XCTAssertEqual(recorder.pauseCount, 1)

        await vm2.scheduleStopAndReleaseSession().value
        XCTAssertEqual(vm2.engineState, .idle)
        XCTAssertEqual(recorder.resumeCount, 1)
        XCTAssertEqual(vm2.recorderStatus, .resumedAfterDuplex)
    }

    func testBargeInWithoutCandidateTimestampReportsNilAndBackgroundFrameSafelyHopsToMainActor() async {
        let session = StubAudioSessionController(outputs: [.builtInSpeaker])
        let backend = StubDuplexBackend()
        let engine = SpeakerDuplexAudioEngine(
            sessionController: session,
            backend: backend,
            synthesizer: StubSpeechSynthesizerWriter(),
            featureDefaults: testDefaults,
            notificationCenter: testCenter
        )
        let vm = SpeakerDuplexAcousticTestViewModel(
            engine: engine,
            routeReader: StubAudioRouteReader(ports: [.builtInSpeaker]),
            featureDefaults: testDefaults,
            notificationCenter: testCenter,
            requestMicPermission: { true }
        )
        XCTAssertEqual(vm.bargeInRMSThreshold, engine.bargeInThreshold)

        await vm.setFeatureEnabled(true)
        await vm.startAndSpeakTestSentence()

        // 模拟无时间戳前置就直接触发插话：应为 nil（「未测得」），绝不伪造 0 ms
        engine.onBargeIn?()
        XCTAssertEqual(vm.bargeInCount, 1)
        XCTAssertNil(vm.lastBargeInLatencyMs)
        XCTAssertTrue(vm.buildAcceptanceSummary().contains("最近响应 未测得"))

        // 验证后台队列推送 MicPCMFrame 可经 AudioEngine 跳回 @MainActor 更新峰值
        let buf = makeSineBuffer(amplitude: 0.25)
        let time = AVAudioTime(sampleTime: 0, atRate: 48_000)
        let sendableFrame = MicPCMFrame(buffer: buf, time: time, rms: 0.18)
        let micCallback = backend.capturedMicCallback
        let exp = expectation(description: "bg frame routed to main actor")
        DispatchQueue.global(qos: .userInitiated).async {
            micCallback?(sendableFrame)
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.05) {
                exp.fulfill()
            }
        }
        await fulfillment(of: [exp], timeout: 1.5)
        XCTAssertGreaterThan(vm.peakRMS, 0.1)
    }

    func testYieldedToHeadphonesAndStartFailureSurfaceNoticeAndError() async {
        let hpEngine = SpeakerDuplexAudioEngine(
            sessionController: StubAudioSessionController(outputs: [.bluetoothA2DP]),
            backend: StubDuplexBackend(),
            synthesizer: StubSpeechSynthesizerWriter(),
            featureDefaults: testDefaults,
            notificationCenter: testCenter
        )
        let hpVm = SpeakerDuplexAcousticTestViewModel(
            engine: hpEngine,
            routeReader: StubAudioRouteReader(ports: [.bluetoothA2DP]),
            featureDefaults: testDefaults,
            notificationCenter: testCenter,
            requestMicPermission: { true }
        )
        await hpVm.setFeatureEnabled(true)
        await hpVm.startAndSpeakTestSentence()
        XCTAssertEqual(hpVm.engineState, .yieldedToHeadphones)
        XCTAssertNotNil(hpVm.statusNotice)

        let failBackend = StubDuplexBackend()
        failBackend.startError = SpeakerDuplexError.voiceProcessingUnavailable("mock vpio error")
        let failEngine = SpeakerDuplexAudioEngine(
            sessionController: StubAudioSessionController(outputs: [.builtInSpeaker]),
            backend: failBackend,
            synthesizer: StubSpeechSynthesizerWriter(),
            featureDefaults: testDefaults,
            notificationCenter: testCenter
        )
        let failVm = SpeakerDuplexAcousticTestViewModel(
            engine: failEngine,
            routeReader: StubAudioRouteReader(ports: [.builtInSpeaker]),
            featureDefaults: testDefaults,
            notificationCenter: testCenter,
            requestMicPermission: { true }
        )
        await failVm.setFeatureEnabled(true)
        await failVm.startAndSpeakTestSentence()
        XCTAssertNotNil(failVm.errorMessage)
        XCTAssertFalse(failVm.isStarting)
    }

    func testAcousticTestViewRendersCleanlyInLightAndDarkPalettes() {
        let recorder = PhoneRecorder(dir: FileManager.default.temporaryDirectory)
        let engine = SpeakerDuplexAudioEngine(
            sessionController: StubAudioSessionController(outputs: [.builtInSpeaker]),
            backend: StubDuplexBackend(),
            synthesizer: StubSpeechSynthesizerWriter(),
            featureDefaults: testDefaults,
            notificationCenter: testCenter
        )
        let vm = SpeakerDuplexAcousticTestViewModel(
            engine: engine,
            routeReader: StubAudioRouteReader(ports: [.builtInSpeaker]),
            featureDefaults: testDefaults,
            notificationCenter: testCenter,
            requestMicPermission: { true }
        )

        for mode in [HakoniwaAppearanceMode.light, .dark] {
            let palette = HakoniwaPalette(mode: mode)
            let view = SpeakerDuplexAcousticTestView(viewModel: vm)
                .environmentObject(recorder)
                .environment(\.hkPalette, palette)

            let host = UIHostingController(rootView: view)
            let fitted = host.sizeThatFits(in: CGSize(width: 390, height: UIView.layoutFittingExpandedSize.height))
            XCTAssertGreaterThan(fitted.height, 400)
            XCTAssertLessThanOrEqual(fitted.width, 390)
        }
    }

    // MARK: - Helpers

    private func makeSineBuffer(amplitude: Float, sampleRate: Double = 48_000, frames: AVAudioFrameCount = 512) -> AVAudioPCMBuffer {
        let format = AVAudioFormat(standardFormatWithSampleRate: sampleRate, channels: 1)!
        let buf = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: frames)!
        buf.frameLength = frames
        let ptr = buf.floatChannelData![0]
        for i in 0..<Int(frames) {
            ptr[i] = amplitude * sin(Float(i) * 2.0 * .pi * 320.0 / Float(sampleRate))
        }
        return buf
    }
}

// MARK: - Test Doubles

private final class StubAudioRouteReader: AudioRouteReading {
    var ports: [AVAudioSession.Port]
    init(ports: [AVAudioSession.Port]) {
        self.ports = ports
    }
    var currentOutputPorts: [AVAudioSession.Port] { ports }
}

private final class StubAudioSessionController: AudioSessionControlling {
    enum Event: Equatable {
        case setCategory(AVAudioSession.Category, AVAudioSession.Mode)
        case overridePort(AVAudioSession.PortOverride)
        case setActive(Bool, notifyOthers: Bool)
    }

    var currentOutputPortTypes: [AVAudioSession.Port]
    var currentSnapshot: AudioSessionSnapshot
    var events: [Event] = []

    init(
        outputs: [AVAudioSession.Port],
        snapshot: AudioSessionSnapshot = AudioSessionSnapshot(category: .ambient, mode: .default, options: [])
    ) {
        self.currentOutputPortTypes = outputs
        self.currentSnapshot = snapshot
    }

    func setCategory(_ category: AVAudioSession.Category, mode: AVAudioSession.Mode, options: AVAudioSession.CategoryOptions) throws {
        currentSnapshot = AudioSessionSnapshot(category: category, mode: mode, options: options)
        events.append(.setCategory(category, mode))
    }

    func overrideOutputAudioPort(_ portOverride: AVAudioSession.PortOverride) throws {
        events.append(.overridePort(portOverride))
    }

    func setActive(_ active: Bool, options: AVAudioSession.SetActiveOptions) throws {
        events.append(.setActive(active, notifyOthers: options.contains(.notifyOthersOnDeactivation)))
    }
}

private final class StubDuplexBackend: DuplexAudioGraphBackend {
    var isRunning = false
    var playbackFormat: AVAudioFormat = AVAudioFormat(standardFormatWithSampleRate: 48_000, channels: 1)!
    var observedEngineObject: AnyObject? { nil }
    var startCount = 0
    var startError: Error?
    var capturedMicCallback: (@Sendable (MicPCMFrame) -> Void)?

    func start(onMicFrame: @escaping @Sendable (MicPCMFrame) -> Void) throws {
        startCount += 1
        if let startError {
            throw startError
        }
        capturedMicCallback = onMicFrame
        isRunning = true
    }

    func schedulePlaybackBuffer(_ buffer: AVAudioPCMBuffer, completion: @escaping @Sendable () -> Void) {
        completion()
    }

    func stopPlayback() {}

    func stop() {
        isRunning = false
    }
}

private final class StubSpeechSynthesizerWriter: SpeechSynthesizerWriting {
    var spokenTexts: [String] = []

    func write(
        utterance: AVSpeechUtterance,
        onBuffer: @escaping @Sendable (AVAudioPCMBuffer) -> Void,
        onFinish: @escaping @Sendable () -> Void
    ) {
        spokenTexts.append(utterance.speechString)
    }

    func stopSpeakingImmediately() {}
}

@MainActor
private final class StubPhoneRecorderCoordinator: PhoneRecorderCoordinating {
    var isRecording: Bool
    var pauseCount = 0
    var resumeCount = 0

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
