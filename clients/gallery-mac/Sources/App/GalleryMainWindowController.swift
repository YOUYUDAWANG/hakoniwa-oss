import AppKit

/// 透明标题栏顶部的 28pt 窗口拖拽条：保留双击缩放与拖动窗口，避免和下方瀑布流/顶栏按钮争抢鼠标。
final class GalleryDragStrip: NSView {
    override var mouseDownCanMoveWindow: Bool { true }
    override func mouseDown(with event: NSEvent) {
        if event.clickCount == 2 {
            window?.performZoom(nil)
        } else {
            window?.performDrag(with: event)
        }
    }
}

/// 独立「看图」主窗口控制器：
/// - 全幅内容视图 + 透明隐藏标题栏（保留原生左上角交通灯）
/// - 窗口模式保留顶部 28pt `GalleryDragStrip` 与 `topInset = 28`，确保顶栏、滚动后胶囊与全屏大图返回键均不撞交通灯
/// - 托管共享的 `GalleryView(chromeMode: .standalone)`，注入 Passkey/OIDC + Keychain 认证与 313 张 7 主题壁纸单一真源加载器
@MainActor
final class GalleryMainWindowController: NSWindowController, NSWindowDelegate {
    private static let lightAppearanceKey = "galleryStandaloneLightAppearance"
    private static let trafficLightsSafeInset: CGFloat = 76
    private static let topEdgeDragHeight: CGFloat = 10

    let authManager: GalleryAuthManager
    let wallCatalogLoader: GalleryWallCatalogLoader
    let galleryView: GalleryView
    private let dragStrip = GalleryDragStrip()
    private var authWindow: GalleryAuthWindowController?
    private var mangaWindow: MangaWindowController?
    private var started = false

    init(
        authManager: GalleryAuthManager? = nil,
        wallCatalogLoader: GalleryWallCatalogLoader = GalleryWallCatalogLoader()
    ) {
        let isLight = UserDefaults.standard.bool(forKey: Self.lightAppearanceKey)
        GalleryTheme.isLight = isLight

        let initialRect = NSRect(x: 0, y: 0, width: 1280, height: 840)
        let window = NSWindow(
            contentRect: initialRect,
            styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
            backing: .buffered,
            defer: false
        )
        window.title = "看图"
        window.titleVisibility = .hidden
        window.titlebarAppearsTransparent = true
        window.isMovableByWindowBackground = false
        window.isReleasedWhenClosed = false
        window.minSize = NSSize(width: 720, height: 520)
        window.collectionBehavior = [.fullScreenPrimary]
        window.backgroundColor = GalleryTheme.ink
        window.appearance = GalleryTheme.appearance
        window.center()
        window.setFrameAutosaveName("GalleryMainWindow")

        let resolvedAuth = authManager ?? GalleryAuthManager(anchorProvider: { [weak window] in window })
        self.authManager = resolvedAuth
        self.wallCatalogLoader = wallCatalogLoader
        GalleryAPI.shared.authProvider = resolvedAuth

        self.galleryView = GalleryView(topInset: 0, chromeMode: .standalone)
        self.galleryView.leadingSafeInset = Self.trafficLightsSafeInset
        super.init(window: window)
        window.delegate = self

        let container = NSView(frame: window.contentRect(forFrameRect: window.frame))
        container.autoresizingMask = [.width, .height]

        galleryView.frame = container.bounds
        galleryView.autoresizingMask = [.width, .height]
        container.addSubview(galleryView)

        dragStrip.frame = NSRect(
            x: 0,
            y: container.bounds.height - Self.topEdgeDragHeight,
            width: container.bounds.width,
            height: Self.topEdgeDragHeight
        )
        dragStrip.autoresizingMask = [.width, .minYMargin]
        container.addSubview(dragStrip)

        window.contentView = container
        bindCallbacks()
    }

    required init?(coder: NSCoder) { fatalError() }

