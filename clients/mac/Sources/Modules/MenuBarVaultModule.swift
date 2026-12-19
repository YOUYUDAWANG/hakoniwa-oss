import AppKit
import Foundation
import SwiftUI

struct HKMenuBarAppEntry: Identifiable, Equatable {
    let bundleID: String
    let name: String
    let icon: NSImage?
    let isHidden: Bool
    let isLikelyMenuBar: Bool

    var id: String { bundleID }

    static func == (lhs: HKMenuBarAppEntry, rhs: HKMenuBarAppEntry) -> Bool {
        lhs.bundleID == rhs.bundleID && lhs.name == rhs.name && lhs.isHidden == rhs.isHidden && lhs.isLikelyMenuBar == rhs.isLikelyMenuBar
    }
}

/// 箱庭原生模块 2：macOS 27 原生菜单栏收纳管理（零权限 MenuBarClientCore 白名单断言 + 极简 ‹/› 收纳箭头）。
/// 特性：
/// - 菜单栏常驻极窄 `‹` / `›` 图标：左键一键收纳或临时展开（12 秒自动收回），右键快速管理；
/// - 结合系统 `com.apple.MenuBarAgent.plist` 精准列出真正有菜单栏图标的 App，常规窗口 App 折叠归入「其他运行中应用」；
/// - 未隐藏任何运行中 App 时不持有断言，退出或崩溃自动恢复全部图标（Fail-Open）。
final class MenuBarVaultModule: NSObject, HKNativeModule, ObservableObject {
    static let moduleID = "menubar_vault"
    static let shared = MenuBarVaultModule()

    let id = MenuBarVaultModule.moduleID
    let title = "菜单栏图标收纳"
    let defaultEnabled = true
    private(set) var isRunning = false

    @Published private(set) var hiddenBundleIDs: Set<String> = []
    @Published private(set) var apps: [HKMenuBarAppEntry] = []
    @Published private(set) var isTemporarilyRevealed: Bool = false
    @Published private(set) var lastError: String?

    var isSupportedOnSystem: Bool { HKMenuBarPrivate.isAvailable }
    var activeHiddenCount: Int {
        let runningIDs = Set(apps.map(\.bundleID))
        return hiddenBundleIDs.intersection(runningIDs).count
    }
    var menuBarApps: [HKMenuBarAppEntry] {
        apps.filter { $0.isHidden || $0.isLikelyMenuBar }
    }
    var otherRunningApps: [HKMenuBarAppEntry] {
        apps.filter { !$0.isHidden && !$0.isLikelyMenuBar }
    }
    var allListedHidden: Bool {
        !apps.isEmpty && apps.allSatisfy(\.isHidden)
    }

    private let hiddenKey = "hk.menubar.vault.hiddenBundleIDs"
    private let ownBundleID = Bundle.main.bundleIdentifier ?? "org.hakoniwa.hakoniwa"
    private static let allSystemItems: [NSNumber] = (0...255).map { NSNumber(value: $0) }

    private var knownBundleIDs: Set<String> = []
    private var activeAssertion: NSObject?
    private var pendingAssertions: [Int: NSObject] = [:]
    private var appliedAllowlist: Set<String>?
    private var assertionGeneration: Int = 0
    private var launchObs: NSObjectProtocol?
    private var termObs: NSObjectProtocol?
    private var revealTimer: Timer?
    private var toggleStatusItem: NSStatusItem?
    private(set) var managerPopover: NSPopover?

    private override init() {
        let own = Bundle.main.bundleIdentifier ?? "org.hakoniwa.hakoniwa"
        let saved = UserDefaults.standard.stringArray(forKey: "hk.menubar.vault.hiddenBundleIDs") ?? []
        self.hiddenBundleIDs = Set(saved.filter { !$0.hasPrefix("com.apple.") && $0 != own })
        super.init()
    }

    func start() {
        guard !isRunning else { return }
        isRunning = true
        installToggleStatusItem()
        observeWorkspace()
        refreshAppList(applyRestriction: true)
        updateToggleStatusItem()
    }

    func stop() {
        guard isRunning else { return }
        isRunning = false
        cancelRevealTimer()
        isTemporarilyRevealed = false
        removeWorkspaceObservers()
        managerPopover?.close()
        managerPopover = nil
        removeToggleStatusItem()
        releaseAssertion()
    }

    func toggleHidden(_ bundleID: String) {
        guard !bundleID.hasPrefix("com.apple."), bundleID != ownBundleID else { return }
        if !isRunning { start() }
        if hiddenBundleIDs.contains(bundleID) {
            hiddenBundleIDs.remove(bundleID)
        } else {
            hiddenBundleIDs.insert(bundleID)
            isTemporarilyRevealed = false
            cancelRevealTimer()
        }
        persistHidden()
        refreshAppList(applyRestriction: true)
    }

