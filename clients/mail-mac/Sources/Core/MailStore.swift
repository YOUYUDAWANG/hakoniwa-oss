import AppKit
import Foundation
import Observation
import UserNotifications

enum MailAppearanceMode: String, CaseIterable, Identifiable, Sendable {
    case system
    case light
    case dark

    var id: String { rawValue }
    var label: String {
        switch self {
        case .system: return "跟随系统"
        case .light: return "浅色纸面"
        case .dark: return "暖黑暗房"
        }
    }
}

enum MailReaderTheme: String, CaseIterable, Identifiable, Sendable {
    case auto
    case paper
    case dark

    var id: String { rawValue }
    var label: String {
        switch self {
        case .auto: return "跟随系统"
        case .paper: return "原纸白"
        case .dark: return "暗房"
        }
    }
}

enum MailListDensity: String, CaseIterable, Identifiable, Sendable {
    case compact
    case comfortable
    case spacious

    var id: String { rawValue }
    var label: String {
        switch self {
        case .compact: return "紧凑"
        case .comfortable: return "标准"
        case .spacious: return "舒展"
        }
    }

    var previewLines: Int {
        switch self {
        case .compact: return 0
        case .comfortable: return 1
        case .spacious: return 2
        }
    }
}

struct MailToastMessage: Identifiable, Equatable, Sendable {
    let id = UUID()
    let text: String
    let isError: Bool
}

struct MailPendingUndoSend: Identifiable, Equatable, Sendable {
    let id: Int  // outboxID
    let subject: String
    let recipients: String
    let sendAfter: Date
    var remainingSeconds: Int
}

struct MailUndoItem: Equatable, Sendable {
    let account: String
    let threadKey: String
    let threadID: String
}

struct MailUndoRecord: Equatable, Sendable {
    let items: [MailUndoItem]
    let undoAction: String
    let label: String

    init(account: String, threadKey: String, threadID: String, undoAction: String, label: String) {
        self.items = [MailUndoItem(account: account, threadKey: threadKey, threadID: threadID)]
        self.undoAction = undoAction
        self.label = label
    }

    init(items: [MailUndoItem], undoAction: String, label: String) {
        self.items = items
        self.undoAction = undoAction
        self.label = label
    }

    static func reverseAction(for action: String) -> (undoAction: String, label: String)? {
        switch action {
        case "archive": return ("unarchive", "已撤销归档")
        case "unarchive": return ("archive", "已重新归档")
        case "trash": return ("untrash", "已从废纸篓恢复")
        case "untrash": return ("trash", "已重新移入废纸篓")
        case "read": return ("unread", "已撤销标为已读")
        case "unread": return ("read", "已撤销标为未读")
        case "snooze": return ("unsnooze", "已取消延后")
        case "wait_reply": return ("clear_wait", "已取消等回复追踪")
        default: return nil
        }
    }
}

enum MailOutboxSelection: Hashable, Sendable {
    case cloud(Int)
    case localDraft(String)
}

/// 焦点与窗口上下文判断：供菜单快捷键与本地按键监视器共享，确保输入框打字、写信窗或非模态设置窗永不被主窗快捷键劫持
@MainActor
enum MailFocusGuard {
    static func isComposerWindow(_ window: NSWindow?) -> Bool {
        guard let window else { return false }
        if window.identifier?.rawValue.contains("composer") == true { return true }
        if window.contentView?.identifier?.rawValue == "hkmail-composer-root" { return true }
        return false
    }

    static func isSettingsWindow(_ window: NSWindow?) -> Bool {
        guard let window else { return false }
        let rawID = window.identifier?.rawValue.lowercased() ?? ""
        if rawID.contains("settings") || rawID.contains("preferences") { return true }
        if window.contentView?.identifier?.rawValue == "hkmail-settings-root" { return true }
        return false
    }

    static func isAuxiliaryWindow(_ window: NSWindow?) -> Bool {
        isComposerWindow(window) || isSettingsWindow(window)
    }

    static var isComposerWindowKey: Bool {
        isComposerWindow(NSApp?.keyWindow)
    }

    static var isAuxiliaryWindowKey: Bool {
        isAuxiliaryWindow(NSApp?.keyWindow)
    }

    static func isTypingResponder(_ responder: NSResponder?) -> Bool {
        guard let responder else { return false }
        if responder is NSTextView || responder is NSTextField || responder is NSSearchField {
            return true
        }
        let name = String(describing: type(of: responder))
        return name.contains("TextView") || name.contains("TextField") || name.contains("FieldEditor") || name.contains("TextInput")
    }

    static var isTypingInKeyWindow: Bool {
        guard let keyWin = NSApp?.keyWindow else { return false }
        if keyWin.sheetParent != nil { return true }
        return isTypingResponder(keyWin.firstResponder)
    }
}

/// 候选列表键盘导航纯辅助（写信窗悬浮联系人列表 / 命令面板共享）
enum MailListCursor {
    static func moved(current: Int, delta: Int, count: Int) -> Int {
        guard count > 0 else { return 0 }
        let base = (current >= 0 && current < count) ? current : 0
        return (base + delta % count + count) % count
    }
}

/// 独立观察的浮层状态：每 0.5 秒倒计时滴答和 Toast 变化只重绘底部小胶囊，绝不牵连三栏主视图！
@Observable
@MainActor
final class MailOverlayState {
    var undoSends: [MailPendingUndoSend] = []
    var toast: MailToastMessage?
}

@Observable
@MainActor
final class MailStore {
    // MARK: - Core Services
    let auth: MailAuthManager
    let api: MailAPIClient
    let cache: MailOfflineCache
    let overlay = MailOverlayState()

    // MARK: - Auth & Connection State
    var authStatus: MailAuthStatus = .checking
    var authBusy = false
    var authError: String?
    var serverAuthProbe: MailServerAuthState?
    var isOfflineFallback = false
    var isLiveStreamConnected = false

    // MARK: - Navigation & Filter State
    var selectedTab: MailTab = .todo
    var selectedAccount: String = "all" // "all" or account email
    var searchQuery: String = ""
    var isRemoteSearchMode = false
    var unreadOnly = false
    var hasAttachmentOnly = false
    var bundleGrouped = true
    var activeBundleDomain: String = ""
    var activeBundleDisplayName: String = ""

    // MARK: - Data State (预分组，渲染期零遍历重算)
    var accounts: [MailAccount] = []
    var primaryAccountEmail: String = ""
    var syncState: MailSyncState = .empty
    var counts: MailTabCounts = MailTabCounts()
    var threads: [MailThreadSummary] = []
    var groupedSections: [MailThreadSection] = []
    var clusters: [MailBundleCluster] = []
    var hasMore = false
    var nextOffset = 0
    var outbox: MailOutboxResponse = .empty
    var localDrafts: [MailLocalDraft] = []
    var flaggedThreadsByID: [String: MailThreadSummary] = [:]
    var remoteSearchErrors: [MailRemoteSearchError] = []
    /// 跨午夜递增标记，驱动列表相对时间与「今天/昨天/本周」分组实时刷新
    var currentDayStamp: Int = 0
    /// 按 threadID 缓存未发送的底部快回草稿，切换邮件后自动恢复
    var quickReplyDraftsByThread: [String: String] = [:]

    // MARK: - Selection & Multi-Select
    var selectedThreadID: String?
    var selectedOutboxID: Int?
    var selectedLocalDraftKey: String?
    var multiSelectedIDs: Set<String> = []
    /// 标志是否通过 ⌘A 全选了「当前视图全部邮件（含未展开分页）」
    var allInCurrentViewSelected = false
    var isMarkingAllRead = false

    // MARK: - Reader State
    var currentDetail: MailThreadDetail?
    var isLoadingList = false
    var isRefreshingSync = false
    var isLoadingMore = false
    var isLoadingDetail = false
    var listError: String?
    var detailError: String?
    var showImagesForCurrentThread = false
    var readerTheme: MailReaderTheme = .auto {
        didSet { UserDefaults.standard.set(readerTheme.rawValue, forKey: "hk.mail.readerTheme") }
    }
    var listDensity: MailListDensity = .comfortable {
        didSet { UserDefaults.standard.set(listDensity.rawValue, forKey: "hk.mail.listDensity") }
    }
    var showListAvatars: Bool = false {
        didSet { UserDefaults.standard.set(showListAvatars, forKey: "hk.mail.showListAvatars") }
    }
    var mailSignature: String = "" {
        didSet { UserDefaults.standard.set(mailSignature, forKey: "hk.mail.signature") }
    }
    var signaturesByAccount: [String: String] = [:] {
        didSet { UserDefaults.standard.set(signaturesByAccount, forKey: "hk.mail.signaturesByAccount") }
    }
    var appearanceMode: MailAppearanceMode = .system {
        didSet {
            UserDefaults.standard.set(appearanceMode.rawValue, forKey: "hk.mail.appearanceMode")
            applyWindowAppearance()
        }
    }
    var translationsByMsgID: [String: [String: String]] = [:]
    var translationModeByMsgID: [String: MailTranslationMode] = [:]
    var translatingMsgIDs: Set<String> = []
    var trustedLinkHosts: Set<String> = []
    var forcePaperMsgIDs: Set<String> = []
    var forceDarkMsgIDs: Set<String> = []
    @ObservationIgnored var measuredHTMLHeights: [String: CGFloat] = [:]

    // MARK: - UI Overlays, Sheets & Shortcuts
    var showCommandPalette = false
    var showShieldSheet = false
    var showAccountsSheet = false
    var showShortcutsSheet = false
    var showSettingsSheet = false
    var requestOpenSettingsToken = 0
    var requestSearchFocusToken = 0
    var requestInMessageFindToken = 0
    var requestQuickReplyFocusToken = 0
    var requestSnoozePopoverToken = 0
    var requestWaitReplyPopoverToken = 0
    var requestToggleSidebarToken = 0
    var requestToggleHeadersToken = 0
    var dismissQuickReplyToken = 0
    @ObservationIgnored var undoStack: [MailUndoRecord] = []
    var readerFontScale: Double = 1.0 {
        didSet {
            let clamped = max(0.85, min(1.5, readerFontScale))
            if clamped != readerFontScale { readerFontScale = clamped; return }
            UserDefaults.standard.set(readerFontScale, forKey: "hk.mail.readerFontScale")
        }
    }
    var pendingComposeSeed: MailComposeDraftSeed?
    var pendingDeepLinkURL: URL?
    var openComposerWindowHandler: ((MailComposeDraftSeed) -> Void)?

