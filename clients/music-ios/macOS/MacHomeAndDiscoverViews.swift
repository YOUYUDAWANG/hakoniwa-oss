import SwiftUI

enum MacDiscoverSegment: String, CaseIterable, Identifiable {
    case featured = "精选"
    case netease = "网易云"
    case youtube = "YouTube"
    case charts = "榜单"
    var id: String { rawValue }
}

struct MacListenHomeView: View {
    @Bindable var store: YinqiStore
    let onNavigate: (MacDetailRoute) -> Void

    @State private var ambient = MacHomeAmbientModel()

    private let posterGridColumns = [
        GridItem(.adaptive(minimum: 152, maximum: 198), spacing: 18)
    ]

    /// 跨电台去重封面分配：杜绝多个主题电台都显示同一张默认封面
    private func distinctStationCoverMap(for stations: [RadioStation]) -> [String: String] {
        var used = Set<String>()
        var result: [String: String] = [:]
        let fallbackPool: [String] = (
            store.recentAlbums.compactMap(\.resolvedCoverID)
            + store.allAlbums.compactMap(\.resolvedCoverID)
            + store.favorites.compactMap(\.resolvedCoverID)
        ).filter { !$0.isEmpty }

        var fallbackCursor = 0
        for station in stations {
            let candidates = (station.covers ?? []).filter { !$0.isEmpty }
            if let fresh = candidates.first(where: { !used.contains($0) }) {
                result[station.id] = fresh
                used.insert(fresh)
                continue
            }
            var picked: String?
            while fallbackCursor < fallbackPool.count {
                let c = fallbackPool[fallbackCursor]
                fallbackCursor += 1
                if !used.contains(c) {
                    picked = c
                    break
                }
            }
            let chosen = picked ?? candidates.first
            if let chosen {
                result[station.id] = chosen
                used.insert(chosen)
            }
        }
        return result
    }

