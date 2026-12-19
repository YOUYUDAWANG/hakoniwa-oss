import AppKit

@MainActor
final class GalleryAppDelegate: NSObject, NSApplicationDelegate, NSMenuItemValidation {
    private var mainWindowController: GalleryMainWindowController?
    private var pendingDeepLinks: [URL] = []

    func applicationDidFinishLaunching(_ notification: Notification) {
        let controller = GalleryMainWindowController()
        mainWindowController = controller
        NSApp.appearance = GalleryTheme.appearance
        NSApp.mainMenu = GalleryMainMenu.build(target: self)
        controller.showWindow(nil)
        controller.launchIfNeeded()
        NSApp.activate(ignoringOtherApps: true)

        if !pendingDeepLinks.isEmpty {
            let urls = pendingDeepLinks
            pendingDeepLinks.removeAll()
            let fileURLs = urls.filter(\.isFileURL)
        let deepLinks = urls.filter { !$0.isFileURL }
        if !fileURLs.isEmpty {
            controller.openLocalFiles(fileURLs)
        }
        deepLinks.forEach { controller.handleDeepLink($0) }
        }
    }

    func application(_ application: NSApplication, open urls: [URL]) {
        guard let controller = mainWindowController else {
            pendingDeepLinks.append(contentsOf: urls)
            return
        }
        NSApp.unhide(nil)
        controller.showWindow(nil)
        controller.window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        let fileURLs = urls.filter(\.isFileURL)
        let deepLinks = urls.filter { !$0.isFileURL }
        if !fileURLs.isEmpty {
            controller.openLocalFiles(fileURLs)
        }
        deepLinks.forEach { controller.handleDeepLink($0) }
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showMainWindow(nil)
        return true
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        false
    }

    func validateMenuItem(_ menuItem: NSMenuItem) -> Bool {
        mainWindowController != nil
    }

    // MARK: 菜单动作

    @objc func showMainWindow(_ sender: Any?) {
        NSApp.unhide(nil)
        mainWindowController?.showWindow(nil)
        mainWindowController?.window?.makeKeyAndOrderFront(nil)
        mainWindowController?.galleryView.takeFocus()
    }

    @objc func openLocalImages(_ sender: Any?) {
        showMainWindow(nil)
        let panel = NSOpenPanel()
        panel.title = "打开本机图片或文件夹"
        panel.allowsMultipleSelection = true
        panel.canChooseFiles = true
        panel.canChooseDirectories = true
        panel.allowedContentTypes = [.image, .folder]
        if panel.runModal() == .OK, !panel.urls.isEmpty {
            mainWindowController?.openLocalFiles(panel.urls)
        }
    }

    @objc func importLocalImages(_ sender: Any?) {
        showMainWindow(nil)
        mainWindowController?.galleryView.promptImportToAtelier()
    }

    @objc func openSettings(_ sender: Any?) {
        showMainWindow(nil)
        mainWindowController?.galleryView.openSettingsFromShortcut()
    }

    @objc func openAuth(_ sender: Any?) {
        showMainWindow(nil)
        mainWindowController?.openAuthPanel()
    }

    @objc func openSearch(_ sender: Any?) {
        if let manga = mainWindowController?.activeMangaWindow,
           NSApp.keyWindow === manga.window {
            manga.focusSearchFromMenu()
            return
        }
        showMainWindow(nil)
        mainWindowController?.galleryView.openSearchFromMenu()
    }

    @objc func reloadFeed(_ sender: Any?) {
        if let manga = mainWindowController?.activeMangaWindow,
           NSApp.keyWindow === manga.window {
            manga.refreshFromMenu()
            return
        }
        showMainWindow(nil)
        mainWindowController?.galleryView.reloadFeed()
    }

    @objc func toggleAppearance(_ sender: Any?) {
        mainWindowController?.toggleAppearance()
    }

    @objc func switchSourceMine(_ sender: Any?) {
        showMainWindow(nil)
        mainWindowController?.galleryView.switchSourceFromMenu("mine")
    }

    @objc func switchSourcePixiv(_ sender: Any?) {
        showMainWindow(nil)
        mainWindowController?.galleryView.switchSourceFromMenu("pixiv")
    }

    @objc func switchSourcePinterest(_ sender: Any?) {
        showMainWindow(nil)
        mainWindowController?.galleryView.switchSourceFromMenu("pinterest")
    }

    @objc func openMangaWindow(_ sender: Any?) {
        mainWindowController?.openMangaWindow()
    }
}

