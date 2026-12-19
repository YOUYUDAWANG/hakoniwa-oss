import AVFoundation
import Foundation

/// 手机随身录音：开启 audio 后台模式锁屏持续采集，每 10 分钟（600 秒）切一段交由离线 VAD 与上传管线处理。
@MainActor
final class PhoneRecorder: NSObject, ObservableObject {
    @Published private(set) var isRecording = false
    @Published private(set) var since: Date?
    @Published private(set) var currentFlagged = false
    @Published var lastError: String?

    var onSegment: ((Segment) -> Void)?

    private let dir: URL
    private var recorder: AVAudioRecorder?
    private var timer: Timer?
    private var current: (id: String, start: Date, file: String)?
    private var wantRecording = false
    private var resumeTask: Task<Void, Never>?

    init(dir: URL) {
        self.dir = dir
        super.init()
        NotificationCenter.default.addObserver(
            self,
            selector: #selector(interrupted(_:)),
            name: AVAudioSession.interruptionNotification,
            object: nil
        )
    }

    /// 16kHz 单声道 32kbps AAC `.m4a`（10 分钟约 2.4MB）
    static let settings: [String: Any] = [
        AVFormatIDKey: Int(kAudioFormatMPEG4AAC),
        AVSampleRateKey: 16000,
        AVNumberOfChannelsKey: 1,
        AVEncoderBitRateKey: 32000,
        AVEncoderAudioQualityKey: AVAudioQuality.medium.rawValue,
    ]

    func start() async throws {
        guard await AVAudioApplication.requestRecordPermission() else { throw RecorderError.noPermission }
        resumeTask?.cancel()
        lastError = nil
        try activateSession()
        wantRecording = true
        try beginSegment()
        isRecording = true
        since = Date()
        scheduleRollOverTimer()
    }

    func stop() {
        wantRecording = false
        resumeTask?.cancel()
        resumeTask = nil
        timer?.invalidate()
        timer = nil
        finishSegment()
        isRecording = false
        since = nil
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    }

    /// 给正在录的这一段打重点标记
    func flag() { currentFlagged.toggle() }

    private func activateSession() throws {
        let session = AVAudioSession.sharedInstance()
        // 机身内置麦收音，蓝牙耳机走 A2DP 立体声，不抢占第三方音乐播放
        try session.setCategory(.playAndRecord, mode: .default, options: [.defaultToSpeaker, .allowBluetoothA2DP, .mixWithOthers])
        try session.setActive(true)
    }

    private func scheduleRollOverTimer() {
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: WatchTransfer.segmentSeconds, repeats: true) { [weak self] _ in
            Task { @MainActor in self?.rollOver() }
        }
    }

    private func rollOver() {
        guard wantRecording else { return }
        finishSegment()
        do {
            try beginSegment()
        } catch {
            lastError = error.localizedDescription
            isRecording = false
            timer?.invalidate()
            timer = nil
        }
    }

    private func beginSegment() throws {
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let id = "phone-" + UUID().uuidString
        let file = id + ".m4a"
        let r = try AVAudioRecorder(url: dir.appendingPathComponent(file), settings: Self.settings)
        guard r.record() else { throw RecorderError.cannotStart }
        recorder = r
        current = (id, Date(), file)
        currentFlagged = false
    }

    private func finishSegment() {
        guard let r = recorder, let c = current else { return }
        let wasFlagged = currentFlagged
        r.stop()
        recorder = nil
        current = nil
        currentFlagged = false
        let end = Date()
        // 不到 2 秒的碎片（刚开就停、被来电打断）不要
        guard end.timeIntervalSince(c.start) >= 2 else {
            try? FileManager.default.removeItem(at: dir.appendingPathComponent(c.file))
            return
        }
        onSegment?(Segment(id: c.id, device: .phone, startedAt: c.start, endedAt: end, fileName: c.file, flagged: wasFlagged))
    }

    @objc private func interrupted(_ note: Notification) {
        guard let raw = note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt,
              let type = AVAudioSession.InterruptionType(rawValue: raw) else { return }
        Task { @MainActor in
            switch type {
            case .began:
                // 来电、闹钟、Siri：先把已录片段收尾入队，并立即反映暂停状态避免假在线
                self.timer?.invalidate()
                self.timer = nil
                self.finishSegment()
                self.isRecording = false
            case .ended:
                guard self.wantRecording else { return }
                let opts = (note.userInfo?[AVAudioSessionInterruptionOptionKey] as? UInt).map(AVAudioSession.InterruptionOptions.init(rawValue:)) ?? []
                _ = opts
                self.resumeTask?.cancel()
                self.resumeTask = Task { @MainActor [weak self] in
                    await self?.resumeAfterInterruption(maxAttempts: 3)
                }
            @unknown default:
                break
            }
        }
    }

    private func resumeAfterInterruption(maxAttempts: Int) async {
        for attempt in 1...maxAttempts {
            if Task.isCancelled || !wantRecording { return }
            do {
                try activateSession()
                if recorder == nil {
                    try beginSegment()
                }
                isRecording = true
                if since == nil { since = Date() }
                lastError = nil
                scheduleRollOverTimer()
                return
            } catch {
                lastError = error.localizedDescription
                if attempt < maxAttempts {
                    try? await Task.sleep(for: .seconds(3))
                }
            }
        }
        isRecording = false
    }
}

enum RecorderError: LocalizedError {
    case noPermission, cannotStart
    var errorDescription: String? {
        switch self {
        case .noPermission: return "没有麦克风权限（设置 → 箱庭 → 麦克风）"
        case .cannotStart: return "录音没能开始"
        }
    }
}
