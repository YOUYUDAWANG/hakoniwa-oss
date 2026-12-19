import AppKit
import SwiftUI

/// Pure keyboard shortcut policy so bare Space toggles playback ONLY outside text inputs, sheets, and command palette.
enum MacKeyboardShortcutPolicy {
    static func isTextInputResponder(_ responder: NSResponder?) -> Bool {
        guard let responder else { return false }
        if responder is NSText || responder is NSTextField || responder is NSSearchField || responder is NSComboBox {
            return true
        }
        if let view = responder as? NSView {
            var cursor: NSView? = view
            while let current = cursor {
                if current is NSText || current is NSTextField || current is NSSearchField || current is NSComboBox {
                    return true
                }
                cursor = current.superview
            }
        }
        return false
    }

    static func isIMEComposing(_ responder: NSResponder?) -> Bool {
        guard let inputClient = responder as? NSTextInputClient else { return false }
        return inputClient.hasMarkedText()
    }

    static func shouldTogglePlaybackOnBareSpace(
        keyCode: UInt16,
        modifiers: NSEvent.ModifierFlags,
        isRepeat: Bool,
        hasAttachedSheet: Bool,
        showsCommandPalette: Bool,
        hasActiveTrack: Bool,
        firstResponder: NSResponder?
    ) -> Bool {
        guard keyCode == 49,
              !isRepeat,
              modifiers.intersection([.command, .control, .option, .shift]).isEmpty,
              !hasAttachedSheet,
              !showsCommandPalette,
              hasActiveTrack,
              !isTextInputResponder(firstResponder) else {
            return false
        }
        return true
    }
}

/// AppKit view that explicitly blocks `NSWindow` background dragging inside interactive controls (scrubbers, lyrics, sliders).
struct MacNoWindowDragOverlay: NSViewRepresentable {
    final class NonDraggableView: NSView {
        override var mouseDownCanMoveWindow: Bool { false }
        override func hitTest(_ point: NSPoint) -> NSView? { nil }
    }

    func makeNSView(context: Context) -> NSView {
        NonDraggableView()
    }

    func updateNSView(_ nsView: NSView, context: Context) {}
}

/// Dedicated transparent titlebar drag strip for frameless stages so dragging the top empty bar moves the window
/// while scrubbers, lyrics, and controls remain 100% isolated from window drag.
struct MacWindowDragStrip: NSViewRepresentable {
    final class DragView: NSView {
        override var mouseDownCanMoveWindow: Bool { true }
        override func mouseDown(with event: NSEvent) {
            window?.performDrag(with: event)
        }
    }

    func makeNSView(context: Context) -> NSView {
        DragView()
    }

    func updateNSView(_ nsView: NSView, context: Context) {}
}

private struct MacPlayerWindowBridge: NSViewRepresentable {
    let hideWindowButtons: Bool
    let onKeyDown: (NSEvent, NSWindow) -> Bool
    let onNavigateBack: () -> Bool

    final class Coordinator {
        var monitor: Any?
        var backMonitor: Any?
        var onKeyDown: ((NSEvent, NSWindow) -> Bool)?
        var onNavigateBack: (() -> Bool)?
    }

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeNSView(context: Context) -> NSView {
        let view = NSView()
        let coordinator = context.coordinator
        coordinator.onKeyDown = onKeyDown
        coordinator.onNavigateBack = onNavigateBack

        // Centralized Hakoniwa-parity keyboard monitor: works reliably WITHOUT SwiftUI focus while protecting text inputs, IME & sheets.
        coordinator.monitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak coordinator, weak view] event in
            let handled = MainActor.assumeIsolated {
                guard let coordinator, let window = view?.window, event.window === window else { return false }
                return coordinator.onKeyDown?(event, window) == true
            }
            return handled ? nil : event
        }
        // 触控板三指/双指返回手势 + 鼠标侧键后退
        coordinator.backMonitor = NSEvent.addLocalMonitorForEvents(matching: [.swipe, .otherMouseUp]) { [weak coordinator, weak view] event in
            let handled = MainActor.assumeIsolated {
                guard let window = view?.window, event.window === window,
                      window.attachedSheet == nil else { return false }
                if event.type == .swipe, event.deltaX > 0 {
                    return coordinator?.onNavigateBack?() == true
                }
                if event.type == .otherMouseUp, event.buttonNumber == 3 {
                    return coordinator?.onNavigateBack?() == true
                }
                return false
            }
            return handled ? nil : event
        }
        let hideButtons = hideWindowButtons
        DispatchQueue.main.async {
            Self.apply(to: view.window, hideWindowButtons: hideButtons)
        }
        return view
    }

    func updateNSView(_ nsView: NSView, context: Context) {
        context.coordinator.onKeyDown = onKeyDown
        context.coordinator.onNavigateBack = onNavigateBack
        let hideButtons = hideWindowButtons
        DispatchQueue.main.async {
            Self.apply(to: nsView.window, hideWindowButtons: hideButtons)
        }
    }

    static func dismantleNSView(_ nsView: NSView, coordinator: Coordinator) {
        if let monitor = coordinator.monitor { NSEvent.removeMonitor(monitor) }
        if let backMonitor = coordinator.backMonitor { NSEvent.removeMonitor(backMonitor) }
        coordinator.onKeyDown = nil
        coordinator.onNavigateBack = nil
    }

    private static func apply(to window: NSWindow?, hideWindowButtons: Bool) {
        guard let window else { return }
        // Hide native traffic-light controls in expanded stage mode for clean full-bleed immersion;
        // restore them in browse mode, and keep whole-window background dragging disabled.
        for buttonType: NSWindow.ButtonType in [.closeButton, .miniaturizeButton, .zoomButton] {
            if let btn = window.standardWindowButton(buttonType) {
                btn.isHidden = hideWindowButtons
            }
        }
        window.isMovableByWindowBackground = false
    }
}

enum MacSidebarItem: Hashable, Identifiable {
    case search
    case listen
    case discover
    case recent
    case albums
    case artists
    case allSongs
    case favorites
    case downloads
    case gallery
    case ingest
    case playlist(String)

    var id: String { storageKey }

    var storageKey: String {
        switch self {
        case .search: "search"
        case .listen: "listen"
        case .discover: "discover"
        case .recent: "recent"
        case .albums: "albums"
        case .artists: "artists"
        case .allSongs: "allSongs"
        case .favorites: "favorites"
        case .gallery: "gallery"
        case .downloads: "downloads"
        case .ingest: "ingest"
        case .playlist(let pid): "playlist:\(pid)"
        }
    }

    init?(storageKey: String) {
        switch storageKey {
        case "search": self = .search
        case "listen": self = .listen
        case "discover": self = .discover
        case "recent": self = .recent
        case "albums": self = .albums
        case "artists": self = .artists
        case "allSongs": self = .allSongs
        case "favorites": self = .favorites
        case "gallery": self = .gallery
        case "downloads": self = .downloads
        case "ingest": self = .ingest
        default:
            if storageKey.hasPrefix("playlist:") {
                let pid = String(storageKey.dropFirst("playlist:".count))
                guard !pid.isEmpty else { return nil }
                self = .playlist(pid)
            } else {
                return nil
            }
        }
    }
}

enum MacDetailRoute: Hashable {
    case album(id: String)
    case artist(id: String)
    case playlist(id: String)
    case onlineArtist(provider: String, id: String, name: String)
    case onlineCollection(kind: String, id: String, title: String, provider: String?)
}

/// 继承原版 yinqi-macos 的核心无框双栏壳（200pt 材质侧栏 + 干净内容区 + 301pt 右侧窄栏 + 52pt 悬浮胶囊底条）
struct MacRootView: View {
    @Bindable var store: YinqiStore
    @Bindable var desktop: MacDesktopController

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var detailStack: [MacDetailRoute] = []
    @State private var pageFilter: String = ""
    @State private var searchQuery: String = ""
    @State private var searchDomain: String = "all" // "all" | "library" | "online"
    @State private var searchState = MacSearchState()
    @State private var allLibrarySongs: [Song] = []
    @State private var showsSettingsSheet = false
    @State private var artSong: Song?
    @State private var memorySong: Song? = nil
    @Namespace private var coverTransitionNamespace

    private var selection: MacSidebarItem { desktop.sidebarSelection }
    private var currentDetail: MacDetailRoute? { detailStack.last }

    var body: some View {
        rootContent
        .background(MacPlayerWindowBridge(
            hideWindowButtons: desktop.showsStage,
            onKeyDown: { event, window in
                handleWindowKeyDown(event, window: window)
            },
            onNavigateBack: {
                guard !desktop.showsStage, !detailStack.isEmpty else { return false }
                detailStack.removeLast()
                return true
            }
        ))
        .animation(reduceMotion ? nil : .easeInOut(duration: 0.20), value: desktop.showsStage)
        .overlay(alignment: .top) {
            if let toast = store.toast {
                MacToastBanner(toast: toast)
                    .padding(.top, desktop.showsStage ? 54 : 12)
                    .allowsHitTesting(toast.undoAction != nil)
                    .transition(.move(edge: .top).combined(with: .opacity))
            }
        }
        .animation(.easeOut(duration: 0.18), value: store.toast?.id)
        .animation(.easeOut(duration: 0.18), value: store.remoteHandoff?.resolvedSongID)
        .task(id: "\(selection == .allSongs)-\(store.catalogRevision)") {
            if selection == .allSongs {
                allLibrarySongs = await store.database.allSongsAsync()
            } else if !allLibrarySongs.isEmpty {
                allLibrarySongs = []
            }
        }
        .onChange(of: desktop.searchFocusToken) { _, _ in
            detailStack = []
            desktop.sidebarSelection = .search
            desktop.showsStage = false
        }
        .onChange(of: store.infoSong) { _, newValue in
            if let song = newValue {
                memorySong = song
            }
        }
        .onChange(of: memorySong) { _, newValue in
            if newValue == nil && store.infoSong != nil {
                store.infoSong = nil
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: .yinqiOpenPlaylist)) { note in
            guard let playlistID = note.userInfo?["playlistID"] as? String else { return }
            detailStack = []
            desktop.sidebarSelection = .playlist(playlistID)
            desktop.showsStage = false
        }
        .sheet(isPresented: $showsSettingsSheet) {
            MacSettingsView(store: store, desktop: desktop)
                .frame(width: 560, height: 580)
                .onExitCommand {
                    if !desktop.shortcuts.isCapturing {
                        showsSettingsSheet = false
                    }
                }
        }
        .onReceive(NotificationCenter.default.publisher(for: .yinqiShowSongMemory)) { note in
            guard let song = note.userInfo?["song"] as? Song else { return }
            memorySong = song
        }
        .onReceive(NotificationCenter.default.publisher(for: .macCreateArt)) { note in
            guard let targetSong = note.object as? Song else { return }
            if targetSong.id == store.player.current?.id {
                desktop.openArtStage(store: store, drawer: .draw(inheritedStyleKey: nil, inheritedStyleLabel: nil))
            } else {
                artSong = targetSong
            }
        }
        .sheet(item: $artSong) { song in
            MacArtStudio(store: store, song: song)
        }
        .sheet(item: $memorySong) { song in
            MacSongMemoryPanel(song: song, store: store)
        }
    }

