import SwiftUI

private enum ArtistTab: String, CaseIterable, Identifiable {
    case songs = "歌曲"
    case albums = "专辑"
    case bio = "简介"
    var id: String { rawValue }
}

private enum ArtistSongSort: String, CaseIterable, Identifiable {
    case frequent = "常听"
    case hot = "热门"
    case newest = "最新"
    var id: String { rawValue }
}

/// Apple Music-faithful 4-source merged artist page (/api/music/artist-page + /api/music/artist-online).
struct ArtistDetailView: View {
    let artistID: String?
    var onlineProvider: String? = nil
    var onlineArtistID: String? = nil
    var fallbackName: String? = nil
    @Bindable var store: YinqiStore

    @State private var tab: ArtistTab = .songs
    @State private var sort: ArtistSongSort = .frequent
    @State private var mergedSongs: [Song] = []
    @State private var mergedAlbums: [MergedArtistAlbum] = []
    @State private var photoRef: String?
    @State private var bioText: String = ""
    @State private var displayName: String = ""
    @State private var stats: ArtistPageStats?
    @State private var isLoadingOnline = false
    @State private var showInlineNavTitle = false

    private var localArtist: Artist? { artistID.flatMap { store.database.artist(id: $0) } }
    private var localAlbums: [Album] { artistID.map { store.database.albumsByArtist($0) } ?? [] }
    private var localSongs: [Song] { artistID.map { store.database.songsByArtist($0) } ?? [] }

    private var shownName: String {
        if !displayName.isEmpty { return displayName }
        return localArtist?.name ?? fallbackName ?? "歌手"
    }

    private var shownSongs: [Song] {
        let base = mergedSongs.isEmpty ? localSongs : mergedSongs
        switch sort {
        case .frequent:
            return base
        case .hot:
            return base.sorted { lhs, rhs in
                switch (lhs.hot, rhs.hot) {
                case (let l?, let r?):
                    if l != r { return l < r }
                    return (lhs.plays ?? lhs.playCount ?? 0) > (rhs.plays ?? rhs.playCount ?? 0)
                case (_?, nil):
                    return true
                case (nil, _?):
                    return false
                case (nil, nil):
                    return (lhs.plays ?? lhs.playCount ?? 0) > (rhs.plays ?? rhs.playCount ?? 0)
                }
            }
        case .newest:
            return base.sorted { lhs, rhs in
                let lDate = (lhs.releaseDate?.isEmpty == false ? lhs.releaseDate : nil)
                    ?? lhs.year.flatMap { $0 > 0 ? String(format: "%04d", $0) : nil } ?? ""
                let rDate = (rhs.releaseDate?.isEmpty == false ? rhs.releaseDate : nil)
                    ?? rhs.year.flatMap { $0 > 0 ? String(format: "%04d", $0) : nil } ?? ""
                return lDate > rDate
            }
        }
    }

    private var heroPhoto: String? {
        if let photoRef, !photoRef.isEmpty { return photoRef }
        return localArtist?.resolvedCoverID ?? localAlbums.first?.resolvedCoverID
    }

