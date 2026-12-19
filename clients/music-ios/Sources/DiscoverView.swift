import SwiftUI

enum DiscoverSegment: String, CaseIterable, Identifiable {
    case featured = "精选"
    case netease = "网易云"
    case youtube = "YouTube"
    case charts = "榜单"
    var id: String { rawValue }
}

struct DiscoverView: View {
    @Bindable var store: YinqiStore
    @State private var segment: DiscoverSegment = .featured
    @State private var haptic = 0
    @State private var chartCovers: [String: [String]] = [:]
    @State private var chartTopTitles: [String: String] = [:]

    var body: some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 24) {
                    Color.clear
                        .frame(height: 1)
                        .id("discover-top")

                    // 顶部分源胶囊：彻底消灭 10 层无限滚筒，一屏只专心逛一个源
                    ScrollView(.horizontal) {
                        HStack(spacing: 8) {
                            ForEach(DiscoverSegment.allCases) { seg in
                                let active = segment == seg
                                Button {
                                    haptic += 1
                                    withAnimation(.snappy(duration: 0.18, extraBounce: 0)) {
                                        segment = seg
                                    }
                                } label: {
                                    Text(seg.rawValue)
                                        .font(.subheadline.weight(.semibold))
                                        .foregroundStyle(active ? YinqiTheme.primaryButtonFg : YinqiTheme.secondary)
                                        .padding(.horizontal, 14)
                                        .padding(.vertical, 7)
                                        .background(active ? YinqiTheme.primaryButtonBg : YinqiTheme.buttonSoft, in: .capsule)
                                }
                                .buttonStyle(.plain)
                            }
                        }
                        .padding(.horizontal, 20)
                    }
                    .scrollIndicators(.hidden)

                    switch segment {
                    case .featured:
                        featuredSegment
                    case .netease:
                        neteaseContent
                    case .youtube:
                        YouTubeMusicSections(store: store, haptic: $haptic)
                    case .charts:
                        toplistGrid.padding(.horizontal, 20)
                    }
                }
                .padding(.top, 4)
                .padding(.bottom, 128)
            }
            .scrollIndicators(.hidden)
            .scrollEdgeEffectStyle(.soft, for: .top)
            .scrollEdgeEffectStyle(.soft, for: .bottom)
            .refreshable {
                await withTaskGroup(of: Void.self) { group in
                    group.addTask { await store.loadHomeFeed(forceFresh: true) }
                    group.addTask { await store.loadOnlineHome(force: true) }
                    group.addTask { await store.loadYTMHome(force: true) }
                    group.addTask { await store.refreshNeteaseFM(silent: true) }
                    group.addTask { await store.loadBroughtSongs() }
                    group.addTask { await store.loadAudioSimilarRadar(rotateSeed: true) }
                }
            }
            .onChange(of: store.router.scrollToTopToken) {
                if store.router.selectedTab == .discover {
                    withAnimation(.snappy(duration: 0.28)) {
                        proxy.scrollTo("discover-top", anchor: .top)
                    }
                }
            }
        }
        .navigationTitle("发现")
        .navigationBarTitleDisplayMode(.large)
        .task {
            await store.refreshStaleRecommendationsIfNeeded()
            if store.audioSimilarSongs.isEmpty { await store.loadAudioSimilarRadar() }
        }
        .sensoryFeedback(.impact(weight: .light), trigger: haptic)
    }

    @ViewBuilder
    private var featuredSegment: some View {
        if let ytmSec = store.primaryYTMTrackSection {
            trackSection(
                ytmSec.title.isEmpty ? "YouTube Music 推荐" : ytmSec.title,
                tracks: ytmSec.tracks,
                limit: 5,
                playSource: "online",
                primaryActionTitle: store.isLoadingYTMHome ? "刷新中" : "换一批",
                primaryActionIcon: "arrow.clockwise"
            ) {
                haptic += 1
                Task { await store.loadYTMHome(force: true) }
            }
        }

        if !store.neteaseLiveDiscoveryTracks.isEmpty {
            trackSection(
                "网易云漫游",
                tracks: store.neteaseLiveDiscoveryTracks,
                limit: 5,
                playSource: "online",
                primaryActionTitle: store.isRefreshingNeteaseFM ? "刷新中" : "换一批",
                primaryActionIcon: "arrow.clockwise"
            ) {
                haptic += 1
                Task { await store.refreshNeteaseFM() }
            }
        }

        if !store.freshDiscoverSongs.isEmpty {
            trackSection(
                "新发现",
                tracks: store.freshDiscoverSongs,
                limit: 5,
                playSource: "foryou_fresh",
                primaryActionTitle: store.isRefreshingFresh ? "刷新中" : "换一批",
                primaryActionIcon: "arrow.clockwise"
            ) {
                haptic += 1
                Task { await store.refreshFreshDiscovery() }
            }
        }

        if let ytmShelf = store.primaryYTMCardSection {
            onlineCardShelf(
                title: ytmShelf.title.isEmpty ? "YouTube Music 合集" : ytmShelf.title,
                kind: "ytm-playlist",
                items: ytmShelf.items
            )
        }

        if !store.audioSimilarSongs.isEmpty {
            trackSection(
                store.audioSimilarSeedTitle.map { "和〈\($0)〉相似" } ?? "相似歌曲",
                tracks: store.audioSimilarSongs,
                limit: 5,
                playSource: "radio",
                primaryActionTitle: "换一批",
                primaryActionIcon: "arrow.clockwise"
            ) {
                haptic += 1
                Task { await store.loadAudioSimilarRadar(rotateSeed: true) }
            }
        }

        if let brought = store.broughtResponse, !brought.songs.isEmpty {
            trackSection(
                "跨平台推荐",
                tracks: brought.resolvedTracks(in: store.database),
                limit: 4,
                brought: brought.songs,
                playSource: "nijika",
                primaryActionTitle: "全部",
                primaryActionIcon: "chevron.right"
            ) {
                store.router.push(.broughtSongs)
            }
        }

        if store.primaryYTMTrackSection == nil
            && store.neteaseLiveDiscoveryTracks.isEmpty
            && store.freshDiscoverSongs.isEmpty
            && (store.broughtResponse?.songs.isEmpty ?? true)
            && store.audioSimilarSongs.isEmpty {
            if store.isLoadingYTMHome || store.isLoadingOnlineHome {
                ProgressView()
                    .frame(maxWidth: .infinity)
                    .padding(.top, 24)
            } else {
                HStack {
                    Text(store.player.network.isOnline ? "暂时没有精选推荐" : "离线时暂无法加载精选推荐")
                        .font(.subheadline)
                        .foregroundStyle(YinqiTheme.secondary)
                    Spacer()
                    if store.player.network.isOnline {
                        Button("刷新") {
                            Task {
                                await store.refreshLiveRecommendations()
                                await store.loadAudioSimilarRadar(rotateSeed: true)
                            }
                        }
                        .font(.subheadline.weight(.semibold))
                    }
                }
                .padding(.horizontal, 20)
            }
        }

        Button {
            store.router.showsMoodSheet = true
        } label: {
            VStack(spacing: 0) {
                Rectangle().fill(YinqiTheme.hairline).frame(height: 0.5)
                HStack(spacing: 12) {
                    Image(systemName: "sparkles")
                        .font(.system(size: 16, weight: .semibold))
                        .foregroundStyle(YinqiTheme.primary)
                    VStack(alignment: .leading, spacing: 2) {
                        Text("按心情听")
                            .font(.system(size: 17, weight: .bold))
                            .tracking(-0.3)
                            .foregroundStyle(YinqiTheme.primary)
                        Text("按当下情绪一键调频电台")
                            .font(.caption)
                            .foregroundStyle(YinqiTheme.secondary)
                    }
                    Spacer()
                    Image(systemName: "chevron.right")
                        .font(.footnote.weight(.semibold))
                        .foregroundStyle(YinqiTheme.tertiary)
                }
                .padding(.vertical, 15)
                Rectangle().fill(YinqiTheme.hairline).frame(height: 0.5)
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .padding(.horizontal, 20)
    }

    @ViewBuilder
    private var neteaseContent: some View {
        if let home = store.onlineHome, home.available {
            let fmTracks = store.neteaseFMSongs.isEmpty ? home.fm.tracks : store.neteaseFMSongs
            if !fmTracks.isEmpty {
                trackSection(
                    "私人漫游",
                    tracks: fmTracks,
                    limit: 6,
                    playSource: "online",
                    primaryActionTitle: store.isRefreshingNeteaseFM ? "刷新中" : "换一批",
                    primaryActionIcon: "arrow.clockwise"
                ) {
                    haptic += 1
                    Task { await store.refreshNeteaseFM() }
                }
            }
            if !home.daily.tracks.isEmpty {
                trackSection(
                    "网易云日推",
                    tracks: home.daily.tracks,
                    limit: 6,
                    playSource: "online",
                    primaryActionTitle: "播放全部",
                    primaryActionIcon: "play.fill"
                ) {
                    haptic += 1
                    store.player.replaceQueue(home.daily.tracks, at: 0, playSource: "online")
                }
            }
            if !home.daily.items.isEmpty {
                onlineCardShelf(title: "为你推荐歌单", kind: "playlist", items: home.daily.items)
            }
            if !home.myPlaylists.items.isEmpty {
                onlineCardShelf(title: "我的网易云歌单", kind: "playlist", items: home.myPlaylists.items)
            }
            if !home.playlists.items.isEmpty {
                onlineCardShelf(title: "推荐歌单", kind: "playlist", items: home.playlists.items)
            }
            if !home.newAlbums.items.isEmpty {
                onlineCardShelf(title: "日本新碟", kind: "album", items: home.newAlbums.items)
            }
            if !home.newSongs.tracks.isEmpty {
                trackSection(
                    "日本新歌",
                    tracks: home.newSongs.tracks,
                    limit: 5,
                    playSource: "online",
                    primaryActionTitle: "播放全部",
                    primaryActionIcon: "play.fill"
                ) {
                    haptic += 1
                    store.player.replaceQueue(home.newSongs.tracks, at: 0, playSource: "online")
                }
            }
        } else if store.isLoadingOnlineHome {
            ProgressView().frame(maxWidth: .infinity).padding(.top, 24)
        } else {
            HStack {
                Text(store.onlineHome == nil ? "暂无发现内容" : "网易云暂不可用")
                    .font(.subheadline)
                    .foregroundStyle(YinqiTheme.secondary)
                Spacer()
                Button("重试") { Task { await store.loadOnlineHome(force: true) } }
                    .font(.subheadline.weight(.semibold))
            }
            .padding(.horizontal, 20)
        }
    }

    private func trackSection(
        _ title: String,
        tracks: [Song],
        limit: Int,
        brought: [BroughtSong] = [],
        playSource: String? = nil,
        primaryActionTitle: String,
        primaryActionIcon: String,
        primaryAction: @escaping () -> Void
    ) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text(title)
                    .font(.system(size: 20, weight: .bold))
                    .tracking(-0.4)
                    .accessibilityAddTraits(.isHeader)
                Spacer()
                Button(action: primaryAction) {
                    HStack(spacing: 4) {
                        if primaryActionIcon == "chevron.right" {
                            Text(primaryActionTitle)
                                .font(.footnote.weight(.semibold))
                            Image(systemName: primaryActionIcon)
                                .font(.system(size: 10.5, weight: .bold))
                        } else {
                            Image(systemName: primaryActionIcon)
                                .font(.system(size: 10.5, weight: .bold))
                            Text(primaryActionTitle)
                                .font(.footnote.weight(.semibold))
                        }
                    }
                    .foregroundStyle(YinqiTheme.secondary)
                    .padding(.vertical, 6)
                }
                .buttonStyle(.plain)
            }
            DiscoveryTrackList(store: store, tracks: tracks, limit: limit, brought: brought, playSource: playSource, haptic: $haptic)
        }
        .padding(.horizontal, 20)
    }

    private func onlineCardShelf(title: String, kind: String, items: [OnlineCard]) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(title)
                .font(.system(size: 20, weight: .bold))
                .tracking(-0.4)
                .foregroundStyle(YinqiTheme.primary)
                .padding(.horizontal, 20)

            ScrollView(.horizontal) {
                LazyHStack(alignment: .top, spacing: 14) {
                    ForEach(items.prefix(12)) { card in
                        Button {
                            let resolvedKind: String = {
                                if card.provider == "youtube" {
                                    switch (card.type ?? "").lowercased() {
                                    case "album": return "ytm-album"
                                    case "artist": return "ytm-artist"
                                    default: return "ytm-playlist"
                                    }
                                }
                                return kind
                            }()
                            if resolvedKind == "ytm-artist" {
                                store.router.push(.onlineArtist(provider: "youtube", id: card.id, name: card.title))
                            } else {
                                store.router.push(.onlineCollection(kind: resolvedKind, id: card.id, title: card.title, provider: card.provider))
                            }
                        } label: {
                            VStack(alignment: .leading, spacing: 7) {
                                CoverView(
                                    coverID: card.coverArt,
                                    pipeline: store.library.imagePipeline,
                                    http: store.library.http,
                                    size: 152,
                                    cornerRadius: 12,
                                    requestPixelSize: 360
                                )
                                .shadow(color: YinqiTheme.coverShadow, radius: 8, y: 4)
                                Text(card.title)
                                    .font(.system(size: 14, weight: .medium))
                                    .foregroundStyle(YinqiTheme.primary)
                                    .lineLimit(2)
                                if let sub = card.artist ?? card.subtitle, !sub.isEmpty {
                                    Text(sub)
                                        .font(.caption)
                                        .foregroundStyle(YinqiTheme.secondary)
                                        .lineLimit(1)
                                }
                            }
                            .frame(width: 152, alignment: .leading)
                        }
                        .buttonStyle(.plain)
                    }
                }
                .padding(.horizontal, 20)
                .padding(.vertical, 2)
            }
            .scrollIndicators(.hidden)
        }
    }

    private struct ChartBoardSpec: Identifiable {
        let id: String
        let title: String
        let kicker: String
        let tintTop: Color
        let tintBottom: Color
    }

    private var chartBoards: [ChartBoardSpec] {
        [
            ChartBoardSpec(
                id: "3778678",
                title: "热歌榜",
                kicker: "HOT 200",
                tintTop: Color(red: 0.34, green: 0.22, blue: 0.20),
                tintBottom: Color(red: 0.13, green: 0.11, blue: 0.11)
            ),
            ChartBoardSpec(
                id: "3779629",
                title: "新歌榜",
                kicker: "NEW RELEASES",
                tintTop: Color(red: 0.20, green: 0.28, blue: 0.32),
                tintBottom: Color(red: 0.10, green: 0.12, blue: 0.14)
            ),
            ChartBoardSpec(
                id: "60131",
                title: "Oricon 日语榜",
                kicker: "JAPAN WEEKLY",
                tintTop: Color(red: 0.28, green: 0.24, blue: 0.34),
                tintBottom: Color(red: 0.11, green: 0.11, blue: 0.14)
            ),
            ChartBoardSpec(
                id: "71385702",
                title: "ACG 动画榜",
                kicker: "ANIME & GAME",
                tintTop: Color(red: 0.20, green: 0.30, blue: 0.25),
                tintBottom: Color(red: 0.10, green: 0.13, blue: 0.12)
            )
        ]
    }

    private var toplistGrid: some View {
        let cols = [GridItem(.flexible(), spacing: 14), GridItem(.flexible(), spacing: 14)]
        return VStack(alignment: .leading, spacing: 14) {
            Text("排行榜")
                .font(.system(size: 20, weight: .bold))
                .tracking(-0.4)
                .foregroundStyle(YinqiTheme.primary)

            LazyVGrid(columns: cols, spacing: 16) {
                ForEach(chartBoards) { board in
                    let covers = chartCovers[board.id] ?? []
                    let leadTrack = chartTopTitles[board.id]
                    Button {
                        haptic += 1
                        store.router.push(.onlineCollection(kind: "playlist", id: board.id, title: board.title, provider: "netease"))
                    } label: {
                        ZStack(alignment: .bottomLeading) {
                            // 真实曲目 2×2 封面拼贴（加载前或离线时优雅过渡为克制杂志渐变底）
                            if covers.count >= 4 {
                                VStack(spacing: 1.5) {
                                    HStack(spacing: 1.5) {
                                        chartMosaicTile(covers[0])
                                        chartMosaicTile(covers[1])
                                    }
                                    HStack(spacing: 1.5) {
                                        chartMosaicTile(covers[2])
                                        chartMosaicTile(covers[3])
                                    }
                                }
                            } else if let first = covers.first {
                                chartMosaicTile(first)
                            } else {
                                LinearGradient(
                                    colors: [board.tintTop, board.tintBottom],
                                    startPoint: .topLeading,
                                    endPoint: .bottomTrailing
                                )
                            }

                            LinearGradient(
                                stops: [
                                    .init(color: Color.black.opacity(covers.isEmpty ? 0.08 : 0.14), location: 0.0),
                                    .init(color: Color.black.opacity(covers.isEmpty ? 0.18 : 0.36), location: 0.45),
                                    .init(color: Color.black.opacity(0.84), location: 1.0)
                                ],
                                startPoint: .top,
                                endPoint: .bottom
                            )

                            VStack(alignment: .leading, spacing: 4) {
                                Text(board.kicker)
                                    .font(.system(size: 9.5, weight: .bold).monospaced())
                                    .tracking(1.1)
                                    .foregroundStyle(.white.opacity(0.76))
                                Spacer(minLength: 0)
                                Text(board.title)
                                    .font(.system(size: 19, weight: .bold))
                                    .tracking(-0.4)
                                    .foregroundStyle(.white)
                                    .lineLimit(2)
                                if let leadTrack, !leadTrack.isEmpty {
                                    Text("No.1 · \(leadTrack)")
                                        .font(.caption2.weight(.medium))
                                        .foregroundStyle(.white.opacity(0.76))
                                        .lineLimit(1)
                                }
                            }
                            .padding(14)
                        }
                        .aspectRatio(1, contentMode: .fit)
                        .clipShape(.rect(cornerRadius: 16, style: .continuous))
                        .shadow(color: YinqiTheme.coverShadow, radius: 10, y: 5)
                    }
                    .buttonStyle(.plain)
                }
            }
        }
        .task {
            await loadChartArtworkIfNeeded()
        }
    }

    private func chartMosaicTile(_ coverID: String) -> some View {
        FlexibleCoverView(
            coverID: coverID,
            pipeline: store.library.imagePipeline,
            http: store.library.http,
            cornerRadius: 0,
            requestPixelSize: 220
        )
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .clipped()
    }

    private func loadChartArtworkIfNeeded() async {
        guard !store.isDemoMode, store.library.signedIn, store.player.network.isOnline else { return }
        let missing = chartBoards.filter { chartCovers[$0.id] == nil }
        guard !missing.isEmpty else { return }
        await withTaskGroup(of: (String, [String], String?).self) { group in
            for board in missing {
                group.addTask {
                    guard let page = try? await store.library.onlineBrowse(kind: "playlist", id: board.id, provider: "netease", offset: 0) else {
                        return (board.id, [], nil)
                    }
                    var seen = Set<String>()
                    var covers: [String] = []
                    for t in page.tracks {
                        if let c = t.resolvedCoverID, !c.isEmpty, seen.insert(c).inserted {
                            covers.append(c)
                            if covers.count == 4 { break }
                        }
                    }
                    let topTitle = page.tracks.first.map { $0.artist.isEmpty ? $0.title : "\($0.title) - \($0.artist)" }
                    return (board.id, covers, topTitle)
                }
            }
            for await (id, covers, topTitle) in group {
                if !covers.isEmpty {
                    chartCovers[id] = covers
                }
                if let topTitle, !topTitle.isEmpty {
                    chartTopTitles[id] = topTitle
                }
            }
        }
    }
}