    // MARK: - L1 In-Memory Hot Caches (0ms instant switch & J/K prefetch)
    @ObservationIgnored private var tabMemoryCache: [String: MailThreadsResponse] = [:]
    @ObservationIgnored private var detailMemoryCache: [String: MailThreadDetail] = [:]
    @ObservationIgnored private var detailMemoryOrder: [String] = []
    @ObservationIgnored private let maxMemoryDetails = 60
    @ObservationIgnored private var prefetchInFlight: Set<String> = []

    // MARK: - Concurrency & Anti-Storm Guards
    @ObservationIgnored private var listRequestSeq = 0
    @ObservationIgnored private var detailRequestSeq = 0
    @ObservationIgnored private var detailSelectTask: Task<Void, Never>?
    @ObservationIgnored private var sseTask: Task<Void, Never>?
    @ObservationIgnored private var sseDebounceTask: Task<Void, Never>?
    @ObservationIgnored private var pollTask: Task<Void, Never>?
    @ObservationIgnored private var undoTimers: [Int: Task<Void, Never>] = [:]
    @ObservationIgnored private var toastDismissTask: Task<Void, Never>?
    @ObservationIgnored private var searchDebounceTask: Task<Void, Never>?
    @ObservationIgnored private var suppressSSEUntil: Date = .distantPast
    @ObservationIgnored private var notifiedThreadKeys: Set<String> = []
    @ObservationIgnored private var initialNotifiedSeeded = false
    @ObservationIgnored private var wakeObservers: [NSObjectProtocol] = []
    @ObservationIgnored private var lastWakeSyncAt: Date = .distantPast
    @ObservationIgnored private var lastKnownCalendarDay: DateComponents = Calendar.current.dateComponents([.year, .month, .day], from: Date())
    @ObservationIgnored private var workspaceReady = false

    init(
        auth: MailAuthManager = MailAuthManager(),
        cache: MailOfflineCache = MailOfflineCache(),
        api: MailAPIClient? = nil
    ) {
        self.auth = auth
        self.api = api ?? MailAPIClient(auth: auth)
        self.cache = cache
        if let savedReader = UserDefaults.standard.string(forKey: "hk.mail.readerTheme"),
           let mode = MailReaderTheme(rawValue: savedReader) {
            self.readerTheme = mode
        }
        if let savedDensity = UserDefaults.standard.string(forKey: "hk.mail.listDensity"),
           let density = MailListDensity(rawValue: savedDensity) {
            self.listDensity = density
        }
        self.showListAvatars = UserDefaults.standard.bool(forKey: "hk.mail.showListAvatars")
        self.mailSignature = UserDefaults.standard.string(forKey: "hk.mail.signature") ?? ""
        if let savedPerAcct = UserDefaults.standard.dictionary(forKey: "hk.mail.signaturesByAccount") as? [String: String] {
            self.signaturesByAccount = savedPerAcct
        }
        if let savedApp = UserDefaults.standard.string(forKey: "hk.mail.appearanceMode"),
           let mode = MailAppearanceMode(rawValue: savedApp) {
            self.appearanceMode = mode
        }
        let savedScale = UserDefaults.standard.double(forKey: "hk.mail.readerFontScale")
        if savedScale >= 0.85 && savedScale <= 1.5 {
            self.readerFontScale = savedScale
        }
    }

    var isSignedIn: Bool { authStatus.isSignedIn }

    var hasActiveModalSheet: Bool {
        showCommandPalette || showShieldSheet || showAccountsSheet || showShortcutsSheet || showSettingsSheet
    }

    var isShowingBundleClusters: Bool {
        selectedTab == .bundle
            && bundleGrouped
            && activeBundleDomain.isEmpty
            && searchQuery.trimmingCharacters(in: .whitespaces).isEmpty
            && !clusters.isEmpty
    }

    /// 上下文保护：仅当处于会话列表视图、未展示平台聚合卡片且有真实选中会话时，才允许快捷键删改邮件
    var canActOnSelectedThread: Bool {
        guard isSignedIn, selectedTab.isThreadTab, !isShowingBundleClusters else { return false }
        if !multiSelectedIDs.isEmpty { return true }
        return selectedThreadSummary != nil
    }

    func signature(for account: String) -> String {
        let key = account.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if !key.isEmpty, let custom = signaturesByAccount[key]?.trimmingCharacters(in: .whitespacesAndNewlines), !custom.isEmpty {
            return custom
        }
        return mailSignature.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    func setSignature(_ value: String, for account: String) {
        let key = account.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !key.isEmpty else { return }
        if value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            signaturesByAccount.removeValue(forKey: key)
        } else {
            signaturesByAccount[key] = value
        }
    }

    func isFlagged(_ threadID: String) -> Bool {
        flaggedThreadsByID[threadID] != nil
    }

    func toggleFlag(on summary: MailThreadSummary? = nil) {
        guard let target = summary ?? selectedThreadSummary else { return }
        if flaggedThreadsByID[target.id] != nil {
            flaggedThreadsByID.removeValue(forKey: target.id)
            showToast("已取消旗标")
        } else {
            flaggedThreadsByID[target.id] = target
            showToast("已添加旗标")
        }
        counts.flagged = flaggedThreadsByID.count
        let snapshot = flaggedThreadsByID
        Task { await cache.saveFlaggedThreads(snapshot) }
        if selectedTab == .flagged {
            reloadFlaggedView()
        }
    }

    func toggleFlagSelectedOrCurrent() {
        if !multiSelectedIDs.isEmpty {
            let targets = threads.filter { multiSelectedIDs.contains($0.id) }
            guard !targets.isEmpty else { return }
            let allFlagged = targets.allSatisfy { flaggedThreadsByID[$0.id] != nil }
            for t in targets {
                if allFlagged {
                    flaggedThreadsByID.removeValue(forKey: t.id)
                } else {
                    flaggedThreadsByID[t.id] = t
                }
            }
            counts.flagged = flaggedThreadsByID.count
            let snapshot = flaggedThreadsByID
            Task { await cache.saveFlaggedThreads(snapshot) }
            showToast(allFlagged ? "已取消 \(targets.count) 组会话的旗标" : "已为 \(targets.count) 组会话添加旗标")
            if selectedTab == .flagged { reloadFlaggedView() }
        } else {
            toggleFlag()
        }
    }

    var selectedThreadSummary: MailThreadSummary? {
        guard let id = selectedThreadID else { return nil }
        return threads.first(where: { $0.id == id })
    }

    var selectedOutboxItem: MailOutboxItem? {
        guard let id = selectedOutboxID else { return nil }
        let all = outbox.pending + outbox.queued + outbox.drafts + outbox.recent
        return all.first(where: { $0.id == id })
    }

    var selectedLocalDraft: MailLocalDraft? {
        guard let key = selectedLocalDraftKey else { return nil }
        return localDrafts.first(where: { $0.draftKey == key })
    }

    var outboxSelection: MailOutboxSelection? {
        get {
            if let key = selectedLocalDraftKey { return .localDraft(key) }
            if let id = selectedOutboxID { return .cloud(id) }
            return nil
        }
        set {
            switch newValue {
            case .localDraft(let key):
                selectedLocalDraftKey = key
                selectedOutboxID = nil
            case .cloud(let id):
                selectedOutboxID = id
                selectedLocalDraftKey = nil
            case nil:
                selectedOutboxID = nil
                selectedLocalDraftKey = nil
            }
        }
    }

    func openSettingsWindow() {
        requestOpenSettingsToken += 1
    }

    var defaultSendAccount: String {
        if selectedAccount != "all", accounts.contains(where: { $0.email == selectedAccount && $0.canSend }) {
            return selectedAccount
        }
        if !primaryAccountEmail.isEmpty, accounts.contains(where: { $0.email == primaryAccountEmail && $0.canSend }) {
            return primaryAccountEmail
        }
        return accounts.first(where: { $0.canSend })?.email ?? accounts.first?.email ?? ""
    }

    func adjustFontScale(delta: Double) {
        readerFontScale = max(0.85, min(1.5, ((readerFontScale + delta) * 20).rounded() / 20))
    }

    func resetFontScale() {
        readerFontScale = 1.0
    }

    // MARK: - Lifecycle & Auth

    func applyWindowAppearance() {
        switch appearanceMode {
        case .system: NSApp?.appearance = nil
        case .light: NSApp?.appearance = NSAppearance(named: .aqua)
        case .dark: NSApp?.appearance = NSAppearance(named: .darkAqua)
        }
    }

    func bootstrap() async {
        applyWindowAppearance()
        authStatus = .checking
        let restored = await auth.restoreSession()
        authStatus = restored
        if restored.isSignedIn {
            isOfflineFallback = (restored == .authenticated(method: .passkey, offline: true)
                                 || restored == .authenticated(method: .oidc, offline: true))
            await startSignedInWorkspace()
        } else {
            serverAuthProbe = await auth.probeServerAuthState()
        }
    }

    func signInWithPasskey() async {
        guard !authBusy else { return }
        authBusy = true
        authError = nil
        defer { authBusy = false }
        do {
            try await auth.signInWithPasskey()
            authStatus = auth.status
            isOfflineFallback = false
            await startSignedInWorkspace()
        } catch {
            authError = error.localizedDescription
        }
    }

    func signInWithOIDC() async {
        guard !authBusy else { return }
        authBusy = true
        authError = nil
        defer { authBusy = false }
        do {
            try await auth.signInWithOIDC()
            authStatus = auth.status
            isOfflineFallback = false
            await startSignedInWorkspace()
        } catch {
            authError = error.localizedDescription
        }
    }

    func updateServerURL(_ raw: String) async {
        guard let url = MailAuthConfig.normalizedServerURL(from: raw) else {
            authError = "请输入合法的箱庭服务器地址（如 https://hakoniwa.example.com）"
            return
        }
        auth.setBaseURL(url)
        authError = nil
        serverAuthProbe = await auth.probeServerAuthState()
        showToast("已切换服务器：\(url.host ?? url.absoluteString)")
    }

