import AppKit
import Carbon.HIToolbox
import WebKit

/// 箱庭服务端根地址（严格统一到 HakoniwaAPIClient.shared.serverBase）
let homeURL: URL = HakoniwaAPIClient.shared.serverBase

func isTrustedShellURL(_ url: URL?) -> Bool {
    HakoniwaAPIClient.shared.isTrustedOrigin(url)
}

/// 弱引用代理，打破 WKUserContentController -> handler -> webView -> configuration -> userContentController 强引用环。
private final class WeakScriptMessageHandler: NSObject, WKScriptMessageHandler {
    private weak var target: WKScriptMessageHandler?
    init(_ target: WKScriptMessageHandler) { self.target = target }
    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        target?.userContentController(userContentController, didReceive: message)
    }
}

/// 全画幅晴窗主窗：完整保留网页原版壁纸与清爽单顶栏，支持铺刘海全屏。
final class ShellWindow: NSWindow {
    var notchFull = false
    var savedFrame = NSRect.zero
    var onEscapeFullscreen: (() -> Void)?

    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { true }

    override func cancelOperation(_ sender: Any?) {
        if notchFull { onEscapeFullscreen?() }
    }
}

/// 拦截 WKWebView 未消费按键警报音并过滤浏览器右键菜单项，保持原生应用质感（同时被 test_interface_details_polish.py 断言守卫）。
final class ShellWebView: WKWebView {
    private static let browserMenuPrefixes = [
        "WKMenuItemIdentifierReload",
        "WKMenuItemIdentifierGoBack",
        "WKMenuItemIdentifierGoForward",
        "WKMenuItemIdentifierOpenLink",
        "WKMenuItemIdentifierDownload",
        "WKMenuItemIdentifierOpenImage",
        "WKMenuItemIdentifierOpenMedia",
        "WKMenuItemIdentifierOpenFrame",
        "WKMenuItemIdentifierShowHideMediaControls",
        "WKMenuItemIdentifierToggleMedia",
        "WKMenuItemIdentifierEnterVideoFullscreen",
        "WKMenuItemIdentifierInspectElement",
        "WKMenuItemIdentifierShareMenu",
    ]

    override func doCommand(by selector: Selector) {
        if selector == Selector(("noop:")) { return }
        super.doCommand(by: selector)
    }

    override func noResponder(for eventSelector: Selector) {}

    override func willOpenMenu(_ menu: NSMenu, with event: NSEvent) {
        super.willOpenMenu(menu, with: event)
        if event.modifierFlags.contains(.option) { return }
        for item in menu.items {
            let raw = item.identifier?.rawValue ?? ""
            if Self.browserMenuPrefixes.contains(where: { raw.hasPrefix($0) }) {
                menu.removeItem(item)
            }
        }
    }
}

/// 箱庭 Mac 主窗口总控（晴窗壁纸 + 原版清爽单顶栏，零底部浮岛，零独立复盘窗）：
/// 1. 完整保留 Web 空间晴窗壁纸（.sp-backdrop）与清爽单顶栏（.sp-topbar），支持顶栏空白处原生拖拽与双击缩放；
/// 2. 共享 SSO Keychain + WKHTTPCookieStoreObserver（注销即精准清除旧 token 防幽灵复登，Keychain 瞬时读取失败绝不误删有效登录）；
/// 3. 独立消费 App 深链优先静默转发，避免主窗口抢前台闪烁。
final class ShellWindowController: NSWindowController, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler, WKHTTPCookieStoreObserver {

    private static let darkBG = NSColor(srgbRed: 17 / 255, green: 17 / 255, blue: 16 / 255, alpha: 1)
    private static let lightBG = NSColor(srgbRed: 248 / 255, green: 246 / 255, blue: 241 / 255, alpha: 1)

    let webView: ShellWebView

