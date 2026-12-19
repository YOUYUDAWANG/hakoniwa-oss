import AppKit
import Foundation

/// 独立原生 macOS 播放窗口控制器（对齐 IINA 窗口/生命周期不变量 + 原版串行进度与恢复链路）：
/// - 铺满刘海全屏（切到其他 App 自动恢复菜单栏与 Dock，切回再隐藏）；
/// - 红黄绿交通灯随控制栏平滑淡隐/淡显（使用 alphaValue 而非 isHidden）；
/// - 串行播放进度队列（严格保序 + 失败弹出可点击重试 Toast + 对齐原版 0.92 完播阈值）；
/// - 并发拉取外挂字幕 + 请求序号防弹幕/搜字幕乱序 + 切集/切版本失败恢复闭环。
@MainActor
final class CinemaPlayerWindowController: NSObject, NSWindowDelegate {
    private unowned let store: CinemaStore
    private var window: CinemaPlaybackWindow?
    private var player: CinemaPlayerView?

    private var currentInfo: CinemaPlayInfo?
    private var sessionSeq = 0
    private var subSearchSeq = 0
    private var danmakuSeq = 0
    private var switchAttemptSeq = 0
    private var pendingSwitchRetry: (itemID: String, sourceID: String, startOverride: Double?)?

    private var watchID = ""
    private var watchedSeconds: Double = 0
    private var lastPos: Double = 0
    private var lastSavedPos: Double = 0
    private var isPaused = false
    private var currentDuration: Double = 0
    private var savedFinishedForWatch = ""
    private var isNotchFull = false
    private var windowedFrame: NSRect?
    private var isFloatOnTop = false
    private var wasFloatOnTopBeforeFullscreen = false
    private var isMiniMode = false
    private var preMiniFrame: NSRect?
    private var preMiniFloat = false
    private var currentVideoAspect: NSSize?
    private static let savedFrameKey = "cinema.player.windowFrame"
    /// 对照 tsukimi：按剧集记住用户手动选过的版本名，连播上/下一集时按词元相似度自动匹配同版本
    private var preferredVersionLabelBySeries: [String: String] = [:]

    // 串行进度写回队列（对齐原版 cinema-progress.js，带 epoch 隔离防退出后跨会话写入）
    private var offsetTail: Task<Void, Never>?
    private var progressTail: Task<Void, Never>?
    private var lastFailedProgress: (body: [String: Any], itemID: String, watchID: String, epoch: Int, seconds: Double, duration: Double, finished: Bool)?

    private static let saveInterval: Double = 15.0
    static let doneShareThreshold: Double = 0.92

    private var appResignObserver: NSObjectProtocol?
    private var appActiveObserver: NSObjectProtocol?

    init(store: CinemaStore) {
        self.store = store
        super.init()
        setupAppLifecycleObservers()
    }

    deinit {
        if let o = appResignObserver { NotificationCenter.default.removeObserver(o) }
        if let o = appActiveObserver { NotificationCenter.default.removeObserver(o) }
    }

    var isOpen: Bool { window != nil && player != nil }
    var hasPendingWorkOnTerminate: Bool { isOpen || progressTail != nil || offsetTail != nil }

    static func isCompleted(seconds: Double, duration: Double) -> Bool {
        CinemaPlaybackPolicy.isCompleted(seconds: seconds, duration: duration)
    }

