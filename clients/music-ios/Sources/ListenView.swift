import SwiftUI

/// 音栖 2.0「现在听」首页：
/// 恢复原生 iOS 26 折叠大标题导航栏，砍掉横滑巨卡与灰底套娃，3 秒直接开听。
struct ListenView: View {
    @Bindable var store: YinqiStore
    @Environment(\.coverZoomNamespace) private var zoomNamespace
    @State private var hapticTick = 0

    var body: some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 22) {
                    Color.clear
                        .frame(height: 1)
                        .id("listen-top")

                    if store.library.needsReauth || !store.library.signedIn {
                        reauthBanner
                    }

                    if let handoff = store.remoteHandoff, let song = handoff.song {
                        handoffRow(handoff: handoff, song: song)
                    }

                    // 单一主焦点（今日精选优先，缺失时落回私人电台）+ 紧致双快键
                    VStack(spacing: 12) {
                        focusHeroSection
                        quickActionStrip
                    }

                    if !store.liveHomeRecommendations.isEmpty {
                        liveRecommendationsSection
                    } else if store.isLoadingYTMHome || store.isLoadingOnlineHome || store.isRefreshingLiveHome {
                        ProgressView()
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 12)
                    }

                    if !store.liveRecentPlayedSongs.isEmpty {
                        recentSongsSection
                    }

                    if !store.recentAlbums.isEmpty {
                        albumWallSection
                    }

                    if store.recentAlbums.isEmpty && store.liveRecentPlayedSongs.isEmpty && store.liveHomeRecommendations.isEmpty && store.isSyncingCatalog {
                        ProgressView()
                            .frame(maxWidth: .infinity)
                            .padding(.top, 40)
                    }
                }
                .padding(.horizontal, 20)
                .padding(.top, 4)
                .padding(.bottom, 128)
            }
            .scrollIndicators(.hidden)
            .scrollEdgeEffectStyle(.soft, for: .top)
            .scrollEdgeEffectStyle(.soft, for: .bottom)
            .refreshable { await store.refreshAllOnlineData(forceFreshRecs: true) }
            .onChange(of: store.router.scrollToTopToken) {
                if store.router.selectedTab == .listen {
                    withAnimation(.snappy(duration: 0.28)) {
                        proxy.scrollTo("listen-top", anchor: .top)
                    }
                }
            }
        }
        .task {
            await store.refreshStaleRecommendationsIfNeeded()
        }
        .navigationTitle("现在听")
        .navigationBarTitleDisplayMode(.large)
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Menu {
                    Button {
                        store.router.push(.replay)
                    } label: {
                        Label("听歌档案", systemImage: "clock.arrow.circlepath")
                    }
                    Divider()
                    Button {
                        store.router.push(.settings)
                    } label: {
                        Label("设置", systemImage: "gearshape")
                    }
                } label: {
                    Image(systemName: "person.fill")
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundStyle(YinqiTheme.primary)
                }
                .accessibilityLabel("个人与设置")
            }
        }
        .sensoryFeedback(.impact(weight: .light), trigger: hapticTick)
    }

    // MARK: - Single Focus Hero (Zero Horizontal Giant Card Clutter)

    @ViewBuilder
    private var focusHeroSection: some View {
        let daily = store.dailyPick
        let dailySongs = daily?.songs ?? []
        let heroCover: String? = dailySongs.first?.resolvedCoverID
            ?? store.radioStations.first?.covers?.first
            ?? store.recentSongs.first?.resolvedCoverID
            ?? store.recentAlbums.first?.resolvedCoverID
        let heroTitle = dailySongs.isEmpty ? "私人电台" : (daily?.title?.isEmpty == false ? daily!.title! : "今日精选")
        let heroSub: String = {
            if !dailySongs.isEmpty {
                let artists = Array(NSOrderedSet(array: dailySongs.map(\.artist).filter { !$0.isEmpty }))
                    .compactMap { $0 as? String }
                    .prefix(2)
                    .joined(separator: " · ")
                return artists.isEmpty ? "\(dailySongs.count) 首精选" : "\(artists) · \(dailySongs.count) 首"
            }
            return "按你最近的口味持续续播"
        }()
        let kicker = dailySongs.isEmpty ? "私人电台" : "今日精选 · \(shortDailyDateLabel(daily?.date))"

        Button {
            hapticTick += 1
            if !dailySongs.isEmpty {
                store.player.replaceQueue(dailySongs, at: 0, playSource: "foryou_daily")
            } else {
                store.startRadio(stationID: "personal", title: "私人电台")
            }
        } label: {
            ZStack(alignment: .bottomLeading) {
                GeometryReader { geo in
                    CoverView(
                        coverID: heroCover,
                        pipeline: store.library.imagePipeline,
                        http: store.library.http,
                        size: max(geo.size.width, geo.size.height),
                        cornerRadius: 0,
                        requestPixelSize: 720
                    )
                    .frame(width: geo.size.width, height: geo.size.height)
                    .clipped()
                }

                LinearGradient(
                    stops: [
                        .init(color: Color.black.opacity(0.14), location: 0.0),
                        .init(color: Color.black.opacity(0.20), location: 0.44),
                        .init(color: Color.black.opacity(0.82), location: 1.0)
                    ],
                    startPoint: .top,
                    endPoint: .bottom
                )

                VStack(alignment: .leading, spacing: 0) {
                    HStack {
                        Text(kicker)
                            .font(.caption2.weight(.semibold))
                            .foregroundStyle(.white.opacity(0.94))
                            .padding(.horizontal, 10)
                            .padding(.vertical, 5)
                            .background(Color.black.opacity(0.36), in: .capsule)
                        Spacer()
                        Button {
                            hapticTick += 1
                            Task { await store.refreshDailyPickNow() }
                        } label: {
                            Group {
                                if store.isRefreshingDaily {
                                    ProgressView()
                                        .tint(.white)
                                        .controlSize(.mini)
                                } else {
                                    Image(systemName: "arrow.clockwise")
                                        .font(.system(size: 12, weight: .semibold))
                                        .foregroundStyle(.white.opacity(0.94))
                                }
                            }
                            .frame(width: 30, height: 30)
                            .background(Color.black.opacity(0.36), in: .circle)
                        }
                        .buttonStyle(.plain)
                        .disabled(store.isRefreshingDaily)
                        .accessibilityLabel("换一批今日精选")
                    }

                    Spacer()

                    HStack(alignment: .bottom, spacing: 12) {
                        VStack(alignment: .leading, spacing: 3) {
                            Text(heroTitle)
                                .font(.system(size: 22, weight: .bold))
                                .tracking(-0.4)
                                .foregroundStyle(.white)
                                .lineLimit(1)
                            Text(heroSub)
                                .font(.footnote.weight(.medium))
                                .foregroundStyle(.white.opacity(0.80))
                                .lineLimit(1)
                        }
                        Spacer(minLength: 0)
                        Image(systemName: "play.fill")
                            .font(.system(size: 14, weight: .bold))
                            .foregroundStyle(YinqiTheme.ink)
                            .offset(x: 1)
                            .frame(width: 40, height: 40)
                            .background(Color.white, in: .circle)
                            .shadow(color: Color.black.opacity(0.24), radius: 8, y: 3)
                    }
                }
                .padding(16)
            }
            .frame(height: 196)
            .clipShape(.rect(cornerRadius: 20, style: .continuous))
            .shadow(color: YinqiTheme.coverShadow, radius: 14, y: 7)
        }
        .buttonStyle(.plain)
        .contextMenu {
            Button {
                Task { await store.refreshDailyPickNow() }
            } label: {
                Label("换一批今日精选", systemImage: "arrow.clockwise")
            }
        }
        .accessibilityLabel("播放\(heroTitle)")
    }

    // MARK: - Frameless Hairline Dual Quick Strip

    private var quickActionStrip: some View {
        let heroIsPersonalRadio = (store.dailyPick?.songs ?? []).isEmpty
        return VStack(spacing: 0) {
            HStack(spacing: 0) {
                if heroIsPersonalRadio {
                    Button {
                        hapticTick += 1
                        store.router.showsMoodSheet = true
                    } label: {
                        quickPillContent(
                            icon: "sparkles",
                            title: "按心情听",
                            subtitle: "情绪调频"
                        )
                    }
                    .buttonStyle(.plain)
                } else {
                    Button {
                        hapticTick += 1
                        store.startRadio(stationID: "personal", title: "私人电台")
                    } label: {
                        quickPillContent(
                            icon: store.isLoadingRadio ? nil : "sparkles",
                            title: "私人电台",
                            subtitle: "按状态续播"
                        )
                    }
                    .buttonStyle(.plain)
                }

                Rectangle()
                    .fill(YinqiTheme.hairline)
                    .frame(width: 0.5, height: 28)
                    .padding(.horizontal, 10)

                Button {
                    hapticTick += 1
                    if !store.favorites.isEmpty {
                        store.player.replaceQueue(store.favorites, at: 0, shuffled: true, playSource: "library")
                    } else {
                        store.router.push(.favorites)
                    }
                } label: {
                    quickPillContent(
                        icon: "heart.fill",
                        title: "喜欢的歌",
                        subtitle: store.favorites.isEmpty ? "查看收藏" : "随机 · \(store.favorites.count) 首"
                    )
                }
                .buttonStyle(.plain)
            }
            .padding(.vertical, 8)

            Rectangle()
                .fill(YinqiTheme.hairline)
                .frame(height: 0.5)
        }
    }

    private func quickPillContent(icon: String?, title: String, subtitle: String) -> some View {
        HStack(spacing: 10) {
            Group {
                if let icon {
                    Image(systemName: icon)
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundStyle(YinqiTheme.primary)
                } else {
                    ProgressView().controlSize(.mini)
                }
            }
            .frame(width: 24, height: 24)

            VStack(alignment: .leading, spacing: 1.5) {
                Text(title)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(YinqiTheme.primary)
                    .lineLimit(1)
                Text(subtitle)
                    .font(.caption2)
                    .foregroundStyle(YinqiTheme.secondary)
                    .lineLimit(1)
            }
            Spacer(minLength: 0)
        }
        .padding(.vertical, 4)
        .contentShape(Rectangle())
    }

    // MARK: - Live YTM & NetEase Recommendations (Always Fresh)

    private var liveRecommendationsSection: some View {
        let allLive = store.liveHomeRecommendations
        let items = Array(allLive.prefix(6))
        return VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text("为你推荐")
                    .font(.system(size: 20, weight: .bold))
                    .tracking(-0.4)
                    .foregroundStyle(YinqiTheme.primary)
                Spacer()
                Button {
                    hapticTick += 1
                    Task { await store.refreshLiveRecommendations() }
                } label: {
                    HStack(spacing: 4) {
                        if store.isRefreshingLiveHome {
                            ProgressView().controlSize(.mini)
                        } else {
                            Image(systemName: "arrow.clockwise")
                                .font(.system(size: 10.5, weight: .bold))
                        }
                        Text(store.isRefreshingLiveHome ? "刷新中" : "换一批")
                    }
                    .font(.footnote.weight(.semibold))
                    .foregroundStyle(YinqiTheme.secondary)
                    .padding(.vertical, 4)
                }
                .buttonStyle(.plain)
                .disabled(store.isRefreshingLiveHome)
            }

            VStack(spacing: 0) {
                ForEach(Array(items.enumerated()), id: \.element.id) { idx, song in
                    let src = song.isOnline ? "online" : "foryou_daily"
                    SongRow(song: song, store: store, playSource: src) {
                        hapticTick += 1
                        store.player.replaceQueue(allLive, at: idx, playSource: src)
                    }
                    if idx < items.count - 1 {
                        Rectangle()
                            .fill(YinqiTheme.hairline)
                            .frame(height: 0.5)
                            .padding(.leading, 58)
                    }
                }
            }
        }
    }

    // MARK: - Hairline Recently Played (Chronological History First)

    private var recentSongsSection: some View {
        let pool = store.liveRecentPlayedSongs
        let items = Array(pool.prefix(5))
        let sectionTitle = store.historyEntries.isEmpty ? "最近常听" : "最近听过"
        return VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text(sectionTitle)
                    .font(.system(size: 20, weight: .bold))
                    .tracking(-0.4)
                    .foregroundStyle(YinqiTheme.primary)
                Spacer()
                Button {
                    hapticTick += 1
                    store.player.replaceQueue(Array(pool.prefix(24)), at: 0, playSource: "library")
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "play.fill")
                            .font(.system(size: 10, weight: .bold))
                        Text("全部播放")
                    }
                    .font(.footnote.weight(.semibold))
                    .foregroundStyle(YinqiTheme.secondary)
                }
                .buttonStyle(.plain)
            }

            VStack(spacing: 0) {
                ForEach(Array(items.enumerated()), id: \.element.id) { idx, song in
                    SongRow(song: song, store: store, playSource: "library") {
                        hapticTick += 1
                        store.player.replaceQueue(Array(pool.prefix(24)), at: idx, playSource: "library")
                    }
                    if idx < items.count - 1 {
                        Rectangle()
                            .fill(YinqiTheme.hairline)
                            .frame(height: 0.5)
                            .padding(.leading, 58)
                    }
                }
            }
        }
    }

    // MARK: - Borderless 2-Column Album Wall

    private var albumWallSection: some View {
        let cols = [GridItem(.flexible(), spacing: 14), GridItem(.flexible(), spacing: 14)]
        return VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text("常听专辑")
                    .font(.system(size: 20, weight: .bold))
                    .tracking(-0.4)
                    .foregroundStyle(YinqiTheme.primary)
                Spacer()
                Button {
                    store.router.push(.albumsList)
                } label: {
                    HStack(spacing: 2) {
                        Text("全部")
                        Image(systemName: "chevron.right")
                            .font(.system(size: 10, weight: .bold))
                    }
                    .font(.footnote.weight(.semibold))
                    .foregroundStyle(YinqiTheme.secondary)
                }
                .buttonStyle(.plain)
            }

            LazyVGrid(columns: cols, spacing: 18) {
                ForEach(store.recentAlbums.prefix(10)) { album in
                    Button {
                        store.router.push(.album(id: album.id), zoomSourceID: "listen-album:\(album.id)")
                    } label: {
                        VStack(alignment: .leading, spacing: 6) {
                            albumCoverTile(album: album)
                            Text(album.name)
                                .font(.system(size: 14, weight: .medium))
                                .foregroundStyle(YinqiTheme.primary)
                                .lineLimit(1)
                            Text(album.artist)
                                .font(.system(size: 12.5))
                                .foregroundStyle(YinqiTheme.secondary)
                                .lineLimit(1)
                        }
                    }
                    .buttonStyle(.plain)
                    .contextMenu {
                        albumContextMenu(album)
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func albumCoverTile(album: Album) -> some View {
        let cover = FlexibleCoverView(
            coverID: album.resolvedCoverID,
            pipeline: store.library.imagePipeline,
            http: store.library.http,
            cornerRadius: 11,
            requestPixelSize: 380
        )
        .shadow(color: YinqiTheme.coverShadow, radius: 8, y: 4)
        if let zoomNamespace {
            cover.matchedTransitionSource(id: "listen-album:\(album.id)", in: zoomNamespace)
        } else {
            cover
        }
    }

    @ViewBuilder
    private func albumContextMenu(_ album: Album) -> some View {
        let pinned = store.isPinned(kind: .album, id: album.id)
        Button {
            store.togglePin(kind: .album, id: album.id, title: album.name, subtitle: album.artist, coverID: album.resolvedCoverID)
        } label: {
            Label(pinned ? "取消置顶" : "置顶到曲库", systemImage: pinned ? "pin.slash" : "pin")
        }
        Button {
            let songs = store.database.songsInAlbum(album.id)
            if !songs.isEmpty { store.player.replaceQueue(songs, at: 0, playSource: "album") }
        } label: {
            Label("播放专辑", systemImage: "play.fill")
        }
        Button {
            let songs = store.database.songsInAlbum(album.id)
            if !songs.isEmpty { store.player.replaceQueue(songs, at: 0, shuffled: true, playSource: "album") }
        } label: {
            Label("随机播放", systemImage: "shuffle")
        }
    }

    private func shortDailyDateLabel(_ raw: String?) -> String {
        guard let raw, raw.count >= 10 else { return "今日" }
        let parts = raw.prefix(10).split(separator: "-")
        if parts.count == 3, let m = Int(parts[1]), let d = Int(parts[2]) {
            return "\(m)月\(d)日"
        }
        return "今日"
    }

    private var reauthBanner: some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 2) {
                Text("需要重新登录").font(.subheadline.weight(.semibold)).foregroundStyle(YinqiTheme.primary)
                Text(store.library.signInFailure?.message ?? "本机已存歌曲仍可照常听")
                    .font(.caption)
                    .foregroundStyle(YinqiTheme.secondary)
            }
            Spacer()
            Button(store.library.isSigningIn ? "正在登录" : "登录") {
                Task { await store.reconnect() }
            }
            .disabled(store.library.isSigningIn)
            .font(.subheadline.weight(.semibold))
            .foregroundStyle(YinqiTheme.primaryButtonFg)
            .padding(.horizontal, 14)
            .padding(.vertical, 7)
            .background(YinqiTheme.primaryButtonBg, in: .capsule)
        }
        .padding(.vertical, 10)
        .overlay(alignment: .bottom) {
            Rectangle().fill(YinqiTheme.hairline).frame(height: 0.5)
        }
    }

    private func handoffRow(handoff: HandoffPayload, song: Song) -> some View {
        HStack(spacing: 8) {
            Button {
                hapticTick += 1
                store.acceptRemoteHandoff()
            } label: {
                HStack(spacing: 10) {
                    CoverView(
                        coverID: song.resolvedCoverID,
                        pipeline: store.library.imagePipeline,
                        http: store.library.http,
                        size: 36,
                        cornerRadius: 7,
                        requestPixelSize: 140
                    )
                    VStack(alignment: .leading, spacing: 1) {
                        Text("接着 \(handoff.device) 继续听")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(YinqiTheme.primary)
                        Text("\(song.title) · \(formatDuration(handoff.position))")
                            .font(.footnote.weight(.medium))
                            .foregroundStyle(YinqiTheme.secondary)
                            .lineLimit(1)
                    }
                    Spacer(minLength: 4)
                    Image(systemName: "play.fill")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(YinqiTheme.primary)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            Button {
                store.dismissRemoteHandoff()
            } label: {
                Image(systemName: "xmark")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(YinqiTheme.secondary)
                    .frame(width: 44, height: 44)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("忽略续听提醒")
        }
        .padding(.vertical, 4)
        .overlay(alignment: .bottom) {
            Rectangle().fill(YinqiTheme.hairline).frame(height: 0.5)
        }
    }
}
