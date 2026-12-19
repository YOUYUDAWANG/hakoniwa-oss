import AppKit
import SwiftUI
import UserNotifications

@main
struct MailApp: App {
    @NSApplicationDelegateAdaptor(MailAppDelegate.self) private var appDelegate
    @State private var store = MailStore()

    init() {
        if UserDefaults.standard.object(forKey: "AppleLanguages") == nil {
            UserDefaults.standard.set(["zh-Hans", "ja", "en"], forKey: "AppleLanguages")
        }
    }

    private var canRunMainShortcut: Bool {
        store.isSignedIn && !MailFocusGuard.isAuxiliaryWindowKey && !store.hasActiveModalSheet
    }

    private var canRunThreadShortcut: Bool {
        canRunMainShortcut && !MailFocusGuard.isTypingInKeyWindow && store.canActOnSelectedThread
    }

    var body: some Scene {
        WindowGroup("信箱", id: "main") {
            RootView()
                .environment(store)
                .frame(minWidth: 980, minHeight: 640)
                .task {
                    appDelegate.bind(store: store)
                    store.auth.anchorProvider = { @MainActor in
                        NSApp.keyWindow ?? NSApp.mainWindow ?? NSApp.windows.first
                    }
                    await store.bootstrap()
                }
                .onOpenURL { url in
                    store.handleDeepLink(url)
                }
                .handlesExternalEvents(preferring: ["*"], allowing: ["*"])
        }
        .defaultSize(width: 1360, height: 860)
        .commands {
            // 静态菜单结构，对齐 Apple Mail (macOS 邮件) 官方快捷键，同时严格隔离写信窗与文本输入焦点
            CommandGroup(replacing: .newItem) {
                Button("新建邮件") {
                    guard store.isSignedIn else { return }
                    store.openNewCompose()
                }
                .keyboardShortcut("n", modifiers: .command)
            }

            CommandGroup(after: .pasteboard) {
                Divider()
                Button("全选当前邮件列表") {
                    guard canRunMainShortcut, !MailFocusGuard.isTypingInKeyWindow else { return }
                    store.selectAllThreads()
                }
                Button("取消全选") {
                    guard canRunMainShortcut, !MailFocusGuard.isTypingInKeyWindow else { return }
                    store.deselectAllThreads()
                }
                .keyboardShortcut("a", modifiers: [.command, .option])
            }

            CommandMenu("信箱") {
                Button("获取所有新邮件") {
                    guard canRunMainShortcut else { return }
                    Task { await store.refreshNow() }
                }
                .keyboardShortcut("n", modifiers: [.command, .shift])

                Button("搜索全部邮件") {
                    guard canRunMainShortcut else { return }
                    store.requestSearchFocusToken += 1
                }
                .keyboardShortcut("f", modifiers: [.command, .option])

                Button("在当前邮件内查找") {
                    if MailFocusGuard.isComposerWindowKey {
                        let item = NSMenuItem()
                        item.tag = Int(NSTextFinder.Action.showFindInterface.rawValue)
                        NSApp.sendAction(#selector(NSTextView.performFindPanelAction(_:)), to: nil, from: item)
                        return
                    }
                    guard canRunMainShortcut else { return }
                    store.requestInMessageFindToken += 1
                }
                .keyboardShortcut("f", modifiers: .command)

                Button("开启 / 关闭邮件过滤（仅未读）") {
                    guard canRunMainShortcut, !MailFocusGuard.isTypingInKeyWindow else { return }
                    store.toggleUnreadOnly()
                }
                .keyboardShortcut("l", modifiers: .command)

                Button("显示 / 隐藏边栏") {
                    guard canRunMainShortcut else { return }
                    store.requestToggleSidebarToken += 1
                }
                .keyboardShortcut("s", modifiers: [.command, .control])

                Button("命令面板") {
                    guard store.isSignedIn, !MailFocusGuard.isAuxiliaryWindowKey else { return }
                    store.showCommandPalette.toggle()
                }
                .keyboardShortcut("k", modifiers: .command)

                Divider()

                Button("值得看") {
                    guard canRunMainShortcut else { return }
                    store.selectTab(.todo)
                }
                .keyboardShortcut("1", modifiers: .command)

                Button("未读") {
                    guard canRunMainShortcut else { return }
                    store.selectTab(.unread)
                }
                .keyboardShortcut("2", modifiers: .command)

                Button("旗标") {
                    guard canRunMainShortcut else { return }
                    store.selectTab(.flagged)
                }
                .keyboardShortcut("3", modifiers: .command)

                Button("等回复") {
                    guard canRunMainShortcut else { return }
                    store.selectTab(.waiting)
                }
                .keyboardShortcut("4", modifiers: .command)

                Button("已延后") {
                    guard canRunMainShortcut else { return }
                    store.selectTab(.snoozed)
                }
                .keyboardShortcut("5", modifiers: .command)

                Button("自动聚合") {
                    guard canRunMainShortcut else { return }
                    store.selectTab(.bundle)
                }
                .keyboardShortcut("6", modifiers: .command)

                Button("账单物流") {
                    guard canRunMainShortcut else { return }
                    store.selectTab(.finance)
                }
                .keyboardShortcut("7", modifiers: .command)

                Button("全部收件") {
                    guard canRunMainShortcut else { return }
                    store.selectTab(.all)
                }
                .keyboardShortcut("8", modifiers: .command)

                Button("发件箱与草稿") {
                    guard canRunMainShortcut else { return }
                    store.selectTab(.outbox)
                }
                .keyboardShortcut("9", modifiers: .command)

                Button("废纸篓") {
                    guard canRunMainShortcut else { return }
                    store.selectTab(.trash)
                }

                Divider()

                Button("邮件护盾与智能分流…") {
                    guard store.isSignedIn, !MailFocusGuard.isAuxiliaryWindowKey else { return }
                    store.showShieldSheet = true
                }
                .keyboardShortcut("s", modifiers: [.command, .shift])

                Button("聚合邮箱账号管理…") {
                    guard store.isSignedIn else { return }
                    store.showAccountsSheet = true
                }

                Divider()

                Button("快捷键一览") {
                    store.showShortcutsSheet.toggle()
                }
                .keyboardShortcut("/", modifiers: [.command, .shift])
            }

            CommandMenu("邮件") {
                Button("回复") {
                    guard canRunThreadShortcut else { return }
                    store.openReply(all: false)
                }
                .keyboardShortcut("r", modifiers: .command)

                Button("全部回复") {
                    guard canRunThreadShortcut else { return }
                    store.openReply(all: true)
                }
                .keyboardShortcut("r", modifiers: [.command, .shift])

                Button("转发") {
                    guard canRunThreadShortcut else { return }
                    store.openForward()
                }
                .keyboardShortcut("f", modifiers: [.command, .shift])

                Divider()

                Button("归档") {
                    guard canRunThreadShortcut else { return }
                    Task { await store.archiveSelectedOrCurrent() }
                }
                .keyboardShortcut("a", modifiers: [.command, .control])

                // 故意不在此处绑定 ⌘⌫，确保搜索框/快回框/写信窗中 ⌘⌫ 原生执行「删至行首」；
                // 主窗非输入态下的 ⌫ / ⌘⌫ 由 RootView 按键监视器精准接管。
                Button("移入废纸篓") {
                    guard canRunThreadShortcut else { return }
                    Task { await store.trashSelectedOrCurrent() }
                }

                Button("添加 / 取消旗标") {
                    guard canRunThreadShortcut else { return }
                    store.toggleFlagSelectedOrCurrent()
                }
                .keyboardShortcut("l", modifiers: [.command, .shift])

                Button("标记为已读 / 未读") {
                    guard canRunThreadShortcut else { return }
                    Task { await store.toggleCurrentReadUnread() }
                }
                .keyboardShortcut("u", modifiers: [.command, .shift])

                Button("将当前栏全部标为已读") {
                    guard canRunMainShortcut, !MailFocusGuard.isTypingInKeyWindow else { return }
                    Task { await store.markAllRead() }
                }
                .keyboardShortcut("u", modifiers: [.command, .shift, .option])

                Button("将所有邮箱全部标为已读") {
                    guard canRunMainShortcut, !MailFocusGuard.isTypingInKeyWindow else { return }
                    Task { await store.markAllRead(allMailboxes: true) }
                }
                .keyboardShortcut("u", modifiers: [.command, .shift, .control])

                Button("静音发件人并归档同类") {
                    guard canRunThreadShortcut else { return }
                    Task { await store.muteCurrentSender() }
                }
                .keyboardShortcut("m", modifiers: [.command, .control])

                Divider()

                Button("显示 / 隐藏完整邮件头") {
                    guard canRunThreadShortcut else { return }
                    store.requestToggleHeadersToken += 1
                }
                .keyboardShortcut("h", modifiers: [.command, .shift])

                Button("AI 双语对照翻译") {
                    guard canRunThreadShortcut else { return }
                    Task { await store.translateCurrentMessage() }
                }
                .keyboardShortcut("t", modifiers: [.command, .shift])

                Button("在浏览器打开原信") {
                    guard canRunThreadShortcut else { return }
                    store.openCurrentInBrowser()
                }
                .keyboardShortcut("o", modifiers: .command)

                Divider()

                Button("下一组会话") {
                    guard canRunMainShortcut, !MailFocusGuard.isTypingInKeyWindow else { return }
                    store.selectAdjacentThread(delta: 1)
                }
                .keyboardShortcut("]", modifiers: .command)

                Button("上一组会话") {
                    guard canRunMainShortcut, !MailFocusGuard.isTypingInKeyWindow else { return }
                    store.selectAdjacentThread(delta: -1)
                }
                .keyboardShortcut("[", modifiers: .command)

                Divider()

                Button("放大正文字号") {
                    guard canRunMainShortcut else { return }
                    store.adjustFontScale(delta: 0.1)
                }
                .keyboardShortcut("=", modifiers: .command)

                Button("缩小正文字号") {
                    guard canRunMainShortcut else { return }
                    store.adjustFontScale(delta: -0.1)
                }
                .keyboardShortcut("-", modifiers: .command)

                Button("实际大小") {
                    guard canRunMainShortcut else { return }
                    store.resetFontScale()
                }
                .keyboardShortcut("0", modifiers: .command)
            }
        }

        // 独立多窗口写信器
        WindowGroup("写信", id: "composer", for: MailComposeDraftSeed.self) { $seed in
            ComposerWindowView(seed: seed ?? MailComposeDraftSeed(mode: "new", account: store.defaultSendAccount))
                .environment(store)
        }
        .defaultSize(width: 720, height: 600)

        // 原生非模态 macOS 设置窗口（⌘,）：调整外观、列表密度与签名时可实时对照主窗预览
        Settings {
            MailSettingsView()
                .environment(store)
        }
    }
}

final class MailAppDelegate: NSObject, NSApplicationDelegate, UNUserNotificationCenterDelegate {
    private weak var store: MailStore?
    private var pendingNotificationTarget: (account: String, threadKey: String)?