    func setTemporarilyRevealed(_ revealed: Bool, autoRehideSeconds: TimeInterval = 12) {
        guard isRunning else { return }
        isTemporarilyRevealed = revealed
        cancelRevealTimer()
        applyCurrentRestriction()
        updateToggleStatusItem()
        if revealed && autoRehideSeconds > 0 {
            revealTimer = Timer.scheduledTimer(withTimeInterval: autoRehideSeconds, repeats: false) { [weak self] _ in
                self?.setTemporarilyRevealed(false)
            }
        }
    }

    func hideAllListedApps() {
        if !isRunning { start() }
        refreshAppList(applyRestriction: false)
        let targets = apps.map(\.bundleID).filter { !$0.hasPrefix("com.apple.") && $0 != ownBundleID }
        guard !targets.isEmpty else { return }
        hiddenBundleIDs.formUnion(targets)
        isTemporarilyRevealed = false
        cancelRevealTimer()
        persistHidden()
        refreshAppList(applyRestriction: true)
    }

    func unhideAll() {
        hiddenBundleIDs.removeAll()
        isTemporarilyRevealed = false
        cancelRevealTimer()
        persistHidden()
        refreshAppList(applyRestriction: true)
    }

    func activateApp(_ bundleID: String) {
        if let app = NSRunningApplication.runningApplications(withBundleIdentifier: bundleID).first {
            app.activate(options: [.activateAllWindows])
        }
    }

    /// 纯算法：判断运行中进程是否应出现在菜单栏收纳列表（纳入 ActivityWatch 等顶层后台 App，剔除 Helper/插件/小组件噪音）。
    static func shouldIncludeApp(
        bundleID: String,
        bundlePath: String?,
        activationPolicy: NSApplication.ActivationPolicy,
        ownBundleID: String
    ) -> Bool {
        guard !bundleID.isEmpty, !bundleID.hasPrefix("com.apple."), bundleID != ownBundleID else { return false }
        let lowID = bundleID.lowercased()
        let excludedIDTokens = [
            ".helper", ".renderer", ".xplayer", ".widget", ".extension",
            ".findersync", "wechatappex", "cuaservice", ".crashpad", ".updater",
        ]
        if excludedIDTokens.contains(where: { lowID.contains($0) }) { return false }
        if let path = bundlePath?.lowercased() {
            if path.contains(".appex") || path.contains("/helpers/") || path.contains("/plugins/") || path.contains("/frameworks/") {
                return false
            }
            if activationPolicy == .prohibited {
                // 纳入直接安装在 Applications 下的无 Dock 菜单栏应用（如 ActivityWatch），排除系统深层守护进程
                return path.hasSuffix(".app") && path.contains("/applications/")
            }
        } else if activationPolicy == .prohibited {
            return false
        }
        return true
    }

    /// 从 macOS 27 `com.apple.MenuBarAgent.plist` 的 `TrailingItemPreferredPositions` 提取曾注册菜单栏图标的 Bundle ID。
    static func parseMenuBarAgentBundleIDs(from plistDict: [String: Any]) -> Set<String> {
        guard let positions = plistDict["TrailingItemPreferredPositions"] as? [String: Any] else {
            return []
        }
        var out: Set<String> = []
        for key in positions.keys {
            guard key.hasPrefix("status:") else { continue }
            let rest = key.dropFirst("status:".count)
            let bid: String
            if let range = rest.range(of: "::") {
                bid = String(rest[..<range.lowerBound])
            } else {
                bid = String(rest)
            }
            if !bid.isEmpty, bid.contains(".") {
                out.insert(bid)
            }
        }
        return out
    }

    private static func readSystemMenuBarBundleIDs() -> Set<String> {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        let path = "\(home)/Library/Preferences/com.apple.MenuBarAgent.plist"
        guard let dict = NSDictionary(contentsOfFile: path) as? [String: Any] else { return [] }
        return parseMenuBarAgentBundleIDs(from: dict)
    }

    static func isLikelyMenuBarApp(
        bundleID: String,
        activationPolicy: NSApplication.ActivationPolicy,
        agentBundleIDs: Set<String>
    ) -> Bool {
        if agentBundleIDs.contains(bundleID) { return true }
        // 无 Dock 菜单栏常驻 App（.accessory）及通过白名单进入的顶层 .prohibited（如 ActivityWatch）天然属于菜单栏应用
        return activationPolicy != .regular
    }

