import SwiftUI

private struct CoverZoomNamespaceKey: EnvironmentKey {
    static let defaultValue: Namespace.ID? = nil
}

extension EnvironmentValues {
    var coverZoomNamespace: Namespace.ID? {
        get { self[CoverZoomNamespaceKey.self] }
        set { self[CoverZoomNamespaceKey.self] = newValue }
    }
}

struct RootView: View {
    @Bindable var store: YinqiStore
    /// Local @State tracks NowPlaying full-screen presentation cleanly without zoom-gesture conflicts.
    @State private var isPlayerPresented = false
    @State private var tunedMood: String?

    private var hasCurrentSong: Bool { store.player.current != nil }

    private var tabSelection: Binding<AppTab> {
        Binding(
            get: { store.router.selectedTab },
            set: { store.router.selectTab($0) }
        )
    }

    var body: some View {
        @Bindable var router = store.router
        ZStack(alignment: .top) {
            TabView(selection: tabSelection) {
                Tab(AppTab.listen.title, systemImage: AppTab.listen.icon, value: AppTab.listen) {
                    TabNavigationStack(tab: .listen, store: store) { ListenView(store: store) }
                }
                Tab(AppTab.discover.title, systemImage: AppTab.discover.icon, value: AppTab.discover) {
                    TabNavigationStack(tab: .discover, store: store) { DiscoverView(store: store) }
                }
                Tab(AppTab.library.title, systemImage: AppTab.library.icon, value: AppTab.library) {
                    TabNavigationStack(tab: .library, store: store) { LibraryView(store: store) }
                }
                Tab(AppTab.search.title, systemImage: AppTab.search.icon, value: AppTab.search, role: .search) {
                    TabNavigationStack(tab: .search, store: store) { SearchView(store: store) }
                }
            }
            .tabViewStyle(.sidebarAdaptable)
            .tabBarMinimizeBehavior(hasCurrentSong ? .onScrollDown : .never)
            .tabViewBottomAccessory {
                if let song = store.player.current {
                    MiniPlayerAccessory(song: song, store: store) {
                        isPlayerPresented = true
                    }
                }
            }

            if !isPlayerPresented, let toast = store.toast {
                ToastBannerView(toast: toast, store: store)
                    .transition(.move(edge: .top).combined(with: .opacity))
                    .zIndex(20)
            } else if !isPlayerPresented, let handoff = store.remoteHandoff, let song = handoff.song {
                GlobalHandoffPill(handoff: handoff, song: song, store: store)
                    .transition(.move(edge: .top).combined(with: .opacity))
                    .zIndex(19)
            }
        }
        .animation(.easeOut(duration: 0.2), value: store.toast?.id)
        .animation(.easeOut(duration: 0.2), value: store.remoteHandoff?.song?.id)
        .fullScreenCover(isPresented: $isPlayerPresented) {
            NowPlayingView(store: store) {
                isPlayerPresented = false
            }
            .presentationBackground(.clear)
            .tint(YinqiTheme.amberOnDark)
        }
        .onChange(of: store.isPlayerPopupOpen) { _, open in
            if isPlayerPresented != open { isPlayerPresented = open }
        }
        .onChange(of: isPlayerPresented) { _, presented in
            if store.isPlayerPopupOpen != presented { store.isPlayerPopupOpen = presented }
        }
        .sheet(isPresented: $router.showsMoodSheet, onDismiss: {
            if let tunedMood {
                store.isPlayerPopupOpen = true
                store.showToast("已为你调出「\(tunedMood)」")
                self.tunedMood = nil
            }
        }) {
            MoodRadioSheet(store: store) { tunedMood = $0 }
        }
        #if DEBUG
        .sheet(isPresented: $store.showsProbe) {
            ProbeView(probe: store.probe)
        }
        #endif
        .sheet(item: Binding(
            get: { isPlayerPresented ? nil : store.infoSong },
            set: { if !isPlayerPresented { store.infoSong = $0 } }
        )) { song in
            SongInfoSheet(song: song, store: store)
        }
        .sheet(item: Binding(
            get: { isPlayerPresented ? nil : store.addToPlaylistSong },
            set: { if !isPlayerPresented { store.addToPlaylistSong = $0 } }
        )) { song in
            AddToPlaylistSheet(song: song, store: store)
        }
        .onOpenURL { url in
            guard url.scheme == "yinqi" else { return }
            if url.host == "nowplaying" {
                if url.query?.contains("lyrics") == true {
                    store.openPlayerInLyricsMode = true
                }
                isPlayerPresented = true
            }
        }
    }

}

private struct TabNavigationStack<Root: View>: View {
    let tab: AppTab
    @Bindable var store: YinqiStore
    @ViewBuilder let root: () -> Root
    @Namespace private var tabZoomNamespace