    var body: some View {
        let dailySongs = store.dailyPick?.songs ?? []
        let liveRecs = store.liveHomeRecommendations
        let pickSongs: [Song] = {
            if !liveRecs.isEmpty {
                let dailyHeadIDs = Set(dailySongs.prefix(3).map(\.id))
                let distinct = liveRecs.filter { !dailyHeadIDs.contains($0.id) }
                return distinct.isEmpty ? liveRecs : distinct
            }
            return dailySongs
        }()
        let themeStations = store.radioStations.filter { $0.id != "personal" }
        let stationCoverMap = distinctStationCoverMap(for: themeStations)
        let recentSongs = store.liveRecentPlayedSongs.isEmpty ? store.recentSongs : store.liveRecentPlayedSongs
        let defaultAmbientCover = dailySongs.first?.resolvedCoverID
            ?? store.player.current?.resolvedCoverID
            ?? store.recentAlbums.first?.resolvedCoverID

        ScrollView {
            LazyVStack(alignment: .leading, spacing: 36) {
                if !store.pinnedItems.isEmpty {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 10) {
                            ForEach(store.pinnedItems) { item in
                                Button {
                                    switch item.kind {
                                    case .album: onNavigate(.album(id: item.itemID))
                                    case .artist: onNavigate(.artist(id: item.itemID))
                                    case .playlist: onNavigate(.playlist(id: item.itemID))
                                    }
                                } label: {
                                    HStack(spacing: 8) {
                                        CoverView(
                                            coverID: item.coverID,
                                            pipeline: store.library.imagePipeline,
                                            http: store.library.http,
                                            size: 24,
                                            cornerRadius: item.kind == .artist ? 12 : 5,
                                            requestPixelSize: 72
                                        )
                                        Text(item.title)
                                            .font(.system(size: 12.5, weight: .medium))
                                            .foregroundStyle(YinqiTheme.primary)
                                            .lineLimit(1)
                                    }
                                    .padding(.leading, 5)
                                    .padding(.trailing, 12)
                                    .frame(height: 34)
                                    .background(YinqiTheme.buttonSoft, in: Capsule())
                                }
                                .buttonStyle(.plain)
                                .contextMenu {
                                    Button("取消固定") {
                                        store.togglePin(kind: item.kind, id: item.itemID, title: item.title, subtitle: item.subtitle, coverID: item.coverID)
                                    }
                                }
                            }
                        }
                    }
                }

                ForEach(store.homeModules.filter(\.enabled)) { pref in
                    moduleSection(pref.kind, dailySongs: dailySongs, pickSongs: pickSongs, themeStations: themeStations, stationCoverMap: stationCoverMap, recentSongs: recentSongs)
                }
            }
            .padding(.horizontal, 36)
            .padding(.top, 44)
            .padding(.bottom, 108)
            .background(alignment: .top) {
                MacHomeDynamicAmbientWash(
                    ambient: ambient,
                    fallbackCoverID: defaultAmbientCover,
                    pipeline: store.library.imagePipeline,
                    http: store.library.http
                )
            }
        }
        .scrollIndicators(.hidden)
        .onScrollPhaseChange { _, phase in
            ambient.isScrolling = (phase != .idle)
        }
        .overlay(alignment: .topTrailing) {
            layoutMenuButton
                .padding(.top, 12)
                .padding(.trailing, 36)
        }
        .background(YinqiTheme.canvas)
        .task {
            await store.refreshStaleRecommendationsIfNeeded()
        }
    }

    /// 首页模块按保存的顺序与开关渲染；编辑在右上极简图标完成，重开可还原。
    @ViewBuilder
    private func moduleSection(
        _ kind: HomeModuleKind,
        dailySongs: [Song],
        pickSongs: [Song],
        themeStations: [RadioStation],
        stationCoverMap: [String: String],
        recentSongs: [Song]
    ) -> some View {
        switch kind {
        case .editorial:
            heroBentoSection(dailySongs: dailySongs)
            if !themeStations.isEmpty {
                VStack(alignment: .leading, spacing: 14) {
                    Text("电台")
                        .font(.system(size: 18, weight: .semibold))
                        .tracking(-0.3)

                    LazyVGrid(columns: posterGridColumns, alignment: .leading, spacing: 20) {
                        ForEach(themeStations) { station in
                            let cover = stationCoverMap[station.id] ?? station.covers?.first
                            MacStationArtworkCard(
                                station: station,
                                coverOverride: cover,
                                store: store,
                                onHoverCover: { hovering in
                                    ambient.updateHover(coverID: cover, hovering: hovering)
                                }
                            )
                        }
                    }
                }
            }
            if !pickSongs.isEmpty {
                VStack(alignment: .leading, spacing: 14) {
                    HStack(alignment: .center, spacing: 10) {
                        Text("为你推荐")
                            .font(.system(size: 18, weight: .semibold))
                            .tracking(-0.3)

                        Button {
                            store.player.replaceQueue(pickSongs, at: 0, playSource: "online")
                        } label: {
                            Image(systemName: "play.fill")
                                .font(.system(size: 10, weight: .bold))
                                .foregroundStyle(YinqiTheme.primary)
                                .offset(x: 0.5)
                                .frame(width: 26, height: 26)
                                .background(YinqiTheme.buttonSoft, in: Circle())
                        }
                        .buttonStyle(.plain)
                        .help("全部播放")

                        Spacer()

                        Button {
                            Task { await store.refreshLiveRecommendations() }
                        } label: {
                            HStack(spacing: 5) {
                                if store.isRefreshingLiveHome {
                                    ProgressView().controlSize(.mini)
                                } else {
                                    Image(systemName: "arrow.clockwise")
                                        .font(.system(size: 10.5, weight: .semibold))
                                }
                                Text(store.isRefreshingLiveHome ? "刷新中" : "换一批")
                                    .font(.system(size: 12, weight: .medium))
                            }
                            .foregroundStyle(YinqiTheme.secondary)
                            .padding(.horizontal, 10)
                            .frame(height: 26)
                            .background(YinqiTheme.buttonSoft, in: Capsule())
                        }
                        .buttonStyle(.plain)
                        .disabled(store.isRefreshingLiveHome)
                        .help("换一批为你推荐")
                    }

                    MacTwoColumnSongGrid(
                        songs: Array(pickSongs.prefix(10)),
                        store: store,
                        playSource: "online",
                        onNavigate: onNavigate
                    )
                }
            }

        case .albums:
            if !store.recentAlbums.isEmpty {
                VStack(alignment: .leading, spacing: 14) {
                    Text("最近常听")
                        .font(.system(size: 18, weight: .semibold))
                        .tracking(-0.3)

                    LazyVGrid(columns: posterGridColumns, alignment: .leading, spacing: 22) {
                        ForEach(store.recentAlbums.prefix(12)) { album in
                            MacAlbumCard(
                                album: album,
                                store: store,
                                size: nil,
                                onOpen: { onNavigate(.album(id: album.id)) },
                                onHoverCover: { hovering in
                                    ambient.updateHover(coverID: album.resolvedCoverID, hovering: hovering)
                                }
                            )
                        }
                    }
                }
            }

        case .recentSongs:
            if !recentSongs.isEmpty {
                VStack(alignment: .leading, spacing: 14) {
                    Text("最近听过")
                        .font(.system(size: 18, weight: .semibold))
                        .tracking(-0.3)
                    MacTwoColumnSongGrid(
                        songs: Array(recentSongs.prefix(8)),
                        store: store,
                        playSource: "recent",
                        onNavigate: onNavigate
                    )
                }
            }

        case .favorites:
            if !store.favorites.isEmpty {
                VStack(alignment: .leading, spacing: 14) {
                    Text("喜欢的歌")
                        .font(.system(size: 18, weight: .semibold))
                        .tracking(-0.3)
                    MacTwoColumnSongGrid(
                        songs: Array(store.favorites.prefix(8)),
                        store: store,
                        playSource: "favorites",
                        onNavigate: onNavigate
                    )
                }
            }

        case .neteaseDaily:
            if let netease = store.onlineHome, !netease.daily.tracks.isEmpty {
                VStack(alignment: .leading, spacing: 14) {
                    HStack(spacing: 10) {
                        Text("网易云日推")
                            .font(.system(size: 18, weight: .semibold))
                            .tracking(-0.3)
                        Button {
                            store.player.replaceQueue(netease.daily.tracks, at: 0, playSource: "netease_daily")
                        } label: {
                            Image(systemName: "play.fill")
                                .font(.system(size: 10, weight: .bold))
                                .foregroundStyle(YinqiTheme.primary)
                                .offset(x: 0.5)
                                .frame(width: 26, height: 26)
                                .background(YinqiTheme.buttonSoft, in: Circle())
                        }
                        .buttonStyle(.plain)
                        .help("全部播放")
                        Spacer()
                    }
                    MacTwoColumnSongGrid(
                        songs: Array(netease.daily.tracks.prefix(8)),
                        store: store,
                        playSource: "netease_daily",
                        onNavigate: onNavigate
                    )
                }
            }
        }
    }

    private var layoutMenuButton: some View {
        Menu {
            ForEach(store.homeModules) { pref in
                Menu("\(pref.enabled ? "✓ " : "")\(pref.kind.title)") {
                    Button(pref.enabled ? "隐藏这一块" : "显示这一块") {
                        store.toggleHomeModule(pref.kind)
                    }
                    if let idx = store.homeModules.firstIndex(where: { $0.kind == pref.kind }) {
                        Button("上移") {
                            store.moveHomeModules(from: IndexSet(integer: idx), to: max(0, idx - 1))
                        }
                        .disabled(idx == 0)
                        Button("下移") {
                            store.moveHomeModules(from: IndexSet(integer: idx), to: min(store.homeModules.count, idx + 2))
                        }
                        .disabled(idx + 1 >= store.homeModules.count)
                    }
                }
            }
            Divider()
            Button("恢复默认布局") { store.resetHomeModules() }
        } label: {
            Image(systemName: "slider.horizontal.3")
                .font(.system(size: 11.5, weight: .medium))
                .foregroundStyle(YinqiTheme.secondary)
                .frame(width: 28, height: 28)
                .macLiquidGlass(in: Circle(), interactive: true)
        }
        .menuStyle(.borderlessButton)
        .menuIndicator(.hidden)
        .help("首页模块")
    }

    /// 无重边框、无套娃渐变盒的留白大封面主舞台：今日精选 + 细线分隔的私人电台扇形封面。
    private func heroBentoSection(dailySongs: [Song]) -> some View {
        let dailyCover = dailySongs.first?.resolvedCoverID
            ?? store.recentSongs.first?.resolvedCoverID
            ?? store.recentAlbums.first?.resolvedCoverID
        let dailyTitle = store.dailyPick?.title?.isEmpty == false ? store.dailyPick!.title! : "今日精选"
        let dailySub: String = {
            if !dailySongs.isEmpty {
                let artists = Array(NSOrderedSet(array: dailySongs.map(\.artist).filter { !$0.isEmpty }))
                    .compactMap { $0 as? String }
                    .prefix(3)
                    .joined(separator: " · ")
                return artists
            }
            return ""
        }()

        let personalStation = store.radioStations.first { $0.id == "personal" }
        let radioCovers: [String] = {
            let raw = (personalStation?.covers ?? [])
                + store.favorites.prefix(4).compactMap(\.resolvedCoverID)
                + store.recentAlbums.prefix(4).compactMap(\.resolvedCoverID)
            var seen = Set<String>()
            var out: [String] = []
            for c in raw where !c.isEmpty && !seen.contains(c) {
                seen.insert(c)
                out.append(c)
                if out.count == 3 { break }
            }
            return out
        }()

        return VStack(spacing: 0) {
            HStack(spacing: 28) {
                MacCinemaHeroCard(
                    title: dailyTitle,
                    subtitle: dailySub,
                    coverID: dailyCover,
                    store: store,
                    isRefreshing: store.isRefreshingDaily,
                    onRefresh: { Task { await store.refreshDailyPickNow() } },
                    onHover: { hovering in
                        ambient.updateHover(coverID: dailyCover, hovering: hovering)
                    },
                    onPlay: {
                        if !dailySongs.isEmpty {
                            store.player.replaceQueue(dailySongs, at: 0, playSource: "foryou_daily")
                        } else {
                            store.startRadio(stationID: "personal", title: "私人电台")
                        }
                    }
                )
                .frame(maxWidth: .infinity)

                Rectangle()
                    .fill(YinqiTheme.hairline)
                    .frame(width: 0.5, height: 152)

                MacPersonalRadioHeroCard(
                    title: personalStation?.title ?? "私人电台",
                    covers: radioCovers,
                    store: store,
                    isActive: store.player.activeRadioStationID == "personal",
                    isLoading: store.isLoadingRadio && store.player.activeRadioStationID == "personal",
                    onHover: { hovering in
                        ambient.updateHover(coverID: radioCovers.first, hovering: hovering)
                    },
                    onPlay: {
                        store.startRadio(stationID: "personal", title: "私人电台")
                    }
                )
                .frame(width: 268)
            }
            .padding(.bottom, 22)

            Rectangle()
                .fill(YinqiTheme.hairline)
                .frame(height: 0.5)
        }
    }
}

