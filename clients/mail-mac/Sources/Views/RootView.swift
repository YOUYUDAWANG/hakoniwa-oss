import AppKit
import SwiftUI

struct RootView: View {
    @Environment(MailStore.self) private var store
    @Environment(\.openWindow) private var openWindow
    @Environment(\.openSettings) private var openSettings
    @State private var columnVisibility: NavigationSplitViewVisibility = .all
    @State private var isSearchPresented = false
    @State private var keyMonitor: Any?
    @State private var pendingGoPrefixAt: Date?

    var body: some View {
        @Bindable var store = store
        ZStack(alignment: .bottom) {
            Group {
                switch store.authStatus {
                case .checking:
                    ZStack {
                        MailTheme.canvas.ignoresSafeArea()
                        VStack(spacing: 12) {
                            ProgressView()
                                .controlSize(.small)
                            Text("正在恢复信箱会话…")
                                .font(.system(size: 13))
                                .foregroundStyle(MailTheme.inkSecondary)
                        }
                    }

                case .unauthenticated:
                    LoginView()

                case .authenticated:
                    nativeWorkspace
                }
            }

            // 独立观察浮层：隔绝倒计时对主三栏的重绘影响，同时避让列表底部批量操作胶囊
            MailOverlayHost(
                overlay: store.overlay,
                bottomLift: store.multiSelectedIDs.isEmpty ? 16 : 68
            ) { outboxID in
                Task { await store.undoQueuedSend(outboxID: outboxID) }
            } onFlushNow: { outboxID in
                Task { await store.flushQueuedSend(outboxID: outboxID) }
            }

            // 温润暖玻璃居中命令面板 (⌘K)
            if store.showCommandPalette {
                MailCommandPaletteView {
                    store.showCommandPalette = false
                }
                .transition(.opacity)
                .zIndex(50)
            }
        }
        .background(MailTheme.canvas)
        .tint(MailTheme.subtleAccent)
        .onAppear {
            store.openComposerWindowHandler = { seed in
                openWindow(id: "composer", value: seed)
            }
            store.flushPendingDeepLinkIfReady()
            installKeyboardMonitor()
        }
        .onDisappear {
            if let m = keyMonitor {
                NSEvent.removeMonitor(m)
                keyMonitor = nil
            }
        }
        .onChange(of: store.requestOpenSettingsToken) { _, _ in
            openSettings()
        }
        .sheet(isPresented: $store.showShieldSheet) {
            ShieldSheetView().environment(store)
        }
        .sheet(isPresented: $store.showAccountsSheet) {
            AccountsSheetView().environment(store)
        }
        .sheet(isPresented: $store.showShortcutsSheet) {
            ShortcutsSheetView()
        }
    }

    private var windowTitle: String {
        if store.isRemoteSearchMode { return "远端历史搜索" }
        if !store.activeBundleDisplayName.isEmpty { return store.activeBundleDisplayName }
        return store.selectedTab.label
    }

    private var windowSubtitle: String {
        if store.selectedTab == .outbox {
            let total = store.outbox.actionableCount + store.localDrafts.count
            return total > 0 ? "\(total) 封待处理" : "全部已发完"
        }
        let acctPrefix: String = {
            if store.selectedAccount == "all" { return "" }
            let short = store.accounts.first(where: { $0.email == store.selectedAccount })?.shortName ?? store.selectedAccount
            return "\(short) · "
        }()
        let unreadN = store.counts.unread
        let totalN = store.threads.count
        if unreadN > 0 {
            return "\(acctPrefix)\(totalN)\(store.hasMore ? "+" : "") 封 · \(unreadN) 封未读"
        }
        return "\(acctPrefix)\(totalN)\(store.hasMore ? "+" : "") 封邮件"
    }

