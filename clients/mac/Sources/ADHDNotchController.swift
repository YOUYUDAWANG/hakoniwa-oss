import AppKit
import Foundation
import WebKit

/// 跨桌面悬浮专注胶囊（对齐 user-taste 暖黑浮字半透明胶囊美学）：
/// 1. 复用主窗口 WKWebView 同步的 Passkey 会话 Cookie（并兼容环境变量/API Key），零额外登录；
/// 2. 有活跃专注 / 出门倒计时 / 睡前收尾时柔和浮现，平时自动隐身；手动呼出可直接开始 25m/15m 专注、结束并存断点或单独留档断点；
/// 3. 仅在开启 `body_doubling` 期间上报前景 App 类别（绝不读 URL/窗口标题），每晚 22:45 自动保存工作断点。
final class ADHDNotchController: NSObject, ObservableObject {
    static let shared = ADHDNotchController()

    /// 由硬件刘海灵动岛托管展示时，不再弹出旧版悬空灰黑条，避免屏幕顶部重复飘两条窗
    var hostedByIsland = false {
        didSet {
            if hostedByIsland {
                DispatchQueue.main.async { self.panel?.orderOut(nil) }
            }
        }
    }

    @Published private(set) var hasActiveSession = false
    @Published private(set) var displayTitle: String = ""
    @Published private(set) var countdownText: String = ""
    @Published private(set) var publishedCheckpointNote: String = ""
    @Published private(set) var publishedUnauthorized = false
    @Published private(set) var isBusy = false
    @Published private(set) var transientNotice: String = ""

    private struct ActiveResponse: Decodable {
        struct Session: Decodable {
            let session_id: String
            let kind: String
            let title: String
            let remaining_sec: Int?
        }
        struct Checkpoint: Decodable {
            let note: String
        }
        let active_sessions: [Session]
        let resume_checkpoint: Checkpoint?
    }

    private enum PillTone { case active, ready, muted }

    private var panel: NSPanel?
    private let dotView = NSView()
    private let textLabel = NSTextField(labelWithString: "")
    private let timerLabel = NSTextField(labelWithString: "")
    private let actionBtn = NSButton(title: "专注", target: nil, action: nil)
    private let closeBtn = NSButton(title: "×", target: nil, action: nil)

    private weak var boundWebView: WKWebView?
    private var pollTimer: Timer?
    private var tickTimer: Timer?
    private var windDownTimer: Timer?
    private var panelMoveObserver: NSObjectProtocol?
    private var wsActivateObserver: NSObjectProtocol?
    private var started = false
    private var activeSessionID: String?
    private var activeBodyDoublingID: String?
    private var lastCheckpointNote: String = ""
    private var lastWindDownSavedDay: String = ""
    private var userDismissedUntil: Date = .distantPast
    private var manualVisible = false
    private var authUnauthorized = false
    private var requestInFlight = false
    private var activeEndsAt: Date?
    private var activeTitle: String = ""
    private var userMovedOrigin: NSPoint?
    private var isProgrammaticMove = false
    private var shellNotchFullscreen = false
    private var shellMusicIslandVisible = false
    private var shellTopInset: CGFloat = 0

    var isVisible: Bool { panel?.isVisible ?? false }

    func updateShellOverlayState(notchFullscreen: Bool, musicIslandVisible: Bool, topInset: CGFloat) {
        let changed = shellNotchFullscreen != notchFullscreen
            || shellMusicIslandVisible != musicIslandVisible
            || abs(shellTopInset - topInset) > 0.5
        shellNotchFullscreen = notchFullscreen
        shellMusicIslandVisible = musicIslandVisible
        shellTopInset = topInset
        if changed && isVisible && userMovedOrigin == nil {
            DispatchQueue.main.async { [weak self] in
                self?.positionNearNotch()
            }
        }
    }

    private let serverBase: URL = {
        let raw = ProcessInfo.processInfo.environment["HAKONIWA_SERVER"] ?? "https://hakoniwa.example.com"
        return URL(string: raw) ?? URL(string: "https://hakoniwa.example.com")!
    }()