    private var isLightAppearance = false
    private var trustedDocumentReady = false
    private var pendingTaskThreadID: Int?
    private var ssoBootstrapDone = false
    private var isInjectingSSOCookie = false
    private var userLoggedOut = false
    private var lastSyncedSSOToken: String?
    private var lastSyncedSSOUpdatedAt: TimeInterval = 0

    private static let standaloneAppSchemes: [String: (scheme: String, label: String)] = [
        "books": ("shuxi", "书箱"),
        "cinema": ("hkcinema", "影厅"),
        "gallery": ("hkgallery", "看图"),
        "mail": ("hkmail", "信箱"),
        "music": ("yinqi", "音栖"),
    ]

    static let shimSource: String = {
        guard let url = Bundle.main.url(forResource: "shim", withExtension: "js"),
              let text = try? String(contentsOf: url, encoding: .utf8) else {
            return ""
        }
        return text
    }()

    init() {
        let cfg = WKWebViewConfiguration()
        cfg.websiteDataStore = .default()
        cfg.preferences.setValue(true, forKey: "developerExtrasEnabled")
        let wv = ShellWebView(frame: .zero, configuration: cfg)
        wv.setValue(false, forKey: "drawsBackground")
        wv.allowsBackForwardNavigationGestures = false
        wv.allowsMagnification = false
        wv.allowsLinkPreview = false
        self.webView = wv

        let win = ShellWindow(
            contentRect: NSRect(x: 0, y: 0, width: 1240, height: 820),
            styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
            backing: .buffered,
            defer: false
        )
        win.title = "箱庭"
        win.titleVisibility = .hidden
        win.titlebarAppearsTransparent = true
        win.minSize = NSSize(width: 720, height: 480)
        win.backgroundColor = Self.darkBG
        win.isMovableByWindowBackground = false
        win.setFrameAutosaveName("HakoniwaMainWindowV2")
        win.isReleasedWhenClosed = false
        win.center()

        super.init(window: win)
        win.delegate = self
        win.onEscapeFullscreen = { [weak self] in self?.toggleNotchFullscreen() }

        wv.navigationDelegate = self
        wv.uiDelegate = self
        wv.configuration.userContentController.add(WeakScriptMessageHandler(self), name: "hkShell")
        wv.configuration.websiteDataStore.httpCookieStore.add(self)
        installShim()

        let root = NSView(frame: win.contentLayoutRect)
        root.wantsLayer = true
        wv.frame = root.bounds
        wv.autoresizingMask = [.width, .height]
        root.addSubview(wv)
        win.contentView = root

        if let stored = HKSSOTokenFingerprintStore.load() {
            lastSyncedSSOUpdatedAt = stored.updatedAt
        }

        // 先尝试注入共享 SSO Cookie 再加载首页，避免首次打开跳登录页
        bootstrapSharedSSOAndLoadHome()
    }

    required init?(coder: NSCoder) { fatalError("不从 nib 建") }

    private var shellWindow: ShellWindow { window as! ShellWindow }

    private var topInset: CGFloat {
        shellWindow.notchFull ? max(36, shellWindow.screen?.safeAreaInsets.top ?? 36) : 0
    }

    private var pageStateJSON: String {
        "{\"top\":\(Int(topInset)),\"full\":\(shellWindow.notchFull)}"
    }

    private func installShim() {
        let ucc = webView.configuration.userContentController
        ucc.removeAllUserScripts()
        let js = Self.shimSource.replacingOccurrences(of: "__STATE__", with: pageStateJSON)
        ucc.addUserScript(WKUserScript(source: js, injectionTime: .atDocumentStart, forMainFrameOnly: true))
    }

    private func pushStateToPage() {
        installShim()
        webView.evaluateJavaScript("window.__hkShell && window.__hkShell.set(\(pageStateJSON))")
    }

    // MARK: - 姿态切换与原生命令

