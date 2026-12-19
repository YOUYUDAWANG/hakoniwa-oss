import Foundation
#if canImport(ActivityKit) && os(iOS)
import ActivityKit
#endif

struct T3LiveIslandSummary: Equatable, Sendable {
    let waitingCount: Int
    let runningCount: Int
    let leadProject: String
    let leadTitle: String
    let leadThreadID: String
    let deepLink: String

    var totalActive: Int { waitingCount + runningCount }
}

struct ServerLiveActivityWinner: Decodable, Equatable, Sendable {
    let source: String
    let mode: String
    let title: String
    let subtitle: String
    let isRunning: Bool
    let needsAttention: Bool
    let targetTs: Double?
    let sessionKind: String
    let activeSessionID: String
    let deepLink: String
    let progress: Double?
    let badgeCount: Int?

    enum CodingKeys: String, CodingKey {
        case source, mode, title, subtitle, progress
        case isRunning = "is_running"
        case needsAttention = "needs_attention"
        case targetTs = "target_ts"
        case sessionKind = "session_kind"
        case activeSessionID = "active_session_id"
        case deepLink = "deep_link"
        case badgeCount = "badge_count"
    }
}

struct ServerLiveActivityLastEnd: Decodable, Equatable, Sendable {
    let title: String
    let subtitle: String
    let ts: Double?
}

struct ServerLiveActivityState: Decodable, Equatable, Sendable {
    let active: Bool
    let winner: ServerLiveActivityWinner?
    let lastEnd: ServerLiveActivityLastEnd?
    let sampledAt: String?

    enum CodingKeys: String, CodingKey {
        case active, winner
        case lastEnd = "last_end"
        case sampledAt = "sampled_at"
    }
}

enum RemoteActivityAction: Equatable {
    case keep
    case update(title: String, subtitle: String?, mode: LiveSurfaceMode, isRunning: Bool, progress: Double?, sessionKind: String, activeSessionID: String, deepLink: String?)
    case end(title: String?, subtitle: String?, dismissImmediately: Bool)
}

/// 管理灵动岛与锁屏实时状态（2026-12-01 升级，ref；2026-12-02 补齐远端真源对账与防重复孤儿岛）：
/// - 有事才亮、无事自动收岛（ref）；
/// - 优先级与服务端 `apns.sync_live_lane` 对齐：T3 待拍板 > 专注/出门倒计时 > 画桌曲绘 > T3 运行中 > 虹夏长思考；
/// - 切回前台或收到端点登记回执时，以服务端 `GET /api/life/push/live-state` 真源对账：
///   仍在跑的画桌/曲绘绝不误杀并刷新进度；已结束/失败/取消或 APNs 丢包/令牌过期的僵尸岛必本地收起。
@MainActor
final class LiveActivityController {
    static let shared = LiveActivityController()

    #if canImport(ActivityKit) && os(iOS)
    private var currentActivity: Activity<HakoniwaCaptureAttributes>?
    private var lastPushedState: HakoniwaCaptureAttributes.ContentState?
    #endif

    private var latestWatchRunning = false
    private var latestNeedsAttention = false
    private var latestHerRunning = false
    private var latestFocusMode: LiveSurfaceMode?
    private var latestFocusTargetDate: Date?
    private var latestFocusTitle: String?
    private var latestFocusKind: String?
    private var latestFocusSessionID: String?
    private var latestT3Summary: T3LiveIslandSummary?
    private var hasSyncedT3Once = false
    private var hasSyncedFocusOnce = false

    private init() {}