    private var apiKey: String? {
        if let env = ProcessInfo.processInfo.environment["HAKONIWA_API_KEY"], !env.isEmpty {
            return env
        }
        let saved = UserDefaults.standard.string(forKey: "hakoniwa.apiKey")
        return (saved?.isEmpty == false) ? saved : nil
    }

    func attachWebView(_ webView: WKWebView) {
        boundWebView = webView
    }

    func start() {
        guard !started else { return }
        started = true
        setupPanel()
        observeFrontmostApp()
        pollTimer?.invalidate()
        pollTimer = Timer.scheduledTimer(withTimeInterval: 25, repeats: true) { [weak self] _ in
            self?.refreshFromServer()
        }
        windDownTimer?.invalidate()
        windDownTimer = Timer.scheduledTimer(withTimeInterval: 45, repeats: true) { [weak self] _ in
            self?.checkBedtimeRunwayCheckpoint()
        }
        refreshFromServer()
    }

    func stop() {
        guard started else { return }
        started = false
        pollTimer?.invalidate(); pollTimer = nil
        tickTimer?.invalidate(); tickTimer = nil
        windDownTimer?.invalidate(); windDownTimer = nil
        if let o = panelMoveObserver { NotificationCenter.default.removeObserver(o); panelMoveObserver = nil }
        if let o = wsActivateObserver { NSWorkspace.shared.notificationCenter.removeObserver(o); wsActivateObserver = nil }
        panel?.orderOut(nil)
        panel = nil
    }

    func toggleManualVisibility() {
        manualVisible.toggle()
        if manualVisible {
            userDismissedUntil = .distantPast
            showIdleOrCurrentPill()
            refreshFromServer()
        } else {
            panel?.orderOut(nil)
        }
    }