    private var nativeWorkspace: some View {
        @Bindable var store = store
        return NavigationSplitView(columnVisibility: $columnVisibility) {
            SidebarView()
                .navigationSplitViewColumnWidth(min: 184, ideal: 212, max: 256)
        } content: {
            Group {
                if store.selectedTab == .outbox {
                    OutboxListView()
                } else {
                    ThreadListView()
                }
            }
            .navigationSplitViewColumnWidth(min: 286, ideal: 342, max: 440)
        } detail: {
            Group {
                if store.selectedTab == .outbox {
                    OutboxDetailView()
                } else {
                    ThreadReaderView()
                }
            }
            .frame(minWidth: 420, maxWidth: .infinity, maxHeight: .infinity)
        }
        .navigationSplitViewStyle(.balanced)
        .navigationTitle(windowTitle)
        .navigationSubtitle(windowSubtitle)
        .searchable(text: $store.searchQuery, isPresented: $isSearchPresented, placement: .toolbar, prompt: "搜索邮件")
        .onSubmit(of: .search) {
            store.submitSearch()
        }
        .onChange(of: store.searchQuery) { _, _ in
            store.scheduleDebouncedSearch()
        }
        .onChange(of: store.requestSearchFocusToken) { _, _ in
            focusToolbarSearchField()
        }
        .onChange(of: store.requestToggleSidebarToken) { _, _ in
            withAnimation(.easeOut(duration: 0.16)) {
                columnVisibility = (columnVisibility == .all) ? .doubleColumn : .all
            }
        }
        .toolbar {
            // 极简全局主顶栏：仅保留写信、刷新/同步状态、全局搜索（系统注入）、命令面板与更多菜单
            ToolbarItemGroup(placement: .navigation) {
                Button {
                    store.openNewCompose()
                } label: {
                    Label("写信", systemImage: "square.and.pencil")
                }
                .help("写新邮件 (⌘N)")

                Button {
                    Task { await store.refreshNow() }
                } label: {
                    if store.isRefreshingSync {
                        ProgressView()
                            .controlSize(.small)
                            .frame(width: 16, height: 16)
                    } else {
                        Label("刷新", systemImage: syncToolbarIcon)
                            .foregroundStyle(store.syncState.hasIssues || store.isOfflineFallback ? MailTheme.warning : MailTheme.inkPrimary)
                    }
                }
                .disabled(store.isRefreshingSync)
                .help(syncToolbarHelp)
            }

            ToolbarItemGroup(placement: .primaryAction) {
                Button {
                    store.showCommandPalette.toggle()
                } label: {
                    Label("命令面板", systemImage: "command")
                }
                .help("快速命令面板 (⌘K)")

                Menu {
                    Button("邮件护盾与智能分流…") { store.showShieldSheet = true }
                    Button("聚合邮箱账号管理…") { store.showAccountsSheet = true }
                    Button("设置…") { store.openSettingsWindow() }
                    Divider()
                    Menu("列表密度") {
                        ForEach(MailListDensity.allCases) { d in
                            Button {
                                store.listDensity = d
                            } label: {
                                Label(d.label, systemImage: store.listDensity == d ? "checkmark" : "")
                            }
                        }
                    }
                    Toggle("显示发件人头像", isOn: $store.showListAvatars)
                    if store.selectedTab == .bundle {
                        Toggle("按平台聚合", isOn: Binding(
                            get: { store.bundleGrouped },
                            set: { _ in store.toggleBundleGrouped() }
                        ))
                    }
                    Divider()
                    Button("快捷键一览") { store.showShortcutsSheet = true }
                } label: {
                    Label("更多", systemImage: "ellipsis.circle")
                }
                .help("护盾、账号与显示设置")
            }
        }
    }

    private var syncToolbarIcon: String {
        if store.isOfflineFallback { return "wifi.slash" }
        if store.syncState.hasIssues { return "exclamationmark.arrow.trianglehead.2.clockwise.rotate.90" }
        return "arrow.clockwise"
    }

    private var syncToolbarHelp: String {
        if store.isOfflineFallback { return "当前为离线缓存，点击重试同步 (⇧⌘N)" }
        if !store.syncState.needsReauth.isEmpty { return "\(store.syncState.needsReauth.count) 个邮箱需要重新授权" }
        if !store.syncState.errors.isEmpty { return "部分邮箱同步异常，点击重试 (⇧⌘N)" }
        if store.isLiveStreamConnected { return "实时收信已连接 · 点击立即获取新邮件 (⇧⌘N)" }
        return "获取所有新邮件 (⇧⌘N)"
    }

