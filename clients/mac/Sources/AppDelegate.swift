import AppKit
import Carbon.HIToolbox
import UserNotifications

final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuItemValidation, UNUserNotificationCenterDelegate {
    private var controller: ShellWindowController!
    private var hotKeyRefs: [EventHotKeyRef] = []
    private var hotKeyHandlerRef: EventHandlerRef?
    private var pendingOpenURLs: [URL] = []

    func application(_ application: NSApplication, open urls: [URL]) {
        if controller == nil {
            pendingOpenURLs.append(contentsOf: urls)
            return
        }
        for url in urls {
            handleIncomingURL(url)
        }
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        controller = ShellWindowController()
        UNUserNotificationCenter.current().delegate = self
        buildMenu()
        registerGlobalHotKeys()

        // 模块化原生功能：电脑监控、菜单栏收纳、硬件刘海幕布 2.0、实时语音通话
        HKModuleManager.shared.onSystemInfoSnapshot = { [weak self] payload in
            self?.controller.pushSystemInfoToPage(payload)
        }
        HKModuleManager.shared.onOpenMainWindow = { [weak self] in
            NSApp.unhide(nil)
            self?.controller.showWindow(nil)
            self?.controller.window?.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
        }
        NotchIslandModule.shared.onOpenSettings = { [weak self] in
            self?.controller.openWebSettings()
        }
        NotchIslandModule.shared.onOpenPosture = { [weak self] id in
            self?.controller.openPosture(id)
        }
        NotchIslandModule.shared.onOpenTaskThread = { [weak self] threadID in
            self?.openTaskThread(threadID)
        }
        NotchIslandModule.shared.onOpenDecide = { [weak self] in
            self?.controller.openDecide()
        }
        NotchIslandModule.shared.onPrefsChanged = { [weak self] payload in
            self?.controller.pushNotchPrefsToPage(payload)
        }
        BottomIslandModule.shared.onOpenPosture = { [weak self] id in
            NSApp.unhide(nil)
            self?.controller.showWindow(nil)
            self?.controller.window?.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
            self?.controller.openPosture(id)
        }
        BottomIslandModule.shared.onOpenTaskThread = { [weak self] threadID in
            self?.openTaskThread(threadID)
        }
        BottomIslandModule.shared.onOpenMainWindow = { [weak self] in
            NSApp.unhide(nil)
            self?.controller.showWindow(nil)
            self?.controller.window?.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
        }
        HKModuleManager.shared.register(SystemMonitorModule.shared)
        HKModuleManager.shared.register(MenuBarVaultModule.shared)
        HKModuleManager.shared.register(NotchIslandModule.shared)
        HKModuleManager.shared.register(BottomIslandModule.shared)

        ADHDNotchController.shared.attachWebView(controller.webView)
        ADHDNotchController.shared.start()

        MusicWidgetBridge.shared.onCommand = { action in
            // 转发桌面小组件播控到独立 Tone (音栖) App
            let verb: String
            switch action {
            case .toggle: verb = "toggle"
            case .play: verb = "play"
            case .pause: verb = "pause"
            case .next: verb = "next"
            case .previous: verb = "previous"
            }
            if let url = URL(string: "yinqi://control/\(verb)"),
               NSWorkspace.shared.urlForApplication(toOpen: url) != nil {
                NSWorkspace.shared.open(url)
            }
        }
        MusicWidgetBridge.shared.start()

        // 若冷启动仅带有可静默转发到 5 款独立 App 的深链，先直接转发，不抢前台闪烁主窗
        var handledOnlyStandaloneForward = false
        if !pendingOpenURLs.isEmpty {
            let urls = pendingOpenURLs
            pendingOpenURLs.removeAll()
            let allForwarded = urls.allSatisfy { controller.tryForwardStandaloneDeepLink($0) }
            if allForwarded {
                handledOnlyStandaloneForward = true
            } else {
                controller.showWindow(nil)
                NSApp.activate(ignoringOtherApps: true)
                for url in urls {
                    controller.handleDeepLink(url)
                }
                return
            }
        }

        if !handledOnlyStandaloneForward {
            controller.showWindow(nil)
            NSApp.activate(ignoringOtherApps: true)
        }
    }

    private func openTaskThread(_ threadID: Int) {
        NSApp.unhide(nil)
        controller.openTalk(threadID: threadID)
    }

    // MARK: - UNUserNotificationCenterDelegate（点击任务通知直达任务次对话）

    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification,
        withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        completionHandler([.banner, .list])
    }

    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse,
        withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        let info = response.notification.request.content.userInfo
        if let tid = (info["task_thread_id"] as? NSNumber)?.intValue, tid > 0 {
            DispatchQueue.main.async { [weak self] in
                self?.openTaskThread(tid)
            }
        }
        completionHandler()
    }

    private func handleIncomingURL(_ url: URL) {
        if controller.tryForwardStandaloneDeepLink(url) {
            return
        }
        NSApp.unhide(nil)
        controller.showWindow(nil)
        controller.window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        controller.handleDeepLink(url)
    }

    func applicationDidBecomeActive(_ notification: Notification) {
        controller?.syncSharedSSOIfNeeded()
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if !flag {
            controller.showWindow(nil)
        }
        controller.window?.makeKeyAndOrderFront(nil)
        return true
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    func applicationWillTerminate(_ notification: Notification) {
        unregisterGlobalHotKeys()
        VoiceCallEngine.shared.endCall()
        HKModuleManager.shared.stopAll()
        ADHDNotchController.shared.stop()
        MusicWidgetBridge.shared.stop()
        controller.prepareForQuit()
    }

    // MARK: - 全局热键（ID 1: ⌃⌥Space 唤起刘海幕布小夏；ID 2: ⌃⌥C 实时电话）

    private func registerGlobalHotKeys() {
        var eventSpec = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
        let selfPtr = Unmanaged.passUnretained(self).toOpaque()
        InstallEventHandler(
            GetApplicationEventTarget(),
            { _, event, userData -> OSStatus in
                guard let event, let userData else { return noErr }
                var hotKeyID = EventHotKeyID()
                let status = GetEventParameter(
                    event,
                    EventParamName(kEventParamDirectObject),
                    EventParamType(typeEventHotKeyID),
                    nil,
                    MemoryLayout<EventHotKeyID>.size,
                    nil,
                    &hotKeyID
                )
                guard status == noErr else { return noErr }
                let delegate = Unmanaged<AppDelegate>.fromOpaque(userData).takeUnretainedValue()
                DispatchQueue.main.async {
                    delegate.handleGlobalHotKey(id: hotKeyID.id)
                }
                return noErr
            },
            1,
            &eventSpec,
            selfPtr,
            &hotKeyHandlerRef
        )

        let sig = OSType(0x484B4E57) // 'HKNW'
        let modifiers = UInt32(controlKey | optionKey)

        var ref1: EventHotKeyRef?
        let id1 = EventHotKeyID(signature: sig, id: 1)
        if RegisterEventHotKey(UInt32(kVK_Space), modifiers, id1, GetApplicationEventTarget(), 0, &ref1) == noErr, let ref1 {
            hotKeyRefs.append(ref1)
        }

        var ref2: EventHotKeyRef?
        let id2 = EventHotKeyID(signature: sig, id: 2)
        if RegisterEventHotKey(UInt32(kVK_ANSI_C), modifiers, id2, GetApplicationEventTarget(), 0, &ref2) == noErr, let ref2 {
            hotKeyRefs.append(ref2)
        }
    }

    private func unregisterGlobalHotKeys() {
        for ref in hotKeyRefs {
            UnregisterEventHotKey(ref)
        }
        hotKeyRefs.removeAll()
        if let h = hotKeyHandlerRef {
            RemoveEventHandler(h)
            hotKeyHandlerRef = nil
        }
    }

    private func handleGlobalHotKey(id: UInt32) {
        switch id {
        case 1:
            BottomIslandModule.shared.toggleCommandIsland()
        case 2:
            NotchIslandModule.shared.toggleVoiceCallCurtain()
        default:
            break
        }
    }

    // MARK: - 菜单与统一快捷键（无冲突：⌘1-⌘6 / ⌥⌘N / ⌃⌥Space / ⌃⌥C）

    @objc private func navTalk() { controller.openPosture("talk") }
    @objc private func navDesk() { controller.openPosture("desk") }
    @objc private func navReview() { controller.openPosture("review") }
    @objc private func navCalendar() { controller.openPosture("calendar") }
    @objc private func navEconomy() { controller.openPosture("economy") }
    @objc private func navProjects() { controller.openPosture("projects") }
    @objc private func navFleet() { controller.openPosture("fleet") }
    @objc private func toggleNotchCurtainAction() { NotchIslandModule.shared.toggleXiaoxiaCurtainFromHotKey() }
    @objc private func toggleVoiceCallAction() { NotchIslandModule.shared.toggleVoiceCallCurtain() }
    @objc private func endVoiceCallAction() {
        MainActor.assumeIsolated {
            VoiceCallEngine.shared.endCall()
        }
        NotchIslandModule.shared.showCallView = false
    }
    @objc private func openSettingsAction() { controller.openWebSettings() }
    @objc private func reloadPage() { controller.webView.reload() }
    @objc private func toggleFull() { controller.toggleNotchFullscreen() }

    @objc private func toggleModule(_ sender: NSMenuItem) {
        guard let id = sender.representedObject as? String else { return }
        let cur = HKModuleManager.shared.isEnabled(id)
        HKModuleManager.shared.setEnabled(id, !cur)
        SystemMonitorModule.shared.requestSystemInfoForWeb()
    }

    func validateMenuItem(_ item: NSMenuItem) -> Bool {
        if item.action == #selector(toggleModule(_:)), let id = item.representedObject as? String {
            item.state = HKModuleManager.shared.isEnabled(id) ? .on : .off
        }
        if item.action == #selector(endVoiceCallAction) {
            return MainActor.assumeIsolated { VoiceCallEngine.shared.phase.isActive }
        }
        return true
    }

    private func buildMenu() {
        let bar = NSMenu()
        NSApp.mainMenu = bar

        // 1. 箱庭应用菜单
        let appItem = NSMenuItem()
        bar.addItem(appItem)
        let appMenu = NSMenu()
        appItem.submenu = appMenu
        appMenu.addItem(NSMenuItem(title: "关于箱庭 2.0", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: ""))
        appMenu.addItem(.separator())
        appMenu.addItem(NSMenuItem(title: "箱庭设置…", action: #selector(openSettingsAction), keyEquivalent: ","))
        appMenu.addItem(.separator())
        appMenu.addItem(NSMenuItem(title: "隐藏箱庭", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h"))
        appMenu.addItem(NSMenuItem(title: "退出箱庭", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q"))

        // 2. 导航与窗口菜单
        let navItem = NSMenuItem()
        bar.addItem(navItem)
        let navMenu = NSMenu(title: "空间")
        navItem.submenu = navMenu

        navMenu.addItem(NSMenuItem(title: "小夏对话", action: #selector(navTalk), keyEquivalent: "1"))
        navMenu.addItem(NSMenuItem(title: "今日台面", action: #selector(navDesk), keyEquivalent: "2"))
        navMenu.addItem(NSMenuItem(title: "复盘", action: #selector(navReview), keyEquivalent: "3"))
        navMenu.addItem(NSMenuItem(title: "日历", action: #selector(navCalendar), keyEquivalent: "4"))
        navMenu.addItem(NSMenuItem(title: "经济", action: #selector(navEconomy), keyEquivalent: "5"))
        navMenu.addItem(NSMenuItem(title: "项目", action: #selector(navProjects), keyEquivalent: "6"))
        navMenu.addItem(NSMenuItem(title: "算力与舰队", action: #selector(navFleet), keyEquivalent: ""))
        navMenu.addItem(.separator())

        let notchItem = NSMenuItem(title: "展开 / 收起刘海幕布", action: #selector(toggleNotchCurtainAction), keyEquivalent: "n")
        notchItem.keyEquivalentModifierMask = [.command, .option]
        navMenu.addItem(notchItem)

        let callItem = NSMenuItem(title: "语音通话（小夏）", action: #selector(toggleVoiceCallAction), keyEquivalent: "c")
        callItem.keyEquivalentModifierMask = [.control, .option]
        navMenu.addItem(callItem)
        navMenu.addItem(NSMenuItem(title: "挂断当前通话", action: #selector(endVoiceCallAction), keyEquivalent: ""))

        navMenu.addItem(.separator())
        navMenu.addItem(NSMenuItem(title: "刷新页面", action: #selector(reloadPage), keyEquivalent: "r"))
        let fullItem = NSMenuItem(title: "切换全屏", action: #selector(toggleFull), keyEquivalent: "f")
        fullItem.keyEquivalentModifierMask = [.command, .control]
        navMenu.addItem(fullItem)

        // 3. 原生外设模块菜单
        let modItem = NSMenuItem()
        bar.addItem(modItem)
        let modMenu = NSMenu(title: "外设模块")
        modItem.submenu = modMenu
        for (id, title) in [
            ("notch_island", "硬件刘海幕布"),
            ("system_monitor", "状态栏电脑监控"),
            ("menubar_vault", "状态栏图标收纳"),
        ] {
            let mi = NSMenuItem(title: title, action: #selector(toggleModule(_:)), keyEquivalent: "")
            mi.representedObject = id
            modMenu.addItem(mi)
        }

        // 4. 编辑菜单（保证输入框复制粘贴与撤销正常）
        let editItem = NSMenuItem()
        bar.addItem(editItem)
        let editMenu = NSMenu(title: "编辑")
        editItem.submenu = editMenu
        editMenu.addItem(NSMenuItem(title: "撤销", action: Selector(("undo:")), keyEquivalent: "z"))
        editMenu.addItem(NSMenuItem(title: "重做", action: Selector(("redo:")), keyEquivalent: "Z"))
        editMenu.addItem(.separator())
        editMenu.addItem(NSMenuItem(title: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x"))
        editMenu.addItem(NSMenuItem(title: "拷贝", action: #selector(NSText.copy(_:)), keyEquivalent: "c"))
        editMenu.addItem(NSMenuItem(title: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v"))
        editMenu.addItem(NSMenuItem(title: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a"))

        // 5. 窗口菜单
        let winItem = NSMenuItem()
        bar.addItem(winItem)
        let winMenu = NSMenu(title: "窗口")
        winItem.submenu = winMenu
        winMenu.addItem(NSMenuItem(title: "最小化", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m"))
        winMenu.addItem(NSMenuItem(title: "关闭窗口", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w"))
        NSApp.windowsMenu = winMenu
    }
}
