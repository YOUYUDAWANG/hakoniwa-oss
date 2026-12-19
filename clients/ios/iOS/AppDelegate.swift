import UIKit

/// 应用生命周期代理：
/// - 登记健康后台唤醒、通知类别与 APNs 远程推送；
/// - 最关键：**在 `didFinishLaunchingWithOptions` 里即刻激活 `WCSession` 并挂接手表伴侣后台管线**，
///   确保 iPhone 即使处于锁屏/息屏状态，手表抬腕开口发来的 `sendMessage` 也能毫秒级后台唤醒 App、申请 ~30s 后台保活租约，
///   完成「转写 → 发给虹夏 → 等回复 → 推回手表播报」全链路，全程无需解锁手机或打开 App！
final class AppDelegate: NSObject, UIApplicationDelegate {
    private static var watchWired = false

    func application(_ application: UIApplication, didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        guard NSClassFromString("XCTestCase") == nil else { return true }
        HealthBackground.shared.start()
        // 同步在 didFinishLaunching 返回前立即激活 WCSession，确保锁屏冷唤醒瞬间立刻接住手表 sendMessage
        MainActor.assumeIsolated {
            Self.wireWatchCompanionIfNeeded()
            ActionableNotificationManager.shared.registerCategoriesAndRequestAuth()
            APNsPushBridge.shared.registerRemoteNotifications()
        }
        return true
    }

    /// 幂等挂接手表 ↔ 手机全链路回调并立即激活 `WCSession`（冷启动后台唤醒与前台界面共用唯一真源）。
    @MainActor
    static func wireWatchCompanionIfNeeded() {
        guard !watchWired else { return }
        watchWired = true
        let model = AppModel.shared
        let life = HakoniwaModel.shared

        model.watch.onQuickNote = { text in
            Self.runInBackground(name: "org.hakoniwa.hibi.watch-note") {
                await life.ensureConnectedForBackground(server: model.server, key: model.apiKey)
                await life.sendQuickNoteFromWatch(text)
                await life.waitForActiveTurnToSettle()
            }
        }
        model.watch.onQuickNoteWithSensor = { text, sensor in
            Self.runInBackground(name: "org.hakoniwa.hibi.watch-note") {
                await life.ensureConnectedForBackground(server: model.server, key: model.apiKey)
                await life.sendQuickNoteFromWatch(text, source: "manual_talk", sensorSummary: sensor)
                await life.waitForActiveTurnToSettle()
            }
        }
        model.watch.onUtteranceFile = { fileURL, _, source, sensor in
            Self.runInBackground(name: "org.hakoniwa.hibi.watch-utterance") {
                defer { try? FileManager.default.removeItem(at: fileURL) }
                await life.ensureConnectedForBackground(server: model.server, key: model.apiKey)
                if let spoken = await life.transcribeWatchAudio(fileURL) {
                    await life.sendQuickNoteFromWatch(spoken, source: source, sensorSummary: sensor)
                    await life.waitForActiveTurnToSettle()
                } else {
                    model.watch.pushPhoneSummary(
                        herLatestReply: "刚刚那句没听清或暂时无网络，抬腕再说一次就行。",
                        herReplyId: "err-\(UUID().uuidString.prefix(8))",
                        updateSchedule: false,
                        weather: WeatherBriefService.shared.latest
                    )
                }
            }
        }
        model.watch.onFocusAction = { action, sessionId in
            Self.runInBackground(name: "org.hakoniwa.hibi.watch-focus") {
                await life.ensureConnectedForBackground(server: model.server, key: model.apiKey)
                switch action {
                case "end":
                    if !sessionId.isEmpty && !sessionId.hasPrefix("watch-") {
                        await ADHDSessionStore.shared.endSession(sessionId)
                    } else if let cur = ADHDSessionStore.shared.primarySession {
                        await ADHDSessionStore.shared.endSession(cur.session_id)
                    }
                case "start_2m":
                    let step = ADHDSessionStore.shared.snapshot?.micro_ignition?.half_step ?? "2 分钟启动"
                    await ADHDSessionStore.shared.startSession(kind: "micro_ignition", title: step, durationMin: 2)
                case "start_25m":
                    await ADHDSessionStore.shared.startSession(kind: "body_doubling", title: life.visibleLeadCompass?.title ?? "专注一会", durationMin: 25)
                case "start_departure":
                    await ADHDSessionStore.shared.startSession(kind: "departure", title: "准备出门", durationMin: 30)
                default:
                    break
                }
                life.syncWidgetSnapshot()
            }
        }
        model.watch.onDecisionAction = { kind, id, approve in
            Self.runInBackground(name: "org.hakoniwa.hibi.watch-decision") {
                await life.ensureConnectedForBackground(server: model.server, key: model.apiKey)
                await life.handleWatchDecisionAction(kind: kind, id: id, approve: approve)
                await life.waitForActiveTurnToSettle(timeoutSeconds: 18)
            }
        }
        model.watch.onSensorSnapshot = { snap in
            life.latestWatchSensor = snap
            Self.runInBackground(name: "org.hakoniwa.hibi.watch-sensor") {
                await life.relayWatchSensorToBackend(snap)
            }
        }
        model.watch.onQuickAnchor = { kind, at in
            Self.runInBackground(name: "org.hakoniwa.hibi.watch-anchor") {
                await life.ensureConnectedForBackground(server: model.server, key: model.apiKey)
                if kind == "energy" {
                    await ADHDSessionStore.shared.recordEnergyAnchor(source: "watch", at: at)
                } else {
                    let label = kind == "outing" ? "我刚出门了" : "我开始专注干活了"
                    await life.sendQuickNoteFromWatch(label, source: "manual_talk", sensorSummary: life.latestWatchSensor?.compactSummary)
                    await life.waitForActiveTurnToSettle()
                }
            }
        }
        model.watch.onStatusChanged = {
            if model.watch.watchNeedsAttention {
                ActionableNotificationManager.shared.notifyWatchNeedsAttention(
                    reason: ActionableNotificationManager.watchGuardReason(pausedByLowBattery: model.watch.watchPausedByLowBattery)
                )
            }
        }
        life.onWatchSummaryReady = { herReply, replyID, schedule, focus, topDecision, weather in
            model.watch.pushPhoneSummary(
                herLatestReply: herReply,
                herReplyId: replyID,
                schedule: schedule,
                focus: focus,
                topDecision: topDecision,
                weather: weather
            )
        }
        ActionableNotificationManager.shared.onOpenDecision = { decisionID in
            life.openDecisionFromNotification(id: decisionID)
        }
        ActionableNotificationManager.shared.onDeferDecision = { decisionID in
            life.deferDecisionByNotification(id: decisionID)
        }
        ActionableNotificationManager.shared.onResumeWatch = {
            model.watch.setWatchRecording(true)
        }
        ActionableNotificationManager.shared.onNotificationAction = { payload in
            await life.handleNotificationAction(payload)
        }
        ActionableNotificationManager.shared.onOpenURL = { url in
            _ = life.handleDeepLink(url)
        }
        // 立刻激活 WCSession：锁屏后台被手表唤醒时无需等 SwiftUI 视图挂载就能收包
        model.watch.activate()
    }

