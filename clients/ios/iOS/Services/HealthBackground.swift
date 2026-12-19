import BackgroundTasks
import Foundation
import HealthKit
import UIKit

/// 同一时刻只让一轮健康同步在跑。
actor HealthGate {
    static let shared = HealthGate()
    private var running = false
    func enter() -> Bool {
        if running { return false }
        running = true
        return true
    }
    func leave() { running = false }
}

/// 健康同步的近况：存在 UserDefaults 里，设置页显示；出问题时也能从外面读出来看（不含任何健康数值）。
enum HealthStatus {
    private static var d: UserDefaults { .standard }

    static var lastRun: Date? { d.object(forKey: "health.lastRun") as? Date }
    static var lastPushed: Int { d.integer(forKey: "health.lastPushed") }
    static var errors: [String: String] { (d.dictionary(forKey: "health.errors") as? [String: String]) ?? [:] }
    static var authError: String? { d.string(forKey: "health.authError") }
    static var lastWake: Date? { d.object(forKey: "health.lastWake") as? Date }
    static var background: String? { d.string(forKey: "health.background") }

    static func ran(pushed: Int, errors: [String: String], at: Date = Date()) {
        d.set(at, forKey: "health.lastRun")
        d.set(pushed, forKey: "health.lastPushed")
        d.set(errors, forKey: "health.errors")
    }
    /// 推送失败时仅记录报错，不覆写 lastRun / lastPushed，避免把下次重试锁死 30 分钟。
    static func failed(errors: [String: String]) {
        d.set(errors, forKey: "health.errors")
    }
    static func auth(_ error: Error?) { d.set(error?.localizedDescription, forKey: "health.authError") }
    static func woke(at: Date = Date()) { d.set(at, forKey: "health.lastWake") }
    static func lastTypeRun(for identifier: String) -> Date? {
        d.object(forKey: "health.typeLastRun." + identifier) as? Date
    }
    static func markTypeRan(for identifier: String, at: Date = Date()) {
        d.set(at, forKey: "health.typeLastRun." + identifier)
    }
    static func background(_ text: String) { d.set(text, forKey: "health.background") }

    static var summary: String {
        describe(lastRun: lastRun, pushed: lastPushed, errors: errors, authError: authError, background: background)
    }

    /// 给人看的一两句：上次什么时候同步、推了几条、有几类没读到、后台叫醒登记上没有。
    static func describe(lastRun: Date?, pushed: Int, errors: [String: String], authError: String?, background: String?,
                         tz: TimeZone = .current) -> String {
        var parts: [String] = []
        if let lastRun {
            let f = DateFormatter()
            f.locale = Locale(identifier: "zh_CN")
            f.timeZone = tz
            f.dateFormat = "M 月 d 日 HH:mm"
            parts.append("上次同步 \(f.string(from: lastRun))，推了 \(pushed) 条")
        } else {
            parts.append("还没同步过")
        }
        if let push = errors["推送"] {
            parts.append("推送失败：\(push)")
        }
        let unread = errors.filter { $0.key != "推送" }
        if !unread.isEmpty {
            parts.append("\(unread.count) 类没读到（多半是健康授权里没打开）")
        }
        if let authError { parts.append("授权页没弹出来：\(authError)") }
        if let background { parts.append("后台同步：\(background)") }
        return parts.joined(separator: "；")
    }
}

/// 让健康数据不用打开应用也能进箱庭：向系统登记「这些种类有新数据就叫醒我」，被叫醒时把新增的推上去。
/// 系统要求每次启动（包括被它在后台叫起来的那一次）都重新登记，所以在应用启动的最早处就做，不依赖界面。
final class HealthBackground {
    static let shared = HealthBackground()

    private let store = HKHealthStore()
    private var queries: [HKObserverQuery] = []
    private let counting = DispatchQueue(label: "org.hakoniwa.hibi.health-background")

    private var enabled: Bool {
        HealthSync.available && (UserDefaults.standard.object(forKey: "healthOn") as? Bool ?? true)
    }