/// 主页无框留白主焦点：直接落于动态氛围光幕之上，大封面 + 墨白实心播放键，不套灰框与描边。
private struct MacCinemaHeroCard: View {
    let title: String
    let subtitle: String
    let coverID: String?
    @Bindable var store: YinqiStore
    let isRefreshing: Bool
    let onRefresh: () -> Void
    let onHover: (Bool) -> Void
    let onPlay: () -> Void

    @State private var isHovered = false

    var body: some View {
        HStack(spacing: 24) {
            CoverView(
                coverID: coverID,
                pipeline: store.library.imagePipeline,
                http: store.library.http,
                size: 168,
                cornerRadius: 12,
                requestPixelSize: 440
            )
            .macColoredCoverGlow(
                coverID: coverID,
                pipeline: store.library.imagePipeline,
                http: store.library.http,
                cornerRadius: 12,
                hovered: isHovered,
                prominent: true
            )
            .scaleEffect(isHovered ? 1.02 : 1.0)
            .animation(.easeOut(duration: 0.16), value: isHovered)

            VStack(alignment: .leading, spacing: 6) {
                Text("今日精选")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(YinqiTheme.secondary)
                    .tracking(0.4)

                Text(title)
                    .font(.system(size: 27, weight: .bold))
                    .tracking(-0.65)
                    .foregroundStyle(YinqiTheme.primary)
                    .lineLimit(2)

                if !subtitle.isEmpty {
                    Text(subtitle)
                        .font(.system(size: 13))
                        .foregroundStyle(YinqiTheme.secondary)
                        .lineLimit(1)
                }

                Spacer(minLength: 10)

                HStack(spacing: 10) {
                    Button(action: onPlay) {
                        HStack(spacing: 7) {
                            Image(systemName: "play.fill")
                                .font(.system(size: 11.5, weight: .bold))
                            Text("播放")
                                .font(.system(size: 13, weight: .semibold))
                        }
                        .foregroundStyle(YinqiTheme.primaryButtonFg)
                        .padding(.horizontal, 18)
                        .frame(height: 34)
                        .background(YinqiTheme.primaryButtonBg, in: Capsule())
                    }
                    .buttonStyle(.plain)
                    .help("播放今日精选")

                    Button(action: onRefresh) {
                        Group {
                            if isRefreshing {
                                ProgressView().controlSize(.mini).tint(YinqiTheme.primary)
                            } else {
                                Image(systemName: "arrow.clockwise")
                                    .font(.system(size: 12, weight: .semibold))
                                    .foregroundStyle(YinqiTheme.secondary)
                            }
                        }
                        .frame(width: 32, height: 32)
                        .background(YinqiTheme.buttonSoft, in: Circle())
                    }
                    .buttonStyle(.plain)
                    .disabled(isRefreshing)
                    .help("换一批")
                    .opacity(isHovered || isRefreshing ? 1 : 0.72)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .frame(height: 168)
        }
        .contentShape(Rectangle())
        .onTapGesture(perform: onPlay)
        .onHover { hovering in
            isHovered = hovering
            onHover(hovering)
        }
    }
}

/// 私人电台无框伴生区：扇形三叠封面 + 极简标题与墨白播放圆钮，告别重卡片边框。
private struct MacPersonalRadioHeroCard: View {
    let title: String
    let covers: [String]
    @Bindable var store: YinqiStore
    let isActive: Bool
    let isLoading: Bool
    let onHover: (Bool) -> Void
    let onPlay: () -> Void

    @State private var isHovered = false

    var body: some View {
        Button(action: onPlay) {
            VStack(spacing: 14) {
                ZStack {
                    if covers.count >= 3 {
                        CoverView(
                            coverID: covers[2],
                            pipeline: store.library.imagePipeline,
                            http: store.library.http,
                            size: 86,
                            cornerRadius: 9,
                            requestPixelSize: 220
                        )
                        .rotationEffect(.degrees(isHovered ? 10 : 7))
                        .offset(x: isHovered ? 38 : 30, y: 4)
                        .opacity(0.84)
                    }
                    if covers.count >= 2 {
                        CoverView(
                            coverID: covers[1],
                            pipeline: store.library.imagePipeline,
                            http: store.library.http,
                            size: 86,
                            cornerRadius: 9,
                            requestPixelSize: 220
                        )
                        .rotationEffect(.degrees(isHovered ? -10 : -7))
                        .offset(x: isHovered ? -38 : -30, y: 4)
                        .opacity(0.84)
                    }
                    CoverView(
                        coverID: covers.first,
                        pipeline: store.library.imagePipeline,
                        http: store.library.http,
                        size: 104,
                        cornerRadius: 11,
                        requestPixelSize: 280
                    )
                    .shadow(color: YinqiTheme.coverShadow, radius: 12, y: 5)
                    .scaleEffect(isHovered ? 1.035 : 1.0)
                }
                .frame(height: 114)
                .animation(.easeOut(duration: 0.18), value: isHovered)

                HStack(alignment: .center) {
                    VStack(alignment: .leading, spacing: 1) {
                        Text(title)
                            .font(.system(size: 16.5, weight: .bold))
                            .tracking(-0.3)
                            .foregroundStyle(YinqiTheme.primary)
                            .lineLimit(1)
                        Text(isActive && store.player.wantsPlayback ? "正在漫游" : "按品味持续续播")
                            .font(.system(size: 11.5))
                            .foregroundStyle(YinqiTheme.secondary)
                            .lineLimit(1)
                    }

                    Spacer()

                    Group {
                        if isLoading {
                            ProgressView().controlSize(.mini).tint(YinqiTheme.primaryButtonFg)
                        } else if isActive && store.player.wantsPlayback {
                            MacPlayingWaveformBars(isPlaying: true, color: YinqiTheme.primaryButtonFg, height: 12)
                        } else {
                            Image(systemName: "play.fill")
                                .font(.system(size: 11, weight: .bold))
                                .foregroundStyle(YinqiTheme.primaryButtonFg)
                                .offset(x: 1)
                        }
                    }
                    .frame(width: 34, height: 34)
                    .background(YinqiTheme.primaryButtonBg, in: Circle())
                }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { hovering in
            isHovered = hovering
            onHover(hovering)
        }
    }
}

/// 主题电台纯净海报格：无外框自适应铺开、墨白克制语言、只留 1 行干净电台名。
private struct MacStationArtworkCard: View {
    let station: RadioStation
    var coverOverride: String? = nil
    @Bindable var store: YinqiStore
    var onHoverCover: ((Bool) -> Void)? = nil

    @State private var isHovered = false

    var body: some View {
        let isActive = store.player.activeRadioStationID == station.id
        let coverID = coverOverride ?? station.covers?.first

        Button {
            store.startRadio(stationID: station.id, title: station.title, style: station.style)
        } label: {
            VStack(alignment: .leading, spacing: 8) {
                ZStack(alignment: .bottomTrailing) {
                    FlexibleCoverView(
                        coverID: coverID,
                        pipeline: store.library.imagePipeline,
                        http: store.library.http,
                        cornerRadius: 11,
                        requestPixelSize: 320
                    )

                    Group {
                        if isActive && store.player.wantsPlayback {
                            MacPlayingWaveformBars(isPlaying: true, color: YinqiTheme.ink, height: 11)
                        } else {
                            Image(systemName: "play.fill")
                                .font(.system(size: 11, weight: .bold))
                                .foregroundStyle(YinqiTheme.ink)
                                .offset(x: 1)
                        }
                    }
                    .frame(width: 34, height: 34)
                    .background(Color.white.opacity(0.95), in: .circle)
                    .shadow(color: .black.opacity(0.20), radius: 6, y: 2)
                    .padding(10)
                    .opacity(isHovered || isActive ? 1 : 0)
                }

                Text(station.title)
                    .font(.system(size: 13, weight: isActive ? .semibold : .medium))
                    .foregroundStyle(YinqiTheme.primary)
                    .lineLimit(1)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .buttonStyle(.plain)
        .onHover { hovering in
            isHovered = hovering
            onHoverCover?(hovering)
        }
    }
}

/// 宽屏双列歌曲紧凑网格（Apple Music macOS 同款节奏，消灭 800px 横向空洞）
struct MacTwoColumnSongGrid: View {
    let songs: [Song]
    @Bindable var store: YinqiStore
    let playSource: String
    let onNavigate: (MacDetailRoute) -> Void

    private let columns = [
        GridItem(.flexible(), spacing: 22),
        GridItem(.flexible(), spacing: 22)
    ]

    var body: some View {
        LazyVGrid(columns: columns, alignment: .leading, spacing: 2) {
            ForEach(Array(songs.enumerated()), id: \.element.id) { index, song in
                VStack(spacing: 0) {
                    MacSongRow(
                        song: song,
                        index: index,
                        showsTrackNumber: false,
                        showsSourceBadge: false,
                        store: store,
                        onPlay: {
                            store.player.replaceQueue(songs, at: index, playSource: playSource)
                        },
                        onNavigate: onNavigate,
                        playSource: playSource
                    )
                    Divider()
                        .overlay(YinqiTheme.hairline)
                        .padding(.leading, 62)
                }
            }
        }
    }
}

/// macOS 发现页：对齐 iOS 四源分页（精选 / 网易云 / YouTube / 榜单），同时保留轻巧的一句话调台与足迹入口。
struct MacDiscoverView: View {
    @Bindable var store: YinqiStore
    let onNavigate: (MacDetailRoute) -> Void

    @State private var segment: MacDiscoverSegment = .featured
    @State private var chartCovers: [String: [String]] = [:]
    @State private var chartTopTitles: [String: String] = [:]

    private let posterGridColumns = [
        GridItem(.adaptive(minimum: 152, maximum: 198), spacing: 18)
    ]

    private struct MacChartBoard: Identifiable {
        let id: String
        let title: String
        let kicker: String
        let tintTop: Color
        let tintBottom: Color
    }

    private var chartBoards: [MacChartBoard] {
        [
            MacChartBoard(id: "3778678", title: "热歌榜", kicker: "HOT 200", tintTop: Color(red: 0.34, green: 0.22, blue: 0.20), tintBottom: Color(red: 0.13, green: 0.11, blue: 0.11)),
            MacChartBoard(id: "3779629", title: "新歌榜", kicker: "NEW RELEASES", tintTop: Color(red: 0.20, green: 0.28, blue: 0.32), tintBottom: Color(red: 0.10, green: 0.12, blue: 0.14)),
            MacChartBoard(id: "60131", title: "Oricon 日语榜", kicker: "JAPAN WEEKLY", tintTop: Color(red: 0.28, green: 0.24, blue: 0.34), tintBottom: Color(red: 0.11, green: 0.11, blue: 0.14)),
            MacChartBoard(id: "71385702", title: "ACG 动画榜", kicker: "ANIME & GAME", tintTop: Color(red: 0.20, green: 0.30, blue: 0.25), tintBottom: Color(red: 0.10, green: 0.13, blue: 0.12))
        ]
    }

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 28) {
                HStack(alignment: .center, spacing: 12) {
                    Text("发现")
                        .font(.system(size: 32, weight: .bold))
                        .tracking(-0.7)
                    Spacer()
                    Button {
                        Task { await store.refreshLiveRecommendations() }
                    } label: {
                        Group {
                            if store.isRefreshingLiveHome {
                                ProgressView().controlSize(.mini)
                            } else {
                                Image(systemName: "arrow.clockwise")
                                    .font(.system(size: 12, weight: .semibold))
                                    .foregroundStyle(YinqiTheme.primary)
                            }
                        }
                        .frame(width: 30, height: 30)
                        .background(YinqiTheme.buttonSoft, in: Circle())
                    }
                    .buttonStyle(.plain)
                    .disabled(store.isRefreshingLiveHome)
                    .help("刷新发现")
                }

                // 分源胶囊栏（与 iOS 发现页完全对齐）
                HStack(spacing: 7) {
                    ForEach(MacDiscoverSegment.allCases) { seg in
                        let active = segment == seg
                        Button {
                            withAnimation(.easeOut(duration: 0.15)) {
                                segment = seg
                            }
                        } label: {
                            Text(seg.rawValue)
                                .font(.system(size: 12.5, weight: active ? .semibold : .medium))
                                .foregroundStyle(active ? YinqiTheme.primaryButtonFg : YinqiTheme.secondary)
                                .padding(.horizontal, 14)
                                .frame(height: 29)
                                .background(active ? YinqiTheme.primaryButtonBg : YinqiTheme.buttonSoft, in: Capsule())
                        }
                        .buttonStyle(.plain)
                    }
                    Spacer()
                }

                // 轻巧的一句话调台 + 风格 + 足迹（常驻但克制）
                MacDiscoveryTools(store: store, showRadar: segment == .featured, onNavigate: onNavigate)

                switch segment {
                case .featured:
                    featuredContent
                case .netease:
                    neteaseContent
                case .youtube:
                    youtubeContent
                case .charts:
                    chartsContent
                }
            }
            .padding(.horizontal, 36)
            .padding(.top, 44)
            .padding(.bottom, 108)
        }
        .scrollIndicators(.hidden)
        .background(YinqiTheme.canvas)
        .task {
            await store.refreshStaleRecommendationsIfNeeded()
        }
    }

    @ViewBuilder
    private var featuredContent: some View {
        if !store.freshDiscoverSongs.isEmpty {
            VStack(alignment: .leading, spacing: 14) {
                HStack(alignment: .center) {
                    Text("新发现")
                        .font(.system(size: 18, weight: .semibold))
                        .tracking(-0.3)
                    Spacer()
                    Button(store.isRefreshingFresh ? "换批中…" : "换一批") {
                        Task { await store.refreshFreshDiscovery() }
                    }
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(YinqiTheme.secondary)
                    .padding(.horizontal, 10)
                    .frame(height: 26)
                    .background(YinqiTheme.buttonSoft, in: Capsule())
                    .buttonStyle(.plain)
                    .disabled(store.isRefreshingFresh)
                }
                MacTwoColumnSongGrid(
                    songs: Array(store.freshDiscoverSongs.prefix(10)),
                    store: store,
                    playSource: "fresh",
                    onNavigate: onNavigate
                )
            }
        }

        if let ytmSec = store.primaryYTMTrackSection {
            VStack(alignment: .leading, spacing: 14) {
                Text(ytmSec.title.isEmpty ? "YouTube Music 推荐" : ytmSec.title)
                    .font(.system(size: 18, weight: .semibold))
                    .tracking(-0.3)
                MacTwoColumnSongGrid(
                    songs: Array(ytmSec.tracks.prefix(8)),
                    store: store,
                    playSource: "ytm_home",
                    onNavigate: onNavigate
                )
            }
        }

        if !store.neteaseLiveDiscoveryTracks.isEmpty {
            VStack(alignment: .leading, spacing: 14) {
                HStack(alignment: .center) {
                    Text("网易云漫游")
                        .font(.system(size: 18, weight: .semibold))
                        .tracking(-0.3)
                    Spacer()
                    Button(store.isRefreshingNeteaseFM ? "换批中…" : "换一批") {
                        Task { await store.refreshNeteaseFM() }
                    }
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(YinqiTheme.secondary)
                    .padding(.horizontal, 10)
                    .frame(height: 26)
                    .background(YinqiTheme.buttonSoft, in: Capsule())
                    .buttonStyle(.plain)
                    .disabled(store.isRefreshingNeteaseFM)
                }
                MacTwoColumnSongGrid(
                    songs: Array(store.neteaseLiveDiscoveryTracks.prefix(8)),
                    store: store,
                    playSource: "netease_fm",
                    onNavigate: onNavigate
                )
            }
        }

        if let ytmShelf = store.primaryYTMCardSection {
            onlineCardShelf(title: ytmShelf.title.isEmpty ? "YouTube Music 合集" : ytmShelf.title, cards: ytmShelf.items, defaultProvider: "youtube")
        }

        if store.freshDiscoverSongs.isEmpty && store.ytmHome == nil && store.onlineHome == nil {
            ContentUnavailableView(
                store.isRefreshingLiveHome ? "正在加载多源发现…" : "暂无发现内容",
                systemImage: "sparkles",
                description: Text("点右上角刷新拉取 YouTube Music 与网易云推荐")
            )
            .frame(maxWidth: .infinity, minHeight: 260)
        }
    }

    @ViewBuilder
    private var neteaseContent: some View {
        if let netease = store.onlineHome {
            if !store.neteaseFMSongs.isEmpty {
                VStack(alignment: .leading, spacing: 14) {
                    HStack(alignment: .center) {
                        Text("私人 FM")
                            .font(.system(size: 18, weight: .semibold))
                            .tracking(-0.3)
                        Spacer()
                        Button(store.isRefreshingNeteaseFM ? "换批中…" : "换一批") {
                            Task { await store.refreshNeteaseFM() }
                        }
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(YinqiTheme.secondary)
                        .padding(.horizontal, 10)
                        .frame(height: 26)
                        .background(YinqiTheme.buttonSoft, in: Capsule())
                        .buttonStyle(.plain)
                        .disabled(store.isRefreshingNeteaseFM)
                    }
                    MacTwoColumnSongGrid(songs: store.neteaseFMSongs, store: store, playSource: "netease_fm", onNavigate: onNavigate)
                }
            }
            if !netease.daily.tracks.isEmpty {
                VStack(alignment: .leading, spacing: 14) {
                    HStack(alignment: .center, spacing: 10) {
                        Text("网易云 · 每日推荐")
                            .font(.system(size: 18, weight: .semibold))
                            .tracking(-0.3)
                        Button {
                            store.player.replaceQueue(netease.daily.tracks, at: 0, playSource: "netease_daily")
                        } label: {
                            Image(systemName: "play.fill")
                                .font(.system(size: 10, weight: .bold))
                                .foregroundStyle(YinqiTheme.primary)
                                .offset(x: 0.5)
                                .frame(width: 26, height: 26)
                                .background(YinqiTheme.buttonSoft, in: Circle())
                        }
                        .buttonStyle(.plain)
                        .help("全部播放")
                        Spacer()
                    }
                    MacTwoColumnSongGrid(
                        songs: Array(netease.daily.tracks.prefix(12)),
                        store: store,
                        playSource: "netease_daily",
                        onNavigate: onNavigate
                    )
                }
            }
            if !netease.myPlaylists.items.isEmpty {
                onlineCardShelf(title: "我的网易云歌单", cards: netease.myPlaylists.items, defaultProvider: "netease")
            }
            if !netease.playlists.items.isEmpty {
                onlineCardShelf(title: "推荐歌单", cards: netease.playlists.items, defaultProvider: "netease")
            }
            if !netease.newAlbums.items.isEmpty {
                onlineCardShelf(title: "日本新碟", cards: netease.newAlbums.items, defaultProvider: "netease")
            }
        } else {
            ContentUnavailableView(
                store.isLoadingOnlineHome ? "正在加载网易云…" : "网易云暂不可用",
                systemImage: "music.note.list"
            )
            .frame(maxWidth: .infinity, minHeight: 240)
            .task { await store.loadOnlineHome() }
        }
    }

    @ViewBuilder
    private var youtubeContent: some View {
        if let ytm = store.ytmHome, !ytm.sections.isEmpty {
            ForEach(ytm.sections.prefix(6)) { section in
                if !section.tracks.isEmpty {
                    VStack(alignment: .leading, spacing: 14) {
                        Text(section.title)
                            .font(.system(size: 18, weight: .semibold))
                            .tracking(-0.3)
                        MacTwoColumnSongGrid(
                            songs: Array(section.tracks.prefix(10)),
                            store: store,
                            playSource: "ytm_home",
                            onNavigate: onNavigate
                        )
                    }
                } else if !section.items.isEmpty {
                    onlineCardShelf(title: section.title, cards: section.items, defaultProvider: "youtube")
                }
            }
        } else {
            ContentUnavailableView(
                store.isLoadingYTMHome ? "正在加载 YouTube Music…" : "YouTube Music 暂不可用",
                systemImage: "play.rectangle"
            )
            .frame(maxWidth: .infinity, minHeight: 240)
            .task { await store.loadYTMHome() }
        }
    }

    private var chartsContent: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("排行榜")
                .font(.system(size: 18, weight: .semibold))
                .tracking(-0.3)

            LazyVGrid(columns: [GridItem(.adaptive(minimum: 200, maximum: 260), spacing: 18)], alignment: .leading, spacing: 18) {
                ForEach(chartBoards) { board in
                    let covers = chartCovers[board.id] ?? []
                    let leadTrack = chartTopTitles[board.id]
                    Button {
                        onNavigate(.onlineCollection(kind: "playlist", id: board.id, title: board.title, provider: "netease"))
                    } label: {
                        ZStack(alignment: .bottomLeading) {
                            if covers.count >= 4 {
                                VStack(spacing: 1.5) {
                                    HStack(spacing: 1.5) {
                                        macChartMosaicTile(covers[0])
                                        macChartMosaicTile(covers[1])
                                    }
                                    HStack(spacing: 1.5) {
                                        macChartMosaicTile(covers[2])
                                        macChartMosaicTile(covers[3])
                                    }
                                }
                            } else if let first = covers.first {
                                macChartMosaicTile(first)
                            } else {
                                LinearGradient(colors: [board.tintTop, board.tintBottom], startPoint: .topLeading, endPoint: .bottomTrailing)
                            }

                            LinearGradient(
                                stops: [
                                    .init(color: .black.opacity(covers.isEmpty ? 0.08 : 0.14), location: 0.0),
                                    .init(color: .black.opacity(covers.isEmpty ? 0.18 : 0.36), location: 0.45),
                                    .init(color: .black.opacity(0.84), location: 1.0)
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
                                    .font(.system(size: 20, weight: .bold))
                                    .tracking(-0.4)
                                    .foregroundStyle(.white)
                                    .lineLimit(2)
                                if let leadTrack, !leadTrack.isEmpty {
                                    Text("No.1 · \(leadTrack)")
                                        .font(.system(size: 11, weight: .medium))
                                        .foregroundStyle(.white.opacity(0.76))
                                        .lineLimit(1)
                                }
                            }
                            .padding(16)
                        }
                        .aspectRatio(1, contentMode: .fit)
                        .clipShape(.rect(cornerRadius: 14, style: .continuous))
                        .shadow(color: YinqiTheme.coverShadow, radius: 10, y: 5)
                    }
                    .buttonStyle(.plain)
                }
            }
        }
        .task { await loadMacChartArtworkIfNeeded() }
    }

    private func macChartMosaicTile(_ coverID: String) -> some View {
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

    private func loadMacChartArtworkIfNeeded() async {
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
                if !covers.isEmpty { chartCovers[id] = covers }
                if let topTitle, !topTitle.isEmpty { chartTopTitles[id] = topTitle }
            }
        }
    }

    private func onlineCardShelf(title: String, cards: [OnlineCard], defaultProvider: String) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            Text(title)
                .font(.system(size: 18, weight: .semibold))
                .tracking(-0.3)

            LazyVGrid(columns: posterGridColumns, alignment: .leading, spacing: 20) {
                ForEach(cards.prefix(12)) { card in
                    Button {
                        let kind = (card.type == "album") ? "album" : "playlist"
                        onNavigate(.onlineCollection(kind: kind, id: card.id, title: card.title, provider: card.provider ?? defaultProvider))
                    } label: {
                        VStack(alignment: .leading, spacing: 8) {
                            FlexibleCoverView(
                                coverID: card.coverArt,
                                pipeline: store.library.imagePipeline,
                                http: store.library.http,
                                cornerRadius: 11,
                                requestPixelSize: 320
                            )
                            Text(card.title)
                                .font(.system(size: 13, weight: .medium))
                                .foregroundStyle(YinqiTheme.primary)
                                .lineLimit(2)
                                .multilineTextAlignment(.leading)
                            if let sub = card.subtitle ?? card.artist, !sub.isEmpty {
                                Text(sub)
                                    .font(.system(size: 11.5))
                                    .foregroundStyle(YinqiTheme.secondary)
                                    .lineLimit(1)
                            }
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .buttonStyle(.plain)
                }
            }
        }
    }
}

extension OnlineHomeResponse {
    var macAccountLabel: String {
        guard available, let account = accounts["netease"], account.error == nil else { return "网易云暂不可用" }
        let pages = [daily, fm, myPlaylists]
        if !account.loggedIn { return "网易云未登录" }
        if pages.contains(where: { $0.requiresLogin != nil }) { return "网易云需要重新登录" }
        if pages.contains(where: { $0.error != nil }) { return "网易云部分内容暂不可用" }
        return account.nickname ?? "网易云已连接"
    }
}

private struct MacDiscoveryTools: View {
    @Bindable var store: YinqiStore
    var showRadar: Bool = true
    let onNavigate: (MacDetailRoute) -> Void
    @State private var prompt = ""
    @State private var tuning: Task<Void, Never>?
    @State private var history = false
    @State private var radarBusy = false