    private func bindCallbacks() {
        galleryView.onToggleFullscreen = { [weak self] in
            self?.window?.toggleFullScreen(nil)
        }
        galleryView.onToggleAppearance = { [weak self] in
            self?.toggleAppearance()
        }
        galleryView.onOpenManga = { [weak self] in
            self?.openMangaWindow()
        }
        galleryView.onOpenAuth = { [weak self] in
            self?.openAuthPanel()
        }
        galleryView.onWallpaper = { [weak self] src in
            self?.setDesktopWallpaper(from: src, fallback: "", allScreens: false)
        }
        galleryView.onWallpaperAllScreens = { [weak self] src in
            self?.setDesktopWallpaper(from: src, fallback: "", allScreens: true)
        }
        galleryView.onWallpaperWithFallback = { [weak self] src, fallback in
            self?.setDesktopWallpaper(from: src, fallback: fallback, allScreens: false)
        }
        galleryView.onWallpaperAllScreensWithFallback = { [weak self] src, fallback in
            self?.setDesktopWallpaper(from: src, fallback: fallback, allScreens: true)
        }
        galleryView.onLoadWallCatalog = { [weak self] done in
            guard let loader = self?.wallCatalogLoader else {
                done([], [])
                return
            }
            Task {
                let result = await loader.load()
                await MainActor.run {
                    if let result {
                        done(result.themes, result.walls)
                    } else {
                        done([], [])
                    }
                }
            }
        }
    }

    func launchIfNeeded() {
        guard !started else { return }
        started = true
        galleryView.takeFocus()
        Task { @MainActor [weak self] in
            guard let self else { return }
            _ = await self.authManager.restoreSession()
            self.galleryView.refreshAuthBadge()
            self.galleryView.start()
        }
    }

    func toggleAppearance() {
        let nextLight = !GalleryTheme.isLight
        UserDefaults.standard.set(nextLight, forKey: Self.lightAppearanceKey)
        galleryView.setAppearance(light: nextLight)
        window?.appearance = GalleryTheme.appearance
        window?.backgroundColor = GalleryTheme.ink
        NSApp.appearance = GalleryTheme.appearance
        authWindow?.applyTheme()
        mangaWindow?.applyTheme()
    }

    func openAuthPanel() {
        if authWindow == nil {
            let panel = GalleryAuthWindowController(authManager: authManager)
            panel.onAuthChanged = { [weak self] _ in
                self?.galleryView.handleAuthStatusChanged()
                self?.mangaWindow?.handleAuthStatusChanged()
            }
            authWindow = panel
        }
        authWindow?.applyTheme()
        authWindow?.refresh()
        authWindow?.showWindow(nil)
        authWindow?.window?.makeKeyAndOrderFront(nil)
    }

    func openMangaWindow() {
        if mangaWindow == nil {
            let controller = MangaWindowController(authProvider: authManager)
            controller.onRequestAuth = { [weak self] in
                self?.openAuthPanel()
            }
            controller.onToggleAppearance = { [weak self] in
                self?.toggleAppearance()
            }
            mangaWindow = controller
        }
        mangaWindow?.applyTheme()
        mangaWindow?.showWindow(nil)
        mangaWindow?.window?.makeKeyAndOrderFront(nil)
        mangaWindow?.startIfNeeded()
    }

    var activeMangaWindow: MangaWindowController? { mangaWindow }

    func openLocalFiles(_ urls: [URL]) {
        galleryView.openLocalImageURLs(urls)
    }