    /// 统一优先级权重（与服务端 `apns._lane_priority` 对齐）：
    /// watch needsLook (110) > t3 waiting (100) > focus/depart/windDown (85) > atelier (70) > t3 running (60) > nijika (45) > books_tts (30) > other (10)
    private static func priorityRank(mode: LiveSurfaceMode, sessionKind: String, needsAttention: Bool) -> Int {
        if mode == .needsLook || (sessionKind == "watch" && needsAttention) { return 110 }
        if sessionKind == "t3" && needsAttention { return 100 }
        if mode == .focus || mode == .depart || mode == .windDown || sessionKind == "focus" { return 85 }
        if sessionKind == "atelier" || mode == .generating { return 70 }
        if sessionKind == "t3" || mode == .workshop { return 60 }
        if sessionKind == "nijika" || mode == .working { return 45 }
        if sessionKind == "books_tts" || mode == .listening { return 30 }
        return 10
    }

    /// 纯函数：根据后端权威 `ServerLiveActivityState` 与本地合成状态，决定本机已有灵动岛是保留、刷新还是收起。
    /// - 本地高优状态（如专注倒计时、T3 待拍板、手表提醒）绝不被低优远端（如曲绘）覆写；
    /// - 服务端明确无活跃远端且本地也无事时，立即收起残留的远端僵尸岛（含 atelier / t3 / nijika）。
    static func decideRemoteActivityAction(
        currentSessionKind: String,
        currentActiveSessionID: String?,
        localState: HakoniwaCaptureAttributes.ContentState?,
        serverState: ServerLiveActivityState,
        now: Date = Date()
    ) -> RemoteActivityAction {
        let localRank: Int = localState.map {
            priorityRank(mode: $0.mode, sessionKind: $0.sessionKind ?? "", needsAttention: $0.needsAttention)
        } ?? -1

        if !serverState.active {
            if localState != nil {
                return .keep
            }
            if let last = serverState.lastEnd, !last.title.isEmpty {
                let age = last.ts.map { now.timeIntervalSince1970 - $0 } ?? 9999
                let recent = age >= -5 && age <= 120
                return .end(
                    title: recent ? last.title : nil,
                    subtitle: (recent && !last.subtitle.isEmpty) ? last.subtitle : nil,
                    dismissImmediately: !recent
                )
            }
            return .end(title: nil, subtitle: nil, dismissImmediately: true)
        }

        guard let winner = serverState.winner,
              let targetMode = LiveSurfaceMode(rawValue: winner.mode),
              targetMode != .standby else {
            return localState != nil ? .keep : .end(title: nil, subtitle: nil, dismissImmediately: true)
        }

        let remoteRank = priorityRank(mode: targetMode, sessionKind: winner.sessionKind, needsAttention: winner.needsAttention)
        if localState != nil && localRank >= remoteRank {
            return .keep
        }
        return .update(
            title: winner.title,
            subtitle: winner.subtitle.isEmpty ? nil : winner.subtitle,
            mode: targetMode,
            isRunning: winner.isRunning,
            progress: winner.progress,
            sessionKind: winner.sessionKind,
            activeSessionID: winner.activeSessionID,
            deepLink: winner.deepLink.isEmpty ? nil : winner.deepLink
        )
    }