    private var currentStyleLabel: String {
        store.radioStyles.first(where: { $0.id == store.selectedRadioStyle })?.label ?? "默认风格"
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 26) {
            HStack(spacing: 10) {
                HStack(spacing: 8) {
                    Image(systemName: "sparkles")
                        .font(.system(size: 12.5, weight: .medium))
                        .foregroundStyle(YinqiTheme.secondary)
                    TextField("想听什么？用一句话调台…", text: $prompt)
                        .textFieldStyle(.plain)
                        .font(.system(size: 13.5))
                        .onSubmit { tune() }
                    if tuning != nil {
                        ProgressView().controlSize(.mini)
                        Button {
                            tuning?.cancel()
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .font(.system(size: 13))
                                .foregroundStyle(.tertiary)
                        }
                        .buttonStyle(.plain)
                        .help("取消调台")
                    } else if !prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                        Button(action: tune) {
                            Image(systemName: "arrow.right.circle.fill")
                                .font(.system(size: 16))
                                .foregroundStyle(YinqiTheme.primary)
                        }
                        .buttonStyle(.plain)
                        .disabled(store.isTuningRadio)
                        .help("开始调台")
                    }
                }
                .padding(.horizontal, 13)
                .frame(height: 36)
                .background(YinqiTheme.surfaceSubtle, in: Capsule())

                if !store.radioStyles.isEmpty {
                    Menu {
                        ForEach(store.radioStyles, id: \.id) { style in
                            Button {
                                store.updateRecStyle(style.id)
                            } label: {
                                if style.id == store.selectedRadioStyle {
                                    Label(style.label, systemImage: "checkmark")
                                } else {
                                    Text(style.label)
                                }
                            }
                        }
                    } label: {
                        Label(currentStyleLabel, systemImage: "slider.horizontal.3")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(YinqiTheme.secondary)
                            .padding(.horizontal, 12)
                            .frame(height: 36)
                            .background(YinqiTheme.buttonSoft, in: Capsule())
                    }
                    .menuStyle(.borderlessButton)
                    .menuIndicator(.hidden)
                    .help("推荐风格")
                }

                Button {
                    history = true
                } label: {
                    Label("足迹", systemImage: "clock.arrow.circlepath")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(YinqiTheme.secondary)
                        .padding(.horizontal, 12)
                        .frame(height: 36)
                        .background(YinqiTheme.buttonSoft, in: Capsule())
                }
                .buttonStyle(.plain)
                .help("听歌足迹与排行")
            }