    /// 登记（或重新登记）：为核心 11 类生理指标开启 immediate 后台唤醒，
    /// 被哪一类叫醒就只精准推那一类的增量，避免全量扫 54 类撞 20 秒超时；其余低频指标在前台与充电+Wi-Fi 窗口全量同步。
    func start() {
        guard enabled else { return }
        for q in queries { store.stop(q) }
        queries = []
        let sampleTypes = HealthSync.backgroundImmediateTypes
        let total = sampleTypes.count
        var failed = 0
        let group = DispatchGroup()
        for type in sampleTypes {
            let query = HKObserverQuery(sampleType: type, predicate: nil) { [weak self] _, done, error in
                guard error == nil, let self else {
                    done()
                    return
                }
                Task {
                    await self.wokeWithBackgroundGuard(for: type)
                    done()      // 无论是否成功，必在后台窗口内调用 done()，防止被系统降权
                }
            }
            store.execute(query)
            queries.append(query)
            group.enter()
            store.enableBackgroundDelivery(for: type, frequency: .immediate) { ok, _ in
                self.counting.async {
                    if !ok { failed += 1 }
                    group.leave()
                }
            }
        }
        group.notify(queue: counting) {
            HealthStatus.background(failed == 0 ? "核心 \(total) 类后台已登记" : "核心登记 \(total - failed)/\(total) 类")
        }
    }

    func stop() {
        for q in queries { store.stop(q) }
        queries = []
        store.disableAllBackgroundDelivery { _, _ in }
        HealthStatus.background("已关闭")
    }

    /// 申请系统后台任务保护并加 20 秒安全上限，确保 HKObserverQuery 的 completion handler 绝不漏调。
    private func wokeWithBackgroundGuard(for sampleType: HKSampleType) async {
        let taskID = await MainActor.run { () -> UIBackgroundTaskIdentifier in
            var id: UIBackgroundTaskIdentifier = .invalid
            id = UIApplication.shared.beginBackgroundTask(withName: "org.hakoniwa.hibi.health-wake") {
                UIApplication.shared.endBackgroundTask(id)
            }
            return id
        }
        defer {
            if taskID != .invalid {
                Task { @MainActor in UIApplication.shared.endBackgroundTask(taskID) }
            }
        }
        await withTaskGroup(of: Void.self) { group in
            group.addTask { await self.woke(for: sampleType) }
            group.addTask { try? await Task.sleep(for: .seconds(20)) }
            _ = await group.next()
            group.cancelAll()
        }
    }

    /// 被系统叫醒（或应用开着时来了新数据）：
    /// - 睡眠/体能训练/心率预警 0 冷却立即精准推送；
    /// - 其余核心生理指标按各自类型独立 3 分钟冷却，只推送触发的那一类增量。
    private func woke(for sampleType: HKSampleType) async {
        guard enabled else { return }
        let now = Date()
        HealthStatus.woke(at: now)
        let urgent = HealthSync.isUrgent(sampleType)
        let typeID = sampleType.identifier
        if !urgent, let wait = Self.waitBeforeSync(lastRun: HealthStatus.lastTypeRun(for: typeID), now: now) {
            let req = BGAppRefreshTaskRequest(identifier: AppModel.bgTask)
            req.earliestBeginDate = now.addingTimeInterval(wait)
            try? BGTaskScheduler.shared.submit(req)
            return
        }
        guard let api = APIClient.saved() else { return }
        let targetKinds = HealthSync.kinds(for: sampleType)
        let pushed = (try? await HealthSync.shared.sync(api: api, onlyKinds: targetKinds.isEmpty ? nil : targetKinds)) ?? 0
        if pushed > 0 || HealthStatus.errors["推送"] == nil {
            HealthStatus.markTypeRan(for: typeID, at: now)
        }
    }

    /// 还要等多久才到下一轮；可以马上同步返回 nil。
    static func waitBeforeSync(lastRun: Date?, now: Date, minInterval: TimeInterval = HealthSync.minInterval) -> TimeInterval? {
        guard let lastRun else { return nil }
        let since = now.timeIntervalSince(lastRun)
        return since >= 0 && since < minInterval ? minInterval - since : nil
    }
}
