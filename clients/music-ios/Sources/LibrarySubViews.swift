import SwiftUI

struct FavoritesView: View {
    @Bindable var store: YinqiStore
    @State private var confirmDownloadAll = false
    @State private var filterText = ""

    private var allSongs: [Song] { store.favorites }
    private var songs: [Song] {
        let q = filterText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty else { return allSongs }
        return allSongs.filter {
            $0.title.localizedCaseInsensitiveContains(q)
                || $0.artist.localizedCaseInsensitiveContains(q)
                || $0.album.localizedCaseInsensitiveContains(q)
        }
    }

    var body: some View {
        List {
            if !songs.isEmpty {
                HStack(spacing: 14) {
                    Button { store.player.replaceQueue(songs, at: 0, shuffled: true, playSource: "library") } label: {
                        Image(systemName: "shuffle")
                            .font(.system(size: 16, weight: .semibold))
                            .foregroundStyle(YinqiTheme.primary)
                            .frame(width: 46, height: 46)
                            .glassEffect(.regular.interactive(), in: .circle)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("随机播放")

                    Button { store.player.replaceQueue(songs, at: 0, playSource: "library") } label: {
                        Label("播放", systemImage: "play.fill")
                            .font(.system(size: 16, weight: .semibold))
                            .foregroundStyle(YinqiTheme.primaryButtonFg)
                            .frame(maxWidth: .infinity)
                            .frame(height: 46)
                            .background(YinqiTheme.primaryButtonBg, in: .capsule)
                    }
                    .buttonStyle(.plain)

                    let localFavorites = allSongs.filter { !$0.isOnline }
                    let allPinned = !localFavorites.isEmpty && localFavorites.allSatisfy { store.cache.isPinned($0.id) }
                    let favIDs = Set(localFavorites.map(\.id))
                    let isDownloadingFavs = store.cache.activeDownloads.contains { favIDs.contains($0.song.id) }
                        || store.cache.pendingQueue.contains { favIDs.contains($0.song.id) }
                    Button {
                        if allPinned {
                            store.showToast("已全部下载到本机")
                        } else {
                            confirmDownloadAll = true
                        }
                    } label: {
                        Group {
                            if allPinned {
                                Image(systemName: "checkmark.circle.fill")
                                    .font(.system(size: 16, weight: .semibold))
                                    .foregroundStyle(YinqiTheme.amber)
                            } else if isDownloadingFavs {
                                ProgressView().controlSize(.small)
                            } else {
                                Image(systemName: "arrow.down")
                                    .font(.system(size: 16, weight: .semibold))
                                    .foregroundStyle(YinqiTheme.primary)
                            }
                        }
                        .frame(width: 46, height: 46)
                        .glassEffect(.regular.interactive(), in: .circle)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(allPinned ? "已全部下载" : (isDownloadingFavs ? "正在下载" : "下载全部喜欢的歌"))
                }
                .padding(.vertical, 4)
                .listRowBackground(Color.clear)
                .listRowSeparator(.hidden)
            }

            ForEach(Array(songs.enumerated()), id: \.element.id) { idx, song in
                SongRow(song: song, store: store, playSource: "library") {
                    store.player.replaceQueue(songs, at: idx, playSource: "library")
                }
                .listRowBackground(Color.clear)
                .listRowSeparatorTint(YinqiTheme.hairline)
            }
        }
        .listStyle(.plain)
        .scrollContentBackground(.hidden)
        .scrollEdgeEffectStyle(.soft, for: .top)
        .scrollEdgeEffectStyle(.soft, for: .bottom)
        .safeAreaPadding(.bottom, 100)
        .overlay {
            if songs.isEmpty {
                if allSongs.isEmpty {
                    ContentUnavailableView("还没有喜欢的歌", systemImage: "heart")
                } else {
                    ContentUnavailableView {
                        Label("没有匹配的歌曲", systemImage: "magnifyingglass")
                    } actions: {
                        Button("清除筛选") { filterText = "" }
                    }
                }
            }
        }
        .navigationTitle("喜欢的歌")
        .searchable(text: $filterText, placement: .navigationBarDrawer(displayMode: .always), prompt: "在喜欢的歌中搜索")
        .confirmationDialog("下载全部 \(allSongs.count) 首喜欢的歌？", isPresented: $confirmDownloadAll, titleVisibility: .visible) {
            let bytes = allSongs.reduce(Int64(0)) { $0 + ($1.size ?? 13_000_000) }
            Button("下载（约 \(formatBytes(bytes))）") {
                store.cache.pinDownloads(allSongs)
                store.showToast("已开始下载喜欢的歌")
            }
            Button("取消", role: .cancel) {}
        }
    }
}

struct AllSongsView: View {
    @Bindable var store: YinqiStore
    @State private var onlyOffline = false
    @State private var filterText = ""
    @State private var loadedSongs: [Song] = []

    private var songs: [Song] {
        let base = onlyOffline ? loadedSongs.filter { store.cache.isCached($0.id) } : loadedSongs
        let q = filterText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty else { return base }
        return base.filter {
            $0.title.localizedCaseInsensitiveContains(q)
                || $0.artist.localizedCaseInsensitiveContains(q)
                || $0.album.localizedCaseInsensitiveContains(q)
        }
    }

    var body: some View {
        List {
            ForEach(Array(songs.enumerated()), id: \.element.id) { idx, song in
                SongRow(song: song, store: store, playSource: "library") {
                    store.player.replaceQueue(songs, at: idx, playSource: "library")
                }
                .listRowBackground(Color.clear)
                .listRowSeparatorTint(YinqiTheme.hairline)
            }
        }
        .listStyle(.plain)
        .scrollContentBackground(.hidden)
        .scrollEdgeEffectStyle(.soft, for: .top)
        .scrollEdgeEffectStyle(.soft, for: .bottom)
        .safeAreaPadding(.bottom, 100)
        .overlay {
            if songs.isEmpty {
                ContentUnavailableView(
                    loadedSongs.isEmpty ? "曲库暂无歌曲" : (onlyOffline ? "本机暂无已缓存歌曲" : "没有匹配的歌曲"),
                    systemImage: loadedSongs.isEmpty ? "music.note" : (onlyOffline ? "arrow.down.circle" : "magnifyingglass")
                )
            }
        }
        .navigationTitle("全部歌曲")
        .searchable(text: $filterText, prompt: "在全部歌曲中搜索")
        .task(id: store.catalogRevision) {
            loadedSongs = await store.database.allSongsAsync()
        }
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Button(onlyOffline ? "全部" : "仅本机") { onlyOffline.toggle() }
                    .font(.subheadline)
            }
        }
    }
}

