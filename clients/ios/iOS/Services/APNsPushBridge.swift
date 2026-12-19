import Foundation
import UIKit
#if canImport(ActivityKit)
import ActivityKit
#endif

/// Apple APNs 远程推送与 ActivityKit 远程灵动岛 token 注册桥（付费开发者账号）。
/// - 自动从签名描述文件 `embedded.mobileprovision` 识别真实 `aps-environment`，避免本地 Release 装机时 sandbox/production 错配；
/// - 同时监听远程 `push-to-start` 唤起的新灵动岛实例，第一时间回传 `live_activity` 更新令牌，并在活动结束时通知后端失活旧令牌。
@MainActor
final class APNsPushBridge {
    static let shared = APNsPushBridge()
    private static let installIdKey = "apns.installationId.v1"
    private static let cachedDeviceTokenKey = "apns.cachedDeviceToken.v1"
    private static let cachedLiveStartTokenKey = "apns.cachedLiveStartToken.v1"
    private static let uploadedDigestKey = "apns.uploadedDigest.v1"

    private var pushToStartTask: Task<Void, Never>?
    private var incomingActivitiesTask: Task<Void, Never>?
    private var activityTokenTasks: [String: Task<Void, Never>] = [:]
    private var activityStateTasks: [String: Task<Void, Never>] = [:]

    private init() {}

    var installationID: String {
        if let existing = UserDefaults.standard.string(forKey: Self.installIdKey), !existing.isEmpty {
            return existing
        }
        let fresh = "ios-" + UUID().uuidString.prefix(12).lowercased()
        UserDefaults.standard.set(fresh, forKey: Self.installIdKey)
        return fresh
    }

