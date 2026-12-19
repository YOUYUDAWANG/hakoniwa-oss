import AVFoundation
import AudioToolbox
import CoreAudio
import Foundation

enum HKAudioOutputRoute: Equatable {
    case builtInSpeaker
    case bluetooth
    case headphones
}

private enum HKAudioRouteHelper {
    private static let headphonesDataSource: UInt32 = 0x6864706e // 'hdpn'

    private static func getUInt32Property(
        _ obj: AudioObjectID,
        selector: AudioObjectPropertySelector,
        scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal
    ) -> UInt32? {
        var addr = AudioObjectPropertyAddress(
            mSelector: selector,
            mScope: scope,
            mElement: kAudioObjectPropertyElementMain
        )
        guard AudioObjectHasProperty(obj, &addr) else { return nil }
        var value: UInt32 = 0
        var size = UInt32(MemoryLayout<UInt32>.size)
        let status = AudioObjectGetPropertyData(obj, &addr, 0, nil, &size, &value)
        return status == noErr ? value : nil
    }

    static func currentOutputRoute() -> HKAudioOutputRoute {
        let systemObj = AudioObjectID(kAudioObjectSystemObject)
        guard let deviceID = getUInt32Property(systemObj, selector: kAudioHardwarePropertyDefaultOutputDevice),
              deviceID != kAudioObjectUnknown else {
            return .builtInSpeaker
        }
        let transport = getUInt32Property(deviceID, selector: kAudioDevicePropertyTransportType) ?? 0
        if transport == kAudioDeviceTransportTypeBluetooth || transport == kAudioDeviceTransportTypeBluetoothLE {
            return .bluetooth
        }
        if transport == kAudioDeviceTransportTypeBuiltIn {
            let source = getUInt32Property(
                deviceID,
                selector: kAudioDevicePropertyDataSource,
                scope: kAudioDevicePropertyScopeOutput
            ) ?? 0
            return source == headphonesDataSource ? .headphones : .builtInSpeaker
        }
        return .headphones
    }

    static func findBuiltInMicDeviceID() -> AudioDeviceID? {
        let systemObj = AudioObjectID(kAudioObjectSystemObject)
        var addr = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyDevices,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        var size: UInt32 = 0
        guard AudioObjectGetPropertyDataSize(systemObj, &addr, 0, nil, &size) == noErr, size > 0 else {
            return nil
        }
        let count = Int(size) / MemoryLayout<AudioDeviceID>.size
        var devices = [AudioDeviceID](repeating: 0, count: count)
        guard AudioObjectGetPropertyData(systemObj, &addr, 0, nil, &size, &devices) == noErr else {
            return nil
        }
        for dev in devices {
            guard getUInt32Property(dev, selector: kAudioDevicePropertyTransportType) == kAudioDeviceTransportTypeBuiltIn else {
                continue
            }
            var cfgAddr = AudioObjectPropertyAddress(
                mSelector: kAudioDevicePropertyStreamConfiguration,
                mScope: kAudioDevicePropertyScopeInput,
                mElement: kAudioObjectPropertyElementMain
            )
            var cfgSize: UInt32 = 0
            guard AudioObjectGetPropertyDataSize(dev, &cfgAddr, 0, nil, &cfgSize) == noErr, cfgSize > 0 else {
                continue
            }
            let raw = UnsafeMutableRawPointer.allocate(byteCount: Int(cfgSize), alignment: MemoryLayout<AudioBufferList>.alignment)
            defer { raw.deallocate() }
            if AudioObjectGetPropertyData(dev, &cfgAddr, 0, nil, &cfgSize, raw) == noErr {
                let abl = UnsafeMutableAudioBufferListPointer(raw.assumingMemoryBound(to: AudioBufferList.self))
                let inputChannels = abl.reduce(0) { $0 + Int($1.mNumberChannels) }
                if inputChannels > 0 {
                    return dev
                }
            }
        }
        return nil
    }
}

struct HKCallVoiceOption: Identifiable, Equatable {
    let id: String
    let name: String
    let language: String
    let ready: Bool

    var shortName: String {
        name.components(separatedBy: "·").first?.trimmingCharacters(in: .whitespacesAndNewlines) ?? name
    }
}

enum HKVoiceCallPhase: Equatable {
    case idle
    case connecting
    case listening
    case transcribing
    case thinking
    case speaking
    case error(String)

    var isActive: Bool {
        switch self {
        case .idle, .error: return false
        default: return true
        }
    }

    var label: String {
        switch self {
        case .idle: return "未通话"
        case .connecting: return "连接中…"
        case .listening: return "在听你说…"
        case .transcribing: return "听清中…"
        case .thinking: return "小夏在想…"
        case .speaking: return "小夏说话中"
        case .error(let msg): return msg
        }
    }
}

/// 箱庭 Mac 2.0 实时电话引擎（Qwen3-ASR-1.7B + 小夏主脑 + AnifLive-TTS MLX 48kHz 流式）：
/// 1. 严格 callEpoch + startupTask 代次管理：挂断或模块停用后绝对不会重新拉起麦克风；
/// 2. 复用统一 HKChatSSEDecoder（完整读取 start.thread.id / done.message.parts / error.message.error），支持 EOF 续接；
/// 3. 播放与采集双引擎彻底分离、禁用破坏音质的 macOS VPIO：外放高保真 + 尾音防自触发，蓝牙耳机自动借用本机麦保持 48kHz A2DP，耳机全双工插话；
/// 4. 后台块级流式接收 48kHz PCM + 100ms 预缓冲（绝不逐字节切回 @MainActor），单句 ≤240 字二次切分、声线预热轮询、单次完成信号盒。
@MainActor
final class VoiceCallEngine: ObservableObject {
    static let shared = VoiceCallEngine()

    @Published private(set) var phase: HKVoiceCallPhase = .idle
    @Published private(set) var voices: [HKCallVoiceOption] = []
    @Published var selectedVoiceID: String {
        didSet { UserDefaults.standard.set(selectedVoiceID, forKey: Self.voicePrefKey) }
    }
    @Published private(set) var preparingVoiceID: String? = nil
    @Published private(set) var isMuted: Bool = false
    @Published private(set) var micLevel: Float = 0
    @Published private(set) var isUserSpeaking: Bool = false
    @Published private(set) var pendingStitchedText: String = ""
    @Published private(set) var userCaption: String = ""
    @Published private(set) var assistantCaption: String = ""
    @Published private(set) var durationText: String = "00:00"
    @Published private(set) var statusHint: String = ""

    private static let voicePrefKey = "hk.voiceCall.selectedVoiceID"
    private static let defaultVoiceID = "tsukiko-call-ja"
    private static let maxSentenceChars = 240