struct AlbumsListView: View {
    private enum SortOrder: String, CaseIterable, Identifiable {
        case newest = "最近加入"
        case recent = "常听优先"
        case title = "名称排序"
        var id: String { rawValue }
    }

    @Bindable var store: YinqiStore
    @State private var sortOrder: SortOrder = .newest
    @State private var filterText = ""

    private var albums: [Album] {
        let base: [Album] = switch sortOrder {
        case .newest: store.newestAlbums
        case .recent: store.recentAlbums
        case .title: store.allAlbums
        }
        let q = filterText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty else { return base }
        return base.filter {
            $0.name.localizedCaseInsensitiveContains(q) || $0.artist.localizedCaseInsensitiveContains(q)
        }
    }

    var body: some View {
        ScrollView {
            let cols = [GridItem(.flexible(), spacing: 12), GridItem(.flexible(), spacing: 12)]
            LazyVGrid(columns: cols, spacing: 18) {
                ForEach(albums) { album in
                    Button { store.router.push(.album(id: album.id)) } label: {
                        VStack(alignment: .leading, spacing: 6) {
                            FlexibleCoverView(
                                coverID: album.resolvedCoverID,
                                pipeline: store.library.imagePipeline,
                                http: store.library.http,
                                cornerRadius: 12,
                                requestPixelSize: 360
                            )
                            .shadow(color: YinqiTheme.coverShadow, radius: 8, y: 4)
                            Text(album.name)
                                .font(.subheadline.weight(.medium))
                                .foregroundStyle(YinqiTheme.primary)
                                .lineLimit(1)
                            Text(album.artist)
                                .font(.caption)
                                .foregroundStyle(YinqiTheme.secondary)
                                .lineLimit(1)
                        }
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.horizontal, 20)
            .padding(.top, 8)
            .padding(.bottom, 120)
        }
        .scrollEdgeEffectStyle(.soft, for: .top)
        .scrollEdgeEffectStyle(.soft, for: .bottom)
        .overlay {
            if albums.isEmpty {
                ContentUnavailableView(
                    store.allAlbums.isEmpty ? "暂无专辑" : "没有匹配的专辑",
                    systemImage: store.allAlbums.isEmpty ? "square.stack" : "magnifyingglass"
                )
            }
        }
        .navigationTitle("专辑")
        .searchable(text: $filterText, prompt: "筛选专辑")
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Menu {
                    ForEach(SortOrder.allCases) { order in
                        Button {
                            sortOrder = order
                        } label: {
                            if sortOrder == order {
                                Label(order.rawValue, systemImage: "checkmark")
                            } else {
                                Text(order.rawValue)
                            }
                        }
                    }
                } label: {
                    Label(sortOrder.rawValue, systemImage: "arrow.up.arrow.down")
                        .font(.subheadline)
                }
            }
        }
    }
}

