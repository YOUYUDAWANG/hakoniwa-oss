import AppKit
import SwiftUI

@MainActor
@Observable
final class MacDesktopController {
    static let sidebarSelectionKey = "yinqi.mac.sidebarSelection.v1"
    static let desktopLyricsVisibleKey = "yinqi.desktopLyrics.visible.v1"

    @ObservationIgnored private let defaults: UserDefaults
    @ObservationIgnored private var didRestoreDesktopLyrics = false
    @ObservationIgnored private var didBindAudioOutput = false

    var sidebarSelection: MacSidebarItem {
        didSet {
            defaults.set(sidebarSelection.storageKey, forKey: Self.sidebarSelectionKey)
        }
    }

    var showsStage = false {
        didSet {
            if oldValue != showsStage {
                volumeOpen = false
                optionsOpen = false
                lyricOptionsOpen = false
            }
        }
    }
    var showsCommandPalette = false
    var showsShortcutsSheet = false
    var settingsTab: MacSettingsTab = .general
    var showsDesktopLyrics: Bool {
        didSet {
            defaults.set(showsDesktopLyrics, forKey: Self.desktopLyricsVisibleKey)
        }
    }
    let shortcuts: MacShortcutStore
    let desktopLyrics: MacDesktopLyricsController
    let audioOutput: MacAudioOutputManager
    var volumeOpen = false
    var optionsOpen = false
    var lyricOptionsOpen = false
    /// "" | "歌词" | "队列" — 原版音栖 Mac 浏览态右侧 301pt 窄栏
    var browsePanel: String = ""
    /// "曲绘" | "歌词" | "队列" — 展开播放页右侧/全屏内容（默认直接进入箱庭式画室舞台）
    var stagePanel: String = "曲绘"
    var showStagePanel: Bool = true
    var artStep = 0
    var artOnly = false
    var artControlsHidden = false
    var hasActiveArtOverlay = false
    var isArtQuickLookOpen = false
    var isArtModalBlockingShortcuts = false
    var isArtQueueDrawerOpen = false
    var dismissArtOverlayToken = 0
    var artStageShortcutCommand: MacArtStageShortcutCommand? = nil
    var artStageShortcutToken = 0
    var quickLookShortcutCommand: MacArtQuickLookShortcutCommand? = nil
    var quickLookShortcutToken = 0
    var pendingOpenArtDrawer: MacArtDrawerMode? = nil
    var pendingOpenArtDrawerToken = 0
    var pendingArtImageID: Int? = nil
    var pendingArtImageToken = 0
    var searchFocusToken = 0

    func dispatchArtStageShortcut(_ command: MacArtStageShortcutCommand) {
        artStageShortcutCommand = command
        artStageShortcutToken &+= 1
    }

    func dispatchQuickLookShortcut(_ command: MacArtQuickLookShortcutCommand) {
        quickLookShortcutCommand = command
        quickLookShortcutToken &+= 1
    }

    func openArtStage(
        store: YinqiStore,
        drawer: MacArtDrawerMode? = nil,
        initialImageID: Int? = nil
    ) {
        stagePanel = "曲绘"
        showStagePanel = true
        if let drawer {
            pendingOpenArtDrawer = drawer
            pendingOpenArtDrawerToken &+= 1
        }
        if let initialImageID {
            pendingArtImageID = initialImageID
            pendingArtImageToken &+= 1
        }
        if let song = store.player.current {
            store.ensureSongArtLoaded(for: song)
            store.ensureLyricsLoaded(for: song)
        }
        withAnimation(.easeInOut(duration: 0.22)) {
            showsStage = true
        }
    }

    func consumePendingOpenArtDrawer() -> MacArtDrawerMode? {
        let mode = pendingOpenArtDrawer
        pendingOpenArtDrawer = nil
        return mode
    }

    func consumePendingArtImageID() -> Int? {
        let id = pendingArtImageID
        pendingArtImageID = nil
        return id
    }