    func openPosture(_ id: String, query: String? = nil) {
        let safe = id.filter { $0.isLetter || $0.isNumber || $0 == "_" || $0 == "-" }
        guard !safe.isEmpty else { return }
        showWindow(nil)
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        if let query, !query.isEmpty {
            let cleanQ = query.replacingOccurrences(of: "'", with: "")
            webView.evaluateJavaScript("location.hash = '#/space/\(safe)?\(cleanQ)';")
        } else {
            webView.evaluateJavaScript("if (window.__hkSpaceShell?.switchPosture) window.__hkSpaceShell.switchPosture('\(safe)'); else location.hash = '#/space/\(safe)';")
        }
    }

    func openTalk(threadID: Int? = nil) {
        showWindow(nil)
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        if let tid = threadID, tid > 0 {
            if trustedDocumentReady {
                pendingTaskThreadID = nil
                webView.evaluateJavaScript("location.hash = '#/space/talk?thread=\(tid)';")
            } else {
                pendingTaskThreadID = tid
            }
        } else {
            pendingTaskThreadID = nil
            webView.evaluateJavaScript("if (window.__hkSpaceShell?.switchPosture) window.__hkSpaceShell.switchPosture('talk'); else location.hash = '#/space/talk';")
        }
    }

    func openDecide() {
        showWindow(nil)
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        webView.evaluateJavaScript("window.__hkSpaceShell?.openDecide && window.__hkSpaceShell.openDecide();")
    }

    func openCellar() {
        showWindow(nil)
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        webView.evaluateJavaScript("window.__hkSpaceShell?.openCellar && window.__hkSpaceShell.openCellar();")
    }

    func openWebSettings() {
        showWindow(nil)
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        webView.evaluateJavaScript("window.__hkSpaceShell?.openSettings && window.__hkSpaceShell.openSettings();")
    }

    func summonQuickChat() {
        NotchIslandModule.shared.summonXiaoxiaCurtain(focusInput: true)
    }

    func toggleNotchFullscreen() {
        let win = shellWindow
        if win.notchFull {
            win.notchFull = false
            win.styleMask = [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView]
            win.level = .normal
            NSApp.presentationOptions = []
            if !win.savedFrame.isEmpty {
                win.setFrame(win.savedFrame, display: true, animate: true)
            }
            NotchIslandModule.shared.setAppInNotchFullscreen(false)
        } else {
            guard let screen = win.screen ?? NSScreen.main else { return }
            win.savedFrame = win.frame
            win.notchFull = true
            win.styleMask = [.borderless]
            win.level = .normal
            NSApp.presentationOptions = [.autoHideDock, .autoHideMenuBar]
            win.setFrame(screen.frame, display: true, animate: true)
            NotchIslandModule.shared.setAppInNotchFullscreen(true)
        }
        pushStateToPage()
    }

    // MARK: - 独立消费 App 深链转发（冷启动前静默转发，避免主窗口闪烁）

    private func extractDeepLinkTarget(_ url: URL) -> String {
        let rawHost = (url.host ?? "").lowercased()
        let pathParts = url.path.split(separator: "/").map { String($0).lowercased() }
        if rawHost == "space", let first = pathParts.first {
            return first
        }
        return rawHost.isEmpty ? (pathParts.first ?? "") : rawHost
    }

    private func buildStandaloneForwardURL(consumer: String, originalURL: URL) -> URL? {
        guard let info = Self.standaloneAppSchemes[consumer] else { return nil }
        var forward = URLComponents(url: originalURL, resolvingAgainstBaseURL: false) ?? URLComponents()
        forward.scheme = info.scheme
        let host = originalURL.host?.lowercased() ?? ""
        let parts = originalURL.path.split(separator: "/").map(String.init)
        if host == "space", parts.first?.lowercased() == consumer {
            let tail = Array(parts.dropFirst())
            forward.host = tail.first ?? ""
            forward.path = tail.count > 1 ? "/" + tail.dropFirst().joined(separator: "/") : ""
        } else if host == consumer {
            forward.host = parts.first ?? ""
            forward.path = parts.count > 1 ? "/" + parts.dropFirst().joined(separator: "/") : ""
        }
        return forward.url
    }