    private var playbackEngine = AVAudioEngine()
    private var playerNode = AVAudioPlayerNode()
    private var captureEngine = AVAudioEngine()
    private var activePlaybackSampleRate: Double = 48000
    private var playbackFormat = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 48000, channels: 2, interleaved: false)!
    private var outputRoute: HKAudioOutputRoute = .builtInSpeaker
    private var usedBuiltInMicForBluetooth: Bool = false
    private var configChangeObservers: [NSObjectProtocol] = []
    private var routeRebuildTask: Task<Void, Never>?

    private let vadState = HKVoiceVADState()
    private var callEpoch: Int = 0
    private var turnEpoch: Int = 0
    private var activeCallID: String?
    private var hasSpokenInCall: Bool = false
    private var queuedASRSegments: [(pcm16: Data, manualCommit: Bool)] = []
    private var stitchCommitTask: Task<Void, Never>?
    private var startupTask: Task<Void, Never>?
    private var activeASRTask: Task<Void, Never>?
    private var activeTurnTask: Task<Void, Never>?
    private var activeTTSTask: Task<Void, Never>?
    private var activeDrainSignal: HKOneShotDrainSignal?
    private var callStartedAt: Date?
    private var durationTimer: Timer?

    private init() {
        let saved = UserDefaults.standard.string(forKey: Self.voicePrefKey) ?? ""
        self.selectedVoiceID = saved.isEmpty ? Self.defaultVoiceID : saved
    }

    var selectedVoiceName: String {
        voices.first(where: { $0.id == selectedVoiceID })?.shortName ?? "小夏"
    }

    // MARK: - 声线列表与按需预热（轮询至 ready）

    func loadVoicesIfNeeded(force: Bool = false) async {
        if !force && !voices.isEmpty { return }
        guard let req = HakoniwaAPIClient.shared.makeRequest(path: "api/voice-call/voices", method: "GET", timeout: 8) else { return }
        do {
            let (data, http) = try await HakoniwaAPIClient.shared.data(for: req)
            guard http.statusCode == 200,
                  let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let rows = obj["voices"] as? [[String: Any]] else { return }
            let list = rows.compactMap { row -> HKCallVoiceOption? in
                guard let id = row["id"] as? String, !id.isEmpty else { return nil }
                return HKCallVoiceOption(
                    id: id,
                    name: (row["name"] as? String) ?? id,
                    language: (row["language"] as? String) ?? "ja",
                    ready: (row["ready"] as? Bool) ?? false
                )
            }
            voices = list
            if !list.contains(where: { $0.id == selectedVoiceID }), let first = list.first {
                selectedVoiceID = first.id
            }
        } catch {
            // 通话连接时统一提示
        }
    }

    func selectVoice(_ voiceID: String) {
        selectedVoiceID = voiceID
        guard let target = voices.first(where: { $0.id == voiceID }), !target.ready else { return }
        Task { _ = await prepareVoiceUntilReady(voiceID) }
    }

    @discardableResult
    func prepareVoiceUntilReady(_ voiceID: String) async -> Bool {
        preparingVoiceID = voiceID
        statusHint = "正在预热角色声线…"
        defer { if preparingVoiceID == voiceID { preparingVoiceID = nil } }

        guard let req = HakoniwaAPIClient.shared.makeRequest(
            path: "api/voice-call/voices/\(voiceID)/prepare",
            method: "POST",
            jsonBody: [:],
            timeout: 45
        ) else { return false }

        do {
            let (data, http) = try await HakoniwaAPIClient.shared.data(for: req)
            guard http.statusCode == 200 else {
                statusHint = "声线预热失败（HTTP \(http.statusCode)）"
                return false
            }
            let obj = (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
            if (obj["ready"] as? Bool) == true {
                await loadVoicesIfNeeded(force: true)
                statusHint = "声线已就绪"
                return true
            }
            // 轮询直到 ready（最多 15 秒）
            let deadline = Date().addingTimeInterval(15)
            while Date() < deadline && !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 600_000_000)
                await loadVoicesIfNeeded(force: true)
                if voices.first(where: { $0.id == voiceID })?.ready == true {
                    statusHint = "声线已就绪"
                    return true
                }
            }
            statusHint = "声线预热超时，已回退默认声线"
            return false
        } catch {
            statusHint = "声线预热失败，请检查本机 AnifLive-TTS"
            return false
        }
    }

    // MARK: - 通话启停（严格 callEpoch 防挂断后麦克风复活）

    func startCall() {
        guard !phase.isActive else { return }
        callEpoch += 1
        let myCallEpoch = callEpoch
        isMuted = false
        isUserSpeaking = false
        pendingStitchedText = ""
        queuedASRSegments.removeAll()
        stitchCommitTask?.cancel(); stitchCommitTask = nil
        activeCallID = nil
        hasSpokenInCall = false
        vadState.setMuted(false)
        vadState.resetCapture()
        phase = .connecting
        statusHint = "正在检查本地语音引擎…"
        userCaption = ""
        assistantCaption = ""

        startupTask?.cancel()
        startupTask = Task { [weak self] in
            guard let self else { return }
            let granted = await self.requestMicrophonePermission()
            guard !Task.isCancelled, self.callEpoch == myCallEpoch else { return }
            guard granted else {
                self.phase = .error("未授予麦克风权限")
                self.statusHint = "请在系统设置 → 隐私与安全性 → 麦克风 中允许箱庭"
                return
            }

            await self.loadVoicesIfNeeded(force: true)
            guard !Task.isCancelled, self.callEpoch == myCallEpoch else { return }

            if let v = self.voices.first(where: { $0.id == self.selectedVoiceID }), !v.ready {
                let ok = await self.prepareVoiceUntilReady(v.id)
                guard !Task.isCancelled, self.callEpoch == myCallEpoch else { return }
                if !ok, let fallback = self.voices.first(where: { $0.ready }) {
                    self.selectedVoiceID = fallback.id
                }
            }

            if let stReq = HakoniwaAPIClient.shared.makeRequest(path: "api/voice-call/status", method: "GET", timeout: 5),
               let (stData, stHttp) = try? await HakoniwaAPIClient.shared.data(for: stReq),
               stHttp.statusCode == 200,
               let stObj = try? JSONSerialization.jsonObject(with: stData) as? [String: Any] {
                guard !Task.isCancelled, self.callEpoch == myCallEpoch else { return }
                let asrReady = (stObj["asr_ready"] as? Bool) ?? false
                let ttsReady = (stObj["tts_ready"] as? Bool) ?? false
                if !asrReady || !ttsReady {
                    let missing = [!asrReady ? "语音识别(7995)" : nil, !ttsReady ? "角色合成(29962)" : nil]
                        .compactMap { $0 }.joined(separator: "、")
                    self.phase = .error("本地引擎未就绪")
                    self.statusHint = "Mac Studio 缺少：\(missing)"
                    return
                }
            }

            guard !Task.isCancelled, self.callEpoch == myCallEpoch else { return }
            let localCallID = UUID().uuidString.replacingOccurrences(of: "-", with: "").prefix(24).lowercased()
            var resolvedCallID = String(localCallID)
            if let sessReq = HakoniwaAPIClient.shared.makeRequest(
                path: "api/voice-call/session/start",
                method: "POST",
                jsonBody: ["call_id": resolvedCallID, "voice_id": self.selectedVoiceID],
                timeout: 6
            ),
               let (sessData, sessHttp) = try? await HakoniwaAPIClient.shared.data(for: sessReq),
               sessHttp.statusCode == 200,
               let sessObj = try? JSONSerialization.jsonObject(with: sessData) as? [String: Any],
               let serverCID = sessObj["call_id"] as? String, !serverCID.isEmpty {
                resolvedCallID = serverCID
            }
            guard !Task.isCancelled, self.callEpoch == myCallEpoch else { return }
            self.activeCallID = resolvedCallID

            do {
                try self.startAudioEngine()
                self.callStartedAt = Date()
                self.durationText = "00:00"
                self.startDurationTimer()
                self.setPhase(.listening)
                self.statusHint = self.routeReadyHint()
            } catch {
                self.stopAudioEngine()
                self.phase = .error("音频引擎启动失败")
                self.statusHint = error.localizedDescription
            }
        }
    }

    func endCall() {
        let finishedCallID = activeCallID
        let shouldSummarize = hasSpokenInCall
        activeCallID = nil
        hasSpokenInCall = false
        callEpoch += 1
        turnEpoch += 1
        startupTask?.cancel(); startupTask = nil
        stitchCommitTask?.cancel(); stitchCommitTask = nil
        activeASRTask?.cancel(); activeASRTask = nil
        activeTurnTask?.cancel(); activeTurnTask = nil
        activeTTSTask?.cancel(); activeTTSTask = nil
        activeDrainSignal?.signal(); activeDrainSignal = nil
        queuedASRSegments.removeAll()
        pendingStitchedText = ""
        isUserSpeaking = false
        stopAudioEngine()
        durationTimer?.invalidate()
        durationTimer = nil
        callStartedAt = nil
        durationText = "00:00"
        micLevel = 0
        isMuted = false
        vadState.setMuted(false)
        vadState.resetCapture()
        setPhase(.idle)
        statusHint = ""

        // 独立通话会话挂断收尾：仅在有实质交流时由后端静默记一条小结，纯测试/寒暄直接丢弃，不阻塞挂断
        if shouldSummarize, let cid = finishedCallID, !cid.isEmpty {
            let endReq = HakoniwaAPIClient.shared.makeRequest(
                path: "api/voice-call/session/end",
                method: "POST",
                jsonBody: ["call_id": cid],
                timeout: 30
            )
            if let endReq {
                Task.detached(priority: .utility) {
                    _ = try? await HakoniwaAPIClient.shared.data(for: endReq)
                }
            }
        }
    }

    func toggleMute() {
        isMuted.toggle()
        vadState.setMuted(isMuted)
        if isMuted {
            micLevel = 0
            isUserSpeaking = false
        }
    }

    /// 手动「说完了」立即发送：跳过剩余尾静音等待或拼句倒计时，立刻把当前说的话发给小夏
    func commitCurrentSpeechNow() {
        guard phase == .listening || phase == .transcribing else { return }
        stitchCommitTask?.cancel()
        stitchCommitTask = nil
        if let pcm = vadState.flushCapturedSpeechNow() {
            isUserSpeaking = false
            scheduleCapturedUtterance(pcm16: pcm, manualCommit: true)
            return
        }
        let pending = pendingStitchedText.trimmingCharacters(in: .whitespacesAndNewlines)
        if !pending.isEmpty && phase == .listening {
            pendingStitchedText = ""
            userCaption = pending
            beginXiaoxiaVoiceTurn(userText: pending)
        }
    }

    /// 主动打断小夏说话/思考：立即停播 + 取消 TTS + 断开独立语音流（服务端收到断连即刻停止生成）
    func interruptAssistant() {
        guard phase == .speaking || phase == .thinking else { return }
        turnEpoch += 1
        stitchCommitTask?.cancel(); stitchCommitTask = nil
        activeTurnTask?.cancel(); activeTurnTask = nil
        activeTTSTask?.cancel(); activeTTSTask = nil
        activeDrainSignal?.signal(); activeDrainSignal = nil
        playerNode.stop()
        setPhase(.listening)
        statusHint = "已打断，你说…"
    }

    /// 通话中文字插话：仅在已接通（非 connecting）时允许，自动递增 epoch 取消在途 ASR/旧轮次
    func sendTypedTurnInCall(_ rawText: String) {
        let text = rawText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        guard phase.isActive && phase != .connecting else {
            statusHint = "请先等通话接通后再发送"
            return
        }
        stitchCommitTask?.cancel(); stitchCommitTask = nil
        queuedASRSegments.removeAll()
        pendingStitchedText = ""
        if phase == .speaking || phase == .thinking {
            interruptAssistant()
        } else {
            turnEpoch += 1
            activeASRTask?.cancel(); activeASRTask = nil
        }
        userCaption = text
        beginXiaoxiaVoiceTurn(userText: text)
    }

    // MARK: - 双引擎高保真音频管线（无 VPIO 失真：48kHz 立体声直通播放 + 蓝牙 A2DP 保护 + 外放回声防护）

    private func routeReadyHint() -> String {
        switch outputRoute {
        case .bluetooth:
            return usedBuiltInMicForBluetooth
                ? "蓝牙高音质模式（本机收音防降级），随时开口"
                : "蓝牙通话已就绪，随时开口或直接插话"
        case .headphones:
            return "耳机全双工模式，随时开口或直接插话"
        case .builtInSpeaker:
            return "外放高音质模式，随时开口（说话时可点「打断」）"
        }
    }

    private func requestMicrophonePermission() async -> Bool {
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized:
            return true
        case .notDetermined:
            return await withCheckedContinuation { cont in
                AVCaptureDevice.requestAccess(for: .audio) { granted in
                    cont.resume(returning: granted)
                }
            }
        default:
            return false
        }
    }

    private func startAudioEngine(sampleRate: Double = 48000) throws {
        stopAudioEngine()

        let route = HKAudioRouteHelper.currentOutputRoute()
        outputRoute = route
        usedBuiltInMicForBluetooth = false
        activePlaybackSampleRate = sampleRate
        playbackFormat = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: sampleRate, channels: 2, interleaved: false)!

        // 1. 纯净播放引擎：不触碰 inputNode、不开启 VPIO，直通硬件高保真输出（杜绝 macOS VPIO 金属电音与系统 ducking）
        let pbEngine = AVAudioEngine()
        let pNode = AVAudioPlayerNode()
        pbEngine.attach(pNode)
        pbEngine.connect(pNode, to: pbEngine.mainMixerNode, format: playbackFormat)
        pbEngine.connect(pbEngine.mainMixerNode, to: pbEngine.outputNode, format: nil)
        pbEngine.mainMixerNode.outputVolume = 1.0
        pbEngine.prepare()

        // 2. 独立采集引擎：不开启 VPIO；若默认输出为蓝牙耳机，优先绑定 Mac 内置麦以保持蓝牙 48kHz A2DP 高音质（避免系统强切 HFP 电音）
        let capEngine = AVAudioEngine()
        let input = capEngine.inputNode
        if route == .bluetooth,
           let builtInMicID = HKAudioRouteHelper.findBuiltInMicDeviceID(),
           let au = input.audioUnit {
            var devID = builtInMicID
            let st = AudioUnitSetProperty(
                au,
                kAudioOutputUnitProperty_CurrentDevice,
                kAudioUnitScope_Global,
                0,
                &devID,
                UInt32(MemoryLayout<AudioDeviceID>.size)
            )
            if st == noErr {
                usedBuiltInMicForBluetooth = true
            }
        }

        vadState.resetCapture()
        let vadBox = vadState
        // format: nil 由 AVAudioEngine 按当前硬件真实格式回调，适配内置 3 阵列/USB/蓝牙麦
        input.installTap(onBus: 0, bufferSize: 4096, format: nil) { [weak self] buffer, _ in
            Self.processMicBuffer(buffer, vadBox: vadBox, owner: self)
        }
        capEngine.prepare()

        playbackEngine = pbEngine
        playerNode = pNode
        captureEngine = capEngine

        do {
            try playbackEngine.start()
            try captureEngine.start()
            installAudioRouteObservers()
        } catch {
            stopAudioEngine()
            throw error
        }
    }

    private func reconfigurePlaybackSampleRateIfNeeded(_ sampleRate: Double) {
        let clamped = max(8000, min(96000, sampleRate))
        guard abs(clamped - activePlaybackSampleRate) > 1.0 else { return }
        activePlaybackSampleRate = clamped
        playbackFormat = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: clamped, channels: 2, interleaved: false)!
        playerNode.stop()
        playbackEngine.disconnectNodeOutput(playerNode)
        playbackEngine.connect(playerNode, to: playbackEngine.mainMixerNode, format: playbackFormat)
        if !playbackEngine.isRunning {
            try? playbackEngine.start()
        }
    }

    private func installAudioRouteObservers() {
        removeAudioRouteObservers()
        let nc = NotificationCenter.default
        let handleChange: @Sendable (Notification) -> Void = { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.scheduleAudioRouteRebuild()
            }
        }
        configChangeObservers.append(
            nc.addObserver(forName: .AVAudioEngineConfigurationChange, object: playbackEngine, queue: nil, using: handleChange)
        )
        configChangeObservers.append(
            nc.addObserver(forName: .AVAudioEngineConfigurationChange, object: captureEngine, queue: nil, using: handleChange)
        )
    }

    private func removeAudioRouteObservers() {
        let nc = NotificationCenter.default
        for token in configChangeObservers {
            nc.removeObserver(token)
        }
        configChangeObservers.removeAll()
    }

    private func scheduleAudioRouteRebuild() {
        guard phase.isActive, phase != .connecting else { return }
        let myCallEpoch = callEpoch
        routeRebuildTask?.cancel()
        routeRebuildTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 250_000_000)
            guard let self, !Task.isCancelled, self.callEpoch == myCallEpoch, self.phase.isActive else { return }
            let previousPhase = self.phase
            if previousPhase == .speaking {
                self.turnEpoch += 1
                self.activeTTSTask?.cancel()
                self.activeTTSTask = nil
                self.activeDrainSignal?.signal()
                self.activeDrainSignal = nil
            }
            do {
                try self.startAudioEngine(sampleRate: self.activePlaybackSampleRate)
                self.setPhase(previousPhase == .speaking ? .listening : previousPhase)
                self.statusHint = self.routeReadyHint()
            } catch {
                NSLog("箱庭 VoiceCall: 音频设备切换重建失败: %@", error.localizedDescription)
            }
        }
    }

    private func stopAudioEngine() {
        routeRebuildTask?.cancel()
        routeRebuildTask = nil
        removeAudioRouteObservers()
        captureEngine.inputNode.removeTap(onBus: 0)
        if captureEngine.isRunning {
            captureEngine.stop()
        }
        captureEngine.reset()
        playerNode.stop()
        if playbackEngine.isRunning {
            playbackEngine.stop()
        }
        playbackEngine.reset()
        vadState.setFlags(interruptible: false, acceptingMic: false)
    }

    private func setPhase(_ next: HKVoiceCallPhase) {
        phase = next
        // 外放高音质模式关闭 VPIO，speaking 期间暂停麦克风触发以防扬声器回声自打断（thinking 阶段与戴耳机模式均开放实时语音插话）
        let allowSpeakingBargeIn = (outputRoute != .builtInSpeaker)
        let interruptible: Bool
        let accepting: Bool
        switch next {
        case .listening, .transcribing:
            // transcribing 期间继续收音，用户如果接着说下半句会自动拼成同一句话，不吞后半句
            interruptible = false
            accepting = true
        case .thinking:
            interruptible = true
            accepting = true
        case .speaking:
            interruptible = allowSpeakingBargeIn
            accepting = allowSpeakingBargeIn
        default:
            interruptible = false
            accepting = false
        }
        vadState.setFlags(interruptible: interruptible, acceptingMic: accepting)
        if !accepting {
            micLevel = 0
            isUserSpeaking = false
        }
    }

    private func startDurationTimer() {
        durationTimer?.invalidate()
        durationTimer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: true) { [weak self] _ in
            Task { @MainActor [weak self] in
                guard let self, let start = self.callStartedAt else { return }
                let sec = max(0, Int(Date().timeIntervalSince(start)))
                self.durationText = String(format: "%02d:%02d", sec / 60, sec % 60)
            }
        }
    }

    private nonisolated static func extractMono16kPCM(_ buffer: AVAudioPCMBuffer) -> (data: Data, rms: Float)? {
        let srcFrames = Int(buffer.frameLength)
        let srcRate = buffer.format.sampleRate
        guard srcFrames > 0, srcRate >= 8000 else { return nil }

        let channels = max(1, Int(buffer.format.channelCount))
        var mono = [Float](repeating: 0, count: srcFrames)

        if let floatChannels = buffer.floatChannelData {
            if buffer.format.isInterleaved && channels > 1 {
                let ptr = floatChannels[0]
                let scale = 1.0 / Float(channels)
                for i in 0..<srcFrames {
                    var acc: Float = 0
                    let base = i * channels
                    for c in 0..<channels { acc += ptr[base + c] }
                    mono[i] = acc * scale
                }
            } else {
                let ptr = floatChannels[0]
                for i in 0..<srcFrames { mono[i] = ptr[i] }
            }
        } else if let int16Channels = buffer.int16ChannelData {
            let ptr = int16Channels[0]
            let stride = (buffer.format.isInterleaved && channels > 1) ? channels : 1
            for i in 0..<srcFrames {
                mono[i] = Float(ptr[i * stride]) / 32768.0
            }
        } else {
            return nil
        }

        // 盒式抗混叠降采样到 16kHz Int16 单声道 PCM（零有状态缓冲依赖，适配任意系统/蓝牙/阵列麦）
        let dstFrames = max(1, Int(round(Double(srcFrames) * 16000.0 / srcRate)))
        var pcm = [Int16](repeating: 0, count: dstFrames)
        var sumSq: Double = 0
        var startIdx = 0
        for i in 0..<dstFrames {
            var endIdx = Int(round(Double(i + 1) * Double(srcFrames) / Double(dstFrames)))
            if endIdx <= startIdx { endIdx = min(srcFrames, startIdx + 1) }
            endIdx = min(srcFrames, endIdx)
            var acc: Float = 0
            let span = max(1, endIdx - startIdx)
            for j in startIdx..<endIdx {
                acc += mono[j]
            }
            let sample = acc / Float(span)
            let clamped = max(-1.0 as Float, min(1.0 as Float, sample))
            sumSq += Double(clamped) * Double(clamped)
            pcm[i] = Int16(clamped * 32767.0)
            startIdx = endIdx
        }
        let rms = Float(sqrt(sumSq / Double(dstFrames)))
        let data = pcm.withUnsafeBytes { Data($0) }
        return (data, rms)
    }

    private nonisolated static func processMicBuffer(
        _ buffer: AVAudioPCMBuffer,
        vadBox: HKVoiceVADState,
        owner: VoiceCallEngine?
    ) {
        let (muted, interruptible, accepting) = vadBox.readFlags()
        guard !muted, accepting else { return }
        guard let (chunkData, rms) = extractMono16kPCM(buffer) else { return }

        DispatchQueue.main.async { [weak owner] in
            guard let owner, owner.phase.isActive else { return }
            owner.micLevel = min(1.0, rms * 18.0)
        }

        if interruptible {
            if vadBox.ingestWhileInterruptible(chunk: chunkData, rms: rms) {
                Task { @MainActor [weak owner] in
                    owner?.interruptAssistant()
                }
            }
            return
        }

        let (pcm, capturing) = vadBox.ingestWhileListening(chunk: chunkData, rms: rms)
        DispatchQueue.main.async { [weak owner] in
            guard let owner, owner.phase.isActive else { return }
            if owner.isUserSpeaking != capturing {
                owner.isUserSpeaking = capturing
                if capturing {
                    // 用户继续开口时立刻取消犹豫续句倒计时，避免中途抢发
                    owner.cancelPendingStitchTimer()
                }
            }
        }
        if let pcm {
            Task { @MainActor [weak owner] in
                owner?.scheduleCapturedUtterance(pcm16: pcm, manualCommit: false)
            }
        }
    }

    // MARK: - 识别（支持续句拼接）→ 独立轻量语音通道流式回复 → 按句流式合成 48kHz PCM

    private func cancelPendingStitchTimer() {
        stitchCommitTask?.cancel()
        stitchCommitTask = nil
    }

    private func scheduleCapturedUtterance(pcm16: Data, manualCommit: Bool) {
        guard phase == .listening || phase == .transcribing else { return }
        cancelPendingStitchTimer()
        if phase == .transcribing && activeASRTask != nil {
            // 识别上一小段期间用户又说完一段补充话：排队顺序识别并拼成同一句，绝不丢弃
            queuedASRSegments.append((pcm16: pcm16, manualCommit: manualCommit))
            return
        }
        turnEpoch += 1
        let myEpoch = turnEpoch
        let myCallEpoch = callEpoch
        setPhase(.transcribing)
        statusHint = pendingStitchedText.isEmpty ? "正在识别语音…" : "正在拼接下半句…"

        activeASRTask?.cancel()
        activeASRTask = Task { [weak self] in
            guard let self else { return }
            await self.handleCapturedUtterance(pcm16: pcm16, manualCommit: manualCommit, epoch: myEpoch, callEpoch: myCallEpoch)
        }
    }

    private func handleCapturedUtterance(pcm16: Data, manualCommit: Bool, epoch: Int, callEpoch: Int) async {
        defer {
            if self.turnEpoch == epoch && self.callEpoch == callEpoch {
                self.activeASRTask = nil
            }
        }
        guard let req = HakoniwaAPIClient.shared.makeRequest(
            path: "api/voice-call/asr?rate=16000",
            method: "POST",
            rawBody: pcm16,
            contentType: "audio/pcm",
            timeout: 30
        ) else {
            if self.callEpoch == callEpoch && self.turnEpoch == epoch { setPhase(.listening) }
            return
        }

        do {
            let (data, http) = try await HakoniwaAPIClient.shared.data(for: req)
            guard !Task.isCancelled, self.callEpoch == callEpoch, self.turnEpoch == epoch, phase.isActive else { return }
            guard http.statusCode == 200,
                  let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
                statusHint = "语音识别失败（HTTP \(http.statusCode)）"
                setPhase(.listening)
                return
            }
            let spoken = ((obj["text"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            if !spoken.isEmpty {
                pendingStitchedText = Self.joinStitchedUtterance(pendingStitchedText, spoken)
                userCaption = pendingStitchedText
            } else if pendingStitchedText.isEmpty && queuedASRSegments.isEmpty {
                statusHint = "没听清，请靠近麦克风再说一次"
                setPhase(.listening)
                return
            }

            // 1. 还有排队等待拼接的后续音频段：先连续识别拼完整
            if !queuedASRSegments.isEmpty {
                let next = queuedASRSegments.removeFirst()
                let mergedManual = manualCommit || next.manualCommit
                await handleCapturedUtterance(pcm16: next.pcm16, manualCommit: mergedManual, epoch: epoch, callEpoch: callEpoch)
                return
            }

            let combined = pendingStitchedText.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !combined.isEmpty else {
                setPhase(.listening)
                return
            }

            // 2. 非手动提交且用户正在继续说话：暂缓发给大模型，等下半句说完一起拼发
            if !manualCommit && vadState.isCapturing {
                setPhase(.listening)
                statusHint = "继续说，我在听…（说完可点「说完了」）"
                return
            }

            // 3. 非手动提交且句子明显像停顿/犹豫未完结：多宽容等 1.8 秒看是否有下半句
            if !manualCommit && Self.looksIncompleteUtterance(combined) {
                setPhase(.listening)
                statusHint = "若还有下文请继续说，或点「说完了」"
                scheduleStitchAutoCommit(callEpoch: callEpoch)
                return
            }

            pendingStitchedText = ""
            beginXiaoxiaVoiceTurn(userText: combined)
        } catch is CancellationError {
            return
        } catch {
            guard self.callEpoch == callEpoch, self.turnEpoch == epoch, phase.isActive else { return }
            statusHint = "语音识别超时，请再说一次"
            setPhase(.listening)
        }
    }

    private func scheduleStitchAutoCommit(callEpoch: Int) {
        cancelPendingStitchTimer()
        stitchCommitTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 1_800_000_000)
            guard let self, !Task.isCancelled, self.callEpoch == callEpoch, self.phase == .listening else { return }
            guard !self.vadState.isCapturing else { return }
            let combined = self.pendingStitchedText.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !combined.isEmpty else { return }
            self.pendingStitchedText = ""
            self.userCaption = combined
            self.beginXiaoxiaVoiceTurn(userText: combined)
        }
    }

    private func beginXiaoxiaVoiceTurn(userText: String) {
        cancelPendingStitchTimer()
        queuedASRSegments.removeAll()
        pendingStitchedText = ""
        hasSpokenInCall = true
        turnEpoch += 1
        let myEpoch = turnEpoch
        let myCallEpoch = callEpoch
        let lockedVoiceID = selectedVoiceID
        let callID = activeCallID ?? UUID().uuidString.replacingOccurrences(of: "-", with: "").prefix(24).lowercased()
        if activeCallID == nil { activeCallID = callID }
        setPhase(.thinking)
        assistantCaption = ""

        var sentenceContinuation: AsyncStream<String>.Continuation!
        let sentenceStream = AsyncStream<String> { cont in
            sentenceContinuation = cont
        }

        activeTTSTask?.cancel()
        activeTTSTask = Task { [weak self] in
            guard let self else { return }
            await self.runTTSPlaybackQueue(sentences: sentenceStream, voiceID: lockedVoiceID, epoch: myEpoch, callEpoch: myCallEpoch)
        }

        activeTurnTask?.cancel()
        activeTurnTask = Task { [weak self] in
            guard let self else { return }
            await self.runXiaoxiaStream(
                callID: callID,
                voiceID: lockedVoiceID,
                userText: userText,
                epoch: myEpoch,
                callEpoch: myCallEpoch,
                sentenceSink: sentenceContinuation
            )
        }
    }

    private func runXiaoxiaStream(
        callID: String,
        voiceID: String,
        userText: String,
        epoch: Int,
        callEpoch: Int,
        sentenceSink: AsyncStream<String>.Continuation
    ) async {
        defer { sentenceSink.finish() }

        guard let req = HakoniwaAPIClient.shared.makeRequest(
            path: "api/voice-call/turn",
            method: "POST",
            jsonBody: [
                "call_id": callID,
                "voice_id": voiceID,
                "text": userText,
            ],
            accept: "text/event-stream",
            timeout: 45
        ) else {
            return
        }

        var committedText = ""
        var latestFullText = ""
        var settled = false
        var eventName = ""
        var dataLines: [String] = []
        var lineBytes: [UInt8] = []
        lineBytes.reserveCapacity(512)

        func emitSentence(_ raw: String) {
            for part in Self.splitForTTS(Self.cleanForSpeech(raw), maxChars: Self.maxSentenceChars) {
                sentenceSink.yield(part)
            }
        }

        func flushSentences(final: Bool) {
            let pending: String
            if latestFullText.hasPrefix(committedText) {
                pending = String(latestFullText.dropFirst(committedText.count))
            } else if latestFullText.count > committedText.count {
                pending = String(latestFullText.dropFirst(committedText.count))
            } else {
                return
            }

            if final {
                if !pending.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    emitSentence(pending)
                }
                committedText = latestFullText
                return
            }

            var buf = ""
            var consumed = ""
            for ch in pending {
                buf.append(ch)
                let isBoundary = ch == "。" || ch == "！" || ch == "？" || ch == "!" || ch == "?" || ch == "\n"
                if (isBoundary && buf.trimmingCharacters(in: .whitespacesAndNewlines).count >= 4) || buf.count >= Self.maxSentenceChars {
                    emitSentence(buf)
                    consumed.append(buf)
                    buf = ""
                }
            }
            if !consumed.isEmpty {
                committedText.append(consumed)
            }
        }

        func dispatchSSEFrame() {
            guard !dataLines.isEmpty else {
                eventName = ""
                return
            }
            let ev = eventName.isEmpty ? "message" : eventName
            let rawData = dataLines.joined(separator: "\n")
            eventName = ""
            dataLines.removeAll(keepingCapacity: true)
            guard let jsonData = rawData.data(using: .utf8),
                  let obj = try? JSONSerialization.jsonObject(with: jsonData) as? [String: Any] else {
                return
            }
            guard self.turnEpoch == epoch && self.callEpoch == callEpoch else {
                settled = true
                return
            }
            switch ev {
            case "delta":
                if let snap = obj["text"] as? String, !snap.isEmpty {
                    latestFullText = snap
                    self.assistantCaption = snap
                    flushSentences(final: false)
                }
            case "done":
                if let snap = obj["text"] as? String, !snap.isEmpty {
                    latestFullText = snap
                    self.assistantCaption = snap
                }
                flushSentences(final: true)
                settled = true
            case "error":
                self.statusHint = (obj["detail"] as? String) ?? "小夏暂时没连上，请再说一次"
                settled = true
            default:
                break
            }
        }

        func feedLine(_ line: String) {
            if line.isEmpty {
                dispatchSSEFrame()
            } else if line.hasPrefix("event:") {
                eventName = line.dropFirst(6).trimmingCharacters(in: .whitespaces)
            } else if line.hasPrefix("data:") {
                var value = String(line.dropFirst(5))
                if value.hasPrefix(" ") { value.removeFirst() }
                dataLines.append(value)
            }
        }

        do {
            let (chunks, http) = try await HakoniwaAPIClient.shared.streamChunks(for: req)
            guard self.callEpoch == callEpoch else { return }
            guard (200..<300).contains(http.statusCode) else {
                if self.turnEpoch == epoch && phase.isActive {
                    statusHint = "小夏语音回复失败（HTTP \(http.statusCode)）"
                    setPhase(.listening)
                }
                return
            }

            for try await chunk in chunks {
                if Task.isCancelled || self.turnEpoch != epoch || self.callEpoch != callEpoch || settled { break }
                for byte in chunk {
                    if byte == 0x0A {
                        if lineBytes.last == 0x0D { lineBytes.removeLast() }
                        let line = String(decoding: lineBytes, as: UTF8.self)
                        lineBytes.removeAll(keepingCapacity: true)
                        feedLine(line)
                        if settled { break }
                    } else {
                        lineBytes.append(byte)
                    }
                }
            }
            if !settled && !Task.isCancelled {
                if !lineBytes.isEmpty {
                    if lineBytes.last == 0x0D { lineBytes.removeLast() }
                    feedLine(String(decoding: lineBytes, as: UTF8.self))
                    lineBytes.removeAll()
                }
                dispatchSSEFrame()
                if !latestFullText.isEmpty {
                    flushSentences(final: true)
                }
            }
        } catch is CancellationError {
            return
        } catch {
            if self.turnEpoch == epoch && self.callEpoch == callEpoch && phase.isActive && latestFullText.isEmpty {
                statusHint = "语音连接波动，请再说一次"
            }
        }
    }

    private func runTTSPlaybackQueue(
        sentences: AsyncStream<String>,
        voiceID: String,
        epoch: Int,
        callEpoch: Int
    ) async {
        let drainSignal = HKOneShotDrainSignal()
        activeDrainSignal = drainSignal

        let counterLock = NSLock()
        var pendingBuffers = 0
        var streamClosed = false
        var playedAnyAudio = false

        func enqueueGapless(_ pcmData: Data, fadeIn: Bool, fadeOut: Bool) {
            guard let pcmBuf = makePlaybackBuffer(fromPCM16: pcmData, fadeIn: fadeIn, fadeOut: fadeOut) else { return }
            playedAnyAudio = true
            counterLock.withLock { pendingBuffers += 1 }
            playerNode.scheduleBuffer(pcmBuf, completionCallbackType: .dataPlayedBack) { _ in
                let finishedAll: Bool = counterLock.withLock {
                    pendingBuffers -= 1
                    return streamClosed && pendingBuffers <= 0
                }
                if finishedAll {
                    drainSignal.signal()
                }
            }
        }

        for await sentence in sentences {
            if Task.isCancelled || self.turnEpoch != epoch || self.callEpoch != callEpoch || !phase.isActive {
                drainSignal.signal()
                return
            }
            setPhase(.speaking)
            await fetchAndEnqueueSentence(sentence, voiceID: voiceID, epoch: epoch, callEpoch: callEpoch, enqueue: enqueueGapless)
        }

        let alreadyDrained: Bool = counterLock.withLock {
            streamClosed = true
            return pendingBuffers <= 0
        }
        if !alreadyDrained && !Task.isCancelled && self.turnEpoch == epoch && self.callEpoch == callEpoch {
            await withTaskCancellationHandler {
                await drainSignal.wait(timeoutSeconds: 20)
            } onCancel: {
                drainSignal.signal()
            }
        }
        if activeDrainSignal === drainSignal {
            activeDrainSignal = nil
        }
        // 外放模式下留 260ms 房间尾音消散窗口并清空残余缓冲，避免把小夏尾音送回 ASR
        if playedAnyAudio && outputRoute == .builtInSpeaker && !Task.isCancelled && self.turnEpoch == epoch && self.callEpoch == callEpoch && phase.isActive {
            try? await Task.sleep(nanoseconds: 260_000_000)
            vadState.resetCapture()
        }
        if self.turnEpoch == epoch && self.callEpoch == callEpoch && phase.isActive {
            setPhase(.listening)
        }
    }

    private func fetchAndEnqueueSentence(
        _ text: String,
        voiceID: String,
        epoch: Int,
        callEpoch: Int,
        enqueue: (Data, Bool, Bool) -> Void
    ) async {
        var attempt = 0
        while attempt < 2 {
            attempt += 1
            guard let req = HakoniwaAPIClient.shared.makeRequest(
                path: "api/voice-call/tts",
                method: "POST",
                jsonBody: ["text": text, "voice_id": voiceID, "language": "ja"],
                accept: "audio/pcm",
                timeout: 30
            ) else { return }

            do {
                let (chunks, http) = try await HakoniwaAPIClient.shared.streamChunks(for: req)
                guard self.turnEpoch == epoch && self.callEpoch == callEpoch && phase.isActive else { return }
                if http.statusCode == 409 && attempt == 1 {
                    let ok = await prepareVoiceUntilReady(voiceID)
                    if ok { continue }
                    statusHint = "该声线暂未就绪，已跳过一句"
                    return
                }
                guard http.statusCode == 200 else {
                    statusHint = "语音合成暂不可用（HTTP \(http.statusCode)）"
                    return
                }
                if let rateHeader = http.value(forHTTPHeaderField: "X-TTS-Sample-Rate"),
                   let parsedRate = Double(rateHeader.trimmingCharacters(in: .whitespacesAndNewlines)),
                   parsedRate >= 8000, parsedRate <= 96000 {
                    reconfigurePlaybackSampleRateIfNeeded(parsedRate)
                }

                // 按块接收 + 首段 ~100ms 预缓冲起播 + 跨块奇数字节对齐，杜绝 @MainActor 逐字节断流电音
                let bytesPerSec = Int(activePlaybackSampleRate) * 2
                let prebufferBytes = max(1024, (bytesPerSec / 10) & ~1)      // ~100ms (9,600 B @ 48kHz)
                let streamChunkBytes = max(1024, (bytesPerSec / 12) & ~1)    // ~83ms  (8,000 B @ 48kHz)
                var carry = Data()
                carry.reserveCapacity(prebufferBytes * 2)
                var startedPlayback = false

                for try await chunk in chunks {
                    if Task.isCancelled || self.turnEpoch != epoch || self.callEpoch != callEpoch || !phase.isActive { return }
                    guard !chunk.isEmpty else { continue }
                    carry.append(chunk)

                    if !startedPlayback {
                        if carry.count >= prebufferBytes {
                            let evenCount = carry.count & ~1
                            let block = Data(carry.prefix(evenCount))
                            carry.removeFirst(evenCount)
                            enqueue(block, true, false)
                            if !playerNode.isPlaying {
                                playerNode.play()
                            }
                            startedPlayback = true
                        }
                    } else {
                        while carry.count >= streamChunkBytes {
                            let block = Data(carry.prefix(streamChunkBytes))
                            carry.removeFirst(streamChunkBytes)
                            enqueue(block, false, false)
                        }
                    }
                }

                if carry.count >= 2 && self.turnEpoch == epoch && self.callEpoch == callEpoch && phase.isActive {
                    let evenCount = carry.count & ~1
                    enqueue(Data(carry.prefix(evenCount)), !startedPlayback, true)
                    if !playerNode.isPlaying {
                        playerNode.play()
                    }
                }
                return
            } catch is CancellationError {
                return
            } catch {
                return
            }
        }
    }

    private func makePlaybackBuffer(fromPCM16 data: Data, fadeIn: Bool = false, fadeOut: Bool = false) -> AVAudioPCMBuffer? {
        let sampleCount = data.count / 2
        guard sampleCount > 0,
              let buf = AVAudioPCMBuffer(pcmFormat: playbackFormat, frameCapacity: AVAudioFrameCount(sampleCount)),
              let chData = buf.floatChannelData else {
            return nil
        }
        buf.frameLength = AVAudioFrameCount(sampleCount)
        let left = chData[0]
        let right = playbackFormat.channelCount >= 2 ? chData[1] : nil
        let fadeSamples = min(sampleCount / 2, max(1, Int(activePlaybackSampleRate * 0.003))) // 3ms 句首/句尾极短消爆音淡入淡出
        data.withUnsafeBytes { raw in
            let scale: Float = 1.0 / 32768.0
            for i in 0..<sampleCount {
                let le = Int16(littleEndian: raw.loadUnaligned(fromByteOffset: i * 2, as: Int16.self))
                var v = Float(le) * scale
                if fadeIn && i < fadeSamples {
                    v *= Float(i) / Float(fadeSamples)
                }
                if fadeOut && i >= sampleCount - fadeSamples {
                    v *= Float(sampleCount - 1 - i) / Float(fadeSamples)
                }
                left[i] = v
                right?[i] = v
            }
        }
        return buf
    }

    static func joinStitchedUtterance(_ existing: String, _ addition: String) -> String {
        let a = existing.trimmingCharacters(in: .whitespacesAndNewlines)
        let b = addition.trimmingCharacters(in: .whitespacesAndNewlines)
        if a.isEmpty { return b }
        if b.isEmpty { return a }
        let needsSpace = a.last?.isASCII == true && b.first?.isASCII == true
        return needsSpace ? "\(a) \(b)" : "\(a)\(b)"
    }

    static func looksIncompleteUtterance(_ text: String) -> Bool {
        let s = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !s.isEmpty else { return false }
        let trailingPauses = ["，", "、", ",", "…", "...", "—", "那个", "就是", "然后", "但是", "因为", "所以", "而且", "不过", "如果", "其实", "就是说", "えっと", "あの", "その", "なんか", "でも", "けど", "から", "ので"]
        for suffix in trailingPauses {
            if s.hasSuffix(suffix) {
                return true
            }
        }
        let stripped = s.trimmingCharacters(in: CharacterSet(charactersIn: "。！？!?.,、，… "))
        let fillerWords: Set<String> = ["嗯", "呃", "啊", "哦", "那个", "就是", "えっと", "あの", "うーん"]
        if fillerWords.contains(stripped) {
            return true
        }
        return false
    }

    static func cleanForSpeech(_ raw: String) -> String {
        var s = raw
        s = s.replacingOccurrences(of: "```[\\s\\S]*?```", with: "", options: .regularExpression)
        s = s.replacingOccurrences(of: "https?://[^\\s]+", with: "", options: .regularExpression)
        s = s.replacingOccurrences(of: "[*_`#>~]", with: "", options: .regularExpression)
        return s.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    static func splitForTTS(_ text: String, maxChars: Int) -> [String] {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return [] }
        if trimmed.count <= maxChars { return [trimmed] }
        var out: [String] = []
        var cur = ""
        for ch in trimmed {
            cur.append(ch)
            let softBreak = (ch == "、" || ch == "，" || ch == "," || ch == "；" || ch == " ")
            if cur.count >= maxChars || (softBreak && cur.count >= maxChars - 40) {
                let piece = cur.trimmingCharacters(in: .whitespacesAndNewlines)
                if !piece.isEmpty { out.append(piece) }
                cur = ""
            }
        }
        let tail = cur.trimmingCharacters(in: .whitespacesAndNewlines)
        if !tail.isEmpty { out.append(tail) }
        return out
    }
}