    /// 运行时读取描述文件里的真实 `aps-environment`（development → sandbox，production → production），
    /// 彻底消除 Xcode 本地 Release 签发（含 development 权限）被误报为 production 导致 APNs 400 BadDeviceToken 的隐患。
    static func detectAPNsEnvironment(mobileProvisionData: Data? = nil) -> String {
        let rawData: Data? = {
            if let mobileProvisionData { return mobileProvisionData }
            guard let url = Bundle.main.url(forResource: "embedded", withExtension: "mobileprovision") else {
                return nil
            }
            return try? Data(contentsOf: url)
        }()
        if let data = rawData,
           let ascii = String(data: data, encoding: .isoLatin1),
           let start = ascii.range(of: "<?xml"),
           let end = ascii.range(of: "</plist>"),
           start.lowerBound < end.upperBound {
            let plistStr = String(ascii[start.lowerBound..<end.upperBound])
            if let plistData = plistStr.data(using: .utf8),
               let plist = try? PropertyListSerialization.propertyList(from: plistData, format: nil) as? [String: Any],
               let ents = plist["Entitlements"] as? [String: Any],
               let env = (ents["aps-environment"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
                if env == "development" { return "sandbox" }
                if env == "production" { return "production" }
            }
        }
        #if DEBUG
        return "sandbox"
        #else
        return "production"
        #endif
    }

    /// 仅真机允许向 APNs 与服务端登记推送令牌；模拟器一律早退，避免假设备混入生产库引发双发。
    static var isPushRegistrationEnabled: Bool {
        #if targetEnvironment(simulator)
        return false
        #else
        return true
        #endif
    }

    var apnsEnvironment: String {
        Self.detectAPNsEnvironment()
    }

    func registerRemoteNotifications() {
        #if targetEnvironment(simulator)
        return
        #else
        UIApplication.shared.registerForRemoteNotifications()
        observeLiveActivityPushToStartToken()
        observeIncomingLiveActivities()
        Task { await retryCachedTokensIfNeeded() }
        #endif
    }

    /// 回到前台时若上次上报失败（断网/服务端重启）自动补传，并顺手重向系统刷新一次令牌。
    func refreshOnActive() {
        #if targetEnvironment(simulator)
        return
        #else
        UIApplication.shared.registerForRemoteNotifications()
        observeLiveActivityPushToStartToken()
        observeIncomingLiveActivities()
        Task { await retryCachedTokensIfNeeded() }
        #endif
    }

    func didRegisterDeviceToken(_ tokenData: Data) {
        #if targetEnvironment(simulator)
        return
        #else
        let hex = tokenData.map { String(format: "%02x", $0) }.joined()
        guard hex.count >= 16 else { return }
        UserDefaults.standard.set(hex, forKey: Self.cachedDeviceTokenKey)
        Task { await uploadToken(hex, kind: "device", activityID: "") }
        #endif
    }

    #if canImport(ActivityKit)
    func observeLiveActivityPushToStartToken() {
        guard pushToStartTask == nil else { return }
        pushToStartTask = Task { [weak self] in
            for await data in Activity<HakoniwaCaptureAttributes>.pushToStartTokenUpdates {
                guard let self else { return }
                let hex = data.map { String(format: "%02x", $0) }.joined()
                if hex.count >= 16 {
                    UserDefaults.standard.set(hex, forKey: Self.cachedLiveStartTokenKey)
                    await self.uploadToken(hex, kind: "live_start", activityID: "")
                }
            }
        }
    }

    /// 监听所有本地及远程 push-to-start 拉起的灵动岛活动，第一时间上传它们的单活动更新令牌，结束后自动注销。
    func observeIncomingLiveActivities() {
        let keepID = LiveActivityController.shared.pruneDuplicateActivities()
        for act in Activity<HakoniwaCaptureAttributes>.activities where keepID == nil || act.id == keepID {
            observeActivityToken(act)
        }
        guard incomingActivitiesTask == nil else { return }
        incomingActivitiesTask = Task { [weak self] in
            for await act in Activity<HakoniwaCaptureAttributes>.activityUpdates {
                guard let self else { return }
                LiveActivityController.shared.pruneDuplicateActivities(keeping: act.id)
                self.observeActivityToken(act)
            }
        }
    }

    func observeActivityToken(_ activity: Activity<HakoniwaCaptureAttributes>) {
        let aid = activity.id
        // 已过期/已结束的僵尸活动绝不再把失效令牌重新上报给后端（避免 410 ExpiredToken 复活覆盖）
        if activity.activityState == .active, let existingToken = activity.pushToken {
            let hex = existingToken.map { String(format: "%02x", $0) }.joined()
            if hex.count >= 16 {
                Task { await self.uploadToken(hex, kind: "live_activity", activityID: aid) }
            }
        }
        if activityTokenTasks[aid] == nil {
            activityTokenTasks[aid] = Task { [weak self] in
                for await data in activity.pushTokenUpdates {
                    guard let self else { return }
                    guard activity.activityState == .active else { continue }
                    let hex = data.map { String(format: "%02x", $0) }.joined()
                    if hex.count >= 16 {
                        await self.uploadToken(hex, kind: "live_activity", activityID: aid)
                    }
                }
            }
        }
        if activityStateTasks[aid] == nil {
            activityStateTasks[aid] = Task { [weak self] in
                for await state in activity.activityStateUpdates {
                    guard let self else { return }
                    if state == .ended || state == .dismissed {
                        self.activityTokenTasks.removeValue(forKey: aid)?.cancel()
                        self.activityStateTasks.removeValue(forKey: aid)?.cancel()
                        await self.deactivateActivityEndpoint(activityID: aid)
                        break
                    }
                }
            }
        }
    }
    #else
    func observeLiveActivityPushToStartToken() {}
    func observeIncomingLiveActivities() {}
    #endif

    private func deactivateActivityEndpoint(activityID: String) async {
        guard let api = APIClient.saved(), !activityID.isEmpty else { return }
        let encInst = installationID.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? installationID
        let encAct = activityID.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? activityID
        _ = try? await api.delete("api/life/push/endpoints/\(encInst)?activity_id=\(encAct)")
        let uploadedKey = "\(Self.uploadedDigestKey).live_activity.\(activityID)"
        UserDefaults.standard.removeObject(forKey: uploadedKey)
    }

    private func retryCachedTokensIfNeeded() async {
        let ud = UserDefaults.standard
        if let dev = ud.string(forKey: Self.cachedDeviceTokenKey), dev.count >= 16 {
            await uploadToken(dev, kind: "device", activityID: "")
        }
        if let la = ud.string(forKey: Self.cachedLiveStartTokenKey), la.count >= 16 {
            await uploadToken(la, kind: "live_start", activityID: "")
        }
    }

    private func uploadToken(_ hexToken: String, kind: String, activityID: String) async {
        #if targetEnvironment(simulator)
        return
        #else
        guard let api = APIClient.saved() else { return }
        let sig = "\(installationID)|\(kind)|\(activityID)|\(apnsEnvironment)|\(hexToken)"
        let ud = UserDefaults.standard
        let uploadedKey = "\(Self.uploadedDigestKey).\(kind).\(activityID)"
        if ud.string(forKey: uploadedKey) == sig { return }
        struct RegisterBody: Encodable {
            let installation_id: String
            let token: String
            let token_kind: String
            let device_kind: String
            let environment: String
            let activity_id: String
        }
        let body = RegisterBody(
            installation_id: installationID,
            token: hexToken,
            token_kind: kind,
            device_kind: "ios",
            environment: apnsEnvironment,
            activity_id: activityID
        )
        struct RegisterResponse: Decodable {
            let live_state: ServerLiveActivityState?
        }
        if let data = try? await api.post("api/life/push/endpoints", body) {
            ud.set(sig, forKey: uploadedKey)
            if kind == "live_activity",
               let parsed = try? JSONDecoder().decode(RegisterResponse.self, from: data),
               let liveState = parsed.live_state {
                LiveActivityController.shared.applyServerLiveState(liveState)
            }
        }
        #endif
    }
}
