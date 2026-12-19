import AVFoundation
import Combine
import Foundation

/// 6 项真机外放双讲声学验收条目（压缩进一次引导自测，不让用户翻日志）。
enum SpeakerDuplexAcousticCheck: String, CaseIterable, Identifiable {
    case speakerRoute
    case noSelfTrigger
    case bargeInInterrupt
    case cleanEcho
    case headphoneYield
    case sessionRestore

    var id: String { rawValue }

    var index: Int {
        switch self {
        case .speakerRoute: 1
        case .noSelfTrigger: 2
        case .bargeInInterrupt: 3
        case .cleanEcho: 4
        case .headphoneYield: 5
        case .sessionRestore: 6
        }
    }

    var title: String {
        switch self {
        case .speakerRoute: "外放走底部扬声器"
        case .noSelfTrigger: "静听 5 秒不自激"
        case .bargeInInterrupt: "说话即刻打断播报"
        case .cleanEcho: "回声抵消干净"
        case .headphoneYield: "插耳机保 A2DP"
        case .sessionRestore: "退出归还不断录"
        }
    }

    var detail: String {
        switch self {
        case .speakerRoute: "声音从底部扬声器外放，未切到顶部听筒"
        case .noSelfTrigger: "前 5 秒不说话时能量条平稳，未被 TTS 误打断"
        case .bargeInInterrupt: "开口说话后播报立刻停止，无明显拖尾爆音"
        case .cleanEcho: "外放与打断衔接自然，无刺耳啸叫或明显削波"
        case .headphoneYield: "插上耳机后状态自动让出，不强切 HFP 通话音质"
        case .sessionRestore: "停止或退出后，原有 24h 随身录音与音量恢复"
        }
    }
}

enum PhoneRecorderCoordinationStatus: Equatable {
    case inactive
    case recording
    case pausedForDuplex
    case resumedAfterDuplex

    var label: String {
        switch self {
        case .inactive: "未开启"
        case .recording: "录音运行中"
        case .pausedForDuplex: "双讲测试期间已暂停"
        case .resumedAfterDuplex: "归还后已恢复"
        }
    }
}

protocol AudioRouteReading: AnyObject {
    var currentOutputPorts: [AVAudioSession.Port] { get }
}

final class SystemAudioRouteReader: AudioRouteReading {
    private let session: AVAudioSession

    init(session: AVAudioSession = .sharedInstance()) {
        self.session = session
    }

    var currentOutputPorts: [AVAudioSession.Port] {
        session.currentRoute.outputs.map(\.portType)
    }
}

/// 外放双讲声学真机自测页状态协调器：只读与引导包装层，不改引擎默认关闭门禁。
@MainActor
final class SpeakerDuplexAcousticTestViewModel: ObservableObject {
    static let defaultTestSentence =
        "正在进行箱庭外放双讲回声抵消测试。请先静听五秒钟，观察麦克风能量条是否保持平静。五秒过后，请用正常说话声音开口打断我。"

    private static var pendingTeardownTask: Task<Void, Never>?

    @Published private(set) var isFeatureEnabled: Bool
    @Published private(set) var isStarting: Bool = false
    @Published private(set) var routeDescription: String = "未检测到输出路由"
    @Published private(set) var engineState: SpeakerDuplexState = .idle
    @Published private(set) var isSpeaking: Bool = false
    @Published private(set) var recorderStatus: PhoneRecorderCoordinationStatus = .inactive
    @Published private(set) var currentRMS: Float = 0
    @Published private(set) var peakRMS: Float = 0
    @Published private(set) var bargeInCount: Int = 0
    @Published private(set) var lastBargeInLatencyMs: Int?
    @Published private(set) var statusNotice: String?
    @Published private(set) var errorMessage: String?
    @Published var checks: [SpeakerDuplexAcousticCheck: Bool]

    let bargeInRMSThreshold: Float
    let engine: SpeakerDuplexAudioEngine

    private let featureDefaults: UserDefaults
    private let routeReader: AudioRouteReading
    private let notificationCenter: NotificationCenter
    private let requestMicPermission: @Sendable () async -> Bool
    private let clockNowNs: () -> UInt64
    private weak var recorderCoordinator: PhoneRecorderCoordinating?