    func signOut() async {
        stopBackgroundLoops()
        workspaceReady = false
        await auth.signOut()
        await cache.clearAll(includeLocalDrafts: true)
        tabMemoryCache.removeAll()
        detailMemoryCache.removeAll()
        detailMemoryOrder.removeAll()
        authStatus = .unauthenticated
        accounts = []
        threads = []
        groupedSections = []
        clusters = []
        currentDetail = nil
        selectedThreadID = nil
        outbox = .empty
        localDrafts = []
        flaggedThreadsByID = [:]
        quickReplyDraftsByThread = [:]
        undoStack = []
        overlay.undoSends = []
        counts = MailTabCounts()
        updateDockBadge()
        serverAuthProbe = await auth.probeServerAuthState()
    }

    private func startSignedInWorkspace() async {
        requestNotificationPermissionIfNeeded()
        // 预先后台预热共享 WebView 池，首次打开 HTML 邮件 0 延迟
        MailWebViewPool.shared.warmUpIfNeeded(api: api)
        flaggedThreadsByID = await cache.loadFlaggedThreads()
        counts.flagged = flaggedThreadsByID.count
        refreshLocalDraftsList()
        await loadFromCacheFirstThenNetwork(fresh: false)
        await refreshOutbox(silent: true)
        workspaceReady = true
        flushPendingDeepLinkIfReady()
        startBackgroundLoops()
        warmCoreTabsInBackground()
    }

    /// 启动后低优先级后台预热「未读 / 全部」核心标签缓存，做到切换栏目 0ms 瞬开
    private func warmCoreTabsInBackground() {
        let acct = selectedAccount
        let tabsToWarm: [MailTab] = [.todo, .unread, .all].filter { $0 != selectedTab }
        Task.detached(priority: .utility) { [api, cache, weak self] in
            for tab in tabsToWarm {
                try? await Task.sleep(nanoseconds: 350_000_000)
                if let res = try? await api.fetchThreads(
                    tab: tab, account: acct, query: "", fresh: false,
                    unreadOnly: false, hasAttachment: false, domain: "", grouped: false, offset: 0, limit: 60
                ) {
                    await cache.saveThreads(res, tab: tab, account: acct, grouped: false, domain: "")
                    await MainActor.run { [weak self] in
                        guard let self else { return }
                        let key = self.listCacheKey(tab: tab, account: acct, grouped: false, domain: "")
                        self.tabMemoryCache[key] = res
                    }
                }
            }
        }
    }

    private func startBackgroundLoops() {
        stopBackgroundLoops()
        sseTask = Task { [weak self] in
            guard let self else { return }
            for await signal in self.api.streamMailEvents() {
                if Task.isCancelled { break }
                switch signal {
                case .connected:
                    self.isLiveStreamConnected = true
                    self.isOfflineFallback = false
                case .disconnected:
                    self.isLiveStreamConnected = false
                case .mailChanged:
                    // 自己刚执行本地操作引发的回弹事件 2.2 秒内忽略，杜绝级联风暴
                    if Date() < self.suppressSSEUntil { continue }
                    self.sseDebounceTask?.cancel()
                    self.sseDebounceTask = Task { [weak self] in
                        try? await Task.sleep(nanoseconds: 150_000_000)
                        guard !Task.isCancelled else { return }
                        await self?.silentRefreshAll()
                    }
                }
            }
            self.isLiveStreamConnected = false
        }
        // SSE 实时推送为主，兜底轮询在 SSE 断开时 45s、正常在线时 120s 轻量对账
        pollTask = Task { [weak self] in
            while !Task.isCancelled {
                let secs: UInt64 = (self?.isLiveStreamConnected == true) ? 120 : 45
                try? await Task.sleep(nanoseconds: secs * 1_000_000_000)
                if Task.isCancelled { break }
                await self?.silentRefreshAll()
            }
        }
        installWakeObservers()
    }