    func tryForwardStandaloneDeepLink(_ url: URL) -> Bool {
        guard url.scheme?.lowercased() == "hakoniwa" else { return false }
        let target = extractDeepLinkTarget(url)
        guard Self.standaloneAppSchemes[target] != nil,
              let targetURL = buildStandaloneForwardURL(consumer: target, originalURL: url),
              NSWorkspace.shared.urlForApplication(toOpen: targetURL) != nil else {
            return false
        }
        return NSWorkspace.shared.open(targetURL)
    }

    func handleDeepLink(_ url: URL) {
        guard url.scheme?.lowercased() == "hakoniwa" else { return }
        let comps = URLComponents(url: url, resolvingAgainstBaseURL: false)
        let qItems = comps?.queryItems ?? []
        let target = extractDeepLinkTarget(url)

        if let info = Self.standaloneAppSchemes[target] {
            if tryForwardStandaloneDeepLink(url) { return }
            let webFallback = URL(string: "#/space/\(target)", relativeTo: homeURL)?.absoluteURL ?? homeURL
            NSWorkspace.shared.open(webFallback)
            if let win = window {
                let alert = NSAlert()
                alert.messageText = "未安装「\(info.label)」独立应用"
                alert.informativeText = "已改用浏览器为你打开箱庭网页版对应页面。"
                alert.addButton(withTitle: "好")
                alert.beginSheetModal(for: win)
            }
            return
        }

        switch target {
        case "talk", "chat", "ask", "task", "tasks":
            let pathTailID = url.path.split(separator: "/").last.flatMap { Int($0) }
            let tid = qItems.first(where: { $0.name == "thread" || $0.name == "id" })?.value.flatMap(Int.init) ?? pathTailID
            openTalk(threadID: tid)
        case "review", "bookmark":
            openPosture("review", query: comps?.percentEncodedQuery)
        case "call", "voice-call":
            // 外部深链仅展示待接通通话面板，绝不静默启动麦克风录音（必须由用户点击接通）
            NotchIslandModule.shared.openVoiceCallCurtainWithoutDialing()
        case "quick-capture":
            NotchIslandModule.shared.summonXiaoxiaCurtain(focusInput: true)
        case "t3", "workshop":
            openPosture("workshop", query: comps?.percentEncodedQuery)
        case "desk", "calendar", "economy", "projects", "fleet", "atelier", "growth":
            openPosture(target, query: comps?.percentEncodedQuery)
        default:
            openPosture("talk")
        }
    }

    // MARK: - 外观与网页推送

    private func applyAppearance(light: Bool) {
        isLightAppearance = light
        window?.appearance = NSAppearance(named: light ? .aqua : .darkAqua)
        window?.backgroundColor = light ? Self.lightBG : Self.darkBG
    }