    private var cancellables: Set<AnyCancellable> = []
    private var routeObserverToken: NSObjectProtocol?
    private var pausedRecorderDuringSession = false
    private var bargeInCandidateStartNs: UInt64?
    private var lastRMSPublishedNs: UInt64 = 0
    private var startGeneration: UInt64 = 0

    init(
        engine: SpeakerDuplexAudioEngine? = nil,
        recorderCoordinator: PhoneRecorderCoordinating? = nil,
        routeReader: AudioRouteReading = SystemAudioRouteReader(),
        featureDefaults: UserDefaults = .standard,
        notificationCenter: NotificationCenter = .default,
        bargeInRMSThreshold: Float? = nil,
        requestMicPermission: @escaping @Sendable () async -> Bool = {
            await AVAudioApplication.requestRecordPermission()
        },
        clockNowNs: @escaping () -> UInt64 = { DispatchTime.now().uptimeNanoseconds }
    ) {
        let resolvedEngine = engine ?? SpeakerDuplexAudioEngine(
            recorderCoordinator: recorderCoordinator,
            featureDefaults: featureDefaults,
            notificationCenter: notificationCenter
        )
        self.engine = resolvedEngine
        self.recorderCoordinator = recorderCoordinator
        self.routeReader = routeReader
        self.featureDefaults = featureDefaults
        self.notificationCenter = notificationCenter
        self.bargeInRMSThreshold = bargeInRMSThreshold ?? resolvedEngine.bargeInThreshold
        self.requestMicPermission = requestMicPermission
        self.clockNowNs = clockNowNs
        self.isFeatureEnabled = SpeakerDuplexFeatureFlag.isEnabled(defaults: featureDefaults)
        self.checks = Dictionary(uniqueKeysWithValues: SpeakerDuplexAcousticCheck.allCases.map { ($0, false) })

        bindEngine()
        installRouteObserver()
        refreshRoute()
        refreshRecorderStatus()
    }

    deinit {
        if let routeObserverToken {
            notificationCenter.removeObserver(routeObserverToken)
        }
    }

    func attachRecorderCoordinator(_ coordinator: PhoneRecorderCoordinating?) {
        recorderCoordinator = coordinator
        engine.attachRecorderCoordinator(coordinator)
        refreshRecorderStatus()
    }

    func setFeatureEnabled(_ enabled: Bool) async {
        SpeakerDuplexFeatureFlag.setEnabled(enabled, defaults: featureDefaults)
        isFeatureEnabled = enabled
        if !enabled {
            startGeneration &+= 1
            statusNotice = nil
            await stopAndReleaseSession()
        } else {
            errorMessage = nil
        }
    }

    func startAndSpeakTestSentence() async {
        guard isFeatureEnabled else {
            statusNotice = "请先开启上方的实验开关"
            return
        }
        guard !isStarting else { return }

        startGeneration &+= 1
        let activeGeneration = startGeneration
        isStarting = true
        defer { isStarting = false }

        statusNotice = nil
        errorMessage = nil

        if let teardown = Self.pendingTeardownTask {
            await teardown.value
        }
        guard startGeneration == activeGeneration, isFeatureEnabled else { return }

        let needsStart: Bool
        switch engine.state {
        case .idle, .yieldedToHeadphones, .failed:
            needsStart = true
        case .listening, .speaking, .interrupted:
            needsStart = false
        }

        if needsStart {
            let granted = await requestMicPermission()
            guard startGeneration == activeGeneration, isFeatureEnabled else { return }
            guard granted else {
                errorMessage = "没有麦克风权限（设置 → 箱庭 → 麦克风）"
                return
            }

            // 每次从停机态开始新一轮自测时重置峰值与打断统计
            peakRMS = 0
            currentRMS = 0
            lastRMSPublishedNs = 0
            bargeInCount = 0
            lastBargeInLatencyMs = nil
            bargeInCandidateStartNs = nil
            pausedRecorderDuringSession = false

            do {
                try await engine.start()
            } catch {
                errorMessage = error.localizedDescription
                refreshRoute()
                refreshRecorderStatus()
                return
            }
            guard startGeneration == activeGeneration, isFeatureEnabled else {
                await engine.stop()
                currentRMS = 0
                bargeInCandidateStartNs = nil
                refreshRoute()
                refreshRecorderStatus()
                return
            }
            refreshRoute()
            refreshRecorderStatus()
        }

        if engine.state == .yieldedToHeadphones {
            statusNotice = "检测到外接耳机，已主动让出以保护音栖 A2DP；请断开耳机后再试外放。"
            return
        }

        guard engine.state == .listening || engine.state == .speaking else {
            statusNotice = "当前状态为「\(engineStateLabel)」，暂时无法播报"
            return
        }

        bargeInCandidateStartNs = nil
        engine.speak(Self.defaultTestSentence, language: "zh-CN")
        refreshRoute()
    }

