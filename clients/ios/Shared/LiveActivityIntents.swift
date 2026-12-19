#if canImport(ActivityKit) && os(iOS)
import ActivityKit
import AppIntents
import Foundation

/// 灵动岛与锁屏实时活动共享的轻量网络请求（直接使用 App Group 凭证，后台无感执行、不拉起主界面）。
enum LiveActivitySharedAPI {
    static func postJSON(path: String, body: [String: Any]) async -> [String: Any]? {
        guard let creds = SharedSpaceBridge.shared.loadCredentials(),
              let base = URL(string: creds.normalizedServer) else {
            return nil
        }
        let cleanPath = path.hasPrefix("/") ? String(path.dropFirst()) : path
        var req = URLRequest(url: base.appendingPathComponent(cleanPath))
        req.httpMethod = "POST"
        req.timeoutInterval = 15
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        req.setValue("Hakoniwa/0.3 (iPhone LiveActivity)", forHTTPHeaderField: "User-Agent")
        if creds.hasAPIKey {
            req.setValue("Bearer \(creds.apiKey)", forHTTPHeaderField: "Authorization")
        }
        if let tok = creds.sessionToken, !tok.isEmpty {
            req.setValue("hk_session=\(tok)", forHTTPHeaderField: "Cookie")
        }
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        guard let (data, resp) = try? await URLSession.shared.data(for: req),
              let http = resp as? HTTPURLResponse,
              (200..<300).contains(http.statusCode) else {
            return nil
        }
        return (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
    }

    static func parseISO(_ raw: String?) -> Date? {
        guard let raw = raw?.trimmingCharacters(in: .whitespacesAndNewlines), !raw.isEmpty else { return nil }
        let frac = ISO8601DateFormatter()
        frac.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let d = frac.date(from: raw) { return d }
        let plain = ISO8601DateFormatter()
        plain.formatOptions = [.withInternetDateTime]
        return plain.date(from: raw)
    }
}

/// 灵动岛原生按钮：专注 / 出门会话「+10 分钟」，免开 App 立即顺延倒计时并同步云端。
struct ExtendFocusLiveIntent: LiveActivityIntent {
    static let title: LocalizedStringResource = "延后 10 分钟"
    static let description = IntentDescription("将当前专注或出门倒计时顺延 10 分钟。")
    static let openAppWhenRun: Bool = false

    @Parameter(title: "会话 ID")
    var sessionID: String

    @Parameter(title: "延后分钟")
    var addMinutes: Int

    init() {
        self.sessionID = ""
        self.addMinutes = 10
    }

    init(sessionID: String, addMinutes: Int = 10) {
        self.sessionID = sessionID
        self.addMinutes = addMinutes
    }

    func perform() async throws -> some IntentResult {
        let mins = max(1, min(120, addMinutes))
        var serverTarget: Date?
        if !sessionID.isEmpty {
            let enc = sessionID.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? sessionID
            if let resp = await LiveActivitySharedAPI.postJSON(
                path: "api/life/adhd/sessions/\(enc)/extend",
                body: ["add_minutes": mins]
            ) {
                serverTarget = LiveActivitySharedAPI.parseISO(resp["target_at"] as? String)
            }
        }
        let now = Date()
        for act in Activity<HakoniwaCaptureAttributes>.activities {
            var next = act.content.state
            guard next.isFocusCountdown else { continue }
            let base = max(now, next.targetDate ?? now)
            next.targetDate = serverTarget ?? base.addingTimeInterval(TimeInterval(mins * 60))
            await act.update(ActivityContent(state: next, staleDate: next.targetDate?.addingTimeInterval(600)))
        }
        return .result()
    }
}

/// 灵动岛原生按钮：专注 / 出门会话「完成」，免开 App 直接结束会话并收起灵动岛。
struct CompleteFocusLiveIntent: LiveActivityIntent {
    static let title: LocalizedStringResource = "完成当前会话"
    static let description = IntentDescription("标记当前专注或出门会话完成并收起灵动岛。")
    static let openAppWhenRun: Bool = false

    @Parameter(title: "会话 ID")
    var sessionID: String

    init() {
        self.sessionID = ""
    }

    init(sessionID: String) {
        self.sessionID = sessionID
    }

    func perform() async throws -> some IntentResult {
        if !sessionID.isEmpty {
            let enc = sessionID.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? sessionID
            _ = await LiveActivitySharedAPI.postJSON(
                path: "api/life/adhd/sessions/\(enc)/end",
                body: ["status": "completed", "resume_note": ""]
            )
        }
        for act in Activity<HakoniwaCaptureAttributes>.activities {
            if sessionID.isEmpty || act.content.state.activeSessionID == sessionID || act.content.state.isFocusCountdown {
                await act.end(nil, dismissalPolicy: .immediate)
            }
        }
        return .result()
    }
}

/// 灵动岛原生按钮：随时手动「收起」当前灵动岛。
struct DismissLiveActivityIntent: LiveActivityIntent {
    static let title: LocalizedStringResource = "收起灵动岛"
    static let description = IntentDescription("立即收起箱庭当前显示的灵动岛。")
    static let openAppWhenRun: Bool = false

    init() {}

    func perform() async throws -> some IntentResult {
        for act in Activity<HakoniwaCaptureAttributes>.activities {
            await act.end(nil, dismissalPolicy: .immediate)
        }
        return .result()
    }
}
#endif
