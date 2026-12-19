import SwiftUI

enum MacOnlineSearchState: Equatable {
    case loading
    case failed
    case complete

    static func resolve(_ online: OnlineSearchBucket) -> Self {
        if online.available == false { return .failed }
        if !online.pending.isEmpty { return .loading }
        let isEmpty = online.tracks.isEmpty && online.artists.isEmpty && online.albums.isEmpty && online.playlists.isEmpty
        return isEmpty && !online.warnings.isEmpty ? .failed : .complete
    }
}

@MainActor
@Observable
final class MacSearchState {
    var onlineTracks: [Song] = []
    var onlineArtists: [OnlineCard] = []
    var onlineAlbums: [OnlineCard] = []
    var onlinePlaylists: [OnlineCard] = []
    var pendingSources: [String] = []
    var warnings: [String] = []
    var onlineState: MacOnlineSearchState = .complete
    var selectedSource: OnlinePlatformSource = .all
    var searchedOnlineFor = ""
    var lastOnlineQuery = ""
    var lastOnlineSource: OnlinePlatformSource = .all
    var generation = 0
    var scrollPosition = ScrollPosition()

    @ObservationIgnored private var onlineSearchTask: Task<Void, Never>?

    var hasOnlineResults: Bool {
        !onlineTracks.isEmpty || !onlineArtists.isEmpty || !onlineAlbums.isEmpty || !onlinePlaylists.isEmpty
    }

    func cancelOnlineSearch(keepingResults: Bool = false) {
        generation += 1
        onlineSearchTask?.cancel()
        onlineSearchTask = nil
        pendingSources = []
        if !keepingResults {
            onlineTracks = []
            onlineArtists = []
            onlineAlbums = []
            onlinePlaylists = []
            warnings = []
            searchedOnlineFor = ""
            lastOnlineQuery = ""
            onlineState = .complete
        }
    }

    func scheduleOnlineSearch(
        query: String,
        immediate: Bool,
        store: YinqiStore,
        currentQuery: @escaping @MainActor () -> String
    ) {
        onlineSearchTask?.cancel()
        generation += 1
        let requestGeneration = generation
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines)

        guard !q.isEmpty else {
            cancelOnlineSearch()
            return
        }
        guard !store.isDemoMode, store.library.signedIn, store.player.network.isOnline else {
            onlineState = .failed
            pendingSources = []
            warnings = [store.isDemoMode ? "演示模式不能搜索全网" : "当前离线或未登录"]
            return
        }

        let source = selectedSource
        if q != lastOnlineQuery || source != lastOnlineSource {
            onlineTracks = []
            onlineArtists = []
            onlineAlbums = []
            onlinePlaylists = []
            warnings = []
            searchedOnlineFor = ""
        }
        onlineState = .loading
        pendingSources = []

        onlineSearchTask = Task { [weak self] in
            guard let self else { return }
            do {
                if !immediate {
                    try await Task.sleep(for: .milliseconds(360))
                }
                try Task.checkCancellation()
                let first = try await store.library.onlineSearch(q, sources: source.rawValue)
                try Task.checkCancellation()
                self.applyOnlineSearchResult(
                    first,
                    expectedQuery: q,
                    expectedSource: source,
                    currentQuery: currentQuery(),
                    generation: requestGeneration
                )

                for _ in 0..<3 where self.onlineState == .loading {
                    try await Task.sleep(for: .milliseconds(1800))
                    try Task.checkCancellation()
                    let followUp = try await store.library.onlineSearch(q, sources: source.rawValue)
                    try Task.checkCancellation()
                    self.applyOnlineSearchResult(
                        followUp,
                        expectedQuery: q,
                        expectedSource: source,
                        currentQuery: currentQuery(),
                        generation: requestGeneration
                    )
                }

                guard requestGeneration == self.generation, !Task.isCancelled else { return }
                if self.onlineState == .loading {
                    self.pendingSources = []
                    self.onlineState = self.hasOnlineResults ? .complete : .failed
                    if !self.hasOnlineResults && self.warnings.isEmpty {
                        self.warnings = ["搜索超时"]
                    }
                }
            } catch {
                guard !Task.isCancelled, requestGeneration == self.generation else { return }
                self.pendingSources = []
                if self.hasOnlineResults {
                    self.onlineState = .complete
                    if !self.warnings.contains(where: { $0.contains("中断") }) {
                        self.warnings.append("搜索中断，已保留先返回的结果")
                    }
                } else {
                    self.onlineState = .failed
                }
            }
        }
    }

    func applyOnlineSearchResult(
        _ res: OnlineSearchResponse,
        expectedQuery: String,
        expectedSource: OnlinePlatformSource,
        currentQuery: String,
        generation requestGeneration: Int
    ) {
        guard requestGeneration == generation else { return }
        guard currentQuery.trimmingCharacters(in: .whitespacesAndNewlines) == expectedQuery else { return }
        guard selectedSource == expectedSource else { return }
        let responseQuery = res.q.trimmingCharacters(in: .whitespacesAndNewlines)
        guard responseQuery.isEmpty || responseQuery == expectedQuery else { return }

        onlineTracks = res.online.tracks
        if expectedSource == .all {
            onlineArtists = res.online.artists
            onlineAlbums = res.online.albums
            onlinePlaylists = res.online.playlists
        } else {
            let provider = expectedSource.rawValue
            onlineArtists = res.online.artists.filter { ($0.provider?.lowercased() ?? "") == provider }
            onlineAlbums = res.online.albums.filter { ($0.provider?.lowercased() ?? "") == provider }
            onlinePlaylists = res.online.playlists.filter { ($0.provider?.lowercased() ?? "") == provider }
        }
        pendingSources = res.online.pending.map { OnlinePlatformSource(rawValue: $0)?.label ?? $0 }
        warnings = res.online.warnings
        searchedOnlineFor = expectedQuery
        lastOnlineQuery = expectedQuery
        lastOnlineSource = expectedSource
        onlineState = .resolve(res.online)
    }
}

