import Foundation
import HealthKit

/// 读 Apple 健康，按锚点增量推给「箱庭」的 apple-health 接口。读哪些项目见 HealthKind（54 类）。
final class HealthSync {
    /// 界面那边和后台叫醒用同一个，免得两边各记各的进度
    static let shared = HealthSync()
    /// 2026-12-03 用户决定提速：同类型普通指标后台冷却缩到 3 分钟；睡眠/体能训练/心率异常预警 0 冷却立即推。
    static let minInterval: TimeInterval = 3 * 60

    private let store = HKHealthStore()
    private let defaults = UserDefaults.standard

    static var available: Bool { HKHealthStore.isHealthDataAvailable() }

    static let types: [(HealthKind, HKSampleType)] = HealthKind.allCases.map { ($0, sampleType($0)) }

    /// 去重后的样本类型集合（sleep 与 inBed 共用 sleepAnalysis，向系统申请授权或注册监听时只需一份）
    static var uniqueSampleTypes: [HKSampleType] {
        var seen = Set<HKSampleType>()
        return types.compactMap { (_, t) in seen.insert(t).inserted ? t : nil }
    }

    static func sampleType(_ kind: HealthKind) -> HKSampleType { HealthKitMapper.sampleType(kind) }
    static func hkUnit(_ kind: HealthKind) -> HKUnit? { HealthKitMapper.hkUnit(kind) }
    static func isPercentKind(_ kind: HealthKind) -> Bool { HealthKitMapper.isPercentKind(kind) }
    static func point(_ kind: HealthKind, _ s: HKSample) -> HealthPoint? { HealthKitMapper.point(kind, s) }
    static func sleepStageName(_ raw: Int) -> String { HealthKitMapper.sleepStageName(raw) }
    static func valenceName(_ v: Double) -> String { HealthKitMapper.valenceName(v) }
    static func workoutName(_ t: HKWorkoutActivityType) -> String { HealthKitMapper.workoutName(t) }
    static func kinds(for sampleType: HKSampleType) -> [HealthKind] { HealthKitMapper.kinds(for: sampleType) }
    static func isUrgent(_ sampleType: HKSampleType) -> Bool { HealthKitMapper.isUrgent(sampleType) }

    func requestAuth() async throws {
        do {
            try await store.requestAuthorization(toShare: [], read: Set(Self.uniqueSampleTypes))
            HealthStatus.auth(nil)
        } catch {
            HealthStatus.auth(error)      // 授权页没弹出来的原因要留下，不然只看得到「新种类一直没数据」
            throw error
        }
    }

    /// 第一次同步从 7 天前开始，免得把好几年的心率一次全推上去
    private var since: Date {
        if let d = defaults.object(forKey: "health.since") as? Date { return d }
        let d = Date().addingTimeInterval(-7 * 86400)
        defaults.set(d, forKey: "health.since")
        return d
    }

    /// 后台 `immediate` 投递核心生理 11 类：睡眠/卧床、体能训练、3 项心率异常预警、心率、静息心率、HRV、血氧、呼吸频率、环境音量；
    /// 后台唤醒按触发类型精准增量推送（不再全扫 54 类），既快又不透支 iOS 后台配额；其余低频指标在前台或充电+Wi-Fi 窗口全量同步。
    static var backgroundImmediateTypes: [HKSampleType] {
        [
            HKCategoryType(.sleepAnalysis),
            HKObjectType.workoutType(),
            HKCategoryType(.highHeartRateEvent),
            HKCategoryType(.lowHeartRateEvent),
            HKCategoryType(.irregularHeartRhythmEvent),
            HKQuantityType(.heartRate),
            HKQuantityType(.restingHeartRate),
            HKQuantityType(.heartRateVariabilitySDNN),
            HKQuantityType(.oxygenSaturation),
            HKQuantityType(.respiratoryRate),
            HKQuantityType(.environmentalAudioExposure),
        ]
    }