@MainActor
enum GalleryMainMenu {
    static func build(target: GalleryAppDelegate) -> NSMenu {
        let main = NSMenu()

        func item(_ title: String, _ action: Selector?, _ key: String, mods: NSEvent.ModifierFlags = [.command], target: AnyObject? = nil) -> NSMenuItem {
            let it = NSMenuItem(title: title, action: action, keyEquivalent: key)
            it.keyEquivalentModifierMask = key.isEmpty ? [] : mods
            it.target = target
            return it
        }

        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "关于看图", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(item("箱庭账号…", #selector(GalleryAppDelegate.openAuth(_:)), "", target: target))
        appMenu.addItem(item("显示设置…", #selector(GalleryAppDelegate.openSettings(_:)), ",", target: target))
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "隐藏看图", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        let hideOthers = NSMenuItem(title: "隐藏其他", action: #selector(NSApplication.hideOtherApplications(_:)), keyEquivalent: "h")
        hideOthers.keyEquivalentModifierMask = [.command, .option]
        appMenu.addItem(hideOthers)
        appMenu.addItem(withTitle: "全部显示", action: #selector(NSApplication.unhideAllApplications(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "退出看图", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        let appItem = NSMenuItem()
        appItem.submenu = appMenu
        main.addItem(appItem)

        let fileMenu = NSMenu(title: "文件")
        fileMenu.addItem(item("打开本机图片…", #selector(GalleryAppDelegate.openLocalImages(_:)), "o", target: target))
        fileMenu.addItem(item("导入图片到画作…", #selector(GalleryAppDelegate.importLocalImages(_:)), "i", mods: [.command, .shift], target: target))
        fileMenu.addItem(.separator())
        fileMenu.addItem(withTitle: "关闭窗口", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        let fileItem = NSMenuItem()
        fileItem.submenu = fileMenu
        main.addItem(fileItem)

        let editMenu = NSMenu(title: "编辑")
        editMenu.addItem(withTitle: "撤销", action: Selector(("undo:")), keyEquivalent: "z")
        editMenu.addItem(withTitle: "重做", action: Selector(("redo:")), keyEquivalent: "Z")
        editMenu.addItem(.separator())
        editMenu.addItem(withTitle: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "拷贝", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editMenu.addItem(.separator())
        editMenu.addItem(item("搜索图库…", #selector(GalleryAppDelegate.openSearch(_:)), "f", target: target))
        let editItem = NSMenuItem()
        editItem.submenu = editMenu
        main.addItem(editItem)

        let viewMenu = NSMenu(title: "显示")
        viewMenu.addItem(item("刷新当前列表", #selector(GalleryAppDelegate.reloadFeed(_:)), "r", target: target))
        viewMenu.addItem(item("切换深浅外观", #selector(GalleryAppDelegate.toggleAppearance(_:)), "l", mods: [.command, .shift], target: target))
        viewMenu.addItem(item("进入 / 退出全屏", #selector(NSWindow.toggleFullScreen(_:)), "f", mods: [.control, .command], target: nil))
        let viewItem = NSMenuItem()
        viewItem.submenu = viewMenu
        main.addItem(viewItem)

        let goMenu = NSMenu(title: "前往")
        goMenu.addItem(item("我的图", #selector(GalleryAppDelegate.switchSourceMine(_:)), "1", target: target))
        goMenu.addItem(item("pixiv", #selector(GalleryAppDelegate.switchSourcePixiv(_:)), "2", target: target))
        goMenu.addItem(item("拼趣", #selector(GalleryAppDelegate.switchSourcePinterest(_:)), "3", target: target))
        goMenu.addItem(.separator())
        goMenu.addItem(item("本机漫画", #selector(GalleryAppDelegate.openMangaWindow(_:)), "m", mods: [.command, .shift], target: target))
        let goItem = NSMenuItem()
        goItem.submenu = goMenu
        main.addItem(goItem)

        let windowMenu = NSMenu(title: "窗口")
        windowMenu.addItem(item("显示主窗口", #selector(GalleryAppDelegate.showMainWindow(_:)), "0", mods: [.command, .shift], target: target))
        windowMenu.addItem(.separator())
        windowMenu.addItem(withTitle: "关闭窗口", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        windowMenu.addItem(withTitle: "最小化", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        windowMenu.addItem(withTitle: "缩放", action: #selector(NSWindow.performZoom(_:)), keyEquivalent: "")
        let windowItem = NSMenuItem()
        windowItem.submenu = windowMenu
        main.addItem(windowItem)
        NSApp.windowsMenu = windowMenu

        return main
    }
}