    private func focusToolbarSearchField() {
        isSearchPresented = true
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.04) {
            guard let win = NSApp.keyWindow ?? NSApp.mainWindow else { return }
            if let sf = findSearchField(in: win.toolbar) ?? findSearchField(in: win.contentView?.superview) {
                win.makeFirstResponder(sf)
            }
        }
    }

    private func findSearchField(in toolbar: NSToolbar?) -> NSSearchField? {
        guard let items = toolbar?.items else { return nil }
        for item in items {
            if let sItem = item as? NSSearchToolbarItem {
                return sItem.searchField
            }
            if let sf = item.view as? NSSearchField {
                return sf
            }
        }
        return nil
    }

    private func findSearchField(in view: NSView?) -> NSSearchField? {
        guard let view else { return nil }
        if let sf = view as? NSSearchField { return sf }
        for sub in view.subviews {
            if let found = findSearchField(in: sub) { return found }
        }
        return nil
    }

    private func installKeyboardMonitor() {
        guard keyMonitor == nil else { return }
        keyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { event in
            guard store.isSignedIn, !store.hasActiveModalSheet else {
                return event
            }
            guard let keyWin = NSApp.keyWindow,
                  keyWin.sheetParent == nil,
                  !MailFocusGuard.isAuxiliaryWindow(keyWin) else {
                return event
            }

            let typing = MailFocusGuard.isTypingResponder(keyWin.firstResponder)
            let mods = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
            let keyCode = event.keyCode
            let charsRaw = event.characters ?? ""
            let charsNoMod = (event.charactersIgnoringModifiers ?? "").lowercased()

            // Esc：在搜索框或主界面统一智能取消
            if keyCode == 53 && mods.isEmpty {
                if isSearchPresented || !store.searchQuery.isEmpty {
                    isSearchPresented = false
                    store.clearSearch()
                    keyWin.makeFirstResponder(nil)
                    return nil
                }
                if !typing {
                    if !store.multiSelectedIDs.isEmpty {
                        store.deselectAllThreads()
                    } else {
                        store.dismissQuickReplyToken += 1
                    }
                    return nil
                }
                return event
            }

            // 带修饰键的常用组合键（严格避让所有文本输入控件！）
            if mods == [.command, .option] && charsNoMod == "f" {
                focusToolbarSearchField()
                return nil
            }
            if mods == [.command, .shift] && charsNoMod == "=" && !typing { // ⌘+ 放大字号
                store.adjustFontScale(delta: 0.1)
                return nil
            }
            if mods == .command && (keyCode == 51 || keyCode == 117) { // ⌘⌫：输入时必须交还系统执行「删至行首」
                if typing { return event }
                if store.canActOnSelectedThread {
                    if store.selectedTab == .trash {
                        Task { await store.performThreadAction("untrash") }
                    } else {
                        Task { await store.trashSelectedOrCurrent() }
                    }
                    return nil
                }
                return event
            }
            if mods == .command && charsNoMod == "a" && !typing {
                let respName = keyWin.firstResponder.map { String(describing: type(of: $0)) } ?? ""
                let inWebView = respName.contains("WK") || respName.contains("Web")
                if !inWebView && store.selectedTab.isThreadTab && !store.isShowingBundleClusters {
                    store.selectAllThreads()
                    return nil
                }
                return event
            }
            if mods == .command && charsNoMod == "z" && !typing {
                Task { await store.undoLastAction() }
                return nil
            }

            // 输入文字时绝不抢占单键快捷键
            if typing { return event }
            if mods.contains(.command) || mods.contains(.control) || mods.contains(.option) {
                return event
            }

            // G + 字母双键跳转（Gmail / Superhuman 习惯，750ms 窗口）
            if let gAt = pendingGoPrefixAt, Date().timeIntervalSince(gAt) <= 0.75 {
                pendingGoPrefixAt = nil
                switch charsNoMod {
                case "i": store.selectTab(.todo); return nil
                case "u": store.selectTab(.unread); return nil
                case "l": store.selectTab(.flagged); return nil
                case "w": store.selectTab(.waiting); return nil
                case "s": store.selectTab(.snoozed); return nil
                case "b": store.selectTab(.bundle); return nil
                case "f": store.selectTab(.finance); return nil
                case "d": store.selectTab(.school); return nil
                case "t": store.selectTab(.trash); return nil
                case "a": store.selectTab(.all); return nil
                case "o": store.selectTab(.outbox); return nil
                default: break
                }
            } else {
                pendingGoPrefixAt = nil
            }

            // 特殊功能键（不依赖键盘布局或输入法；仅在有真实选中邮件会话时生效）
            if keyCode == 51 || keyCode == 117 {
                guard store.canActOnSelectedThread, store.selectedTab != .trash else { return event }
                Task { await store.trashSelectedOrCurrent() }
                return nil
            }
            if keyCode == 125 || keyCode == 126 {
                let inTable = (keyWin.firstResponder is NSTableView) || (keyWin.firstResponder is NSOutlineView)
                if !inTable && store.selectedTab.isThreadTab && !store.isShowingBundleClusters {
                    store.selectAdjacentThread(delta: keyCode == 125 ? 1 : -1)
                    return nil
                }
                return event
            }

            if charsRaw == "#" {
                guard store.canActOnSelectedThread, store.selectedTab != .trash else { return event }
                Task { await store.trashSelectedOrCurrent() }
                return nil
            }
            if charsRaw == "?" {
                store.showShortcutsSheet.toggle()
                return nil
            }
            if charsRaw == "/" {
                focusToolbarSearchField()
                return nil
            }

            switch charsNoMod {
            case "g":
                pendingGoPrefixAt = Date()
                return nil
            case "j":
                guard store.selectedTab.isThreadTab, !store.isShowingBundleClusters else { return event }
                store.selectAdjacentThread(delta: 1)
                return nil
            case "k":
                guard store.selectedTab.isThreadTab, !store.isShowingBundleClusters else { return event }
                store.selectAdjacentThread(delta: -1)
                return nil
            case "e":
                guard store.canActOnSelectedThread else { return event }
                Task { await store.archiveSelectedOrCurrent() }
                return nil
            case "h":
                guard store.canActOnSelectedThread else { return event }
                store.requestSnoozePopoverToken += 1
                return nil
            case "w":
                guard store.canActOnSelectedThread else { return event }
                store.requestWaitReplyPopoverToken += 1
                return nil
            case "u":
                guard store.canActOnSelectedThread else { return event }
                Task { await store.toggleCurrentReadUnread() }
                return nil
            case "r":
                guard store.canActOnSelectedThread else { return event }
                store.requestQuickReplyFocusToken += 1
                return nil
            case "a":
                guard store.canActOnSelectedThread else { return event }
                store.openReply(all: true)
                return nil
            case "f":
                guard store.canActOnSelectedThread else { return event }
                store.openForward()
                return nil
            case "c":
                store.openNewCompose()
                return nil
            case "t":
                guard store.canActOnSelectedThread else { return event }
                Task { await store.translateCurrentMessage() }
                return nil
            case "i":
                guard store.canActOnSelectedThread else { return event }
                Task { await store.loadImagesForCurrentMessage() }
                return nil
            case "z":
                Task { await store.undoLastAction() }
                return nil
            case "x":
                guard store.canActOnSelectedThread, let id = store.selectedThreadID else { return event }
                store.toggleMultiSelect(id)
                return nil
            default:
                return event
            }
        }
    }
}

