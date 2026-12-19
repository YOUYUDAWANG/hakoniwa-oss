import Foundation
import UIKit
import UserNotifications

struct NotificationActionPayload: Sendable, Equatable {
    let actionID: String
    let userText: String?
    let notificationID: String
    let decisionID: String?
    let chatThreadID: Int?
    let t3ThreadID: String?
    let t3EnvID: String?
    let t3RequestID: String?
    let t3Event: String?
    let urlString: String?
    var t3RequestVersion: String? = nil

    /// 一次手势只产生一个命令；旧通知没有完整题目凭据时回到工坊，不再补发。
    @MainActor
    func t3Submission() throws -> (path: String, body: [String: String]) {
        let changed = LifeFailure.http(409, "请打开工坊核对当前问题。")
        guard let tid = t3ThreadID, !tid.isEmpty, let env = t3EnvID, !env.isEmpty else { throw changed }
        let path = "api/t3/threads/\(T3WorkbenchURLBuilder.encodeSegment(tid))"
        var body = ["environment_id": env]
        if actionID == ActionableNotificationManager.t3ReplyAction {
            let text = (userText ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            guard !text.isEmpty else { throw changed }
            if t3Event == "completed" || t3Event == "failed" {
                guard t3RequestID == nil, t3RequestVersion == nil else { throw changed }
                return (path + "/send", ["message": text, "mode": "auto", "environment_id": env])
            }
            body["feedback"] = text
        } else if actionID == ActionableNotificationManager.t3ApproveAction {
            body["decision"] = "accept"
        } else if actionID == ActionableNotificationManager.t3DeclineAction {
            body["decision"] = "decline"
        } else { throw changed }
        guard t3Event == "waiting", let rid = t3RequestID, !rid.isEmpty,
              let version = t3RequestVersion, !version.isEmpty else { throw changed }
        body["request_id"] = rid
        body["request_version"] = version
        return (path + "/respond", body)
    }
}

/// 跨端系统通知（2026-12-01 升级，ref）：
/// - 充分利用 iOS 原生 `UNNotificationCategory`、`UNTextInputNotificationAction` 与 `.authenticationRequired`（Face ID 鉴权），
///   在通知栏/锁屏即可直接回复虹夏、审批/答复 T3 工坊、采纳/稍后/跳过待定提案，无需每次切进 App；
/// - 录音/采集相关字眼继续严格隐蔽（ref），手表守护通知绝不出现录音/采集字样；
/// - 前台时默认静默，仅工坊待拍板和测试推送显示横幅。
@MainActor
final class ActionableNotificationManager: NSObject, UNUserNotificationCenterDelegate {
    static let shared = ActionableNotificationManager()

    // MARK: - 分类 ID（与后端 apns.INTERACTIVE_CATEGORIES 严格一一对应）
    static let chatCategory = "HAKONIWA_CHAT"
    static let decideCategory = "HAKONIWA_DECIDE"
    static let inquireCategory = "HAKONIWA_INQUIRE"
    static let t3ApproveCategory = "HAKONIWA_T3_APPROVE"
    static let t3ReplyCategory = "HAKONIWA_T3_REPLY"
    static let watchGuardCategory = "HAKONIWA_WATCH_GUARD"

    // MARK: - 动作 ID
    static let openAction = "HAKONIWA_OPEN"
    static let chatReplyAction = "HAKONIWA_CHAT_REPLY"
    static let acceptAction = "HAKONIWA_DECIDE_ACCEPT"
    static let deferAction = "HAKONIWA_DEFER"
    static let rejectAction = "HAKONIWA_DECIDE_REJECT"
    static let inquireReplyAction = "HAKONIWA_INQUIRE_REPLY"
    static let t3ApproveAction = "HAKONIWA_T3_APPROVE_ACTION"
    static let t3DeclineAction = "HAKONIWA_T3_DECLINE_ACTION"
    static let t3ReplyAction = "HAKONIWA_T3_REPLY_ACTION"
    static let t3SettleAction = "HAKONIWA_T3_SETTLE_ACTION"
    static let resumeWatchAction = "HAKONIWA_RESUME_WATCH"

    static let decideTitle = "箱庭"
    static let decideBody = "有件事等你进来看看。"
    static let openActionTitle = "打开查看"
    static let acceptActionTitle = "采纳执行"
    static let deferActionTitle = "稍后"
    static let rejectActionTitle = "跳过"

