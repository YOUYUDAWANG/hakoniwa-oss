import NukeUI
import SwiftUI

struct LibraryView: View {
    @Bindable var store: YinqiStore
    @Environment(\.coverZoomNamespace) private var zoomNamespace
    @State private var showAvoidListSheet = false

    var body: some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 0) {
                    Color.clear
                        .frame(height: 1)
                        .id("library-top")

                    // 王牌资产「曲绘画册」推上 C 位：三联预览大横幅 + 畸形待审角标
                    songArtGalleryHeroCard
                        .padding(.top, 4)
                        .padding(.bottom, 16)

                    // 核心分类精简至 5 行，低频工具（全部歌曲/听歌档案/入库队列）收进右上角菜单
                    categoryRow(icon: "heart", title: "喜欢的歌", count: store.favorites.count) {
                        store.router.push(.favorites)
                    }
                    hairline
                    categoryRow(icon: "music.note.list", title: "歌单", count: store.allPlaylists.count) {
                        store.router.push(.playlistsList)
                    }
                    hairline
                    categoryRow(icon: "square.stack", title: "专辑", count: store.allAlbums.count) {
                        store.router.push(.albumsList)
                    }
                    hairline
                    categoryRow(icon: "music.mic", title: "歌手", count: store.allArtists.count) {
                        store.router.push(.artistsList)
                    }
                    hairline
                    categoryRow(icon: "arrow.down.circle", title: "已下载", count: store.cache.pinnedSongIDs.count) {
                        store.router.push(.downloads)
                    }

                    if !store.pinnedItems.isEmpty {
                        pinnedSection
                            .padding(.top, 22)
                    }

                    if !store.newestAlbums.isEmpty {
                        recentAddedSection
                    }
                }
                .padding(.horizontal, 20)
                .padding(.bottom, 128)
            }
            .scrollIndicators(.hidden)
            .scrollEdgeEffectStyle(.soft, for: .top)
            .scrollEdgeEffectStyle(.soft, for: .bottom)
            .refreshable {
                await withTaskGroup(of: Void.self) { group in
                    group.addTask { _ = await store.syncCatalog() }
                    group.addTask { _ = await store.loadHistoryAndTaste() }
                    if !store.isDemoMode && store.library.signedIn && store.player.network.isOnline {
                        group.addTask { await store.loadSongArtGalleryFiltered(reset: true, limit: 12) }
                    }
                }
            }
            .task {
                if store.songArtGallery.isEmpty && !store.isDemoMode && store.library.signedIn && store.player.network.isOnline {
                    await store.loadSongArtGalleryFiltered(reset: true, limit: 12)
                }
            }
            .onChange(of: store.router.scrollToTopToken) {
                if store.router.selectedTab == .library {
                    withAnimation(.snappy(duration: 0.28)) {
                        proxy.scrollTo("library-top", anchor: .top)
                    }
                }
            }
        }
        .navigationTitle("曲库")
        .navigationBarTitleDisplayMode(.large)
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Menu {
                    Button {
                        store.router.push(.allSongs)
                    } label: {
                        Label("全部歌曲（\(store.catalogCount)）", systemImage: "music.note")
                    }
                    Button {
                        store.router.push(.replay)
                    } label: {
                        Label("听歌档案", systemImage: "clock.arrow.circlepath")
                    }
                    if store.library.signedIn && store.player.network.isOnline {
                        Button {
                            store.router.push(.ingestQueue)
                        } label: {
                            Label("入库队列", systemImage: "square.and.arrow.down")
                        }
                        Button {
                            showAvoidListSheet = true
                        } label: {
                            Label("少放列表（忽略恢复）", systemImage: "hand.raised")
                        }
                    }
                } label: {
                    Image(systemName: "ellipsis")
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundStyle(YinqiTheme.primary)
                }
                .accessibilityLabel("曲库更多工具")
            }
        }
        .sheet(isPresented: $showAvoidListSheet) {
            AvoidListSheet(store: store)
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
        }
    }

    private var pinnedSection: some View {
        let cols = [
            GridItem(.flexible(), spacing: 12),
            GridItem(.flexible(), spacing: 12),
            GridItem(.flexible(), spacing: 12)
        ]
        return VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 5) {
                Image(systemName: "pin.fill")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(YinqiTheme.primary)
                Text("置顶")
                    .font(.system(size: 16, weight: .bold))
                    .tracking(-0.2)
                    .foregroundStyle(YinqiTheme.primary)
            }
            .padding(.top, 4)

            LazyVGrid(columns: cols, spacing: 12) {
                if #available(iOS 27.0, *) {
                    ForEach(store.pinnedItems) { item in
                        pinnedItemTile(item)
                    }
                    .reorderable()
                } else {
                    ForEach(store.pinnedItems) { item in
                        pinnedItemTile(item)
                    }
                }
            }
            .modifier(PinnedGridReorderModifier(store: store))
        }
    }

    private func pinnedItemTile(_ item: PinnedItem) -> some View {
        Button {
            store.openPinnedItem(item)
        } label: {
            VStack(alignment: .leading, spacing: 5) {
                pinnedCover(item)
                Text(item.title)
                    .font(.caption.weight(.medium))
                    .foregroundStyle(YinqiTheme.primary)
                    .lineLimit(1)
                Text(item.subtitle)
                    .font(.caption2)
                    .foregroundStyle(YinqiTheme.secondary)
                    .lineLimit(1)
            }
        }
        .buttonStyle(.plain)
        .contextMenu {
            Button(role: .destructive) {
                store.togglePin(kind: item.kind, id: item.itemID, title: item.title, subtitle: item.subtitle, coverID: item.coverID)
            } label: {
                Label("取消置顶", systemImage: "pin.slash")
            }
        }
    }

    @ViewBuilder
    private func pinnedCover(_ item: PinnedItem) -> some View {
        let corner: CGFloat = item.kind == .artist ? 999 : 10
        let cover = FlexibleCoverView(
            coverID: item.coverID,
            pipeline: store.library.imagePipeline,
            http: store.library.http,
            cornerRadius: corner,
            requestPixelSize: 280
        )
        .shadow(color: YinqiTheme.coverShadow, radius: 6, y: 3)
        if let zoomNamespace, item.kind == .album || item.kind == .playlist {
            let srcID = "pin-\(item.kind.rawValue):\(item.itemID)"
            cover.matchedTransitionSource(id: srcID, in: zoomNamespace)
        } else {
            cover
        }
    }

    private var recentAddedSection: some View {
        VStack(alignment: .leading, spacing: 14) {
            Button {
                store.router.push(.albumsList)
            } label: {
                HStack(spacing: 4) {
                    Text("最近加入")
                        .font(.system(size: 22, weight: .bold))
                        .tracking(-0.4)
                        .foregroundStyle(YinqiTheme.primary)
                    Image(systemName: "chevron.right")
                        .font(.system(size: 15, weight: .bold))
                        .foregroundStyle(YinqiTheme.secondary)
                    Spacer()
                }
            }
            .buttonStyle(.plain)
            .padding(.top, 28)

            let cols = [GridItem(.flexible(), spacing: 16), GridItem(.flexible(), spacing: 16)]
            LazyVGrid(columns: cols, spacing: 20) {
                ForEach(store.newestAlbums.prefix(12)) { album in
                    Button {
                        store.router.push(.album(id: album.id), zoomSourceID: "lib-recent-album:\(album.id)")
                    } label: {
                        VStack(alignment: .leading, spacing: 6) {
                            recentAlbumCover(album)
                            Text(album.name)
                                .font(.system(size: 15, weight: .medium))
                                .foregroundStyle(YinqiTheme.primary)
                                .lineLimit(1)
                            Text(album.artist)
                                .font(.system(size: 13))
                                .foregroundStyle(YinqiTheme.secondary)
                                .lineLimit(1)
                        }
                    }
                    .buttonStyle(.plain)
                    .contextMenu {
                        let pinned = store.isPinned(kind: .album, id: album.id)
                        Button {
                            store.togglePin(kind: .album, id: album.id, title: album.name, subtitle: album.artist, coverID: album.resolvedCoverID)
                        } label: {
                            Label(pinned ? "取消置顶" : "置顶到曲库", systemImage: pinned ? "pin.slash" : "pin")
                        }
                        Button {
                            let tracks = store.database.songsInAlbum(album.id)
                            if !tracks.isEmpty { store.player.replaceQueue(tracks, at: 0, playSource: "album") }
                        } label: {
                            Label("播放专辑", systemImage: "play.fill")
                        }
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func recentAlbumCover(_ album: Album) -> some View {
        let cover = FlexibleCoverView(
            coverID: album.resolvedCoverID,
            pipeline: store.library.imagePipeline,
            http: store.library.http,
            cornerRadius: 10,
            requestPixelSize: 380
        )
        .shadow(color: YinqiTheme.coverShadow, radius: 8, y: 4)
        if let zoomNamespace {
            cover.matchedTransitionSource(id: "lib-recent-album:\(album.id)", in: zoomNamespace)
        } else {
            cover
        }
    }

    private var songArtGalleryHeroCard: some View {
        let previewItems = Array(store.songArtGallery.filter { $0.archived != true }.prefix(3))
        let displayCount = store.songArtGalleryTotal > 0 ? store.songArtGalleryTotal : store.songArtGallery.count

        return Button {
            store.router.push(.songArtGallery)
        } label: {
            ZStack(alignment: .bottomLeading) {
                if previewItems.isEmpty {
                    LinearGradient(
                        colors: [Color(red: 0.16, green: 0.15, blue: 0.14), Color(red: 0.10, green: 0.10, blue: 0.09)],
                        startPoint: .topLeading,
                        endPoint: .bottomTrailing
                    )
                } else {
                    HStack(spacing: 3) {
                        ForEach(previewItems) { item in
                            let url = store.library.http.absoluteURL(path: item.thumbUrl ?? item.url)
                            Color(red: 0.14, green: 0.13, blue: 0.12)
                                .overlay {
                                    LazyImage(url: url) { state in
                                        if let img = state.image {
                                            img.resizable().scaledToFill()
                                        }
                                    }
                                    .pipeline(store.library.imagePipeline)
                                }
                                .clipped()
                        }
                    }
                }

                LinearGradient(
                    stops: [
                        .init(color: Color.black.opacity(0.06), location: 0.0),
                        .init(color: Color.black.opacity(0.28), location: 0.45),
                        .init(color: Color.black.opacity(0.80), location: 1.0)
                    ],
                    startPoint: .top,
                    endPoint: .bottom
                )

                HStack(alignment: .bottom, spacing: 10) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("曲绘画册")
                            .font(.system(size: 18, weight: .bold))
                            .tracking(-0.3)
                            .foregroundStyle(.white)
                        let sub = displayCount == 0 ? "浏览你收藏的每一张曲绘" : "\(displayCount) 张曲绘作品"
                        Text(sub)
                            .font(.caption.weight(.medium).monospacedDigit())
                            .foregroundStyle(.white.opacity(0.80))
                    }
                    Spacer(minLength: 4)
                    HStack(spacing: 3) {
                        Text("全部")
                        Image(systemName: "chevron.right")
                            .font(.system(size: 10, weight: .bold))
                    }
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(.white)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 5)
                    .background(.white.opacity(0.20), in: .capsule)
                }
                .padding(14)
            }
            .frame(height: 132)
            .clipShape(.rect(cornerRadius: 16, style: .continuous))
            .shadow(color: YinqiTheme.coverShadow, radius: 10, y: 5)
        }
        .buttonStyle(.plain)
        .accessibilityLabel("打开曲绘画册")
    }

    private func categoryRow(icon: String, title: String, count: Int?, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 14) {
                Image(systemName: icon)
                    .font(.system(size: 21, weight: .regular))
                    .foregroundStyle(YinqiTheme.primary)
                    .frame(width: 28)
                Text(title)
                    .font(.system(size: 20, weight: .regular))
                    .foregroundStyle(YinqiTheme.primary)
                Spacer()
                if let count, count > 0 {
                    Text("\(count)")
                        .font(.subheadline.monospacedDigit())
                        .foregroundStyle(YinqiTheme.secondary)
                }
                Image(systemName: "chevron.right")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(YinqiTheme.secondary)
            }
            .frame(minHeight: 50)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private var hairline: some View {
        Rectangle().fill(YinqiTheme.hairline).frame(height: 0.5).padding(.leading, 42)
    }
}

/// Apple Music × MeloX detail page for Albums and Playlists with soft artwork color wash & ink-capsule Play CTA.
struct CollectionPage: View {
    enum Kind {
        case album(id: String)
        case playlist(id: String)
    }

    let kind: Kind
    @Bindable var store: YinqiStore
    @Environment(\.colorScheme) private var colorScheme
    @Environment(\.dismiss) private var dismiss
    @State private var confirmDownloadAll = false
    @State private var confirmDeletePlaylist = false
    @State private var showRenameAlert = false
    @State private var renameText = ""
    @State private var headerPalette: ArtworkPalette = .fallback
    @State private var filterText = ""
    @State private var showAlbumArtPrefs = false
    @State private var isFillingAlbumArt = false
    @State private var albumArtPrefs: SongArtAlbumPrefs? = nil

    private var album: Album? {
        if case .album(let id) = kind { return store.database.album(id: id) }
        return nil
    }
    private var playlist: Playlist? {
        if case .playlist(let id) = kind { return store.allPlaylists.first { $0.id == id } }
        return nil
    }
    private var allPlaylistEntries: [LibraryDatabase.PlaylistTrackEntry] {
        guard case .playlist(let id) = kind else { return [] }
        return store.database.playlistEntries(id)
    }
    private var allSongs: [Song] {
        switch kind {
        case .album(let id): store.database.songsInAlbum(id)
        case .playlist: allPlaylistEntries.map(\.song)
        }
    }
    private var filteredPlaylistEntries: [LibraryDatabase.PlaylistTrackEntry] {
        let q = filterText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty else { return allPlaylistEntries }
        return allPlaylistEntries.filter {
            $0.song.title.localizedCaseInsensitiveContains(q) || $0.song.artist.localizedCaseInsensitiveContains(q)
        }
    }
    private var songs: [Song] {
        let q = filterText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty else { return allSongs }
        return allSongs.filter {
            $0.title.localizedCaseInsensitiveContains(q) || $0.artist.localizedCaseInsensitiveContains(q)
        }
    }
    private var title: String { album?.name ?? playlist?.name ?? "曲目" }
    private var coverID: String? { album?.resolvedCoverID ?? allSongs.first?.resolvedCoverID }
    private var collectionPlaySource: String {
        switch kind {
        case .album: "album"
        case .playlist: "playlist"
        }
    }
    private var pinKind: PinnedItem.Kind { album != nil ? .album : .playlist }
    private var pinID: String {
        switch kind {
        case .album(let id): id
        case .playlist(let id): id
        }
    }
    private var pinSubtitle: String {
        if let album { return album.artist }
        return "歌单 · \(allSongs.count) 首"
    }
    private var isPinned: Bool { store.isPinned(kind: pinKind, id: pinID) }
    private var totalEstimatedBytes: Int64 {
        allSongs.reduce(0) { $0 + ($1.size ?? 15_000_000) }
    }
    private var totalMinutes: Int {
        max(1, Int(round(songs.reduce(0.0) { $0 + $1.knownDuration } / 60.0)))
    }
    static func showsLosslessBadge(for kind: Kind, songs: [Song]) -> Bool {
        guard case .album = kind, !songs.isEmpty else { return false }
        return songs.allSatisfy { $0.format == "flac" || $0.format == "alac" }
    }

    var body: some View {
        ZStack(alignment: .top) {
            // Soft artwork-tinted top wash melting seamlessly into clean canvas
            artworkTintBackdrop

            List {
                VStack(spacing: 16) {
                    CoverView(
                        coverID: coverID,
                        pipeline: store.library.imagePipeline,
                        http: store.library.http,
                        size: 244,
                        cornerRadius: 14,
                        requestPixelSize: 640
                    )
                    .shadow(color: Color.black.opacity(colorScheme == .dark ? 0.42 : 0.16), radius: 22, y: 12)

                    VStack(spacing: 5) {
                        Text(title)
                            .font(.system(size: 22, weight: .bold))
                            .tracking(-0.4)
                            .foregroundStyle(YinqiTheme.primary)
                            .multilineTextAlignment(.center)

                        if let album, !album.artist.isEmpty {
                            Button {
                                if let arid = album.artistId, !arid.isEmpty {
                                    store.router.push(.artist(id: arid))
                                } else {
                                    store.openArtistByName(album.artist, fromPlayer: false)
                                }
                            } label: {
                                HStack(spacing: 3) {
                                    Text(album.artist)
                                        .font(.system(size: 18, weight: .regular))
                                        .foregroundStyle(YinqiTheme.primary)
                                    Image(systemName: "chevron.right")
                                        .font(.system(size: 12, weight: .semibold))
                                        .foregroundStyle(YinqiTheme.secondary)
                                }
                            }
                            .buttonStyle(.plain)
                        }

                        let metaParts: [String] = [
                            album?.year.flatMap { $0 > 0 ? String($0) : nil },
                            Self.showsLosslessBadge(for: kind, songs: allSongs) ? "无损" : nil,
                            playlist != nil ? "\(allSongs.count) 首歌曲" : nil
                        ].compactMap { $0 }
                        if !metaParts.isEmpty {
                            Text(metaParts.joined(separator: " · "))
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(YinqiTheme.secondary)
                        }
                    }

                    // MeloX × PinPix action cluster: Glass Shuffle + Solid Ink Capsule Play + Glass Pin
                    HStack(spacing: 14) {
                        Button {
                            if !songs.isEmpty { store.player.replaceQueue(songs, at: 0, shuffled: true, playSource: collectionPlaySource) }
                        } label: {
                            Image(systemName: "shuffle")
                                .font(.system(size: 17, weight: .semibold))
                                .foregroundStyle(YinqiTheme.primary)
                                .frame(width: 48, height: 48)
                                .glassEffect(.regular.interactive(), in: .circle)
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("随机播放")

                        Button {
                            if !songs.isEmpty { store.player.replaceQueue(songs, at: 0, playSource: collectionPlaySource) }
                        } label: {
                            Label("播放", systemImage: "play.fill")
                                .font(.system(size: 16, weight: .semibold))
                                .foregroundStyle(YinqiTheme.primaryButtonFg)
                                .frame(maxWidth: .infinity)
                                .frame(height: 48)
                                .background(YinqiTheme.primaryButtonBg, in: .capsule)
                                .shadow(color: Color.black.opacity(colorScheme == .dark ? 0.3 : 0.10), radius: 10, y: 4)
                        }
                        .buttonStyle(.plain)

                        Button {
                            store.togglePin(kind: pinKind, id: pinID, title: title, subtitle: pinSubtitle, coverID: coverID)
                        } label: {
                            Image(systemName: isPinned ? "pin.fill" : "pin")
                                .font(.system(size: 16, weight: .semibold))
                                .foregroundStyle(YinqiTheme.primary)
                                .frame(width: 48, height: 48)
                                .glassEffect(.regular.interactive(), in: .circle)
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel(isPinned ? "取消置顶" : "置顶到曲库")
                    }
                    .padding(.horizontal, 12)
                    .padding(.top, 4)

                    if let album {
                        albumSongArtStrip(album: album)
                    }
                }
                .frame(maxWidth: .infinity)
                .padding(.top, 6)
                .padding(.bottom, 14)
                .listRowBackground(Color.clear)
                .listRowSeparator(.hidden)

                if let pl = playlist {
                    let entries = filteredPlaylistEntries
                    ForEach(entries) { entry in
                        SongRow(
                            song: entry.song,
                            store: store,
                            trackNumber: nil,
                            showCover: true,
                            menuContext: SongMenuContext(currentAlbumID: nil),
                            onRemoveFromPlaylist: {
                                Task { await store.removeSong(entry.song, atIndex: entry.position, fromPlaylistID: pl.id) }
                            },
                            playSource: "playlist"
                        ) {
                            let queueSongs = entries.map(\.song)
                            if let idx = entries.firstIndex(where: { $0.position == entry.position }) {
                                store.player.replaceQueue(queueSongs, at: idx, playSource: "playlist")
                            }
                        }
                        .listRowBackground(Color.clear)
                        .listRowSeparatorTint(YinqiTheme.hairline)
                    }
                } else {
                    ForEach(Array(songs.enumerated()), id: \.element.id) { idx, song in
                        SongRow(
                            song: song,
                            store: store,
                            trackNumber: song.track ?? (idx + 1),
                            showCover: false,
                            menuContext: SongMenuContext(currentAlbumID: album?.id),
                            playSource: "album"
                        ) {
                            store.player.replaceQueue(songs, at: idx, playSource: "album")
                        }
                        .listRowBackground(Color.clear)
                        .listRowSeparatorTint(YinqiTheme.hairline)
                    }
                }

                if songs.isEmpty {
                    ContentUnavailableView(
                        allSongs.isEmpty ? "暂无曲目" : "没有匹配的歌曲",
                        systemImage: allSongs.isEmpty ? "music.note" : "magnifyingglass"
                    )
                    .padding(.vertical, 28)
                    .listRowBackground(Color.clear)
                    .listRowSeparator(.hidden)
                }

                if !songs.isEmpty {
                    VStack(alignment: .leading, spacing: 3) {
                        if let year = album?.year, year > 0 {
                            Text("\(String(year)) 年")
                        }
                        Text("\(songs.count) 首歌曲，\(totalMinutes) 分钟")
                    }
                    .font(.footnote)
                    .foregroundStyle(YinqiTheme.secondary)
                    .padding(.top, 14)
                    .padding(.bottom, 20)
                    .listRowBackground(Color.clear)
                    .listRowSeparator(.hidden)
                }
            }
            .listStyle(.plain)
            .scrollContentBackground(.hidden)
            .scrollEdgeEffectStyle(.soft, for: .top)
            .scrollEdgeEffectStyle(.soft, for: .bottom)
            .safeAreaPadding(.bottom, 100)
        }
        .navigationBarTitleDisplayMode(.inline)
        .toolbarBackground(.hidden, for: .navigationBar)
        .modifier(ConditionalSearchableModifier(enabled: allSongs.count > 12, text: $filterText, prompt: "筛选曲目"))
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                HStack(spacing: 14) {
                    let localSongs = allSongs.filter { !$0.isOnline }
                    if !localSongs.isEmpty {
                        let allPinned = localSongs.allSatisfy { store.cache.isPinned($0.id) }
                        let localIDs = Set(localSongs.map(\.id))
                        let isDownloadingCollection = store.cache.activeDownloads.contains { localIDs.contains($0.song.id) }
                            || store.cache.pendingQueue.contains { localIDs.contains($0.song.id) }
                        Button {
                            if allPinned {
                                store.showToast("已全部下载到本机")
                            } else {
                                confirmDownloadAll = true
                            }
                        } label: {
                            if allPinned {
                                Image(systemName: "checkmark.circle.fill")
                                    .font(.system(size: 16, weight: .semibold))
                                    .foregroundStyle(YinqiTheme.amber)
                            } else if isDownloadingCollection {
                                ProgressView()
                                    .controlSize(.small)
                                    .tint(YinqiTheme.primary)
                            } else {
                                Image(systemName: "arrow.down")
                                    .font(.system(size: 16, weight: .semibold))
                                    .foregroundStyle(YinqiTheme.primary)
                            }
                        }
                        .accessibilityLabel(allPinned ? "已全部下载" : (isDownloadingCollection ? "正在下载" : "下载全部歌曲"))
                    }

                    if let pl = playlist {
                        Menu {
                            Button {
                                renameText = pl.name
                                showRenameAlert = true
                            } label: {
                                Label("重命名歌单", systemImage: "pencil")
                            }
                            Button(role: .destructive) {
                                confirmDeletePlaylist = true
                            } label: {
                                Label("删除歌单", systemImage: "trash")
                            }
                        } label: {
                            Image(systemName: "ellipsis")
                                .font(.system(size: 16, weight: .semibold))
                                .foregroundStyle(YinqiTheme.primary)
                        }
                        .accessibilityLabel("歌单选项")
                    }
                }
            }
        }
        .alert("重命名歌单", isPresented: $showRenameAlert) {
            TextField("新名称", text: $renameText)
            Button("取消", role: .cancel) {}
            Button("保存") {
                if let pl = playlist {
                    let next = renameText
                    Task { _ = await store.renamePlaylist(id: pl.id, newName: next) }
                }
            }
        }
        .confirmationDialog("删除歌单「\(playlist?.name ?? "")」？", isPresented: $confirmDeletePlaylist, titleVisibility: .visible) {
            Button("删除歌单", role: .destructive) {
                if let pl = playlist {
                    Task {
                        if await store.deletePlaylist(pl) { dismiss() }
                    }
                }
            }
            Button("取消", role: .cancel) {}
        }
        .task(id: coverID) {
            let pal = await ArtworkPalette.extract(
                coverID: coverID,
                pipeline: store.library.imagePipeline,
                http: store.library.http
            )
            withAnimation(.easeOut(duration: 0.35)) {
                headerPalette = pal
            }
        }
        .task(id: pinID) {
            if case .album(let albumID) = kind {
                albumArtPrefs = await store.loadAlbumArtPrefs(albumID: albumID)
            }
        }
        .sheet(isPresented: $showAlbumArtPrefs, onDismiss: {
            if case .album(let albumID) = kind {
                albumArtPrefs = store.albumArtPrefsCache[albumID]
            }
        }) {
            if let album {
                SongArtAlbumPrefsSheet(
                    albumID: album.id,
                    albumName: album.name,
                    artistName: album.artist,
                    songs: allSongs,
                    store: store
                )
            }
        }
        .confirmationDialog("下载全部 \(allSongs.count) 首歌曲？", isPresented: $confirmDownloadAll, titleVisibility: .visible) {
            Button("下载（约 \(formatBytes(totalEstimatedBytes))）") {
                store.cache.pinDownloads(allSongs)
                store.showToast("已加入下载队列（\(allSongs.count) 首）")
            }
            Button("取消", role: .cancel) {}
        }
    }

    @ViewBuilder
    private func albumSongArtStrip(album: Album) -> some View {
        let styleText: String = {
            if let prefs = albumArtPrefs, !prefs.styleKey.isEmpty, !prefs.styleLabel.isEmpty {
                return "本专画风 · \(prefs.styleLabel)"
            }
            return "本专画风"
        }()

        HStack(spacing: 10) {
            Button {
                showAlbumArtPrefs = true
            } label: {
                Label(styleText, systemImage: "paintpalette")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(YinqiTheme.primary)
                    .lineLimit(1)
                    .padding(.horizontal, 13)
                    .padding(.vertical, 8)
                    .glassEffect(.regular.interactive(), in: .capsule)
            }
            .buttonStyle(.plain)

            Button {
                guard !isFillingAlbumArt, !allSongs.isEmpty else { return }
                isFillingAlbumArt = true
                Task {
                    defer { isFillingAlbumArt = false }
                    _ = await store.fillAlbumArt(
                        albumID: album.id,
                        albumName: album.name,
                        artistName: album.artist,
                        songs: allSongs,
                        styleKey: albumArtPrefs?.styleKey ?? ""
                    )
                }
            } label: {
                HStack(spacing: 5) {
                    if isFillingAlbumArt {
                        ProgressView()
                            .controlSize(.mini)
                    } else {
                        Image(systemName: "sparkles")
                            .font(.caption.weight(.semibold))
                    }
                    Text(isFillingAlbumArt ? "排队中…" : "补画本专")
                }
                .font(.caption.weight(.semibold))
                .foregroundStyle(YinqiTheme.primary)
                .padding(.horizontal, 13)
                .padding(.vertical, 8)
                .glassEffect(.regular.interactive(), in: .capsule)
            }
            .buttonStyle(.plain)
            .disabled(isFillingAlbumArt || allSongs.isEmpty)
        }
        .padding(.top, 2)
    }

    private var artworkTintBackdrop: some View {
        let tintColor = colorScheme == .dark ? headerPalette.topLeading : headerPalette.softHeaderTint
        let topAlpha: Double = colorScheme == .dark ? 0.52 : 0.30
        let midAlpha: Double = colorScheme == .dark ? 0.18 : 0.10
        return ZStack(alignment: .top) {
            YinqiTheme.canvas
            LinearGradient(
                stops: [
                    .init(color: tintColor.opacity(topAlpha), location: 0.0),
                    .init(color: tintColor.opacity(midAlpha), location: 0.34),
                    .init(color: YinqiTheme.canvas.opacity(0.0), location: 0.62)
                ],
                startPoint: .top,
                endPoint: .bottom
            )
            .frame(height: 520)
        }
        .ignoresSafeArea()
        .allowsHitTesting(false)
    }
}

/// Applies iOS 27 native free-form drag reordering to the Library Pins 3-column grid.
private struct PinnedGridReorderModifier: ViewModifier {
    @Bindable var store: YinqiStore

    func body(content: Content) -> some View {
        if #available(iOS 27.0, *) {
            content.reorderContainer(for: PinnedItem.self) { diff in
                let movingIDs = Set(diff.sources)
                let moved = store.pinnedItems.filter { movingIDs.contains($0.id) }
                guard !moved.isEmpty else { return }
                var remaining = store.pinnedItems.filter { !movingIDs.contains($0.id) }
                switch diff.destination.position {
                case .before(let targetID):
                    if let idx = remaining.firstIndex(where: { $0.id == targetID }) {
                        remaining.insert(contentsOf: moved, at: idx)
                    } else {
                        remaining.append(contentsOf: moved)
                    }
                case .end:
                    remaining.append(contentsOf: moved)
                }
                withAnimation(.snappy(duration: 0.25)) {
                    store.pinnedItems = remaining
                }
                store.savePinnedItemsOrder()
            }
        } else {
            content
        }
    }
}