    var body: some View {
        NavigationStack(
            path: Binding(
                get: { store.router.path(for: tab) },
                set: { store.router.setPath($0, for: tab) }
            )
        ) {
            root()
                .containerBackground(YinqiTheme.canvas, for: .navigation)
                .navigationDestination(for: AppRoute.self) { route in
                    destinationView(route)
                }
        }
        .environment(\.coverZoomNamespace, tabZoomNamespace)
    }

    @ViewBuilder
    private func destinationView(_ route: AppRoute) -> some View {
        let base = rawDestinationView(route).containerBackground(YinqiTheme.canvas, for: .navigation)
        if let zoomID = store.router.zoomSourceID(for: route, in: tab) {
            base.navigationTransition(.zoom(sourceID: zoomID, in: tabZoomNamespace))
        } else {
            base
        }
    }

    @ViewBuilder
    private func rawDestinationView(_ route: AppRoute) -> some View {
        switch route {
        case .album(let id):
            CollectionPage(kind: .album(id: id), store: store)
        case .playlist(let id):
            CollectionPage(kind: .playlist(id: id), store: store)
        case .artist(let id):
            ArtistDetailView(artistID: id, store: store)
        case .onlineArtist(let provider, let id, let name):
            ArtistDetailView(artistID: nil, onlineProvider: provider, onlineArtistID: id, fallbackName: name, store: store)
        case .onlineCollection(let kind, let id, let title, let provider):
            OnlineCollectionView(kind: kind, id: id, title: title, provider: provider, store: store)
        case .favorites:
            FavoritesView(store: store)
        case .allSongs:
            AllSongsView(store: store)
        case .albumsList:
            AlbumsListView(store: store)
        case .artistsList:
            ArtistsListView(store: store)
        case .playlistsList:
            PlaylistsListView(store: store)
        case .history, .replay:
            ReplayView(store: store)
        case .songArtGallery:
            SongArtGalleryView(store: store)
        case .ingestQueue:
            IngestQueueView(store: store)
        case .broughtSongs:
            BroughtSongsView(store: store)
        case .downloads:
            DownloadsView(store: store)
        case .settings:
            SettingsView(store: store)
        }
    }
}

/// Shared floating toast pill rendered over both RootView and NowPlayingView so player actions always show feedback.
struct ToastBannerView: View {
    let toast: UndoToast
    let store: YinqiStore
    var darkSurface: Bool = false

    var body: some View {
        HStack(spacing: 12) {
            Text(toast.message)
                .font(.subheadline.weight(.medium))
                .foregroundStyle(darkSurface ? .white : YinqiTheme.primary)
                .lineLimit(2)
            if let undoTitle = toast.undoTitle, let undo = toast.undoAction {
                Button(undoTitle) {
                    undo()
                    store.toast = nil
                }
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(darkSurface ? YinqiTheme.amberOnDark : YinqiTheme.amber)
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 10)
        .modifier(ToastCapsuleSurface(darkSurface: darkSurface))
        .shadow(color: YinqiTheme.coverShadow, radius: 10, y: 4)
        .padding(.horizontal, 20)
        .padding(.top, 8)
    }
}

private struct ToastCapsuleSurface: ViewModifier {
    let darkSurface: Bool

    func body(content: Content) -> some View {
        if darkSurface {
            content
                .background(Color(red: 28 / 255, green: 27 / 255, blue: 25 / 255).opacity(0.92), in: .capsule)
                .overlay(Capsule().strokeBorder(.white.opacity(0.16), lineWidth: 0.5))
        } else {
            content
                .glassEffect(.regular, in: .capsule)
        }
    }
}

/// Native iOS 26/27 Apple Music-style bottom accessory bar (adapts cleanly between expanded and inline collapsed modes).
private struct MiniPlayerAccessory: View {
    let song: Song
    let store: YinqiStore
    let onExpand: () -> Void

    @Environment(\.tabViewBottomAccessoryPlacement) private var placement
    @State private var haptic = 0
    @State private var swipeOffsetX: CGFloat = 0
    @State private var isSwipingHorizontally = false

    private var isInline: Bool { placement == .inline }
    private var player: MusicPlayer { store.player }