    static let watchGuardTitle = "箱庭"
    static let resumeWatchTitle = "接上"

    /// 手表停摆时的锁屏提示句：不写「录音」「采集」，也不提积压或待传数量。
    static func watchGuardReason(pausedByLowBattery: Bool) -> String {
        pausedByLowBattery
            ? "手表电量低，先停了；充到 30% 会自己接上。"
            : "手表那边停了，点一下接上。"
    }

    private static let lastWatchAlertAtKey = "hibi.lastWatchGuardAlertAt"

    var onOpenDecision: ((String) -> Void)?
    var onDeferDecision: ((String) -> Void)?
    var onResumeWatch: (() -> Void)?
    var onOpenURL: ((URL) -> Void)?
    var onNotificationAction: ((NotificationActionPayload) async -> Bool)?

    private override init() {
        super.init()
    }

    /// 供注册与单元测试共用的全量 iOS 原生通知交互分类集合。
    static func buildNotificationCategories() -> Set<UNNotificationCategory> {
        let openAct = UNNotificationAction(identifier: Self.openAction, title: Self.openActionTitle, options: [.foreground])

        // 1) 虹夏对话：锁屏/通知栏直接打字回复（Face ID 鉴权）
        let chatReply = UNTextInputNotificationAction(
            identifier: Self.chatReplyAction,
            title: "回复",
            options: [.authenticationRequired],
            textInputButtonTitle: "发送",
            textInputPlaceholder: "回一句给虹夏…"
        )
        let openChat = UNNotificationAction(identifier: Self.openAction, title: "打开对话", options: [.foreground])
        let chatCat = UNNotificationCategory(
            identifier: Self.chatCategory,
            actions: [chatReply, openChat],
            intentIdentifiers: [],
            options: []
        )

        // 2) 待定提案：Face ID 鉴权后台直接采纳 / 稍后 / 跳过
        let acceptAct = UNNotificationAction(identifier: Self.acceptAction, title: Self.acceptActionTitle, options: [.authenticationRequired])
        let deferAct = UNNotificationAction(identifier: Self.deferAction, title: Self.deferActionTitle, options: [.authenticationRequired])
        let rejectAct = UNNotificationAction(identifier: Self.rejectAction, title: Self.rejectActionTitle, options: [.authenticationRequired, .destructive])
        let decideCat = UNNotificationCategory(
            identifier: Self.decideCategory,
            actions: [acceptAct, deferAct, rejectAct],
            intentIdentifiers: [],
            options: []
        )

        // 3) 开放提问（叩问）：Face ID 鉴权直接文字答复或稍后
        let inquireReply = UNTextInputNotificationAction(
            identifier: Self.inquireReplyAction,
            title: "直接答复",
            options: [.authenticationRequired],
            textInputButtonTitle: "发送",
            textInputPlaceholder: "写一句你的决定…"
        )
        let inquireCat = UNNotificationCategory(
            identifier: Self.inquireCategory,
            actions: [inquireReply, deferAct, openAct],
            intentIdentifiers: [],
            options: []
        )

        // 4) 审批只走明确决策；普通文字不是批准或拒绝。
        let t3Approve = UNNotificationAction(identifier: Self.t3ApproveAction, title: "同意继续", options: [.authenticationRequired])
        let t3Decline = UNNotificationAction(identifier: Self.t3DeclineAction, title: "拒绝", options: [.authenticationRequired, .destructive])
        let t3ApproveCat = UNNotificationCategory(
            identifier: Self.t3ApproveCategory,
            actions: [t3Approve, openAct, t3Decline],
            intentIdentifiers: [],
            options: []
        )

        // 5) T3 工坊提问 / 完成 / 出错：直接回复指令或一键标记收尾
        let t3Reply = UNTextInputNotificationAction(
            identifier: Self.t3ReplyAction,
            title: "回复工坊",
            options: [.authenticationRequired],
            textInputButtonTitle: "发送",
            textInputPlaceholder: "发一句指示给工坊…"
        )
        let t3Settle = UNNotificationAction(identifier: Self.t3SettleAction, title: "标记收尾", options: [.authenticationRequired])
        let t3ReplyCat = UNNotificationCategory(
            identifier: Self.t3ReplyCategory,
            actions: [t3Reply, t3Settle],
            intentIdentifiers: [],
            options: []
        )

        // 6) 手表守护（隐蔽文案）
        let resumeWatch = UNNotificationAction(identifier: Self.resumeWatchAction, title: Self.resumeWatchTitle, options: [])
        let guardCat = UNNotificationCategory(
            identifier: Self.watchGuardCategory,
            actions: [resumeWatch],
            intentIdentifiers: [],
            options: []
        )

        return [chatCat, decideCat, inquireCat, t3ApproveCat, t3ReplyCat, guardCat]
    }

