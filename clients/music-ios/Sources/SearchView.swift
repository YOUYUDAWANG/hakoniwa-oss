import SwiftUI

enum YinqiSearchScope: String, CaseIterable, Identifiable {
    case all = "全部"
    case local = "曲库"
    case online = "全网"
    var id: String { rawValue }
}

enum OnlineSearchState: Equatable {
    case loading
    case failed
    case complete

    static func resolve(_ online: OnlineSearchBucket) -> Self {
        if online.available == false { return .failed }
        if !online.pending.isEmpty { return .loading }
        let isEmpty = online.tracks.isEmpty && online.artists.isEmpty && online.albums.isEmpty && online.playlists.isEmpty
        return isEmpty && !online.warnings.isEmpty ? .failed : .complete
    }

    func showsNoResults(scope: YinqiSearchScope, hasLocal: Bool, hasOnline: Bool) -> Bool {
        switch scope {
        case .local: !hasLocal
        case .online: self == .complete && !hasOnline
        case .all: self == .complete && !hasLocal && !hasOnline
        }
    }
}

struct SearchView: View {
    @Bindable var store: YinqiStore
    @State private var query = ""
    @State private var scope: YinqiSearchScope = .all

    // Local FTS5 instant results (<20ms, works offline)
    @State private var songs: [Song] = []
    @State private var albums: [Album] = []
    @State private var artists: [Artist] = []
    @State private var playlists: [Playlist] = []

    // Live multi-source online search (/api/music/online/search)
    @State private var selectedSource: OnlinePlatformSource = .all
    @State private var onlineTracks: [Song] = []
    @State private var onlineArtists: [OnlineCard] = []
    @State private var onlineAlbums: [OnlineCard] = []
    @State private var onlinePlaylists: [OnlineCard] = []
    @State private var hasHiddenCrossSourceCollections = false
    @State private var pendingSources: [String] = []
    @State private var onlineState: OnlineSearchState = .complete
    @State private var onlineSearchTask: Task<Void, Never>?
    @State private var skipNextDebounceSearch = false
    @State private var lastOnlineQuery = ""
    @State private var lastOnlineSource: OnlinePlatformSource = .all

    private var trimmedQuery: String { query.trimmingCharacters(in: .whitespacesAndNewlines) }