    private func setupPanel() {
        let p = NSPanel(
            contentRect: NSRect(x: 0, y: 0, width: 376, height: 36),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        p.isFloatingPanel = true
        p.level = .statusBar
        p.backgroundColor = .clear
        p.isOpaque = false
        p.hasShadow = true
        p.ignoresMouseEvents = false
        p.isMovableByWindowBackground = true
        p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        NotificationCenter.default.addObserver(forName: NSWindow.didMoveNotification, object: p, queue: .main) { [weak self] _ in
            guard let self, !self.isProgrammaticMove else { return }
            if let origin = self.panel?.frame.origin { self.userMovedOrigin = origin }
        }

        let root = NSView(frame: NSRect(x: 0, y: 0, width: 376, height: 36))
        root.wantsLayer = true
        // 暖黑半透明胶囊（对齐 user-taste #111110 与琥珀微光）
        root.layer?.backgroundColor = NSColor(srgbRed: 0.067, green: 0.067, blue: 0.063, alpha: 0.88).cgColor
        root.layer?.cornerRadius = 18
        root.layer?.borderWidth = 0.5
        root.layer?.borderColor = NSColor.white.withAlphaComponent(0.12).cgColor

        dotView.frame = NSRect(x: 13, y: 14, width: 8, height: 8)
        dotView.wantsLayer = true
        dotView.layer?.cornerRadius = 4
        dotView.layer?.backgroundColor = NSColor(srgbRed: 0.93, green: 0.67, blue: 0.32, alpha: 1.0).cgColor
        root.addSubview(dotView)

        textLabel.frame = NSRect(x: 28, y: 9, width: 204, height: 18)
        textLabel.font = NSFont.systemFont(ofSize: 12.5, weight: .medium)
        textLabel.textColor = NSColor(srgbRed: 0.96, green: 0.94, blue: 0.90, alpha: 0.96)
        textLabel.lineBreakMode = .byTruncatingTail
        root.addSubview(textLabel)

        timerLabel.frame = NSRect(x: 234, y: 9, width: 52, height: 18)
        timerLabel.alignment = .right
        timerLabel.font = NSFont.monospacedDigitSystemFont(ofSize: 12, weight: .semibold)
        timerLabel.textColor = NSColor(srgbRed: 0.93, green: 0.67, blue: 0.32, alpha: 1.0)
        root.addSubview(timerLabel)

        actionBtn.frame = NSRect(x: 292, y: 6, width: 48, height: 24)
        actionBtn.isBordered = false
        actionBtn.wantsLayer = true
        actionBtn.layer?.cornerRadius = 12
        actionBtn.layer?.backgroundColor = NSColor.white.withAlphaComponent(0.12).cgColor
        actionBtn.font = NSFont.systemFont(ofSize: 11.5, weight: .semibold)
        actionBtn.contentTintColor = NSColor(srgbRed: 0.96, green: 0.94, blue: 0.90, alpha: 0.96)
        actionBtn.target = self
        actionBtn.action = #selector(handleActionButton)
        root.addSubview(actionBtn)

        closeBtn.frame = NSRect(x: 344, y: 4, width: 26, height: 28)
        closeBtn.isBordered = false
        closeBtn.font = NSFont.systemFont(ofSize: 13, weight: .medium)
        closeBtn.contentTintColor = NSColor.white.withAlphaComponent(0.6)
        closeBtn.toolTip = "暂隐 20 分钟"
        closeBtn.target = self
        closeBtn.action = #selector(dismissTemporarily)
        root.addSubview(closeBtn)

        p.contentView = root
        panel = p
    }

    @objc private func dismissTemporarily() {
        manualVisible = false
        userDismissedUntil = Date().addingTimeInterval(20 * 60)
        stopTickTimer()
        panel?.orderOut(nil)
    }

    private func positionNearNotch() {
        guard let p = panel, let scr = NSScreen.main ?? NSScreen.screens.first else { return }
        if let saved = userMovedOrigin, scr.visibleFrame.insetBy(dx: -40, dy: -40).contains(saved) {
            isProgrammaticMove = true
            p.setFrameOrigin(saved)
            isProgrammaticMove = false
            return
        }
        let x: CGFloat
        let y: CGFloat
        if shellNotchFullscreen {
            let full = scr.frame
            let safeTop = max(shellTopInset, scr.safeAreaInsets.top)
            if shellMusicIslandVisible {
                // 全屏且顶部已有听歌刘海条：错位到右上安全区下方，彻底避免与 #hk-island 正面重叠
                x = full.maxX - p.frame.width - 18
                y = full.maxY - max(safeTop, 38) - p.frame.height - 12
            } else {
                x = full.midX - p.frame.width / 2
                y = full.maxY - safeTop - p.frame.height - 8
            }
        } else {
            let frame = scr.visibleFrame
            x = frame.midX - p.frame.width / 2
            y = frame.maxY - p.frame.height - 6
        }
        isProgrammaticMove = true
        p.setFrameOrigin(NSPoint(x: x, y: y))
        isProgrammaticMove = false
    }

    private func formatRemaining(_ seconds: Int) -> String {
        if seconds <= 0 { return "收尾" }
        if seconds < 60 { return "\(seconds)s" }
        return "\(seconds / 60)m"
    }

    private func startTickTimer() {
        tickTimer?.invalidate()
        tickTimer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: true) { [weak self] _ in
            guard let self, let ends = self.activeEndsAt else { self?.stopTickTimer(); return }
            let rem = Int(ends.timeIntervalSinceNow.rounded(.up))
            let formatted = self.formatRemaining(rem)
            self.timerLabel.stringValue = formatted
            self.countdownText = self.formatDetailedRemaining(rem)
            if rem <= 0 { self.stopTickTimer() }
        }
    }

    private func formatDetailedRemaining(_ seconds: Int) -> String {
        if seconds <= 0 { return "00:00" }
        let m = seconds / 60
        let s = seconds % 60
        return String(format: "%02d:%02d", m, s)
    }