            if showRadar && !store.audioSimilarSongs.isEmpty {
                VStack(alignment: .leading, spacing: 14) {
                    HStack(alignment: .center, spacing: 8) {
                        Text("相似雷达")
                            .font(.system(size: 18, weight: .semibold))
                            .tracking(-0.3)
                        if let seed = store.audioSimilarSeedTitle, !seed.isEmpty {
                            Text("· \(seed)")
                                .font(.system(size: 13))
                                .foregroundStyle(.secondary)
                                .lineLimit(1)
                        }
                        Spacer()
                        Button(radarBusy ? "寻找中…" : "换一首") {
                            radarBusy = true
                            Task {
                                await store.loadAudioSimilarRadar(rotateSeed: true)
                                radarBusy = false
                            }
                        }
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(YinqiTheme.secondary)
                        .padding(.horizontal, 10)
                        .frame(height: 26)
                        .background(YinqiTheme.buttonSoft, in: Capsule())
                        .buttonStyle(.plain)
                        .disabled(radarBusy)
                    }
                    MacTwoColumnSongGrid(
                        songs: Array(store.audioSimilarSongs.prefix(6)),
                        store: store,
                        playSource: "radar",
                        onNavigate: onNavigate
                    )
                }
            }
        }
        .sheet(isPresented: $history) { MacListeningHistory(store: store) }
        .onDisappear { tuning?.cancel() }
    }

    private func tune() {
        guard tuning == nil, !store.isTuningRadio, !prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
        tuning = Task {
            defer { tuning = nil }
            do {
                if try await !store.tuneRadioByPrompt(prompt) { store.showToast("未找到合适的歌曲") }
            } catch is CancellationError {} catch {
                if !Task.isCancelled { store.showToast("调台失败，请重试") }
            }
        }
    }
}