struct ArtistsListView: View {
    @Bindable var store: YinqiStore
    @State private var filterText = ""

    private var artists: [Artist] {
        let q = filterText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty else { return store.allArtists }
        return store.allArtists.filter { $0.name.localizedCaseInsensitiveContains(q) }
    }

    var body: some View {
        List {
            ForEach(artists) { artist in
                Button { store.router.push(.artist(id: artist.id)) } label: {
                    HStack(spacing: 12) {
                        CoverView(
                            coverID: artist.resolvedCoverID,
                            pipeline: store.library.imagePipeline,
                            http: store.library.http,
                            size: 46,
                            cornerRadius: 23,
                            requestPixelSize: 180
                        )
                        VStack(alignment: .leading, spacing: 2) {
                            Text(artist.name)
                                .font(.body.weight(.medium))
                                .foregroundStyle(YinqiTheme.primary)
                                .lineLimit(1)
                            if let count = artist.albumCount, count > 0 {
                                Text("\(count) 张专辑")
                                    .font(.caption.monospacedDigit())
                                    .foregroundStyle(YinqiTheme.secondary)
                            }
                        }
                        Spacer()
                        Image(systemName: "chevron.right")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(YinqiTheme.tertiary)
                    }
                    .padding(.vertical, 4)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .contextMenu {
                    let pinned = store.isPinned(kind: .artist, id: artist.id)
                    Button {
                        store.togglePin(kind: .artist, id: artist.id, title: artist.name, subtitle: "歌手", coverID: artist.resolvedCoverID)
                    } label: {
                        Label(pinned ? "取消置顶" : "置顶到曲库", systemImage: pinned ? "pin.slash" : "pin")
                    }
                }
                .listRowBackground(Color.clear)
                .listRowSeparatorTint(YinqiTheme.hairline)
            }
        }
        .listStyle(.plain)
        .scrollContentBackground(.hidden)
        .scrollEdgeEffectStyle(.soft, for: .top)
        .scrollEdgeEffectStyle(.soft, for: .bottom)
        .safeAreaPadding(.bottom, 100)
        .overlay {
            if artists.isEmpty {
                ContentUnavailableView(
                    store.allArtists.isEmpty ? "暂无歌手" : "没有匹配的歌手",
                    systemImage: store.allArtists.isEmpty ? "music.mic" : "magnifyingglass"
                )
            }
        }
        .navigationTitle("歌手")
        .searchable(text: $filterText, prompt: "筛选歌手")
    }
}

struct PlaylistsListView: View {
    @Bindable var store: YinqiStore
    @State private var showCreateAlert = false
    @State private var newPlaylistName = ""
    @State private var deletingPlaylist: Playlist?