    init(defaults: UserDefaults = .standard, autoStartAudioOutput: Bool = true) {
        self.defaults = defaults
        self.shortcuts = MacShortcutStore(defaults: defaults)
        self.desktopLyrics = MacDesktopLyricsController(defaults: defaults)
        self.audioOutput = MacAudioOutputManager(autoStart: autoStartAudioOutput)
        if let savedRaw = defaults.string(forKey: Self.sidebarSelectionKey),
           let restored = MacSidebarItem(storageKey: savedRaw) {
            self.sidebarSelection = restored
        } else {
            self.sidebarSelection = .listen
        }
        self.showsDesktopLyrics = defaults.bool(forKey: Self.desktopLyricsVisibleKey)
    }

    func bindAudioOutputAutoPause(to store: YinqiStore) {
        guard !didBindAudioOutput else { return }
        didBindAudioOutput = true
        audioOutput.onSelectAppOutputDeviceUID = { [weak store] uid in
            store?.player.setAudioOutputDeviceUID(uid)
        }
        audioOutput.onShouldAutoPause = { [weak store] in
            guard let store, store.player.wantsPlayback else { return }
            store.player.pause()
            store.showToast("音频输出设备已断开，已暂停播放")
        }
        store.player.setAudioOutputDeviceUID(audioOutput.selectedDeviceUID)
    }

    func restorePersistedDesktopLyricsIfNeeded(store: YinqiStore) {
        guard !didRestoreDesktopLyrics else { return }
        didRestoreDesktopLyrics = true
        if showsDesktopLyrics {
            setDesktopLyrics(true, store: store)
        }
    }

    func goBack(detailStack: inout [MacDetailRoute]) -> Bool {
        if showsShortcutsSheet {
            showsShortcutsSheet = false
        } else if showsCommandPalette {
            showsCommandPalette = false
        } else if lyricOptionsOpen {
            lyricOptionsOpen = false
        } else if optionsOpen {
            optionsOpen = false
        } else if volumeOpen {
            volumeOpen = false
        } else if showsStage && stagePanel == "曲绘" && hasActiveArtOverlay {
            dismissArtOverlayToken &+= 1
        } else if showsStage && stagePanel == "曲绘" && artOnly {
            artOnly = false
        } else if showsStage {
            showsStage = false
        } else if !browsePanel.isEmpty {
            browsePanel = ""
        } else if !detailStack.isEmpty {
            detailStack.removeLast()
        } else {
            return false
        }
        return true
    }

    func setDesktopLyrics(_ visible: Bool, store: YinqiStore) {
        showsDesktopLyrics = visible
        if visible {
            if let song = store.player.current {
                store.ensureLyricsLoaded(for: song)
            }
            desktopLyrics.show(store: store) { [weak self] in
                self?.showsDesktopLyrics = false
                self?.desktopLyrics.hide()
            }
        } else {
            desktopLyrics.hide()
        }
    }

    func toggleDesktopLyrics(store: YinqiStore) {
        setDesktopLyrics(!showsDesktopLyrics, store: store)
    }

    func toggleStage(store: YinqiStore) {
        guard let song = store.player.current else { return }
        if !showsStage {
            store.ensureLyricsLoaded(for: song)
            if stagePanel == "曲绘" {
                store.ensureSongArtLoaded(for: song)
            }
        }
        withAnimation(.easeInOut(duration: 0.20)) {
            showsStage.toggle()
        }
    }

    func toggleBrowsePanel(_ name: String) {
        withAnimation(.easeInOut(duration: 0.18)) {
            browsePanel = (browsePanel == name) ? "" : name
        }
    }
}

@main
struct YinqiMacApp: App {
    private let store: YinqiStore
    @State private var desktop = MacDesktopController()
    @Environment(\.scenePhase) private var scenePhase

    init() {
        self.store = YinqiStore.liveShared
        #if DEBUG
        if ProcessInfo.processInfo.arguments.contains("-stage") {
            let ctrl = MacDesktopController()
            ctrl.showsStage = true
            ctrl.stagePanel = "歌词"
            ctrl.showStagePanel = true
            self._desktop = State(initialValue: ctrl)
        }
        #endif
    }