/// 优雅专辑封面时间线 + 常听排行（点击即播、等宽时间、暖黑/暖纸无框排版，告别纯文字审计日志）。
struct MacListeningHistory: View {
    let store: YinqiStore
    @Environment(\.dismiss) private var dismiss
    @State private var ranking = false
    @State private var refreshing = false
    @State private var failed = false
    @State private var resolvedSongs: [String: Song] = [:]

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 12) {
                Text("听歌足迹")
                    .font(.system(size: 20, weight: .bold))
                    .tracking(-0.4)
                    .foregroundStyle(YinqiTheme.primary)

                Spacer()

                HStack(spacing: 4) {
                    tabPill("按时间", active: !ranking) { ranking = false }
                    tabPill("常听排行", active: ranking) { ranking = true }
                }

                Button { dismiss() } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(YinqiTheme.secondary)
                        .frame(width: 28, height: 28)
                        .background(YinqiTheme.buttonSoft, in: Circle())
                }
                .buttonStyle(.plain)
                .keyboardShortcut(.cancelAction)
                .help("关闭 (Esc)")
            }
            .padding(.horizontal, 24)
            .padding(.top, 20)
            .padding(.bottom, 14)

            if refreshing || failed {
                HStack(spacing: 8) {
                    if refreshing { ProgressView().controlSize(.mini) }
                    if failed {
                        Button("部分记录未能刷新，重试") { Task { await reload() } }
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundStyle(YinqiTheme.primary)
                            .buttonStyle(.plain)
                            .disabled(refreshing)
                    }
                    Spacer()
                }
                .padding(.horizontal, 24)
                .padding(.bottom, 10)
            }

            Rectangle().fill(YinqiTheme.hairline).frame(height: 0.5)

            ScrollView {
                LazyVStack(spacing: 0) {
                    if ranking {
                        let items = store.tasteProfile?.onRepeat ?? []
                        if items.isEmpty {
                            emptyPlaceholder("暂无常听排行")
                        } else {
                            let maxPlays = max(1, items.map(\.finished).max() ?? 1)
                            ForEach(Array(items.enumerated()), id: \.element.id) { idx, item in
                                let song = resolvedSongs[item.songId] ?? Song(id: item.songId, title: item.title, artist: item.artist, album: "")
                                MacHistoryTimelineRow(
                                    song: song,
                                    store: store,
                                    rank: idx + 1,
                                    trailingText: "\(item.finished) 遍",
                                    ratio: CGFloat(item.finished) / CGFloat(maxPlays)
                                ) {
                                    let pool = items.map { resolvedSongs[$0.songId] ?? Song(id: $0.songId, title: $0.title, artist: $0.artist, album: "") }
                                    store.player.replaceQueue(pool, at: idx, playSource: "history")
                                }
                                if idx < items.count - 1 {
                                    Rectangle().fill(YinqiTheme.hairline).frame(height: 0.5).padding(.leading, 82)
                                }
                            }
                        }
                    } else {
                        let entries = Array(store.historyEntries.prefix(80))
                        if entries.isEmpty {
                            emptyPlaceholder("暂无听歌记录")
                        } else {
                            let timelineSongs: [Song] = entries.map { entry in
                                resolvedSongs[entry.songID] ?? Song(
                                    id: entry.songID, title: entry.title, artist: entry.artist, album: entry.album,
                                    duration: entry.duration, coverArt: entry.resolvedCoverID, albumId: entry.albumId
                                )
                            }
                            ForEach(Array(entries.enumerated()), id: \.offset) { idx, entry in
                                let song = timelineSongs[idx]
                                let timeStr: String = {
                                    if let date = try? Date(entry.at, strategy: .iso8601) {
                                        return date.formatted(.dateTime.month(.twoDigits).day(.twoDigits).hour().minute())
                                    }
                                    return HistoryTime.relativeTimeLabel(entry.at) ?? entry.at
                                }()
                                MacHistoryTimelineRow(
                                    song: song,
                                    store: store,
                                    rank: nil,
                                    trailingText: timeStr,
                                    ratio: nil
                                ) {
                                    store.player.replaceQueue(timelineSongs, at: idx, playSource: "history")
                                }
                                if idx < entries.count - 1 {
                                    Rectangle().fill(YinqiTheme.hairline).frame(height: 0.5).padding(.leading, 66)
                                }
                            }
                        }
                    }
                }
                .padding(.horizontal, 18)
                .padding(.vertical, 10)
            }
            .scrollIndicators(.hidden)
        }
        .frame(width: 590, height: 530)
        .background(YinqiTheme.canvas)
        .task {
            await reload()
            await hydrateSongs()
        }
        .onChange(of: store.historyEntries.count) { _, _ in
            Task { await hydrateSongs() }
        }
    }

    private func tabPill(_ title: String, active: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: 12, weight: active ? .semibold : .medium))
                .foregroundStyle(active ? YinqiTheme.primaryButtonFg : YinqiTheme.secondary)
                .padding(.horizontal, 12)
                .frame(height: 27)
                .background(active ? YinqiTheme.primaryButtonBg : YinqiTheme.buttonSoft, in: Capsule())
        }
        .buttonStyle(.plain)
    }

    private func emptyPlaceholder(_ text: String) -> some View {
        Text(text)
            .font(.system(size: 13.5))
            .foregroundStyle(YinqiTheme.secondary)
            .frame(maxWidth: .infinity, minHeight: 320)
    }

    private func reload() async {
        refreshing = true
        failed = await !store.loadHistoryAndTaste()
        refreshing = false
    }

    private func hydrateSongs() async {
        let historyIDs = store.historyEntries.prefix(80).map(\.songID)
        let repeatIDs = (store.tasteProfile?.onRepeat ?? []).map(\.songId)
        let allIDs = Array(Set(historyIDs + repeatIDs))
        guard !allIDs.isEmpty else { return }
        resolvedSongs = await store.database.songsAsync(ids: allIDs)
    }
}