    var body: some View {
        HStack(spacing: 10) {
            Button {
                guard !isSwipingHorizontally else { return }
                onExpand()
            } label: {
                HStack(spacing: 10) {
                    CoverView(
                        coverID: song.resolvedCoverID,
                        pipeline: store.library.imagePipeline,
                        http: store.library.http,
                        size: isInline ? 30 : 36,
                        cornerRadius: isInline ? 6 : 8,
                        requestPixelSize: 140
                    )
                    .shadow(color: YinqiTheme.coverShadow, radius: 3, y: 1)
                    VStack(alignment: .leading, spacing: 1) {
                        Text(song.title)
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(YinqiTheme.primary)
                            .lineLimit(1)
                        if !isInline {
                            Text(player.failure != nil ? "播放失败" : song.artist)
                                .font(.caption)
                                .foregroundStyle(YinqiTheme.secondary)
                                .lineLimit(1)
                        }
                    }
                    Spacer(minLength: 4)
                }
                .offset(x: swipeOffsetX)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("打开正在播放：\(song.title)")

            Button {
                haptic += 1
                player.toggle()
            } label: {
                Image(systemName: player.wantsPlayback ? "pause.fill" : "play.fill")
                    .font(.system(size: 16, weight: .semibold))
                    .foregroundStyle(YinqiTheme.primary)
                    .frame(width: 40, height: 44)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel(player.wantsPlayback ? "暂停" : "播放")

            if !isInline {
                Button {
                    haptic += 1
                    player.next()
                } label: {
                    Image(systemName: "forward.fill")
                        .font(.system(size: 16, weight: .semibold))
                        .foregroundStyle(YinqiTheme.primary.opacity(player.queue.next == nil && player.repeatMode != .all ? 0.30 : 0.88))
                        .frame(width: 40, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .disabled(player.queue.next == nil && player.repeatMode != .all)
                .accessibilityLabel("下一首")
            }
        }
        .padding(.horizontal, 14)
        .overlay(alignment: .bottom) {
            if !isInline {
                MiniPlayerProgressLine(player: player)
                    .padding(.horizontal, 22)
                    .padding(.bottom, 1)
            }
        }
        .simultaneousGesture(
            DragGesture(minimumDistance: 20)
                .onChanged { value in
                    guard abs(value.translation.width) > abs(value.translation.height) * 1.4 else { return }
                    isSwipingHorizontally = true
                    swipeOffsetX = max(-22, min(22, value.translation.width * 0.28))
                }
                .onEnded { value in
                    let dx = value.translation.width
                    let dy = value.translation.height
                    withAnimation(.easeOut(duration: 0.16)) { swipeOffsetX = 0 }
                    if isSwipingHorizontally {
                        Task { @MainActor in
                            try? await Task.sleep(for: .milliseconds(120))
                            isSwipingHorizontally = false
                        }
                    }
                    guard abs(dx) > 48, abs(dx) > abs(dy) * 1.4 else { return }
                    if dx < 0 {
                        if player.queue.next != nil || player.repeatMode == .all {
                            haptic += 1
                            player.next()
                        }
                    } else {
                        let canStepBack = player.position > 3 || player.queue.previous != nil || player.repeatMode == .all
                        if canStepBack {
                            haptic += 1
                            player.previous()
                        }
                    }
                }
        )
        .sensoryFeedback(.impact(weight: .light), trigger: haptic)
    }
}

/// Isolated subview observing playback progress so the surrounding TabView never re-renders on every tick.
private struct MiniPlayerProgressLine: View {
    let player: MusicPlayer

    var body: some View {
        let ratio = player.duration > 0 ? min(1, max(0, player.position / player.duration)) : 0
        GeometryReader { geo in
            ZStack(alignment: .leading) {
                Capsule()
                    .fill(YinqiTheme.hairline.opacity(0.6))
                if ratio > 0 {
                    Capsule()
                        .fill(YinqiTheme.primary.opacity(0.60))
                        .frame(width: max(2, geo.size.width * ratio))
                }
            }
        }
        .frame(height: 1.5)
        .allowsHitTesting(false)
        .accessibilityHidden(true)
    }
}

private struct GlobalHandoffPill: View {
    let handoff: HandoffPayload
    let song: Song
    let store: YinqiStore

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: handoff.status == "playing" ? "waveform" : "desktopcomputer")
                .font(.caption.weight(.semibold))
                .foregroundStyle(YinqiTheme.amber)

            Button {
                store.acceptRemoteHandoff()
            } label: {
                VStack(alignment: .leading, spacing: 1) {
                    Text("从「\(handoff.device)」接着听")
                        .font(.caption2.weight(.medium))
                        .foregroundStyle(YinqiTheme.secondary)
                        .lineLimit(1)
                    Text("\(song.title) · \(song.artist)")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(YinqiTheme.primary)
                        .lineLimit(1)
                }
            }
            .buttonStyle(.plain)

            Button {
                store.acceptRemoteHandoff()
            } label: {
                Text("接着听")
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(YinqiTheme.primaryButtonFg)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 5)
                    .background(YinqiTheme.primaryButtonBg, in: .capsule)
            }
            .buttonStyle(.plain)

            Button {
                store.dismissRemoteHandoff()
            } label: {
                Image(systemName: "xmark")
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(YinqiTheme.tertiary)
                    .frame(width: 24, height: 24)
            }
            .buttonStyle(.plain)
            .accessibilityLabel("忽略接力提示")
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
        .glassEffect(.regular.interactive(), in: .capsule)
        .padding(.horizontal, 16)
        .padding(.top, 8)
    }
}