    func refreshAppList(applyRestriction: Bool = false) {
        let runningApps = NSWorkspace.shared.runningApplications
        let agentBundleIDs = Self.readSystemMenuBarBundleIDs()
        var seen: Set<String> = []
        var entries: [HKMenuBarAppEntry] = []

        for app in runningApps {
            guard let bid = app.bundleIdentifier, !bid.isEmpty else { continue }
            knownBundleIDs.insert(bid)
            guard Self.shouldIncludeApp(
                bundleID: bid,
                bundlePath: app.bundleURL?.path,
                activationPolicy: app.activationPolicy,
                ownBundleID: ownBundleID
            ) else { continue }
            guard !seen.contains(bid) else { continue }
            seen.insert(bid)
            let name = app.localizedName ?? bid
            let likely = Self.isLikelyMenuBarApp(
                bundleID: bid,
                activationPolicy: app.activationPolicy,
                agentBundleIDs: agentBundleIDs
            )
            entries.append(HKMenuBarAppEntry(
                bundleID: bid,
                name: name,
                icon: app.icon,
                isHidden: hiddenBundleIDs.contains(bid),
                isLikelyMenuBar: likely
            ))
        }

        // 已收纳置顶，其余按名字排序
        entries.sort { a, b in
            if a.isHidden != b.isHidden { return a.isHidden }
            return a.name.localizedCaseInsensitiveCompare(b.name) == .orderedAscending
        }
        apps = entries

        if applyRestriction && isRunning {
            applyCurrentRestriction()
        }
        updateToggleStatusItem()
    }

    /// 纯算法：计算发给 MenuBarAgent 的白名单（保留所有已知与运行中 App，仅减去当前需隐藏的集合，永不隐藏自身）。
    static func computeAllowlist(
        running: Set<String>,
        known: Set<String>,
        hidden: Set<String>,
        ownBundleID: String
    ) -> Set<String> {
        running.union(known).subtracting(hidden).union([ownBundleID])
    }

    private func applyCurrentRestriction() {
        guard isSupportedOnSystem else {
            releaseAssertion()
            return
        }
        let runningIDs = Set(NSWorkspace.shared.runningApplications.compactMap(\.bundleIdentifier))
        knownBundleIDs.formUnion(runningIDs)

        let effectiveHidden = isTemporarilyRevealed ? Set<String>() : hiddenBundleIDs
        let hasActiveHidden = !runningIDs.intersection(effectiveHidden).subtracting([ownBundleID]).isEmpty
        guard hasActiveHidden else {
            releaseAssertion()
            lastError = nil
            return
        }

        let targetAllowlist = Self.computeAllowlist(
            running: runningIDs,
            known: knownBundleIDs,
            hidden: effectiveHidden,
            ownBundleID: ownBundleID
        )
        if appliedAllowlist == targetAllowlist && activeAssertion != nil {
            return
        }

        assertionGeneration += 1
        let gen = assertionGeneration
        let previous = activeAssertion
        let created = HKMenuBarPrivate.activate(
            allowing: Array(targetAllowlist).sorted(),
            systemItems: Self.allSystemItems
        ) { [weak self] error in
            DispatchQueue.main.async {
                guard let self else { return }
                let token = self.pendingAssertions.removeValue(forKey: gen)
                if let error {
                    if gen == self.assertionGeneration {
                        self.lastError = error.localizedDescription
                        self.releaseAssertion()
                    } else if let token {
                        HKMenuBarPrivate.invalidate(token)
                    }
                    return
                }
                if gen == self.assertionGeneration {
                    self.lastError = nil
                    self.appliedAllowlist = targetAllowlist
                    // 新断言生效后再释放旧断言，避免菜单栏闪烁
                    if let prev = previous, prev !== self.activeAssertion {
                        HKMenuBarPrivate.invalidate(prev)
                    }
                } else if let token {
                    HKMenuBarPrivate.invalidate(token)
                }
            }
        }

        if let created {
            pendingAssertions[gen] = created
            activeAssertion = created
            appliedAllowlist = targetAllowlist
        } else {
            releaseAssertion()
        }
    }

    private func releaseAssertion() {
        assertionGeneration += 1
        for (_, asr) in pendingAssertions {
            HKMenuBarPrivate.invalidate(asr)
        }
        pendingAssertions.removeAll()
        if let asr = activeAssertion {
            HKMenuBarPrivate.invalidate(asr)
            activeAssertion = nil
        }
        appliedAllowlist = nil
    }