    func applicationDidFinishLaunching(_ notification: Notification) {
        if Bundle.main.bundleURL.pathExtension == "app" {
            UNUserNotificationCenter.current().delegate = self
        }
    }

    @MainActor
    func bind(store: MailStore) {
        self.store = store
        if let pending = pendingNotificationTarget {
            pendingNotificationTarget = nil
            Task { await store.openThreadFromNotification(account: pending.account, threadKey: pending.threadKey) }
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        MailPreviewFileManager.cleanupAll()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        false
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if !flag {
            let mainWin = NSApp.windows.first { $0.canBecomeMain && !MailFocusGuard.isAuxiliaryWindow($0) }
                ?? NSApp.windows.first
            mainWin?.makeKeyAndOrderFront(nil)
        }
        return true
    }

    // MARK: - UNUserNotificationCenterDelegate

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification,
        withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        let targetThreadID = notification.request.content.userInfo["thread_id"] as? String
        Task { @MainActor in
            let isViewingSame = NSApp.isActive && (self.store?.selectedThreadID == targetThreadID)
            if isViewingSame {
                completionHandler([.badge])
            } else {
                completionHandler([.banner, .sound, .badge])
            }
        }
    }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse,
        withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        let info = response.notification.request.content.userInfo
        let account = info["account"] as? String ?? ""
        let threadKey = info["thread_key"] as? String ?? ""
        Task { @MainActor in
            NSApp.activate(ignoringOtherApps: true)
            let mainWin = NSApp.windows.first { $0.canBecomeMain && !MailFocusGuard.isAuxiliaryWindow($0) }
                ?? NSApp.windows.first
            mainWin?.makeKeyAndOrderFront(nil)
            if !threadKey.isEmpty {
                if let store = self.store {
                    await store.openThreadFromNotification(account: account, threadKey: threadKey)
                } else {
                    self.pendingNotificationTarget = (account, threadKey)
                }
            }
            completionHandler()
        }
    }
}