/// 取消/超时安全的单次完成信号盒：杜绝 withCheckedContinuation 永不 resume 或二次 resume 崩溃
private final class HKOneShotDrainSignal: @unchecked Sendable {
    private let lock = NSLock()
    private var signaled = false
    private var continuation: CheckedContinuation<Void, Never>?

    func signal() {
        let cont: CheckedContinuation<Void, Never>? = lock.withLock {
            guard !signaled else { return nil }
            signaled = true
            let c = continuation
            continuation = nil
            return c
        }
        cont?.resume()
    }

    func wait(timeoutSeconds: Double) async {
        let timeoutTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: UInt64(timeoutSeconds * 1_000_000_000))
            self?.signal()
        }
        defer { timeoutTask.cancel() }
        await withCheckedContinuation { (cont: CheckedContinuation<Void, Never>) in
            let immediate: Bool = lock.withLock {
                if signaled { return true }
                continuation = cont
                return false
            }
            if immediate { cont.resume() }
        }
    }
}

/// 线程安全音频采集/VAD 状态盒（动态底噪自适应 + 分阶段宽容尾静音 + 手动立即提交）
private final class HKVoiceVADState: @unchecked Sendable {
    private let lock = NSLock()
    private var muted = false
    private var interruptible = false
    private var acceptingMic = false