private struct MailOverlayHost: View {
    let overlay: MailOverlayState
    let bottomLift: CGFloat
    let onUndo: (Int) -> Void
    let onFlushNow: (Int) -> Void

    var body: some View {
        VStack(spacing: 8) {
            ForEach(overlay.undoSends) { entry in
                HStack(spacing: 12) {
                    Circle()
                        .fill(MailTheme.subtleAccent)
                        .frame(width: 7, height: 7)

                    VStack(alignment: .leading, spacing: 1) {
                        Text("发送给 \(entry.recipients) · \(entry.remainingSeconds)s 可撤回")
                            .font(.system(size: 12, weight: .semibold).monospacedDigit())
                            .foregroundStyle(MailTheme.inkPrimary)
                            .lineLimit(1)
                        Text(entry.subject)
                            .font(.system(size: 11))
                            .foregroundStyle(MailTheme.inkSecondary)
                            .lineLimit(1)
                    }

                    Button("撤回") { onUndo(entry.id) }
                        .buttonStyle(MailPrimaryButtonStyle(size: .compact))

                    Button("立即发") { onFlushNow(entry.id) }
                        .buttonStyle(MailGhostButtonStyle(compact: true))
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 8)
                .background(.ultraThinMaterial, in: Capsule(style: .continuous))
                .background(MailTheme.floatingGlass, in: Capsule(style: .continuous))
                .overlay(
                    Capsule(style: .continuous)
                        .strokeBorder(MailTheme.hairline, lineWidth: 0.5)
                )
                .shadow(color: .black.opacity(0.14), radius: 14, y: 5)
                .transition(.move(edge: .bottom).combined(with: .opacity))
            }

            if let toast = overlay.toast {
                HStack(spacing: 7) {
                    Image(systemName: toast.isError ? "exclamationmark.circle.fill" : "checkmark")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(toast.isError ? MailTheme.danger : MailTheme.inkSecondary)
                    Text(toast.text)
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(MailTheme.inkPrimary)
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 8)
                .background(.ultraThinMaterial, in: Capsule(style: .continuous))
                .background(MailTheme.floatingGlass, in: Capsule(style: .continuous))
                .overlay(
                    Capsule(style: .continuous)
                        .strokeBorder(toast.isError ? MailTheme.danger.opacity(0.32) : MailTheme.hairline, lineWidth: 0.5)
                )
                .shadow(color: .black.opacity(0.12), radius: 12, y: 4)
                .transition(.move(edge: .bottom).combined(with: .opacity))
            }
        }
        .padding(.bottom, bottomLift)
        .animation(.easeOut(duration: 0.16), value: overlay.undoSends)
        .animation(.easeOut(duration: 0.16), value: overlay.toast)
        .animation(.easeOut(duration: 0.16), value: bottomLift)
        .allowsHitTesting(!overlay.undoSends.isEmpty)
    }
}