    var body: some View {
        List {
            ForEach(store.allPlaylists) { playlist in
                let firstCover = store.playlistCovers[playlist.id] ?? playlist.coverArt
                Button { store.router.push(.playlist(id: playlist.id)) } label: {
                    HStack(spacing: 12) {
                        CoverView(
                            coverID: firstCover,
                            pipeline: store.library.imagePipeline,
                            http: store.library.http,
                            size: 52,
                            cornerRadius: 9,
                            requestPixelSize: 180
                        )
                        VStack(alignment: .leading, spacing: 3) {
                            Text(playlist.name)
                                .font(.body.weight(.medium))
                                .foregroundStyle(YinqiTheme.primary)
                                .lineLimit(1)
                            if let count = playlist.songCount {
                                Text("\(count) 首")
                                    .font(.caption.monospacedDigit())
                                    .foregroundStyle(YinqiTheme.secondary)
                            }
                        }
                        Spacer()
                        Image(systemName: "chevron.right")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(YinqiTheme.tertiary)
                    }
                    .padding(.vertical, 4)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .swipeActions(edge: .trailing, allowsFullSwipe: false) {
                    Button(role: .destructive) {
                        deletingPlaylist = playlist
                    } label: {
                        Label("删除", systemImage: "trash")
                    }
                }
                .contextMenu {
                    let pinned = store.isPinned(kind: .playlist, id: playlist.id)
                    Button {
                        store.togglePin(
                            kind: .playlist,
                            id: playlist.id,
                            title: playlist.name,
                            subtitle: "歌单 · \(playlist.songCount ?? 0) 首",
                            coverID: firstCover
                        )
                    } label: {
                        Label(pinned ? "取消置顶" : "置顶到曲库", systemImage: pinned ? "pin.slash" : "pin")
                    }
                    Button(role: .destructive) {
                        deletingPlaylist = playlist
                    } label: {
                        Label("删除歌单", systemImage: "trash")
                    }
                }
                .listRowBackground(Color.clear)
                .listRowSeparatorTint(YinqiTheme.hairline)
            }
        }
        .listStyle(.plain)
        .scrollContentBackground(.hidden)
        .scrollEdgeEffectStyle(.soft, for: .top)
        .scrollEdgeEffectStyle(.soft, for: .bottom)
        .safeAreaPadding(.bottom, 100)
        .overlay {
            if store.allPlaylists.isEmpty {
                ContentUnavailableView {
                    Label("还没有歌单", systemImage: "music.note.list")
                } actions: {
                    Button("新建歌单") {
                        newPlaylistName = ""
                        showCreateAlert = true
                    }
                }
            }
        }
        .navigationTitle("歌单")
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Button {
                    newPlaylistName = ""
                    showCreateAlert = true
                } label: {
                    Image(systemName: "plus")
                        .font(.system(size: 16, weight: .semibold))
                        .foregroundStyle(YinqiTheme.primary)
                }
                .accessibilityLabel("新建歌单")
            }
        }
        .alert("新建歌单", isPresented: $showCreateAlert) {
            TextField("歌单名称", text: $newPlaylistName)
            Button("取消", role: .cancel) {}
            Button("创建") {
                let title = newPlaylistName
                Task { _ = await store.createPlaylist(name: title) }
            }
        }
        .confirmationDialog("删除歌单「\(deletingPlaylist?.name ?? "")」？", isPresented: Binding(
            get: { deletingPlaylist != nil },
            set: { if !$0 { deletingPlaylist = nil } }
        ), titleVisibility: .visible) {
            Button("删除歌单", role: .destructive) {
                if let pl = deletingPlaylist {
                    Task { _ = await store.deletePlaylist(pl) }
                }
                deletingPlaylist = nil
            }
            Button("取消", role: .cancel) { deletingPlaylist = nil }
        }
    }
}