private struct MacHistoryTimelineRow: View {
    let song: Song
    let store: YinqiStore
    let rank: Int?
    let trailingText: String
    let ratio: CGFloat?
    let onPlay: () -> Void

    @State private var hovered = false

    var body: some View {
        let isCurrent = store.player.current?.id == song.id
        Button(action: onPlay) {
            HStack(spacing: 12) {
                if let rank {
                    Text("\(rank)")
                        .font(.system(size: 12.5, weight: rank <= 3 ? .bold : .medium).monospacedDigit())
                        .foregroundStyle(rank <= 3 ? YinqiTheme.primary : YinqiTheme.tertiary)
                        .frame(width: 20, alignment: .trailing)
                }

                ZStack {
                    CoverView(
                        coverID: song.resolvedCoverID,
                        pipeline: store.library.imagePipeline,
                        http: store.library.http,
                        size: 40,
                        cornerRadius: 7,
                        requestPixelSize: 120
                    )
                    if hovered || isCurrent {
                        RoundedRectangle(cornerRadius: 7, style: .continuous)
                            .fill(.black.opacity(0.42))
                            .frame(width: 40, height: 40)
                        Image(systemName: isCurrent && store.player.wantsPlayback ? "waveform" : "play.fill")
                            .font(.system(size: 11, weight: .bold))
                            .foregroundStyle(.white)
                    }
                }

                VStack(alignment: .leading, spacing: 3) {
                    Text(song.title)
                        .font(.system(size: 13.5, weight: isCurrent ? .semibold : .medium))
                        .foregroundStyle(YinqiTheme.primary)
                        .lineLimit(1)
                    Text(song.artist.isEmpty ? "未知艺人" : song.artist)
                        .font(.system(size: 11.5))
                        .foregroundStyle(YinqiTheme.secondary)
                        .lineLimit(1)
                    if let ratio {
                        GeometryReader { g in
                            ZStack(alignment: .leading) {
                                Capsule().fill(YinqiTheme.surfaceSubtle)
                                Capsule()
                                    .fill(YinqiTheme.primary.opacity(0.32))
                                    .frame(width: max(6, g.size.width * ratio))
                            }
                        }
                        .frame(width: 110, height: 3.5)
                    }
                }

                Spacer(minLength: 10)

                Text(trailingText)
                    .font(.system(size: 11.5, weight: .medium).monospacedDigit())
                    .foregroundStyle(YinqiTheme.tertiary)
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 8)
            .background(Color.primary.opacity(hovered ? 0.045 : 0), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { hovered = $0 }
    }
}