    @ViewBuilder
    private var rootContent: some View {
        ZStack {
            YinqiTheme.canvas
                .ignoresSafeArea()

            if desktop.showsStage, let song = store.player.current {
                MacNowPlayingStageView(
                    store: store,
                    desktop: desktop,
                    song: song,
                    coverNamespace: coverTransitionNamespace,
                    onNavigate: { route in
                        withAnimation(reduceMotion ? nil : .spring(duration: 0.30, bounce: 0.04)) {
                            desktop.showsStage = false
                        }
                        pushRoute(route)
                    },
                    onOpenGallery: {
                        detailStack = []
                        desktop.sidebarSelection = .gallery
                        withAnimation(reduceMotion ? nil : .spring(duration: 0.28, bounce: 0.04)) {
                            desktop.showsStage = false
                        }
                    },
                    onClose: {
                        withAnimation(reduceMotion ? nil : .spring(duration: 0.30, bounce: 0.04)) {
                            desktop.showsStage = false
                        }
                    }
                )
                .transition(.opacity)
                .zIndex(20)
            } else {
                browseShell
            }

            if desktop.showsCommandPalette {
                MacCommandPaletteOverlay(
                    store: store,
                    desktop: desktop,
                    onOpenFullSearch: { q, onlineOnly in
                        searchQuery = q
                        searchDomain = onlineOnly ? "online" : "all"
                        detailStack = []
                        desktop.sidebarSelection = .search
                        desktop.showsStage = false
                        desktop.searchFocusToken += 1
                        if onlineOnly {
                            searchState.scheduleOnlineSearch(query: q, immediate: true, store: store) { q }
                        }
                    },
                    onOpenSettings: {
                        desktop.settingsTab = .general
                        showsSettingsSheet = true
                    }
                )
                .transition(.opacity)
                .zIndex(40)
            }

            if desktop.showsShortcutsSheet {
                MacShortcutsCheatsheetOverlay(
                    shortcuts: desktop.shortcuts,
                    onCustomize: {
                        desktop.settingsTab = .shortcuts
                        showsSettingsSheet = true
                    },
                    onDismiss: {
                        withAnimation(.easeOut(duration: 0.14)) {
                            desktop.showsShortcutsSheet = false
                        }
                    }
                )
                .transition(.opacity)
                .zIndex(45)
            }
        }
    }

    private func handleWindowKeyDown(_ event: NSEvent, window: NSWindow) -> Bool {
        let shortcuts = desktop.shortcuts
        guard !shortcuts.isCapturing, window.attachedSheet == nil else { return false }

        let firstResponder = window.firstResponder
        let typing = MacKeyboardShortcutPolicy.isTextInputResponder(firstResponder)
        if typing && MacKeyboardShortcutPolicy.isIMEComposing(firstResponder) {
            return false
        }

        let mods = event.modifierFlags.intersection([.command, .control, .option, .shift])

        // 1. Back / Escape (global.back)
        if shortcuts.matches(event, action: .globalBack) {
            let backChord = shortcuts.chord(for: .globalBack)
            let canTriggerWhileTyping = (backChord == "Escape") || MacShortcutChord.isCommandModified(backChord)
            if typing && !canTriggerWhileTyping {
                return false
            }
            if event.isARepeat { return true }
            if desktop.showsShortcutsSheet {
                withAnimation(.easeOut(duration: 0.14)) { desktop.showsShortcutsSheet = false }
                return true
            }
            if desktop.showsCommandPalette {
                desktop.showsCommandPalette = false
                return true
            }
            if desktop.showsStage && desktop.stagePanel == "曲绘" && desktop.isArtQuickLookOpen {
                desktop.dismissArtOverlayToken &+= 1
                return true
            }
            if typing {
                window.makeFirstResponder(nil)
                return true
            }
            return desktop.goBack(detailStack: &detailStack)
        }

        // 2. Fullscreen (global.fullscreen — ⌘⇧F default, works even while typing if command-modified)
        if shortcuts.matches(event, action: .globalFullscreen) {
            let chord = shortcuts.chord(for: .globalFullscreen)
            if !typing || MacShortcutChord.isCommandModified(chord) {
                if !event.isARepeat {
                    window.toggleFullScreen(nil)
                }
                return true
            }
        }

        // 3. Shortcuts cheatsheet overlay open: only `?` toggles it closed; block background keys
        if desktop.showsShortcutsSheet {
            if !typing && shortcuts.matches(event, action: .globalShortcutsHelp) {
                if !event.isARepeat {
                    withAnimation(.easeOut(duration: 0.14)) { desktop.showsShortcutsSheet = false }
                }
                return true
            }
            return false
        }

        // 4. Command palette open: yield bare keys to palette search & arrow navigation
        if desktop.showsCommandPalette {
            return false
        }

        // 5. Text input protection: bare shortcuts NEVER fire while typing
        if typing {
            return false
        }

        let hasTrack = store.player.current != nil
        let isArtStage = desktop.showsStage && desktop.stagePanel == "曲绘" && desktop.showStagePanel

        // 6. Quick Look overlay open inside Art Stage: route Quick Look fixed keys + Space play/pause
        if isArtStage && desktop.isArtQuickLookOpen {
            if mods.isEmpty && event.keyCode == 123 {
                desktop.dispatchQuickLookShortcut(.step(-1))
                return true
            }
            if mods.isEmpty && event.keyCode == 124 {
                desktop.dispatchQuickLookShortcut(.step(1))
                return true
            }
            if MacShortcutChord.matches(chord: "p", event: event) {
                if !event.isARepeat { desktop.dispatchQuickLookShortcut(.toggleCoverPin) }
                return true
            }
            if mods.isEmpty && (event.keyCode == 51 || event.keyCode == 117) {
                if !event.isARepeat { desktop.dispatchQuickLookShortcut(.archiveCurrent) }
                return true
            }
            if mods == [.shift] && (event.keyCode == 51 || event.keyCode == 117) {
                if !event.isARepeat { desktop.dispatchQuickLookShortcut(.requestDeleteCurrent) }
                return true
            }
            if shortcuts.matches(event, action: .musicPlay) && hasTrack {
                if !event.isARepeat { store.player.toggle() }
                return true
            }
            return false
        }

        // 7. Popovers or Art Stage modal drawer/crop open: allow Space play/pause, block stage & nav churn
        if desktop.volumeOpen || desktop.optionsOpen || desktop.lyricOptionsOpen || (isArtStage && desktop.isArtModalBlockingShortcuts) {
            if shortcuts.matches(event, action: .musicPlay) && hasTrack {
                if !event.isARepeat { store.player.toggle() }
                return true
            }
            return false
        }

        // 8. Global shortcuts cheatsheet (`?`)
        if shortcuts.matches(event, action: .globalShortcutsHelp) {
            if !event.isARepeat {
                withAnimation(.easeOut(duration: 0.14)) { desktop.showsShortcutsSheet.toggle() }
            }
            return true
        }

        // 9. Search (`/` — Hakoniwa music search shortcut)
        if shortcuts.matches(event, action: .globalSearch) {
            if !event.isARepeat {
                detailStack = []
                pageFilter = ""
                desktop.showsCommandPalette = false
                desktop.sidebarSelection = .search
                desktop.showsStage = false
                desktop.searchFocusToken += 1
            }
            return true
        }

        // 10. Playback controls (`Space`, `[`, `]`, `Q`, `L`, `T`)
        if shortcuts.matches(event, action: .musicPlay) {
            guard hasTrack else { return false }
            if !event.isARepeat { store.player.toggle() }
            return true
        }
        if shortcuts.matches(event, action: .musicSeekBack) {
            guard hasTrack else { return false }
            store.player.seek(to: max(0, store.player.position - 5))
            return true
        }
        if shortcuts.matches(event, action: .musicSeekFwd) {
            guard hasTrack else { return false }
            let dur = store.player.duration
            let next = dur > 0 ? min(dur, store.player.position + 5) : store.player.position + 5
            store.player.seek(to: next)
            return true
        }
        if shortcuts.matches(event, action: .musicQueue) {
            if !event.isARepeat {
                if isArtStage {
                    desktop.dispatchArtStageShortcut(.toggleQueueDrawer)
                } else if desktop.showsStage {
                    if desktop.stagePanel == "队列" && desktop.showStagePanel {
                        desktop.showStagePanel = false
                    } else {
                        desktop.stagePanel = "队列"
                        desktop.showStagePanel = true
                    }
                } else {
                    desktop.toggleBrowsePanel("队列")
                }
            }
            return true
        }
        if shortcuts.matches(event, action: .musicLyrics) {
            if !event.isARepeat {
                if isArtStage {
                    guard !desktop.isArtQueueDrawerOpen else { return true }
                    desktop.dispatchArtStageShortcut(.toggleStageLyrics)
                } else if desktop.showsStage {
                    if desktop.stagePanel == "歌词" && desktop.showStagePanel {
                        desktop.showStagePanel = false
                    } else {
                        if let song = store.player.current { store.ensureLyricsLoaded(for: song) }
                        desktop.stagePanel = "歌词"
                        desktop.showStagePanel = true
                    }
                } else {
                    if desktop.browsePanel != "歌词", let song = store.player.current {
                        store.ensureLyricsLoaded(for: song)
                    }
                    desktop.toggleBrowsePanel("歌词")
                }
            }
            return true
        }
        if shortcuts.matches(event, action: .musicToggleSub) {
            if !event.isARepeat {
                withAnimation(reduceMotion ? nil : .easeOut(duration: 0.16)) {
                    store.showLyricTranslation.toggle()
                }
                store.showToast(store.showLyricTranslation ? "已显示译文" : "已隐藏译文")
            }
            return true
        }

        // 11. Art Stage shortcuts (`,`, `.`, `V`, `H`, `S`, and fixed `←`/`→` artwork step)
        if isArtStage && !desktop.isArtQueueDrawerOpen {
            if shortcuts.matches(event, action: .musicArtPrev) || (mods.isEmpty && event.keyCode == 123) {
                desktop.dispatchArtStageShortcut(.stepArt(-1))
                return true
            }
            if shortcuts.matches(event, action: .musicArtNext) || (mods.isEmpty && event.keyCode == 124) {
                desktop.dispatchArtStageShortcut(.stepArt(1))
                return true
            }
            if shortcuts.matches(event, action: .musicStageLayout) {
                if !event.isARepeat { desktop.dispatchArtStageShortcut(.cyclePosture) }
                return true
            }
            if shortcuts.matches(event, action: .musicZen) {
                if !event.isARepeat { desktop.dispatchArtStageShortcut(.toggleZen) }
                return true
            }
            if shortcuts.matches(event, action: .musicLyricSide) {
                if !event.isARepeat { desktop.dispatchArtStageShortcut(.flipLyricSide) }
                return true
            }
        }

        // 12. Non-art Stage fixed `←` / `→` seek ±5s
        if desktop.showsStage && !isArtStage && hasTrack && mods.isEmpty {
            if event.keyCode == 123 {
                store.player.seek(to: max(0, store.player.position - 5))
                return true
            }
            if event.keyCode == 124 {
                let dur = store.player.duration
                let next = dur > 0 ? min(dur, store.player.position + 5) : store.player.position + 5
                store.player.seek(to: next)
                return true
            }
        }

        // 13. Sidebar direct page navigation (`1`~`9`, mirroring Hakoniwa posture shortcuts)
        if !desktop.isArtQueueDrawerOpen,
           let navAction = shortcuts.matchingAction(for: event, in: MacShortcutAction.navActions),
           let target = navAction.sidebarTarget {
            if !event.isARepeat {
                detailStack = []
                pageFilter = ""
                desktop.sidebarSelection = target
                if desktop.showsStage {
                    withAnimation(reduceMotion ? nil : .easeInOut(duration: 0.20)) {
                        desktop.showsStage = false
                    }
                }
                if target == .search {
                    desktop.searchFocusToken += 1
                }
            }
            return true
        }

        return false
    }