    private func persistHidden() {
        UserDefaults.standard.set(Array(hiddenBundleIDs).sorted(), forKey: hiddenKey)
    }

    private func cancelRevealTimer() {
        revealTimer?.invalidate()
        revealTimer = nil
    }

    // MARK: - 极简菜单栏 ‹/› 一键展开/收纳箭头

    private func installToggleStatusItem() {
        guard isSupportedOnSystem, toggleStatusItem == nil else { return }
        let item = NSStatusBar.system.statusItem(withLength: 18)
        item.autosaveName = "org.hakoniwa.hakoniwa.vault_toggle"
        if let btn = item.button {
            btn.imagePosition = .imageOnly
            btn.target = self
            btn.action = #selector(handleToggleBarClick(_:))
            btn.sendAction(on: [.leftMouseUp, .rightMouseUp])
        }
        toggleStatusItem = item
        updateToggleStatusItem()
    }

    private func removeToggleStatusItem() {
        if let item = toggleStatusItem {
            NSStatusBar.system.removeStatusItem(item)
            toggleStatusItem = nil
        }
    }

    private func updateToggleStatusItem() {
        guard let btn = toggleStatusItem?.button else { return }
        let count = activeHiddenCount
        let isRevealed = count > 0 && isTemporarilyRevealed
        let symbolName = isRevealed ? "chevron.right" : "chevron.left"
        let cfg = NSImage.SymbolConfiguration(pointSize: 10.5, weight: .semibold)
        let img = NSImage(systemSymbolName: symbolName, accessibilityDescription: "菜单栏图标收纳")?
            .withSymbolConfiguration(cfg)
        img?.isTemplate = true
        btn.image = img
        btn.alphaValue = count > 0 ? 1.0 : 0.52
        if count == 0 {
            btn.toolTip = "箱庭菜单栏收纳：左键一键收纳其他图标，右键管理"
        } else if isRevealed {
            btn.toolTip = "已临时展开 \(count) 个图标：左键立即收回，右键管理"
        } else {
            btn.toolTip = "已收纳 \(count) 个图标：左键临时展开（12秒），右键管理"
        }
    }

    @objc private func handleToggleBarClick(_ sender: NSStatusBarButton) {
        if let ev = NSApp.currentEvent, ev.type == .rightMouseUp {
            showToggleContextMenu(sender)
            return
        }
        if activeHiddenCount == 0 {
            hideAllListedApps()
        } else {
            setTemporarilyRevealed(!isTemporarilyRevealed)
        }
    }