    func registerCategoriesAndRequestAuth() {
        let center = UNUserNotificationCenter.current()
        center.delegate = self
        center.setNotificationCategories(Self.buildNotificationCategories())
        center.requestAuthorization(options: [.alert, .sound, .badge]) { _, _ in }
    }

    /// 跨端同步撤回：每次刷新待定列表或收到静默后台同步时，把已经不在待定列表里的旧通知从通知中心撤掉，并同步角标。
    func reconcileDeliveredNotifications(activeDecisionIDs: Set<String>, totalPendingCount: Int) {
        let center = UNUserNotificationCenter.current()
        let clampedCount = max(0, totalPendingCount)
        Task {
            try? await center.setBadgeCount(clampedCount)
            let delivered = await center.deliveredNotifications()
            var staleIDs: [String] = []
            for note in delivered {
                let id = note.request.identifier
                let info = note.request.content.userInfo
                if let decID = info["decision_id"] as? String {
                    if !activeDecisionIDs.contains(decID) {
                        staleIDs.append(id)
                    }
                    continue
                }
                if id.hasPrefix("decide-") {
                    let decID = String(id.dropFirst("decide-".count))
                    if !activeDecisionIDs.contains(decID) {
                        staleIDs.append(id)
                    }
                    continue
                }
                if clampedCount == 0,
                   let tpl = info["template"] as? String,
                   tpl == "decision" || tpl == "event" {
                    staleIDs.append(id)
                }
            }
            if !staleIDs.isEmpty {
                center.removeDeliveredNotifications(withIdentifiers: staleIDs)
            }
        }
    }

    /// 手表停摆时发一条温和提醒（30 分钟节流不打扰）。
    func notifyWatchNeedsAttention(reason: String, now: Date = Date()) {
        let last = UserDefaults.standard.double(forKey: Self.lastWatchAlertAtKey)
        if last > 0, now.timeIntervalSince1970 - last < 30 * 60 { return }
        UserDefaults.standard.set(now.timeIntervalSince1970, forKey: Self.lastWatchAlertAtKey)

        let content = UNMutableNotificationContent()
        content.title = Self.watchGuardTitle
        content.body = reason
        content.sound = .default
        content.categoryIdentifier = Self.watchGuardCategory

        let req = UNNotificationRequest(identifier: "watch-guard-\(Int(now.timeIntervalSince1970))", content: content, trigger: nil)
        UNUserNotificationCenter.current().add(req)
    }

    /// 地理围栏或后台动作失败回执的温和本地提醒。
    func notifyGentleReminder(id: String, title: String, body: String, url: String? = nil) {
        let content = UNMutableNotificationContent()
        content.title = title
        content.body = body
        content.sound = .default
        if let url, !url.isEmpty {
            content.userInfo = ["url": url]
        }
        let req = UNNotificationRequest(identifier: id, content: content, trigger: nil)
        UNUserNotificationCenter.current().add(req)
    }

    nonisolated static func parseIntField(_ raw: Any?) -> Int? {
        if let v = raw as? Int { return v }
        if let n = raw as? NSNumber { return n.intValue }
        if let s = raw as? String { return Int(s.trimmingCharacters(in: .whitespacesAndNewlines)) }
        return nil
    }

    nonisolated static func parseStringField(_ raw: Any?) -> String? {
        if let s = raw as? String {
            let clean = s.trimmingCharacters(in: .whitespacesAndNewlines)
            return clean.isEmpty ? nil : clean
        }
        if let n = raw as? NSNumber { return n.stringValue }
        return nil
    }

    // MARK: - UNUserNotificationCenterDelegate
    // 注意：UIKit 在通知 completionHandler 内会调用 _updateSnapshotAndStateRestorationWithAction:windowScene:，
    // 严格要求必须在主线程回调；切勿使用 nonisolated async 委托包装。