    @discardableResult
    func scheduleStopAndReleaseSession() -> Task<Void, Never> {
        startGeneration &+= 1
        let previous = Self.pendingTeardownTask
        let task = Task { @MainActor in
            if let previous {
                await previous.value
            }
            await self.stopAndReleaseSession()
        }
        Self.pendingTeardownTask = task
        return task
    }

    func stopAndReleaseSession() async {
        startGeneration &+= 1
        await engine.stop()
        currentRMS = 0
        lastRMSPublishedNs = 0
        bargeInCandidateStartNs = nil
        refreshRoute()
        refreshRecorderStatus()
    }

    func toggleCheck(_ item: SpeakerDuplexAcousticCheck) {
        checks[item] = !(checks[item] ?? false)
    }

    func setCheck(_ item: SpeakerDuplexAcousticCheck, checked: Bool) {
        checks[item] = checked
    }

    func refreshRoute() {
        routeDescription = Self.formatOutputPorts(routeReader.currentOutputPorts)
    }

    func refreshRecorderStatus(wasPausedForDuplex: Bool? = nil) {
        let isPausedByEngine = wasPausedForDuplex ?? engine.wasPhoneRecorderActiveBeforeStart
        if isPausedByEngine {
            pausedRecorderDuringSession = true
            recorderStatus = .pausedForDuplex
            return
        }
        if recorderCoordinator?.isRecording == true {
            recorderStatus = pausedRecorderDuringSession ? .resumedAfterDuplex : .recording
        } else {
            recorderStatus = .inactive
        }
    }

    var passedCount: Int {
        SpeakerDuplexAcousticCheck.allCases.filter { checks[$0] == true }.count
    }

    var engineStateLabel: String {
        switch engineState {
        case .idle: "待机（未占用会话）"
        case .listening: "监听中（VPIO 已开启）"
        case .speaking: "外放播报中（可随时插话）"
        case .interrupted: "被系统中断"
        case .yieldedToHeadphones: "已让出给耳机"
        case .failed(let detail): "失败：\(detail)"
        }
    }

    var normalizedRMSLevel: Double {
        // 0.25 满格映射，使 0.045 打断阈值落在 18% 刻度处，正常说话能清晰跃过阈值线
        min(1.0, max(0.0, Double(currentRMS) / 0.25))
    }

    var normalizedThresholdPosition: Double {
        min(1.0, max(0.0, Double(bargeInRMSThreshold) / 0.25))
    }

    func buildAcceptanceSummary() -> String {
        let rmsPeakText = String(format: "%.3f", peakRMS)
        let thresholdText = String(format: "%.3f", bargeInRMSThreshold)
        let latencyText = lastBargeInLatencyMs.map { "\($0) ms" } ?? (bargeInCount > 0 ? "未测得" : "未触发")
        let checkLines = SpeakerDuplexAcousticCheck.allCases.map { item in
            let mark = (checks[item] == true) ? "✓" : " "
            return "[\(mark)] \(item.index). \(item.title)"
        }.joined(separator: "\n")

        return """
        【箱庭 iOS 外放双讲 AEC 真机自测摘要】
        实验开关：\(isFeatureEnabled ? "开启" : "关闭")
        当前路由：\(routeDescription)
        引擎状态：\(engineStateLabel)
        随身录音：\(recorderStatus.label)
        峰值 RMS：\(rmsPeakText)（阈值 \(thresholdText)）
        插话打断：\(bargeInCount) 次 · 最近响应 \(latencyText)
        验收勾选（\(passedCount)/\(SpeakerDuplexAcousticCheck.allCases.count)）：
        \(checkLines)
        """
    }