    var body: some Scene {
        Window("Tone", id: "main") {
            Group {
                if store.canEnterApp {
                    MacRootView(store: store, desktop: desktop)
                } else {
                    MacSignInView(library: store.library)
                }
            }
            .frame(minWidth: 860, minHeight: 620)
            .preferredColorScheme(desktop.showsStage ? .dark : store.appearance.preferredColorScheme)
            .tint(Color.primary.opacity(0.82))
            .onAppear {
                desktop.bindAudioOutputAutoPause(to: store)
                if store.canEnterApp {
                    desktop.restorePersistedDesktopLyricsIfNeeded(store: store)
                }
            }
            .onChange(of: store.canEnterApp) { _, canEnter in
                if canEnter {
                    desktop.restorePersistedDesktopLyricsIfNeeded(store: store)
                }
            }
            .task(id: store.library.signedIn) {
                await store.launchSession()
            }
            .onOpenURL { url in
                guard url.scheme?.lowercased() == "yinqi" else { return }
                NSApp.activate(ignoringOtherApps: true)
                let target = (url.host ?? "").lowercased()
                if target == "nowplaying", store.player.current != nil {
                    desktop.showsStage = true
                }
            }
            .onChange(of: store.player.current?.id) { _, newID in
                if newID == nil && desktop.showsStage {
                    desktop.showsStage = false
                }
            }
            .onChange(of: scenePhase) { _, phase in
                store.setAppSceneActive(phase == .active)
                if phase == .active {
                    store.handleAppBecameActive()
                    store.refreshSongArtStoriesOnForeground()
                    store.refreshSongArtPreferencesOnForeground()
                }
            }
            .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
                store.setAppSceneActive(true)
                store.handleAppBecameActive()
                store.refreshSongArtStoriesOnForeground()
                store.refreshSongArtPreferencesOnForeground()
            }
            .onReceive(NSWorkspace.shared.notificationCenter.publisher(for: NSWorkspace.didWakeNotification)) { _ in
                store.handleAppBecameActive()
                store.refreshSongArtStoriesOnForeground()
                store.refreshSongArtPreferencesOnForeground()
            }
            .onReceive(NotificationCenter.default.publisher(for: .NSCalendarDayChanged)) { _ in
                store.handleAppBecameActive()
            }
        }
        .windowStyle(.hiddenTitleBar)
        .defaultSize(width: 1180, height: 780)
        .commands {
            CommandGroup(after: .newItem) {
                Button("快搜与指令面板") {
                    withAnimation(.easeOut(duration: 0.14)) {
                        desktop.showsCommandPalette.toggle()
                    }
                }
                .keyboardShortcut("k", modifiers: .command)

                Button("搜索") {
                    desktop.showsCommandPalette = false
                    desktop.searchFocusToken += 1
                }
                .keyboardShortcut("f", modifiers: .command)
            }

            CommandMenu("播放") {
                Button(store.player.wantsPlayback ? "暂停" : "播放") {
                    store.player.toggle()
                }
                .disabled(store.player.current == nil)

                Button("下一首") {
                    store.player.next()
                }
                .keyboardShortcut(.rightArrow, modifiers: .command)
                .disabled(store.player.current == nil)

                Button("上一首") {
                    store.player.previous()
                }
                .keyboardShortcut(.leftArrow, modifiers: .command)
                .disabled(store.player.current == nil)

                Button("向前 10 秒") {
                    store.player.seek(to: store.player.position + 10)
                }
                .keyboardShortcut(.rightArrow, modifiers: [.command, .shift])
                .disabled(store.player.current == nil)

                Button("向后 10 秒") {
                    store.player.seek(to: max(0, store.player.position - 10))
                }
                .keyboardShortcut(.leftArrow, modifiers: [.command, .shift])
                .disabled(store.player.current == nil)

                Divider()

                Button("调高音量") {
                    store.player.setUserVolume(store.player.userVolume + 0.1)
                }
                .keyboardShortcut(.upArrow, modifiers: .command)

                Button("调低音量") {
                    store.player.setUserVolume(store.player.userVolume - 0.1)
                }
                .keyboardShortcut(.downArrow, modifiers: .command)

                Menu("音频输出设备（仅 Tone）") {
                    Button {
                        desktop.audioOutput.selectSystemDefaultOutput()
                    } label: {
                        HStack {
                            Text("跟随系统默认")
                            if desktop.audioOutput.isFollowingSystemDefault {
                                Image(systemName: "checkmark")
                            }
                        }
                    }
                    Divider()
                    ForEach(desktop.audioOutput.devices) { device in
                        Button {
                            _ = desktop.audioOutput.selectOutputDevice(device.id)
                        } label: {
                            HStack {
                                Text(device.name)
                                if !desktop.audioOutput.isFollowingSystemDefault && desktop.audioOutput.isSelected(device) {
                                    Image(systemName: "checkmark")
                                }
                            }
                        }
                    }
                }

                Divider()

                Button(desktop.showsStage && desktop.stagePanel == "曲绘" ? "回到曲库" : "画室舞台") {
                    if desktop.showsStage && desktop.stagePanel == "曲绘" {
                        withAnimation(.easeInOut(duration: 0.20)) {
                            desktop.showsStage = false
                        }
                    } else if store.player.current != nil {
                        desktop.openArtStage(store: store)
                    }
                }
                .keyboardShortcut("l", modifiers: .command)
                .disabled(store.player.current == nil)

                Button(desktop.showsDesktopLyrics ? "隐藏桌面悬浮歌词" : "显示桌面悬浮歌词") {
                    desktop.toggleDesktopLyrics(store: store)
                }
                .keyboardShortcut("l", modifiers: [.command, .option])

                Button(desktop.desktopLyrics.isClickThroughLocked ? "解锁悬浮歌词点击穿透" : "锁定悬浮歌词点击穿透") {
                    desktop.desktopLyrics.toggleClickThroughLock()
                }
                .keyboardShortcut("l", modifiers: [.command, .option, .shift])
                .disabled(!desktop.showsDesktopLyrics)

                Button("播放队列") {
                    if desktop.showsStage {
                        desktop.stagePanel = "队列"
                        desktop.showStagePanel = true
                    } else {
                        desktop.toggleBrowsePanel("队列")
                    }
                }
                .keyboardShortcut("u", modifiers: [.command, .option])

                Button("喜欢当前歌曲") {
                    if let current = store.player.current {
                        store.toggleFavorite(current)
                    }
                }
                .keyboardShortcut("l", modifiers: [.command, .shift])
                .disabled(store.player.current == nil)

                Divider()

                Button("快捷键一览") {
                    withAnimation(.easeOut(duration: 0.14)) {
                        desktop.showsShortcutsSheet.toggle()
                    }
                }

                Button("切换全屏") {
                    NSApp.keyWindow?.toggleFullScreen(nil)
                }
            }
        }

