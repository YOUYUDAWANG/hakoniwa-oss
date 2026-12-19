import AppKit
import SwiftUI
import UniformTypeIdentifiers

enum HKNotchTab: String, CaseIterable, Identifiable {
    case xiaoxia = "小夏"
    case focus = "专注"
    case burn = "算力"
    case shelf = "暂存"
    case music = "音栖"

    var id: String { rawValue }
}

struct HKNotchShelfItem: Identifiable, Equatable {
    let id: UUID
    let url: URL
    let name: String
    let sizeText: String
    let isDirectory: Bool

    var icon: NSImage {
        let img = NSWorkspace.shared.icon(forFile: url.path)
        img.size = NSSize(width: 40, height: 40)
        return img
    }
}

/// 灵动岛文件暂存架：把 Finder / 桌面 / 浏览器里的文件或截图拖到 MacBook 刘海即可暂存，随时拖出到任意 App 或隔空投送。
final class HKNotchShelfStore: ObservableObject {
    static let shared = HKNotchShelfStore()
    @Published private(set) var items: [HKNotchShelfItem] = []

    private let maxItems = 12
    private lazy var cacheDir: URL = {
        let base = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask).first
            ?? URL(fileURLWithPath: NSTemporaryDirectory())
        let dir = base.appendingPathComponent("org.hakoniwa.hakoniwa/NotchShelf", isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }()

    func addFiles(_ urls: [URL]) {
        var changed = false
        for raw in urls {
            let url = raw.standardizedFileURL
            guard url.isFileURL, FileManager.default.fileExists(atPath: url.path) else { continue }
            if let existingIdx = items.firstIndex(where: { $0.url == url }) {
                let existing = items.remove(at: existingIdx)
                items.insert(existing, at: 0)
                changed = true
                continue
            }
            let values = try? url.resourceValues(forKeys: [.fileSizeKey, .isDirectoryKey, .localizedNameKey])
            let isDir = values?.isDirectory ?? false
            let name = values?.localizedName ?? url.lastPathComponent
            let sizeText: String = {
                if isDir { return "文件夹" }
                let bytes = Int64(values?.fileSize ?? 0)
                return ByteCountFormatter.string(fromByteCount: bytes, countStyle: .file)
            }()
            items.insert(HKNotchShelfItem(id: UUID(), url: url, name: name, sizeText: sizeText, isDirectory: isDir), at: 0)
            changed = true
        }
        if items.count > maxItems {
            items = Array(items.prefix(maxItems))
        }
        if changed {
            objectWillChange.send()
        }
    }

    func addImageData(_ data: Data, suggestedName: String = "截图") {
        let fmt = DateFormatter()
        fmt.dateFormat = "HHmmss"
        let dest = cacheDir.appendingPathComponent("\(suggestedName)-\(fmt.string(from: Date())).png")
        if let img = NSImage(data: data),
           let tiff = img.tiffRepresentation,
           let rep = NSBitmapImageRep(data: tiff),
           let png = rep.representation(using: .png, properties: [:]) {
            try? png.write(to: dest)
            addFiles([dest])
        }
    }

    func remove(_ id: UUID) {
        items.removeAll { $0.id == id }
    }

    func clearAll() {
        items.removeAll()
    }

    func copyToPasteboard(_ item: HKNotchShelfItem) {
        let pb = NSPasteboard.general
        pb.clearContents()
        pb.writeObjects([item.url as NSURL])
    }

    func revealInFinder(_ item: HKNotchShelfItem) {
        NSWorkspace.shared.activateFileViewerSelecting([item.url])
    }

    func airDrop(_ urls: [URL]) {
        guard !urls.isEmpty, let service = NSSharingService(named: .sendViaAirDrop) else { return }
        if service.canPerform(withItems: urls) {
            service.perform(withItems: urls)
        }
    }

    func pickFilesFromPanel() {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = true
        panel.canChooseDirectories = true
        panel.canChooseFiles = true
        panel.prompt = "加入暂存架"
        NSApp.activate(ignoringOtherApps: true)
        if panel.runModal() == .OK {
            addFiles(panel.urls)
        }
    }
}

/// 硬件刘海几何信息
struct HKNotchGeometry: Equatable {
    let screenFrame: NSRect
    let notchWidth: CGFloat
    let notchHeight: CGFloat
    let hasHardwareNotch: Bool

    var centerX: CGFloat { screenFrame.midX }
    var topY: CGFloat { screenFrame.maxY }