    private func setupAppLifecycleObservers() {
        appResignObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.didResignActiveNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            Task { @MainActor [weak self] in
                guard let self else { return }
                // 对照 animeko：切出 App 时强制撤销长按加速，根治按住 → 切 ⌘Tab 卡死在 2.5×
                self.player?.cancelHoldSpeed()
                guard self.isNotchFull else { return }
                // IINA 经验：无边框全屏切换至其他 App 时主动归还菜单栏与 Dock，避免卡住桌面
                NSApp.presentationOptions = []
            }
        }
        appActiveObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.didBecomeActiveNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            Task { @MainActor [weak self] in
                guard let self, self.isNotchFull, self.window?.isVisible == true else { return }
                NSApp.presentationOptions = [.hideDock, .hideMenuBar]
            }
        }
    }

    // MARK: - 菜单栏命令桥接

    func togglePauseFromMenu() {
        player?.togglePause()
    }

    func stepEpisodeFromMenu(delta: Int) {
        player?.stepEpisodeFromMenu(delta: delta)
    }

    func toggleFullscreenFromMenu() {
        guard isOpen else { return }
        toggleNotchFullscreen()
    }

    func toggleFloatOnTopFromMenu() {
        guard isOpen else { return }
        setFloatOnTop(!isFloatOnTop)
    }

    func toggleMiniModeFromMenu() {
        guard isOpen else { return }
        toggleMiniMode()
    }

    func sendPlayerShortcutFromMenu(_ action: String) {
        guard isOpen else { return }
        player?.performMenuAction(action)
    }

    func bringToFront() {
        guard let win = window, isOpen else { return }
        if win.isMiniaturized { win.deminiaturize(nil) }
        win.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        player?.takeFocus()
    }

    // MARK: - 切集/切版本失败恢复提示

    func notifySwitchFailed(message: String, itemID: String, sourceID: String, startOverride: Double?) {
        guard let player, isOpen else {
            store.showToast(message, isError: true)
            return
        }
        switchAttemptSeq += 1
        pendingSwitchRetry = (itemID, sourceID, startOverride)
        let isVersionSwitch = !sourceID.isEmpty && currentInfo?.id == itemID
        player.switchFailed(session: sessionSeq, attempt: switchAttemptSeq, version: isVersionSwitch, detail: message)
    }

    /// 退出登录时立即取消在途进度任务与失败重试状态，防止旧账号进度串写到新登录会话。
    func cancelPendingProgressAndReset() {
        offsetTail?.cancel()
        offsetTail = nil
        progressTail?.cancel()
        progressTail = nil
        lastFailedProgress = nil
        savedFinishedForWatch = ""
        preferredVersionLabelBySeries = [:]
    }

    // MARK: - 起播

    func startPlayback(info: CinemaPlayInfo) {
        guard let url = info.external, !url.isEmpty else { return }
        sessionSeq += 1
        let sid = sessionSeq
        pendingSwitchRetry = nil
        currentInfo = info

        let startAt: Double
        if info.start > 0, let dur = info.duration, dur > 30, info.start >= dur - 30 {
            startAt = 0
        } else {
            startAt = max(0, info.start)
        }
        watchID = UUID().uuidString
        watchedSeconds = 0
        lastPos = startAt
        lastSavedPos = startAt
        currentDuration = info.duration ?? 0
        isPaused = false
        savedFinishedForWatch = ""

        CinemaWarmup.shared.startForeground(url, resume: startAt)
        let win = ensureWindow()
        let view = ensurePlayer(in: win)

        let epItems = info.episodes.map { ep in
            CinemaEpisodeItem(
                id: ep.id,
                season: ep.season,
                episode: ep.episode,
                name: ep.name,
                label: ep.label,
                still: ep.still ?? "",
                runtime: ep.runtime,
                percent: ep.progress.percent,
                played: ep.progress.played
            )
        }
        let chapters = info.chapters.map {
            CinemaChapterItem(name: $0.name, start: $0.start, marker: $0.marker ?? "")
        }
        let versions = info.versions.map {
            CinemaVersionItem(id: $0.id, label: $0.label, selected: $0.selected)
        }
        let intro: CinemaIntroRange? = info.intro.flatMap { i in
            guard let start = i.start else { return nil }
            return CinemaIntroRange(start: start, end: i.end, outro: i.outro, source: i.source ?? "")
        }
        var prefs = CinemaSeriesPrefs()
        if let sp = info.seriesPrefs {
            prefs.dmSource = sp.dmSource ?? ""
            prefs.dmOffset = sp.dmOffset ?? 0
            prefs.dmOn = sp.dmOn
            prefs.audioLang = sp.audioLang ?? ""
            prefs.subLang = sp.subLang ?? ""
            prefs.secSubLang = sp.secSubLang ?? ""
            prefs.anime4k = sp.anime4k ?? ""
            prefs.epSubOffsets = sp.epSubOffsets ?? [:]
        }

        let displayTitle: String = {
            if info.type == "Episode", !info.seriesName.isEmpty {
                var parts: [String] = []
                if let s = info.season, let e = info.episode {
                    parts.append(String(format: "S%02dE%02d", s, e))
                } else if let e = info.episode {
                    parts.append("第 \(e) 集")
                }
                if !info.name.isEmpty { parts.append(info.name) }
                return parts.isEmpty ? info.label : parts.joined(separator: " · ")
            }
            return info.label.isEmpty ? info.name : info.label
        }()

        let req = CinemaRequest(
            sessionId: sid,
            id: info.id,
            seriesId: info.seriesId,
            seriesName: info.seriesName,
            sourceId: info.source,
            url: url,
            backdrop: info.backdrop ?? "",
            title: displayTitle,
            start: startAt,
            hasPrev: info.prev != nil,
            hasNext: info.next != nil,
            nextLabel: info.next?.label ?? "",
            subtitles: [],
            episodes: epItems,
            chapters: chapters,
            versions: versions,
            intro: intro,
            seriesPrefs: prefs,
            videoCut: info.videoCut ?? "",
            videoCutLabel: info.videoCutLabel ?? "",
            originalLanguage: info.originalLanguage ?? "",
            httpHeaderFields: store.client?.mpvAuthHeaderFields(for: url)
        )

        let windowTitle = info.seriesName.isEmpty ? displayTitle : "\(info.seriesName) · \(displayTitle)"
        win.title = windowTitle
        if !isNotchFull {
            win.aspectRatio = .zero
        }
        store.nowPlayingTitle = windowTitle
        store.nowPlayingPaused = false
        win.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        setTrafficLightsVisible(player?.chromeVisible == true, animated: false)
        view.setFullscreenState(isNotchFull)
        view.setFloatOnTopState(isFloatOnTop)
        view.play(req)
        view.takeFocus()

        // 并发拉取外挂文字字幕并热挂载（替代串行循环，大幅缩短多语字幕起播延迟）
        let extSubs = info.subtitles.filter(\.external)
        if !extSubs.isEmpty {
            Task { [weak self] in
                await self?.loadExternalSubtitlesConcurrently(subs: extSubs, itemID: info.id, sourceID: info.source, sessionID: sid)
            }
        }
    }

    func closeIfOpen() {
        player?.preferences.flush()
        player?.close(immediate: true)
        exitNotchFullscreenIfNeeded()
        window?.close()
        window = nil
        player = nil
        currentVideoAspect = nil
        store.nowPlayingTitle = nil
        store.nowPlayingPaused = false
    }

    /// ⌘Q 退出应用前同步落盘字幕偏移与当前播放进度，并限时等待网络上报完成（超时自动留在本地待同步队列，绝不卡死退出）。
    func flushBeforeTerminate(timeoutSeconds: Double = 2.5) async {
        if let p = player {
            p.preferences.flush()
            lastPos = max(lastPos, p.pos)
            let isEnded = p.isClosing ? false : Self.isCompleted(seconds: lastPos, duration: currentDuration)
            enqueueSaveProgress(finished: isEnded, refreshStoreAfter: false, persistPendingImmediately: true)
            p.close(immediate: true)
            exitNotchFullscreenIfNeeded(animate: false)
            window?.orderOut(nil)
            player = nil
            currentVideoAspect = nil
            store.nowPlayingTitle = nil
            store.nowPlayingPaused = false
        }
        let pendingProgress = progressTail
        let pendingOffset = offsetTail
        guard pendingProgress != nil || pendingOffset != nil else { return }

        await withTaskGroup(of: Void.self) { group in
            group.addTask {
                await pendingOffset?.value
                await pendingProgress?.value
            }
            group.addTask {
                try? await Task.sleep(for: .milliseconds(Int(max(200, timeoutSeconds * 1000))))
            }
            _ = await group.next()
            group.cancelAll()
        }
    }

    private func savedOrDefaultWindowRect() -> NSRect {
        let screens = NSScreen.screens
        if let raw = UserDefaults.standard.string(forKey: Self.savedFrameKey) {
            let parsed = NSRectFromString(raw)
            if parsed.width >= 360, parsed.height >= 202 {
                if let hit = screens.first(where: { $0.visibleFrame.intersects(parsed) }) {
                    let vis = hit.visibleFrame
                    let w = min(parsed.width, vis.width)
                    let h = min(parsed.height, vis.height)
                    let x = max(vis.minX, min(vis.maxX - w, parsed.minX))
                    let y = max(vis.minY, min(vis.maxY - h, parsed.minY))
                    return NSRect(x: x, y: y, width: w, height: h)
                }
            }
        }
        let screenFrame = NSScreen.main?.visibleFrame ?? NSRect(x: 120, y: 120, width: 1280, height: 760)
        let w = min(1320, screenFrame.width * 0.86)
        let h = min(780, screenFrame.height * 0.84)
        return NSRect(
            x: screenFrame.midX - w / 2,
            y: screenFrame.midY - h / 2,
            width: w,
            height: h
        )
    }

    private func persistWindowFrameIfNeeded() {
        guard let win = window, !isNotchFull, !isMiniMode, win.frame.width >= 360, win.frame.height >= 202 else { return }
        UserDefaults.standard.set(NSStringFromRect(win.frame), forKey: Self.savedFrameKey)
    }

    func windowDidMove(_ notification: Notification) {
        persistWindowFrameIfNeeded()
    }

    func windowDidEndLiveResize(_ notification: Notification) {
        persistWindowFrameIfNeeded()
    }

    private func ensureWindow() -> CinemaPlaybackWindow {
        if let window {
            // 若期间拔掉外接屏导致缓存窗口越界，唤起前拉回活跃屏幕可视区
            if !NSScreen.screens.contains(where: { $0.visibleFrame.intersects(window.frame) }) {
                window.setFrame(savedOrDefaultWindowRect(), display: true)
            }
            return window
        }
        let rect = savedOrDefaultWindowRect()
        let win = CinemaPlaybackWindow(
            contentRect: rect,
            styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
            backing: .buffered,
            defer: false
        )
        win.titleVisibility = .hidden
        win.titlebarAppearsTransparent = true
        win.isMovableByWindowBackground = false
        win.backgroundColor = NSColor(srgbRed: 0.071, green: 0.067, blue: 0.063, alpha: 1)
        win.appearance = NSAppearance(named: .darkAqua)
        win.collectionBehavior = [.fullScreenNone]
        win.minSize = NSSize(width: 360, height: 202)
        win.delegate = self
        win.isReleasedWhenClosed = false
        window = win
        return win
    }

    private func ensurePlayer(in win: CinemaPlaybackWindow) -> CinemaPlayerView {
        if let player, !player.isClosing { return player }
        let p = CinemaPlayerView(topInset: 24)
        p.translatesAutoresizingMaskIntoConstraints = false
        // 切集时 sessionSeq 已递增，旧集的最后一次调整按原剧集独立提交。
        p.preferences.syncOffset = { [weak self] series, item, offset in
            guard let self, let client = self.store.client else { return }
            let previous = self.offsetTail
            self.offsetTail = Task { [weak self] in
                await previous?.value
                guard !Task.isCancelled, self?.store.client === client else { return }
                await self?.saveSeriesPrefs(seriesID: series, patch: [
                    "sub_offset_item": item, "sub_offset": offset
                ])
            }
        }
        p.onEvent = { [weak self] event in
            Task { @MainActor in
                self?.handlePlayerEvent(event)
            }
        }
        p.onClosed = { [weak self, weak p] in
            Task { @MainActor in
                guard let self, let p, self.player === p else { return }
                // 全屏关窗先 orderOut 隐藏，再无动画退出刘海全屏，消除黑窗缩回残影
                self.window?.orderOut(nil)
                self.exitNotchFullscreenIfNeeded(animate: false)
                self.setFloatOnTop(false)
                self.player?.removeFromSuperview()
                self.player = nil
                self.currentVideoAspect = nil
                self.store.nowPlayingTitle = nil
                self.store.nowPlayingPaused = false
                // 关掉播放窗后主动把键盘焦点还给主「影厅」窗口
                let mainWin = NSApp.windows.first { !($0 is CinemaPlaybackWindow) && $0.isVisible && $0.canBecomeMain }
                mainWin?.makeKeyAndOrderFront(nil)
            }
        }
        p.onToggleFullscreen = { [weak self] in
            self?.toggleNotchFullscreen()
        }
        p.onToggleFloatOnTop = { [weak self] in
            guard let self else { return }
            self.setFloatOnTop(!self.isFloatOnTop)
        }
        p.onToggleMiniMode = { [weak self] in
            self?.toggleMiniMode()
        }
        p.onChromeVisibilityChanged = { [weak self] visible in
            self?.setTrafficLightsVisible(visible, animated: true)
        }
        p.onVideoSizeChanged = { [weak self] size in
            guard let self else { return }
            self.currentVideoAspect = size
            if !self.isNotchFull {
                self.applyWindowAspectRatio(size)
            }
        }
        if let contentView = win.contentView {
            contentView.subviews.forEach { $0.removeFromSuperview() }
            contentView.addSubview(p)
            NSLayoutConstraint.activate([
                p.leadingAnchor.constraint(equalTo: contentView.leadingAnchor),
                p.trailingAnchor.constraint(equalTo: contentView.trailingAnchor),
                p.topAnchor.constraint(equalTo: contentView.topAnchor),
                p.bottomAnchor.constraint(equalTo: contentView.bottomAnchor),
            ])
        }
        player = p
        return p
    }

    /// 隐藏交通灯时同步设 isEnabled = false（防止隐形按钮在左上角误拦截点击），快捷键 ⌘W/⌘M 由播放器兜底。
    private func setTrafficLightsVisible(_ visible: Bool, animated: Bool) {
        guard let win = window, !isNotchFull else { return }
        let buttons: [NSButton] = [.closeButton, .miniaturizeButton, .zoomButton].compactMap { win.standardWindowButton($0) }
        guard !buttons.isEmpty else { return }
        buttons.forEach { $0.isEnabled = visible }
        let targetAlpha: CGFloat = visible ? 1.0 : 0.0
        let dur = (animated && !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion) ? (visible ? 0.14 : 0.18) : 0
        if dur == 0 {
            buttons.forEach { $0.alphaValue = visible ? 1.0 : 1e-100 }
        } else {
            NSAnimationContext.runAnimationGroup({ ctx in
                ctx.duration = dur
                buttons.forEach { $0.animator().alphaValue = targetAlpha }
            }, completionHandler: {
                if !visible {
                    Task { @MainActor in
                        buttons.forEach { if $0.alphaValue < 0.01 { $0.alphaValue = 1e-100 } }
                    }
                }
            })
        }
    }

    private func restoreTrafficLightsEnabled() {
        guard let win = window else { return }
        for type: NSWindow.ButtonType in [.closeButton, .miniaturizeButton, .zoomButton] {
            win.standardWindowButton(type)?.isEnabled = true
        }
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        if let player, !player.isClosing {
            player.close()
            return false
        }
        return true
    }

    // MARK: - 铺满刘海全屏 & 窗口置顶

    private func toggleNotchFullscreen() {
        isNotchFull ? exitNotchFullscreenIfNeeded() : enterNotchFullscreen()
    }

    private func enterNotchFullscreen() {
        guard let win = window, let screen = win.screen ?? NSScreen.main else { return }
        if isMiniMode {
            isMiniMode = false
            windowedFrame = preMiniFrame ?? win.frame
            preMiniFrame = nil
        } else {
            windowedFrame = win.frame
            persistWindowFrameIfNeeded()
        }
        wasFloatOnTopBeforeFullscreen = isFloatOnTop
        isNotchFull = true
        win.collectionBehavior = [.fullScreenNone]
        NSApp.presentationOptions = [.hideDock, .hideMenuBar]
        win.aspectRatio = .zero
        win.resizeIncrements = NSSize(width: 1, height: 1)
        win.styleMask = [.borderless]
        win.setFrame(screen.frame, display: true, animate: !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion)
        win.contentView?.layoutSubtreeIfNeeded()
        win.makeKeyAndOrderFront(nil)
        setFloatOnTop(false)
        player?.updateTopInset(screen.safeAreaInsets.top > 0 ? screen.safeAreaInsets.top : 12)
        player?.setFullscreenState(true)
        player?.setMiniModeState(false)
        player?.syncVideoSurface()
        DispatchQueue.main.async { [weak self] in self?.player?.syncVideoSurface() }
        player?.takeFocus()
    }

    private func exitNotchFullscreenIfNeeded(animate: Bool = true) {
        guard isNotchFull, let win = window else { return }
        isNotchFull = false
        NSApp.presentationOptions = []
        win.styleMask = [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView]
        win.titleVisibility = .hidden
        win.titlebarAppearsTransparent = true
        if let frame = windowedFrame {
            win.setFrame(frame, display: true, animate: animate && !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion)
        }
        if let aspect = currentVideoAspect {
            applyWindowAspectRatio(aspect)
        }
        win.contentView?.layoutSubtreeIfNeeded()
        if wasFloatOnTopBeforeFullscreen {
            wasFloatOnTopBeforeFullscreen = false
            setFloatOnTop(true)
        }
        restoreTrafficLightsEnabled()
        setTrafficLightsVisible(player?.chromeVisible == true, animated: false)
        player?.updateTopInset(24)
        player?.setFullscreenState(false)
        player?.syncVideoSurface()
        DispatchQueue.main.async { [weak self] in self?.player?.syncVideoSurface() }
        player?.takeFocus()
    }

    /// 一键迷你悬浮小窗（对标画中画摸鱼模式：右下角 440×248 置顶，再按一键弹回原窗口）。
    private func toggleMiniMode() {
        guard let win = window else { return }
        if isNotchFull {
            exitNotchFullscreenIfNeeded(animate: false)
        }
        let anim = !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        if isMiniMode {
            isMiniMode = false
            win.collectionBehavior = [.fullScreenNone]
            setFloatOnTop(preMiniFloat)
            if let restored = preMiniFrame {
                win.setFrame(restored, display: true, animate: anim)
            }
            preMiniFrame = nil
            player?.setMiniModeState(false)
        } else {
            preMiniFrame = win.frame
            preMiniFloat = isFloatOnTop
            persistWindowFrameIfNeeded()
            isMiniMode = true
            let vis = (win.screen ?? NSScreen.main)?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
            let ratio: CGFloat = {
                if let asp = currentVideoAspect, asp.height > 10 {
                    return max(1.2, min(2.4, asp.width / asp.height))
                }
                return 16.0 / 9.0
            }()
            let w: CGFloat = 440
            let h = round(w / ratio)
            let rect = NSRect(x: vis.maxX - w - 24, y: vis.minY + 24, width: w, height: h)
            win.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
            win.setFrame(rect, display: true, animate: anim)
            setFloatOnTop(true)
            player?.setMiniModeState(true)
        }
        player?.syncVideoSurface()
    }

    private func applyWindowAspectRatio(_ size: NSSize) {
        guard let win = window, !isNotchFull, size.width > 64, size.height > 64 else { return }
        win.aspectRatio = size
        // 首次适应窗口高度贴合视频比例（保持居中且不超过屏幕可视区）
        guard let screen = win.screen ?? NSScreen.main else { return }
        let ratio = size.width / size.height
        let vis = screen.visibleFrame
        var targetW = min(win.frame.width, vis.width * 0.9)
        var targetH = targetW / ratio
        if targetH > vis.height * 0.88 {
            targetH = vis.height * 0.88
            targetW = targetH * ratio
        }
        let targetRect = NSRect(
            x: max(vis.minX, min(vis.maxX - targetW, win.frame.midX - targetW / 2)),
            y: max(vis.minY, min(vis.maxY - targetH, win.frame.midY - targetH / 2)),
            width: round(targetW),
            height: round(targetH)
        )
        if abs(targetRect.height - win.frame.height) > 12 {
            win.setFrame(targetRect, display: true, animate: false)
        }
    }

    private func setFloatOnTop(_ on: Bool) {
        isFloatOnTop = on
        window?.level = on ? .floating : .normal
        if player?.chromeVisible == true {
            restoreTrafficLightsEnabled()
        }
        player?.setFloatOnTopState(on)
    }

    // MARK: - 播放器事件处理

    private func handlePlayerEvent(_ e: [String: Any]) {
        guard let info = currentInfo else { return }
        if let evSid = (e["sessionId"] as? NSNumber)?.intValue, evSid != sessionSeq { return }

        if let pos = (e["pos"] as? NSNumber)?.doubleValue {
            let dt = pos - lastPos
            lastPos = pos
            if !isPaused && dt > 0 && dt < 3 {
                watchedSeconds += dt
            }
        }
        if let dur = (e["dur"] as? NSNumber)?.doubleValue, dur > 0 {
            currentDuration = dur
        }

        let type = e["type"] as? String ?? ""
        switch type {
        case "time":
            let remaining = currentDuration - lastPos
            if !isPaused, remaining > 0, remaining <= 45, let next = info.next?.id, let client = store.client {
                CinemaWarmup.shared.prepare(next, client: client)
            }
            let wasPaused = isPaused
            isPaused = (e["paused"] as? Bool) ?? false
            if store.nowPlayingPaused != isPaused {
                store.nowPlayingPaused = isPaused
            }
            if (!isPaused && abs(lastPos - lastSavedPos) >= Self.saveInterval) || (isPaused && !wasPaused) {
                enqueueSaveProgress(finished: false)
            }

        case "ended":
            enqueueSaveProgress(finished: true)
            if info.next == nil {
                player?.close()
            }

        case "closed":
            CinemaWarmup.shared.cancel()
            let ended = (e["ended"] as? Bool) ?? false
            enqueueSaveProgress(finished: ended, refreshStoreAfter: true)

        case "next":
            if let nextID = info.next?.id {
                enqueueSaveProgress(finished: false)
                let prefLabel = info.seriesId.isEmpty ? nil : preferredVersionLabelBySeries[info.seriesId]
                Task { await store.playItem(id: nextID, preferredVersionLabel: prefLabel, fromPlayerSwitch: true) }
            }

        case "prev":
            if let prevID = info.prev?.id {
                enqueueSaveProgress(finished: false)
                let prefLabel = info.seriesId.isEmpty ? nil : preferredVersionLabelBySeries[info.seriesId]
                Task { await store.playItem(id: prevID, preferredVersionLabel: prefLabel, fromPlayerSwitch: true) }
            }

        case "play_episode":
            if let eid = e["id"] as? String, !eid.isEmpty {
                enqueueSaveProgress(finished: false)
                let prefLabel = info.seriesId.isEmpty ? nil : preferredVersionLabelBySeries[info.seriesId]
                Task { await store.playItem(id: eid, preferredVersionLabel: prefLabel, fromPlayerSwitch: true) }
            }

        case "switch_version":
            if let sourceID = e["source_id"] as? String, !sourceID.isEmpty {
                if !info.seriesId.isEmpty,
                   let matched = info.versions.first(where: { $0.id == sourceID }),
                   !matched.label.isEmpty {
                    preferredVersionLabelBySeries[info.seriesId] = matched.label
                }
                let pos = (e["pos"] as? NSNumber)?.doubleValue ?? lastPos
                Task { await store.playItem(id: info.id, sourceID: sourceID, startOverride: pos, fromPlayerSwitch: true) }
            }

        case "retry_switch":
            if let pending = pendingSwitchRetry {
                Task {
                    await store.playItem(
                        id: pending.itemID,
                        sourceID: pending.sourceID,
                        startOverride: pending.startOverride,
                        fromPlayerSwitch: true
                    )
                }
            }

        case "stay":
            pendingSwitchRetry = nil

        case "fresh_stream_retry":
            let resume = (e["pos"] as? NSNumber)?.doubleValue ?? lastPos
            let sid = info.source
            Task { await store.playItem(id: info.id, sourceID: sid, startOverride: resume, fromPlayerSwitch: true) }

        case "handoff":
            if let app = e["app"] as? String {
                store.handoffExternal(app: app, info: info)
            }

        case "search_subs":
            let targetID = (e["id"] as? String) ?? info.id
            let lang = (e["lang"] as? String) ?? "chi"
            subSearchSeq += 1
            let seq = subSearchSeq
            Task { await searchSubtitles(itemID: targetID, lang: lang, seq: seq) }

        case "download_sub":
            if let subID = e["subtitle_id"] as? String, !subID.isEmpty {
                let targetID = (e["id"] as? String) ?? info.id
                let lang = (e["lang"] as? String) ?? ""
                let secondary = (e["secondary"] as? Bool) ?? false
                let sid = sessionSeq
                Task { await downloadSubtitle(itemID: targetID, subtitleID: subID, lang: lang, secondary: secondary, sessionID: sid) }
            }

        case "load_danmaku":
            let targetID = (e["id"] as? String) ?? info.id
            let query = (e["query"] as? String) ?? ""
            let sourceKey = (e["source_key"] as? String) ?? ""
            danmakuSeq += 1
            let seq = danmakuSeq
            Task { await loadDanmaku(itemID: targetID, query: query, sourceKey: sourceKey, seq: seq) }

        case "save_intro":
            if let seriesID = e["series_id"] as? String, !seriesID.isEmpty {
                let start = (e["start"] as? NSNumber)?.doubleValue ?? 0
                let end = (e["end"] as? NSNumber)?.doubleValue ?? 0
                Task { await saveIntro(seriesID: seriesID, start: start, end: end) }
            }

        case "save_prefs":
            if let seriesID = e["series_id"] as? String, !seriesID.isEmpty {
                var patch = e
                patch.removeValue(forKey: "type")
                patch.removeValue(forKey: "series_id")
                patch.removeValue(forKey: "sessionId")
                Task { await saveSeriesPrefs(seriesID: seriesID, patch: patch) }
            }

        case "ask_nijika":
            let title = (e["title"] as? String) ?? info.label
            let pos = (e["pos"] as? NSNumber)?.doubleValue ?? lastPos
            let primary = (e["line"] as? String) ?? ""
            let secondary = (e["secondary"] as? String) ?? ""
            let ts = cinemaFmtTime(pos)
            let lineBlock = [primary, secondary].filter { !$0.isEmpty }.joined(separator: "\n")
            let prefill = lineBlock.isEmpty
                ? "我在看《\(title)》（\(ts)），想和你聊聊这一段："
                : "我在看《\(title)》（\(ts)），刚看到这句台词：\n「\(lineBlock)」\n"
            player?.setPaused(true)
            exitNotchFullscreenIfNeeded()
            store.openAskNijika(
                itemID: info.id,
                title: title,
                subtitle: "看到 \(ts)",
                summary: lineBlock,
                prefill: prefill
            )

        default:
            break
        }
    }

    // MARK: - 串行进度写回队列（严格保序 + 仅成功后才置完播去重 + 失败保乐观进度不回弹）

    private func enqueueSaveProgress(
        finished: Bool,
        refreshStoreAfter: Bool = false,
        persistPendingImmediately: Bool = false
    ) {
        guard let info = currentInfo else { return }
        let sec = max(0, lastPos)
        let dur = currentDuration
        let isDone = finished || Self.isCompleted(seconds: sec, duration: dur)
        let curWatch = watchID
        let epoch = store.authEpoch
        let itemID = info.id
        let server = store.serverURL

        // 若本场次完播已由服务端确认过，仅需挂在 progressTail 后执行刷新，绝不并行抢跑
        if isDone && savedFinishedForWatch == curWatch {
            if refreshStoreAfter {
                let prev = progressTail
                progressTail = Task { @MainActor [weak self] in
                    await prev?.value
                    guard let self, !Task.isCancelled, self.store.authEpoch == epoch else { return }
                    await self.store.refreshAfterPlayback(itemID: itemID)
                }
            }
            return
        }

        lastSavedPos = sec
        let entry = CinemaPendingProgressEntry(
            server: server,
            itemID: itemID,
            seconds: sec,
            watched: watchedSeconds,
            finished: isDone,
            watchID: (watchedSeconds >= 30 || isDone) ? curWatch : nil,
            updatedAt: Date()
        )
        let body = entry.requestBody()
        if persistPendingImmediately {
            CinemaPendingProgressStore.shared.enqueue(entry)
        }

        // 立刻乐观写入主界面的卡片与分集进度
        store.applyLocalProgress(itemID: itemID, seconds: sec, duration: dur, finished: isDone)

        let prev = progressTail
        progressTail = Task { @MainActor [weak self] in
            await prev?.value
            guard let self, !Task.isCancelled, self.store.authEpoch == epoch else { return }
            let ok = await self.sendProgress(
                body: body,
                entry: entry,
                itemID: itemID,
                watchID: curWatch,
                epoch: epoch,
                seconds: sec,
                duration: dur,
                finished: isDone
            )
            // 仅当服务端确认写入成功后才拉刷新，失败时保留本地乐观进度防旧快照回弹
            if ok && refreshStoreAfter && !Task.isCancelled && self.store.authEpoch == epoch {
                await self.store.refreshAfterPlayback(itemID: itemID)
            }
        }
    }

    @discardableResult
    private func sendProgress(
        body: [String: Any],
        entry: CinemaPendingProgressEntry,
        itemID: String,
        watchID: String,
        epoch: Int,
        seconds: Double,
        duration: Double,
        finished: Bool
    ) async -> Bool {
        guard store.authEpoch == epoch, let client = store.client else { return false }
        do {
            try await client.postVoid("api/cinema/progress", json: body)
            CinemaPendingProgressStore.shared.remove(server: entry.server, itemID: itemID)
            guard store.authEpoch == epoch else { return false }
            if finished {
                savedFinishedForWatch = watchID
            }
            if lastFailedProgress?.itemID == itemID {
                lastFailedProgress = nil
            }
            return true
        } catch {
            CinemaPendingProgressStore.shared.enqueue(entry)
            guard store.authEpoch == epoch else { return false }
            lastFailedProgress = (body, itemID, watchID, epoch, seconds, duration, finished)
            store.showToast("观看进度暂未保存成功", isError: true, actionLabel: "重试") { [weak self] in
                guard let self,
                      let failed = self.lastFailedProgress,
                      self.store.authEpoch == failed.epoch else { return }
                let prev = self.progressTail
                self.progressTail = Task { @MainActor [weak self] in
                    await prev?.value
                    guard let self, !Task.isCancelled, self.store.authEpoch == failed.epoch else { return }
                    let ok = await self.sendProgress(
                        body: failed.body,
                        entry: entry,
                        itemID: failed.itemID,
                        watchID: failed.watchID,
                        epoch: failed.epoch,
                        seconds: failed.seconds,
                        duration: failed.duration,
                        finished: failed.finished
                    )
                    if ok {
                        self.store.showToast("观看进度已补存")
                        await self.store.refreshAfterPlayback(itemID: failed.itemID)
                    }
                }
            }
            return false
        }
    }

    // MARK: - 并发外挂字幕 / 搜字幕 / 弹幕（全加序号防乱序）

    private func loadExternalSubtitlesConcurrently(subs: [CinemaSubtitleMeta], itemID: String, sourceID: String, sessionID: Int) async {
        guard let client = store.client else { return }
        let results: [(Int, CinemaSubtitlePayload)] = await withTaskGroup(of: (Int, CinemaSubtitlePayload)?.self) { group in
            for (idx, s) in subs.enumerated() {
                let ext = (s.codec == "ass" || s.codec == "ssa") ? "ass" : "srt"
                let path = "api/cinema/sub/\(esc(itemID))/\(esc(sourceID))/\(s.index).\(ext)"
                group.addTask {
                    guard let text = try? await client.getText(path), !text.isEmpty else { return nil }
                    return (idx, CinemaSubtitlePayload(label: s.label, lang: s.lang, ext: ext, text: text))
                }
            }
            var collected: [(Int, CinemaSubtitlePayload)] = []
            for await item in group {
                if let item { collected.append(item) }
            }
            return collected
        }
        let ordered = results.sorted { $0.0 < $1.0 }.map(\.1)
        if !ordered.isEmpty, sessionSeq == sessionID {
            player?.deliverInitialSubtitles(ordered, sessionId: sessionID, itemId: itemID)
        }
    }

    private func searchSubtitles(itemID: String, lang: String, seq: Int) async {
        guard let client = store.client else { return }
        do {
            let res = try await client.get("api/cinema/sub/search/\(esc(itemID))?lang=\(esc(lang))", as: CinemaSubSearchResponse.self, owner: true)
            guard subSearchSeq == seq else { return }
            let rows = res.items.map {
                CinemaRemoteSubItem(
                    id: $0.id,
                    name: $0.name,
                    provider: $0.provider,
                    format: $0.format,
                    lang: $0.lang.isEmpty ? lang : $0.lang,
                    matchNote: $0.matchNote ?? ""
                )
            }
            player?.deliverSubtitleSearch(itemId: itemID, lang: lang, items: rows, contextHint: res.contextHint, error: nil)
        } catch {
            guard subSearchSeq == seq else { return }
            player?.deliverSubtitleSearch(itemId: itemID, lang: lang, items: [], contextHint: nil, error: error.localizedDescription)
        }
    }

    private func downloadSubtitle(itemID: String, subtitleID: String, lang: String, secondary: Bool, sessionID: Int) async {
        guard let client = store.client else { return }
        let prevIndices = Set((currentInfo?.subtitles ?? []).map(\.index))
        do {
            let res = try await client.post(
                "api/cinema/sub/download/\(esc(itemID))",
                json: ["subtitle_id": subtitleID],
                as: CinemaSubDownloadResponse.self
            )
            guard sessionSeq == sessionID else { return }
            if currentInfo?.id == itemID {
                currentInfo?.subtitles = res.subtitles
            }
            let added = res.subtitles.first(where: { !prevIndices.contains($0.index) && $0.external })
                ?? res.subtitles.first(where: { !prevIndices.contains($0.index) })
                ?? res.subtitles.reversed().first(where: \.external)
            guard let added else {
                player?.deliverDownloadedSubtitle(nil, itemId: itemID, secondary: false, error: "字幕已加入片库，重开生效")
                return
            }
            let ext = (added.codec == "ass" || added.codec == "ssa") ? "ass" : "srt"
            let srcID = res.source ?? currentInfo?.source ?? ""
            let text = try await client.getText("api/cinema/sub/\(esc(itemID))/\(esc(srcID))/\(added.index).\(ext)")
            guard sessionSeq == sessionID else { return }
            let payload = CinemaSubtitlePayload(label: added.label, lang: added.lang.isEmpty ? lang : added.lang, ext: ext, text: text)
            player?.deliverDownloadedSubtitle(payload, itemId: itemID, secondary: secondary, error: nil)
        } catch {
            guard sessionSeq == sessionID else { return }
            player?.deliverDownloadedSubtitle(nil, itemId: itemID, secondary: false, error: error.localizedDescription)
        }
    }

    private func loadDanmaku(itemID: String, query: String, sourceKey: String, seq: Int) async {
        guard let client = store.client else { return }
        var comps = URLComponents()
        var items: [URLQueryItem] = []
        if !query.isEmpty { items.append(URLQueryItem(name: "q", value: query)) }
        if !sourceKey.isEmpty { items.append(URLQueryItem(name: "source_key", value: sourceKey)) }
        comps.queryItems = items.isEmpty ? nil : items
        let qs = comps.percentEncodedQuery.map { "?\($0)" } ?? ""
        do {
            let res = try await client.get("api/cinema/danmaku/\(esc(itemID))\(qs)", as: CinemaDanmakuResponse.self)
            guard danmakuSeq == seq else { return }
            let rows = res.items.map { CinemaDanmakuItem(t: $0.t, m: $0.m, c: $0.c, s: $0.s) }
            let cands = res.candidates.map {
                CinemaDanmakuCandidate(sourceKey: $0.sourceKey, sourceTag: $0.sourceTag, title: $0.title, danmakuCount: $0.danmakuCount, duration: $0.duration)
            }
            player?.deliverDanmaku(
                itemId: itemID,
                ok: res.ok,
                items: rows,
                totalCount: res.totalCount,
                matchedTitle: res.matchedTitle,
                episodeTitle: res.episodeTitle,
                sourceKey: res.sourceKey,
                candidates: cands,
                error: res.error
            )
        } catch {
            guard danmakuSeq == seq else { return }
            player?.deliverDanmaku(
                itemId: itemID, ok: false, items: [], totalCount: 0,
                matchedTitle: "", episodeTitle: "", sourceKey: "", candidates: [],
                error: error.localizedDescription
            )
        }
    }

    private func saveIntro(seriesID: String, start: Double, end: Double) async {
        do {
            try await store.client?.postVoid("api/cinema/intro/\(esc(seriesID))", json: ["start": start, "end": end])
        } catch {
            store.showToast("片头标记保存失败：\(error.localizedDescription)", isError: true)
        }
    }

    private func saveSeriesPrefs(seriesID: String, patch: [String: Any]) async {
        do {
            try await store.client?.postVoid("api/cinema/prefs/\(esc(seriesID))", json: patch)
        } catch {
            // 字幕/弹幕偏好同步失败仅轻提示，不打断观看
            store.showToast("本剧播放偏好同步失败", isError: true)
        }
    }

    func windowDidResize(_ notification: Notification) {
        player?.syncVideoSurface()
    }

    func windowDidChangeBackingProperties(_ notification: Notification) {
        player?.syncVideoSurface()
    }

    func windowDidResignKey(_ notification: Notification) {
        player?.cancelHoldSpeed()
    }

    private func esc(_ s: String) -> String {
        CinemaPlaybackPolicy.escapePathSegment(s)
    }
}

/// 允许无边框铺满刘海全屏时依然接收键盘输入（空格/方向键/F/Esc）。
final class CinemaPlaybackWindow: NSWindow {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { true }
}
