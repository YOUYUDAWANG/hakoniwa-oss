import Foundation
import HealthKit

/// 同一时刻只让手表端跑一轮健康增量直传，避免多个 observer 回调并发重推。
actor WatchHealthGate {
    static let shared = WatchHealthGate()
    private var running = false
    func enter() -> Bool {
        if running { return false }
        running = true
        return true
    }
    func leave() { running = false }
}

/// Apple Watch 端健康数据直传引擎（零 HKWorkoutSession、零锻炼圆环污染）：
/// - 佩戴手表时 watchOS HealthKit 处于解锁态，不受锁屏 iPhone 加密封锁影响；
/// - 核心高时效生理指标开启 watchOS 后台 `immediate` 交付，新样本产出后直接经 `WatchDirectClient` 推到箱庭 `/api/connectors/apple-health`；
/// - 使用与 iPhone 端完全一致的样本 UUID 与 JSON 协议，后端自动幂等去重。
final class WatchHealthSync: ObservableObject {
    static let shared = WatchHealthSync()

    /// 普通生理指标（心率/HRV/血氧等）同类型合并节流 3 分钟；睡眠/训练/心率预警 0 冷却立即直推。
    static let normalMinInterval: TimeInterval = 3 * 60
    /// 顺带拉齐低频步数/能量/环境音量的周期（5 分钟）
    static let piggybackSweepInterval: TimeInterval = 5 * 60

    /// 手表直传覆盖的 15 项核心生理与健康指标
    static let trackedKinds: [HealthKind] = [
        .sleep,
        .inBed,
        .workout,
        .alertHighHeartRate,
        .alertLowHeartRate,
        .alertIrregularRhythm,
        .heartRate,
        .hrv,
        .oxygen,
        .restingHeartRate,
        .respiratoryRate,
        .steps,
        .activeEnergy,
        .environmentalAudio,
    ]

    /// 走 `.immediate` 后台交付的核心生理类型（高时效，低频或不狂刷）
    static var immediateTypes: [HKSampleType] {
        [
            HKCategoryType(.sleepAnalysis),
            HKObjectType.workoutType(),
            HKCategoryType(.highHeartRateEvent),
            HKCategoryType(.lowHeartRateEvent),
            HKCategoryType(.irregularHeartRhythmEvent),
            HKQuantityType(.heartRate),
            HKQuantityType(.heartRateVariabilitySDNN),
            HKQuantityType(.oxygenSaturation),
            HKQuantityType(.restingHeartRate),
            HKQuantityType(.respiratoryRate),
        ]
    }

    /// 走 `.hourly` 后台交付（平时借其他同步顺带拉齐），避免走两步就透支 watchOS 后台唤醒配额
    static var hourlyTypes: [HKSampleType] {
        [
            HKQuantityType(.stepCount),
            HKQuantityType(.activeEnergyBurned),
            HKQuantityType(.environmentalAudioExposure),
        ]
    }

    static var uniqueSampleTypes: [HKSampleType] {
        var seen = Set<HKSampleType>()
        return trackedKinds.compactMap { k in
            let t = HealthKitMapper.sampleType(k)
            return seen.insert(t).inserted ? t : nil
        }
    }

    private let store = HKHealthStore()
    private let defaults = UserDefaults.standard
    private let queue = DispatchQueue(label: "org.hakoniwa.hibi.watch-health-bg")
    private var queries: [HKObserverQuery] = []
    private var started = false

    @Published private(set) var lastPushAt: Date?
    @Published private(set) var lastPushCount: Int = 0
    @Published private(set) var backgroundReady: Bool = false

    private init() {
        lastPushAt = defaults.object(forKey: "watch.health.lastPushAt") as? Date
        lastPushCount = defaults.integer(forKey: "watch.health.lastPushCount")
    }

    /// 申请手表端全部核心生理与健康读取权限，成功后立即登记后台交付并跑一次增量同步。
    func requestAuthorizationAndStart() async -> Bool {
        guard HKHealthStore.isHealthDataAvailable() else { return false }
        let readTypes = Set<HKObjectType>(Self.uniqueSampleTypes)
        do {
            try await store.requestAuthorization(toShare: [], read: readTypes)
            startBackgroundDelivery()
            _ = await syncKinds(Self.trackedKinds, force: true)
            return true
        } catch {
            return false
        }
    }