    static func detect(for screen: NSScreen) -> HKNotchGeometry {
        let topInset = screen.safeAreaInsets.top
        if topInset > 0,
           let leftArea = screen.auxiliaryTopLeftArea,
           let rightArea = screen.auxiliaryTopRightArea {
            let gap = max(140, rightArea.minX - leftArea.maxX)
            return HKNotchGeometry(
                screenFrame: screen.frame,
                notchWidth: gap,
                notchHeight: max(32, topInset),
                hasHardwareNotch: true
            )
        }
        return HKNotchGeometry(
            screenFrame: screen.frame,
            notchWidth: 186,
            notchHeight: 32,
            hasHardwareNotch: false
        )
    }
}

/// 跨桌面硬件刘海幕布面板：
/// - 被动悬停保持 allowsKeyFocus = false，绝不抢前台 App 焦点；
/// - 仅在 ⌃⌥Space 显式呼出或用户点击输入框时允许成为 key window，Esc / 收起时立即释放并归还焦点。
private final class HKNotchPanel: NSPanel {
    var allowsKeyFocus = false
    var onEscapeKey: (() -> Void)?

    override var canBecomeKey: Bool { allowsKeyFocus }
    override var canBecomeMain: Bool { false }

    override func cancelOperation(_ sender: Any?) {
        onEscapeKey?()
    }
}

/// 箱庭原生模块 3：MacBook 硬件刘海跨桌面灵动岛
/// - 平时零打扰隐藏于硬件刘海；放歌 / 专注倒计时 / AI 高速输出 / 拖文件到刘海时自动从左右长出黑耳朵；
/// - 鼠标悬停刘海或点击耳翼顺滑向下展开为 4 页暗色灵动岛（音栖播控 / 算力燃耗与额度 / 专注断点 / 文件暂存架）；
/// - 托管原 ADHDNotchController 专注展示，消除重复浮条；箱庭自身进入铺刘海全屏且在前台时自动让路。
@objc(HKNotchIslandModule)
final class NotchIslandModule: NSObject, ObservableObject, HKNativeModule {
    static let moduleID = "notch_island"
    static let shared = NotchIslandModule()

    let id = NotchIslandModule.moduleID
    let title = "硬件刘海灵动岛"
    let defaultEnabled = true
    private(set) var isRunning = false

    let prefs = HKNotchPreferences.shared
    var onOpenSettings: (() -> Void)?
    var onOpenPosture: ((String) -> Void)?
    var onOpenTaskThread: ((Int) -> Void)?
    var onOpenDecide: (() -> Void)?
    var onSeekMusic: ((Double) -> Void)?
    var onPrefsDidChange: (([String: Any]) -> Void)?
    var onPrefsChanged: (([String: Any]) -> Void)?

    @Published var isExpanded = false {
        didSet {
            HKSystemMetrics.shared.isNotchExpanded = isExpanded
            updatePanelInteractivity()
        }
    }
    /// 错峰内容显隐：黑壳先形变、内容轻度模糊浮现；收起时内容先淡出、黑壳干净吸回刘海
    @Published var contentVisible = false
    /// 鼠标刚接触刘海、等待防误触延迟时的微微外扩呼吸反馈
    @Published var hoverPeeking = false
    @Published var activeTab: HKNotchTab = .xiaoxia
    @Published var isEditingInput = false
    @Published var focusInputNonce: Int = 0
    @Published var showCallView = false
    @Published var isDropTargeted = false {
        didSet {
            updatePanelInteractivity()
        }
    }
    @Published private(set) var geometry = HKNotchGeometry(
        screenFrame: NSRect(x: 0, y: 0, width: 1512, height: 982),
        notchWidth: 186,
        notchHeight: 32,
        hasHardwareNotch: true
    )

    static let canvasWidth: CGFloat = 668
    static let canvasHeight: CGFloat = 316
    var expandedWidth: CGFloat { prefs.sizePreset.expandedSize.width }
    var expandedHeight: CGFloat { prefs.sizePreset.expandedSize.height }