    var body: some View {
        Group {
            if trimmedQuery.isEmpty {
                ScrollViewReader { proxy in
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 22) {
                            Color.clear
                                .frame(height: 1)
                                .id("search-top")

                            if !store.recentSearches.isEmpty {
                                recentSearchPills
                                    .padding(.horizontal, 20)
                            }

                            // 无框细线快捷入口：干净暖纸排版，不套灰底方盒
                            VStack(spacing: 0) {
                                Rectangle().fill(YinqiTheme.hairline).frame(height: 0.5)
                                Button {
                                    store.router.showsMoodSheet = true
                                } label: {
                                    searchQuickTile(icon: "sparkles", title: "按心情听", subtitle: "情绪调频电台")
                                }
                                .buttonStyle(.plain)
                                Rectangle().fill(YinqiTheme.hairline).frame(height: 0.5).padding(.leading, 36)
                                Button {
                                    store.router.push(.songArtGallery)
                                } label: {
                                    searchQuickTile(icon: "photo.artframe", title: "曲绘画册", subtitle: "浏览收藏的每一张曲绘")
                                }
                                .buttonStyle(.plain)
                                Rectangle().fill(YinqiTheme.hairline).frame(height: 0.5)
                            }
                            .padding(.horizontal, 20)
                        }
                        .padding(.top, 8)
                        .padding(.bottom, 140)
                    }
                    .scrollIndicators(.hidden)
                    .scrollEdgeEffectStyle(.soft, for: .top)
                    .scrollEdgeEffectStyle(.soft, for: .bottom)
                    .onChange(of: store.router.scrollToTopToken) {
                        if store.router.selectedTab == .search {
                            withAnimation(.snappy(duration: 0.28)) {
                                proxy.scrollTo("search-top", anchor: .top)
                            }
                        }
                    }
                }
            } else {
                List {
                    if isYouTubeLink {
                        YouTubeLinkIngestRow(url: query, store: store)
                            .listRowBackground(Color.clear)
                            .listRowSeparator(.hidden)
                    }

                    filterRow
                        .listRowInsets(EdgeInsets(top: 4, leading: 0, bottom: 4, trailing: 0))
                        .listRowBackground(Color.clear)
                        .listRowSeparator(.hidden)

                    if let topSong = topMatchSong {
                        Section("最佳匹配") {
                            topMatchRow(song: topSong)
                                .listRowBackground(Color.clear)
                                .listRowSeparator(.hidden)
                        }
                    }

                    if onlineState == .loading && scope != .local {
                        HStack(spacing: 8) {
                            ProgressView().controlSize(.small)
                            Text(pendingSources.isEmpty ? "正在搜索…" : "正在搜索 \(pendingSources.joined(separator: "、"))…")
                                .font(.caption)
                                .foregroundStyle(YinqiTheme.secondary)
                        }
                        .listRowBackground(Color.clear)
                        .listRowSeparator(.hidden)
                    }

                    if scope != .online {
                        localResultsSections
                    }

                    if scope != .local {
                        onlineResultsSections
                    }

                    if onlineState == .failed && scope != .local {
                        ContentUnavailableView {
                            Label("全网搜索暂不可用", systemImage: "wifi.exclamationmark")
                        } actions: {
                            Button("重试") { scheduleOnlineSearch(query, immediate: true) }
                        }
                        .listRowBackground(Color.clear)
                        .listRowSeparator(.hidden)
                    }

                    if noResultsAtAll && !isYouTubeLink {
                        Text("没找到「\(trimmedQuery)」")
                            .font(.subheadline)
                            .foregroundStyle(YinqiTheme.secondary)
                            .frame(maxWidth: .infinity)
                            .padding(.top, 48)
                            .listRowBackground(Color.clear)
                            .listRowSeparator(.hidden)
                    }
                }
                .listStyle(.plain)
                .scrollContentBackground(.hidden)
                .scrollEdgeEffectStyle(.soft, for: .top)
                .scrollEdgeEffectStyle(.soft, for: .bottom)
                .safeAreaPadding(.bottom, 120)
            }
        }
        .navigationTitle("搜索")
        .navigationBarTitleDisplayMode(.large)
        .searchable(text: $query, placement: .navigationBarDrawer(displayMode: .always), prompt: "歌名、歌手或链接")
        .onChange(of: query) { _, newValue in
            runLocalSearch(newValue)
            if skipNextDebounceSearch {
                skipNextDebounceSearch = false
                return
            }
            scheduleOnlineSearch(newValue, immediate: false)
        }
        .onSubmit(of: .search) {
            store.recordSearchQuery(query)
            runLocalSearch(query)
            scheduleOnlineSearch(query, immediate: true)
        }
    }

    private var recentSearchPills: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text("最近搜索")
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(YinqiTheme.secondary)
                Spacer()
                Button("清空") { store.clearRecentSearches() }
                    .font(.caption.weight(.medium))
                    .foregroundStyle(YinqiTheme.primary)
            }
            ScrollView(.horizontal) {
                HStack(spacing: 8) {
                    ForEach(store.recentSearches, id: \.self) { term in
                        Button {
                            skipNextDebounceSearch = true
                            query = term
                            runLocalSearch(term)
                            scheduleOnlineSearch(term, immediate: true)
                        } label: {
                            Text(term)
                                .font(.subheadline)
                                .foregroundStyle(YinqiTheme.primary)
                                .padding(.horizontal, 12)
                                .padding(.vertical, 6)
                                .background(YinqiTheme.buttonSoft, in: .capsule)
                        }
                        .buttonStyle(.plain)
                        .contextMenu {
                            Button(role: .destructive) {
                                store.removeRecentSearch(term)
                            } label: {
                                Label("删除此条记录", systemImage: "trash")
                            }
                        }
                    }
                }
            }
            .scrollIndicators(.hidden)
        }
    }

    private var topMatchSong: Song? {
        if scope != .online, let firstLocal = songs.first { return firstLocal }
        if scope != .local, let firstOnline = onlineTracks.first { return firstOnline }
        return nil
    }

    private func searchQuickTile(icon: String, title: String, subtitle: String) -> some View {
        HStack(spacing: 12) {
            Image(systemName: icon)
                .font(.system(size: 16, weight: .semibold))
                .foregroundStyle(YinqiTheme.primary)
                .frame(width: 24, height: 24)
            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(YinqiTheme.primary)
                Text(subtitle)
                    .font(.caption)
                    .foregroundStyle(YinqiTheme.secondary)
            }
            Spacer(minLength: 0)
            Image(systemName: "chevron.right")
                .font(.caption.weight(.semibold))
                .foregroundStyle(YinqiTheme.tertiary)
        }
        .padding(.vertical, 13)
        .contentShape(Rectangle())
    }

    private func topMatchRow(song: Song) -> some View {
        let isCurrent = store.player.current?.id == song.id
        let isUnavailableOffline = !store.player.network.isOnline && !store.cache.isCached(song.id)
        let visiblePool = (scope != .online && !songs.isEmpty) ? songs : onlineTracks
        return HStack(spacing: 10) {
            Button {
                store.recordSearchQuery(query)
                if isCurrent {
                    if !store.player.wantsPlayback { store.player.play() }
                    store.isPlayerPopupOpen = true
                } else {
                    let list = visiblePool.isEmpty ? [song] : visiblePool
                    let idx = list.firstIndex(where: { $0.id == song.id }) ?? 0
                    store.player.replaceQueue(list, at: idx, playSource: song.isOnline ? "online" : "search")
                }
            } label: {
                HStack(spacing: 12) {
                    CoverView(
                        coverID: song.resolvedCoverID,
                        pipeline: store.library.imagePipeline,
                        http: store.library.http,
                        size: 56,
                        cornerRadius: 10,
                        requestPixelSize: 220
                    )
                    .shadow(color: YinqiTheme.coverShadow, radius: 6, y: 3)

                    VStack(alignment: .leading, spacing: 3) {
                        Text(song.title)
                            .font(.system(size: 16, weight: .bold))
                            .foregroundStyle(YinqiTheme.primary)
                            .lineLimit(1)
                        let tag = song.isOnline ? (song.displaySourceLabel ?? "全网") : "已在曲库"
                        Text("歌曲 · \(song.artist.isEmpty ? "未知歌手" : song.artist) · \(tag)")
                            .font(.caption)
                            .foregroundStyle(YinqiTheme.secondary)
                            .lineLimit(1)
                    }
                    Spacer(minLength: 4)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(isUnavailableOffline)

            if song.isOnline && !song.isAlreadyInLibrary {
                let submitted = store.ingestedSongIDs.contains(song.id)
                Button {
                    if !submitted { store.ingestTrack(song) }
                } label: {
                    Text(submitted ? "已提交" : "入库")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(submitted ? YinqiTheme.secondary : YinqiTheme.primary)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 5)
                        .background(YinqiTheme.buttonSoft, in: .capsule)
                }
                .buttonStyle(.plain)
                .disabled(submitted || isUnavailableOffline)
            }

            Menu {
                SongMenuItems(
                    song: song,
                    store: store,
                    context: SongMenuContext(
                        isCurrentPlaying: isCurrent,
                        isPinnedOffline: store.cache.isPinned(song.id),
                        isAlreadyIngested: store.ingestedSongIDs.contains(song.id)
                    )
                )
            } label: {
                Image(systemName: "ellipsis")
                    .font(.system(size: 15, weight: .medium))
                    .foregroundStyle(YinqiTheme.secondary)
                    .frame(width: 34, height: 44)
                    .contentShape(Rectangle())
            }
            .accessibilityLabel("更多操作")
        }
        .opacity(isUnavailableOffline ? 0.36 : 1)
        .padding(.vertical, 8)
        .overlay(alignment: .bottom) {
            Rectangle().fill(YinqiTheme.hairline).frame(height: 0.5)
        }
    }

    private var isYouTubeLink: Bool { YouTubeLinkIngestRow.isYouTubeLink(query) }

    /// One row of filters: everything, library only, all online, or a single online platform.
    private var filterRow: some View {
        let options: [(label: String, scope: YinqiSearchScope, source: OnlinePlatformSource)] =
            [("全部", .all, .all), ("曲库", .local, .all), ("全网", .online, .all)]
            + OnlinePlatformSource.allCases.filter { $0 != .all }.map { ($0.label, .online, $0) }
        return ScrollView(.horizontal) {
            HStack(spacing: 8) {
                ForEach(options, id: \.label) { option in
                    let active = scope == option.scope && (option.scope == .local || selectedSource == option.source)
                    Button {
                        let sourceChanged = selectedSource != option.source
                        scope = option.scope
                        selectedSource = option.source
                        if option.scope != .local && (sourceChanged || lastOnlineQuery != trimmedQuery || onlineState == .failed) {
                            scheduleOnlineSearch(query, immediate: true)
                        }
                    } label: {
                        Text(option.label)
                            .font(.caption.weight(active ? .semibold : .medium))
                            .foregroundStyle(active ? YinqiTheme.primaryButtonFg : YinqiTheme.primary)
                            .padding(.horizontal, 12)
                            .padding(.vertical, 6)
                            .background(active ? YinqiTheme.primaryButtonBg : YinqiTheme.buttonSoft, in: .capsule)
                    }
                    .buttonStyle(.plain)
                }
            }
        }
        .contentMargins(.horizontal, 20, for: .scrollContent)
        .scrollIndicators(.hidden)
    }

    private var noResultsAtAll: Bool {
        onlineState.showsNoResults(
            scope: scope,
            hasLocal: !songs.isEmpty || !albums.isEmpty || !artists.isEmpty || !playlists.isEmpty,
            hasOnline: !onlineTracks.isEmpty || !onlineArtists.isEmpty || !onlineAlbums.isEmpty || !onlinePlaylists.isEmpty
        )
    }

    @ViewBuilder
    private var localResultsSections: some View {
        let remainingLocalSongs: [Song] = {
            guard let topID = topMatchSong?.id else { return songs }
            return songs.filter { $0.id != topID }
        }()
        if !remainingLocalSongs.isEmpty {
            Section("曲库歌曲") {
                let visibleSongs = Array(remainingLocalSongs.prefix(20))
                ForEach(Array(visibleSongs.enumerated()), id: \.element.id) { idx, song in
                    SongRow(song: song, store: store, playSource: "search") {
                        store.recordSearchQuery(query)
                        store.player.replaceQueue(visibleSongs, at: idx, playSource: "search")
                    }
                    .listRowBackground(Color.clear)
                    .listRowSeparatorTint(YinqiTheme.hairline)
                }
            }
        }

        if !albums.isEmpty {
            Section("专辑") {
                ForEach(albums) { album in
                    Button {
                        store.recordSearchQuery(query)
                        store.router.push(.album(id: album.id))
                    } label: {
                        HStack(spacing: 12) {
                            CoverView(
                                coverID: album.resolvedCoverID,
                                pipeline: store.library.imagePipeline,
                                http: store.library.http,
                                size: 46,
                                cornerRadius: 7,
                                requestPixelSize: 160
                            )
                            .shadow(color: YinqiTheme.coverShadow, radius: 3, y: 1)
                            VStack(alignment: .leading, spacing: 2) {
                                Text(album.name).font(.body.weight(.medium)).foregroundStyle(YinqiTheme.primary).lineLimit(1)
                                Text(album.artist).font(.footnote).foregroundStyle(YinqiTheme.secondary).lineLimit(1)
                            }
                            Spacer()
                        }
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .listRowBackground(Color.clear)
                    .listRowSeparatorTint(YinqiTheme.hairline)
                }
            }
        }

        if !artists.isEmpty {
            Section("曲库歌手") {
                ForEach(artists) { artist in
                    Button {
                        store.recordSearchQuery(query)
                        store.router.push(.artist(id: artist.id))
                    } label: {
                        HStack(spacing: 12) {
                            CoverView(
                                coverID: artist.resolvedCoverID,
                                pipeline: store.library.imagePipeline,
                                http: store.library.http,
                                size: 42,
                                cornerRadius: 21,
                                requestPixelSize: 160
                            )
                            Text(artist.name).font(.body.weight(.medium)).foregroundStyle(YinqiTheme.primary).lineLimit(1)
                            Spacer()
                        }
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .listRowBackground(Color.clear)
                    .listRowSeparatorTint(YinqiTheme.hairline)
                }
            }
        }

        if !playlists.isEmpty {
            Section("歌单") {
                ForEach(playlists) { playlist in
                    Button {
                        store.recordSearchQuery(query)
                        store.router.push(.playlist(id: playlist.id))
                    } label: {
                        HStack {
                            Text(playlist.name).font(.body.weight(.medium)).foregroundStyle(YinqiTheme.primary).lineLimit(1)
                            Spacer()
                            if let c = playlist.songCount {
                                Text("\(c) 首").font(.caption.monospacedDigit()).foregroundStyle(YinqiTheme.secondary)
                            }
                        }
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .listRowBackground(Color.clear)
                    .listRowSeparatorTint(YinqiTheme.hairline)
                }
            }
        }
    }

    @ViewBuilder
    private var onlineResultsSections: some View {
        if !onlineArtists.isEmpty {
            Section("全网歌手") {
                ForEach(onlineArtists.prefix(6)) { artist in
                    Button {
                        store.recordSearchQuery(query)
                        if let prov = artist.provider, !prov.isEmpty {
                            store.router.push(.onlineArtist(provider: prov, id: artist.id, name: artist.title))
                        } else {
                            store.openArtistByName(artist.title, fromPlayer: false)
                        }
                    } label: {
                        HStack(spacing: 12) {
                            CoverView(
                                coverID: artist.coverArt,
                                pipeline: store.library.imagePipeline,
                                http: store.library.http,
                                size: 42,
                                cornerRadius: 21,
                                requestPixelSize: 160
                            )
                            VStack(alignment: .leading, spacing: 2) {
                                Text(artist.title).font(.body.weight(.medium)).foregroundStyle(YinqiTheme.primary).lineLimit(1)
                                if let src = artist.sourceLabel, !src.isEmpty {
                                    Text(src).font(.caption).foregroundStyle(YinqiTheme.secondary)
                                }
                            }
                            Spacer()
                            Image(systemName: "chevron.right").font(.caption).foregroundStyle(YinqiTheme.tertiary)
                        }
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .listRowBackground(Color.clear)
                    .listRowSeparatorTint(YinqiTheme.hairline)
                }
            }
        }

        let remainingOnlineTracks: [Song] = {
            guard let topID = topMatchSong?.id else { return onlineTracks }
            return onlineTracks.filter { $0.id != topID }
        }()
        if !remainingOnlineTracks.isEmpty {
            Section("全网歌曲") {
                let visibleOnline = Array(remainingOnlineTracks.prefix(30))
                ForEach(Array(visibleOnline.enumerated()), id: \.element.id) { idx, song in
                    SongRow(song: song, store: store, playSource: "search") {
                        store.recordSearchQuery(query)
                        store.player.replaceQueue(visibleOnline, at: idx, playSource: "search")
                    }
                    .listRowBackground(Color.clear)
                    .listRowSeparatorTint(YinqiTheme.hairline)
                }
            }
        }

        if !onlineAlbums.isEmpty {
            Section("全网专辑") {
                ForEach(onlineAlbums.prefix(8)) { album in
                    Button {
                        store.recordSearchQuery(query)
                        let kind = album.provider?.lowercased() == "youtube" ? "ytm-album" : "album"
                        store.router.push(.onlineCollection(kind: kind, id: album.id, title: album.title, provider: album.provider))
                    } label: {
                        HStack(spacing: 12) {
                            CoverView(coverID: album.coverArt, pipeline: store.library.imagePipeline,
                                      http: store.library.http, size: 46, cornerRadius: 8, requestPixelSize: 160)
                            VStack(alignment: .leading, spacing: 2) {
                                Text(album.title).font(.body.weight(.medium)).foregroundStyle(YinqiTheme.primary).lineLimit(1)
                                Text(album.artist ?? album.sourceLabel ?? "在线专辑")
                                    .font(.caption).foregroundStyle(YinqiTheme.secondary).lineLimit(1)
                            }
                            Spacer()
                            Image(systemName: "chevron.right").font(.caption).foregroundStyle(YinqiTheme.tertiary)
                        }
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .listRowBackground(Color.clear)
                    .listRowSeparatorTint(YinqiTheme.hairline)
                }
            }
        }

        if !onlinePlaylists.isEmpty {
            Section("全网歌单") {
                ForEach(onlinePlaylists.prefix(8)) { pl in
                    Button {
                        store.recordSearchQuery(query)
                        let kind = pl.provider?.lowercased() == "youtube" ? "ytm-playlist" : "playlist"
                        store.router.push(.onlineCollection(kind: kind, id: pl.id, title: pl.title, provider: pl.provider))
                    } label: {
                        HStack(spacing: 12) {
                            CoverView(coverID: pl.coverArt, pipeline: store.library.imagePipeline,
                                      http: store.library.http, size: 46, cornerRadius: 8, requestPixelSize: 160)
                            VStack(alignment: .leading, spacing: 2) {
                                Text(pl.title).font(.body.weight(.medium)).foregroundStyle(YinqiTheme.primary).lineLimit(1)
                                Text(pl.subtitle ?? pl.sourceLabel ?? "在线歌单")
                                    .font(.caption).foregroundStyle(YinqiTheme.secondary).lineLimit(1)
                            }
                            Spacer()
                            Image(systemName: "chevron.right").font(.caption).foregroundStyle(YinqiTheme.tertiary)
                        }
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .listRowBackground(Color.clear)
                    .listRowSeparatorTint(YinqiTheme.hairline)
                }
            }
        }
        if hasHiddenCrossSourceCollections && onlineAlbums.isEmpty && onlinePlaylists.isEmpty && selectedSource != .all && selectedSource != .netease {
            HStack(spacing: 8) {
                Text("专辑与歌单结果来自网易云")
                    .font(.caption)
                    .foregroundStyle(YinqiTheme.secondary)
                Spacer()
                Button("切回全网") {
                    selectedSource = .all
                    scope = .online
                    scheduleOnlineSearch(query, immediate: true)
                }
                .font(.caption.weight(.semibold))
                .foregroundStyle(YinqiTheme.amber)
                .buttonStyle(.plain)
            }
            .listRowBackground(Color.clear)
            .listRowSeparator(.hidden)
        }
    }

    private func runLocalSearch(_ text: String) {
        let res = store.database.searchLocal(query: text)
        songs = res.songs
        albums = res.albums
        artists = res.artists
        playlists = res.playlists
    }

    private func scheduleOnlineSearch(_ text: String, immediate: Bool) {
        onlineSearchTask?.cancel()
        let q = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if q.isEmpty || YouTubeLinkIngestRow.isYouTubeLink(q) {
            onlineTracks = []
            onlineArtists = []
            onlineAlbums = []
            onlinePlaylists = []
            pendingSources = []
            lastOnlineQuery = ""
            onlineState = .complete
            return
        }
        guard scope != .local, !store.isDemoMode else { return }
        if q != lastOnlineQuery || selectedSource != lastOnlineSource {
            onlineTracks = []
            onlineArtists = []
            onlineAlbums = []
            onlinePlaylists = []
            pendingSources = []
        }
        guard store.library.signedIn, store.player.network.isOnline else {
            onlineState = .failed
            return
        }
        let sourceKey = selectedSource.rawValue
        let targetSource = selectedSource
        onlineState = .loading
        onlineSearchTask = Task {
            do {
                if !immediate { try await Task.sleep(for: .milliseconds(360)) }
                let result = try await store.library.onlineSearch(q, sources: sourceKey)
                try Task.checkCancellation()
                applyOnlineSearchResult(result, expectedQuery: q, expectedSource: targetSource)
                for _ in 0..<3 where onlineState == .loading {
                    try await Task.sleep(for: .milliseconds(1800))
                    let followUp = try await store.library.onlineSearch(q, sources: sourceKey)
                    try Task.checkCancellation()
                    applyOnlineSearchResult(followUp, expectedQuery: q, expectedSource: targetSource)
                }
                if onlineState == .loading {
                    let hasAnyResults = !onlineTracks.isEmpty || !onlineArtists.isEmpty || !onlineAlbums.isEmpty || !onlinePlaylists.isEmpty
                    pendingSources = []
                    onlineState = hasAnyResults ? .complete : .failed
                }
            } catch {
                if !Task.isCancelled { onlineState = .failed }
            }
        }
    }

    @MainActor
    private func applyOnlineSearchResult(
        _ res: OnlineSearchResponse,
        expectedQuery: String,
        expectedSource: OnlinePlatformSource
    ) {
        guard trimmedQuery == expectedQuery, selectedSource == expectedSource else { return }
        if !res.q.isEmpty, res.q.trimmingCharacters(in: .whitespacesAndNewlines) != expectedQuery {
            return
        }
        lastOnlineQuery = expectedQuery
        lastOnlineSource = expectedSource
        if scope == .all {
            let localIDs = Set(songs.map(\.id))
            onlineTracks = res.online.tracks.filter { !localIDs.contains($0.libraryId ?? $0.id) }
        } else {
            onlineTracks = res.online.tracks
        }
        if selectedSource != .all {
            let targetProvider = selectedSource.rawValue
            onlineArtists = res.online.artists.filter { ($0.provider?.lowercased() ?? "") == targetProvider }
            onlineAlbums = res.online.albums.filter { ($0.provider?.lowercased() ?? "") == targetProvider }
            onlinePlaylists = res.online.playlists.filter { ($0.provider?.lowercased() ?? "") == targetProvider }
            hasHiddenCrossSourceCollections = (!res.online.albums.isEmpty && onlineAlbums.isEmpty)
                || (!res.online.playlists.isEmpty && onlinePlaylists.isEmpty)
        } else {
            onlineArtists = res.online.artists
            onlineAlbums = res.online.albums
            onlinePlaylists = res.online.playlists
            hasHiddenCrossSourceCollections = false
        }
        pendingSources = res.online.pending.map { OnlinePlatformSource(rawValue: $0)?.label ?? $0 }
        onlineState = .resolve(res.online)
    }
}