/// macOS 搜索页：本地 GRDB 即时结果与全网四类结果分组，搜索状态挂在 MacRootView 上，详情往返不清空。
struct MacSearchView: View {
    @Binding var query: String
    @Binding var domain: String // "all" | "library" | "online"
    let focusToken: Int
    @Bindable var store: YinqiStore
    @Bindable var searchState: MacSearchState
    let onNavigate: (MacDetailRoute) -> Void

    @FocusState private var searchFocused: Bool
    @State private var localSearchResults: (songs: [Song], albums: [Album], artists: [Artist], playlists: [Playlist]) = ([], [], [], [])

    private var trimmedQuery: String { query.trimmingCharacters(in: .whitespacesAndNewlines) }
    private var includesOnline: Bool { domain == "all" || domain == "online" }
    private var isYouTubeLink: Bool { MacYouTubeLinkIngestRow.isYouTubeLink(trimmedQuery) }

    var body: some View {
        let local: (songs: [Song], albums: [Album], artists: [Artist], playlists: [Playlist]) = trimmedQuery.isEmpty
            ? ([], [], [], [])
            : localSearchResults
        let topMatch: Song? = {
            if domain != "online", let firstLocal = local.songs.first { return firstLocal }
            if domain != "library", let firstOnline = searchState.onlineTracks.first { return firstOnline }
            return nil
        }()

        VStack(alignment: .leading, spacing: 14) {
            Text("搜索")
                .font(.system(size: 32, weight: .bold))
                .tracking(-0.7)
                .padding(.horizontal, 36)
                .padding(.top, 44)

            controls(trimmed: trimmedQuery)

            unifiedFilterRow
                .padding(.horizontal, 36)

            ScrollView {
                LazyVStack(alignment: .leading, spacing: 24) {
                    if trimmedQuery.isEmpty {
                        emptyState
                    } else if isYouTubeLink {
                        MacYouTubeLinkIngestRow(url: trimmedQuery, store: store)
                            .id("youtube-link-ingest")
                    } else if domain == "all" {
                        if let topMatch {
                            topMatchSection(song: topMatch, localSongs: local.songs)
                        }
                        let hasLocal = !local.songs.isEmpty || !local.albums.isEmpty || !local.artists.isEmpty || !local.playlists.isEmpty
                        if hasLocal {
                            libraryResults(
                                local: local,
                                trimmed: trimmedQuery,
                                showEmptyPlaceholder: false,
                                compactPreview: true,
                                excludingSongID: topMatch?.id
                            )
                            Rectangle().fill(YinqiTheme.hairline).frame(height: 0.5)
                        }
                        onlineResults(trimmed: trimmedQuery, sectionPrefix: "全网", excludingSongID: topMatch?.id)
                    } else if domain == "library" {
                        libraryResults(local: local, trimmed: trimmedQuery, showEmptyPlaceholder: true)
                    } else {
                        onlineResults(trimmed: trimmedQuery)
                    }
                }
                .padding(.horizontal, 36)
                .padding(.top, 6)
                .padding(.bottom, 96)
                .scrollTargetLayout()
            }
            .scrollPosition($searchState.scrollPosition, anchor: .top)
            .scrollIndicators(.hidden)
        }
        .background(YinqiTheme.canvas)
        .task(id: "\(trimmedQuery)|\(store.catalogRevision)") {
            guard !trimmedQuery.isEmpty, !isYouTubeLink else {
                localSearchResults = ([], [], [], [])
                return
            }
            let fetched = await store.database.searchLocalAsync(query: trimmedQuery, limit: 60)
            guard !Task.isCancelled else { return }
            localSearchResults = fetched
        }
        .task(id: focusToken) {
            try? await Task.sleep(for: .milliseconds(60))
            // 只在应用真正前台活跃时抢焦点：后台测试宿主或非激活状态下抢焦点会卡住事件循环。
            if !Task.isCancelled, NSApplication.shared.isActive { searchFocused = true }
        }
        .onChange(of: query) { _, _ in
            guard includesOnline else { return }
            if isYouTubeLink {
                searchState.cancelOnlineSearch()
                return
            }
            scheduleOnline(immediate: false)
        }
        .onChange(of: domain) { _, newValue in
            guard (newValue == "online" || newValue == "all"), !trimmedQuery.isEmpty, !isYouTubeLink else { return }
            if searchState.lastOnlineQuery != trimmedQuery || searchState.onlineState == .failed {
                scheduleOnline(immediate: true)
            }
        }
        .onChange(of: searchState.selectedSource) { _, _ in
            guard includesOnline, !trimmedQuery.isEmpty, !isYouTubeLink else { return }
            scheduleOnline(immediate: true)
        }
    }