    private func syncPublishedState(notice: String? = nil) {
        hasActiveSession = (activeSessionID != nil && !(activeSessionID?.isEmpty ?? true))
        displayTitle = activeTitle
        if let ends = activeEndsAt {
            let rem = Int(ends.timeIntervalSinceNow.rounded(.up))
            countdownText = formatDetailedRemaining(rem)
        } else {
            countdownText = ""
        }
        publishedCheckpointNote = lastCheckpointNote
        publishedUnauthorized = authUnauthorized
        isBusy = requestInFlight
        if let notice { transientNotice = notice }
    }

    func startFocus(minutes: Int, prefix: String) {
        startFocusSession(minutes: minutes, prefix: prefix)
    }

    func finishActiveSession() {
        endCurrentSession()
    }

    func saveCheckpoint() {
        saveCheckpointNow()
    }

    func retryAuth() {
        Task { @MainActor in
            await self.syncCookiesIfAvailable()
            self.refreshFromServer()
        }
    }

    private func stopTickTimer() {
        tickTimer?.invalidate()
        tickTimer = nil
    }

    private func showPill(title: String, badge: String, tone: PillTone, actionTitle: String) {
        DispatchQueue.main.async {
            self.textLabel.stringValue = title
            self.timerLabel.stringValue = badge
            self.actionBtn.title = actionTitle
            self.actionBtn.isEnabled = !self.requestInFlight
            self.syncPublishedState(notice: tone == .muted ? title : "")
            if self.hostedByIsland {
                self.panel?.orderOut(nil)
                return
            }
            let dotColor: NSColor
            switch tone {
            case .active:
                dotColor = NSColor(srgbRed: 0.93, green: 0.67, blue: 0.32, alpha: 1.0)
                self.actionBtn.layer?.backgroundColor = NSColor(srgbRed: 0.93, green: 0.67, blue: 0.32, alpha: 0.24).cgColor
                self.actionBtn.contentTintColor = NSColor(srgbRed: 0.98, green: 0.85, blue: 0.62, alpha: 1.0)
            case .ready:
                dotColor = NSColor(srgbRed: 0.56, green: 0.85, blue: 0.72, alpha: 0.95)
                self.actionBtn.layer?.backgroundColor = NSColor.white.withAlphaComponent(0.12).cgColor
                self.actionBtn.contentTintColor = NSColor(srgbRed: 0.96, green: 0.94, blue: 0.90, alpha: 0.96)
            case .muted:
                dotColor = NSColor.white.withAlphaComponent(0.35)
                self.actionBtn.layer?.backgroundColor = NSColor.white.withAlphaComponent(0.10).cgColor
                self.actionBtn.contentTintColor = NSColor.white.withAlphaComponent(0.8)
            }
            self.dotView.layer?.backgroundColor = dotColor.cgColor
            self.positionNearNotch()
            self.panel?.orderFrontRegardless()
        }
    }

    private func showIdleOrCurrentPill() {
        if let sid = activeSessionID, !sid.isEmpty {
            let badge = activeEndsAt.map { formatRemaining(Int($0.timeIntervalSinceNow.rounded(.up))) } ?? ""
            showPill(title: activeTitle.isEmpty ? "专注中" : activeTitle, badge: badge, tone: .active, actionTitle: "完成")
        } else if authUnauthorized {
            showPill(title: "请先在主窗口登录箱庭", badge: "", tone: .muted, actionTitle: "重试")
        } else if !lastCheckpointNote.isEmpty {
            showPill(title: "接着做：\(lastCheckpointNote)", badge: "", tone: .ready, actionTitle: "专注")
        } else {
            showPill(title: "随时开工 · 点右侧开始专注", badge: "", tone: .ready, actionTitle: "专注")
        }
    }

    private func buildRequest(path: String, method: String = "GET", jsonBody: [String: Any]? = nil) -> URLRequest {
        if let req = HakoniwaAPIClient.shared.makeRequest(path: path, method: method, jsonBody: jsonBody, timeout: 15) {
            return req
        }
        let url = serverBase.appendingPathComponent(path)
        var req = URLRequest(url: url, timeoutInterval: 15)
        req.httpMethod = method
        req.cachePolicy = .reloadIgnoringLocalCacheData
        return req
    }