    private var noiseFloor: Float = 0.002
    private var isCapturingSpeech = false
    private var speechBuffer = Data()
    private var preRollBuffer = Data()
    private var bargeInBuffer = Data()
    private var speechBytes = 0
    private var silenceBytes = 0
    private var bargeInBytes = 0

    var isCapturing: Bool {
        lock.withLock { isCapturingSpeech }
    }

    func readFlags() -> (muted: Bool, interruptible: Bool, acceptingMic: Bool) {
        lock.withLock { (muted, interruptible, acceptingMic) }
    }

    func setMuted(_ next: Bool) {
        lock.withLock {
            muted = next
            if next {
                isCapturingSpeech = false
                speechBuffer.removeAll(keepingCapacity: true)
                preRollBuffer.removeAll(keepingCapacity: true)
                bargeInBuffer.removeAll(keepingCapacity: true)
                speechBytes = 0
                silenceBytes = 0
                bargeInBytes = 0
            }
        }
    }

    func setFlags(interruptible: Bool, acceptingMic: Bool) {
        lock.withLock {
            self.interruptible = interruptible
            self.acceptingMic = acceptingMic
        }
    }

    func resetCapture() {
        lock.withLock {
            isCapturingSpeech = false
            speechBuffer.removeAll()
            preRollBuffer.removeAll()
            bargeInBuffer.removeAll()
            speechBytes = 0
            silenceBytes = 0
            bargeInBytes = 0
        }
    }