    /// 在 `WKApplicationDelegate.applicationDidFinishLaunching` 与授权后第一时间登记后台交付。
    func startBackgroundDelivery() {
        guard HKHealthStore.isHealthDataAvailable() else { return }
        queue.sync {
            for q in queries { store.stop(q) }
            queries = []
            started = true
        }

        let registrations: [(HKSampleType, HKUpdateFrequency)] =
            Self.immediateTypes.map { ($0, .immediate) } +
            Self.hourlyTypes.map { ($0, .hourly) }

        var newQueries: [HKObserverQuery] = []
        let group = DispatchGroup()
        var failed = 0

        for (sampleType, freq) in registrations {
            let query = HKObserverQuery(sampleType: sampleType, predicate: nil) { [weak self] _, completionHandler, error in
                guard error == nil, let self else {
                    completionHandler()
                    return
                }
                Task {
                    await self.handleObserverWake(for: sampleType)
                    completionHandler()
                }
            }
            store.execute(query)
            newQueries.append(query)

            group.enter()
            store.enableBackgroundDelivery(for: sampleType, frequency: freq) { ok, _ in
                self.queue.async {
                    if !ok { failed += 1 }
                    group.leave()
                }
            }
        }
        queue.sync {
            queries = newQueries
        }
        group.notify(queue: .main) {
            self.backgroundReady = (failed < registrations.count)
        }
    }

    /// 供凭据刚同步到手表、用户手动刷新或录音切段时触发的按需增量同步。
    func syncNow(force: Bool = false) async {
        _ = await syncKinds(Self.trackedKinds, force: force)
    }

    private func handleObserverWake(for sampleType: HKSampleType) async {
        let urgent = HealthKitMapper.isUrgent(sampleType)
        let targetKinds = HealthKitMapper.kinds(for: sampleType, among: Self.trackedKinds)
        guard !targetKinds.isEmpty else { return }

        // 限制后台单次唤醒最长 15 秒，确保 completionHandler 绝不超时漏调
        await withTaskGroup(of: Void.self) { group in
            group.addTask {
                var kindsToSync = targetKinds
                // 若距上次全核心扫已超 5 分钟，顺带把步数/能量/环境音量也一起带走
                let lastSweep = self.defaults.double(forKey: "watch.health.lastSweepAt")
                if Date().timeIntervalSince1970 - lastSweep >= Self.piggybackSweepInterval {
                    kindsToSync = Self.trackedKinds
                }
                _ = await self.syncKinds(kindsToSync, force: urgent)
            }
            group.addTask { try? await Task.sleep(for: .seconds(15)) }
            _ = await group.next()
            group.cancelAll()
        }
    }

    @discardableResult
    func syncKinds(_ kinds: [HealthKind], force: Bool) async -> Int {
        guard HKHealthStore.isHealthDataAvailable() else { return 0 }
        let directReady = await MainActor.run { WatchDirectClient.shared.isHealthDirectConfigured }
        guard directReady else { return 0 }
        guard await WatchHealthGate.shared.enter() else { return 0 }
        let pushedTotal = await performSyncKinds(kinds, force: force)
        await WatchHealthGate.shared.leave()
        return pushedTotal
    }

