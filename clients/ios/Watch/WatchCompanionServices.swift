import AVFoundation
import CoreMotion
import Foundation
import HealthKit
import UserNotifications
import WatchKit

/// 手表贴身传感器枢纽：真实读取 watchOS HealthKit（心率 / HRV / 今日步数）+ CoreMotion 活动态 + 实时环境噪声。
@MainActor
final class WatchSensorHub: ObservableObject {
    static let shared = WatchSensorHub()

    @Published private(set) var snapshot = WatchSensorSnapshot()
    @Published private(set) var authorized = false

    private let healthStore = HKHealthStore()
    private let activityManager = CMMotionActivityManager()
    private var refreshTimer: Timer?

    private init() {}

    func startIfNeeded() {
        refreshActivityNow()
        if HKHealthStore.isHealthDataAvailable() {
            Task { await requestAndRefreshHealth() }
        }
        if refreshTimer == nil {
            refreshTimer = Timer.scheduledTimer(withTimeInterval: 180, repeats: true) { [weak self] _ in
                Task { @MainActor [weak self] in
                    await self?.refreshAll()
                }
            }
        }
    }

    func updateAmbientDB(_ db: Float) {
        let rounded = Int(db.rounded())
        if snapshot.ambientDb != rounded {
            snapshot.ambientDb = rounded
            snapshot.capturedAt = Date().timeIntervalSince1970
        }
    }

    func requestAndRefreshHealth() async {
        guard HKHealthStore.isHealthDataAvailable() else { return }
        let ok = await WatchHealthSync.shared.requestAuthorizationAndStart()
        authorized = ok
        if ok {
            await refreshAll()
        }
    }

    func refreshAll() async {
        refreshActivityNow()
        async let hr = fetchLatestQuantity(.heartRate, unit: HKUnit.count().unitDivided(by: .minute()))
        async let hrv = fetchLatestQuantity(.heartRateVariabilitySDNN, unit: .secondUnit(with: .milli))
        async let steps = fetchTodaySteps()
        let (hrVal, hrvVal, stepsVal) = await (hr, hrv, steps)
        if let hrVal { snapshot.heartRate = Int(hrVal.rounded()) }
        if let hrvVal { snapshot.hrvMs = Int(hrvVal.rounded()) }
        if let stepsVal { snapshot.stepsToday = Int(stepsVal.rounded()) }
        snapshot.capturedAt = Date().timeIntervalSince1970
    }

    private func refreshActivityNow() {
        guard CMMotionActivityManager.isActivityAvailable() else { return }
        let now = Date()
        let q = OperationQueue()
        activityManager.queryActivityStarting(from: now.addingTimeInterval(-300), to: now, to: q) { [weak self] list, _ in
            guard let latest = list?.last else { return }
            let label: String
            if latest.running { label = "跑步中" }
            else if latest.cycling { label = "骑行中" }
            else if latest.walking { label = "步行中" }
            else if latest.automotive { label = "乘车中" }
            else if latest.stationary { label = "静坐" }
            else { label = "" }
            guard !label.isEmpty else { return }
            Task { @MainActor [weak self] in
                self?.snapshot.activityState = label
                self?.snapshot.capturedAt = Date().timeIntervalSince1970
            }
        }
    }

    private func fetchLatestQuantity(_ identifier: HKQuantityTypeIdentifier, unit: HKUnit) async -> Double? {
        guard HKHealthStore.isHealthDataAvailable() else { return nil }
        let type = HKQuantityType(identifier)
        let sort = NSSortDescriptor(key: HKSampleSortIdentifierEndDate, ascending: false)
        return await withCheckedContinuation { cont in
            let q = HKSampleQuery(sampleType: type, predicate: nil, limit: 1, sortDescriptors: [sort]) { _, samples, _ in
                let val = (samples?.first as? HKQuantitySample)?.quantity.doubleValue(for: unit)
                cont.resume(returning: val)
            }
            healthStore.execute(q)
        }
    }

    private func fetchTodaySteps() async -> Double? {
        guard HKHealthStore.isHealthDataAvailable() else { return nil }
        let type = HKQuantityType(.stepCount)
        let start = Calendar.current.startOfDay(for: Date())
        let pred = HKQuery.predicateForSamples(withStart: start, end: Date(), options: .strictStartDate)
        return await withCheckedContinuation { cont in
            let q = HKStatisticsQuery(quantityType: type, quantitySamplePredicate: pred, options: .cumulativeSum) { _, stats, _ in
                cont.resume(returning: stats?.sumQuantity()?.doubleValue(for: .count()))
            }
            healthStore.execute(q)
        }
    }
}