    /// 返回这次推上去的样本数。支持按 `onlyKinds` 精准增量同步（后台唤醒时只推有新样本的那几类，毫秒～1 秒收工）。
    func sync(api: APIClient, onlyKinds: [HealthKind]? = nil) async throws -> Int {
        guard await HealthGate.shared.enter() else { return 0 }
        let targetItems: [(HealthKind, HKSampleType)] = {
            guard let onlyKinds, !onlyKinds.isEmpty else { return Self.types }
            return onlyKinds.map { ($0, Self.sampleType($0)) }
        }()
        var errors: [String: String] = onlyKinds == nil ? [:] : HealthStatus.errors
        errors.removeValue(forKey: "推送")
        do {
            let total = try await Self.syncEach(targetItems,
                nextPage: { item in
                    let (kind, type) = item
                    let (samples, deleted, anchor) = try await self.fetch(kind, type, anchor: self.loadAnchor(kind))
                    let pts = samples.compactMap { Self.point(kind, $0) }
                    let delIDs = deleted.map { $0.uuid.uuidString }
                    return (pts, delIDs, { if let anchor { self.saveAnchor(anchor, kind) } }, (samples.count + deleted.count) >= Self.pageSize)
                },
                push: { points, deletedIDs in
                    let body = HealthBody(metrics: points.map { HealthPayload.metric($0) }, deleted: deletedIDs.isEmpty ? nil : deletedIDs)
                    try await api.post("api/connectors/apple-health", body)
                },
                fetchFailed: { item, error in errors[item.0.rawValue] = error.localizedDescription })
            for (kind, _) in targetItems where errors[kind.rawValue] == nil {
                errors.removeValue(forKey: kind.rawValue)
            }
            if onlyKinds == nil || total > 0 {
                HealthStatus.ran(pushed: total, errors: errors)
            }
            await HealthGate.shared.leave()
            return total
        } catch {
            errors["推送"] = error.localizedDescription
            HealthStatus.failed(errors: errors)
            await HealthGate.shared.leave()
            throw error
        }
    }

    /// 一类一类地查、推（含 deletedObjects 墓碑同步）。某一类查不出来记下原因继续下一类；推不上去整轮停下，下次从原处重来。
    static func syncEach<K>(_ kinds: [K],
                            nextPage: (K) async throws -> (points: [HealthPoint], deleted: [String], commit: () -> Void, more: Bool),
                            push: ([HealthPoint], [String]) async throws -> Void,
                            fetchFailed: (K, Error) -> Void) async throws -> Int {
        var total = 0
        for kind in kinds {
            while true {
                let page: (points: [HealthPoint], deleted: [String], commit: () -> Void, more: Bool)
                do { page = try await nextPage(kind) } catch {
                    fetchFailed(kind, error)
                    break
                }
                if !page.points.isEmpty || !page.deleted.isEmpty {
                    try await push(page.points, page.deleted)
                    total += page.points.count + page.deleted.count
                }
                page.commit()      // 推成功才挪进度
                if !page.more { break }
            }
        }
        return total
    }

    private static let pageSize = 500

    private func fetch(_ kind: HealthKind, _ type: HKSampleType, anchor: HKQueryAnchor?) async throws -> ([HKSample], [HKDeletedObject], HKQueryAnchor?) {
        let start = (kind == .sleep || kind == .inBed) ? min(since, Date().addingTimeInterval(-14 * 86400)) : since
        let pred = HKQuery.predicateForSamples(withStart: start, end: nil)
        return try await withCheckedThrowingContinuation { cont in
            let q = HKAnchoredObjectQuery(type: type, predicate: pred, anchor: anchor, limit: Self.pageSize) { _, added, deleted, newAnchor, error in
                if let error { cont.resume(throwing: error) } else { cont.resume(returning: (added ?? [], deleted ?? [], newAnchor)) }
            }
            store.execute(q)
        }
    }

    static func anchorKey(_ k: HealthKind) -> String {
        // v2：睡眠段新增起止真时刻（sleep_window），重新扫一遍近 14 天把历史段备注补齐（样本 ID 不变，服务端只补备注不重复算）
        return k == .sleep ? "health.anchor.v2.sleep_analysis" : "health.anchor." + k.rawValue
    }

    private func loadAnchor(_ k: HealthKind) -> HKQueryAnchor? {
        guard let d = defaults.data(forKey: Self.anchorKey(k)) else { return nil }
        return try? NSKeyedUnarchiver.unarchivedObject(ofClass: HKQueryAnchor.self, from: d)
    }

    private func saveAnchor(_ a: HKQueryAnchor, _ k: HealthKind) {
        if let d = try? NSKeyedArchiver.archivedData(withRootObject: a, requiringSecureCoding: true) {
            defaults.set(d, forKey: Self.anchorKey(k))
        }
    }
}