    /// 合并范围切换与平台筛选为紧凑单行（与 iOS 搜索页统一墨白胶囊语法）
    private var unifiedFilterRow: some View {
        let options: [(label: String, targetDomain: String, source: OnlinePlatformSource)] =
            [("全部", "all", .all), ("资料库", "library", .all), ("全网", "online", .all)]
            + OnlinePlatformSource.allCases.filter { $0 != .all }.map { ($0.label, "online", $0) }
        return ScrollView(.horizontal) {
            HStack(spacing: 6) {
                ForEach(options, id: \.label) { option in
                    let active = domain == option.targetDomain && (option.targetDomain == "library" || searchState.selectedSource == option.source)
                    Button {
                        withAnimation(.easeOut(duration: 0.14)) {
                            domain = option.targetDomain
                            searchState.selectedSource = option.source
                        }
                    } label: {
                        Text(option.label)
                            .font(.system(size: 12, weight: active ? .semibold : .medium))
                            .foregroundStyle(active ? YinqiTheme.primaryButtonFg : YinqiTheme.secondary)
                            .padding(.horizontal, 12)
                            .frame(height: 28)
                            .background(active ? YinqiTheme.primaryButtonBg : YinqiTheme.buttonSoft, in: Capsule())
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.vertical, 1)
        }
        .scrollIndicators(.hidden)
    }

    private func controls(trimmed: String) -> some View {
        HStack(spacing: 10) {
            Image(systemName: isYouTubeLink ? "link" : "magnifyingglass")
                .font(.system(size: 14, weight: .medium))
                .foregroundStyle(searchFocused ? YinqiTheme.primary : .secondary)

            TextField(
                domain == "library"
                    ? "搜索曲库歌曲、专辑、艺人或歌单…"
                    : "搜歌名、歌手、专辑，或粘贴 YouTube 链接一键入库…",
                text: $query
            )
            .textFieldStyle(.plain)
            .font(.system(size: 14))
            .focused($searchFocused)
            .onSubmit {
                guard !trimmed.isEmpty, !isYouTubeLink else { return }
                store.recordSearchQuery(trimmed)
                if includesOnline { scheduleOnline(immediate: true) }
            }

            if includesOnline && searchState.onlineState == .loading && !trimmed.isEmpty && !isYouTubeLink {
                ProgressView()
                    .controlSize(.mini)
            }

            if !query.isEmpty {
                Button {
                    query = ""
                    searchState.cancelOnlineSearch()
                } label: {
                    Image(systemName: "xmark.circle.fill")
                        .font(.system(size: 13))
                        .foregroundStyle(.tertiary)
                }
                .buttonStyle(.plain)
                .help("清空")
            }
        }
        .padding(.horizontal, 14)
        .frame(height: 40)
        .background(YinqiTheme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 11, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 11, style: .continuous)
                .strokeBorder(searchFocused ? YinqiTheme.primary.opacity(0.32) : YinqiTheme.hairline, lineWidth: searchFocused ? 1 : 0.5)
        )
        .padding(.horizontal, 36)
    }

    private func topMatchSection(song: Song, localSongs: [Song]) -> some View {
        let isCurrent = store.player.current?.id == song.id
        let pool = (!song.isOnline && !localSongs.isEmpty) ? localSongs : searchState.onlineTracks
        return VStack(alignment: .leading, spacing: 10) {
            Text("最佳匹配")
                .font(.system(size: 14, weight: .semibold))
                .foregroundStyle(YinqiTheme.secondary)

            HStack(spacing: 14) {
                Button {
                    store.recordSearchQuery(trimmedQuery)
                    let list = pool.isEmpty ? [song] : pool
                    let idx = list.firstIndex(where: { $0.id == song.id }) ?? 0
                    store.player.replaceQueue(list, at: idx, playSource: song.isOnline ? "online_search" : "search")
                } label: {
                    HStack(spacing: 14) {
                        CoverView(
                            coverID: song.resolvedCoverID,
                            pipeline: store.library.imagePipeline,
                            http: store.library.http,
                            size: 60,
                            cornerRadius: 10,
                            requestPixelSize: 200
                        )
                        .shadow(color: YinqiTheme.coverShadow, radius: 6, y: 3)

                        VStack(alignment: .leading, spacing: 3) {
                            Text(song.title)
                                .font(.system(size: 17, weight: .bold))
                                .tracking(-0.3)
                                .foregroundStyle(YinqiTheme.primary)
                                .lineLimit(1)
                            let tag = song.isOnline ? (song.displaySourceLabel ?? "全网") : "已在曲库"
                            Text("\(song.artist.isEmpty ? "未知艺人" : song.artist) · \(tag)")
                                .font(.system(size: 12.5))
                                .foregroundStyle(YinqiTheme.secondary)
                                .lineLimit(1)
                        }
                        Spacer(minLength: 8)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)

                if song.isOnline && !song.isAlreadyInLibrary {
                    let submitted = store.ingestedSongIDs.contains(song.id)
                    Button(submitted ? "已提交" : "入库") {
                        if !submitted { store.ingestTrack(song) }
                    }
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(submitted ? YinqiTheme.secondary : YinqiTheme.primary)
                    .padding(.horizontal, 12)
                    .frame(height: 28)
                    .background(YinqiTheme.buttonSoft, in: Capsule())
                    .buttonStyle(.plain)
                    .disabled(submitted)
                }

                Button {
                    store.recordSearchQuery(trimmedQuery)
                    let list = pool.isEmpty ? [song] : pool
                    let idx = list.firstIndex(where: { $0.id == song.id }) ?? 0
                    store.player.replaceQueue(list, at: idx, playSource: song.isOnline ? "online_search" : "search")
                } label: {
                    Image(systemName: isCurrent && store.player.wantsPlayback ? "pause.fill" : "play.fill")
                        .font(.system(size: 12, weight: .bold))
                        .foregroundStyle(YinqiTheme.primaryButtonFg)
                        .offset(x: isCurrent && store.player.wantsPlayback ? 0 : 1)
                        .frame(width: 34, height: 34)
                        .background(YinqiTheme.primaryButtonBg, in: Circle())
                }
                .buttonStyle(.plain)
            }
            .padding(.bottom, 12)
            .overlay(alignment: .bottom) {
                Rectangle().fill(YinqiTheme.hairline).frame(height: 0.5)
            }
        }
        .id("top-match")
    }

    private var emptyState: some View {
        VStack(alignment: .leading, spacing: 24) {
            if !store.recentSearches.isEmpty {
                VStack(alignment: .leading, spacing: 10) {
                    HStack {
                        Text("最近搜索")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(.secondary)
                        Spacer()
                        Button("清空") { store.clearRecentSearches() }
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(YinqiTheme.primary)
                            .buttonStyle(.plain)
                    }
                    ScrollView(.horizontal) {
                        HStack(spacing: 8) {
                            ForEach(store.recentSearches, id: \.self) { term in
                                Button {
                                    query = term
                                    store.recordSearchQuery(term)
                                    if includesOnline { scheduleOnline(immediate: true) }
                                } label: {
                                    Text(term)
                                        .font(.system(size: 12.5))
                                        .foregroundStyle(YinqiTheme.primary)
                                        .padding(.horizontal, 12)
                                        .padding(.vertical, 6)
                                        .background(YinqiTheme.buttonSoft, in: .capsule)
                                }
                                .buttonStyle(.plain)
                                .contextMenu {
                                    Button("删除这条记录", role: .destructive) {
                                        store.removeRecentSearch(term)
                                    }
                                }
                            }
                        }
                    }
                    .scrollIndicators(.hidden)
                }
                .id("recent-searches")
            }

            ContentUnavailableView(
                domain == "library" ? "搜索本地曲库" : "搜索曲库与全网音乐",
                systemImage: "magnifyingglass",
                description: Text(domain == "library" ? "输入歌名、艺人、专辑或歌单，按 ⌘F 随时回来搜索" : "即时检索本地曲库与全网多源，或直接粘贴 YouTube / 音乐链接一键入库")
            )
            .frame(maxWidth: .infinity, minHeight: 280)
            .id("empty-state")
        }
    }

    @ViewBuilder
    private func libraryResults(
        local: (songs: [Song], albums: [Album], artists: [Artist], playlists: [Playlist]),
        trimmed: String,
        showEmptyPlaceholder: Bool = true,
        compactPreview: Bool = false,
        excludingSongID: String? = nil
    ) -> some View {
        let songTitle = showEmptyPlaceholder ? "歌曲" : "曲库歌曲"
        let albumTitle = showEmptyPlaceholder ? "专辑" : "曲库专辑"
        let artistTitle = showEmptyPlaceholder ? "艺人" : "曲库艺人"
        let playlistTitle = showEmptyPlaceholder ? "歌单" : "曲库歌单"
        let filteredSongs = excludingSongID.map { id in local.songs.filter { $0.id != id } } ?? local.songs
        let displayedSongs = compactPreview ? Array(filteredSongs.prefix(5)) : filteredSongs

        if !displayedSongs.isEmpty {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Text(songTitle)
                        .font(.system(size: 17, weight: .semibold))
                    Spacer()
                    if compactPreview && filteredSongs.count > 5 {
                        Button("查看全部 \(local.songs.count) 首") {
                            domain = "library"
                        }
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(YinqiTheme.secondary)
                        .buttonStyle(.plain)
                    }
                }
                MacSongRows(songs: displayedSongs, store: store, playSource: "search", onNavigate: onNavigate)
            }
            .id("library-songs")
        }

        if !local.albums.isEmpty && !compactPreview {
            searchSection(id: "library-albums", title: albumTitle) {
                ScrollView(.horizontal, showsIndicators: false) {
                    LazyHStack(alignment: .top, spacing: 18) {
                        ForEach(local.albums.prefix(12)) { album in
                            MacAlbumCard(album: album, store: store, size: 148) {
                                store.recordSearchQuery(trimmed)
                                onNavigate(.album(id: album.id))
                            }
                        }
                    }
                    .padding(.bottom, 4)
                }
            }
        }

        if !local.artists.isEmpty {
            searchSection(id: "library-artists", title: artistTitle) {
                ScrollView(.horizontal, showsIndicators: false) {
                    LazyHStack(spacing: 10) {
                        ForEach(local.artists.prefix(compactPreview ? 6 : 12)) { artist in
                            Button {
                                store.recordSearchQuery(trimmed)
                                onNavigate(.artist(id: artist.id))
                            } label: {
                                HStack(spacing: 10) {
                                    CoverView(
                                        coverID: artist.resolvedCoverID,
                                        pipeline: store.library.imagePipeline,
                                        http: store.library.http,
                                        size: 32,
                                        cornerRadius: 16
                                    )
                                    Text(artist.name)
                                        .font(.system(size: 12.5, weight: .medium))
                                        .foregroundStyle(YinqiTheme.primary)
                                        .lineLimit(1)
                                }
                                .padding(.leading, 5)
                                .padding(.trailing, 12)
                                .padding(.vertical, 5)
                                .background(YinqiTheme.buttonSoft, in: .capsule)
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
            }
        }

        if !local.playlists.isEmpty && !compactPreview {
            searchSection(id: "library-playlists", title: playlistTitle) {
                VStack(spacing: 0) {
                    ForEach(local.playlists.prefix(12)) { playlist in
                        MacLocalPlaylistSearchRow(playlist: playlist, store: store) {
                            store.recordSearchQuery(trimmed)
                            onNavigate(.playlist(id: playlist.id))
                        }
                        Divider().opacity(0.45).padding(.leading, 58)
                    }
                }
            }
        }

        if showEmptyPlaceholder && local.songs.isEmpty && local.albums.isEmpty && local.artists.isEmpty && local.playlists.isEmpty {
            VStack(spacing: 12) {
                Text("资料库里没有找到「\(trimmed)」")
                    .font(.system(size: 14))
                    .foregroundStyle(.secondary)
                Button {
                    domain = "online"
                    store.recordSearchQuery(trimmed)
                    scheduleOnline(immediate: true)
                } label: {
                    Text("去全网多源搜索「\(trimmed)」")
                        .font(.system(size: 13, weight: .semibold))
                        .padding(.horizontal, 16)
                        .frame(height: 34)
                }
                .buttonStyle(MacAlbumActionStyle())
            }
            .frame(maxWidth: .infinity, minHeight: 220)
            .id("library-no-results")
        }
    }

    @ViewBuilder
    private func onlineResults(trimmed: String, sectionPrefix: String = "", excludingSongID: String? = nil) -> some View {
        if searchState.onlineState == .loading {
            HStack(spacing: 8) {
                ProgressView().controlSize(.mini)
                Text(searchState.pendingSources.isEmpty ? "正在搜索全网多源…" : "正在搜索 \(searchState.pendingSources.joined(separator: "、"))…")
                    .font(.system(size: 12.5))
                    .foregroundStyle(.secondary)
                Spacer()
            }
            .id("online-loading")
        }

        if !searchState.warnings.isEmpty && searchState.hasOnlineResults {
            HStack(spacing: 8) {
                Image(systemName: "exclamationmark.triangle")
                    .font(.system(size: 11))
                    .foregroundStyle(YinqiTheme.secondary)
                Text("部分来源暂时没有返回，已保留成功来源")
                    .font(.system(size: 12))
                    .foregroundStyle(.secondary)
                Spacer()
                Button("重试") {
                    store.recordSearchQuery(trimmed)
                    scheduleOnline(immediate: true)
                }
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(YinqiTheme.primary)
                .buttonStyle(.plain)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .background(YinqiTheme.buttonSoft.opacity(0.72), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
            .id("online-warning")
        }

        let visibleOnlineTracks = excludingSongID.map { id in searchState.onlineTracks.filter { $0.id != id } } ?? searchState.onlineTracks
        if !visibleOnlineTracks.isEmpty {
            searchSection(id: "online-songs", title: "\(sectionPrefix)歌曲") {
                MacSongRows(
                    songs: visibleOnlineTracks,
                    store: store,
                    playSource: "online_search",
                    onNavigate: onNavigate,
                    showsSourceBadge: true,
                    showsAlbumColumn: true
                )
            }
        }

        if !searchState.onlineArtists.isEmpty {
            searchSection(id: "online-artists", title: "\(sectionPrefix)歌手") {
                VStack(spacing: 0) {
                    ForEach(searchState.onlineArtists.prefix(10)) { artist in
                        MacOnlineCardRow(card: artist, circular: true, store: store) {
                            store.recordSearchQuery(trimmed)
                            if let provider = artist.provider, !provider.isEmpty {
                                onNavigate(.onlineArtist(provider: provider, id: artist.id, name: artist.title))
                            }
                        }
                        Divider().opacity(0.45).padding(.leading, 58)
                    }
                }
            }
        }

        if !searchState.onlineAlbums.isEmpty {
            searchSection(id: "online-albums", title: "\(sectionPrefix)专辑") {
                VStack(spacing: 0) {
                    ForEach(searchState.onlineAlbums.prefix(10)) { album in
                        MacOnlineCardRow(card: album, store: store) {
                            store.recordSearchQuery(trimmed)
                            let kind = album.provider?.lowercased() == "youtube" ? "ytm-album" : "album"
                            onNavigate(.onlineCollection(kind: kind, id: album.id, title: album.title, provider: album.provider))
                        }
                        Divider().opacity(0.45).padding(.leading, 58)
                    }
                }
            }
        }

        if !searchState.onlinePlaylists.isEmpty {
            searchSection(id: "online-playlists", title: "\(sectionPrefix)歌单") {
                VStack(spacing: 0) {
                    ForEach(searchState.onlinePlaylists.prefix(10)) { playlist in
                        MacOnlineCardRow(card: playlist, store: store) {
                            store.recordSearchQuery(trimmed)
                            let kind = playlist.provider?.lowercased() == "youtube" ? "ytm-playlist" : "playlist"
                            onNavigate(.onlineCollection(kind: kind, id: playlist.id, title: playlist.title, provider: playlist.provider))
                        }
                        Divider().opacity(0.45).padding(.leading, 58)
                    }
                }
            }
        }

        if searchState.onlineState == .failed && !searchState.hasOnlineResults {
            ContentUnavailableView {
                Label("全网搜索暂不可用", systemImage: "wifi.exclamationmark")
            } description: {
                Text(store.player.network.isOnline ? "在线来源没有成功返回" : "当前离线")
            } actions: {
                Button("重试") {
                    store.recordSearchQuery(trimmed)
                    scheduleOnline(immediate: true)
                }
            }
            .frame(maxWidth: .infinity, minHeight: 220)
            .id("online-failed")
        } else if searchState.onlineState == .complete && !searchState.hasOnlineResults && searchState.searchedOnlineFor == trimmed {
            ContentUnavailableView("未找到「\(trimmed)」", systemImage: "globe")
                .frame(maxWidth: .infinity, minHeight: 220)
                .id("online-no-results")
        } else if searchState.searchedOnlineFor != trimmed && searchState.onlineState != .loading {
            VStack(spacing: 12) {
                Text("按回车开始搜索「\(trimmed)」")
                    .font(.system(size: 14))
                    .foregroundStyle(.secondary)
                Button {
                    store.recordSearchQuery(trimmed)
                    scheduleOnline(immediate: true)
                } label: {
                    Text("立即全网搜索")
                        .font(.system(size: 13, weight: .semibold))
                        .padding(.horizontal, 18)
                        .frame(height: 34)
                }
                .buttonStyle(MacAlbumActionStyle(prominent: true))
            }
            .frame(maxWidth: .infinity, minHeight: 220)
            .id("online-ready")
        }
    }

    private func searchSection<Content: View>(id: String, title: String, @ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(title)
                .font(.system(size: 17, weight: .semibold))
            content()
        }
        .id(id)
    }

    private func scheduleOnline(immediate: Bool) {
        searchState.scheduleOnlineSearch(query: query, immediate: immediate, store: store) {
            query
        }
    }
}

/// 桌面端粘贴 YouTube / 音乐链接一键解析入库（与 iOS `YouTubeLinkIngestRow` 对齐）。
struct MacYouTubeLinkIngestRow: View {
    let url: String
    @Bindable var store: YinqiStore

    @State private var isPlanning = false
    @State private var plan: YouTubePlanResponse?
    @State private var submitted = false
    @State private var plannedURL = ""

    static func isYouTubeLink(_ text: String) -> Bool {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return t.hasPrefix("http") && (t.contains("youtube.com/") || t.contains("youtu.be/"))
    }

    private var cleanURL: String { url.trimmingCharacters(in: .whitespacesAndNewlines) }

    var body: some View {
        HStack(spacing: 14) {
            Image(systemName: "link")
                .font(.system(size: 16, weight: .semibold))
                .foregroundStyle(YinqiTheme.primary)
                .frame(width: 44, height: 44)
                .background(YinqiTheme.buttonSoft, in: RoundedRectangle(cornerRadius: 10, style: .continuous))

            VStack(alignment: .leading, spacing: 3) {
                Text(plan?.resolvedTitle ?? "YouTube / 音乐链接")
                    .font(.system(size: 14.5, weight: .semibold))
                    .foregroundStyle(YinqiTheme.primary)
                    .lineLimit(1)
                if let plan {
                    Text(plan.isAlreadyInLibrary ? "已在曲库 · 可选择重新入库" : (plan.resolvedArtist ?? cleanURL))
                        .font(.system(size: 12))
                        .foregroundStyle(YinqiTheme.secondary)
                        .lineLimit(1)
                } else {
                    Text(cleanURL)
                        .font(.system(size: 12))
                        .foregroundStyle(YinqiTheme.secondary)
                        .lineLimit(1)
                }
            }

            Spacer(minLength: 12)

            if isPlanning {
                ProgressView().controlSize(.small)
            } else if submitted {
                Text("已提交入库")
                    .font(.system(size: 12.5, weight: .semibold))
                    .foregroundStyle(YinqiTheme.secondary)
            } else {
                Button(plan == nil ? "解析链接" : (plan!.isAlreadyInLibrary ? "重新入库" : "一键入库")) {
                    if plan == nil {
                        Task { await parseAsync(silent: false) }
                    } else {
                        submit()
                    }
                }
                .font(.system(size: 12.5, weight: .semibold))
                .foregroundStyle(YinqiTheme.primaryButtonFg)
                .padding(.horizontal, 16)
                .frame(height: 32)
                .background(YinqiTheme.primaryButtonBg, in: Capsule())
                .buttonStyle(.plain)
            }
        }
        .padding(.vertical, 12)
        .overlay(alignment: .bottom) {
            Rectangle().fill(YinqiTheme.hairline).frame(height: 0.5)
        }
        .task(id: cleanURL) {
            if plannedURL != cleanURL {
                plan = nil
                submitted = false
                plannedURL = cleanURL
            }
            guard plan == nil, !submitted, !cleanURL.isEmpty,
                  store.library.signedIn, store.player.network.isOnline, !store.isDemoMode else { return }
            try? await Task.sleep(for: .milliseconds(280))
            guard !Task.isCancelled else { return }
            await parseAsync(silent: true)
        }
    }

    private func parseAsync(silent: Bool) async {
        guard !isPlanning else { return }
        let targetURL = cleanURL
        isPlanning = true
        defer { isPlanning = false }
        if let p = try? await store.library.youtubePlan(url: targetURL) {
            guard !Task.isCancelled, cleanURL == targetURL else { return }
            plan = p
        } else if !silent {
            store.showToast("链接解析失败")
        }
    }

    private func submit() {
        guard let plan else { return }
        let title = plan.resolvedTitle ?? ""
        let artist = plan.resolvedArtist ?? ""
        Task {
            if let res = try? await store.library.ingestYouTube(
                url: cleanURL, title: title, artist: artist, force: plan.isAlreadyInLibrary
            ), res.ok != false {
                submitted = true
                store.showToast("已提交入库，可在左下「入库」查看进度")
                await store.refreshIngestJobs()
            } else {
                store.showToast("入库提交失败")
            }
        }
    }
}

private struct MacLocalPlaylistSearchRow: View {
    let playlist: Playlist
    @Bindable var store: YinqiStore
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            HStack(spacing: 12) {
                CoverView(
                    coverID: store.playlistCovers[playlist.id] ?? playlist.coverArt,
                    pipeline: store.library.imagePipeline,
                    http: store.library.http,
                    size: 44,
                    cornerRadius: 7,
                    requestPixelSize: 132
                )
                VStack(alignment: .leading, spacing: 2) {
                    Text(playlist.name)
                        .font(.system(size: 13.5, weight: .medium))
                        .foregroundStyle(YinqiTheme.primary)
                        .lineLimit(1)
                    Text("\(playlist.songCount ?? 0) 首歌曲")
                        .font(.system(size: 11.5).monospacedDigit())
                        .foregroundStyle(.secondary)
                }
                Spacer()
                Image(systemName: "chevron.right")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(.tertiary)
            }
            .padding(.vertical, 7)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}

private struct MacOnlineCardRow: View {
    let card: OnlineCard
    var circular = false
    @Bindable var store: YinqiStore
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            HStack(spacing: 12) {
                CoverView(
                    coverID: card.coverArt,
                    pipeline: store.library.imagePipeline,
                    http: store.library.http,
                    size: 44,
                    cornerRadius: circular ? 22 : 7,
                    requestPixelSize: 132
                )
                VStack(alignment: .leading, spacing: 2) {
                    Text(card.title)
                        .font(.system(size: 13.5, weight: .medium))
                        .foregroundStyle(YinqiTheme.primary)
                        .lineLimit(1)
                    Text(card.artist ?? card.subtitle ?? card.sourceLabel ?? "在线结果")
                        .font(.system(size: 11.5))
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }
                Spacer(minLength: 12)
                if let source = card.sourceLabel, !source.isEmpty {
                    Text(source)
                        .font(.system(size: 10.5, weight: .medium))
                        .foregroundStyle(.secondary)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 3)
                        .background(Color.primary.opacity(0.045), in: .capsule)
                }
                Image(systemName: "chevron.right")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(.tertiary)
            }
            .padding(.vertical, 7)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}

/// A2 需要的最小在线歌手页：只凭 provider + 在线 ID 拉取，不把远端 ID 当成本地艺人。
struct MacOnlineArtistDetailView: View {
    let provider: String
    let onlineID: String
    let fallbackName: String
    let filter: String
    @Bindable var store: YinqiStore
    let onNavigate: (MacDetailRoute) -> Void

    @State private var songs: [Song] = []
    @State private var albums: [MergedArtistAlbum] = []
    @State private var photoRef: String?
    @State private var bioText = ""
    @State private var displayName = ""
    @State private var stats: ArtistPageStats?
    @State private var isLoading = false
    @State private var errorMessage: String?

    private var shownName: String { displayName.isEmpty ? fallbackName : displayName }
    private var shownSongs: [Song] {
        let q = filter.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty else { return songs }
        return songs.filter {
            $0.title.localizedCaseInsensitiveContains(q)
                || $0.artist.localizedCaseInsensitiveContains(q)
                || $0.album.localizedCaseInsensitiveContains(q)
        }
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 26) {
                HStack(alignment: .bottom, spacing: 24) {
                    CoverView(
                        coverID: photoRef,
                        pipeline: store.library.imagePipeline,
                        http: store.library.http,
                        size: 168,
                        cornerRadius: 84,
                        requestPixelSize: 420
                    )
                    .shadow(color: .black.opacity(0.12), radius: 14, y: 7)

                    VStack(alignment: .leading, spacing: 8) {
                        Spacer(minLength: 0)
                        Text(shownName)
                            .font(.system(size: 30, weight: .bold))
                            .tracking(-0.6)
                            .lineLimit(2)
                        HStack(spacing: 7) {
                            Text(OnlinePlatformSource(rawValue: provider.lowercased())?.label ?? provider)
                            if let stats {
                                Text("· \(stats.songs) 首歌曲")
                                if stats.inLibrary > 0 { Text("· 曲库已有 \(stats.inLibrary) 首") }
                            }
                            if isLoading { ProgressView().controlSize(.mini) }
                        }
                        .font(.system(size: 12.5))
                        .foregroundStyle(.secondary)

                        HStack(spacing: 12) {
                            Button {
                                if !songs.isEmpty { store.player.replaceQueue(songs, at: 0, playSource: "online_artist") }
                            } label: {
                                Label("播放", systemImage: "play.fill")
                                    .font(.system(size: 14, weight: .semibold))
                                    .frame(width: 112, height: 34)
                            }
                            .buttonStyle(MacAlbumActionStyle(prominent: true))
                            .disabled(songs.isEmpty)

                            Button {
                                if !songs.isEmpty { store.player.replaceQueue(songs, at: 0, shuffled: true, playSource: "online_artist") }
                            } label: {
                                Image(systemName: "shuffle")
                                    .font(.system(size: 13.5, weight: .semibold))
                                    .frame(width: 34, height: 34)
                            }
                            .buttonStyle(MacAlbumActionStyle())
                            .disabled(songs.isEmpty)
                        }
                        .padding(.top, 5)
                    }
                    Spacer(minLength: 0)
                }
                .padding(.top, 8)

                if isLoading && songs.isEmpty && albums.isEmpty {
                    ProgressView("正在读取歌手作品…")
                        .frame(maxWidth: .infinity, minHeight: 220)
                } else if let errorMessage, songs.isEmpty && albums.isEmpty {
                    ContentUnavailableView {
                        Label("暂时读不到这位歌手", systemImage: "exclamationmark.triangle")
                    } description: {
                        Text(errorMessage)
                    } actions: {
                        Button("重试") { Task { await load() } }
                    }
                    .frame(maxWidth: .infinity, minHeight: 220)
                } else {
                    if shownSongs.isEmpty && !songs.isEmpty {
                        ContentUnavailableView("没有匹配的歌曲", systemImage: "line.3.horizontal.decrease.circle")
                            .frame(maxWidth: .infinity, minHeight: 180)
                    } else if !shownSongs.isEmpty {
                        VStack(alignment: .leading, spacing: 12) {
                            Text("歌曲")
                                .font(.system(size: 17, weight: .semibold))
                            MacSongRows(
                                songs: shownSongs,
                                store: store,
                                playSource: "online_artist",
                                onNavigate: onNavigate,
                                showsSourceBadge: true,
                                showsAlbumColumn: true
                            )
                        }
                    }

                    if !albums.isEmpty {
                        VStack(alignment: .leading, spacing: 12) {
                            Text("专辑")
                                .font(.system(size: 17, weight: .semibold))
                            LazyVGrid(columns: [GridItem(.adaptive(minimum: 150, maximum: 210), spacing: 20)], spacing: 20) {
                                ForEach(Array(albums.enumerated()), id: \.offset) { _, album in
                                    onlineAlbumCard(album)
                                }
                            }
                        }
                    }

                    if !bioText.isEmpty {
                        VStack(alignment: .leading, spacing: 8) {
                            Text("简介")
                                .font(.system(size: 17, weight: .semibold))
                            Text(bioText)
                                .font(.system(size: 13))
                                .foregroundStyle(.secondary)
                                .lineSpacing(5)
                        }
                    }
                }
            }
            .padding(.horizontal, 36)
            .padding(.top, 4)
            .padding(.bottom, 96)
        }
        .scrollIndicators(.hidden)
        .background(YinqiTheme.canvas)
        .task(id: "\(provider):\(onlineID)") {
            await load()
        }
    }

    private func onlineAlbumCard(_ album: MergedArtistAlbum) -> some View {
        Button {
            if album.inLibrary {
                onNavigate(.album(id: album.id))
            } else {
                let kind = album.provider?.lowercased() == "youtube" ? "ytm-album" : "album"
                onNavigate(.onlineCollection(kind: kind, id: album.id, title: album.name, provider: album.provider))
            }
        } label: {
            VStack(alignment: .leading, spacing: 7) {
                ZStack(alignment: .topTrailing) {
                    FlexibleCoverView(
                        coverID: album.resolvedCoverID,
                        pipeline: store.library.imagePipeline,
                        http: store.library.http,
                        cornerRadius: 10,
                        requestPixelSize: 380
                    )
                    .shadow(color: YinqiTheme.coverShadow, radius: 6, y: 3)
                    if album.inLibrary {
                        Text("曲库")
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(.white)
                            .padding(.horizontal, 7)
                            .padding(.vertical, 3)
                            .background(.black.opacity(0.62), in: .capsule)
                            .padding(7)
                    }
                }
                Text(album.name)
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(YinqiTheme.primary)
                    .lineLimit(1)
                Text(album.releaseDate ?? (album.year.map(String.init) ?? ""))
                    .font(.system(size: 11).monospacedDigit())
                    .foregroundStyle(.secondary)
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private func load() async {
        guard store.library.signedIn, store.player.network.isOnline else {
            errorMessage = "当前离线或未登录"
            return
        }
        isLoading = true
        errorMessage = nil
        defer { isLoading = false }
        do {
            let first = try await store.library.artistOnline(
                libraryID: nil,
                provider: provider,
                onlineID: onlineID,
                name: fallbackName,
                deep: false
            )
            try Task.checkCancellation()
            apply(first, overwriteEmpty: first.available != false)
            if first.hasMore == true {
                let deep = try await store.library.artistOnline(
                    libraryID: nil,
                    provider: provider,
                    onlineID: onlineID,
                    name: fallbackName,
                    deep: true
                )
                try Task.checkCancellation()
                apply(deep, overwriteEmpty: false)
            }
            if songs.isEmpty && albums.isEmpty {
                errorMessage = "这个来源暂时没有返回可播放的作品"
            }
        } catch {
            if !Task.isCancelled {
                errorMessage = "在线歌手服务暂时不可用"
            }
        }
    }

    private func apply(_ res: MergedArtistResponse, overwriteEmpty: Bool) {
        if !res.songs.isEmpty || overwriteEmpty { songs = res.songs }
        if !res.albums.isEmpty || overwriteEmpty { albums = res.albums }
        if let photo = res.photo, !photo.isEmpty { photoRef = photo }
        if let bio = res.bio, !bio.isEmpty { bioText = bio }
        if let name = res.name, !name.isEmpty { displayName = name }
        if let stats = res.stats { self.stats = stats }
    }
}