        Settings {
            MacSettingsView(store: store, desktop: desktop)
                .preferredColorScheme(store.appearance.preferredColorScheme)
                .frame(width: 560, height: 580)
        }

        MenuBarExtra {
            MacMenuBarMiniPlayer(store: store, desktop: desktop)
                .preferredColorScheme(store.appearance.preferredColorScheme)
        } label: {
            Image(systemName: store.player.wantsPlayback ? "waveform" : "music.note")
        }
        .menuBarExtraStyle(.window)
    }
}

private struct MacMenuBarMiniPlayer: View {
    @Bindable var store: YinqiStore
    @Bindable var desktop: MacDesktopController
    @Environment(\.openWindow) private var openWindow

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if let song = store.player.current {
                HStack(spacing: 10) {
                    CoverView(
                        coverID: song.resolvedCoverID,
                        pipeline: store.library.imagePipeline,
                        http: store.library.http,
                        size: 46,
                        cornerRadius: 8,
                        requestPixelSize: 96
                    )
                    VStack(alignment: .leading, spacing: 2) {
                        Text(song.title)
                            .font(.system(size: 13.5, weight: .semibold))
                            .lineLimit(1)
                        Text(song.artist)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                        MacMenuBarLiveLyricLine(store: store)
                    }
                    Spacer(minLength: 4)
                    Button {
                        store.toggleFavorite(song)
                    } label: {
                        Image(systemName: store.isStarred(song) ? "heart.fill" : "heart")
                            .font(.system(size: 13))
                            .foregroundStyle(store.isStarred(song) ? YinqiTheme.amber : .secondary)
                    }
                    .buttonStyle(.plain)
                    .help(store.isStarred(song) ? "取消喜欢" : "喜欢")
                }

                HStack(spacing: 16) {
                    Button { store.player.previous() } label: {
                        Image(systemName: "backward.fill")
                            .font(.system(size: 13))
                    }
                    .buttonStyle(.plain)

                    Button { store.player.toggle() } label: {
                        Image(systemName: store.player.wantsPlayback ? "pause.circle.fill" : "play.circle.fill")
                            .font(.system(size: 26))
                            .foregroundStyle(YinqiTheme.primary)
                    }
                    .buttonStyle(.plain)

                    Button { store.player.next() } label: {
                        Image(systemName: "forward.fill")
                            .font(.system(size: 13))
                    }
                    .buttonStyle(.plain)

                    Spacer()

                    Button("听腻了") {
                        store.setSongMoment(song, kind: .cool)
                    }
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .buttonStyle(.plain)
                }
            } else {
                HStack(spacing: 10) {
                    Image(systemName: "waveform")
                        .font(.system(size: 18, weight: .light))
                        .foregroundStyle(.secondary)
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Tone")
                            .font(.subheadline.weight(.semibold))
                        Text("当前未在播放")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    Spacer()
                    Button("私人漫游") {
                        store.startRadio(stationID: "personal", title: "私人漫游电台")
                    }
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(YinqiTheme.primaryButtonFg)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 4)
                    .background(YinqiTheme.primaryButtonBg, in: Capsule())
                    .buttonStyle(.plain)
                }
            }

            Divider()

            VStack(alignment: .leading, spacing: 8) {
                Toggle(isOn: Binding(
                    get: { desktop.showsDesktopLyrics },
                    set: { desktop.setDesktopLyrics($0, store: store) }
                )) {
                    Label("桌面悬浮歌词 (⌥⌘L)", systemImage: "captions.bubble")
                        .font(.caption)
                }
                .toggleStyle(.switch)
                .controlSize(.small)

                if desktop.showsDesktopLyrics {
                    Toggle(isOn: Binding(
                        get: { desktop.desktopLyrics.isClickThroughLocked },
                        set: { desktop.desktopLyrics.isClickThroughLocked = $0 }
                    )) {
                        Label("锁定点击穿透 (⌥⇧⌘L)", systemImage: desktop.desktopLyrics.isClickThroughLocked ? "lock.fill" : "lock.open")
                            .font(.caption)
                    }
                    .toggleStyle(.switch)
                    .controlSize(.small)

                    HStack(spacing: 8) {
                        Text("字号")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                            .frame(width: 36, alignment: .leading)
                        Slider(
                            value: Binding(
                                get: { desktop.desktopLyrics.fontSize },
                                set: { desktop.desktopLyrics.fontSize = $0 }
                            ),
                            in: MacDesktopLyricsController.minFontSize...MacDesktopLyricsController.maxFontSize,
                            step: 1
                        )
                        .controlSize(.mini)
                        Text("\(Int(desktop.desktopLyrics.fontSize.rounded()))")
                            .font(.caption2.monospacedDigit())
                            .foregroundStyle(.secondary)
                            .frame(width: 24, alignment: .trailing)
                    }

                    HStack(spacing: 8) {
                        Text("透明度")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                            .frame(width: 36, alignment: .leading)
                        Slider(
                            value: Binding(
                                get: { desktop.desktopLyrics.opacity },
                                set: { desktop.desktopLyrics.opacity = $0 }
                            ),
                            in: MacDesktopLyricsController.minOpacity...MacDesktopLyricsController.maxOpacity
                        )
                        .controlSize(.mini)
                        Text("\(Int((desktop.desktopLyrics.opacity * 100).rounded()))%")
                            .font(.caption2.monospacedDigit())
                            .foregroundStyle(.secondary)
                            .frame(width: 30, alignment: .trailing)
                    }
                }

                if !desktop.audioOutput.devices.isEmpty {
                    Menu {
                        Button {
                            desktop.audioOutput.selectSystemDefaultOutput()
                        } label: {
                            HStack {
                                Text("跟随系统默认")
                                if desktop.audioOutput.isFollowingSystemDefault {
                                    Image(systemName: "checkmark")
                                }
                            }
                        }
                        Divider()
                        ForEach(desktop.audioOutput.devices) { device in
                            Button {
                                _ = desktop.audioOutput.selectOutputDevice(device.id)
                            } label: {
                                HStack {
                                    Text(device.name)
                                    if !desktop.audioOutput.isFollowingSystemDefault && desktop.audioOutput.isSelected(device) {
                                        Image(systemName: "checkmark")
                                    }
                                }
                            }
                        }
                    } label: {
                        HStack(spacing: 6) {
                            Image(systemName: desktop.audioOutput.currentDevice?.symbolName ?? "hifispeaker")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                            Text(desktop.audioOutput.currentDevice?.name ?? "音频输出")
                                .font(.caption)
                                .lineLimit(1)
                            Spacer()
                            Image(systemName: "chevron.up.chevron.down")
                                .font(.caption2)
                                .foregroundStyle(.tertiary)
                        }
                    }
                    .menuStyle(.borderlessButton)
                }
            }

            Divider()

            HStack {
                Button("打开 Tone 主窗口") {
                    NSApp.activate(ignoringOtherApps: true)
                    openWindow(id: "main")
                    if let mainWindow = NSApp.windows.first(where: { $0.canBecomeMain }) {
                        mainWindow.makeKeyAndOrderFront(nil)
                    }
                }
                .font(.caption.weight(.medium))
                .buttonStyle(.plain)

                Spacer()

                if let handoff = store.remoteHandoff {
                    Button("接力 \(handoff.deviceLabel)") {
                        store.acceptRemoteHandoff()
                    }
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(YinqiTheme.primary)
                    .buttonStyle(.plain)
                }
            }
        }
        .padding(14)
        .frame(width: 292)
    }
}