private struct ConditionalSearchableModifier: ViewModifier {
    let enabled: Bool
    @Binding var text: String
    let prompt: String

    func body(content: Content) -> some View {
        if enabled {
            content.searchable(text: $text, prompt: prompt)
        } else {
            content
        }
    }
}

private struct AvoidListSheet: View {
    @Bindable var store: YinqiStore
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Group {
                if store.isLoadingAvoidSongs && store.avoidSongs.isEmpty {
                    ProgressView("正在加载少放列表…")
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else if store.avoidSongs.isEmpty {
                    ContentUnavailableView(
                        "少放列表为空",
                        systemImage: "checkmark.circle",
                        description: Text("当你对某首歌点「以后少放」后，可以在这里随时恢复推荐")
                    )
                } else {
                    List {
                        ForEach(store.avoidSongs) { item in
                            HStack(spacing: 12) {
                                VStack(alignment: .leading, spacing: 3) {
                                    Text(item.title)
                                        .font(.body.weight(.medium))
                                        .foregroundStyle(YinqiTheme.primary)
                                        .lineLimit(1)
                                    if !item.artist.isEmpty {
                                        Text(item.artist)
                                            .font(.caption)
                                            .foregroundStyle(YinqiTheme.secondary)
                                            .lineLimit(1)
                                    }
                                }
                                Spacer(minLength: 8)
                                Button("恢复推荐") {
                                    store.restoreAvoidedSong(item)
                                }
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(YinqiTheme.amber)
                                .buttonStyle(.plain)
                            }
                            .padding(.vertical, 2)
                        }
                    }
                    .listStyle(.plain)
                }
            }
            .navigationTitle("少放列表")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("完成") { dismiss() }
                }
            }
        }
        .task {
            await store.loadAvoidSongs()
        }
    }
}