    private var panel: HKNotchPanel?
    private var hostView: NSHostingView<HKNotchIslandRootView>?
    private var globalMouseMonitor: Any?
    private var localMouseMonitor: Any?
    private var openTimer: DispatchWorkItem?
    private var closeTimer: DispatchWorkItem?
    private var contentRevealWork: DispatchWorkItem?
    private var shellCollapseWork: DispatchWorkItem?
    private var appInNotchFullscreen = false
    private var otherAppFullscreen = false
    private var pinnedOpen = false
    private weak var previousFrontmostApp: NSRunningApplication?
    private var lastSwipeSkipAt: TimeInterval = 0
    private var lastGestureToggleAt: TimeInterval = 0
    private var screenObserver: NSObjectProtocol?
    private var appActiveObserver: NSObjectProtocol?
    private var appResignObserver: NSObjectProtocol?
    private var wsActivateObserver: NSObjectProtocol?
    private var wsSpaceObserver: NSObjectProtocol?

    var hasLiveCompactActivity: Bool {
        let liveCurtain = MainActor.assumeIsolated {
            VoiceCallEngine.shared.phase.isActive
                || NotchCurtainClient.shared.dndActive
                || !NotchCurtainClient.shared.activeTasks.isEmpty
        }
        return liveCurtain
            || (prefs.earMusic && MusicWidgetBridge.shared.currentSnapshot.effectivePlaying)
            || (prefs.earFocus && ADHDNotchController.shared.hasActiveSession)
            || (prefs.earBurn && HKSystemMetrics.shared.tokenFlow.effectiveTokensPerSec >= 15)
            || isDropTargeted
            || hoverPeeking
    }

    var currentCompactWidth: CGFloat {
        let base = geometry.notchWidth
        let peekBoost: CGFloat = hoverPeeking ? 12 : 0
        if isDropTargeted { return max(base + 184, 368) }
        let (callActive, hasTasks, hasAttention, dndActive) = MainActor.assumeIsolated {
            (
                VoiceCallEngine.shared.phase.isActive,
                !NotchCurtainClient.shared.activeTasks.isEmpty,
                NotchCurtainClient.shared.attentionTaskCount > 0,
                NotchCurtainClient.shared.dndActive
            )
        }
        if callActive { return base + 178 + peekBoost }
        if hasAttention { return base + 172 + peekBoost }
        if hasTasks { return base + 156 + peekBoost }
        if dndActive { return base + 132 + peekBoost }
        if prefs.earMusic && MusicWidgetBridge.shared.currentSnapshot.effectivePlaying { return base + 124 + peekBoost }
        if prefs.earFocus && ADHDNotchController.shared.hasActiveSession { return base + 140 + peekBoost }
        if prefs.earBurn && HKSystemMetrics.shared.tokenFlow.effectiveTokensPerSec >= 15 { return base + 148 + peekBoost }
        return base + (hoverPeeking ? 22 : 0)
    }

    func currentPrefsPayload() -> [String: Any] {
        prefs.toDictionary(moduleEnabled: HKModuleManager.shared.isEnabled(id))
    }

    func applyPrefsPatch(_ patch: [String: Any]) {
        if let on = patch["enabled"] as? Bool {
            HKModuleManager.shared.setEnabled(id, on)
        }
        prefs.applyPatch(patch)
        ensureActiveTabValid()
        refreshGeometry()
        updateOtherAppFullscreenState()
        updatePanelVisibility()
    }