    private func showToggleContextMenu(_ sender: NSStatusBarButton) {
        guard let item = toggleStatusItem else { return }
        let menu = NSMenu()
        if activeHiddenCount > 0 {
            let toggleReveal = NSMenuItem(
                title: isTemporarilyRevealed ? "立即收回已隐藏图标" : "临时展开已隐藏图标 (12秒)",
                action: #selector(menuToggleReveal),
                keyEquivalent: ""
            )
            toggleReveal.target = self
            menu.addItem(toggleReveal)

            let restore = NSMenuItem(title: "恢复全部菜单栏图标", action: #selector(menuUnhideAll), keyEquivalent: "")
            restore.target = self
            menu.addItem(restore)
        } else {
            let hideAll = NSMenuItem(title: "一键收纳其他图标", action: #selector(menuHideAll), keyEquivalent: "")
            hideAll.target = self
            menu.addItem(hideAll)
        }
        menu.addItem(.separator())
        let manage = NSMenuItem(title: "管理菜单栏图标…", action: #selector(menuOpenManager), keyEquivalent: "")
        manage.target = self
        menu.addItem(manage)

        item.menu = menu
        sender.performClick(nil)
        item.menu = nil
    }

    @objc private func menuToggleReveal() { setTemporarilyRevealed(!isTemporarilyRevealed) }
    @objc private func menuHideAll() { hideAllListedApps() }
    @objc private func menuUnhideAll() { unhideAll() }
    @objc private func menuOpenManager() {
        guard let button = toggleStatusItem?.button else { return }
        showManager(relativeTo: button)
    }

    func showManager(relativeTo anchor: NSView) {
        refreshAppList(applyRestriction: false)
        let popover = managerPopover ?? NSPopover()
        if managerPopover == nil {
            popover.behavior = .transient
            let manager = HKMenuBarVaultManagerView(vault: self, onClose: { [weak popover] in popover?.close() })
                .padding(.horizontal, 18)
                .padding(.vertical, 15)
                .frame(width: 328)
                .fixedSize(horizontal: true, vertical: true)
            popover.contentViewController = NSHostingController(rootView: manager)
            managerPopover = popover
        }
        popover.show(relativeTo: anchor.bounds, of: anchor, preferredEdge: .minY)
        popover.contentViewController?.view.window?.makeKey()
    }

    private func observeWorkspace() {
        let nc = NSWorkspace.shared.notificationCenter
        launchObs = nc.addObserver(forName: NSWorkspace.didLaunchApplicationNotification, object: nil, queue: .main) { [weak self] _ in
            self?.refreshAppList(applyRestriction: true)
        }
        termObs = nc.addObserver(forName: NSWorkspace.didTerminateApplicationNotification, object: nil, queue: .main) { [weak self] _ in
            self?.refreshAppList(applyRestriction: true)
        }
    }

    private func removeWorkspaceObservers() {
        let nc = NSWorkspace.shared.notificationCenter
        if let o = launchObs { nc.removeObserver(o); launchObs = nil }
        if let o = termObs { nc.removeObserver(o); termObs = nil }
    }
}

/// 收纳图标自己的管理列表，监控面板的「菜单栏」页也使用这份列表。
struct HKMenuBarVaultManagerView: View {
    @ObservedObject var vault: MenuBarVaultModule
    var onClose: () -> Void

    private let mintAccent = Color(red: 0.14, green: 0.68, blue: 0.50)

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            if !vault.isSupportedOnSystem {
                Text("当前系统版本不支持原生菜单栏隐藏，可前往系统设置管理。")
                    .font(.system(size: 11.5))
                    .foregroundStyle(.secondary)
            } else {
                if let err = vault.lastError, !err.isEmpty {
                    Text(err)
                        .font(.system(size: 11))
                        .foregroundStyle(Color(red: 0.88, green: 0.30, blue: 0.28))
                        .lineLimit(2)
                }

                ScrollView(.vertical, showsIndicators: true) {
                    LazyVStack(alignment: .leading, spacing: 4) {
                        ForEach(vault.menuBarApps) { app in
                            vaultAppRow(app)
                        }

                        if !vault.otherRunningApps.isEmpty {
                            DisclosureGroup {
                                ForEach(vault.otherRunningApps) { app in
                                    vaultAppRow(app)
                                }
                            } label: {
                                Text("其他运行中应用 (\(vault.otherRunningApps.count))")
                                    .font(.system(size: 10.5, weight: .medium))
                                    .foregroundStyle(.secondary.opacity(0.75))
                            }
                            .padding(.top, 8)
                            .padding(.bottom, 2)
                        }
                    }
                    .padding(.trailing, 2)
                }
                .frame(height: 214)

                HStack(spacing: 10) {
                    if !vault.allListedHidden && !vault.apps.isEmpty {
                        Button("全部隐藏") {
                            vault.hideAllListedApps()
                        }
                        .buttonStyle(.plain)
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(mintAccent)
                    }
                    if !vault.hiddenBundleIDs.isEmpty {
                        Button("全部恢复") {
                            vault.unhideAll()
                        }
                        .buttonStyle(.plain)
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(.secondary)
                    }
                    Spacer()
                    Button("系统设置…") {
                        openSystemMenuBarSettings()
                    }
                    .buttonStyle(.plain)
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(.secondary)
                }
            }
        }
    }

    private func vaultAppRow(_ app: HKMenuBarAppEntry) -> some View {
        Button {
            vault.toggleHidden(app.bundleID)
        } label: {
            HStack(spacing: 9) {
                if let icon = app.icon {
                    Image(nsImage: icon)
                        .resizable()
                        .interpolation(.high)
                        .frame(width: 18, height: 18)
                        .opacity(app.isHidden ? 0.50 : 1.0)
                }
                Text(app.name)
                    .font(.system(size: 12, weight: app.isHidden ? .medium : .regular))
                    .foregroundStyle(app.isHidden ? .secondary : .primary)
                    .lineLimit(1)
                    .frame(maxWidth: .infinity, alignment: .leading)

                Text(app.isHidden ? "已隐藏" : "显示中")
                    .font(.system(size: 10.5, weight: .medium))
                    .foregroundStyle(app.isHidden ? mintAccent : .secondary)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 3)
                    .background(
                        Capsule().fill(app.isHidden ? mintAccent.opacity(0.14) : Color.primary.opacity(0.06))
                    )
            }
            .padding(.vertical, 4)
            .padding(.horizontal, 2)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private func openSystemMenuBarSettings() {
        onClose()
        if let url = URL(string: "x-apple.systempreferences:com.apple.ControlCenter-Settings.extension") {
            NSWorkspace.shared.open(url)
        }
    }
}