    private func syncCookiesIfAvailable() async {
        if let wv = await MainActor.run(body: { self.boundWebView }) {
            await HakoniwaAPIClient.shared.syncCookies(from: wv)
        }
    }

    @objc private func handleActionButton() {
        if authUnauthorized {
            Task { @MainActor in
                await self.syncCookiesIfAvailable()
                self.refreshFromServer()
            }
            return
        }
        if activeSessionID != nil {
            endCurrentSession()
            return
        }
        let menu = NSMenu()
        let focus25 = NSMenuItem(title: "开始 25 分钟专注", action: #selector(startFocus25), keyEquivalent: "")
        focus25.target = self
        let focus15 = NSMenuItem(title: "开始 15 分钟冲刺", action: #selector(startFocus15), keyEquivalent: "")
        focus15.target = self
        let cp = NSMenuItem(title: "存下当前工作断点", action: #selector(saveCheckpointNow), keyEquivalent: "")
        cp.target = self
        let ref = NSMenuItem(title: "刷新状态", action: #selector(manualRefresh), keyEquivalent: "")
        ref.target = self
        menu.addItem(focus25)
        menu.addItem(focus15)
        menu.addItem(NSMenuItem.separator())
        menu.addItem(cp)
        menu.addItem(ref)
        let origin = NSPoint(x: 0, y: -4)
        menu.popUp(positioning: nil, at: origin, in: actionBtn)
    }

    @objc private func startFocus25() { startFocusSession(minutes: 25, prefix: "专注") }
    @objc private func startFocus15() { startFocusSession(minutes: 15, prefix: "短冲刺") }
    @objc private func manualRefresh() { refreshFromServer() }

    private func currentWorkAppName() -> String {
        let front = NSWorkspace.shared.frontmostApplication
        if let bundle = front?.bundleIdentifier, bundle != Bundle.main.bundleIdentifier,
           let name = front?.localizedName, !name.isEmpty {
            return name
        }
        return "工作窗口"
    }

    private func startFocusSession(minutes: Int, prefix: String) {
        guard !requestInFlight else { return }
        requestInFlight = true
        let appName = currentWorkAppName()
        let title = appName == "工作窗口" ? "\(prefix) \(minutes) 分钟" : "\(prefix) · \(appName)"
        showPill(title: "正在开启\(prefix)…", badge: "\(minutes)m", tone: .active, actionTitle: "…")
        Task {
            await syncCookiesIfAvailable()
            let req = buildRequest(
                path: "api/life/adhd/sessions",
                method: "POST",
                jsonBody: ["kind": "body_doubling", "title": title, "duration_min": minutes]
            )
            defer { DispatchQueue.main.async { self.requestInFlight = false } }
            do {
                let (_, resp) = try await HakoniwaAPIClient.shared.data(for: req)
                let code = resp.statusCode
                if code == 401 || code == 403 {
                    await MainActor.run {
                        self.authUnauthorized = true
                        self.showIdleOrCurrentPill()
                    }
                    return
                }
                if (200..<300).contains(code) {
                    await MainActor.run {
                        self.authUnauthorized = false
                        self.userDismissedUntil = .distantPast
                    }
                    self.refreshFromServer()
                } else {
                    await MainActor.run {
                        self.showPill(title: "开启失败（\(code)），稍后重试", badge: "", tone: .muted, actionTitle: "重试")
                    }
                }
            } catch {
                await MainActor.run {
                    self.showPill(title: "连不上箱庭，稍后重试", badge: "", tone: .muted, actionTitle: "重试")
                }
            }
        }
    }

    private func endCurrentSession() {
        guard !requestInFlight, let sid = activeSessionID, !sid.isEmpty else { return }
        requestInFlight = true
        let appName = currentWorkAppName()
        let note = "刚收尾 · 停在 \(appName)"
        showPill(title: "正在收尾并保存断点…", badge: "", tone: .ready, actionTitle: "…")
        Task {
            await syncCookiesIfAvailable()
            let req = buildRequest(
                path: "api/life/adhd/sessions/\(sid)/end",
                method: "POST",
                jsonBody: ["status": "completed", "resume_note": note]
            )
            defer { DispatchQueue.main.async { self.requestInFlight = false } }
            do {
                let (_, resp) = try await HakoniwaAPIClient.shared.data(for: req)
                let code = resp.statusCode
                if (200..<300).contains(code) {
                    await MainActor.run {
                        self.activeSessionID = nil
                        self.activeBodyDoublingID = nil
                        self.activeEndsAt = nil
                        self.stopTickTimer()
                        self.lastCheckpointNote = note
                        self.showIdleOrCurrentPill()
                    }
                    self.refreshFromServer()
                } else {
                    await MainActor.run { self.showIdleOrCurrentPill() }
                }
            } catch {
                await MainActor.run { self.showIdleOrCurrentPill() }
            }
        }
    }

    @objc private func saveCheckpointNow() {
        guard !requestInFlight else { return }
        requestInFlight = true
        let appName = currentWorkAppName()
        let note = "停在 \(appName)"
        Task {
            await syncCookiesIfAvailable()
            let req = buildRequest(
                path: "api/life/adhd/resume-checkpoint",
                method: "POST",
                jsonBody: ["note": note, "app": appName]
            )
            defer { DispatchQueue.main.async { self.requestInFlight = false } }
            if let (_, resp) = try? await HakoniwaAPIClient.shared.data(for: req),
               (200..<300).contains(resp.statusCode) {
                await MainActor.run {
                    self.authUnauthorized = false
                    self.lastCheckpointNote = note
                    self.showPill(title: "已存断点：\(note)", badge: "", tone: .ready, actionTitle: "专注")
                }
            } else {
                await MainActor.run {
                    self.showPill(title: "断点没存上，请先登录箱庭", badge: "", tone: .muted, actionTitle: "重试")
                }
            }
        }
    }

    func refreshFromServer() {
        Task {
            await syncCookiesIfAvailable()
            let req = buildRequest(path: "api/life/adhd/active", method: "GET")
            guard let (data, resp) = try? await HakoniwaAPIClient.shared.data(for: req) else { return }
            let code = resp.statusCode
            if code == 401 || code == 403 {
                await MainActor.run {
                    self.authUnauthorized = true
                    self.activeSessionID = nil
                    self.activeBodyDoublingID = nil
                    self.activeEndsAt = nil
                    self.stopTickTimer()
                    if self.manualVisible { self.showIdleOrCurrentPill() }
                }
                return
            }
            guard code == 200, let decoded = try? JSONDecoder().decode(ActiveResponse.self, from: data) else { return }
            let bd = decoded.active_sessions.first(where: { $0.kind == "body_doubling" })
            await MainActor.run {
                self.authUnauthorized = false
                self.activeBodyDoublingID = bd?.session_id
                self.lastCheckpointNote = decoded.resume_checkpoint?.note ?? ""
                if Date() < self.userDismissedUntil && !self.manualVisible { return }
                if let primary = decoded.active_sessions.first {
                    self.activeSessionID = primary.session_id
                    let rem = primary.remaining_sec ?? 0
                    self.activeEndsAt = rem > 0 ? Date().addingTimeInterval(TimeInterval(rem)) : nil
                    let badge = primary.remaining_sec.map { self.formatRemaining($0) } ?? ""
                    let fallbackTitle = primary.kind == "departure" ? "准备出门" : (primary.kind == "wind_down" ? "今晚先收个尾" : "陪你一起做")
                    self.activeTitle = primary.title.isEmpty ? fallbackTitle : primary.title
                    self.showPill(title: self.activeTitle, badge: badge, tone: .active, actionTitle: "完成")
                    if rem > 0 { self.startTickTimer() } else { self.stopTickTimer() }
                } else {
                    self.activeSessionID = nil
                    self.activeEndsAt = nil
                    self.activeTitle = ""
                    self.stopTickTimer()
                    self.syncPublishedState(notice: "")
                    if self.manualVisible && !self.hostedByIsland {
                        self.showIdleOrCurrentPill()
                    } else {
                        self.panel?.orderOut(nil)
                    }
                }
            }
        }
    }

    // MARK: - 仅陪做期间开启的前景 App 类别感知（零 URL / 零窗口标题 / 非陪做期静默忽略）

    private func observeFrontmostApp() {
        wsActivateObserver = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didActivateApplicationNotification,
            object: nil,
            queue: .main
        ) { [weak self] note in
            guard let self, let sessionID = self.activeBodyDoublingID, !sessionID.isEmpty else { return }
            guard let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication else { return }
            let bundle = (app.bundleIdentifier ?? "").lowercased()
            let name = app.localizedName ?? ""
            let category = Self.classifyAppCategory(bundleID: bundle)
            self.postFocusCategory(sessionID: sessionID, category: category, appName: name)
        }
    }

    static func classifyAppCategory(bundleID: String) -> String {
        if bundleID.contains("xcode") || bundleID.contains("vscode") || bundleID.contains("cursor")
            || bundleID.contains("terminal") || bundleID.contains("iterm") || bundleID.contains("ghostty") {
            return "coding"
        }
        if bundleID.contains("obsidian") || bundleID.contains("notion") || bundleID.contains("pages") || bundleID.contains("word") {
            return "writing"
        }
        if bundleID.contains("bilibili") || bundleID.contains("youtube") || bundleID.contains("netflix") || bundleID.contains("tv") {
            return "video"
        }
        if bundleID.contains("twitter") || bundleID.contains("weibo") || bundleID.contains("discord") || bundleID.contains("qq") {
            return "social"
        }
        if bundleID.contains("steam") || bundleID.contains("game") {
            return "game"
        }
        return "other"
    }

    private func postFocusCategory(sessionID: String, category: String, appName: String) {
        let req = buildRequest(
            path: "api/life/adhd/focus-category",
            method: "POST",
            jsonBody: ["session_id": sessionID, "category": category, "app": appName]
        )
        HakoniwaAPIClient.shared.session.dataTask(with: req).resume()
    }

    // MARK: - 22:45 睡前跑道自动保存工作断点（绝不强锁屏）

    private func checkBedtimeRunwayCheckpoint() {
        let now = Date()
        let comps = Calendar.current.dateComponents([.year, .month, .day, .hour, .minute], from: now)
        guard comps.hour == 22, let min = comps.minute, min >= 45, min <= 55 else { return }
        let dayKey = String(format: "%04d-%02d-%02d", comps.year ?? 0, comps.month ?? 0, comps.day ?? 0)
        guard lastWindDownSavedDay != dayKey else { return }
        lastWindDownSavedDay = dayKey
        let frontApp = currentWorkAppName()
        let note = "22:45 自动留档 · 停在 \(frontApp)"
        Task {
            await syncCookiesIfAvailable()
            let req = buildRequest(
                path: "api/life/adhd/resume-checkpoint",
                method: "POST",
                jsonBody: ["note": note, "app": frontApp]
            )
            guard let (_, resp) = try? await HakoniwaAPIClient.shared.data(for: req),
                  (200..<300).contains(resp.statusCode) else {
                await MainActor.run { self.lastWindDownSavedDay = "" }
                return
            }
            await MainActor.run {
                self.lastCheckpointNote = note
                if Date() < self.userDismissedUntil && !self.manualVisible { return }
                self.showPill(title: "今晚先收个尾，断点已存好", badge: "22:45", tone: .ready, actionTitle: "专注")
                DispatchQueue.main.asyncAfter(deadline: .now() + 8) { [weak self] in
                    guard let self, !self.manualVisible, self.activeEndsAt == nil else { return }
                    self.panel?.orderOut(nil)
                }
            }
        }
    }
}