    static func formatOutputPorts(_ ports: [AVAudioSession.Port]) -> String {
        guard !ports.isEmpty else { return "未检测到输出路由" }
        return ports.map { port in
            switch port {
            case .builtInSpeaker: "扬声器 (Speaker)"
            case .builtInReceiver: "听筒 (Receiver)"
            case .bluetoothA2DP: "AirPods / 蓝牙 A2DP"
            case .bluetoothHFP: "AirPods / 蓝牙 HFP"
            case .bluetoothLE: "蓝牙 LE 音频"
            case .headphones: "有线耳机"
            case .usbAudio: "USB 音频"
            default: port.rawValue
            }
        }.joined(separator: " · ")
    }

    private func bindEngine() {
        engine.$state
            .sink { [weak self] newState in
                guard let self else { return }
                self.engineState = newState
                switch newState {
                case .speaking:
                    self.bargeInCandidateStartNs = nil
                case .listening:
                    // 保留刚越过阈值后的起始时间戳，供紧随其后的 onBargeIn 计算真实响应耗时
                    break
                case .idle, .interrupted, .failed:
                    self.bargeInCandidateStartNs = nil
                case .yieldedToHeadphones:
                    self.bargeInCandidateStartNs = nil
                    self.statusNotice = "检测到外接耳机，已主动让出以保护音栖 A2DP"
                    self.currentRMS = 0
                }
                self.refreshRoute()
                self.refreshRecorderStatus(wasPausedForDuplex: self.engine.wasPhoneRecorderActiveBeforeStart)
            }
            .store(in: &cancellables)

        engine.$isSpeaking
            .sink { [weak self] speaking in
                self?.isSpeaking = speaking
            }
            .store(in: &cancellables)

        engine.$wasPhoneRecorderActiveBeforeStart
            .sink { [weak self] wasActive in
                // @Published 在 willSet 触发，必须直接消费回调参数 wasActive 而非回读旧属性
                self?.refreshRecorderStatus(wasPausedForDuplex: wasActive)
            }
            .store(in: &cancellables)

        engine.$lastError
            .sink { [weak self] err in
                self?.errorMessage = err
            }
            .store(in: &cancellables)

        engine.onMicPCMBuffer = { [weak self] buffer, _ in
            guard let self else { return }
            let rms = SpeakerDuplexBargeInDetector.computeRMS(buffer: buffer)
            let nowNs = self.clockNowNs()
            if self.lastRMSPublishedNs == 0
                || nowNs < self.lastRMSPublishedNs
                || nowNs - self.lastRMSPublishedNs >= 33_000_000
                || rms >= self.bargeInRMSThreshold {
                self.lastRMSPublishedNs = nowNs
                self.currentRMS = rms
            }
            if rms > self.peakRMS {
                self.peakRMS = rms
            }
            if self.engine.state == .speaking {
                if rms >= self.bargeInRMSThreshold {
                    if self.bargeInCandidateStartNs == nil {
                        self.bargeInCandidateStartNs = nowNs
                    }
                } else {
                    self.bargeInCandidateStartNs = nil
                }
            } else {
                self.bargeInCandidateStartNs = nil
            }
        }

        engine.onBargeIn = { [weak self] in
            guard let self else { return }
            self.bargeInCount += 1
            if let startNs = self.bargeInCandidateStartNs {
                let nowNs = self.clockNowNs()
                let deltaMs = nowNs >= startNs ? Int((nowNs - startNs) / 1_000_000) : 0
                self.lastBargeInLatencyMs = deltaMs
            } else {
                self.lastBargeInLatencyMs = nil
            }
            self.bargeInCandidateStartNs = nil
        }
    }

    private func installRouteObserver() {
        routeObserverToken = notificationCenter.addObserver(
            forName: AVAudioSession.routeChangeNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.refreshRoute()
            }
        }
    }
}