/// Isolated live lyric ticker for the menu bar mini-player so lyrics advance smoothly instead of freezing on open.
private struct MacMenuBarLiveLyricLine: View {
    @Bindable var store: YinqiStore

    var body: some View {
        TimelineView(.periodic(from: .now, by: 0.25)) { tick in
            let _ = store.player.position
            if let snippet = resolvedSnippet(at: tick.date) {
                Text(snippet)
                    .font(.caption2.weight(.medium))
                    .foregroundStyle(YinqiTheme.primary.opacity(0.76))
                    .lineLimit(1)
            }
        }
    }

    private func resolvedSnippet(at date: Date) -> String? {
        guard store.currentLyricsSongID == store.player.current?.id else { return nil }
        let items = store.currentLyricItems
        guard !items.isEmpty,
              let idx = LyricModel.activeIndex(
                in: items,
                atSeconds: store.player.interpolatedPosition(at: date),
                offsetSeconds: store.lyricOffsetSeconds
              ),
              items.indices.contains(idx),
              items[idx].isPlayableLine,
              let raw = items[idx].lineText else { return nil }
        let text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        return text.isEmpty ? nil : text
    }
}

private struct MacSignInView: View {
    let library: MusicLibrary

    var body: some View {
        VStack(alignment: .leading, spacing: 22) {
            Image(systemName: "waveform")
                .font(.system(size: 40, weight: .light))
                .foregroundStyle(YinqiTheme.primary)
                .accessibilityHidden(true)

            VStack(alignment: .leading, spacing: 6) {
                Text("Tone")
                    .font(.system(size: 32, weight: .bold))
                    .tracking(-0.7)
                Text("与 iPhone 版 Tone 共享曲库、电台、歌词与听歌记录")
                    .font(.callout)
                    .foregroundStyle(.secondary)
            }

            Button {
                Task { _ = await library.signIn() }
            } label: {
                HStack(spacing: 8) {
                    if library.isSigningIn {
                        ProgressView().controlSize(.small)
                    }
                    Text(library.isSigningIn ? "正在验证通行密钥…" : "使用通行密钥登录")
                        .font(.body.weight(.semibold))
                }
                .foregroundStyle(YinqiTheme.primaryButtonFg)
                .padding(.horizontal, 22)
                .frame(minHeight: 40)
                .background(YinqiTheme.primaryButtonBg, in: .capsule)
            }
            .buttonStyle(.plain)
            .disabled(library.isSigningIn)

            if let failure = library.signInFailure {
                Text(failure.message)
                    .font(.footnote)
                    .foregroundStyle(.secondary)
            }
        }
        .padding(56)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading)
        .background(YinqiTheme.canvas)
        .ignoresSafeArea()
    }
}