    private func installWakeObservers() {
        removeWakeObservers()
        let onWake: @Sendable (Notification) -> Void = { [weak self] _ in
            Task { @MainActor [weak self] in
                guard let self, self.isSignedIn else { return }
                self.refreshCalendarDayIfNeeded()
                let now = Date()
                guard now.timeIntervalSince(self.lastWakeSyncAt) >= 8 else { return }
                self.lastWakeSyncAt = now
                if !self.isLiveStreamConnected {
                    self.startBackgroundLoops()
                }
                await self.silentRefreshAll()
            }
        }
        let onDayChange: @Sendable (Notification) -> Void = { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.refreshCalendarDayIfNeeded(force: true)
            }
        }
        let obs1 = NotificationCenter.default.addObserver(
            forName: NSApplication.didBecomeActiveNotification, object: nil, queue: .main, using: onWake
        )
        let obs2 = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didWakeNotification, object: nil, queue: .main, using: onWake
        )
        let obs3 = NotificationCenter.default.addObserver(
            forName: .NSCalendarDayChanged, object: nil, queue: .main, using: onDayChange
        )
        wakeObservers = [obs1, obs2, obs3]
    }

    func refreshCalendarDayIfNeeded(force: Bool = false) {
        let now = Date()
        let todayComps = Calendar.current.dateComponents([.year, .month, .day], from: now)
        if force || todayComps != lastKnownCalendarDay {
            lastKnownCalendarDay = todayComps
            currentDayStamp += 1
            groupedSections = MailThreadSection.group(threads, now: now)
        }
    }

    private func removeWakeObservers() {
        for obs in wakeObservers {
            NotificationCenter.default.removeObserver(obs)
            NSWorkspace.shared.notificationCenter.removeObserver(obs)
        }
        wakeObservers.removeAll()
    }

    private func stopBackgroundLoops() {
        removeWakeObservers()
        isLiveStreamConnected = false
        sseTask?.cancel(); sseTask = nil
        sseDebounceTask?.cancel(); sseDebounceTask = nil
        pollTask?.cancel(); pollTask = nil
        detailSelectTask?.cancel(); detailSelectTask = nil
        searchDebounceTask?.cancel(); searchDebounceTask = nil
        toastDismissTask?.cancel(); toastDismissTask = nil
        for (_, t) in undoTimers { t.cancel() }
        undoTimers.removeAll()
    }

    func handleDeepLink(_ url: URL) {
        let scheme = url.scheme?.lowercased() ?? ""
        guard scheme == "mailto" || scheme == MailAuthConfig.oidcCallbackScheme else { return }
        // 冷启动时等待 bootstrap() 完成登录与账号拉取后再打开写信窗，彻底消除 defaultSendAccount 为空与竞态
        guard workspaceReady && isSignedIn && openComposerWindowHandler != nil else {
            pendingDeepLinkURL = url
            return
        }
        dispatchDeepLinkNow(url)
    }

    func flushPendingDeepLinkIfReady() {
        guard workspaceReady && isSignedIn && openComposerWindowHandler != nil else { return }
        if let url = pendingDeepLinkURL {
            pendingDeepLinkURL = nil
            dispatchDeepLinkNow(url)
        }
        if let queued = pendingComposeSeed {
            pendingComposeSeed = nil
            var enriched = queued
            if enriched.account.isEmpty { enriched.account = defaultSendAccount }
            openComposerWindowHandler?(enriched)
        }
    }

    private func dispatchDeepLinkNow(_ url: URL) {
        if url.scheme?.lowercased() == "mailto", let seed = MailComposeHelper.parseMailtoURL(url) {
            var enriched = seed
            enriched.account = defaultSendAccount
            let sig = signature(for: enriched.account)
            if !sig.isEmpty && !enriched.body.contains("--\n\(sig)") {
                enriched.body = enriched.body.isEmpty ? "\n\n--\n\(sig)" : "\(enriched.body)\n\n--\n\(sig)"
            }
            openComposer(enriched)
            return
        }
        guard url.scheme?.lowercased() == MailAuthConfig.oidcCallbackScheme else { return }
        if url.host?.lowercased() == "compose" {
            openNewCompose()
        }
    }

    // MARK: - Navigation & Loading (L1 Memory -> L2 Disk -> Network)

    private func listCacheKey(tab: MailTab, account: String, grouped: Bool, domain: String) -> String {
        "\(account.lowercased())|\(tab.rawValue)|\(grouped ? "g" : "f")|\(domain.lowercased())"
    }

    func selectTab(_ tab: MailTab) {
        if selectedTab == tab && activeBundleDomain.isEmpty && !isRemoteSearchMode { return }
        selectedTab = tab
        activeBundleDomain = ""
        activeBundleDisplayName = ""
        isRemoteSearchMode = false
        multiSelectedIDs.removeAll()
        allInCurrentViewSelected = false
        if tab == .outbox {
            selectedThreadID = nil
            currentDetail = nil
            refreshLocalDraftsList()
            Task { await refreshOutbox(silent: false) }
        } else if tab == .flagged {
            selectedOutboxID = nil
            selectedLocalDraftKey = nil
            reloadFlaggedView()
        } else {
            selectedOutboxID = nil
            selectedLocalDraftKey = nil
            Task { await loadFromCacheFirstThenNetwork(fresh: false) }
        }
    }

    func selectAccount(_ accountEmail: String) {
        guard selectedAccount != accountEmail else { return }
        selectedAccount = accountEmail
        activeBundleDomain = ""
        activeBundleDisplayName = ""
        multiSelectedIDs.removeAll()
        allInCurrentViewSelected = false
        if selectedTab == .outbox {
            reconcileOutboxSelection()
            Task { await refreshOutbox(silent: false) }
        } else if selectedTab == .flagged {
            reloadFlaggedView()
        } else {
            Task { await loadFromCacheFirstThenNetwork(fresh: false) }
        }
    }

    func reloadFlaggedView() {
        let acctLower = selectedAccount.lowercased()
        let q = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let terms = q.split(separator: " ").map(String.init)
        let items = flaggedThreadsByID.values
            .filter { t in
                if acctLower != "all" && !acctLower.isEmpty && t.account.lowercased() != acctLower { return false }
                if unreadOnly && !t.isUnread { return false }
                if hasAttachmentOnly && !t.hasAttachments { return false }
                if !terms.isEmpty {
                    let hay = [t.from, t.fromName, t.fromAddr, t.subject, t.snippet, t.summary, t.action]
                        .joined(separator: " ").lowercased()
                    return terms.allSatisfy { hay.contains($0) }
                }
                return true
            }
            .sorted { ($0.parsedDate ?? .distantPast) > ($1.parsedDate ?? .distantPast) }
        threads = items
        groupedSections = MailThreadSection.group(items, now: Date())
        clusters = []
        hasMore = false
        listError = nil
        isLoadingList = false
        counts.flagged = flaggedThreadsByID.count
        if let sel = selectedThreadID, threads.contains(where: { $0.id == sel }) {
            // keep selection
        } else if let first = threads.first {
            selectThread(first)
        } else {
            selectedThreadID = nil
            currentDetail = nil
        }
    }

    func enterBundleCluster(_ cluster: MailBundleCluster) {
        activeBundleDomain = cluster.domain
        activeBundleDisplayName = cluster.displayName
        multiSelectedIDs.removeAll()
        Task { await loadFromCacheFirstThenNetwork(fresh: false) }
    }

    func exitBundleCluster() {
        activeBundleDomain = ""
        activeBundleDisplayName = ""
        Task { await loadFromCacheFirstThenNetwork(fresh: false) }
    }

    func toggleBundleGrouped() {
        bundleGrouped.toggle()
        activeBundleDomain = ""
        activeBundleDisplayName = ""
        Task { await loadFromCacheFirstThenNetwork(fresh: false) }
    }

    func toggleUnreadOnly() {
        unreadOnly.toggle()
        Task { await loadThreads(fresh: false) }
    }

    func toggleHasAttachmentOnly() {
        hasAttachmentOnly.toggle()
        Task { await loadThreads(fresh: false) }
    }

    func submitSearch() {
        searchDebounceTask?.cancel()
        isRemoteSearchMode = false
        remoteSearchErrors = []
        if selectedTab == .outbox { selectedTab = .all }
        Task { await loadThreads(fresh: false) }
    }

    func scheduleDebouncedSearch() {
        searchDebounceTask?.cancel()
        let trimmed = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            isRemoteSearchMode = false
            remoteSearchErrors = []
            Task { await loadFromCacheFirstThenNetwork(fresh: false) }
            return
        }
        searchDebounceTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 320_000_000)
            guard !Task.isCancelled else { return }
            self?.submitSearch()
        }
    }

    func clearSearch() {
        searchDebounceTask?.cancel()
        searchQuery = ""
        isRemoteSearchMode = false
        remoteSearchErrors = []
        Task { await loadFromCacheFirstThenNetwork(fresh: false) }
    }

    func runRemoteSearch() async {
        let q = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty else {
            showToast("请先输入搜索关键词", isError: true)
            return
        }
        isRemoteSearchMode = true
        isLoadingList = true
        listError = nil
        remoteSearchErrors = []
        defer { isLoadingList = false }
        do {
            let res = try await api.remoteSearch(query: q, account: selectedAccount, limit: 30)
            threads = res.messages
            groupedSections = MailThreadSection.group(res.messages)
            clusters = []
            hasMore = false
            remoteSearchErrors = res.errors
            if let first = threads.first {
                selectThread(first)
            } else {
                selectedThreadID = nil
                currentDetail = nil
            }
            showToast("远端历史检索命中 \(res.messages.count) 封")
        } catch {
            handleError(error, into: \.listError)
        }
    }

    func refreshNow() async {
        if selectedTab == .outbox {
            await refreshOutbox(silent: false)
            return
        }
        isRefreshingSync = true
        defer { isRefreshingSync = false }
        await loadThreads(fresh: true)
        await refreshOutbox(silent: true)
    }

    func silentRefreshAll() async {
        guard isSignedIn, !isRemoteSearchMode else { return }
        refreshCalendarDayIfNeeded()
        if selectedTab == .flagged {
            reloadFlaggedView()
        } else if selectedTab.isThreadTab {
            await loadThreads(fresh: false, silent: true)
        }
        // 即使用户停留在已发送/发件箱/账单等其他栏目，也后台静默检查「值得看」以更新角标并及时推送重要新邮件通知
        if selectedTab != .todo && selectedTab != .unread {
            await pollImportantInboxForNotifications()
        }
        await refreshOutbox(silent: true)
    }

    private func pollImportantInboxForNotifications() async {
        do {
            let res = try await api.fetchThreads(
                tab: .todo, account: "all", query: "", fresh: false,
                unreadOnly: false, hasAttachment: false, domain: "", grouped: false, offset: 0, limit: 25
            )
            var mergedCounts = res.counts
            mergedCounts.flagged = flaggedThreadsByID.count
            if counts != mergedCounts { counts = mergedCounts }
            updateDockBadge()
            if initialNotifiedSeeded {
                notifyNewImportantThreads(res.threads)
            } else {
                for t in res.threads { notifiedThreadKeys.insert(t.id) }
                initialNotifiedSeeded = true
            }
        } catch {
            // 后台静默对账失败不影响当前视图
        }
    }

    private func loadFromCacheFirstThenNetwork(fresh: Bool) async {
        if selectedTab == .flagged {
            reloadFlaggedView()
            return
        }
        let tab = selectedTab
        let acct = selectedAccount
        let grouped = (tab == .bundle && bundleGrouped && activeBundleDomain.isEmpty && searchQuery.isEmpty)
        let key = listCacheKey(tab: tab, account: acct, grouped: grouped, domain: activeBundleDomain)

        var hadInstantCache = false
        if searchQuery.isEmpty && !unreadOnly && !hasAttachmentOnly {
            if let mem = tabMemoryCache[key] {
                applyThreadsResponse(mem, append: false, notifyNew: false)
                hadInstantCache = true
            } else if let disk = await cache.loadThreads(tab: tab, account: acct, grouped: grouped, domain: activeBundleDomain) {
                tabMemoryCache[key] = disk
                applyThreadsResponse(disk, append: false, notifyNew: false)
                hadInstantCache = true
            }
        }
        // 有瞬时缓存时后台静默更新，不显示阻塞 spinner 避免闪烁
        await loadThreads(fresh: fresh, silent: hadInstantCache && !fresh)
    }

    func loadThreads(fresh: Bool, silent: Bool = false) async {
        if selectedTab == .flagged {
            reloadFlaggedView()
            return
        }
        guard selectedTab.isThreadTab else { return }
        listRequestSeq += 1
        let seq = listRequestSeq
        if !silent {
            isLoadingList = true
            listError = nil
        }
        let tab = selectedTab
        let acct = selectedAccount
        let q = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        let grouped = (tab == .bundle && bundleGrouped && activeBundleDomain.isEmpty && q.isEmpty)
        do {
            let res = try await api.fetchThreads(
                tab: tab,
                account: acct,
                query: q,
                fresh: fresh,
                unreadOnly: unreadOnly,
                hasAttachment: hasAttachmentOnly,
                domain: activeBundleDomain,
                grouped: grouped,
                offset: 0,
                limit: 60
            )
            guard seq == listRequestSeq else { return }
            isOfflineFallback = false
            listError = nil
            applyThreadsResponse(res, append: false, notifyNew: silent)
            if q.isEmpty && !unreadOnly && !hasAttachmentOnly {
                let key = listCacheKey(tab: tab, account: acct, grouped: grouped, domain: activeBundleDomain)
                tabMemoryCache[key] = res
                await cache.saveThreads(res, tab: tab, account: acct, grouped: grouped, domain: activeBundleDomain)
            }
            if fresh, let ref = res.refresh {
                if ref.newCount > 0 {
                    showToast("收到 \(ref.newCount) 封新邮件")
                } else if !ref.busy {
                    showToast("已是最新")
                }
            }
            scheduleNeighborPrefetch()
        } catch {
            guard seq == listRequestSeq else { return }
            if (error as? MailClientError)?.isUnauthorized == true {
                handleError(error, into: \.listError)
            } else {
                isOfflineFallback = true
                // 离线或网络异常时，自动回退到本地离线缓存过滤（支持离线搜索、未读与附件筛选）
                let offlineHits = await cache.searchCachedThreads(
                    query: q,
                    tab: tab,
                    account: acct,
                    unreadOnly: unreadOnly,
                    hasAttachmentOnly: hasAttachmentOnly,
                    domain: activeBundleDomain
                )
                guard seq == listRequestSeq else { return }
                if !offlineHits.isEmpty || !q.isEmpty || unreadOnly || hasAttachmentOnly {
                    threads = offlineHits
                    groupedSections = MailThreadSection.group(offlineHits, now: Date())
                    clusters = []
                    hasMore = false
                    listError = nil
                    if let sel = selectedThreadID, threads.contains(where: { $0.id == sel }) {
                        // keep selection
                    } else if let first = threads.first {
                        selectThread(first)
                    } else {
                        selectedThreadID = nil
                        currentDetail = nil
                    }
                    if !silent && (!q.isEmpty || unreadOnly || hasAttachmentOnly) {
                        showToast("离线模式：已在本地缓存中筛选到 \(offlineHits.count) 组会话")
                    }
                } else if !silent {
                    handleError(error, into: \.listError)
                }
            }
        }
        if seq == listRequestSeq && !silent {
            isLoadingList = false
        }
    }

    func loadMoreThreads() async {
        guard hasMore, !isLoadingMore, !isLoadingList, selectedTab.isThreadTab, !isRemoteSearchMode else { return }
        isLoadingMore = true
        defer { isLoadingMore = false }
        let seq = listRequestSeq
        let q = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        do {
            let res = try await api.fetchThreads(
                tab: selectedTab,
                account: selectedAccount,
                query: q,
                fresh: false,
                unreadOnly: unreadOnly,
                hasAttachment: hasAttachmentOnly,
                domain: activeBundleDomain,
                grouped: false,
                offset: nextOffset,
                limit: 60
            )
            guard seq == listRequestSeq else { return }
            applyThreadsResponse(res, append: true, notifyNew: false)
        } catch {
            showToast(error.localizedDescription, isError: true)
        }
    }

    private func applyThreadsResponse(_ res: MailThreadsResponse, append: Bool, notifyNew: Bool) {
        if accounts != res.accounts { accounts = res.accounts }
        if selectedAccount != "all",
           !res.accounts.isEmpty,
           !res.accounts.contains(where: { $0.email.lowercased() == selectedAccount.lowercased() }) {
            selectedAccount = "all"
        }
        primaryAccountEmail = res.primary ?? res.accounts.first?.email ?? ""
        if let sync = res.sync, syncState != sync { syncState = sync }
        var mergedCounts = res.counts
        mergedCounts.flagged = flaggedThreadsByID.count
        if counts != mergedCounts { counts = mergedCounts }
        hasMore = res.hasMore

        // 同步更新已加旗标会话的最新元数据（如已读状态、最新摘要）
        var flagChanged = false
        for t in res.threads where flaggedThreadsByID[t.id] != nil {
            if flaggedThreadsByID[t.id] != t {
                flaggedThreadsByID[t.id] = t
                flagChanged = true
            }
        }
        if flagChanged {
            let snap = flaggedThreadsByID
            Task { await cache.saveFlaggedThreads(snap) }
        }

        let now = Date()
        if append {
            var existing = Set(threads.map(\.id))
            let added = res.threads.filter { existing.insert($0.id).inserted }
            if !added.isEmpty {
                threads.append(contentsOf: added)
                groupedSections = MailThreadSection.group(threads, now: now)
            }
            nextOffset = threads.count
        } else {
            if threads != res.threads {
                threads = res.threads
                groupedSections = MailThreadSection.group(res.threads, now: now)
            }
            if clusters != res.clusters {
                clusters = res.clusters
            }
            nextOffset = res.threads.count
        }
        updateDockBadge()
        if notifyNew && initialNotifiedSeeded {
            notifyNewImportantThreads(res.threads)
        } else if !initialNotifiedSeeded && (selectedTab == .todo || selectedTab == .unread || selectedTab == .all) {
            for t in res.threads { notifiedThreadKeys.insert(t.id) }
            initialNotifiedSeeded = true
        }

        let showingClusters = isShowingBundleClusters
        if !showingClusters {
            if let sel = selectedThreadID, threads.contains(where: { $0.id == sel }) {
                // keep current selection
            } else if let first = threads.first, !append {
                selectThread(first)
            } else if threads.isEmpty {
                selectedThreadID = nil
                currentDetail = nil
            }
        }
    }

    // MARK: - Detail Loading, L1 Cache & Neighbor Prefetch

    private func storeDetailInMemory(_ detail: MailThreadDetail, id: String) {
        detailMemoryCache[id] = detail
        detailMemoryOrder.removeAll(where: { $0 == id })
        detailMemoryOrder.append(id)
        if detailMemoryOrder.count > maxMemoryDetails, let evicted = detailMemoryOrder.first {
            detailMemoryOrder.removeFirst()
            detailMemoryCache.removeValue(forKey: evicted)
        }
    }

    func selectThread(_ summary: MailThreadSummary) {
        selectedThreadID = summary.id
        showImagesForCurrentThread = false
        detailError = nil
        detailSelectTask?.cancel()

        // 1) 内存热缓存命中：0ms 瞬开正文，无加载态闪烁！
        if let mem = detailMemoryCache[summary.id] {
            currentDetail = mem
            isLoadingDetail = false
            if summary.isUnread && summary.canModify {
                Task { await markThreadReadSilently(summary) }
            }
            scheduleNeighborPrefetch()
            // 后台轻量复核（不阻塞展示，且保留用户已手动开启的远程图片状态）
            detailSelectTask = Task { [weak self] in
                try? await Task.sleep(nanoseconds: 120_000_000)
                guard !Task.isCancelled, let self else { return }
                await self.loadDetail(for: summary, showImages: self.showImagesForCurrentThread, backgroundRefresh: true)
            }
            return
        }

        // 2) 未命中内存：80ms 轻量防抖（防 J/K 飞速连按发出废请求），先读磁盘再拉网
        detailSelectTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 80_000_000)
            guard !Task.isCancelled else { return }
            await self?.loadDetail(for: summary, showImages: false, backgroundRefresh: false)
        }
    }

    func selectAdjacentThread(delta: Int) {
        guard !threads.isEmpty else { return }
        guard let curID = selectedThreadID, let idx = threads.firstIndex(where: { $0.id == curID }) else {
            if let first = threads.first { selectThread(first) }
            return
        }
        let target = max(0, min(threads.count - 1, idx + delta))
        if target != idx {
            selectThread(threads[target])
        }
    }

    func reloadCurrentDetail(showImages: Bool? = nil) async {
        guard let summary = selectedThreadSummary else { return }
        let wantImages = showImages ?? showImagesForCurrentThread
        showImagesForCurrentThread = wantImages
        await loadDetail(for: summary, showImages: wantImages, backgroundRefresh: false)
    }

    private func loadDetail(for summary: MailThreadSummary, showImages: Bool, backgroundRefresh: Bool) async {
        detailRequestSeq += 1
        let seq = detailRequestSeq
        detailError = nil

        if !backgroundRefresh && !showImages {
            if let cached = await cache.loadDetail(account: summary.account, threadKey: summary.threadKey) {
                guard seq == detailRequestSeq else { return }
                storeDetailInMemory(cached, id: summary.id)
                currentDetail = cached
                isLoadingDetail = false
            } else {
                isLoadingDetail = true
            }
        }

        do {
            let detail = try await api.fetchThreadDetail(
                threadKey: summary.threadKey,
                account: summary.account,
                messageID: summary.latestMsgID.isEmpty ? nil : summary.latestMsgID,
                showImages: showImages
            )
            guard seq == detailRequestSeq else { return }
            storeDetailInMemory(detail, id: summary.id)
            if currentDetail != detail {
                currentDetail = detail
            }
            await cache.saveDetail(detail)
            if summary.isUnread && summary.canModify {
                Task { await markThreadReadSilently(summary) }
            }
            scheduleNeighborPrefetch()
        } catch {
            guard seq == detailRequestSeq else { return }
            if currentDetail == nil {
                handleError(error, into: \.detailError)
            } else {
                isOfflineFallback = true
            }
        }
        if seq == detailRequestSeq {
            isLoadingDetail = false
        }
    }

    /// 后台低优先级预取相邻上下 2 封与列表前 5 封会话详情，做到 J/K 切换 0ms 秒开
    private func scheduleNeighborPrefetch() {
        var candidates: [MailThreadSummary] = []
        if let selID = selectedThreadID, let idx = threads.firstIndex(where: { $0.id == selID }) {
            for offset in [1, -1, 2, -2, 3] {
                let i = idx + offset
                if i >= 0 && i < threads.count { candidates.append(threads[i]) }
            }
        }
        for t in threads.prefix(5) where !candidates.contains(where: { $0.id == t.id }) {
            candidates.append(t)
        }

        for item in candidates.prefix(5) {
            guard detailMemoryCache[item.id] == nil, !prefetchInFlight.contains(item.id) else { continue }
            prefetchInFlight.insert(item.id)
            Task.detached(priority: .utility) { [api, cache, weak self] in
                defer {
                    Task { @MainActor [weak self] in
                        self?.prefetchInFlight.remove(item.id)
                    }
                }
                if let disk = await cache.loadDetail(account: item.account, threadKey: item.threadKey) {
                    await MainActor.run { [weak self] in
                        self?.storeDetailInMemory(disk, id: item.id)
                    }
                    return
                }
                if let detail = try? await api.fetchThreadDetail(
                    threadKey: item.threadKey,
                    account: item.account,
                    messageID: item.latestMsgID.isEmpty ? nil : item.latestMsgID,
                    showImages: false
                ) {
                    await cache.saveDetail(detail)
                    await MainActor.run { [weak self] in
                        self?.storeDetailInMemory(detail, id: item.id)
                    }
                }
            }
        }
    }

    private func markThreadReadSilently(_ summary: MailThreadSummary) async {
        // 乐观立即更新列表未读红点与计数；若远端同步失败则精准回滚这一条并提示
        var previousUnread: Bool?
        var previousUnreadCount = 0
        var decrementedCount = false
        if let idx = threads.firstIndex(where: { $0.id == summary.id }), threads[idx].isUnread {
            previousUnread = threads[idx].unread
            previousUnreadCount = threads[idx].unreadCount
            threads[idx].unread = false
            threads[idx].unreadCount = 0
            groupedSections = MailThreadSection.group(threads, now: Date())
            if counts.unread > 0 {
                counts.unread -= 1
                decrementedCount = true
            }
            updateDockBadge()
        }
        suppressSSEUntil = Date().addingTimeInterval(2.5)
        do {
            try await api.threadAction(threadKey: summary.threadKey, action: "read", account: summary.account)
        } catch {
            // 仅回滚当前这一条的未读态，不影响其他并发成功的会话
            if let idx = threads.firstIndex(where: { $0.id == summary.id }) {
                threads[idx].unread = previousUnread ?? true
                threads[idx].unreadCount = max(1, previousUnreadCount)
                groupedSections = MailThreadSection.group(threads, now: Date())
            }
            if decrementedCount {
                counts.unread += 1
                updateDockBadge()
            }
            showToast("标记已读同步失败，已恢复未读状态", isError: true)
        }
    }

    func trustImagesAndReload(senderEmail: String) async {
        do {
            try await api.trustImageSender(senderEmail)
            showImagesForCurrentThread = true
            await reloadCurrentDetail(showImages: true)
            showToast("已信任 \(senderEmail)，以后自动通过隐私代理显示图片")
        } catch {
            showToast(error.localizedDescription, isError: true)
        }
    }

    func translateMessage(_ msg: MailMessage, targetLang: String = "zh-CN") async {
        guard !translatingMsgIDs.contains(msg.id) else { return }
        if translationsByMsgID[msg.id] != nil {
            let cur = translationModeByMsgID[msg.id] ?? .original
            translationModeByMsgID[msg.id] = (cur == .original) ? .bilingual : .original
            return
        }
        translatingMsgIDs.insert(msg.id)
        defer { translatingMsgIDs.remove(msg.id) }
        do {
            let res = try await api.translateMessage(msgID: msg.id, targetLang: targetLang, account: msg.account)
            translationsByMsgID[msg.id] = res.mapping
            translationModeByMsgID[msg.id] = .bilingual
            if let warn = res.partialError, !warn.isEmpty {
                showToast(warn, isError: true)
            }
        } catch {
            showToast(error.localizedDescription, isError: true)
        }
    }

    func setTranslationMode(_ mode: MailTranslationMode, for msgID: String) {
        translationModeByMsgID[msgID] = mode
    }

    func respondICS(msg: MailMessage, status: String) async -> MailICSRSVPResponse? {
        do {
            let res = try await api.respondICS(msgID: msg.id, status: status, account: msg.account, sendReply: true)
            let label = status == "accept" ? "接受" : (status == "tentative" ? "暂定" : "谢绝")
            if !res.calendarUpdated && !res.calendarNote.isEmpty {
                showToast(res.calendarNote)
            } else if !res.replyError.isEmpty {
                showToast("已\(label)并入日历，回执未发：\(res.replyError)", isError: true)
            } else {
                showToast("已\(label)并同步到箱庭日历")
            }
            return res
        } catch {
            showToast(error.localizedDescription, isError: true)
            return nil
        }
    }

    func markActionDone(msgID: String) async {
        suppressSSEUntil = Date().addingTimeInterval(2.5)
        do {
            try await api.markMailInfoDone(msgID: msgID)
            showToast("已标记为处理完成")
            await reloadCurrentDetail()
            await loadThreads(fresh: false, silent: true)
        } catch {
            showToast(error.localizedDescription, isError: true)
        }
    }

    // MARK: - Thread & Batch Actions (Optimistic Instant Feedback)

    func performThreadAction(
        _ action: String,
        on summary: MailThreadSummary? = nil,
        preset: String = "",
        untilISO: String = "",
        days: Int = 3,
        recordUndo: Bool = true
    ) async {
        guard let target = summary ?? selectedThreadSummary else { return }
        let removing = (action == "archive" || action == "trash" || action == "snooze"
                        || (action == "untrash" && selectedTab == .trash)
                        || (action == "unarchive" && selectedTab == .archivedNoise))
        let oldIndex = threads.firstIndex(where: { $0.id == target.id })
        let savedTarget = oldIndex.map { threads[$0] } ?? target

        // 乐观立即响应 UI，零等待体感（仅记录该条状态，失败时精准单条回滚，绝不覆盖并发成功的其他操作）
        if removing, let idx = oldIndex {
            threads.remove(at: idx)
            groupedSections = MailThreadSection.group(threads, now: Date())
            multiSelectedIDs.remove(target.id)
            if selectedThreadID == target.id {
                if !threads.isEmpty {
                    let nextIdx = min(idx, threads.count - 1)
                    selectThread(threads[nextIdx])
                } else {
                    selectedThreadID = nil
                    currentDetail = nil
                }
            }
        } else if action == "unread", let idx = oldIndex {
            threads[idx].unread = true
            threads[idx].unreadCount = max(1, threads[idx].unreadCount)
            groupedSections = MailThreadSection.group(threads, now: Date())
        } else if action == "read", let idx = oldIndex {
            threads[idx].unread = false
            threads[idx].unreadCount = 0
            groupedSections = MailThreadSection.group(threads, now: Date())
        }

        suppressSSEUntil = Date().addingTimeInterval(2.5)
        do {
            try await api.threadAction(
                threadKey: target.threadKey,
                action: action,
                account: target.account,
                preset: preset,
                untilISO: untilISO,
                days: days
            )
            detailMemoryCache.removeValue(forKey: target.id)
            if recordUndo, let rev = MailUndoRecord.reverseAction(for: action) {
                undoStack.append(MailUndoRecord(
                    account: target.account,
                    threadKey: target.threadKey,
                    threadID: target.id,
                    undoAction: rev.undoAction,
                    label: rev.label
                ))
                if undoStack.count > 16 { undoStack.removeFirst() }
            }
            let verb: String
            switch action {
            case "archive": verb = "已归档（⌘Z 可撤销）"
            case "unarchive": verb = "已移回收件箱（⌘Z 可撤销）"
            case "trash": verb = "已移入废纸篓（⌘Z 可撤销）"
            case "untrash": verb = "已从废纸篓恢复（⌘Z 可撤销）"
            case "read": verb = "已标为已读"
            case "unread": verb = "已标为未读"
            case "snooze": verb = "已延后提醒（⌘Z 可撤销）"
            case "unsnooze": verb = "已取消延后"
            case "wait_reply": verb = "已加入「等回复」追踪"
            case "clear_wait": verb = "已取消等回复追踪"
            default: verb = "操作完成"
            }
            showToast(verb)
            tabMemoryCache.removeAll()
        } catch {
            // 精准单条回滚：只恢复失败的 target，绝不把并发已经成功的另一条操作一起抹掉！
            if removing, let idx = oldIndex {
                if !threads.contains(where: { $0.id == savedTarget.id }) {
                    let insertIdx = min(idx, threads.count)
                    threads.insert(savedTarget, at: insertIdx)
                    groupedSections = MailThreadSection.group(threads, now: Date())
                }
            } else if (action == "read" || action == "unread"),
                      let curIdx = threads.firstIndex(where: { $0.id == savedTarget.id }) {
                threads[curIdx].unread = savedTarget.unread
                threads[curIdx].unreadCount = savedTarget.unreadCount
                groupedSections = MailThreadSection.group(threads, now: Date())
            }
            showToast(error.localizedDescription, isError: true)
        }
    }

    func archiveSelectedOrCurrent() async {
        if !multiSelectedIDs.isEmpty {
            await performBatchAction("archive")
        } else {
            await performThreadAction("archive")
        }
    }

    func trashSelectedOrCurrent() async {
        if !multiSelectedIDs.isEmpty {
            await performBatchAction("trash")
        } else {
            await performThreadAction("trash")
        }
    }

    func toggleCurrentReadUnread() async {
        if allInCurrentViewSelected {
            await markAllRead(tab: selectedTab, account: selectedAccount, domain: activeBundleDomain)
            return
        }
        if !multiSelectedIDs.isEmpty {
            let targets = threads.filter { multiSelectedIDs.contains($0.id) }
            let anyUnread = targets.contains(where: \.isUnread)
            await performBatchAction(anyUnread ? "read" : "unread")
            return
        }
        guard let target = selectedThreadSummary else { return }
        await performThreadAction(target.isUnread ? "read" : "unread", on: target)
    }

    func translateCurrentMessage() async {
        guard let msg = currentDetail?.messages.last, !msg.isOutbound else { return }
        await translateMessage(msg, targetLang: "zh-CN")
    }

    func loadImagesForCurrentMessage() async {
        guard let msg = currentDetail?.messages.last, msg.hasRemoteImages, !msg.imagesLoaded else { return }
        await reloadCurrentDetail(showImages: true)
        showToast("已通过隐私代理加载远程图片")
    }

    func openCurrentInBrowser() {
        guard let raw = currentDetail?.thread.gmailURL, !raw.isEmpty, let url = URL(string: raw) else {
            showToast("当前邮件没有网页原信链接")
            return
        }
        NSWorkspace.shared.open(url)
    }

    func undoLastAction() async {
        if let queued = overlay.undoSends.last {
            await undoQueuedSend(outboxID: queued.id)
            return
        }
        guard let rec = undoStack.popLast(), !rec.items.isEmpty else {
            showToast("没有可撤销的最近操作")
            return
        }
        suppressSSEUntil = Date().addingTimeInterval(2.5)
        do {
            if rec.items.count == 1, let only = rec.items.first {
                try await api.threadAction(threadKey: only.threadKey, action: rec.undoAction, account: only.account)
            } else {
                let pairs = rec.items.map { ($0.account, $0.threadKey) }
                do {
                    let chunkSize = 150
                    var offset = 0
                    while offset < pairs.count {
                        let end = min(offset + chunkSize, pairs.count)
                        try await api.batchThreadAction(items: Array(pairs[offset..<end]), action: rec.undoAction)
                        offset = end
                    }
                } catch {
                    // 兼容尚未升级批量 untrash/unarchive 的旧版服务端：逐条回退执行
                    for item in rec.items {
                        try await api.threadAction(threadKey: item.threadKey, action: rec.undoAction, account: item.account)
                    }
                }
            }
            for item in rec.items {
                detailMemoryCache.removeValue(forKey: item.threadID)
            }
            tabMemoryCache.removeAll()
            showToast(rec.label)
            await loadThreads(fresh: false, silent: true)
        } catch {
            // 撤销失败时放回栈顶以便重试
            undoStack.append(rec)
            showToast("撤销失败：\(error.localizedDescription)", isError: true)
        }
    }

    func toggleMultiSelect(_ threadID: String) {
        allInCurrentViewSelected = false
        if multiSelectedIDs.contains(threadID) {
            multiSelectedIDs.remove(threadID)
        } else {
            multiSelectedIDs.insert(threadID)
        }
    }

    func selectAllThreads() {
        guard selectedTab.isThreadTab, !isShowingBundleClusters, !threads.isEmpty else { return }
        multiSelectedIDs = Set(threads.map(\.id))
        allInCurrentViewSelected = true
        if hasMore {
            showToast("已选当前已加载的 \(multiSelectedIDs.count) 组会话（「全部已读」覆盖整栏，归档/删除仅作用于已加载项）")
        } else {
            showToast("已全选当前列表（\(multiSelectedIDs.count) 组会话）")
        }
    }

    func deselectAllThreads() {
        allInCurrentViewSelected = false
        guard !multiSelectedIDs.isEmpty else { return }
        multiSelectedIDs.removeAll()
    }

    /// 一键将指定视图 / 账号 / 全部邮箱中的所有未读邮件全部标为已读（无分页与 50 条限制，同步回 Gmail/IMAP）
    func markAllRead(
        tab: MailTab? = nil,
        account: String? = nil,
        domain: String? = nil,
        allMailboxes: Bool = false
    ) async {
        guard !isMarkingAllRead else { return }
        let targetTab: MailTab = allMailboxes ? .all : (tab ?? (selectedTab.isThreadTab ? selectedTab : .all))
        let targetAccount: String = allMailboxes ? "all" : (account ?? selectedAccount)
        let targetDomain: String = allMailboxes ? "" : (domain ?? activeBundleDomain)

        isMarkingAllRead = true
        defer { isMarkingAllRead = false }

        // 若目标涵盖当前视图，先乐观立即消掉列表红点
        let affectsCurrentView = allMailboxes
            || (targetTab == selectedTab && (targetAccount == "all" || targetAccount.lowercased() == selectedAccount.lowercased()))
        if affectsCurrentView {
            for i in threads.indices {
                threads[i].unread = false
                threads[i].unreadCount = 0
            }
            groupedSections = MailThreadSection.group(threads)
        }
        multiSelectedIDs.removeAll()
        allInCurrentViewSelected = false
        suppressSSEUntil = Date().addingTimeInterval(3.0)

        do {
            let res = try await api.markAllRead(tab: targetTab, account: targetAccount, domain: targetDomain)
            tabMemoryCache.removeAll()
            detailMemoryCache.removeAll()
            if res.affectedMessages == 0 {
                showToast("没有未读邮件")
            } else {
                showToast("已将 \(res.affectedMessages) 封邮件全部标为已读")
            }
            await loadThreads(fresh: false, silent: true)
        } catch {
            showToast("全部标为已读失败：\(error.localizedDescription)", isError: true)
            await loadThreads(fresh: false, silent: true)
        }
    }

    func muteCurrentSender() async {
        guard let msg = currentDetail?.messages.last, !msg.isOutbound else { return }
        await muteAndOptionallyUnsubscribe(msg: msg, unsubscribe: false)
    }

    func performBatchAction(_ action: String, preset: String = "") async {
        // 若用户通过 ⌘A 全选了整个视图并执行「标为已读」，直接走全量 markAllRead，不漏未展开分页！
        if action == "read" && allInCurrentViewSelected && selectedTab != .flagged {
            await markAllRead(tab: selectedTab, account: selectedAccount, domain: activeBundleDomain)
            return
        }
        let targets = threads.filter { multiSelectedIDs.contains($0.id) }
        guard !targets.isEmpty else { return }
        suppressSSEUntil = Date().addingTimeInterval(2.5)
        do {
            let items = targets.map { ($0.account, $0.threadKey) }
            let chunkSize = 150
            var offset = 0
            while offset < items.count {
                let end = min(offset + chunkSize, items.count)
                try await api.batchThreadAction(
                    items: Array(items[offset..<end]),
                    action: action,
                    preset: preset
                )
                offset = end
            }
            let count = targets.count
            if let rev = MailUndoRecord.reverseAction(for: action) {
                let undoItems = targets.map { MailUndoItem(account: $0.account, threadKey: $0.threadKey, threadID: $0.id) }
                undoStack.append(MailUndoRecord(
                    items: undoItems,
                    undoAction: rev.undoAction,
                    label: "\(rev.label)（\(count) 组会话）"
                ))
                if undoStack.count > 16 { undoStack.removeFirst() }
            }
            multiSelectedIDs.removeAll()
            allInCurrentViewSelected = false
            tabMemoryCache.removeAll()
            let verb: String = switch action {
            case "read": "已将 \(count) 组会话标为已读（⌘Z 可撤销）"
            case "unread": "已将 \(count) 组会话标为未读（⌘Z 可撤销）"
            case "archive": "已归档 \(count) 组会话（⌘Z 可撤销）"
            case "unarchive": "已将 \(count) 组会话移回收件箱"
            case "trash": "已移入废纸篓 \(count) 组会话（⌘Z 可撤销）"
            case "untrash": "已从废纸篓恢复 \(count) 组会话"
            default: "已批量处理 \(count) 组会话"
            }
            showToast(verb)
            await loadThreads(fresh: false)
        } catch {
            showToast(error.localizedDescription, isError: true)
        }
    }

    func muteAndOptionallyUnsubscribe(msg: MailMessage, unsubscribe: Bool) async {
        suppressSSEUntil = Date().addingTimeInterval(2.5)
        do {
            try await api.muteSender(msgID: msg.id, archiveExisting: true, unsubscribe: unsubscribe)
            tabMemoryCache.removeAll()
            showToast(unsubscribe ? "已静音发件人并发送退订请求" : "已静音发件人并归档同类来信")
            await loadThreads(fresh: false)
        } catch {
            showToast(error.localizedDescription, isError: true)
        }
    }

    // MARK: - Screener, Bundle & Triage

    func applyScreenerRoute(profile: MailSenderProfile, route: String, allowUrgent: Bool, label: String) async {
        let matchType = profile.domain.isEmpty ? "sender" : "domain"
        let matchValue = profile.domain.isEmpty ? profile.senderEmail : profile.domain
        suppressSSEUntil = Date().addingTimeInterval(2.5)
        do {
            try await api.applySenderRoute(
                matchType: matchType,
                matchValue: matchValue,
                displayName: profile.displayName,
                route: route,
                allowUrgent: allowUrgent
            )
            tabMemoryCache.removeAll()
            showToast("已将 \(profile.displayName) 设为「\(label)」")
            await reloadCurrentDetail()
            await loadThreads(fresh: false, silent: true)
        } catch {
            showToast(error.localizedDescription, isError: true)
        }
    }

    func deleteScreenerRoute(routeID: Int, name: String) async {
        suppressSSEUntil = Date().addingTimeInterval(2.5)
        do {
            try await api.deleteSenderRoute(routeID: routeID)
            tabMemoryCache.removeAll()
            showToast("已撤销 \(name) 的分流规则")
            await reloadCurrentDetail()
            await loadThreads(fresh: false, silent: true)
        } catch {
            showToast(error.localizedDescription, isError: true)
        }
    }

    func runBundleClusterAction(_ cluster: MailBundleCluster, action: String) async {
        suppressSSEUntil = Date().addingTimeInterval(2.5)
        do {
            try await api.bundleAction(domain: cluster.domain, action: action, account: selectedAccount)
            tabMemoryCache.removeAll()
            let verb = action == "read_all" ? "全部标为已读" : (action == "archive_all" ? "全部归入分流存档" : "已更新分流")
            showToast("\(cluster.displayName)：\(verb)")
            await loadThreads(fresh: false)
        } catch {
            showToast(error.localizedDescription, isError: true)
        }
    }

    // MARK: - Outbox, Composer & 10s Undo Send

    func refreshOutbox(silent: Bool) async {
        refreshLocalDraftsList()
        if let cached = await cache.loadOutbox(), outbox.actionableCount == 0 && outbox.recent.isEmpty {
            outbox = cached
        }
        do {
            let res = try await api.fetchOutbox()
            outbox = res
            counts.pendingOutbox = res.pending.count
            await cache.saveOutbox(res)
            reconcileOutboxSelection()
            for q in res.queued {
                scheduleUndoCountdown(for: q)
            }
        } catch {
            if !silent { showToast(error.localizedDescription, isError: true) }
        }
    }

    private func reconcileOutboxSelection() {
        if let draftKey = selectedLocalDraftKey {
            let visibleDrafts = selectedAccount == "all"
                ? localDrafts
                : localDrafts.filter { $0.account.isEmpty || $0.account.lowercased() == selectedAccount.lowercased() }
            if !visibleDrafts.contains(where: { $0.draftKey == draftKey }) {
                selectedLocalDraftKey = nil
            }
        }
        guard let selID = selectedOutboxID else { return }
        let all = outbox.pending + outbox.queued + outbox.drafts + outbox.recent
        let visible = selectedAccount == "all"
            ? all
            : all.filter { $0.account.lowercased() == selectedAccount.lowercased() }
        if !visible.contains(where: { $0.id == selID }) {
            selectedOutboxID = visible.first?.id
        }
    }

    // MARK: - Local Draft Protection & Background Flush

    func refreshLocalDraftsList() {
        localDrafts = cache.draftStorage.listSync()
        if let key = selectedLocalDraftKey, !localDrafts.contains(where: { $0.draftKey == key }) {
            selectedLocalDraftKey = nil
        }
    }

    @discardableResult
    func saveLocalDraftSync(_ draft: MailLocalDraft) -> Bool {
        let ok = cache.draftStorage.saveSync(draft)
        refreshLocalDraftsList()
        return ok
    }

    func removeLocalDraft(key: String) {
        cache.draftStorage.removeSync(key: key)
        refreshLocalDraftsList()
    }

    /// 写信窗关闭时同步本地落盘后，独立后台任务补存云端，避免窗口销毁取消网络请求导致草稿丢失
    func flushDraftOnWindowClose(_ draft: MailLocalDraft) {
        _ = saveLocalDraftSync(draft)
        let apiClient = api
        Task.detached(priority: .utility) { [weak self] in
            let effAccount = draft.account
            do {
                let saved = try await apiClient.saveDraft(
                    outboxID: draft.outboxID,
                    account: effAccount,
                    to: draft.to,
                    cc: draft.cc,
                    bcc: draft.bcc,
                    subject: draft.subject,
                    body: draft.body,
                    replyTo: draft.replyToMsgID,
                    attachments: draft.attachments,
                    preservePending: draft.mode == "edit_pending"
                )
                await MainActor.run { [weak self] in
                    guard let self else { return }
                    var updated = draft
                    updated.outboxID = saved.id
                    updated.syncState = "synced"
                    updated.lastError = nil
                    self.removeLocalDraft(key: draft.draftKey)
                    Task { await self.refreshOutbox(silent: true) }
                }
            } catch let err as MailClientError where err.isConflict && draft.mode == "edit_failed" {
                // 旧版服务端拒绝直接改 failed 记录时，自动另存为新草稿以免丢稿
                if let saved = try? await apiClient.saveDraft(
                    outboxID: nil,
                    account: effAccount,
                    to: draft.to,
                    cc: draft.cc,
                    bcc: draft.bcc,
                    subject: draft.subject,
                    body: draft.body,
                    replyTo: draft.replyToMsgID,
                    attachments: draft.attachments
                ) {
                    await MainActor.run { [weak self] in
                        guard let self else { return }
                        _ = saved
                        self.removeLocalDraft(key: draft.draftKey)
                        Task { await self.refreshOutbox(silent: true) }
                    }
                }
            } catch {
                // 保留本地暂存稿，标记 syncState = "failed"，发件箱里可一键恢复
                await MainActor.run { [weak self] in
                    var failed = draft
                    failed.syncState = "failed"
                    failed.lastError = error.localizedDescription
                    _ = self?.saveLocalDraftSync(failed)
                }
            }
        }
    }

    func openNewCompose() {
        let acct = defaultSendAccount
        let sig = signature(for: acct)
        let body = sig.isEmpty ? "" : "\n\n--\n\(sig)"
        openComposer(MailComposeDraftSeed(mode: "new", account: acct, body: body))
    }

    func openReply(all: Bool) {
        guard let detail = currentDetail,
              let target = detail.messages.last(where: { !$0.isOutbound }) ?? detail.messages.last else {
            return
        }
        openReply(to: target, all: all, account: detail.thread.account)
    }

    func openReply(to msg: MailMessage, all: Bool, account: String) {
        let effAcct = msg.account.isEmpty ? (account.isEmpty ? defaultSendAccount : account) : msg.account
        let seed = MailComposeDraftSeed.reply(to: msg, all: all, selfAccount: effAcct, signature: signature(for: effAcct))
        openComposer(seed)
    }

    func openForward() {
        guard let detail = currentDetail,
              let target = detail.messages.last(where: { !$0.isOutbound }) ?? detail.messages.last else {
            return
        }
        openForward(msg: target, account: detail.thread.account)
    }

    func openForward(msg: MailMessage, account: String) {
        let effAcct = msg.account.isEmpty ? (account.isEmpty ? defaultSendAccount : account) : msg.account
        let seed = MailComposeDraftSeed.forward(msg: msg, selfAccount: effAcct, signature: signature(for: effAcct))
        openComposer(seed)
    }

    func openComposer(_ seed: MailComposeDraftSeed) {
        if let handler = openComposerWindowHandler {
            handler(seed)
        } else {
            pendingComposeSeed = seed
        }
    }

    func enqueueUndoSend(item: MailOutboxItem) {
        scheduleUndoCountdown(for: item)
        Task { await refreshOutbox(silent: true) }
    }

    private func scheduleUndoCountdown(for item: MailOutboxItem) {
        guard item.status == "queued" else { return }
        let sendAfter = MailDateFormatter.parseISO(item.sendAfter) ?? Date().addingTimeInterval(10)
        let rem = max(1, Int(ceil(sendAfter.timeIntervalSinceNow)))
        let recips = item.to.joined(separator: "、")
        let entry = MailPendingUndoSend(
            id: item.id,
            subject: item.subject.isEmpty ? "（无主题）" : item.subject,
            recipients: recips.isEmpty ? "收件人" : recips,
            sendAfter: sendAfter,
            remainingSeconds: rem
        )
        if let idx = overlay.undoSends.firstIndex(where: { $0.id == item.id }) {
            overlay.undoSends[idx] = entry
        } else {
            overlay.undoSends.append(entry)
        }

        undoTimers[item.id]?.cancel()
        undoTimers[item.id] = Task { [weak self] in
            guard let self else { return }
            while !Task.isCancelled {
                let secs = Int(ceil(sendAfter.timeIntervalSinceNow))
                if secs <= 0 { break }
                if let idx = self.overlay.undoSends.firstIndex(where: { $0.id == item.id }),
                   self.overlay.undoSends[idx].remainingSeconds != secs {
                    self.overlay.undoSends[idx].remainingSeconds = secs
                }
                try? await Task.sleep(nanoseconds: 500_000_000)
            }
            guard !Task.isCancelled else { return }
            await self.flushQueuedSend(outboxID: item.id)
        }
    }

    func undoQueuedSend(outboxID: Int) async {
        undoTimers[outboxID]?.cancel()
        undoTimers.removeValue(forKey: outboxID)
        overlay.undoSends.removeAll(where: { $0.id == outboxID })
        suppressSSEUntil = Date().addingTimeInterval(2.5)
        do {
            let reverted = try await api.undoSend(outboxID: outboxID)
            showToast("已撤回发送，退回草稿箱")
            await refreshOutbox(silent: true)
            openComposer(.fromOutbox(reverted))
        } catch {
            showToast(error.localizedDescription, isError: true)
            await refreshOutbox(silent: true)
        }
    }

    func flushQueuedSend(outboxID: Int) async {
        undoTimers[outboxID]?.cancel()
        undoTimers.removeValue(forKey: outboxID)
        overlay.undoSends.removeAll(where: { $0.id == outboxID })
        suppressSSEUntil = Date().addingTimeInterval(2.5)
        do {
            try await api.flushQueued(outboxID: outboxID)
            showToast("邮件已发出")
            await refreshOutbox(silent: true)
            await loadThreads(fresh: false, silent: true)
        } catch {
            showToast(error.localizedDescription, isError: true)
            await refreshOutbox(silent: true)
        }
    }

    func sendPendingOutboxItem(_ item: MailOutboxItem, undoSeconds: Int = 10) async {
        do {
            let res = try await api.sendExistingOutbox(outboxID: item.id, undoSeconds: undoSeconds)
            if res.status == "queued" {
                enqueueUndoSend(item: res)
            } else {
                showToast("已发出")
                await refreshOutbox(silent: true)
            }
        } catch {
            showToast(error.localizedDescription, isError: true)
        }
    }

    func cancelOutboxItem(_ item: MailOutboxItem) async {
        suppressSSEUntil = Date().addingTimeInterval(2.5)
        do {
            try await api.cancelOutbox(outboxID: item.id)
            showToast("已丢弃")
            if selectedOutboxID == item.id { selectedOutboxID = nil }
            await refreshOutbox(silent: true)
        } catch {
            showToast(error.localizedDescription, isError: true)
        }
    }

    // MARK: - Accounts Inline Update

    func updateAccountMeta(email: String, displayLabel: String, colorTag: String) async {
        suppressSSEUntil = Date().addingTimeInterval(2.5)
        do {
            _ = try await api.updateAccountMeta(email: email, displayLabel: displayLabel, colorTag: colorTag)
            tabMemoryCache.removeAll()
            showToast("账号标识已更新")
            await loadThreads(fresh: false, silent: true)
        } catch {
            showToast(error.localizedDescription, isError: true)
        }
    }

    func setPrimaryAccount(_ email: String) async {
        do {
            _ = try await api.setPrimaryAccount(email)
            tabMemoryCache.removeAll()
            showToast("已将 \(email) 设为主邮箱")
            await loadThreads(fresh: false, silent: true)
        } catch {
            showToast(error.localizedDescription, isError: true)
        }
    }

    // MARK: - Notifications, Dock Badge & Toast

    func showToast(_ text: String, isError: Bool = false) {
        toastDismissTask?.cancel()
        overlay.toast = MailToastMessage(text: text, isError: isError)
        toastDismissTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 3_000_000_000)
            if !Task.isCancelled {
                self?.overlay.toast = nil
            }
        }
    }

    private func updateDockBadge() {
        let n = counts.todo > 0 ? counts.todo : counts.unread
        NSApp?.dockTile.badgeLabel = n > 0 ? "\(n)" : nil
    }

    private func requestNotificationPermissionIfNeeded() {
        guard Bundle.main.bundleURL.pathExtension == "app" else { return }
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound, .badge]) { _, _ in }
    }

    /// 严格仅对真正重要、需要关注的新来信弹通知，绝不在「全部收件」里对推广营销邮件乱弹横幅
    static func shouldNotifyThread(_ thread: MailThreadSummary) -> Bool {
        guard thread.isUnread, thread.box == "inbox", !thread.isSnoozed else { return false }
        guard thread.lane == "focus" else { return false }
        return thread.isImportant || thread.hasAction || thread.direct
    }

    private func notifyNewImportantThreads(_ list: [MailThreadSummary]) {
        guard Bundle.main.bundleURL.pathExtension == "app" else { return }
        var delivered = 0
        for t in list where Self.shouldNotifyThread(t) && !notifiedThreadKeys.contains(t.id) {
            notifiedThreadKeys.insert(t.id)
            guard delivered < 3 else { continue }
            delivered += 1
            let content = UNMutableNotificationContent()
            content.title = t.fromName
            content.subtitle = t.subject
            content.body = t.cachedDisplaySnippet
            content.sound = .default
            content.userInfo = [
                "account": t.account,
                "thread_key": t.threadKey,
                "thread_id": t.id,
            ]
            let req = UNNotificationRequest(identifier: "hkmail.\(t.id)", content: content, trigger: nil)
            UNUserNotificationCenter.current().add(req)
        }
    }

    /// 点击系统通知横幅直达对应邮件会话
    func openThreadFromNotification(account: String, threadKey: String) async {
        guard isSignedIn else { return }
        let targetID = "\(account.lowercased())::\(threadKey)"
        if selectedTab == .outbox || selectedTab == .trash || selectedTab == .spam || selectedTab == .sent {
            selectedTab = .all
        }
        activeBundleDomain = ""
        activeBundleDisplayName = ""
        isRemoteSearchMode = false
        if let hit = threads.first(where: { $0.id == targetID }) {
            selectThread(hit)
            return
        }
        await loadThreads(fresh: false, silent: true)
        if let hit = threads.first(where: { $0.id == targetID }) {
            selectThread(hit)
            return
        }
        // 即使不在当前栏分页中，也直接拉取会话详情展示
        selectedThreadID = targetID
        isLoadingDetail = true
        detailError = nil
        do {
            let detail = try await api.fetchThreadDetail(threadKey: threadKey, account: account, showImages: false)
            storeDetailInMemory(detail, id: targetID)
            currentDetail = detail
            await cache.saveDetail(detail)
        } catch {
            handleError(error, into: \.detailError)
        }
        isLoadingDetail = false
    }

    private func handleError(_ error: Error, into keyPath: ReferenceWritableKeyPath<MailStore, String?>) {
        if let clientErr = error as? MailClientError, clientErr.isUnauthorized {
            auth.handleUnauthorized()
            authStatus = .unauthenticated
            stopBackgroundLoops()
            authError = "登录会话已过期，请重新登录"
            return
        }
        self[keyPath: keyPath] = error.localizedDescription
    }
}