    /// 单一真源合成灵动岛状态：支持真实标题、会话 ID（供原生 +10m/完成按钮）与 T3 工坊摘要。
    static func resolveContentState(
        watchRunning: Bool,
        needsAttention: Bool,
        herRunning: Bool,
        focusMode: LiveSurfaceMode?,
        focusTargetDate: Date?,
        focusTitle: String? = nil,
        focusKind: String? = nil,
        focusSessionID: String? = nil,
        t3Summary: T3LiveIslandSummary? = nil,
        now: Date = Date()
    ) -> HakoniwaCaptureAttributes.ContentState? {
        let validTarget: Date? = {
            guard let focusTargetDate, focusTargetDate > now else { return nil }
            return focusTargetDate
        }()
        let activeFocus: LiveSurfaceMode? = {
            guard let focusMode, focusMode != .standby else { return nil }
            if focusTargetDate != nil && validTarget == nil { return nil }
            return focusMode
        }()

        if needsAttention {
            return HakoniwaCaptureAttributes.ContentState(
                mode: .needsLook,
                isRunning: watchRunning,
                targetDate: validTarget,
                needsAttention: true,
                title: "箱庭",
                subtitle: LiveSurfaceMode.needsLook.publicSubtitle,
                sessionKind: "watch",
                deepLink: "hakoniwa://desk"
            )
        }
        if let t3 = t3Summary, t3.waitingCount > 0 {
            let proj = t3.leadProject.isEmpty ? "工坊" : t3.leadProject
            let extra = t3.waitingCount > 1 ? " · 另有 \(t3.waitingCount - 1) 条待定" : (t3.runningCount > 0 ? " · \(t3.runningCount) 条运行中" : "")
            return HakoniwaCaptureAttributes.ContentState(
                mode: .workshop,
                isRunning: false,
                targetDate: nil,
                needsAttention: true,
                title: "工坊待拍板 · \(proj)",
                subtitle: "\(t3.leadTitle)\(extra)",
                sessionKind: "t3",
                activeSessionID: t3.leadThreadID,
                deepLink: t3.deepLink,
                badgeCount: t3.totalActive
            )
        }
        if let activeFocus {
            let cleanTitle = (focusTitle ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            return HakoniwaCaptureAttributes.ContentState(
                mode: activeFocus,
                isRunning: true,
                targetDate: validTarget,
                needsAttention: false,
                title: cleanTitle.isEmpty ? activeFocus.defaultTitle : cleanTitle,
                subtitle: cleanTitle.isEmpty ? nil : activeFocus.publicSubtitle,
                sessionKind: focusKind ?? "focus",
                activeSessionID: focusSessionID,
                deepLink: "hakoniwa://desk"
            )
        }
        if let t3 = t3Summary, t3.runningCount > 0 {
            let proj = t3.leadProject.isEmpty ? "工坊" : t3.leadProject
            let sub = t3.runningCount > 1 ? "\(t3.leadTitle) · 共 \(t3.runningCount) 条运行中" : "\(t3.leadTitle) · 运行中"
            return HakoniwaCaptureAttributes.ContentState(
                mode: .workshop,
                isRunning: true,
                targetDate: nil,
                needsAttention: false,
                title: "工坊 · \(proj)",
                subtitle: sub,
                sessionKind: "t3",
                activeSessionID: t3.leadThreadID,
                deepLink: t3.deepLink,
                badgeCount: t3.runningCount
            )
        }
        if herRunning {
            return HakoniwaCaptureAttributes.ContentState(
                mode: .working,
                isRunning: watchRunning,
                targetDate: nil,
                needsAttention: false,
                title: "虹夏在整理",
                subtitle: "正在思考并整理回复…",
                sessionKind: "nijika",
                deepLink: "hakoniwa://chat"
            )
        }
        return nil
    }

    func updateFocusSession(
        mode: LiveSurfaceMode?,
        targetDate: Date?,
        title: String? = nil,
        kind: String? = nil,
        sessionID: String? = nil
    ) {
        hasSyncedFocusOnce = true
        latestFocusMode = (mode == .standby) ? nil : mode
        latestFocusTargetDate = targetDate
        latestFocusTitle = (mode == .standby || mode == nil) ? nil : title
        latestFocusKind = (mode == .standby || mode == nil) ? nil : kind
        latestFocusSessionID = (mode == .standby || mode == nil) ? nil : sessionID
        reconcile()
    }

    func updateT3Summary(_ summary: T3LiveIslandSummary?) {
        hasSyncedT3Once = true
        latestT3Summary = (summary?.totalActive ?? 0) > 0 ? summary : nil
        reconcile()
    }

    func sync(
        watchRunning: Bool,
        needsAttention: Bool,
        herRunning: Bool,
        overrideMode: LiveSurfaceMode? = nil,
        targetDate: Date? = nil,
        t3Summary: T3LiveIslandSummary? = nil
    ) {
        latestWatchRunning = watchRunning
        latestNeedsAttention = needsAttention
        latestHerRunning = herRunning
        if let overrideMode {
            latestFocusMode = (overrideMode == .standby) ? nil : overrideMode
            latestFocusTargetDate = targetDate
        }
        if let t3Summary {
            hasSyncedT3Once = true
            latestT3Summary = t3Summary.totalActive > 0 ? t3Summary : nil
        }
        reconcile()
    }

    private func reconcile() {
        #if canImport(ActivityKit) && os(iOS)
        guard ActivityAuthorizationInfo().areActivitiesEnabled else { return }

        guard let state = Self.resolveContentState(
            watchRunning: latestWatchRunning,
            needsAttention: latestNeedsAttention,
            herRunning: latestHerRunning,
            focusMode: latestFocusMode,
            focusTargetDate: latestFocusTargetDate,
            focusTitle: latestFocusTitle,
            focusKind: latestFocusKind,
            focusSessionID: latestFocusSessionID,
            t3Summary: latestT3Summary
        ) else {
            endLocalOwnedActivities()
            return
        }

        if lastPushedState == state, currentActivity != nil { return }
        lastPushedState = state

        if let existing = currentActivity ?? Activity<HakoniwaCaptureAttributes>.activities.first {
            currentActivity = existing
            APNsPushBridge.shared.observeActivityToken(existing)
            Task {
                await existing.update(ActivityContent(state: state, staleDate: Date().addingTimeInterval(20 * 60)))
            }
        } else {
            let attrs = HakoniwaCaptureAttributes(sessionID: state.activeSessionID ?? UUID().uuidString)
            do {
                let act = try Activity.request(
                    attributes: attrs,
                    content: ActivityContent(state: state, staleDate: Date().addingTimeInterval(20 * 60)),
                    pushType: .token
                )
                currentActivity = act
                APNsPushBridge.shared.observeActivityToken(act)
            } catch {
                currentActivity = try? Activity.request(
                    attributes: attrs,
                    content: ActivityContent(state: state, staleDate: Date().addingTimeInterval(20 * 60)),
                    pushType: nil
                )
            }
        }
        #endif
    }

    /// 若设备同时存在多个箱庭灵动岛实例（如极端情况下双 push-to-start），只保留目标或最新 1 个，立即收掉多余副本，并返回保留的活动 ID。
    @discardableResult
    func pruneDuplicateActivities(keeping preferredID: String? = nil) -> String? {
        #if canImport(ActivityKit) && os(iOS)
        let acts = Activity<HakoniwaCaptureAttributes>.activities
        guard !acts.isEmpty else { return nil }
        let keepID: String = {
            if let preferredID, acts.contains(where: { $0.id == preferredID }) {
                return preferredID
            }
            if let cur = currentActivity?.id, acts.contains(where: { $0.id == cur }) {
                return cur
            }
            return acts.last!.id
        }()
        if acts.count > 1 {
            for act in acts where act.id != keepID {
                if currentActivity?.id == act.id { currentActivity = nil }
                Task { await act.end(nil, dismissalPolicy: .immediate) }
            }
        }
        return keepID
        #else
        return nil
        #endif
    }

    /// 回到前台时仅在设备上确实存在灵动岛活动时向后端拉取真源对账（无岛零额外请求）。
    func reconcileRemoteStateIfNeeded() async {
        #if canImport(ActivityKit) && os(iOS)
        let keepID = pruneDuplicateActivities()
        guard keepID != nil else { return }
        guard let api = APIClient.saved() else { return }
        guard let data = try? await api.get("api/life/push/live-state") else { return }
        guard let serverState = try? JSONDecoder().decode(ServerLiveActivityState.self, from: data) else { return }
        applyServerLiveState(serverState)
        #endif
    }

    /// 用服务端新鲜返回的权威 `ServerLiveActivityState` 立即对账本机灵动岛（绝不依赖过期本地缓存）。
    func applyServerLiveState(_ serverState: ServerLiveActivityState, now: Date = Date()) {
        #if canImport(ActivityKit) && os(iOS)
        let keepID = pruneDuplicateActivities()
        let acts = Activity<HakoniwaCaptureAttributes>.activities.filter { keepID == nil || $0.id == keepID }
        guard !acts.isEmpty else { return }
        let localState = Self.resolveContentState(
            watchRunning: latestWatchRunning,
            needsAttention: latestNeedsAttention,
            herRunning: latestHerRunning,
            focusMode: latestFocusMode,
            focusTargetDate: latestFocusTargetDate,
            focusTitle: latestFocusTitle,
            focusKind: latestFocusKind,
            focusSessionID: latestFocusSessionID,
            t3Summary: latestT3Summary,
            now: now
        )
        for act in acts {
            let st = act.content.state
            let sk = st.sessionKind ?? ""
            let decision = Self.decideRemoteActivityAction(
                currentSessionKind: sk,
                currentActiveSessionID: st.activeSessionID,
                localState: localState,
                serverState: serverState,
                now: now
            )
            switch decision {
            case .keep:
                continue
            case let .update(title, subtitle, mode, isRunning, progress, sessionKind, activeSessionID, deepLink):
                let next = HakoniwaCaptureAttributes.ContentState(
                    mode: mode,
                    isRunning: isRunning,
                    targetDate: serverState.winner?.targetTs.map { Date(timeIntervalSince1970: $0) },
                    needsAttention: serverState.winner?.needsAttention ?? false,
                    title: title,
                    subtitle: subtitle,
                    sessionKind: sessionKind,
                    activeSessionID: activeSessionID,
                    deepLink: deepLink,
                    progress: progress,
                    badgeCount: serverState.winner?.badgeCount
                )
                currentActivity = act
                lastPushedState = next
                Task {
                    await act.update(ActivityContent(state: next, staleDate: now.addingTimeInterval(20 * 60)))
                }
            case let .end(title, subtitle, dismissImmediately):
                if currentActivity?.id == act.id {
                    currentActivity = nil
                    lastPushedState = nil
                }
                if let title, !title.isEmpty, !dismissImmediately {
                    let finalState = HakoniwaCaptureAttributes.ContentState(
                        mode: .standby,
                        isRunning: false,
                        targetDate: nil,
                        needsAttention: false,
                        title: title,
                        subtitle: subtitle,
                        sessionKind: sk,
                        activeSessionID: st.activeSessionID,
                        deepLink: st.deepLink,
                        progress: nil,
                        badgeCount: nil
                    )
                    Task {
                        await act.end(
                            ActivityContent(state: finalState, staleDate: nil),
                            dismissalPolicy: .after(now.addingTimeInterval(5))
                        )
                    }
                } else {
                    Task { await act.end(nil, dismissalPolicy: .immediate) }
                }
            }
        }
        #endif
    }

    /// 仅收起本地拥有的活动；远端 `atelier` 活动统一由新鲜的 `applyServerLiveState` 对账收岛（绝不用过期缓存误杀仍在跑的生图）；
    /// 冷启动尚未拉完专注/工坊快照前也不闪杀远端专注/T3 活动。
    private func endLocalOwnedActivities() {
        #if canImport(ActivityKit) && os(iOS)
        lastPushedState = nil
        let acts = Activity<HakoniwaCaptureAttributes>.activities
        for act in acts {
            let st = act.content.state
            let sk = st.sessionKind ?? ""
            if sk == "atelier" { continue }
            if sk == "t3" && !hasSyncedT3Once { continue }
            if (st.isFocusCountdown || sk == "focus") && !hasSyncedFocusOnce { continue }
            if currentActivity?.id == act.id { currentActivity = nil }
            Task { await act.end(nil, dismissalPolicy: .immediate) }
        }
        #endif
    }

    func endAll() {
        #if canImport(ActivityKit) && os(iOS)
        lastPushedState = nil
        currentActivity = nil
        for act in Activity<HakoniwaCaptureAttributes>.activities {
            Task { await act.end(nil, dismissalPolicy: .immediate) }
        }
        #endif
    }
}