    private var browseShell: some View {
        GeometryReader { geo in
            let wide = geo.size.width >= 1100
            let panelOpen = !desktop.browsePanel.isEmpty

            HStack(spacing: 0) {
                MacMusicSidebar(
                    store: store,
                    shortcuts: desktop.shortcuts,
                    selection: $desktop.sidebarSelection,
                    onEnterArtStage: {
                        if store.player.current != nil {
                            desktop.openArtStage(store: store)
                        } else {
                            Task {
                                _ = await store.startRadioAndWait(stationID: "personal", title: "私人电台")
                                if store.player.current != nil {
                                    desktop.openArtStage(store: store)
                                }
                            }
                        }
                    },
                    onSelectSection: { item in
                        detailStack = []
                        pageFilter = ""
                        desktop.sidebarSelection = item
                    },
                    onOpenSettings: {
                        desktop.settingsTab = .general
                        showsSettingsSheet = true
                    }
                )
                .frame(width: 212)
                .frame(maxHeight: .infinity)
                .background(.regularMaterial)
                .overlay(alignment: .trailing) {
                    Rectangle()
                        .fill(YinqiTheme.hairline)
                        .frame(width: 0.5)
                }

                ZStack(alignment: .trailing) {
                    browseColumn
                        .padding(.trailing, panelOpen && wide ? 304 : 0)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)

                    if panelOpen && !wide {
                        Color.black.opacity(0.18)
                            .ignoresSafeArea()
                            .onTapGesture {
                                withAnimation(reduceMotion ? nil : .easeOut(duration: 0.18)) {
                                    desktop.browsePanel = ""
                                }
                            }
                            .transition(.opacity)
                            .zIndex(5)
                    }

                    if panelOpen {
                        let drawerWidth: CGFloat = wide ? 304 : min(336, max(280, (geo.size.width - 212) * 0.78))
                        MacBrowseRightPanel(
                            store: store,
                            desktop: desktop,
                            onNavigate: pushRoute
                        )
                        .frame(width: drawerWidth)
                        .frame(maxHeight: .infinity)
                        .background(.regularMaterial)
                        .overlay(alignment: .leading) {
                            Rectangle()
                                .fill(YinqiTheme.hairline)
                                .frame(width: 0.5)
                        }
                        .shadow(color: wide ? .clear : Color.black.opacity(0.22), radius: 24, x: -6, y: 0)
                        .transition(.move(edge: .trailing).combined(with: .opacity))
                        .zIndex(10)
                    }
                }
                .overlay(alignment: .bottom) {
                    ZStack(alignment: .bottom) {
                        LinearGradient(
                            stops: [
                                .init(color: YinqiTheme.canvas.opacity(0.0), location: 0.0),
                                .init(color: YinqiTheme.canvas.opacity(0.76), location: 0.56),
                                .init(color: YinqiTheme.canvas.opacity(0.95), location: 1.0)
                            ],
                            startPoint: .top,
                            endPoint: .bottom
                        )
                        .frame(height: 82)
                        .allowsHitTesting(false)

                        VStack(spacing: 8) {
                            if !desktop.showsStage, let handoff = store.remoteHandoff {
                                MacGlobalHandoffPill(handoff: handoff, store: store)
                                    .padding(.bottom, store.player.current == nil ? 16 : 0)
                                    .transition(.move(edge: .bottom).combined(with: .opacity))
                            }

                            MacMiniPlayerCapsule(
                                store: store,
                                desktop: desktop,
                                coverNamespace: coverTransitionNamespace,
                                onExpand: {
                                    if let song = store.player.current {
                                        store.ensureLyricsLoaded(for: song)
                                        if desktop.stagePanel == "曲绘" {
                                            store.ensureSongArtLoaded(for: song)
                                        }
                                        withAnimation(reduceMotion ? nil : .spring(duration: 0.34, bounce: 0.05)) {
                                            desktop.showsStage = true
                                        }
                                    }
                                }
                            )
                        }
                    }
                    .padding(.trailing, panelOpen && wide ? 304 : 0)
                }
            }
        }
        .ignoresSafeArea()
    }

    private func pushRoute(_ route: MacDetailRoute) {
        pageFilter = ""
        detailStack.append(route)
    }

    private var browseColumn: some View {
        ZStack(alignment: .top) {
            contentBody
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            topBrowseBar
        }
        .background(YinqiTheme.canvas)
    }

    /// 极简隐形悬浮顶栏：让主页和详情页的流动氛围光直通顶边；仅在下钻详情时浮出单颗 `<` 玻璃返回圆钮，列表页按需显示筛选胶囊
    private var topBrowseBar: some View {
        let needsTopChrome = !detailStack.isEmpty || showsInlineFilter || store.isSyncingCatalog
        return ZStack(alignment: .top) {
            if needsTopChrome {
                LinearGradient(
                    stops: [
                        .init(color: YinqiTheme.canvas.opacity(0.92), location: 0.0),
                        .init(color: YinqiTheme.canvas.opacity(0.68), location: 0.62),
                        .init(color: YinqiTheme.canvas.opacity(0.0), location: 1.0)
                    ],
                    startPoint: .top,
                    endPoint: .bottom
                )
                .frame(height: 50)
                .allowsHitTesting(false)
            }

            HStack(spacing: 10) {
                if !detailStack.isEmpty {
                    Button {
                        detailStack.removeLast()
                    } label: {
                        Image(systemName: "chevron.left")
                            .font(.system(size: 12.5, weight: .semibold))
                            .foregroundStyle(YinqiTheme.primary.opacity(0.88))
                            .frame(width: 28, height: 28)
                            .background(.regularMaterial, in: Circle())
                            .overlay(Circle().strokeBorder(Color.primary.opacity(0.08), lineWidth: 0.5))
                            .contentShape(Circle())
                    }
                    .buttonStyle(.plain)
                    .help("返回 (Esc)")
                }

                Spacer()

                if store.isSyncingCatalog {
                    ProgressView().controlSize(.small)
                }

                if showsInlineFilter {
                    HStack(spacing: 6) {
                        Image(systemName: "magnifyingglass")
                            .font(.system(size: 11))
                            .foregroundStyle(.secondary)
                        TextField("筛选", text: $pageFilter)
                            .textFieldStyle(.plain)
                            .font(.system(size: 12))
                        if !pageFilter.isEmpty {
                            Button { pageFilter = "" } label: {
                                Image(systemName: "xmark.circle.fill")
                                    .font(.system(size: 11))
                                    .foregroundStyle(.tertiary)
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    .padding(.horizontal, 10)
                    .frame(width: 168, height: 28)
                    .background(.regularMaterial, in: Capsule())
                    .overlay(Capsule().strokeBorder(Color.primary.opacity(0.08), lineWidth: 0.5))
                }
            }
            .padding(.horizontal, 36)
            .padding(.top, 12)
            .frame(height: 44)
        }
    }

    private var showsInlineFilter: Bool {
        if currentDetail != nil { return true }
        switch selection {
        case .favorites, .recent, .albums, .artists, .allSongs, .downloads, .playlist:
            return true
        default:
            return false
        }
    }

    /// 根列表视图在进入详情页时保留在底层不卸载，返回瞬间还原精确滚动位置，不再弹回顶部。
    private var contentBody: some View {
        ZStack {
            rootSelectionContent
                .opacity(currentDetail == nil ? 1 : 0)
                .allowsHitTesting(currentDetail == nil)

            if let route = currentDetail {
                detailContent(for: route)
                    .background(YinqiTheme.canvas)
                    .id(route)
            }
        }
    }

    @ViewBuilder
    private func detailContent(for route: MacDetailRoute) -> some View {
        switch route {
        case .album(let id):
            MacAlbumDetailView(albumID: id, filter: pageFilter, store: store, onNavigate: pushRoute)
        case .artist(let id):
            MacArtistDetailView(artistID: id, filter: pageFilter, store: store, onNavigate: pushRoute)
        case .playlist(let id):
            MacPlaylistDetailView(
                playlistID: id,
                filter: pageFilter,
                store: store,
                onNavigate: pushRoute,
                onDeleted: { detailStack.removeLast() }
            )
        case .onlineArtist(let provider, let id, let name):
            MacOnlineArtistDetailView(
                provider: provider,
                onlineID: id,
                fallbackName: name,
                filter: pageFilter,
                store: store,
                onNavigate: pushRoute
            )
        case .onlineCollection(let kind, let id, let title, let provider):
            MacOnlineCollectionView(kind: kind, collectionID: id, title: title, provider: provider, store: store, onNavigate: pushRoute)
        }
    }

    @ViewBuilder
    private var rootSelectionContent: some View {
        switch selection {
        case .search:
            MacSearchView(query: $searchQuery, domain: $searchDomain, focusToken: desktop.searchFocusToken, store: store, searchState: searchState, onNavigate: pushRoute)
        case .listen:
            MacListenHomeView(store: store, onNavigate: pushRoute)
        case .discover:
            MacDiscoverView(store: store, onNavigate: pushRoute)
        case .favorites:
            MacSongListPage(title: "喜欢的歌曲", songs: filterSongs(store.favorites), store: store, playSource: "favorites", onNavigate: pushRoute)
        case .recent:
            let list = store.liveRecentPlayedSongs.isEmpty ? store.recentSongs : store.liveRecentPlayedSongs
            MacSongListPage(title: "最近常听", songs: filterSongs(list), store: store, playSource: "recent", onNavigate: pushRoute)
        case .albums:
            MacAlbumsGridPage(filter: pageFilter, store: store, onNavigate: pushRoute)
        case .artists:
            MacArtistsGridPage(filter: pageFilter, store: store, onNavigate: pushRoute)
        case .allSongs:
            let q = pageFilter.trimmingCharacters(in: .whitespacesAndNewlines)
            let shown = filterSongs(allLibrarySongs)
            MacSongListPage(
                title: "歌曲",
                songs: shown,
                store: store,
                playSource: "library",
                onNavigate: pushRoute,
                totalCount: q.isEmpty ? store.catalogCount : nil
            )
        case .gallery:
            MacArtGallery(store: store, onOpenArtStage: { imageID in
                desktop.openArtStage(store: store, initialImageID: imageID)
            })
        case .downloads:
            MacDownloadsView(filter: pageFilter, store: store, onNavigate: pushRoute)
        case .ingest:
            MacIngestJobsView(store: store, onNavigate: pushRoute)
        case .playlist(let id):
            MacPlaylistDetailView(
                playlistID: id,
                filter: pageFilter,
                store: store,
                onNavigate: pushRoute,
                onDeleted: {
                    detailStack = []
                    desktop.sidebarSelection = .listen
                }
            )
        }
    }

    private func filterSongs(_ songs: [Song]) -> [Song] {
        let q = pageFilter.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty else { return songs }
        return songs.filter {
            $0.title.localizedCaseInsensitiveContains(q)
                || $0.artist.localizedCaseInsensitiveContains(q)
                || $0.album.localizedCaseInsensitiveContains(q)
        }
    }
}

/// 轻量化极简侧栏：主页/发现/搜索 + 资料库核心项 + 曲绘画册 + 播放列表，底部固定收纳「已下载 / 入库任务 / 设置」，零跳动。
private struct MacMusicSidebar: View {
    @Bindable var store: YinqiStore
    @Bindable var shortcuts: MacShortcutStore
    @Binding var selection: MacSidebarItem
    let onEnterArtStage: () -> Void
    let onSelectSection: (MacSidebarItem) -> Void
    let onOpenSettings: () -> Void
    @State private var dropTargetPlaylistID: String? = nil

    /// 过滤系统自动生成的橙点 Mix / Artist Radio 歌单，保持侧栏极简
    private var userPlaylists: [Playlist] {
        store.allPlaylists.filter { pl in
            let name = pl.name.trimmingCharacters(in: .whitespacesAndNewlines)
            if name.hasPrefix("🟠") || name.hasPrefix("🟡") || name.hasPrefix("🔵") { return false }
            if name.lowercased().hasPrefix("artist radio") { return false }
            return true
        }
    }

    private var failedIngestCount: Int {
        store.ingestJobs.filter(\.isFailed).count
    }

    var body: some View {
        VStack(spacing: 0) {
            ScrollView {
                VStack(alignment: .leading, spacing: 2) {
                    // 一键进入箱庭式「画室舞台」（与曲库平级切换，不断播）
                    Button(action: onEnterArtStage) {
                        HStack(spacing: 9) {
                            Image(systemName: "photo.artframe")
                                .font(.system(size: 15, weight: .semibold))
                                .foregroundStyle(YinqiTheme.amber)
                                .frame(width: 22)
                            Text("画室舞台")
                                .font(.system(size: 13, weight: .semibold))
                                .foregroundStyle(YinqiTheme.primary)
                                .lineLimit(1)
                            Spacer(minLength: 0)
                            if store.currentSongArtActiveJobs > 0 {
                                Text("\(store.currentSongArtActiveJobs)")
                                    .font(.system(size: 10, weight: .bold).monospacedDigit())
                                    .foregroundStyle(YinqiTheme.onAmber)
                                    .padding(.horizontal, 6)
                                    .padding(.vertical, 1.5)
                                    .background(YinqiTheme.amber, in: Capsule())
                            } else {
                                Text("⌘L")
                                    .font(.system(size: 10.5, weight: .medium))
                                    .foregroundStyle(.tertiary)
                            }
                        }
                        .padding(.horizontal, 8)
                        .frame(height: 34)
                        .background(YinqiTheme.amber.opacity(0.11), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
                        .overlay(
                            RoundedRectangle(cornerRadius: 8, style: .continuous)
                                .strokeBorder(YinqiTheme.amber.opacity(0.24), lineWidth: 0.6)
                        )
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .help("一键进入满幅画室听歌与曲绘舞台 (⌘L)")
                    .padding(.bottom, 8)

                    entry("主页", icon: "house", item: .listen, shortcut: .navListen)
                    entry("发现", icon: "sparkles", item: .discover, shortcut: .navDiscover)
                    entry("搜索", icon: "magnifyingglass", item: .search, shortcut: .globalSearch)

                    Text("资料库")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(.secondary)
                        .padding(.horizontal, 8)
                        .padding(.top, 18)
                        .padding(.bottom, 4)

                    entry("最近常听", icon: "clock", item: .recent, shortcut: .navRecent)
                    entry("喜欢的歌曲", icon: "heart", item: .favorites, shortcut: .navFavorites)
                    entry("专辑", icon: "square.stack", item: .albums, shortcut: .navAlbums)
                    entry("艺人", icon: "music.mic", item: .artists, shortcut: .navArtists)
                    entry("歌曲", icon: "music.note", item: .allSongs, shortcut: .navAllSongs)

                    Rectangle()
                        .fill(YinqiTheme.hairline)
                        .frame(height: 0.5)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 10)

                    entry("曲绘画册", icon: "photo.on.rectangle.angled", item: .gallery, shortcut: .navGallery)

                    HStack(spacing: 6) {
                        Text("播放列表")
                            .font(.system(size: 11, weight: .semibold))
                            .foregroundStyle(.secondary)
                        Spacer()
                        Button {
                            MacPlaylistDialogs.createPlaylistWithSong(store: store)
                        } label: {
                            Image(systemName: "plus")
                                .font(.system(size: 10.5, weight: .semibold))
                                .foregroundStyle(.secondary)
                                .frame(width: 20, height: 20)
                                .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .help("新建歌单")
                    }
                    .padding(.horizontal, 8)
                    .padding(.top, 18)
                    .padding(.bottom, 4)

                    ForEach(userPlaylists) { playlist in
                        playlistEntry(playlist)
                    }
                }
                .padding(.horizontal, 12)
                .padding(.bottom, 16)
            }
            .scrollIndicators(.hidden)
            .padding(.top, 50)

            Divider().opacity(0.35)

            // 固定轻量工具条：已下载 + 入库任务（不再神出鬼没跳动，随时可查历史失败任务）
            HStack(spacing: 4) {
                footerUtilityButton(
                    title: "已下载",
                    icon: "arrow.down.circle",
                    badge: nil,
                    selected: selection == .downloads
                ) {
                    onSelectSection(.downloads)
                }

                footerUtilityButton(
                    title: "入库",
                    icon: "tray.and.arrow.down",
                    badge: store.activeIngestJobCount > 0
                        ? "\(store.activeIngestJobCount)"
                        : (failedIngestCount > 0 ? "!" : nil),
                    selected: selection == .ingest
                ) {
                    onSelectSection(.ingest)
                }
            }
            .padding(.horizontal, 10)
            .padding(.top, 8)
            .padding(.bottom, 4)

            Button(action: onOpenSettings) {
                HStack(spacing: 8) {
                    Image(systemName: "gearshape")
                        .font(.system(size: 12.5, weight: .medium))
                        .foregroundStyle(.secondary)
                    Text("设置")
                        .font(.system(size: 12.5, weight: .medium))
                        .foregroundStyle(.secondary)
                    Spacer()
                    if store.catalogCount > 0 {
                        Text("\(store.catalogCount)")
                            .font(.system(size: 11).monospacedDigit())
                            .foregroundStyle(.tertiary)
                    }
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 8)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .help("账号与设置 (⌘,)")
        }
    }

    private func footerUtilityButton(
        title: String,
        icon: String,
        badge: String?,
        selected: Bool,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            HStack(spacing: 5) {
                Image(systemName: icon)
                    .font(.system(size: 12, weight: selected ? .semibold : .regular))
                    .foregroundStyle(selected ? YinqiTheme.primary : .secondary)
                Text(title)
                    .font(.system(size: 11.5, weight: selected ? .semibold : .medium))
                    .foregroundStyle(selected ? YinqiTheme.primary : .secondary)
                    .lineLimit(1)
                if let badge {
                    Text(badge)
                        .font(.system(size: 9.5, weight: .bold).monospacedDigit())
                        .foregroundStyle(badge == "!" ? YinqiTheme.onAmber : YinqiTheme.primaryButtonFg)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 1)
                        .background(badge == "!" ? YinqiTheme.amber : YinqiTheme.primaryButtonBg, in: Capsule())
                }
            }
            .frame(maxWidth: .infinity)
            .frame(height: 28)
            .background(Color.primary.opacity(selected ? 0.09 : 0.035), in: RoundedRectangle(cornerRadius: 7, style: .continuous))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private func entry(_ title: String, icon: String, item: MacSidebarItem, shortcut: MacShortcutAction? = nil) -> some View {
        let selected = selection == item
        let hint = shortcut.map { shortcuts.hintSuffix(for: $0) } ?? ""
        return Button {
            onSelectSection(item)
        } label: {
            HStack(spacing: 9) {
                Image(systemName: icon)
                    .font(.system(size: 15, weight: selected ? .semibold : .regular))
                    .foregroundStyle(selected ? YinqiTheme.primary : .secondary)
                    .frame(width: 22)
                Text(title)
                    .font(.system(size: 13, weight: selected ? .semibold : .regular))
                    .foregroundStyle(selected ? YinqiTheme.primary : YinqiTheme.primary.opacity(0.86))
                    .lineLimit(1)
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 8)
            .frame(height: 33)
            .modifier(MacSidebarRowBackground(selected: selected))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help("\(title)\(hint)")
    }

    private func playlistEntry(_ playlist: Playlist) -> some View {
        let item = MacSidebarItem.playlist(playlist.id)
        let selected = selection == item
        let coverID = store.playlistCovers[playlist.id]
        let startsWithEmoji = playlist.name.unicodeScalars.first?.properties.isEmojiPresentation == true
        let canDrop = PlaylistWritePolicy.resolve(playlist).canReceiveSongs
        let isDropTargeted = dropTargetPlaylistID == playlist.id
        return Button {
            onSelectSection(item)
        } label: {
            HStack(spacing: 9) {
                if let coverID, !coverID.isEmpty {
                    CoverView(
                        coverID: coverID,
                        pipeline: store.library.imagePipeline,
                        http: store.library.http,
                        size: 24,
                        cornerRadius: 5,
                        requestPixelSize: 64
                    )
                } else if !startsWithEmoji {
                    Image(systemName: "music.note")
                        .font(.system(size: 12, weight: .light))
                        .foregroundStyle(.secondary)
                        .frame(width: 24, height: 24)
                        .background(Color.primary.opacity(0.055), in: RoundedRectangle(cornerRadius: 5, style: .continuous))
                }
                Text(playlist.name)
                    .font(.system(size: 13, weight: selected ? .semibold : .regular))
                    .foregroundStyle(.primary)
                    .lineLimit(1)
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 8)
            .frame(height: 36)
            .modifier(MacSidebarRowBackground(selected: selected, highlighted: isDropTargeted))
            .overlay(
                RoundedRectangle(cornerRadius: 7, style: .continuous)
                    .strokeBorder(isDropTargeted ? YinqiTheme.primary.opacity(0.45) : .clear, lineWidth: 1)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .dropDestination(for: String.self) { droppedIDs, _ in
            guard canDrop, let songID = droppedIDs.first else { return false }
            let targetSong = store.database.song(id: songID)
                ?? store.player.queue.songs.first(where: { $0.id == songID })
            guard let targetSong else { return false }
            Task { _ = await store.addSongToPlaylistAndNotify(targetSong, playlist: playlist) }
            return true
        } isTargeted: { targeted in
            if canDrop {
                dropTargetPlaylistID = targeted ? playlist.id : (dropTargetPlaylistID == playlist.id ? nil : dropTargetPlaylistID)
            }
        }
        .contextMenu {
            Button(store.isPinned(kind: .playlist, id: playlist.id) ? "取消固定" : "固定到首页") {
                store.togglePin(kind: .playlist, id: playlist.id, title: playlist.name, subtitle: "", coverID: playlist.coverArt)
            }
            let policy = PlaylistWritePolicy.resolve(playlist)
            if policy.canRenameOrDelete {
                Button("重命名歌单…") {
                    MacPlaylistDialogs.renamePlaylist(playlist, store: store)
                }
                Divider()
                Button("删除歌单…", role: .destructive) {
                    let count = store.database.playlistEntries(playlist.id).count
                    guard MacPlaylistDialogs.confirmDeletePlaylist(playlist, songCount: count) else { return }
                    Task {
                        if await store.deletePlaylist(playlist), selection == .playlist(playlist.id) {
                            selection = .listen
                        }
                    }
                }
            } else {
                Button(policy.systemNote ?? "这张歌单由系统维护") {}
                    .disabled(true)
            }
        }
    }
}

private struct MacSidebarRowBackground: ViewModifier {
    let selected: Bool
    var highlighted: Bool = false
    @State private var hovered = false

    func body(content: Content) -> some View {
        content
            .background(
                highlighted
                    ? Color.primary.opacity(0.14)
                    : Color.primary.opacity(selected ? 0.085 : (hovered ? 0.045 : 0)),
                in: RoundedRectangle(cornerRadius: 7, style: .continuous)
            )
            .onHover { hovered = $0 }
    }
}

/// 1:1 继承原版手绘细条进度条（2pt compact / 4pt 展开态，悬停柔顺变粗并浮出圆点，松手一次提交 seek）
struct MacPlaybackScrubber: View {
    @Bindable var store: YinqiStore
    var compact: Bool = false
    var lightOnDark: Bool = false

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var dragging = false
    @State private var preview: Double = 0
    @State private var hovered = false

    private var duration: Double { max(1, store.player.duration) }
    private var value: Double { min(duration, max(0, dragging ? preview : store.player.position)) }

    var body: some View {
        let trackBase = lightOnDark ? Color.white.opacity(0.18) : Color.primary.opacity(0.12)
        let coverTint = store.player.current != nil ? store.player.artworkPalette.softHeaderTint : YinqiTheme.primary
        let trackFill: Color = lightOnDark
            ? Color.white.opacity(dragging || hovered ? 0.94 : 0.66)
            : (compact ? coverTint.opacity(dragging || hovered ? 0.96 : 0.78) : Color.primary.opacity(dragging || hovered ? 0.80 : 0.46))
        let knobColor = lightOnDark ? Color.white : (compact ? coverTint : Color.primary)

        VStack(spacing: 2) {
            GeometryReader { geo in
                let width = max(1, geo.size.width)
                let fraction = value / duration
                let trackHeight: CGFloat = compact ? (dragging || hovered ? 3 : 2) : (dragging || hovered ? 6 : 4)
                let knobSize: CGFloat = compact ? 8 : 10
                ZStack(alignment: .leading) {
                    Capsule().fill(trackBase)
                        .frame(height: trackHeight)
                    Capsule().fill(trackFill)
                        .frame(width: max(0, width * fraction), height: trackHeight)
                    Circle().fill(knobColor)
                        .frame(width: knobSize, height: knobSize)
                        .offset(x: max(0, min(width - knobSize, width * fraction - knobSize / 2)))
                        .opacity(dragging || hovered ? 1 : 0)
                }
                .frame(height: compact ? 10 : 20)
                .contentShape(Rectangle())
                .gesture(
                    DragGesture(minimumDistance: 0)
                        .onChanged { gesture in
                            dragging = true
                            preview = min(duration, max(0, gesture.location.x / width * duration))
                        }
                        .onEnded { gesture in
                            let target = min(duration, max(0, gesture.location.x / width * duration))
                            store.player.seek(to: target)
                            dragging = false
                        }
                )
                .onHover { hovered = $0 }
            }
            .frame(height: compact ? 10 : 20)
            .background(MacNoWindowDragOverlay())
            .disabled(store.player.current == nil)

            if !compact {
                HStack {
                    Text(formatDuration(value))
                    Spacer()
                    if store.player.isBuffering || store.player.isLoading {
                        Text("正在缓冲")
                    }
                    Spacer()
                    Text("−" + formatDuration(max(0, duration - value)))
                }
                .font(.system(size: 11).monospacedDigit())
                .foregroundStyle(lightOnDark ? Color.white.opacity(0.55) : Color.secondary)
            }
        }
        .animation(reduceMotion ? nil : .easeOut(duration: 0.14), value: hovered)
        .onChange(of: store.player.current?.id) { _, _ in dragging = false }
    }
}

/// macOS 26 原生 Liquid Glass 底部悬浮岛 MiniPlayer（封面匹配几何飞跃 + 封面主色进度条）
struct MacMiniPlayerCapsule: View {
    @Bindable var store: YinqiStore
    @Bindable var desktop: MacDesktopController
    var coverNamespace: Namespace.ID? = nil
    let onExpand: () -> Void

    @State private var volume: Double = 1.0

    @ViewBuilder
    private func matchedCover(current: Song?) -> some View {
        let base = CoverView(
            coverID: current?.resolvedCoverID,
            pipeline: store.library.imagePipeline,
            http: store.library.http,
            size: 36,
            cornerRadius: 8
        )
        .shadow(color: YinqiTheme.coverShadow, radius: 4, y: 1)

        if let ns = coverNamespace, let song = current {
            base.matchedGeometryEffect(id: "yinqi-active-cover-\(song.id)", in: ns, isSource: !desktop.showsStage)
        } else {
            base
        }
    }

    var body: some View {
        let current = store.player.current

        HStack(spacing: 12) {
            HStack(spacing: 4) {
                MacCapsuleIconButton(systemName: "backward.fill", size: 13.5, help: "上一首 (⌘←)") {
                    store.player.previous()
                }

                MacCapsuleIconButton(
                    systemName: store.player.wantsPlayback ? "pause.fill" : "play.fill",
                    size: 17.5,
                    help: store.player.wantsPlayback ? "暂停 (空格)" : "播放 (空格)"
                ) {
                    store.player.toggle()
                }

                MacCapsuleIconButton(systemName: "forward.fill", size: 13.5, help: "下一首 (⌘→)") {
                    store.player.next()
                }
            }
            .disabled(current == nil)

            Button(action: onExpand) {
                matchedCover(current: current)
            }
            .buttonStyle(.plain)
            .disabled(current == nil)
            .help("展开正在播放 (⌘L)")

            VStack(alignment: .leading, spacing: 2) {
                Button(action: onExpand) {
                    VStack(alignment: .leading, spacing: 1) {
                        Text(current?.title ?? "Tone")
                            .font(.system(size: 12.5, weight: .semibold))
                            .foregroundStyle(current == nil ? .secondary : .primary)
                            .lineLimit(1)
                        if let current {
                            Text(current.artist)
                                .font(.system(size: 11))
                                .foregroundStyle(.secondary)
                                .lineLimit(1)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .disabled(current == nil)

                if current != nil {
                    MacPlaybackScrubber(store: store, compact: true)
                        .frame(height: 8)
                }
            }
            .frame(maxWidth: .infinity)

            HStack(spacing: 4) {
                if let current {
                    MacCapsuleIconButton(
                        systemName: "photo.artframe",
                        size: 13.5,
                        tint: YinqiTheme.amber,
                        help: "画室曲绘舞台 (⌘L)"
                    ) {
                        desktop.openArtStage(store: store)
                    }

                    MacCapsuleIconButton(
                        systemName: store.isStarred(current) ? "heart.fill" : "heart",
                        size: 13.5,
                        tint: store.isStarred(current) ? YinqiTheme.amber : .secondary,
                        help: store.isStarred(current) ? "取消喜欢" : "喜欢"
                    ) {
                        store.toggleFavorite(current)
                    }
                }

                MacCapsuleIconButton(
                    systemName: "quote.bubble",
                    size: 13.5,
                    active: desktop.browsePanel == "歌词",
                    help: "歌词侧栏\(desktop.shortcuts.hintSuffix(for: .musicLyrics))"
                ) {
                    if let song = store.player.current { store.ensureLyricsLoaded(for: song) }
                    desktop.toggleBrowsePanel("歌词")
                }

                MacCapsuleIconButton(
                    systemName: "list.bullet",
                    size: 13.5,
                    active: desktop.browsePanel == "队列",
                    help: "播放队列\(desktop.shortcuts.hintSuffix(for: .musicQueue))"
                ) {
                    desktop.toggleBrowsePanel("队列")
                }

                Button {
                    volume = Double(store.player.userVolume)
                    desktop.volumeOpen.toggle()
                } label: {
                    Image(systemName: store.player.userVolume <= 0.01 ? "speaker.slash.fill" : "speaker.wave.2.fill")
                        .font(.system(size: 13.5))
                        .foregroundStyle(.primary)
                        .frame(width: 28, height: 28)
                        .background(Color.primary.opacity(desktop.volumeOpen ? 0.10 : 0), in: Circle())
                        .contentShape(Circle())
                }
                .buttonStyle(.plain)
                .help("音量与输出设备（\(desktop.audioOutput.currentDevice?.name ?? "默认")）")
                .popover(isPresented: $desktop.volumeOpen) {
                    VStack(alignment: .leading, spacing: 10) {
                        Text("音量").font(.caption).foregroundStyle(.secondary)
                        Slider(value: $volume, in: 0...1)
                            .onChange(of: volume) { _, val in
                                store.player.setUserVolume(Float(val))
                            }
                        if !desktop.audioOutput.devices.isEmpty {
                            Divider()
                            Text("输出设备（仅 Tone）").font(.caption).foregroundStyle(.secondary)
                            Button {
                                desktop.audioOutput.selectSystemDefaultOutput()
                            } label: {
                                HStack(spacing: 6) {
                                    Image(systemName: "speaker.wave.2")
                                        .font(.system(size: 11))
                                        .foregroundStyle(desktop.audioOutput.isFollowingSystemDefault ? YinqiTheme.primary : .secondary)
                                        .frame(width: 16)
                                    Text("跟随系统默认")
                                        .font(.caption)
                                        .lineLimit(1)
                                    Spacer()
                                    if desktop.audioOutput.isFollowingSystemDefault {
                                        Image(systemName: "checkmark")
                                            .font(.system(size: 10, weight: .bold))
                                            .foregroundStyle(YinqiTheme.primary)
                                    }
                                }
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            ForEach(desktop.audioOutput.devices) { device in
                                let pinned = !desktop.audioOutput.isFollowingSystemDefault && desktop.audioOutput.isSelected(device)
                                Button {
                                    _ = desktop.audioOutput.selectOutputDevice(device.id)
                                } label: {
                                    HStack(spacing: 6) {
                                        Image(systemName: device.symbolName)
                                            .font(.system(size: 11))
                                            .foregroundStyle(pinned ? YinqiTheme.primary : .secondary)
                                            .frame(width: 16)
                                        Text(device.name)
                                            .font(.caption)
                                            .lineLimit(1)
                                        Spacer()
                                        if pinned {
                                            Image(systemName: "checkmark")
                                                .font(.system(size: 10, weight: .bold))
                                                .foregroundStyle(YinqiTheme.primary)
                                        }
                                    }
                                    .contentShape(Rectangle())
                                }
                                .buttonStyle(.plain)
                            }
                        }
                    }
                    .padding(16)
                    .frame(width: 220)
                }
            }
        }
        .padding(.horizontal, 14)
        .frame(height: 54)
        .frame(maxWidth: 720)
        .macLiquidGlass(in: Capsule())
        .shadow(color: YinqiTheme.coverShadow, radius: 14, y: 6)
        .padding(.horizontal, 36)
        .padding(.bottom, 16)
        .padding(.top, 6)
        .onAppear {
            volume = Double(store.player.userVolume)
        }
        .onChange(of: store.player.userVolume) { _, newVal in
            let next = Double(newVal)
            if abs(volume - next) > 0.005 {
                volume = next
            }
        }
    }
}

private struct MacCapsuleIconButton: View {
    let systemName: String
    var size: CGFloat = 14
    var tint: Color = .primary
    var active: Bool = false
    let help: String
    let action: () -> Void

    @State private var hovered = false

    var body: some View {
        Button(action: action) {
            Image(systemName: systemName)
                .font(.system(size: size))
                .foregroundStyle(tint)
                .frame(width: 28, height: 28)
                .background(Color.primary.opacity(active ? 0.11 : hovered ? 0.065 : 0), in: Circle())
                .contentShape(Circle())
        }
        .buttonStyle(.plain)
        .help(help)
        .onHover { hovered = $0 }
        .animation(.easeOut(duration: 0.12), value: hovered)
    }
}

/// 浏览态右侧 312pt 悬浮玻璃窄栏（歌词 / 队列随时同屏看 + 封面微光氛围底）
struct MacBrowseRightPanel: View {
    @Bindable var store: YinqiStore
    @Bindable var desktop: MacDesktopController
    let onNavigate: (MacDetailRoute) -> Void

    var body: some View {
        ZStack(alignment: .top) {
            if let coverID = store.player.current?.resolvedCoverID {
                MacAmbientHeaderWash(
                    coverID: coverID,
                    pipeline: store.library.imagePipeline,
                    http: store.library.http,
                    height: 240,
                    intensity: 0.72
                )
            }

            VStack(alignment: .leading, spacing: 0) {
                HStack {
                    Text(desktop.browsePanel == "队列" ? "队列" : "歌词")
                        .font(.system(size: 14, weight: .bold))
                    Spacer()
                    Button {
                        desktop.browsePanel = ""
                    } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 11, weight: .semibold))
                            .foregroundStyle(.secondary)
                            .frame(width: 24, height: 24)
                            .background(Color.primary.opacity(0.06), in: Circle())
                            .contentShape(Circle())
                    }
                    .buttonStyle(.plain)
                    .help("关闭")
                }
                .padding(.horizontal, 14)
                .frame(height: 44)

                if desktop.browsePanel == "队列" {
                    MacQueueListBody(store: store, onNavigate: onNavigate, onDark: false)
                } else {
                    MacCompactLyricsPane(store: store)
                }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

private struct MacCompactLyricsPane: View {
    @Bindable var store: YinqiStore
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var follow = true
    @State private var hoveredIdx: Int?

    private func lineOpacity(distance: Int, isHovered: Bool) -> Double {
        if isHovered { return 0.92 }
        switch distance {
        case 0: return 1.0
        case 1: return 0.56
        case 2: return 0.36
        case -1: return 0.44
        case -2: return 0.28
        default: return 0.20
        }
    }

    var body: some View {
        let song = store.player.current
        let items = (song != nil && store.currentLyricsSongID == song?.id) ? store.currentLyricItems : []

        if !items.isEmpty {
            TimelineView(.animation(minimumInterval: 1.0 / 12.0, paused: !store.player.wantsPlayback)) { timeline in
                let liveSec = store.player.interpolatedPosition(at: timeline.date)
                let activeIdx = LyricModel.activeIndex(in: items, atSeconds: liveSec, offsetSeconds: store.lyricOffsetSeconds)

                ScrollViewReader { proxy in
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 15) {
                            ForEach(Array(items.enumerated()), id: \.offset) { idx, item in
                                if case let .line(text, sub, isCredit, _, _) = item.kind, !isCredit {
                                    let isCurrent = idx == activeIdx
                                    let dist = activeIdx.map { idx - $0 } ?? 3
                                    let isHovered = hoveredIdx == idx
                                    let alpha = lineOpacity(distance: dist, isHovered: isHovered)
                                    Button {
                                        if let ms = item.startMS {
                                            store.player.seek(to: max(0, ms / 1000.0 - store.lyricOffsetSeconds))
                                            follow = true
                                        }
                                    } label: {
                                        VStack(alignment: .leading, spacing: 3) {
                                            if item.hasRuby {
                                                RubyLyricFlowView(
                                                    segments: item.rubySegments,
                                                    font: .system(size: isCurrent ? 16.5 : 14.5, weight: isCurrent ? .bold : .medium),
                                                    fontSize: isCurrent ? 16.5 : 14.5,
                                                    tracking: -0.15,
                                                    alignment: .leading,
                                                    color: Color.primary.opacity(alpha),
                                                    rubyColor: Color.primary.opacity(alpha * 0.68)
                                                )
                                            } else {
                                                Text(verbatim: text)
                                                    .font(.system(size: isCurrent ? 16.5 : 14.5, weight: isCurrent ? .bold : .medium))
                                                    .tracking(isCurrent ? -0.2 : -0.1)
                                                    .foregroundStyle(Color.primary.opacity(alpha))
                                                    .lineSpacing(2.5)
                                            }
                                            if store.showLyricTranslation, let sub, !sub.isEmpty {
                                                Text(verbatim: sub)
                                                    .font(.system(size: 12))
                                                    .foregroundStyle(Color.primary.opacity(isCurrent ? 0.68 : alpha * 0.62))
                                            }
                                        }
                                        .frame(maxWidth: .infinity, alignment: .leading)
                                        .scaleEffect(isCurrent ? 1.02 : (isHovered ? 1.0 : 0.97), anchor: .leading)
                                        .animation(reduceMotion ? nil : .easeOut(duration: 0.24), value: activeIdx)
                                    }
                                    .buttonStyle(.plain)
                                    .onHover { inside in
                                        hoveredIdx = inside ? idx : (hoveredIdx == idx ? nil : hoveredIdx)
                                    }
                                    .id(idx)
                                }
                            }
                        }
                        .padding(.horizontal, 18)
                        .padding(.vertical, 36)
                    }
                    .scrollIndicators(.hidden)
                    .mask(
                        LinearGradient(
                            stops: [
                                .init(color: .clear, location: 0.0),
                                .init(color: .black, location: 0.08),
                                .init(color: .black, location: 0.90),
                                .init(color: .clear, location: 1.0)
                            ],
                            startPoint: .top,
                            endPoint: .bottom
                        )
                    )
                    .onScrollPhaseChange { _, phase in
                        if phase == .interacting || phase == .tracking || phase == .decelerating { follow = false }
                    }
                    .onChange(of: activeIdx) { _, idx in
                        guard follow, let idx else { return }
                        withAnimation(reduceMotion ? nil : .smooth(duration: 0.42)) {
                            proxy.scrollTo(idx, anchor: .center)
                        }
                    }
                    .overlay(alignment: .bottom) {
                        if !follow {
                            Button {
                                follow = true
                                if let activeIdx {
                                    withAnimation(reduceMotion ? nil : .smooth(duration: 0.38)) {
                                        proxy.scrollTo(activeIdx, anchor: .center)
                                    }
                                }
                            } label: {
                                Label("回到当前句", systemImage: "arrow.uturn.backward")
                                    .font(.system(size: 11.5, weight: .semibold))
                                    .padding(.horizontal, 12)
                                    .frame(height: 28)
                            }
                            .buttonStyle(.plain)
                            .macLiquidGlass(in: Capsule(), interactive: true)
                            .padding(.bottom, 12)
                        }
                    }
                }
            }
        } else {
            Text(store.isLoadingLyrics ? "查找中…" : (song == nil ? "" : "暂无歌词"))
                .font(.callout)
                .foregroundStyle(.secondary)
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
                .padding(16)
        }
    }
}

struct MacQueueListBody: View {
    @Bindable var store: YinqiStore
    let onNavigate: (MacDetailRoute) -> Void
    let onDark: Bool
    @State private var tab: QueuePanelTab
    @State private var resolvedHistorySongs: [String: Song] = [:]

    init(store: YinqiStore, onNavigate: @escaping (MacDetailRoute) -> Void, onDark: Bool, initialTab: QueuePanelTab = .queue) {
        self.store = store
        self.onNavigate = onNavigate
        self.onDark = onDark
        _tab = State(initialValue: initialTab)
    }

    enum QueuePanelTab: String, CaseIterable {
        case queue = "队列"
        case history = "最近播放"
    }

    var body: some View {
        let songs = store.player.queue.songs
        let curIdx = store.player.queue.index
        let upcoming: [Int] = curIdx + 1 < songs.count ? Array((curIdx + 1)..<songs.count) : []

        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                Picker("", selection: $tab) {
                    ForEach(QueuePanelTab.allCases, id: \.self) { t in
                        Text(t.rawValue).tag(t)
                    }
                }
                .pickerStyle(.segmented)
                .frame(width: 126)

                Spacer(minLength: 4)

                if tab == .queue {
                    if !songs.isEmpty {
                        Button { saveQueueAsPlaylist(songs: songs) } label: {
                            Image(systemName: "text.badge.plus")
                                .font(.system(size: 12, weight: .medium))
                                .foregroundStyle(onDark ? .white.opacity(0.76) : .secondary)
                                .frame(width: 26, height: 26)
                                .background(onDark ? Color.white.opacity(0.08) : Color.primary.opacity(0.05), in: Circle())
                        }
                        .buttonStyle(.plain)
                        .help("存为歌单")
                    }
                    if !upcoming.isEmpty {
                        Button { store.player.clearUpcomingQueue() } label: {
                            Image(systemName: "trash")
                                .font(.system(size: 11.5, weight: .medium))
                                .foregroundStyle(onDark ? .white.opacity(0.76) : .secondary)
                                .frame(width: 26, height: 26)
                                .background(onDark ? Color.white.opacity(0.08) : Color.primary.opacity(0.05), in: Circle())
                        }
                        .buttonStyle(.plain)
                        .help("清空后续待播")
                    }
                }
            }
            .padding(.horizontal, 14)
            .padding(.top, 2)

            if tab == .history {
                historyBody
            } else {
            HStack(spacing: 8) {
                if let radio = store.player.activeRadioTitle, !radio.isEmpty {
                    Text("电台 · \(radio)")
                        .font(.caption.weight(.medium))
                        .foregroundStyle(onDark ? .white.opacity(0.84) : YinqiTheme.primary)
                        .lineLimit(1)
                } else {
                    Text("\(songs.count) 首")
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(onDark ? .white.opacity(0.58) : .secondary)
                }
                Spacer(minLength: 4)
                if store.player.preservedQueueSnapshot != nil {
                    Button("恢复之前队列") { store.player.restorePreservedQueue() }
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(onDark ? .white : YinqiTheme.primary)
                        .padding(.horizontal, 9)
                        .frame(height: 22)
                        .background(onDark ? Color.white.opacity(0.14) : YinqiTheme.buttonSoft, in: Capsule())
                        .buttonStyle(.plain)
                        .help("回到进入电台前的那份队列，带当时的进度")
                }
            }
            .padding(.horizontal, 14)

            if songs.isEmpty {
                Text("播放队列为空")
                    .font(.callout)
                    .foregroundStyle(onDark ? .white.opacity(0.5) : .secondary)
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .center)
            } else {
                ScrollViewReader { proxy in
                    List {
                        let history: [Int] = curIdx > 0 ? Array(max(0, curIdx - 20)..<curIdx) : []
                        if !history.isEmpty {
                            Section {
                                ForEach(history, id: \.self) { idx in
                                    queueEntryRow(song: songs[idx], index: idx, isCurrent: false, isPlayed: true)
                                        .listRowBackground(Color.clear)
                                }
                            } header: {
                                Text("已播")
                                    .font(.caption2)
                                    .foregroundStyle(onDark ? .white.opacity(0.45) : Color.secondary.opacity(0.8))
                            }
                        }
                        if let current = store.player.current {
                            queueEntryRow(song: current, index: curIdx, isCurrent: true)
                                .listRowBackground(onDark ? Color.white.opacity(0.09) : Color.primary.opacity(0.06))
                                .id("queue-current")
                        }
                        ForEach(upcoming, id: \.self) { idx in
                            queueEntryRow(song: songs[idx], index: idx, isCurrent: false)
                                .listRowBackground(Color.clear)
                        }
                        .onMove { offsets, destination in
                            let base = curIdx + 1
                            let shifted = IndexSet(offsets.map { $0 + base })
                            store.player.moveQueueItem(from: shifted, to: destination + base)
                        }
                    }
                    .listStyle(.plain)
                    .scrollContentBackground(.hidden)
                    .safeAreaInset(edge: .bottom) {
                        HStack {
                            Spacer()
                            Button {
                                withAnimation(.easeOut(duration: 0.25)) {
                                    proxy.scrollTo("queue-current", anchor: .center)
                                }
                            } label: {
                                Image(systemName: "scope")
                                    .font(.system(size: 11, weight: .semibold))
                                    .foregroundStyle(onDark ? .white.opacity(0.75) : .secondary)
                                    .frame(width: 26, height: 26)
                                    .background(onDark ? Color.white.opacity(0.14) : Color.primary.opacity(0.07), in: .circle)
                            }
                            .buttonStyle(.plain)
                            .help("定位到正在播放")
                            .padding(8)
                        }
                    }
                }
            }
            }
        }
    }

    /// 最近播放：跨会话听歌足迹，点按回到那首歌（批量异步预取 SQLite 曲目元数据，避免在 body 中逐行同步查询）。
    private var historyBody: some View {
        let entries = Array(store.historyEntries.prefix(60))
        let historyIDs = entries.map(\.songID)
        return Group {
            if entries.isEmpty {
                Text("还没有播放记录")
                    .font(.callout)
                    .foregroundStyle(onDark ? .white.opacity(0.5) : .secondary)
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .center)
            } else {
                List {
                    ForEach(entries) { entry in
                        historyRow(entry)
                            .listRowBackground(Color.clear)
                    }
                }
                .listStyle(.plain)
                .scrollContentBackground(.hidden)
            }
        }
        .task(id: "\(historyIDs.joined(separator: ","))|\(store.catalogRevision)") {
            guard !historyIDs.isEmpty else {
                resolvedHistorySongs = [:]
                return
            }
            resolvedHistorySongs = await store.database.songsAsync(ids: historyIDs)
        }
    }

    private func historyRow(_ entry: HistoryEntry) -> some View {
        let targetSong: Song = resolvedHistorySongs[entry.songID] ?? Song(
            id: entry.songID, title: entry.title, artist: entry.artist, album: entry.album,
            duration: entry.duration, suffix: nil, bitRate: nil, coverArt: entry.resolvedCoverID,
            artistId: nil, albumId: entry.albumId, track: nil, year: nil, starred: false, size: nil, playCount: nil
        )
        return Button {
            if let existingIdx = store.player.queue.songs.firstIndex(where: { $0.id == entry.songID }) {
                store.player.jumpToQueueIndex(existingIdx)
                return
            }
            if store.player.queue.songs.isEmpty {
                store.player.replaceQueue([targetSong], at: 0, playSource: "library")
            } else {
                store.player.playNext(targetSong, playSource: "library")
                store.player.jumpToQueueIndex(min(store.player.queue.index + 1, store.player.queue.songs.count - 1))
            }
        } label: {
            HStack(spacing: 10) {
                CoverView(
                    coverID: entry.resolvedCoverID,
                    pipeline: store.library.imagePipeline,
                    http: store.library.http,
                    size: 32,
                    cornerRadius: 6
                )
                VStack(alignment: .leading, spacing: 2) {
                    Text(entry.title)
                        .font(.system(size: 12.5, weight: .medium))
                        .foregroundStyle(onDark ? .white : .primary)
                        .lineLimit(1)
                    Text(entry.artist)
                        .font(.caption)
                        .foregroundStyle(onDark ? .white.opacity(0.55) : .secondary)
                        .lineLimit(1)
                }
                Spacer()
                if let rel = HistoryTime.relativeTimeLabel(entry.at) {
                    Text(rel)
                        .font(.caption2.monospacedDigit())
                        .foregroundStyle(onDark ? .white.opacity(0.4) : Color.secondary.opacity(0.75))
                }
            }
            .contentShape(.rect)
        }
        .buttonStyle(.plain)
        .contextMenu {
            MacSongContextMenuItems(
                song: targetSong,
                store: store,
                playSource: "history",
                onPlay: {
                    if store.player.queue.songs.isEmpty {
                        store.player.replaceQueue([targetSong], at: 0, playSource: "history")
                    } else {
                        store.player.playNext(targetSong, playSource: "history")
                        store.player.jumpToQueueIndex(min(store.player.queue.index + 1, store.player.queue.songs.count - 1))
                    }
                },
                onNavigate: onNavigate
            )
        }
    }

    /// 队列存为歌单：与服务端一致按首次出现顺序自动去重，在线曲目走入库等待链。
    private func saveQueueAsPlaylist(songs: [Song]) {
        let plan = PlaylistCreatePlan.make(from: songs)
        guard let name = MacPlaylistDialogs.playlistNamePrompt(
            title: "队列存为歌单",
            message: plan.savePromptMessage(),
            initial: "队列 \(Date().formatted(.dateTime.month().day()))",
            confirm: "保存"
        ), !name.isEmpty else { return }
        Task {
            switch await store.createPlaylistDetailed(name: name, songs: songs) {
            case .created(let report):
                store.showToast(report.feedbackMessage())
                NotificationCenter.default.post(name: .yinqiOpenPlaylist, object: nil, userInfo: ["playlistID": report.playlist.id])
            case .failed(let error):
                store.showToast(error)
            }
        }
    }

    private func queueEntryRow(song: Song, index: Int, isCurrent: Bool, isPlayed: Bool = false) -> some View {
        Button {
            if !isCurrent { store.player.jumpToQueueIndex(index) }
        } label: {
            HStack(spacing: 10) {
                CoverView(
                    coverID: song.resolvedCoverID,
                    pipeline: store.library.imagePipeline,
                    http: store.library.http,
                    size: 32,
                    cornerRadius: 6
                )
                .opacity(isPlayed ? 0.55 : 1)
                VStack(alignment: .leading, spacing: 2) {
                    Text(song.title)
                        .font(.system(size: 12.5, weight: isCurrent ? .bold : .medium))
                        .foregroundStyle(onDark ? .white.opacity(isPlayed ? 0.48 : 1) : YinqiTheme.primary.opacity(isPlayed ? 0.52 : 1))
                        .lineLimit(1)
                    Text(song.artist)
                        .font(.caption)
                        .foregroundStyle(onDark ? .white.opacity(isPlayed ? 0.4 : 0.60) : .secondary.opacity(isPlayed ? 0.7 : 1))
                        .lineLimit(1)
                }
                Spacer(minLength: 4)
                if isCurrent {
                    Image(systemName: store.player.wantsPlayback ? "waveform" : "pause.fill")
                        .font(.system(size: 11))
                        .foregroundStyle(onDark ? .white.opacity(0.65) : .secondary)
                } else {
                    Button { store.player.removeQueueItem(at: index) } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 10))
                            .foregroundStyle(onDark ? Color.white.opacity(0.42) : YinqiTheme.tertiary)
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.vertical, 3)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .contextMenu {
            let isStarred = store.isStarred(song)
            let moment = store.momentKind(for: song)
            if !isCurrent {
                Button("立即播放") { store.player.jumpToQueueIndex(index) }
                Button("从队列移除", role: .destructive) { store.player.removeQueueItem(at: index) }
                Divider()
            }
            Button(isStarred ? "取消喜欢" : "喜欢") { store.toggleFavorite(song) }
            Button("从这首起相似电台") { store.playSimilar(to: song) }
            Button(moment == .more ? "取消还想继续听" : "还想继续听") {
                store.setSongMoment(song, kind: moment == .more ? .off : .more)
            }
            Button(moment == .cool ? "取消暂时听腻" : "暂时听腻了") {
                store.setSongMoment(song, kind: moment == .cool ? .off : .cool)
            }
            Divider()
            Menu("加入歌单") {
                MacAddToPlaylistMenuItems(song: song, store: store)
            }
            Button("歌曲记忆与百科") {
                NotificationCenter.default.post(name: .yinqiShowSongMemory, object: nil, userInfo: ["song": song])
            }
            if let albumID = song.albumId, !albumID.isEmpty, !song.isOnline {
                Button("前往专辑") { onNavigate(.album(id: albumID)) }
            } else if let onlineAlbumID = song.onlineAlbumId, !onlineAlbumID.isEmpty,
                      let prov = song.provider, !prov.isEmpty {
                let kind = prov.lowercased() == "youtube" ? "ytm-album" : "album"
                Button("前往在线专辑") {
                    onNavigate(.onlineCollection(kind: kind, id: onlineAlbumID, title: song.album, provider: prov))
                }
            }
            if let artistID = song.artistId, !artistID.isEmpty, !song.isOnline {
                Button("前往艺人") { onNavigate(.artist(id: artistID)) }
            } else if !song.artist.isEmpty {
                Button("前往艺人") { macLookupArtist(named: song.artist, store: store, onNavigate: onNavigate) }
            }
            Divider()
            Button("以后少放这首", role: .destructive) { store.avoidSong(song) }
        }
    }
}

private struct MacGlobalHandoffPill: View {
    let handoff: HandoffPayload
    @Bindable var store: YinqiStore

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: handoff.deviceIcon)
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(YinqiTheme.primary)

            VStack(alignment: .leading, spacing: 1) {
                Text("继续听 \(handoff.deviceLabel) · \(handoff.resolvedTitle)")
                    .font(.system(size: 12.5, weight: .semibold))
                    .foregroundStyle(.primary)
                    .lineLimit(1)
                Text("\(handoff.resolvedArtist) · \(formatDuration(handoff.effectivePosition()))")
                    .font(.caption2.monospacedDigit())
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            }

            Button("无缝接力") {
                store.acceptRemoteHandoff()
            }
            .font(.caption.weight(.semibold))
            .foregroundStyle(YinqiTheme.primaryButtonFg)
            .padding(.horizontal, 10)
            .padding(.vertical, 5)
            .background(YinqiTheme.primaryButtonBg, in: Capsule())
            .buttonStyle(.plain)

            Button {
                store.dismissRemoteHandoff()
            } label: {
                Image(systemName: "xmark")
                    .font(.system(size: 10, weight: .bold))
                    .foregroundStyle(.secondary)
                    .padding(4)
            }
            .buttonStyle(.plain)
            .help("忽略此次接力")
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 8)
        .background(.regularMaterial, in: Capsule())
        .overlay(Capsule().strokeBorder(Color.primary.opacity(0.09), lineWidth: 0.5))
        .shadow(color: YinqiTheme.coverShadow, radius: 12, y: 4)
    }
}

private struct MacToastBanner: View {
    let toast: UndoToast

    var body: some View {
        HStack(spacing: 12) {
            Text(toast.message)
                .font(.callout)
                .lineLimit(2)
            if let undoTitle = toast.undoTitle, let action = toast.undoAction {
                Button(undoTitle, action: action)
                    .font(.callout.weight(.semibold))
                    .foregroundStyle(YinqiTheme.primary)
                    .buttonStyle(.plain)
            }
        }
        .padding(.horizontal, 18)
        .padding(.vertical, 10)
        .macLiquidGlass(in: Capsule())
        .shadow(color: YinqiTheme.coverShadow, radius: 12, y: 4)
    }
}