    private func performSyncKinds(_ kinds: [HealthKind], force: Bool) async -> Int {

        let now = Date()
        var pushedTotal = 0
        var shouldRefreshHub = false

        for kind in kinds {
            if !force, !kind.isUrgentDelivery, Self.isInCooldown(kind: kind, now: now, defaults: defaults) {
                continue
            }
            let type = HealthKitMapper.sampleType(kind)
            var keepPaging = true
            while keepPaging {
                let fetched: ([HKSample], [HKDeletedObject], HKQueryAnchor?)
                do {
                    fetched = try await fetchPage(kind: kind, type: type, anchor: loadAnchor(kind))
                } catch {
                    break
                }
                let (samples, deleted, newAnchor) = fetched
                let pts = samples.compactMap { HealthKitMapper.point(kind, $0) }
                // watchOS 本地仅缓存近 ~7 天样本，过期淘汰会出现在 deletedObjects 中；
                // 因此手表端绝不向服务端发送墓碑删除，真实删除同步仅由持有全量历史库的 iPhone 端负责。
                if !pts.isEmpty {
                    let body = HealthBody(
                        metrics: pts.map { HealthPayload.metric($0) },
                        deleted: nil
                    )
                    let ok = await WatchDirectClient.shared.pushHealthMetrics(body)
                    guard ok else {
                        // 网络不通或服务异常：不挪锚点，整轮立刻停下等下次重来
                        return pushedTotal
                    }
                    pushedTotal += pts.count
                    if kind == .heartRate || kind == .hrv || kind == .steps {
                        shouldRefreshHub = true
                    }
                }
                if let newAnchor {
                    saveAnchor(newAnchor, kind)
                }
                markSynced(kind: kind, at: now)
                keepPaging = (samples.count + deleted.count) >= Self.pageSize
            }
        }

        if kinds.count >= Self.trackedKinds.count {
            defaults.set(now.timeIntervalSince1970, forKey: "watch.health.lastSweepAt")
        }
        if pushedTotal > 0 {
            defaults.set(now, forKey: "watch.health.lastPushAt")
            defaults.set(pushedTotal, forKey: "watch.health.lastPushCount")
            await MainActor.run {
                self.lastPushAt = now
                self.lastPushCount = pushedTotal
            }
        }
        if shouldRefreshHub {
            await MainActor.run {
                Task {
                    await WatchSensorHub.shared.refreshAll()
                    WatchRecorder.shared.pushSensorSnapshotToPhone(force: false)
                }
            }
        }
        return pushedTotal
    }

    static func isInCooldown(kind: HealthKind, now: Date, defaults: UserDefaults, minInterval: TimeInterval = normalMinInterval) -> Bool {
        let last = defaults.double(forKey: cooldownKey(kind))
        guard last > 0 else { return false }
        let delta = now.timeIntervalSince1970 - last
        return delta >= 0 && delta < minInterval
    }

    private func markSynced(kind: HealthKind, at date: Date) {
        defaults.set(date.timeIntervalSince1970, forKey: Self.cooldownKey(kind))
    }

    private static func cooldownKey(_ kind: HealthKind) -> String {
        "watch.health.lastKindAt." + kind.rawValue
    }

    private static let pageSize = 200

    /// 手表首次同步只拉最近 24 小时（睡眠拉 48 小时），更早的历史由 iPhone 端补齐，保护手表续航与流量。
    private func initialStartDate(for kind: HealthKind) -> Date {
        let key = "watch.health.since"
        let base: Date
        if let saved = defaults.object(forKey: key) as? Date {
            base = saved
        } else {
            base = Date().addingTimeInterval(-24 * 3600)
            defaults.set(base, forKey: key)
        }
        if kind == .sleep || kind == .inBed {
            return min(base, Date().addingTimeInterval(-48 * 3600))
        }
        return base
    }

    private func fetchPage(kind: HealthKind, type: HKSampleType, anchor: HKQueryAnchor?) async throws -> ([HKSample], [HKDeletedObject], HKQueryAnchor?) {
        let pred = HKQuery.predicateForSamples(withStart: initialStartDate(for: kind), end: nil)
        return try await withCheckedThrowingContinuation { cont in
            let q = HKAnchoredObjectQuery(type: type, predicate: pred, anchor: anchor, limit: Self.pageSize) { _, added, deleted, newAnchor, error in
                if let error {
                    cont.resume(throwing: error)
                } else {
                    cont.resume(returning: (added ?? [], deleted ?? [], newAnchor))
                }
            }
            store.execute(q)
        }
    }

    private static func anchorKey(_ kind: HealthKind) -> String {
        "watch.health.anchor.v1." + kind.rawValue
    }

    private func loadAnchor(_ kind: HealthKind) -> HKQueryAnchor? {
        guard let d = defaults.data(forKey: Self.anchorKey(kind)) else { return nil }
        return try? NSKeyedUnarchiver.unarchivedObject(ofClass: HKQueryAnchor.self, from: d)
    }

    private func saveAnchor(_ anchor: HKQueryAnchor, _ kind: HealthKind) {
        if let d = try? NSKeyedArchiver.archivedData(withRootObject: anchor, requiringSecureCoding: true) {
            defaults.set(d, forKey: Self.anchorKey(kind))
        }
    }
}