/// Detail page for any online playlist, album, or chart (stream immediately + one-tap Ingest to library).
struct OnlineCollectionView: View {
    let kind: String
    let id: String
    let title: String
    let provider: String?
    @Bindable var store: YinqiStore

    @Environment(\.colorScheme) private var colorScheme
    @State private var bucket: OnlinePageBucket?
    @State private var tracks: [Song] = []
    @State private var nextOffset: Int?
    @State private var isLoading = true
    @State private var isLoadingMore = false
    @State private var loadFailed = false
    @State private var headerPalette: ArtworkPalette = .fallback

    private var coverID: String? { tracks.first?.resolvedCoverID }

    var body: some View {
        ZStack(alignment: .top) {
            let tint = colorScheme == .dark ? headerPalette.topLeading : headerPalette.softHeaderTint
            ZStack(alignment: .top) {
                YinqiTheme.canvas
                LinearGradient(
                    stops: [
                        .init(color: tint.opacity(colorScheme == .dark ? 0.50 : 0.28), location: 0.0),
                        .init(color: YinqiTheme.canvas.opacity(0.0), location: 0.60)
                    ],
                    startPoint: .top,
                    endPoint: .bottom
                )
                .frame(height: 460)
            }
            .ignoresSafeArea()
            .allowsHitTesting(false)

            List {
                VStack(spacing: 16) {
                    CoverView(
                        coverID: coverID,
                        pipeline: store.library.imagePipeline,
                        http: store.library.http,
                        size: 224,
                        cornerRadius: 14,
                        requestPixelSize: 560
                    )
                    .shadow(color: Color.black.opacity(colorScheme == .dark ? 0.40 : 0.15), radius: 20, y: 10)

                    VStack(spacing: 5) {
                        Text(bucket?.title?.isEmpty == false ? bucket!.title! : title)
                            .font(.system(size: 22, weight: .bold))
                            .tracking(-0.4)
                            .multilineTextAlignment(.center)
                            .foregroundStyle(YinqiTheme.primary)
                        if let total = bucket?.total, total > tracks.count {
                            Text("已加载 \(tracks.count) / \(total) 首")
                                .font(.caption.monospacedDigit())
                                .foregroundStyle(YinqiTheme.secondary)
                        } else if !tracks.isEmpty {
                            Text("\(tracks.count) 首曲目")
                                .font(.caption.monospacedDigit())
                                .foregroundStyle(YinqiTheme.secondary)
                        }
                    }

                    if !tracks.isEmpty {
                        HStack(spacing: 14) {
                            Button { store.player.replaceQueue(tracks, at: 0, shuffled: true, playSource: "online") } label: {
                                Image(systemName: "shuffle")
                                    .font(.system(size: 16, weight: .semibold))
                                    .foregroundStyle(YinqiTheme.primary)
                                    .frame(width: 46, height: 46)
                                    .glassEffect(.regular.interactive(), in: .circle)
                            }
                            .buttonStyle(.plain)

                            Button { store.player.replaceQueue(tracks, at: 0, playSource: "online") } label: {
                                Label("播放全部", systemImage: "play.fill")
                                    .font(.system(size: 16, weight: .semibold))
                                    .foregroundStyle(YinqiTheme.primaryButtonFg)
                                    .frame(maxWidth: .infinity)
                                    .frame(height: 46)
                                    .background(YinqiTheme.primaryButtonBg, in: .capsule)
                            }
                            .buttonStyle(.plain)

                            if kind == "album" || kind == "ytm-album" {
                                Button {
                                    let artist = tracks.first?.artist ?? ""
                                    Task {
                                        if let res = try? await store.library.ingestAlbum(albumID: id, provider: provider ?? "netease", title: title, artist: artist), res.ok != false {
                                            store.showToast("已提交整张专辑入库", undoTitle: "查看进度") {
                                                store.isPlayerPopupOpen = false
                                                store.router.push(.ingestQueue)
                                            }
                                        } else {
                                            store.showToast("整张专辑入库提交失败")
                                        }
                                    }
                                } label: {
                                    Image(systemName: "square.and.arrow.down")
                                        .font(.system(size: 16, weight: .semibold))
                                        .foregroundStyle(YinqiTheme.primary)
                                        .frame(width: 46, height: 46)
                                        .glassEffect(.regular.interactive(), in: .circle)
                                }
                                .buttonStyle(.plain)
                                .accessibilityLabel("整张专辑入库")
                            }
                        }
                        .padding(.horizontal, 18)
                    }
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 8)
                .listRowBackground(Color.clear)
                .listRowSeparator(.hidden)

                if isLoading && tracks.isEmpty {
                    ProgressView()
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 32)
                        .listRowBackground(Color.clear)
                        .listRowSeparator(.hidden)
                } else if tracks.isEmpty {
                    VStack(spacing: 12) {
                        Text((loadFailed || bucket?.error != nil) ? "加载失败" : "暂无曲目")
                            .font(.subheadline)
                            .foregroundStyle(YinqiTheme.secondary)
                        if loadFailed || bucket?.error != nil {
                            Button("重试") {
                                Task { await loadCollection(refresh: true) }
                            }
                            .font(.subheadline.weight(.medium))
                            .foregroundStyle(YinqiTheme.primary)
                            .padding(.horizontal, 16)
                            .padding(.vertical, 7)
                            .background(YinqiTheme.buttonSoft, in: .capsule)
                            .buttonStyle(.plain)
                        }
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 32)
                    .listRowBackground(Color.clear)
                    .listRowSeparator(.hidden)
                } else {
                    ForEach(Array(tracks.enumerated()), id: \.element.id) { idx, song in
                        SongRow(song: song, store: store, playSource: "online") {
                            store.player.replaceQueue(tracks, at: idx, playSource: "online")
                        }
                        .listRowBackground(Color.clear)
                        .listRowSeparatorTint(YinqiTheme.hairline)
                        .onAppear {
                            if idx >= max(0, tracks.count - 5) {
                                Task { await loadMoreIfNeeded() }
                            }
                        }
                    }

                    if nextOffset != nil {
                        HStack {
                            Spacer()
                            if isLoadingMore {
                                ProgressView().controlSize(.small)
                            } else {
                                Button("加载更多") {
                                    Task { await loadMoreIfNeeded() }
                                }
                                .font(.subheadline.weight(.medium))
                                .foregroundStyle(YinqiTheme.primary)
                                .padding(.horizontal, 18)
                                .padding(.vertical, 8)
                                .background(YinqiTheme.buttonSoft, in: .capsule)
                                .buttonStyle(.plain)
                            }
                            Spacer()
                        }
                        .padding(.vertical, 12)
                        .listRowBackground(Color.clear)
                        .listRowSeparator(.hidden)
                    }
                }
            }
            .listStyle(.plain)
            .scrollContentBackground(.hidden)
            .scrollEdgeEffectStyle(.soft, for: .top)
            .scrollEdgeEffectStyle(.soft, for: .bottom)
            .safeAreaPadding(.bottom, 100)
            .refreshable {
                await loadCollection(refresh: true)
            }
        }
        .navigationTitle(bucket?.title?.isEmpty == false ? bucket!.title! : title)
        .navigationBarTitleDisplayMode(.inline)
        .toolbarBackground(.hidden, for: .navigationBar)
        .task {
            await loadCollection(refresh: false)
        }
    }

    private func loadCollection(refresh: Bool) async {
        isLoading = true
        loadFailed = false
        defer { isLoading = false }
        do {
            let page = try await store.library.onlineBrowse(kind: kind, id: id, provider: provider, offset: 0, refresh: refresh)
            bucket = page
            tracks = page.tracks
            nextOffset = page.nextOffset
            if let cid = page.tracks.first?.resolvedCoverID {
                headerPalette = await ArtworkPalette.extract(coverID: cid, pipeline: store.library.imagePipeline, http: store.library.http)
            }
        } catch {
            if tracks.isEmpty { loadFailed = true }
            if refresh { store.showToast("刷新失败，请稍后重试") }
        }
    }

    private func loadMoreIfNeeded() async {
        guard !isLoadingMore, let offset = nextOffset else { return }
        isLoadingMore = true
        defer { isLoadingMore = false }
        do {
            let page = try await store.library.onlineBrowse(kind: kind, id: id, provider: provider, offset: offset)
            let seen = Set(tracks.map(\.id))
            let added = page.tracks.filter { !seen.contains($0.id) }
            tracks.append(contentsOf: added)
            nextOffset = (page.nextOffset != nil && !added.isEmpty && page.nextOffset != offset) ? page.nextOffset : nil
        } catch {
            store.showToast("加载更多失败，请稍后重试")
        }
    }
}