    /// 前台时默认静默，仅测试推送和工坊待拍板展示横幅以免漏掉关键等待。
    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification,
        withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        let tpl = (notification.request.content.userInfo["template"] as? String) ?? ""
        let opts: UNNotificationPresentationOptions = (tpl == "test" || tpl == "t3_waiting") ? [.banner, .sound] : []
        if Thread.isMainThread {
            completionHandler(opts)
        } else {
            DispatchQueue.main.async {
                completionHandler(opts)
            }
        }
    }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse,
        withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        let info = response.notification.request.content.userInfo
        let userText = (response as? UNTextInputNotificationResponse)?.userText
        let payload = NotificationActionPayload(
            actionID: response.actionIdentifier,
            userText: userText,
            notificationID: response.notification.request.identifier,
            decisionID: Self.parseStringField(info["decision_id"]),
            chatThreadID: Self.parseIntField(info["chat_thread_id"]),
            t3ThreadID: Self.parseStringField(info["thread_id"]),
            t3EnvID: Self.parseStringField(info["env_id"]),
            t3RequestID: Self.parseStringField(info["request_id"]),
            t3Event: Self.parseStringField(info["t3_event"]),
            urlString: Self.parseStringField(info["url"]),
            t3RequestVersion: Self.parseStringField(info["request_version"])
        )
        handleNotificationActionPayload(payload, completionHandler: completionHandler)
    }

    /// 向后兼容旧测试入口（仅传 actionID / decisionID / urlString）。
    nonisolated func handleNotificationResponse(
        actionID: String,
        decisionID: String?,
        urlString: String? = nil,
        completionHandler: @escaping () -> Void
    ) {
        let payload = NotificationActionPayload(
            actionID: actionID,
            userText: nil,
            notificationID: "",
            decisionID: decisionID,
            chatThreadID: nil,
            t3ThreadID: nil,
            t3EnvID: nil,
            t3RequestID: nil,
            t3Event: nil,
            urlString: urlString
        )
        handleNotificationActionPayload(payload, completionHandler: completionHandler)
    }

    nonisolated func handleNotificationActionPayload(
        _ payload: NotificationActionPayload,
        completionHandler: @escaping () -> Void
    ) {
        Task { @MainActor in
            let isBackgroundAction: Bool = {
                switch payload.actionID {
                case Self.chatReplyAction, Self.acceptAction, Self.rejectAction, Self.inquireReplyAction,
                     Self.t3ApproveAction, Self.t3DeclineAction, Self.t3ReplyAction, Self.t3SettleAction:
                    return true
                case Self.deferAction:
                    return self.onNotificationAction != nil
                default:
                    return false
                }
            }()

            if isBackgroundAction, let handler = self.onNotificationAction {
                var bgID: UIBackgroundTaskIdentifier = .invalid
                if NSClassFromString("XCTestCase") == nil {
                    bgID = UIApplication.shared.beginBackgroundTask(withName: "org.hakoniwa.hibi.notify-action") {
                        Task { @MainActor in
                            if bgID != .invalid {
                                UIApplication.shared.endBackgroundTask(bgID)
                                bgID = .invalid
                            }
                        }
                    }
                }
                let ok = await handler(payload)
                if ok, !payload.notificationID.isEmpty {
                    UNUserNotificationCenter.current().removeDeliveredNotifications(withIdentifiers: [payload.notificationID])
                } else if !ok {
                    self.notifyGentleReminder(
                        id: "notify-action-err-\(Int(Date().timeIntervalSince1970))",
                        title: "箱庭",
                        body: payload.t3ThreadID != nil
                            ? "工坊操作未确认，点这里核对当前问题和进度。"
                            : "刚才的快捷操作没送出去，点这里打开处理。",
                        url: payload.urlString
                    )
                }
                if bgID != .invalid {
                    UIApplication.shared.endBackgroundTask(bgID)
                    bgID = .invalid
                }
                completionHandler()
                return
            }

            switch payload.actionID {
            case Self.openAction, UNNotificationDefaultActionIdentifier:
                if let urlString = payload.urlString, let url = URL(string: urlString) {
                    self.onOpenURL?(url)
                } else if let decisionID = payload.decisionID {
                    self.onOpenDecision?(decisionID)
                }
            case Self.deferAction:
                if let decisionID = payload.decisionID {
                    self.onDeferDecision?(decisionID)
                }
            case Self.resumeWatchAction:
                self.onResumeWatch?()
            default:
                break
            }
            completionHandler()
        }
    }
}