    /// 供「说完了」按钮调用：立即将当前已录内容切出提交，不等剩余尾静音窗口
    func flushCapturedSpeechNow() -> Data? {
        lock.withLock {
            guard isCapturingSpeech else { return nil }
            let result = speechBuffer
            let valid = speechBytes >= 2400 && result.count >= 4800
            isCapturingSpeech = false
            speechBuffer.removeAll(keepingCapacity: true)
            preRollBuffer.removeAll(keepingCapacity: true)
            speechBytes = 0
            silenceBytes = 0
            return valid ? result : nil
        }
    }

    func ingestWhileInterruptible(chunk: Data, rms: Float) -> Bool {
        lock.withLock {
            // 16kHz Int16 单声道 = 32,000 bytes/s；连续 ~180ms 强语音触发打断（与 CoreAudio 回调帧长无关）
            let bargeThreshold = max(0.024, noiseFloor * 4.5)
            if rms >= bargeThreshold {
                bargeInBytes += chunk.count
                bargeInBuffer.append(chunk)
                if bargeInBytes >= 5760 {
                    bargeInBytes = 0
                    isCapturingSpeech = true
                    speechBuffer = preRollBuffer
                    speechBuffer.append(bargeInBuffer)
                    bargeInBuffer.removeAll(keepingCapacity: true)
                    speechBytes = 5760
                    silenceBytes = 0
                    return true
                }
            } else {
                bargeInBytes = 0
                bargeInBuffer.removeAll(keepingCapacity: true)
                preRollBuffer.append(chunk)
                let maxPreRoll = 16000 * 2 * 4 / 10
                if preRollBuffer.count > maxPreRoll {
                    preRollBuffer.removeFirst(preRollBuffer.count - maxPreRoll)
                }
            }
            return false
        }
    }