    private var latestAlbumCard: (id: String, name: String, cover: String?, date: String, count: Int?, inLibrary: Bool, provider: String?)? {
        if let first = mergedAlbums.first {
            return (first.id, first.name, first.resolvedCoverID, first.releaseDate ?? (first.year.map(String.init) ?? ""), first.songCount, first.inLibrary, first.provider)
        }
        if let first = localAlbums.first {
            return (first.id, first.name, first.resolvedCoverID, first.year.map { $0 > 0 ? "\($0) 年" : "" } ?? "", first.songCount, true, nil)
        }
        return nil
    }

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 0) {
                heroHeader

                VStack(alignment: .leading, spacing: 22) {
                    if let latest = latestAlbumCard {
                        latestReleaseCard(latest)
                    }

                    tabBar

                    switch tab {
                    case .songs:
                        songsBlock
                    case .albums:
                        albumsBlock
                    case .bio:
                        Text(bioText.isEmpty ? "暂无简介" : bioText)
                            .font(.subheadline)
                            .lineSpacing(6)
                            .foregroundStyle(YinqiTheme.secondary)
                            .padding(.top, 4)
                    }
                }
                .padding(.horizontal, 20)
                .padding(.top, 18)
                .padding(.bottom, 128)
            }
        }
        .ignoresSafeArea(edges: .top)
        .onScrollGeometryChange(for: Bool.self) { geo in
            geo.contentOffset.y > 240
        } action: { _, pastHero in
            if showInlineNavTitle != pastHero {
                withAnimation(.easeInOut(duration: 0.18)) {
                    showInlineNavTitle = pastHero
                }
            }
        }
        .scrollIndicators(.hidden)
        .scrollEdgeEffectStyle(.soft, for: .top)
        .scrollEdgeEffectStyle(.soft, for: .bottom)
        .refreshable { await loadArtistData() }
        .navigationTitle(showInlineNavTitle ? shownName : "")
        .navigationBarTitleDisplayMode(.inline)
        .toolbarBackground(showInlineNavTitle ? .visible : .hidden, for: .navigationBar)
        .toolbar {
            if let aid = artistID {
                ToolbarItem(placement: .topBarTrailing) {
                    let pinned = store.isPinned(kind: .artist, id: aid)
                    Button {
                        store.togglePin(kind: .artist, id: aid, title: shownName, subtitle: "歌手", coverID: heroPhoto)
                    } label: {
                        Image(systemName: pinned ? "pin.fill" : "pin")
                            .font(.system(size: 14, weight: .semibold))
                            .foregroundStyle(showInlineNavTitle ? YinqiTheme.primary : .white)
                            .frame(width: 32, height: 32)
                            .background(showInlineNavTitle ? Color.clear : Color.black.opacity(0.36), in: .circle)
                    }
                    .accessibilityLabel(pinned ? "取消置顶歌手" : "置顶歌手到曲库")
                }
            }
        }
        .task { await loadArtistData() }
    }

    private var heroHeader: some View {
        ZStack(alignment: .bottom) {
            Color.clear
                .frame(height: 360)
                .background {
                    FlexibleCoverView(
                        coverID: heroPhoto,
                        pipeline: store.library.imagePipeline,
                        http: store.library.http,
                        cornerRadius: 0,
                        requestPixelSize: 720
                    )
                    .scaledToFill()
                }
                .clipped()
                .overlay {
                    LinearGradient(
                        stops: [
                            .init(color: .black.opacity(0.46), location: 0.0),
                            .init(color: .clear, location: 0.36),
                            .init(color: .black.opacity(0.24), location: 0.64),
                            .init(color: .black.opacity(0.78), location: 1.0)
                        ],
                        startPoint: .top,
                        endPoint: .bottom
                    )
                }

            HStack(alignment: .bottom, spacing: 14) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(shownName)
                        .font(.system(size: 32, weight: .bold))
                        .tracking(-0.6)
                        .foregroundStyle(.white)
                        .shadow(color: .black.opacity(0.35), radius: 8, y: 2)
                        .lineLimit(2)
                    HStack(spacing: 8) {
                        let songCount = stats?.songs ?? shownSongs.count
                        let libCount = stats?.inLibrary ?? localSongs.count
                        Text("曲库 \(libCount) 首 · 全部 \(songCount) 首")
                            .font(.caption.monospacedDigit().weight(.medium))
                            .foregroundStyle(.white.opacity(0.80))
                        if isLoadingOnline {
                            ProgressView().controlSize(.mini).tint(.white)
                        }
                    }
                }
                Spacer(minLength: 8)
                HStack(spacing: 10) {
                    Button {
                        let list = shownSongs
                        if !list.isEmpty { store.player.replaceQueue(list, at: 0, shuffled: true, playSource: "artist") }
                    } label: {
                        Image(systemName: "shuffle")
                            .font(.system(size: 16, weight: .semibold))
                            .foregroundStyle(.white)
                            .frame(width: 44, height: 44)
                            .background(.white.opacity(0.22), in: .circle)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("随机播放歌手歌曲")

                    Button {
                        let list = shownSongs
                        if !list.isEmpty { store.player.replaceQueue(list, at: 0, playSource: "artist") }
                    } label: {
                        Image(systemName: "play.fill")
                            .font(.system(size: 19, weight: .semibold))
                            .foregroundStyle(YinqiTheme.ink)
                            .offset(x: 1.5)
                            .frame(width: 48, height: 48)
                            .background(YinqiTheme.warmWhite, in: .circle)
                            .shadow(color: .black.opacity(0.28), radius: 10, y: 4)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("播放歌手热门歌曲")
                }
            }
            .padding(.horizontal, 20)
            .padding(.bottom, 18)
        }
    }

    private func latestReleaseCard(_ item: (id: String, name: String, cover: String?, date: String, count: Int?, inLibrary: Bool, provider: String?)) -> some View {
        Button {
            if item.inLibrary {
                store.router.push(.album(id: item.id))
            } else {
                let kind = item.provider?.lowercased() == "youtube" ? "ytm-album" : "album"
                store.router.push(.onlineCollection(kind: kind, id: item.id, title: item.name, provider: item.provider))
            }
        } label: {
            VStack(spacing: 0) {
                Rectangle().fill(YinqiTheme.hairline).frame(height: 0.5)
                HStack(spacing: 14) {
                    CoverView(
                        coverID: item.cover,
                        pipeline: store.library.imagePipeline,
                        http: store.library.http,
                        size: 76,
                        cornerRadius: 10,
                        requestPixelSize: 240
                    )
                    .shadow(color: YinqiTheme.coverShadow, radius: 6, y: 3)

                    VStack(alignment: .leading, spacing: 3) {
                        Text(item.date.isEmpty ? "最新发行" : item.date)
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(YinqiTheme.secondary)
                        Text(item.name)
                            .font(.system(size: 16, weight: .semibold))
                            .foregroundStyle(YinqiTheme.primary)
                            .lineLimit(1)
                        if let c = item.count, c > 0 {
                            Text("\(c) 首歌曲")
                                .font(.caption)
                                .foregroundStyle(YinqiTheme.secondary)
                        }
                    }
                    Spacer()
                    Image(systemName: "chevron.right")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(YinqiTheme.tertiary)
                }
                .padding(.vertical, 12)
                Rectangle().fill(YinqiTheme.hairline).frame(height: 0.5)
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private var tabBar: some View {
        HStack(spacing: 8) {
            ForEach(ArtistTab.allCases) { item in
                let active = tab == item
                Button { tab = item } label: {
                    Text(item.rawValue)
                        .font(.subheadline.weight(active ? .semibold : .regular))
                        .foregroundStyle(active ? YinqiTheme.primary : YinqiTheme.secondary)
                        .padding(.horizontal, 14)
                        .padding(.vertical, 7)
                        .background(active ? YinqiTheme.buttonSoft : Color.clear, in: .capsule)
                }
                .buttonStyle(.plain)
            }
            Spacer()
            if tab == .songs {
                Menu {
                    ForEach(ArtistSongSort.allCases) { opt in
                        Button(opt.rawValue) { sort = opt }
                    }
                } label: {
                    Label(sort.rawValue, systemImage: "arrow.up.arrow.down")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(YinqiTheme.primary)
                }
            }
        }
    }

    private var songsBlock: some View {
        VStack(spacing: 0) {
            let list = shownSongs
            ForEach(Array(list.enumerated()), id: \.element.id) { idx, song in
                SongRow(
                    song: song,
                    store: store,
                    menuContext: SongMenuContext(currentArtistID: artistID, currentArtistName: shownName),
                    playSource: "artist"
                ) {
                    store.player.replaceQueue(list, at: idx, playSource: "artist")
                }
                if idx < list.count - 1 {
                    Rectangle().fill(YinqiTheme.hairline).frame(height: 0.5).padding(.leading, 58)
                }
            }
        }
    }

    private var albumsBlock: some View {
        let items: [(id: String, name: String, cover: String?, sub: String, inLibrary: Bool, provider: String?)] = {
            if !mergedAlbums.isEmpty {
                return mergedAlbums.map {
                    ($0.id, $0.name, $0.resolvedCoverID, $0.releaseDate ?? ($0.year.map(String.init) ?? ""), $0.inLibrary, $0.provider)
                }
            }
            return localAlbums.map {
                ($0.id, $0.name, $0.resolvedCoverID, $0.year.map { $0 > 0 ? String($0) : "" } ?? "", true, nil)
            }
        }()
        let cols = [GridItem(.flexible(), spacing: 14), GridItem(.flexible(), spacing: 14)]
        return LazyVGrid(columns: cols, spacing: 18) {
            ForEach(items, id: \.id) { item in
                Button {
                    if item.inLibrary {
                        store.router.push(.album(id: item.id))
                    } else {
                        let kind = item.provider?.lowercased() == "youtube" ? "ytm-album" : "album"
                        store.router.push(.onlineCollection(kind: kind, id: item.id, title: item.name, provider: item.provider))
                    }
                } label: {
                    VStack(alignment: .leading, spacing: 6) {
                        ZStack(alignment: .topTrailing) {
                            FlexibleCoverView(
                                coverID: item.cover,
                                pipeline: store.library.imagePipeline,
                                http: store.library.http,
                                cornerRadius: 10,
                                requestPixelSize: 360
                            )
                            .shadow(color: YinqiTheme.coverShadow, radius: 6, y: 3)
                            if item.inLibrary {
                                Text("曲库")
                                    .font(.caption2.weight(.semibold))
                                    .foregroundStyle(.white)
                                    .padding(.horizontal, 7)
                                    .padding(.vertical, 2.5)
                                    .background(.black.opacity(0.62), in: .capsule)
                                    .padding(7)
                            }
                        }
                        Text(item.name)
                            .font(.subheadline.weight(.medium))
                            .foregroundStyle(YinqiTheme.primary)
                            .lineLimit(1)
                        if !item.sub.isEmpty {
                            Text(item.sub)
                                .font(.caption2.monospacedDigit())
                                .foregroundStyle(YinqiTheme.secondary)
                        }
                    }
                }
                .buttonStyle(.plain)
            }
        }
    }

    private func loadArtistData() async {
        guard store.library.signedIn, store.player.network.isOnline else { return }
        if let aid = artistID {
            if let page = try? await store.library.artistPage(aid) {
                applyMerged(page, overwriteEmpty: false)
            }
        }
        isLoadingOnline = true
        defer { isLoadingOnline = false }
        if let full = try? await store.library.artistOnline(
            libraryID: artistID,
            provider: onlineProvider,
            onlineID: onlineArtistID,
            name: fallbackName ?? localArtist?.name,
            deep: false
        ) {
            applyMerged(full, overwriteEmpty: full.available != false)
            if full.hasMore == true {
                if let deeper = try? await store.library.artistOnline(
                    libraryID: artistID,
                    provider: onlineProvider,
                    onlineID: onlineArtistID,
                    name: fallbackName ?? localArtist?.name,
                    deep: true
                ), !Task.isCancelled {
                    applyMerged(deeper, overwriteEmpty: false)
                }
            }
        }
    }

    private func applyMerged(_ res: MergedArtistResponse, overwriteEmpty: Bool) {
        if !res.songs.isEmpty || overwriteEmpty { mergedSongs = res.songs }
        if !res.albums.isEmpty || overwriteEmpty { mergedAlbums = res.albums }
        if let p = res.photo, !p.isEmpty { photoRef = p }
        if let b = res.bio, !b.isEmpty { bioText = b }
        if let n = res.name, !n.isEmpty { displayName = n }
        if let st = res.stats { stats = st }
    }
}

/// Shows active and recent online-to-library ingest jobs from /api/music/ingest/jobs.
struct IngestQueueView: View {
    @Bindable var store: YinqiStore
    @State private var jobs: [IngestJob] = []
    @State private var isLoading = false
    @State private var retryingJobIDs: Set<String> = []

    var body: some View {
        List {
            if isLoading && jobs.isEmpty {
                ProgressView()
                    .frame(maxWidth: .infinity)
                    .padding(.top, 48)
                    .listRowBackground(Color.clear)
                    .listRowSeparator(.hidden)
            } else if jobs.isEmpty {
                Text("暂无入库任务")
                    .font(.subheadline)
                    .foregroundStyle(YinqiTheme.secondary)
                    .frame(maxWidth: .infinity)
                    .padding(.top, 48)
                    .listRowBackground(Color.clear)
                    .listRowSeparator(.hidden)
            } else {
                ForEach(jobs) { job in
                    HStack(spacing: 12) {
                        Button {
                            playCompletedJob(job)
                        } label: {
                            VStack(alignment: .leading, spacing: 3) {
                                Text(job.title)
                                    .font(.body.weight(.medium))
                                    .foregroundStyle(YinqiTheme.primary)
                                    .lineLimit(1)
                                Text(job.artist.isEmpty ? (job.source ?? "") : job.artist)
                                    .font(.footnote)
                                    .foregroundStyle(YinqiTheme.secondary)
                                    .lineLimit(1)
                                if let detail = job.detail, !detail.isEmpty {
                                    Text(detail)
                                        .font(.caption2)
                                        .foregroundStyle(YinqiTheme.tertiary)
                                        .lineLimit(2)
                                }
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .disabled(!job.isComplete)

                        if job.canRetry {
                            Button {
                                retry(job)
                            } label: {
                                if retryingJobIDs.contains(job.id) {
                                    ProgressView().controlSize(.mini)
                                } else {
                                    Text("重试")
                                        .font(.caption.weight(.semibold))
                                        .foregroundStyle(YinqiTheme.primary)
                                        .padding(.horizontal, 10)
                                        .padding(.vertical, 5)
                                        .background(YinqiTheme.buttonSoft, in: .capsule)
                                }
                            }
                            .buttonStyle(.plain)
                            .disabled(retryingJobIDs.contains(job.id))
                        } else {
                            HStack(spacing: 4) {
                                if job.isComplete, let libID = job.libraryId, !libID.isEmpty {
                                    Image(systemName: "play.fill")
                                        .font(.system(size: 10))
                                        .foregroundStyle(YinqiTheme.secondary)
                                }
                                Text(job.statusLabel)
                                    .font(.caption.weight(.semibold))
                                    .foregroundStyle(job.isComplete ? YinqiTheme.primary : YinqiTheme.secondary)
                            }
                        }
                    }
                    .padding(.vertical, 4)
                    .listRowBackground(Color.clear)
                    .listRowSeparatorTint(YinqiTheme.hairline)
                }
            }
        }
        .listStyle(.plain)
        .scrollContentBackground(.hidden)
        .background(YinqiTheme.canvas.ignoresSafeArea())
        .safeAreaPadding(.bottom, 100)
        .navigationTitle("入库队列")
        .refreshable { await loadJobs() }
        .task { await loadJobs() }
    }

    private func retry(_ job: IngestJob) {
        guard !retryingJobIDs.contains(job.id) else { return }
        retryingJobIDs.insert(job.id)
        Task {
            defer { retryingJobIDs.remove(job.id) }
            do {
                try await store.library.retryIngestJob(job)
                store.showToast("已重新提交入库「\(job.title)」")
                await loadJobs()
            } catch {
                store.showToast("重试入库失败，请稍后重试")
            }
        }
    }

    private func playCompletedJob(_ job: IngestJob) {
        guard job.isComplete else { return }
        if let libID = job.libraryId, !libID.isEmpty, let local = store.database.song(id: libID) {
            store.player.replaceQueue([local], at: 0, playSource: "library")
            store.isPlayerPopupOpen = true
            return
        }
        Task {
            await store.syncCatalog()
            if let libID = job.libraryId, !libID.isEmpty, let local = store.database.song(id: libID) {
                store.player.replaceQueue([local], at: 0, playSource: "library")
                store.isPlayerPopupOpen = true
            } else {
                store.showToast("曲库正在索引这首歌，稍后再点即可播放")
            }
        }
    }

    private func loadJobs() async {
        guard store.library.signedIn, store.player.network.isOnline else { return }
        isLoading = true
        defer { isLoading = false }
        if let res = try? await store.library.ingestJobs(limit: 80) {
            jobs = res.jobs
        }
    }
}