    func previewFromSettings() {
        if !HKModuleManager.shared.isEnabled(id) {
            HKModuleManager.shared.setEnabled(id, true)
            onPrefsDidChange?(currentPrefsPayload())
        }
        guard isRunning else { return }
        if isExpanded {
            collapse(force: true)
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.28) { [weak self] in
                guard let self else { return }
                self.openTab(self.preferredDefaultTab(), pinned: false)
            }
        } else {
            openTab(preferredDefaultTab(), pinned: false)
        }
    }

    func start() {
        guard !isRunning else { return }
        isRunning = true
        ADHDNotchController.shared.hostedByIsland = true
        prefs.onChange = { [weak self] in
            guard let self else { return }
            self.ensureActiveTabValid()
            self.refreshGeometry()
            self.updateOtherAppFullscreenState()
            self.updatePanelVisibility()
            let payload = self.currentPrefsPayload()
            self.onPrefsDidChange?(payload)
            self.onPrefsChanged?(payload)
        }
        ensureActiveTabValid()
        refreshGeometry()
        setupPanel()
        installMonitors()
        installObservers()
        updateOtherAppFullscreenState()
        updatePanelVisibility()
        Task { @MainActor in
            NotchCurtainClient.shared.startPolling()
            await VoiceCallEngine.shared.loadVoicesIfNeeded()
        }
    }

    func stop() {
        guard isRunning else { return }
        isRunning = false
        prefs.onChange = nil
        cancelTimers()
        if let m = globalMouseMonitor { NSEvent.removeMonitor(m); globalMouseMonitor = nil }
        if let m = localMouseMonitor { NSEvent.removeMonitor(m); localMouseMonitor = nil }
        if let o = screenObserver { NotificationCenter.default.removeObserver(o); screenObserver = nil }
        if let o = appActiveObserver { NotificationCenter.default.removeObserver(o); appActiveObserver = nil }
        if let o = appResignObserver { NotificationCenter.default.removeObserver(o); appResignObserver = nil }
        if let o = wsActivateObserver { NSWorkspace.shared.notificationCenter.removeObserver(o); wsActivateObserver = nil }
        if let o = wsSpaceObserver { NSWorkspace.shared.notificationCenter.removeObserver(o); wsSpaceObserver = nil }
        releaseInputFocus(restorePreviousApp: false)
        hoverPeeking = false
        contentVisible = false
        isExpanded = false
        HKSystemMetrics.shared.isNotchExpanded = false
        panel?.orderOut(nil)
        panel = nil
        hostView = nil
        ADHDNotchController.shared.hostedByIsland = false
        Task { @MainActor in
            VoiceCallEngine.shared.endCall()
            NotchCurtainClient.shared.stopPolling()
        }
    }

    func setAppInNotchFullscreen(_ full: Bool) {
        setAppNotchFullscreen(full)
    }

    func setAppNotchFullscreen(_ full: Bool) {
        appInNotchFullscreen = full
        updatePanelVisibility()
    }

    // MARK: - 刘海幕布焦点与电话呼出状态机（P0-10 修复）

    func requestInputFocus() {
        guard let panel, isRunning else { return }
        if let front = NSWorkspace.shared.frontmostApplication,
           front.bundleIdentifier != Bundle.main.bundleIdentifier {
            previousFrontmostApp = front
        }
        pinnedOpen = true
        isEditingInput = true
        panel.allowsKeyFocus = true
        panel.ignoresMouseEvents = false
        NSApp.activate(ignoringOtherApps: true)
        panel.makeKeyAndOrderFront(nil)
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.06) { [weak self] in
            self?.focusInputNonce += 1
        }
    }

    func releaseInputFocus(restorePreviousApp: Bool) {
        isEditingInput = false
        panel?.allowsKeyFocus = false
        if panel?.isKeyWindow == true {
            panel?.resignKey()
        }
        if restorePreviousApp, let prev = previousFrontmostApp, !prev.isTerminated {
            previousFrontmostApp = nil
            prev.activate()
        } else {
            previousFrontmostApp = nil
        }
    }

    func summonXiaoxiaCurtain(focusInput: Bool) {
        if !isRunning {
            HKModuleManager.shared.setEnabled(id, true)
        }
        guard isRunning else { return }
        showCallView = false
        openTab(.xiaoxia, pinned: focusInput)
        Task { @MainActor in await NotchCurtainClient.shared.refreshAll() }
        if focusInput {
            requestInputFocus()
        }
    }

    func toggleXiaoxiaCurtainFromHotKey() {
        if isExpanded && activeTab == .xiaoxia && !showCallView {
            prefs.performHaptic(.levelChange)
            collapse(force: true, restorePreviousApp: true)
        } else {
            summonXiaoxiaCurtain(focusInput: true)
        }
    }

    /// 外部深链专用：仅展开刘海通话待接通界面，绝不自动启动麦克风录音
    func openVoiceCallCurtainWithoutDialing() {
        if !isRunning {
            HKModuleManager.shared.setEnabled(id, true)
        }
        guard isRunning else { return }
        showCallView = true
        openTab(.xiaoxia, pinned: true, forceAllowTab: true)
    }

    func toggleVoiceCallCurtain(forceOpen: Bool = false) {
        if !isRunning {
            HKModuleManager.shared.setEnabled(id, true)
        }
        guard isRunning else { return }
        Task { @MainActor in
            let engine = VoiceCallEngine.shared
            if engine.phase.isActive {
                if self.isExpanded && self.activeTab == .xiaoxia && self.showCallView && !forceOpen {
                    self.collapse(force: true)
                } else {
                    self.showCallView = true
                    self.openTab(.xiaoxia, pinned: true, forceAllowTab: true)
                }
            } else {
                self.showCallView = true
                self.openTab(.xiaoxia, pinned: true, forceAllowTab: true)
                engine.startCall()
            }
        }
    }

    private func ensureActiveTabValid() {
        let allowed = prefs.visibleNotchTabs
        if !allowed.contains(activeTab), let first = allowed.first {
            activeTab = first
        }
    }

    func selectTab(_ tab: HKNotchTab) {
        guard prefs.visibleNotchTabs.contains(tab), activeTab != tab else { return }
        prefs.performHaptic(.alignment)
        withAnimation(.spring(response: 0.26, dampingFraction: 0.86)) {
            activeTab = tab
        }
    }

    func openTab(_ tab: HKNotchTab, pinned: Bool = false, forceAllowTab: Bool = false) {
        guard isRunning else { return }
        let allowed = prefs.visibleNotchTabs
        activeTab = (forceAllowTab || allowed.contains(tab)) ? tab : (allowed.first ?? .xiaoxia)
        pinnedOpen = pinned
        cancelTimers()
        hoverPeeking = false
        if !isExpanded {
            prefs.performHaptic(.alignment)
            withAnimation(prefs.animStyle.openSpring) {
                isExpanded = true
            }
            let reveal = DispatchWorkItem { [weak self] in
                guard let self, self.isExpanded else { return }
                withAnimation(.easeOut(duration: 0.18)) {
                    self.contentVisible = true
                }
            }
            contentRevealWork = reveal
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.045, execute: reveal)
        } else if !contentVisible {
            withAnimation(.easeOut(duration: 0.14)) {
                contentVisible = true
            }
        }
        panel?.orderFrontRegardless()
    }

    func collapse(force: Bool = false, restorePreviousApp: Bool = false) {
        if (pinnedOpen || isEditingInput) && !force { return }
        releaseInputFocus(restorePreviousApp: restorePreviousApp)
        pinnedOpen = false
        isDropTargeted = false
        hoverPeeking = false
        cancelTimers()
        guard isExpanded else { return }
        withAnimation(.easeIn(duration: 0.10)) {
            contentVisible = false
        }
        let shrink = DispatchWorkItem { [weak self] in
            guard let self else { return }
            withAnimation(self.prefs.animStyle.closeSpring) {
                self.isExpanded = false
            }
        }
        shellCollapseWork = shrink
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.035, execute: shrink)
    }

    func toggleExpanded(defaultTab: HKNotchTab? = nil) {
        if isExpanded {
            prefs.performHaptic(.levelChange)
            collapse(force: true)
        } else {
            let tab = defaultTab ?? preferredDefaultTab()
            openTab(tab, pinned: true)
        }
    }

    func preferredDefaultTab() -> HKNotchTab {
        let allowed = prefs.visibleNotchTabs
        if isDropTargeted, allowed.contains(.shelf) { return .shelf }
        let callActive = MainActor.assumeIsolated { VoiceCallEngine.shared.phase.isActive }
        if callActive, allowed.contains(.xiaoxia) { return .xiaoxia }
        switch prefs.defaultTab {
        case .xiaoxia where allowed.contains(.xiaoxia): return .xiaoxia
        case .music where allowed.contains(.music): return .music
        case .burn where allowed.contains(.burn): return .burn
        case .focus where allowed.contains(.focus): return .focus
        case .shelf where allowed.contains(.shelf): return .shelf
        default:
            if allowed.contains(.xiaoxia) { return .xiaoxia }
            if ADHDNotchController.shared.hasActiveSession, allowed.contains(.focus) { return .focus }
            if MusicWidgetBridge.shared.currentSnapshot.hasSong, allowed.contains(.music) { return .music }
            if allowed.contains(.burn) { return .burn }
            return allowed.first ?? .xiaoxia
        }
    }

    private func preferredScreen() -> NSScreen? {
        if prefs.screenMode == .followMouse {
            let pt = NSEvent.mouseLocation
            if let hit = NSScreen.screens.first(where: { $0.frame.contains(pt) }) {
                return hit
            }
        }
        return NSScreen.screens.first(where: { $0.safeAreaInsets.top > 0 }) ?? NSScreen.main ?? NSScreen.screens.first
    }

    private func refreshGeometry() {
        guard let screen = preferredScreen() else { return }
        let next = HKNotchGeometry.detect(for: screen)
        if next != geometry {
            geometry = next
            positionPanel()
        }
    }

    private func positionPanel() {
        guard let panel else { return }
        let x = round(geometry.centerX - Self.canvasWidth / 2)
        let y = round(geometry.topY - Self.canvasHeight)
        panel.setFrame(NSRect(x: x, y: y, width: Self.canvasWidth, height: Self.canvasHeight), display: true)
    }

    private func setupPanel() {
        let rect = NSRect(
            x: round(geometry.centerX - Self.canvasWidth / 2),
            y: round(geometry.topY - Self.canvasHeight),
            width: Self.canvasWidth,
            height: Self.canvasHeight
        )
        let p = HKNotchPanel(
            contentRect: rect,
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        p.isFloatingPanel = true
        p.level = NSWindow.Level(rawValue: NSWindow.Level.statusBar.rawValue + 3)
        p.backgroundColor = .clear
        p.isOpaque = false
        p.hasShadow = false
        p.collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]
        p.hidesOnDeactivate = false
        // 默认完全穿透鼠标，绝不拦截屏幕上半部分的点击；仅当指针真正落在黑岛实体内时再临时接管
        p.ignoresMouseEvents = true
        p.onEscapeKey = { [weak self] in
            self?.collapse(force: true, restorePreviousApp: true)
        }

        let root = MainActor.assumeIsolated {
            HKNotchIslandRootView(
                island: self,
                prefs: prefs,
                curtain: NotchCurtainClient.shared,
                call: VoiceCallEngine.shared,
                music: MusicWidgetBridge.shared,
                metrics: HKSystemMetrics.shared,
                focus: ADHDNotchController.shared,
                shelf: HKNotchShelfStore.shared
            )
        }
        let host = NSHostingView(rootView: root)
        host.frame = NSRect(origin: .zero, size: rect.size)
        host.autoresizingMask = [.width, .height]
        p.contentView = host
        self.panel = p
        self.hostView = host
        updatePanelInteractivity()
    }

    /// 严格判断屏幕坐标下的鼠标是否真正落在可见黑岛实体区域内（绝不超出菜单栏/黑岛底边）
    private func isPointInActiveIsland(_ pt: NSPoint) -> Bool {
        let g = geometry
        let dx = abs(pt.x - g.centerX)
        let dyFromTop = g.topY - pt.y
        if isExpanded {
            let innerHalfW = max(expandedWidth / 2 - 12, 40)
            return dyFromTop >= -2 && dyFromTop <= expandedHeight && dx <= innerHalfW
        }
        if isDropTargeted {
            let w = max(currentCompactWidth, g.notchWidth)
            return dyFromTop >= -2 && dyFromTop <= g.notchHeight + 24 && dx <= w / 2 + 16
        }
        let activeW = hasLiveCompactActivity ? currentCompactWidth : g.notchWidth
        return dyFromTop >= -2 && dyFromTop <= g.notchHeight && dx <= activeW / 2 + 2
    }

    /// 系统级鼠标穿透切换：鼠标在黑岛实体外时 panel.ignoresMouseEvents = true，WindowServer 直接把点击交给下层 App
    private func updatePanelInteractivity(mouseLocation pt: NSPoint = NSEvent.mouseLocation) {
        guard let panel else { return }
        let visible = isRunning
            && !(appInNotchFullscreen && NSApp.isActive)
            && !(prefs.hideInFullscreenApps && otherAppFullscreen && !NSApp.isActive)
        let accept = visible && isPointInActiveIsland(pt)
        let shouldIgnore = !accept
        if panel.ignoresMouseEvents != shouldIgnore {
            panel.ignoresMouseEvents = shouldIgnore
        }
    }

    private func updateOtherAppFullscreenState() {
        guard prefs.hideInFullscreenApps, !NSApp.isActive,
              let front = NSWorkspace.shared.frontmostApplication,
              front.bundleIdentifier != Bundle.main.bundleIdentifier,
              let screen = preferredScreen() else {
            otherAppFullscreen = false
            return
        }
        let pid = front.processIdentifier
        let opts: CGWindowListOption = [.optionOnScreenOnly, .excludeDesktopElements]
        guard let list = CGWindowListCopyWindowInfo(opts, kCGNullWindowID) as? [[String: Any]] else {
            otherAppFullscreen = false
            return
        }
        let primaryHeight = NSScreen.screens.first?.frame.height ?? screen.frame.height
        // CGWindowBounds 采用主屏左上为原点的 Quartz 坐标系，需将目标 NSScreen.frame 转换后核对坐标归属，避免多屏误判
        let cgScreenRect = CGRect(
            x: screen.frame.origin.x,
            y: primaryHeight - screen.frame.maxY,
            width: screen.frame.width,
            height: screen.frame.height
        )
        let sw = cgScreenRect.width
        let sh = cgScreenRect.height
        let full = list.contains { info in
            guard let owner = info[kCGWindowOwnerPID as String] as? Int32, owner == pid,
                  let layer = info[kCGWindowLayer as String] as? Int, layer == 0,
                  let b = info[kCGWindowBounds as String] as? [String: Any],
                  let x = (b["X"] as? NSNumber)?.doubleValue,
                  let y = (b["Y"] as? NSNumber)?.doubleValue,
                  let w = (b["Width"] as? NSNumber)?.doubleValue,
                  let h = (b["Height"] as? NSNumber)?.doubleValue else { return false }
            guard w >= sw - 2 && h >= sh - 2 else { return false }
            let winRect = CGRect(x: x, y: y, width: w, height: h)
            let center = CGPoint(x: winRect.midX, y: winRect.midY)
            return cgScreenRect.insetBy(dx: -4, dy: -4).contains(center)
        }
        otherAppFullscreen = full
    }

    private func updatePanelVisibility() {
        guard let panel else { return }
        let hideForOwnFull = appInNotchFullscreen && NSApp.isActive
        let hideForOtherFull = prefs.hideInFullscreenApps && otherAppFullscreen && !NSApp.isActive
        if hideForOwnFull || hideForOtherFull {
            collapse(force: true)
            panel.ignoresMouseEvents = true
            panel.orderOut(nil)
        } else if isRunning {
            positionPanel()
            updatePanelInteractivity()
            panel.orderFrontRegardless()
        }
    }

    private func installObservers() {
        screenObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.didChangeScreenParametersNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            self?.refreshGeometry()
            self?.updateOtherAppFullscreenState()
            self?.updatePanelVisibility()
        }
        appActiveObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.didBecomeActiveNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            self?.otherAppFullscreen = false
            self?.updatePanelVisibility()
        }
        appResignObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.didResignActiveNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) {
                self?.updateOtherAppFullscreenState()
                self?.updatePanelVisibility()
            }
        }
        wsActivateObserver = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didActivateApplicationNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) {
                self?.updateOtherAppFullscreenState()
                self?.updatePanelVisibility()
            }
        }
        wsSpaceObserver = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.activeSpaceDidChangeNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) {
                self?.refreshGeometry()
                self?.updateOtherAppFullscreenState()
                self?.updatePanelVisibility()
            }
        }
    }

    private func installMonitors() {
        let mask: NSEvent.EventTypeMask = [.mouseMoved, .leftMouseDown, .leftMouseDragged, .leftMouseUp, .scrollWheel]
        globalMouseMonitor = NSEvent.addGlobalMonitorForEvents(matching: mask) { [weak self] ev in
            self?.handlePointerEvent(ev)
        }
        localMouseMonitor = NSEvent.addLocalMonitorForEvents(matching: mask) { [weak self] ev in
            self?.handlePointerEvent(ev)
            return ev
        }
    }

    private func cancelTimers() {
        openTimer?.cancel(); openTimer = nil
        closeTimer?.cancel(); closeTimer = nil
        contentRevealWork?.cancel(); contentRevealWork = nil
        shellCollapseWork?.cancel(); shellCollapseWork = nil
    }

    private func dragPasteboardHasFiles() -> Bool {
        let pb = NSPasteboard(name: .drag)
        guard let types = pb.types else { return false }
        return types.contains(.fileURL) || types.contains(.png) || types.contains(.tiff)
    }

    private func handlePointerEvent(_ event: NSEvent) {
        guard isRunning, !(appInNotchFullscreen && NSApp.isActive) else { return }
        if prefs.hideInFullscreenApps && otherAppFullscreen && !NSApp.isActive { return }
        if prefs.screenMode == .followMouse && !isExpanded {
            refreshGeometry()
        }
        let pt = NSEvent.mouseLocation
        updatePanelInteractivity(mouseLocation: pt)
        let g = geometry
        let dx = abs(pt.x - g.centerX)
        let dyFromTop = g.topY - pt.y

        // 点在展开态灵动岛外部时，点击已经穿透给目标窗口，顺手收起灵动岛
        if event.type == .leftMouseDown {
            if isExpanded && !isPointInActiveIsland(pt) {
                collapse(force: true)
            }
            return
        }

        // 触控板手势：在刘海区域双指下滑展开、上滑收起；音栖页左右轻扫切歌
        if event.type == .scrollWheel, prefs.gestureEnabled, event.hasPreciseScrollingDeltas {
            let insideZone = isExpanded
                ? (dyFromTop >= -4 && dyFromTop <= expandedHeight + 14 && dx <= expandedWidth / 2 + 14)
                : (dyFromTop >= -4 && dyFromTop <= g.notchHeight + 14 && dx <= max(currentCompactWidth, g.notchWidth) / 2 + 24)
            guard insideZone else { return }
            let now = ProcessInfo.processInfo.systemUptime
            let dy = event.isDirectionInvertedFromDevice ? event.scrollingDeltaY : -event.scrollingDeltaY
            let dxScroll = event.scrollingDeltaX
            if abs(dy) > abs(dxScroll) * 1.25 {
                if !isExpanded && dy > 16 && now - lastGestureToggleAt > 0.35 {
                    lastGestureToggleAt = now
                    openTab(preferredDefaultTab(), pinned: false)
                } else if isExpanded && !isEditingInput && dy < -16 && now - lastGestureToggleAt > 0.35 {
                    lastGestureToggleAt = now
                    prefs.performHaptic(.levelChange)
                    collapse(force: true)
                }
            } else if abs(dxScroll) > 20 && now - lastSwipeSkipAt > 0.48 {
                let onMusic = (isExpanded && activeTab == .music) || (!isExpanded && MusicWidgetBridge.shared.currentSnapshot.effectivePlaying)
                if onMusic && MusicWidgetBridge.shared.currentSnapshot.hasSong {
                    lastSwipeSkipAt = now
                    prefs.performHaptic(.alignment)
                    MusicWidgetBridge.shared.sendCommand(dxScroll < 0 ? .next : .previous)
                }
            }
            return
        }

        if event.type == .leftMouseDragged {
            if prefs.autoOpenShelfOnDrag,
               dyFromTop >= -4 && dyFromTop <= g.notchHeight + 36 && dx <= 165 && dragPasteboardHasFiles() {
                cancelTimers()
                if !isDropTargeted {
                    isDropTargeted = true
                    prefs.performHaptic(.alignment)
                }
                if !isExpanded || activeTab != .shelf {
                    openTab(.shelf, pinned: false)
                }
            }
            return
        }

        if event.type == .leftMouseUp && isDropTargeted {
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { [weak self] in
                self?.isDropTargeted = false
            }
            return
        }

        if isExpanded {
            let insideExpanded = dyFromTop >= -4 && dyFromTop <= expandedHeight + 14 && dx <= expandedWidth / 2 + 16
            if insideExpanded {
                closeTimer?.cancel(); closeTimer = nil
            } else if !pinnedOpen && !isEditingInput && !isDropTargeted {
                scheduleClose()
            }
        } else {
            let triggerHalfW = (hasLiveCompactActivity ? currentCompactWidth : g.notchWidth) / 2 + 4
            let insideNotch = dyFromTop >= -2 && dyFromTop <= g.notchHeight && dx <= triggerHalfW
            if insideNotch {
                if !hoverPeeking {
                    withAnimation(prefs.animStyle.earSpring) { hoverPeeking = true }
                }
                if prefs.triggerMode == .hover {
                    scheduleOpen()
                }
            } else {
                openTimer?.cancel(); openTimer = nil
                if hoverPeeking {
                    withAnimation(prefs.animStyle.earSpring) { hoverPeeking = false }
                }
            }
        }
    }

    private func scheduleOpen() {
        guard openTimer == nil, !isExpanded else { return }
        let work = DispatchWorkItem { [weak self] in
            guard let self else { return }
            self.openTimer = nil
            self.openTab(self.preferredDefaultTab(), pinned: false)
        }
        openTimer = work
        DispatchQueue.main.asyncAfter(deadline: .now() + prefs.hoverDelaySec, execute: work)
    }

    private func scheduleClose() {
        guard closeTimer == nil, isExpanded else { return }
        let work = DispatchWorkItem { [weak self] in
            guard let self else { return }
            self.closeTimer = nil
            self.collapse(force: false)
        }
        closeTimer = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.34, execute: work)
    }
}