    func ingestWhileListening(chunk: Data, rms: Float) -> (pcm: Data?, capturing: Bool) {
        lock.withLock {
            // 动态底噪自适应 + 宽容保持门限：防止句中轻声/换气/停顿思考被过早截断
            let startThreshold = max(0.009, noiseFloor * 3.0)
            let keepThreshold = max(0.0045, startThreshold * 0.55)
            let maxPreRoll = 16000 * 2 * 4 / 10 // 400ms pre-roll 防吞首字

            if !isCapturingSpeech {
                if rms < startThreshold {
                    noiseFloor = 0.96 * noiseFloor + 0.04 * min(rms, 0.015)
                }
                preRollBuffer.append(chunk)
                if preRollBuffer.count > maxPreRoll {
                    preRollBuffer.removeFirst(preRollBuffer.count - maxPreRoll)
                }
                if rms >= startThreshold {
                    isCapturingSpeech = true
                    speechBuffer = preRollBuffer
                    speechBytes = chunk.count
                    silenceBytes = 0
                    return (nil, true)
                }
                return (nil, false)
            } else {
                speechBuffer.append(chunk)
                if rms >= keepThreshold {
                    speechBytes += chunk.count
                    silenceBytes = 0
                } else {
                    silenceBytes += chunk.count
                }
                let maxBytes = 16000 * 2 * 30 // 单段最长 30 秒
                // 分阶段宽容尾静音：刚开口 <1.8s 给 1.8s (57,600 B) 组织语言；说完长句给 1.45s (46,400 B)
                let silenceLimitBytes = (speechBytes < 57600) ? 57600 : 46400
                if silenceBytes >= silenceLimitBytes || speechBuffer.count >= maxBytes {
                    let result = speechBuffer
                    let valid = speechBytes >= 4800 && result.count >= 6400
                    isCapturingSpeech = false
                    speechBuffer.removeAll(keepingCapacity: true)
                    preRollBuffer.removeAll(keepingCapacity: true)
                    speechBytes = 0
                    silenceBytes = 0
                    return (valid ? result : nil, false)
                }
                return (nil, true)
            }
        }
    }
}