/// 虹夏手表端轻声语音播报器：
/// - 严格遵循用户偏好：戴着蓝牙耳机（AirPods / Bluetooth）时自动轻声朗读新回复；没戴耳机时默认静音仅轻震 + 屏幕看字；
/// - 任何时候都可在第 2 页手动点一下朗读或停下。
@MainActor
final class WatchVoiceSpeaker: NSObject, ObservableObject, AVSpeechSynthesizerDelegate {
    static let shared = WatchVoiceSpeaker()
    static let autoHeadphoneTTSKey = "watch.autoHeadphoneTTS.v1"

    @Published private(set) var isSpeaking = false
    @Published var autoSpeakOnHeadphones: Bool {
        didSet { UserDefaults.standard.set(autoSpeakOnHeadphones, forKey: Self.autoHeadphoneTTSKey) }
    }

    private let synth = AVSpeechSynthesizer()

    private override init() {
        if UserDefaults.standard.object(forKey: Self.autoHeadphoneTTSKey) == nil {
            self.autoSpeakOnHeadphones = true
        } else {
            self.autoSpeakOnHeadphones = UserDefaults.standard.bool(forKey: Self.autoHeadphoneTTSKey)
        }
        super.init()
        synth.delegate = self
    }

    static func hasBluetoothHeadphonesConnected() -> Bool {
        let outputs = AVAudioSession.sharedInstance().currentRoute.outputs
        return outputs.contains { out in
            switch out.portType {
            case .bluetoothA2DP, .bluetoothHFP, .bluetoothLE, .headphones:
                return true
            default:
                return false
            }
        }
    }

    /// 收到虹夏的新回复时调用：永远先轻震提示；若戴着蓝牙耳机且开启自动播报，轻声朗读简短回复。
    func handleNewReply(_ text: String) {
        let cleaned = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleaned.isEmpty else { return }
        WKInterfaceDevice.current().play(.notification)
        guard autoSpeakOnHeadphones, Self.hasBluetoothHeadphonesConnected() else { return }
        speak(cleaned)
    }

    func toggleSpeak(_ text: String) {
        if isSpeaking {
            stop()
        } else {
            speak(text)
        }
    }

    func speak(_ rawText: String) {
        let brief = String(rawText.trimmingCharacters(in: .whitespacesAndNewlines).prefix(110))
        guard !brief.isEmpty else { return }
        if synth.isSpeaking { synth.stopSpeaking(at: .immediate) }
        let utter = AVSpeechUtterance(string: brief)
        utter.voice = AVSpeechSynthesisVoice(language: "zh-CN")
        utter.rate = AVSpeechUtteranceDefaultSpeechRate * 1.03
        utter.volume = 0.78
        isSpeaking = true
        synth.speak(utter)
    }

    func stop() {
        synth.stopSpeaking(at: .immediate)
        isSpeaking = false
    }

    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didFinish utterance: AVSpeechUtterance) {
        Task { @MainActor in self.isSpeaking = false }
    }

    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didCancel utterance: AVSpeechUtterance) {
        Task { @MainActor in self.isSpeaking = false }
    }
}

/// 手表 Taptic 专注与出门节拍器：
/// 把进行中的专注 / 出门倒计时同步到本地 watchOS 通知里程碑（剩 10 分 / 剩 3 分 / 到点），即使垂腕息屏也能准时轻震提醒。
@MainActor
final class WatchFocusPacer {
    static let shared = WatchFocusPacer()
    private static let idPrefix = "hakoniwa.watch.focus."
    private var scheduledSessionKey: String?

    private init() {}

    func sync(_ focus: WatchFocusSnapshot?) {
        let key = focus.map { "\($0.sessionId)-\(Int($0.targetAt))" }
        guard key != scheduledSessionKey else { return }
        scheduledSessionKey = key

        let center = UNUserNotificationCenter.current()
        let ids = ["10m", "3m", "0m"].map { Self.idPrefix + $0 }
        center.removePendingNotificationRequests(withIdentifiers: ids)

        guard let focus else { return }
        let now = Date().timeIntervalSince1970
        let remaining = focus.targetAt - now
        guard remaining > 15 else { return }

        center.requestAuthorization(options: [.alert, .sound]) { granted, _ in
            guard granted else { return }
            let milestones: [(String, TimeInterval, String)] = [
                ("10m", remaining - 600, "「\(focus.title)」还剩 10 分钟"),
                ("3m", remaining - 180, "「\(focus.title)」还剩 3 分钟，准备收尾"),
                ("0m", remaining, "「\(focus.title)」到点了"),
            ]
            for (tag, delay, body) in milestones where delay > 10 {
                let content = UNMutableNotificationContent()
                content.title = "箱庭"
                content.body = body
                content.sound = .default
                let trigger = UNTimeIntervalNotificationTrigger(timeInterval: delay, repeats: false)
                let req = UNNotificationRequest(identifier: Self.idPrefix + tag, content: content, trigger: trigger)
                center.add(req)
            }
        }
    }
}