    func pushSystemInfoToPage(_ payload: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: payload),
              let json = String(data: data, encoding: .utf8) else { return }
        DispatchQueue.main.async { [weak self] in
            guard let self, self.trustedDocumentReady, isTrustedShellURL(self.webView.url) else { return }
            self.webView.evaluateJavaScript("window.__hkShell && window.__hkShell.onSystemInfo && window.__hkShell.onSystemInfo(\(json))")
        }
    }

    func pushNotchPrefsToPage(_ payload: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: payload),
              let json = String(data: data, encoding: .utf8) else { return }
        DispatchQueue.main.async { [weak self] in
            guard let self, self.trustedDocumentReady, isTrustedShellURL(self.webView.url) else { return }
            self.webView.evaluateJavaScript("window.__hkShell && window.__hkShell.onNotchPrefs && window.__hkShell.onNotchPrefs(\(json))")
        }
    }

    // MARK: - WKScriptMessageHandler

    func userContentController(_ ucc: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.name == "hkShell", let body = message.body as? [String: Any] else { return }
        let isTrustedMainFrame = (message.webView === webView)
            && message.frameInfo.isMainFrame
            && isTrustedShellURL(message.frameInfo.request.url)

        if let err = body["webauthnError"] as? String { NSLog("箱庭 webauthn: %@", err) }
        if let mode = body["appearance"] as? String { applyAppearance(light: mode == "light") }
        if (body["windowDrag"] as? Bool) == true, !shellWindow.notchFull, let ev = NSApp.currentEvent {
            window?.performDrag(with: ev)
        }
        if (body["windowZoom"] as? Bool) == true, !shellWindow.notchFull {
            window?.performZoom(nil)
        }
        if let st = body["shellStatus"] as? [String: Any], isTrustedMainFrame {
            if let a = st["appearance"] as? String { applyAppearance(light: a == "light") }
        }
        if let m = body["musicState"] as? [String: Any], isTrustedMainFrame {
            MusicWidgetBridge.shared.handleWebMessage(m, webView: webView)
        }
        if let s = body["sfx"] as? [String: Any] {
            let kind = (s["kind"] as? String) ?? "tab"
            let index = (s["index"] as? NSNumber)?.intValue ?? 0
            let duck = (s["duck"] as? Bool) ?? false
            WoodSfx.shared.play(kind: kind, index: index, duck: duck)
        }
        if let sys = body["systemInfo"] as? [String: Any], isTrustedMainFrame {
            if (sys["action"] as? String) == "get" {
                SystemMonitorModule.shared.requestSystemInfoForWeb()
            }
        }
        if let np = body["notchPrefs"] as? [String: Any], isTrustedMainFrame {
            switch np["action"] as? String {
            case "get":
                pushNotchPrefsToPage(NotchIslandModule.shared.currentPrefsPayload())
            case "set":
                if let patch = np["patch"] as? [String: Any] {
                    NotchIslandModule.shared.applyPrefsPatch(patch)
                    pushNotchPrefsToPage(NotchIslandModule.shared.currentPrefsPayload())
                }
            case "preview":
                NotchIslandModule.shared.previewFromSettings()
            default: break
            }
        }
        if let mod = body["module"] as? [String: Any],
           let id = mod["id"] as? String,
           let enabled = mod["enabled"] as? Bool,
           isTrustedMainFrame {
            HKModuleManager.shared.setEnabled(id, enabled)
            SystemMonitorModule.shared.requestSystemInfoForWeb()
        }
        if let want = body["fullscreen"] as? Bool, want != shellWindow.notchFull {
            toggleNotchFullscreen()
        }
    }

    // MARK: - 跨端共享 SSO（安全区分 Keychain 瞬时读取错误与真实条目缺失）

    private func bootstrapSharedSSOAndLoadHome() {
        let initialURL = URL(string: "#/space/talk", relativeTo: homeURL)?.absoluteURL ?? homeURL
        guard !ssoBootstrapDone else {
            webView.load(URLRequest(url: initialURL))
            return
        }
        ssoBootstrapDone = true
        let result = HakoniwaSharedSessionStore.shared.loadWithStatus(matchingServer: homeURL.absoluteString)
        guard case let .found(session) = result else {
            webView.load(URLRequest(url: initialURL))
            return
        }
        injectSessionCookieIntoWebView(session) { [weak self] in
            guard let self else { return }
            self.lastSyncedSSOToken = session.token
            self.lastSyncedSSOUpdatedAt = session.updatedAt
            HKSSOTokenFingerprintStore.save(token: session.token, updatedAt: session.updatedAt)
            HakoniwaAPIClient.shared.updateSyncedSessionCookie(name: session.cookieName, value: session.token)
            self.webView.load(URLRequest(url: initialURL))
        }
    }

    func syncSharedSSOIfNeeded() {
        if userLoggedOut { return }
        let result = HakoniwaSharedSessionStore.shared.loadWithStatus(matchingServer: homeURL.absoluteString)
        switch result {
        case .error:
            // Keychain 瞬时读取失败绝不误删当前有效 WKWebView 登录态！
            return
        case .mismatchedServer:
            return
        case .notFound:
            // 若曾同步过，先尝试把 WKWebView 内依然有效的登录态回写，不无端清除
            exportWebViewCookiesToSharedSSO()
            return
        case .found(let session):
            if session.token == lastSyncedSSOToken && session.updatedAt <= lastSyncedSSOUpdatedAt {
                return
            }
            if let stored = HKSSOTokenFingerprintStore.load(),
               HKSSOTokenFingerprintStore.matches(token: session.token, storedHash: stored.tokenHash),
               session.updatedAt <= stored.updatedAt {
                lastSyncedSSOToken = session.token
                lastSyncedSSOUpdatedAt = stored.updatedAt
                return
            }
            injectSessionCookieIntoWebView(session) { [weak self] in
                guard let self else { return }
                self.lastSyncedSSOToken = session.token
                self.lastSyncedSSOUpdatedAt = session.updatedAt
                HKSSOTokenFingerprintStore.save(token: session.token, updatedAt: session.updatedAt)
                HakoniwaAPIClient.shared.updateSyncedSessionCookie(name: session.cookieName, value: session.token)
            }
        }
    }

    func cookiesDidChange(in cookieStore: WKHTTPCookieStore) {
        guard !isInjectingSSOCookie, trustedDocumentReady else { return }
        let host = homeURL.host?.lowercased() ?? ""
        cookieStore.getAllCookies { [weak self] cookies in
            guard let self else { return }
            let sessionCookie = cookies.first { c in
                let d = c.domain.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: "."))
                return d == host
                    && (c.name == HakoniwaSharedSession.defaultCookieName || c.name == HakoniwaSharedSession.oidcCookieName)
                    && !c.value.isEmpty
            }
            DispatchQueue.main.async {
                if let sc = sessionCookie {
                    self.userLoggedOut = false
                    if sc.value != self.lastSyncedSSOToken {
                        self.lastSyncedSSOToken = sc.value
                        let ts = Date().timeIntervalSince1970
                        self.lastSyncedSSOUpdatedAt = ts
                        HKSSOTokenFingerprintStore.save(token: sc.value, updatedAt: ts)
                        HakoniwaAPIClient.shared.updateSyncedSessionCookie(name: sc.name, value: sc.value)
                        _ = HakoniwaSharedSessionStore.shared.saveToken(
                            sc.value,
                            cookieName: sc.name,
                            serverURL: homeURL.absoluteString,
                            deviceName: Host.current().localizedName
                        )
                    }
                } else if let prevToken = self.lastSyncedSSOToken, !prevToken.isEmpty {
                    // 网页/OIDC 明确清除了会话 Cookie → 精准清理共享 SSO 与原生缓存，防下次启动幽灵复登！
                    self.userLoggedOut = true
                    self.lastSyncedSSOToken = nil
                    self.lastSyncedSSOUpdatedAt = 0
                    HKSSOTokenFingerprintStore.clear()
                    HakoniwaSharedSessionStore.shared.clear(matchingToken: prevToken)
                    HakoniwaAPIClient.shared.clearSyncedCookies(suppressFallback: true)
                    VoiceCallEngine.shared.endCall()
                }
            }
        }
    }

    private func injectSessionCookieIntoWebView(_ session: HakoniwaSharedSession, completion: @escaping () -> Void) {
        guard let host = homeURL.host else { completion(); return }
        var props: [HTTPCookiePropertyKey: Any] = [
            .domain: host,
            .path: "/",
            .name: session.cookieName,
            .value: session.token,
            .version: 0,
            HTTPCookiePropertyKey("HttpOnly"): true,
        ]
        if homeURL.scheme?.lowercased() == "https" {
            props[.secure] = "TRUE"
        }
        guard let cookie = HTTPCookie(properties: props) else { completion(); return }
        isInjectingSSOCookie = true
        webView.configuration.websiteDataStore.httpCookieStore.setCookie(cookie) { [weak self] in
            DispatchQueue.main.async {
                self?.isInjectingSSOCookie = false
                completion()
            }
        }
    }

    private func exportWebViewCookiesToSharedSSO() {
        let host = homeURL.host?.lowercased() ?? ""
        webView.configuration.websiteDataStore.httpCookieStore.getAllCookies { [weak self] cookies in
            guard let self else { return }
            let sessionCookie = cookies.first { c in
                let d = c.domain.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: "."))
                return d == host
                    && (c.name == HakoniwaSharedSession.defaultCookieName || c.name == HakoniwaSharedSession.oidcCookieName)
                    && !c.value.isEmpty
            }
            guard let sc = sessionCookie else { return }
            if sc.value == self.lastSyncedSSOToken { return }
            self.lastSyncedSSOToken = sc.value
            let ts = Date().timeIntervalSince1970
            self.lastSyncedSSOUpdatedAt = ts
            HKSSOTokenFingerprintStore.save(token: sc.value, updatedAt: ts)
            HakoniwaAPIClient.shared.updateSyncedSessionCookie(name: sc.name, value: sc.value)
            _ = HakoniwaSharedSessionStore.shared.saveToken(
                sc.value,
                cookieName: sc.name,
                serverURL: homeURL.absoluteString,
                deviceName: Host.current().localizedName
            )
        }
    }

    // MARK: - WKNavigationDelegate / WKUIDelegate

    func webView(_ webView: WKWebView, didCommit navigation: WKNavigation!) {
        trustedDocumentReady = isTrustedShellURL(webView.url)
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        trustedDocumentReady = isTrustedShellURL(webView.url)
        if trustedDocumentReady {
            exportWebViewCookiesToSharedSSO()
            if let tid = pendingTaskThreadID {
                pendingTaskThreadID = nil
                webView.evaluateJavaScript("location.hash = '#/space/talk?thread=\(tid)';")
            }
            Task { @MainActor in
                await HakoniwaAPIClient.shared.syncCookies(from: webView)
                ADHDNotchController.shared.refreshFromServer()
                await NotchCurtainClient.shared.refreshAll()
            }
        }
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction) async -> WKNavigationActionPolicy {
        guard let url = navigationAction.request.url else { return .allow }
        if url.scheme?.lowercased() == "hakoniwa" {
            handleDeepLink(url)
            return .cancel
        }
        if isTrustedShellURL(url) || url.scheme == "about" {
            return .allow
        }
        if navigationAction.targetFrame?.isMainFrame == true,
           url.scheme == "https" || url.scheme == "http" {
            NSWorkspace.shared.open(url)
            return .cancel
        }
        return .allow
    }

    func webView(
        _ webView: WKWebView,
        requestMediaCapturePermissionFor origin: WKSecurityOrigin,
        initiatedByFrame frame: WKFrameInfo,
        type: WKMediaCaptureType,
        decisionHandler: @escaping (WKPermissionDecision) -> Void
    ) {
        let trustedHost = homeURL.host?.lowercased() ?? ""
        if origin.host.lowercased() == trustedHost && (origin.protocol == "https" || trustedHost == "127.0.0.1") {
            decisionHandler(.grant)
        } else {
            decisionHandler(.deny)
        }
    }

    func prepareForQuit() {
        webView.configuration.websiteDataStore.httpCookieStore.remove(self)
        webView.configuration.userContentController.removeScriptMessageHandler(forName: "hkShell")
    }
}