    /// 申请 iOS 后台执行租约（约 30 秒），保障锁屏状态下完成语音转写、SSE 对话与手表回复回推不被系统提前挂起。
    @MainActor
    private static func runInBackground(name: String, work: @escaping @MainActor () async -> Void) {
        final class Token: @unchecked Sendable {
            var id: UIBackgroundTaskIdentifier = .invalid
        }
        let token = Token()
        token.id = UIApplication.shared.beginBackgroundTask(withName: name) {
            Task { @MainActor in
                if token.id != .invalid {
                    UIApplication.shared.endBackgroundTask(token.id)
                    token.id = .invalid
                }
            }
        }
        Task { @MainActor in
            defer {
                if token.id != .invalid {
                    UIApplication.shared.endBackgroundTask(token.id)
                    token.id = .invalid
                }
            }
            await work()
        }
    }

    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
        Task { @MainActor in
            APNsPushBridge.shared.didRegisterDeviceToken(deviceToken)
        }
    }

    func application(_ application: UIApplication, didReceiveRemoteNotification userInfo: [AnyHashable: Any], fetchCompletionHandler completionHandler: @escaping (UIBackgroundFetchResult) -> Void) {
        Task {
            await MainActor.run { Self.wireWatchCompanionIfNeeded() }
            if let api = APIClient.saved() {
                if let data = try? await api.get("api/space/decide") {
                    let dec = JSONDecoder()
                    dec.keyDecodingStrategy = .convertFromSnakeCase
                    if let snap = try? dec.decode(SpaceDecideSnapshot.self, from: data) {
                        let activeIDs = Set(snap.pending.map { String($0.id) })
                        let total = snap.pending.count + snap.cards.count
                            + snap.drafts.count + snap.mailTodo.count
                            + snap.promises.count + snap.portrait.count
                        await MainActor.run {
                            ActionableNotificationManager.shared.reconcileDeliveredNotifications(
                                activeDecisionIDs: activeIDs,
                                totalPendingCount: total
                            )
                        }
                    }
                }
                if UserDefaults.standard.object(forKey: "healthOn") as? Bool ?? true {
                    _ = try? await HealthSync.shared.sync(api: api)
                }
                await ADHDSessionStore.shared.refresh()
                // 若虹夏在后台长任务刚回完消息，等拉取并回推手表完成后再结束后台唤醒窗口
                let creds = await MainActor.run { (AppModel.shared.server, AppModel.shared.apiKey) }
                await { @MainActor in
                    let life = HakoniwaModel.shared
                    await life.ensureConnectedForBackground(server: creds.0, key: creds.1)
                    if life.owner, let mainID = life.mainThread?.id {
                        await life.openThread(mainID, quiet: true)
                        life.syncWidgetSnapshot()
                    }
                    completionHandler(.newData)
                }()
            } else {
                await MainActor.run {
                    completionHandler(.noData)
                }
            }
        }
    }
}