    private func setDesktopWallpaper(from rawPath: String, fallback fallbackPath: String = "", allScreens: Bool) {
        let candidateStrings = GalleryImages.candidatePaths(primary: rawPath, fallback: fallbackPath)
        let candidateURLs = candidateStrings.compactMap { GalleryAPI.shared.url($0) }
        guard let firstURL = candidateURLs.first else {
            galleryView.toast("图片地址无效，无法设为桌面壁纸")
            return
        }
        let screens: [NSScreen]
        if allScreens {
            screens = NSScreen.screens
        } else if let current = window?.screen ?? NSScreen.main ?? NSScreen.screens.first {
            screens = [current]
        } else {
            screens = []
        }
        guard !screens.isEmpty else {
            galleryView.toast("未找到目标显示器")
            return
        }
        galleryView.toast(allScreens ? "正在设为所有显示器壁纸…" : "正在设为当前屏幕壁纸…")
        Task { @MainActor [weak self] in
            guard let self else { return }
            do {
                let appSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
                    ?? FileManager.default.temporaryDirectory
                let dir = appSupport.appendingPathComponent("GalleryMac/Wallpapers", isDirectory: true)
                let fileURL: URL

                if firstURL.isFileURL {
                    let localExt = firstURL.pathExtension.lowercased()
                    if localExt == "jpg" || localExt == "jpeg" || localExt == "png" {
                        fileURL = firstURL
                    } else {
                        let raw = try Data(contentsOf: firstURL)
                        let prepared = try GalleryWallpaperStorage.prepareWallpaperData(raw)
                        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
                        let stamp = Int(Date().timeIntervalSince1970 * 1000)
                        fileURL = dir.appendingPathComponent("wallpaper-\(stamp).\(prepared.ext)")
                        try prepared.data.write(to: fileURL, options: .atomic)
                    }
                } else {
                    var fetchedData: Data?
                    var lastCode = 0
                    for targetURL in candidateURLs {
                        var req = URLRequest(url: targetURL)
                        req.setValue("HakoniwaGalleryMac/1.0", forHTTPHeaderField: "User-Agent")
                        GalleryAPI.shared.authProvider?.decorateRequest(&req)
                        if let (data, resp) = try? await GalleryAPI.shared.session.data(for: req) {
                            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
                            lastCode = code
                            if (200..<400).contains(code), !data.isEmpty {
                                fetchedData = data
                                break
                            }
                        }
                    }
                    guard let rawData = fetchedData else {
                        self.galleryView.toast("壁纸原图拉取失败（\(lastCode)）")
                        return
                    }
                    let prepared = try GalleryWallpaperStorage.prepareWallpaperData(rawData)
                    try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
                    let stamp = Int(Date().timeIntervalSince1970 * 1000)
                    fileURL = dir.appendingPathComponent("wallpaper-\(stamp).\(prepared.ext)")
                    try prepared.data.write(to: fileURL, options: .atomic)
                }

                for screen in screens {
                    try NSWorkspace.shared.setDesktopImageURL(fileURL, for: screen, options: [:])
                }
                var protected: Set<URL> = [fileURL]
                for s in NSScreen.screens {
                    if let current = NSWorkspace.shared.desktopImageURL(for: s) {
                        protected.insert(current)
                    }
                }
                GalleryWallpaperStorage.pruneOldWallpapers(in: dir, keeping: 5, protectedURLs: protected)
                self.galleryView.toast(allScreens ? "已设为所有显示器壁纸" : "已设为当前桌面壁纸")
            } catch {
                self.galleryView.toast("设置桌面壁纸失败：\(error.localizedDescription)")
            }
        }
    }

    func handleDeepLink(_ url: URL) {
        guard url.scheme?.lowercased() == "hkgallery" else { return }
        let rawTarget = (url.host?.isEmpty == false ? url.host : nil) ?? url.path
        let target = rawTarget.trimmingCharacters(in: CharacterSet(charactersIn: "/")).lowercased()
        switch target {
        case "mine", "pixiv", "pinterest":
            galleryView.switchSourceFromMenu(target)
        case "manga":
            openMangaWindow()
        case "auth", "login":
            openAuthPanel()
        default:
            break
        }
    }

    // MARK: NSWindowDelegate

    func windowDidBecomeKey(_ notification: Notification) {
        galleryView.takeFocus()
    }

    func windowDidEnterFullScreen(_ notification: Notification) {
        dragStrip.isHidden = true
        galleryView.topInset = 0
        galleryView.leadingSafeInset = 0
    }

    func windowDidExitFullScreen(_ notification: Notification) {
        dragStrip.isHidden = false
        galleryView.topInset = 0
        galleryView.leadingSafeInset = Self.trafficLightsSafeInset
    }
}
