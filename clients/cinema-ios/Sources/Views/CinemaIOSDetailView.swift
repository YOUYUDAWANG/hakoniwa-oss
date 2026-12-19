import SwiftUI

struct CinemaIOSDetailView: View {
    @Environment(CinemaStore.self) private var store
    let itemID: String

    @State private var overviewExpanded = false
    @State private var selectedEpisodeChunk = 0
    @State private var showMatchCorrection = false
    @State private var richPeople: [ExplorePerson] = []
    @State private var selectedPerson: CinemaIOSPersonTarget?
    @State private var pushedLibraryID: String?
    @State private var pushedExploreWork: CinemaIOSExploreTarget?

    private static let chunkSize = 50

    private var detail: CinemaItemDetail? {
        if store.currentDetail?.id == itemID { return store.currentDetail }
        return store.detailCache[itemID]?.detail
    }

    var body: some View {
        ZStack {
            CinemaIOSTheme.canvas.ignoresSafeArea()
            if let d = detail {
                detailScroll(d)
            } else if store.isLoadingDetail {
                ProgressView("正在读取详情…")
                    .foregroundStyle(CinemaIOSTheme.secondary)
            } else if let err = store.detailError {
                VStack(spacing: 14) {
                    ContentUnavailableView("读不到详情", systemImage: "exclamationmark.triangle", description: Text(err))
                    Button("重试") { store.retryDetail() }
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundStyle(Color.black.opacity(0.92))
                        .padding(.horizontal, 20)
                        .frame(height: 38)
                        .background(CinemaIOSTheme.primary, in: Capsule())
                }
            }
        }
        .navigationTitle("")
        .navigationBarTitleDisplayMode(.inline)
        .toolbarBackground(.hidden, for: .navigationBar)
        .toolbar {
            ToolbarItemGroup(placement: .topBarTrailing) {
                if let d = detail {
                    Button {
                        store.openAskNijika(
                            itemID: d.id,
                            title: d.name,
                            subtitle: d.year.map(String.init) ?? "",
                            summary: d.overview,
                            prefill: "我想和你聊聊《\(d.name)》："
                        )
                    } label: {
                        Image(systemName: "bubble.left")
                    }
                    Button {
                        Task { await store.setPlayed(itemID: d.id, played: !d.progress.played) }
                    } label: {
                        Image(systemName: d.progress.played ? "checkmark.circle.fill" : "checkmark.circle")
                            .foregroundStyle(d.progress.played ? CinemaIOSTheme.emerald : CinemaIOSTheme.primary)
                    }
                }
            }
        }
        .navigationDestination(item: $selectedPerson) { target in
            CinemaIOSPersonWallView(
                person: target.person,
                path: target.path,
                onOpenLibrary: { id in pushedLibraryID = id },
                onOpenExplore: { work in
                    store.discovery.open(work, client: store.client)
                    pushedExploreWork = CinemaIOSExploreTarget(work: work)
                }
            )
        }
        .navigationDestination(item: $pushedLibraryID) { id in
            CinemaIOSDetailView(itemID: id)
        }
        .navigationDestination(item: $pushedExploreWork) { target in
            CinemaIOSExploreDetailView(
                preview: target.work,
                onOpenLibrary: { id in pushedLibraryID = id },
                onOpenIngest: { store.selectSection(.ingest) }
            )
            .id(target.id)
        }
        .task(id: itemID) {
            if store.detailStack.last != itemID {
                store.openDetail(itemID: itemID)
            }
        }
        .task(id: detail?.id) {
            richPeople = []
            guard let d = detail,
                  let raw = d.tmdbId, let tid = Int(raw), tid > 0,
                  (d.type == "Movie" || d.type == "Series"),
                  let client = store.client else { return }
            let kindPath = d.type == "Movie" ? "movie" : "tv"
            if let fetched = try? await client.get("api/cinema/discover/\(kindPath)/\(tid)", as: ExploreTitle.self),
               !Task.isCancelled,
               let people = fetched.people, !people.isEmpty {
                richPeople = people
            }
        }
    }

    private func activeVersion(for d: CinemaItemDetail) -> CinemaVersionMeta? {
        if let sel = store.selectedVersionID, let hit = d.versions.first(where: { $0.id == sel }) {
            return hit
        }
        return d.versions.first(where: \.selected) ?? d.versions.first
    }

    private func detailScroll(_ d: CinemaItemDetail) -> some View {
        let activeVer = activeVersion(for: d)
        let specs = activeVer?.specs ?? d.specs
        let playTargetID = d.type == "Series" ? (d.next?.id ?? d.episodes.first?.id ?? d.id) : d.id
        let sourceID = d.type == "Series" ? "" : (activeVer?.id ?? "")

        return ScrollViewReader { proxy in
            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    // 全幅顶出血剧照舞台（贯穿状态栏，柔和渐入暖黑画布）
                    ZStack(alignment: .bottomLeading) {
                        Color.clear
                            .frame(height: 340)
                            .overlay {
                                CinemaIOSRemoteImage(
                                    urlString: d.backdrop ?? d.poster,
                                    targetPixelSize: CGSize(width: 1200, height: 675)
                                )
                            }
                            .clipped()
                            .overlay(
                                LinearGradient(
                                    stops: [
                                        .init(color: CinemaIOSTheme.canvas.opacity(0.45), location: 0.0),
                                        .init(color: .clear, location: 0.24),
                                        .init(color: CinemaIOSTheme.canvas.opacity(0.68), location: 0.72),
                                        .init(color: CinemaIOSTheme.canvas, location: 1.0),
                                    ],
                                    startPoint: .top,
                                    endPoint: .bottom
                                )
                            )

                        VStack(alignment: .leading, spacing: 6) {
                            CinemaIOSLogoOrTitle(logoURL: d.logo, title: d.name, maxHeight: 62, fontSize: 28)
                            if !d.original.isEmpty && d.original != d.name {
                                Text(d.original)
                                    .font(.system(size: 13))
                                    .foregroundStyle(CinemaIOSTheme.tertiary)
                                    .lineLimit(1)
                            }
                        }
                        .padding(.horizontal, CinemaIOSTheme.gutter)
                        .padding(.bottom, 10)
                    }

                    VStack(alignment: .leading, spacing: 14) {
                        // 评分与元信息
                        CinemaIOSFlowLayout(spacing: 10, lineSpacing: 6) {
                            if let year = d.year {
                                Text(String(year)).font(.system(size: 13, design: .monospaced)).foregroundStyle(CinemaIOSTheme.secondary)
                            }
                            if let score = d.displayScore {
                                Text(score).font(.system(size: 13.5, weight: .semibold, design: .monospaced)).foregroundStyle(CinemaIOSTheme.primary.opacity(0.90))
                            }
                            if d.displayScore?.contains("豆瓣") != true {
                                CinemaIOSDoubanLabel(id: d.imdbId, initial: d.douban, showVotes: true)
                                    .font(.system(size: 13, weight: .medium))
                            }
                            if let rt = d.runtime, rt > 0 {
                                Text("\(rt / 60) 分钟").font(.system(size: 13)).foregroundStyle(CinemaIOSTheme.secondary)
                            }
                            if d.type == "Series", !d.seasons.isEmpty {
                                Text("\(d.seasons.count) 季").font(.system(size: 13)).foregroundStyle(CinemaIOSTheme.secondary)
                            }
                        }

                        // Apple TV 式单色低调等宽微标（彻底去五彩碎块）
                        if let specs {
                            CinemaIOSFlowLayout(spacing: 6, lineSpacing: 6) {
                                ForEach(specs.badges, id: \.self) { badge in
                                    CinemaIOSSpecBadge(text: badge, style: .solid)
                                }
                                if let gb = specs.sizeGb, gb > 0 {
                                    CinemaIOSSpecBadge(text: String(format: "%.1f GB", gb), style: .outlined)
                                }
                                ForEach(specs.subs.prefix(3), id: \.self) { sub in
                                    CinemaIOSSpecBadge(text: sub, style: .outlined)
                                }
                            }
                        }

                        // 多版本切换
                        if d.versions.count > 1 {
                            ScrollView(.horizontal, showsIndicators: false) {
                                HStack(spacing: 8) {
                                    ForEach(d.versions) { v in
                                        let sel = activeVer?.id == v.id
                                        Button {
                                            store.selectedVersionID = v.id
                                        } label: {
                                            Text(v.label)
                                                .font(.system(size: 12, weight: sel ? .semibold : .regular))
                                                .foregroundStyle(sel ? Color.black.opacity(0.92) : CinemaIOSTheme.secondary)
                                                .padding(.horizontal, 12)
                                                .frame(height: 30)
                                                .background(sel ? CinemaIOSTheme.primary : Color.white.opacity(0.08), in: Capsule())
                                        }
                                    }
                                }
                            }
                        }

                        // 主播放按钮（暖琥珀唯一强调色）
                        HStack(spacing: 10) {
                            Button {
                                Task { await store.playItem(id: playTargetID, sourceID: sourceID) }
                            } label: {
                                HStack(spacing: 8) {
                                    Image(systemName: "play.fill")
                                    Text(playButtonTitle(d))
                                        .font(.system(size: 15.5, weight: .semibold))
                                        .lineLimit(1)
                                }
                                .foregroundStyle(.white)
                                .frame(maxWidth: .infinity)
                                .frame(height: 46)
                                .background(CinemaIOSTheme.amber, in: Capsule())
                            }

                            if shouldShowFromStart(d) {
                                Button {
                                    let target = d.type == "Series" ? (d.episodes.first?.id ?? playTargetID) : playTargetID
                                    Task { await store.playItem(id: target, sourceID: sourceID, fromStart: true) }
                                } label: {
                                    Image(systemName: "backward.end.fill")
                                        .font(.system(size: 15))
                                        .foregroundStyle(CinemaIOSTheme.primary)
                                        .frame(width: 46, height: 46)
                                        .cinemaGlassCapsule(interactive: true)
                                }
                                .accessibilityLabel("从头播放")
                            }
                        }

                        // 简介
                        if !d.overview.isEmpty {
                            VStack(alignment: .leading, spacing: 4) {
                                Text(d.overview)
                                    .font(.system(size: 14))
                                    .lineSpacing(4)
                                    .foregroundStyle(CinemaIOSTheme.primary.opacity(0.84))
                                    .lineLimit(overviewExpanded ? nil : 4)
                                if d.overview.count > 90 {
                                    Button(overviewExpanded ? "收起简介" : "展开全部") {
                                        withAnimation(.snappy(duration: 0.2)) { overviewExpanded.toggle() }
                                    }
                                    .font(.system(size: 12.5, weight: .medium))
                                    .foregroundStyle(CinemaIOSTheme.tertiary)
                                }
                            }
                        }

                        // 分季与无框选集
                        if d.type == "Series" {
                            episodesSection(d, proxy: proxy)
                        }

                        // 演职员（对齐 Mac：圆形头像可点击查看人物作品墙）
                        if !richPeople.isEmpty {
                            VStack(alignment: .leading, spacing: 10) {
                                HStack {
                                    Text("演职人员")
                                        .font(.system(size: 14, weight: .semibold))
                                        .foregroundStyle(CinemaIOSTheme.primary)
                                    Spacer()
                                    if let raw = d.tmdbId, let id = Int(raw), id > 0, d.type == "Movie" || d.type == "Series" {
                                        Button("探索完整资料 →") {
                                            let item = ExploreTitle(kind: d.type == "Movie" ? .movie : .tv,
                                                                    id: id, title: d.name, poster: d.poster)
                                            store.discovery.open(item, client: store.client)
                                            pushedExploreWork = CinemaIOSExploreTarget(work: item)
                                        }
                                        .font(.system(size: 12.5, weight: .medium))
                                        .foregroundStyle(CinemaIOSTheme.secondary)
                                    }
                                }
                                ScrollView(.horizontal, showsIndicators: false) {
                                    HStack(alignment: .top, spacing: 14) {
                                        ForEach(Array(richPeople.prefix(16).enumerated()), id: \.offset) { _, person in
                                            Button {
                                                if let pid = person.id, pid > 0 {
                                                    selectedPerson = CinemaIOSPersonTarget(
                                                        person: person,
                                                        path: "api/cinema/discover/person/\(pid)"
                                                    )
                                                } else {
                                                    store.quickSearchFromTag(person.name)
                                                }
                                            } label: {
                                                VStack(spacing: 6) {
                                                    Color.clear
                                                        .frame(width: 64, height: 64)
                                                        .overlay {
                                                            CinemaIOSRemoteImage(
                                                                urlString: person.image,
                                                                fallbackSymbol: "person.fill",
                                                                targetPixelSize: CGSize(width: 140, height: 140)
                                                            )
                                                        }
                                                        .clipShape(Circle())
                                                        .overlay(Circle().strokeBorder(Color.white.opacity(0.12), lineWidth: 0.6))
                                                    Text(person.name)
                                                        .font(.system(size: 12, weight: .medium))
                                                        .foregroundStyle(CinemaIOSTheme.primary)
                                                        .lineLimit(1)
                                                    Text(person.role)
                                                        .font(.system(size: 10.5))
                                                        .foregroundStyle(CinemaIOSTheme.tertiary)
                                                        .lineLimit(1)
                                                }
                                                .frame(width: 78)
                                            }
                                            .buttonStyle(.plain)
                                        }
                                    }
                                }
                            }
                        } else if !d.people.isEmpty {
                            VStack(alignment: .leading, spacing: 8) {
                                HStack {
                                    Text("演职员")
                                        .font(.system(size: 14, weight: .semibold))
                                        .foregroundStyle(CinemaIOSTheme.primary)
                                    Spacer()
                                    if let raw = d.tmdbId, let id = Int(raw), id > 0, d.type == "Movie" || d.type == "Series" {
                                        Button("探索演职员作品 →") {
                                            let item = ExploreTitle(kind: d.type == "Movie" ? .movie : .tv,
                                                                    id: id, title: d.name, poster: d.poster)
                                            store.discovery.open(item, client: store.client)
                                            pushedExploreWork = CinemaIOSExploreTarget(work: item)
                                        }
                                        .font(.system(size: 12.5, weight: .medium))
                                        .foregroundStyle(CinemaIOSTheme.secondary)
                                    }
                                }
                                CinemaIOSFlowLayout(spacing: 6, lineSpacing: 6) {
                                    ForEach(d.people.prefix(12), id: \.self) { person in
                                        Button {
                                            store.quickSearchFromTag(person)
                                        } label: {
                                            Text(person)
                                                .font(.system(size: 12))
                                                .foregroundStyle(CinemaIOSTheme.secondary)
                                                .padding(.horizontal, 10)
                                                .padding(.vertical, 5)
                                                .background(Color.white.opacity(0.07), in: Capsule())
                                        }
                                        .buttonStyle(.plain)
                                    }
                                }
                            }
                        }

                        // 匹配有误折叠块
                        DisclosureGroup("匹配有误？让虹夏核对", isExpanded: $showMatchCorrection) {
                            VStack(alignment: .leading, spacing: 10) {
                                Text("先由虹夏核对这部片的元数据匹配，确认前不会改动片库和进度。")
                                    .font(.system(size: 12.5))
                                    .foregroundStyle(CinemaIOSTheme.secondary)
                                Button {
                                    store.draftMatchCorrection(for: d)
                                } label: {
                                    Label("起草纠错给虹夏", systemImage: "sparkles")
                                        .font(.system(size: 13, weight: .semibold))
                                        .foregroundStyle(CinemaIOSTheme.primary)
                                        .padding(.horizontal, 14)
                                        .frame(height: 34)
                                        .cinemaGlassCapsule(interactive: true)
                                }
                            }
                            .padding(.top, 8)
                        }
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(CinemaIOSTheme.tertiary)
                        .tint(CinemaIOSTheme.tertiary)
                    }
                    .padding(.horizontal, CinemaIOSTheme.gutter)
                }
                .padding(.bottom, 40)
            }
            .ignoresSafeArea(edges: .top)
            .onAppear { syncChunk(for: d) }
            .onChange(of: d.seasonId) { _, _ in syncChunk(for: d) }
        }
    }

    private func playButtonTitle(_ d: CinemaItemDetail) -> String {
        if d.type == "Series", let next = d.next {
            let code = next.episodeCode ?? next.name
            if next.progress.position > 10 {
                return "继续 \(code) · \(cinemaFmtTime(next.progress.position))"
            }
            return "播放 \(code)"
        }
        if d.progress.position > 10 {
            return "继续播放 · \(cinemaFmtTime(d.progress.position))"
        }
        return "立即播放"
    }

    private func shouldShowFromStart(_ d: CinemaItemDetail) -> Bool {
        if d.type == "Series" {
            return (d.next?.progress.position ?? 0) > 10 || d.episodes.contains(where: \.progress.played)
        }
        return d.progress.position > 10
    }

    private func syncChunk(for d: CinemaItemDetail) {
        guard d.episodes.count > Self.chunkSize, let nextID = d.next?.id,
              let idx = d.episodes.firstIndex(where: { $0.id == nextID }) else {
            selectedEpisodeChunk = 0
            return
        }
        selectedEpisodeChunk = idx / Self.chunkSize
    }

    private func episodesSection(_ d: CinemaItemDetail, proxy: ScrollViewProxy) -> some View {
        let seasonBestScore: Double? = d.episodes.compactMap { $0.epRating?.score }.max()
        let hasImdbEpScores = d.episodes.contains { $0.epRating != nil }
        let hasBgmEpBuzz = !hasImdbEpScores && d.episodes.contains { $0.epBuzz?.hot == true }
        let scorePoints: [CinemaIOSEpisodeScorePoint] = d.episodes.enumerated().map { idx, ep in
            CinemaIOSEpisodeScorePoint(
                id: ep.id,
                episodeNumber: ep.episode ?? (idx + 1),
                title: ep.name,
                score: ep.epRating?.score,
                votes: ep.epRating?.votes,
                comments: ep.epBuzz?.comments,
                isHot: ep.epBuzz?.hot ?? false,
                isNextUp: d.next?.id == ep.id
            )
        }

        return VStack(alignment: .leading, spacing: 12) {
            HStack {
                if !d.seasons.isEmpty {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 8) {
                            ForEach(d.seasons) { season in
                                let active = (store.selectedSeasonID ?? d.seasonId) == season.id
                                Button {
                                    store.selectSeason(seriesID: d.id, seasonID: season.id)
                                } label: {
                                    Text(season.name)
                                        .font(.system(size: 13, weight: active ? .semibold : .medium))
                                        .foregroundStyle(active ? Color.black.opacity(0.92) : CinemaIOSTheme.secondary)
                                        .padding(.horizontal, 12)
                                        .frame(height: 30)
                                        .background(active ? CinemaIOSTheme.primary : Color.white.opacity(0.08), in: Capsule())
                                }
                            }
                        }
                    }
                }
                if hasImdbEpScores {
                    Text("IMDb")
                        .font(.system(size: 10.5, weight: .medium, design: .monospaced))
                        .foregroundStyle(CinemaIOSTheme.tertiary)
                } else if hasBgmEpBuzz {
                    Text("热议")
                        .font(.system(size: 10.5, weight: .medium))
                        .foregroundStyle(CinemaIOSTheme.tertiary)
                }
                Button {
                    store.toggleHideUnwatchedSpoilers()
                } label: {
                    Image(systemName: store.hideUnwatchedSpoilers ? "eye.slash.fill" : "eye")
                        .font(.system(size: 14))
                        .foregroundStyle(store.hideUnwatchedSpoilers ? CinemaIOSTheme.primary : CinemaIOSTheme.tertiary)
                        .frame(width: 32, height: 32)
                }
                .accessibilityLabel("防剧透开关")
            }

            if !store.isLoadingEpisodes {
                CinemaIOSEpisodeScoreStripView(points: scorePoints) { pt in
                    if d.episodes.count > Self.chunkSize,
                       let idx = d.episodes.firstIndex(where: { $0.id == pt.id }) {
                        selectedEpisodeChunk = idx / Self.chunkSize
                        DispatchQueue.main.async {
                            withAnimation { proxy.scrollTo("ep-\(pt.id)", anchor: .center) }
                        }
                    } else {
                        withAnimation { proxy.scrollTo("ep-\(pt.id)", anchor: .center) }
                    }
                }
            }

            if d.episodes.count > Self.chunkSize {
                let totalChunks = (d.episodes.count + Self.chunkSize - 1) / Self.chunkSize
                HStack {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 6) {
                            ForEach(0..<totalChunks, id: \.self) { chunk in
                                let s = chunk * Self.chunkSize + 1
                                let e = min(d.episodes.count, (chunk + 1) * Self.chunkSize)
                                let active = chunk == selectedEpisodeChunk
                                Button("\(s)–\(e)") {
                                    selectedEpisodeChunk = chunk
                                }
                                .font(.system(size: 12, weight: active ? .semibold : .regular, design: .monospaced))
                                .foregroundStyle(active ? Color.black.opacity(0.92) : CinemaIOSTheme.secondary)
                                .padding(.horizontal, 10)
                                .frame(height: 28)
                                .background(active ? CinemaIOSTheme.primary : Color.white.opacity(0.07), in: Capsule())
                            }
                        }
                    }
                    if let nextID = d.next?.id, let idx = d.episodes.firstIndex(where: { $0.id == nextID }) {
                        Button("定位下一集") {
                            selectedEpisodeChunk = idx / Self.chunkSize
                            DispatchQueue.main.async {
                                withAnimation { proxy.scrollTo("ep-\(nextID)", anchor: .center) }
                            }
                        }
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(CinemaIOSTheme.primary)
                    }
                }
            }

            if store.isLoadingEpisodes {
                ProgressView().frame(maxWidth: .infinity).padding(.vertical, 20)
            } else {
                let slice: [CinemaCard] = {
                    guard d.episodes.count > Self.chunkSize else { return d.episodes }
                    let s = min(d.episodes.count, selectedEpisodeChunk * Self.chunkSize)
                    let e = min(d.episodes.count, s + Self.chunkSize)
                    return Array(d.episodes[s..<e])
                }()
                let nextIdx = d.next.flatMap { nxt in d.episodes.firstIndex(where: { $0.id == nxt.id }) }
                let offset = d.episodes.count > Self.chunkSize ? selectedEpisodeChunk * Self.chunkSize : 0

                // 无框细线选集列表（去描边灰卡片框，突出 16:9 缩略图与进度微条）
                LazyVStack(spacing: 0) {
                    ForEach(Array(slice.enumerated()), id: \.element.id) { localIdx, ep in
                        let absIdx = offset + localIdx
                        let isNext = (d.next?.id == ep.id)
                        let blurSpoiler = store.hideUnwatchedSpoilers && !ep.progress.played && !isNext && ep.progress.percent < 1 && (nextIdx == nil || absIdx > nextIdx!)
                        episodeRow(
                            ep,
                            isNext: isNext,
                            isSeasonBest: seasonBestScore != nil && ep.epRating?.score == seasonBestScore && (seasonBestScore ?? 0) >= 8.5,
                            blurSpoiler: blurSpoiler
                        )
                            .id("ep-\(ep.id)")
                        if localIdx < slice.count - 1 {
                            Divider()
                                .overlay(CinemaIOSTheme.hairline)
                                .padding(.leading, 134)
                        }
                    }
                }
            }
        }
    }

    private func episodeRow(_ ep: CinemaCard, isNext: Bool, isSeasonBest: Bool = false, blurSpoiler: Bool) -> some View {
        Button {
            Task { await store.playItem(id: ep.id) }
        } label: {
            HStack(spacing: 12) {
                ZStack(alignment: .bottom) {
                    Color.clear
                        .frame(width: 122, height: 68)
                        .overlay {
                            CinemaIOSRemoteImage(
                                urlString: ep.still ?? ep.backdrop,
                                fallbackSymbol: "play.rectangle",
                                targetPixelSize: CGSize(width: 300, height: 168)
                            )
                            .blur(radius: blurSpoiler ? 14 : 0)
                        }
                        .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
                        .overlay(
                            RoundedRectangle(cornerRadius: 8, style: .continuous)
                                .strokeBorder(isNext ? CinemaIOSTheme.amberGlow.opacity(0.65) : Color.white.opacity(0.08), lineWidth: isNext ? 1.2 : 0.5)
                        )
                    if ep.progress.percent > 1 && !ep.progress.played {
                        CinemaIOSProgressBar(percent: ep.progress.percent, height: 3)
                            .padding(5)
                    }
                }

                VStack(alignment: .leading, spacing: 4) {
                    HStack(spacing: 6) {
                        if let num = ep.episode {
                            Text(String(format: "%02d", num))
                                .font(.system(size: 12, weight: .semibold, design: .monospaced))
                                .foregroundStyle(isNext ? CinemaIOSTheme.amberGlow : CinemaIOSTheme.tertiary)
                        }
                        Text(ep.name)
                            .font(.system(size: 14, weight: isNext ? .semibold : .medium))
                            .foregroundStyle(ep.progress.played ? CinemaIOSTheme.secondary : CinemaIOSTheme.primary)
                            .lineLimit(1)
                    }
                    if !ep.overview.isEmpty {
                        Text(blurSpoiler ? "未看集剧情已隐藏" : ep.overview)
                            .font(.system(size: 12))
                            .foregroundStyle(CinemaIOSTheme.tertiary)
                            .lineLimit(2)
                    }
                    HStack(spacing: 8) {
                        if let rt = ep.runtime, rt > 0 {
                            Text("\(max(1, rt / 60)) 分钟")
                        }
                        if let epR = ep.epRating, epR.score > 0 {
                            let highlight = epR.score >= 9.0 || isSeasonBest
                            Text("★ \(String(format: "%.1f", epR.score))")
                                .font(.system(size: 11, weight: highlight ? .bold : .semibold, design: .monospaced))
                                .foregroundStyle(highlight ? CinemaIOSTheme.amberGlow : CinemaIOSTheme.primary.opacity(0.84))
                        } else if let buzz = ep.epBuzz, buzz.hot {
                            HStack(spacing: 2) {
                                Image(systemName: "flame.fill").font(.system(size: 9))
                                Text("热议")
                            }
                            .font(.system(size: 10.5, weight: .semibold))
                            .foregroundStyle(CinemaIOSTheme.amberGlow)
                        }
                        if ep.progress.played {
                            Text("已看").foregroundStyle(CinemaIOSTheme.secondary)
                        } else if isNext {
                            Text("下一集").foregroundStyle(CinemaIOSTheme.amberGlow)
                        }
                    }
                    .font(.system(size: 11))
                    .foregroundStyle(CinemaIOSTheme.tertiary)
                }
                Spacer(minLength: 0)
            }
            .padding(.vertical, 10)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}

// MARK: - iOS 整季口碑 / 讨论热度迷你走势条

struct CinemaIOSEpisodeScorePoint: Identifiable, Equatable {
    let id: String
    let episodeNumber: Int
    let title: String
    let score: Double?
    let votes: Int?
    let comments: Int?
    let isHot: Bool
    let isNextUp: Bool
}

struct CinemaIOSEpisodeScoreStripView: View {
    let points: [CinemaIOSEpisodeScorePoint]
    var subtitle: String? = nil
    var onSelect: ((CinemaIOSEpisodeScorePoint) -> Void)? = nil
    @State private var selectedID: String?

    private var ratedPoints: [CinemaIOSEpisodeScorePoint] { points.filter { ($0.score ?? 0) > 0 } }
    private var buzzPoints: [CinemaIOSEpisodeScorePoint] { points.filter { ($0.comments ?? 0) > 0 } }
    private var useRatings: Bool { ratedPoints.count >= 2 }
    private var useBuzz: Bool { !useRatings && buzzPoints.count >= 4 }

    private var activePoint: CinemaIOSEpisodeScorePoint? {
        guard let selectedID else { return nil }
        return points.first(where: { $0.id == selectedID })
    }

    var body: some View {
        if useRatings || useBuzz {
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 8) {
                    if useRatings {
                        let avg = ratedPoints.compactMap(\.score).reduce(0, +) / Double(ratedPoints.count)
                        let peak = ratedPoints.max(by: { ($0.score ?? 0) < ($1.score ?? 0) })
                        Text(subtitle ?? "本季口碑")
                            .font(.system(size: 11.5, weight: .semibold))
                            .foregroundStyle(CinemaIOSTheme.secondary)
                        Text(String(format: "均 %.1f", avg))
                            .font(.system(size: 11.5, weight: .semibold, design: .monospaced))
                            .foregroundStyle(CinemaIOSTheme.primary)
                        if let peak, let sc = peak.score {
                            Text(String(format: "高 E%02d %.1f", peak.episodeNumber, sc))
                                .font(.system(size: 11, design: .monospaced))
                                .foregroundStyle(sc >= 9.0 ? CinemaIOSTheme.amberGlow : CinemaIOSTheme.secondary)
                        }
                    } else {
                        let hotCount = buzzPoints.filter(\.isHot).count
                        Text(subtitle ?? "Bangumi 讨论走势")
                            .font(.system(size: 11.5, weight: .semibold))
                            .foregroundStyle(CinemaIOSTheme.secondary)
                        if hotCount > 0 {
                            Text("\(hotCount) 集热议")
                                .font(.system(size: 11, weight: .semibold, design: .monospaced))
                                .foregroundStyle(CinemaIOSTheme.amberGlow)
                        }
                    }
                    Spacer(minLength: 4)
                    if let pt = activePoint {
                        if let sc = pt.score, sc > 0 {
                            Text(String(format: "E%02d · %.1f", pt.episodeNumber, sc))
                                .font(.system(size: 11, weight: .semibold, design: .monospaced))
                                .foregroundStyle(sc >= 9.0 ? CinemaIOSTheme.amberGlow : CinemaIOSTheme.primary)
                        } else if let c = pt.comments, c > 0 {
                            Text("E\(String(format: "%02d", pt.episodeNumber)) · \(c) 评\(pt.isHot ? " · 热议" : "")")
                                .font(.system(size: 11, weight: .semibold, design: .monospaced))
                                .foregroundStyle(pt.isHot ? CinemaIOSTheme.amberGlow : CinemaIOSTheme.primary)
                        }
                    }
                }

                let maxComments = Double(buzzPoints.compactMap(\.comments).max() ?? 1)
                let barW: CGFloat = points.count <= 14 ? 16 : (points.count <= 26 ? 11 : 8)
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(alignment: .bottom, spacing: points.count <= 24 ? 5 : 3) {
                        ForEach(points) { pt in
                            let sel = selectedID == pt.id
                            let ratio = barRatio(for: pt, maxComments: maxComments)
                            VStack(spacing: 2) {
                                RoundedRectangle(cornerRadius: 2.5, style: .continuous)
                                    .fill(barColor(for: pt, selected: sel))
                                    .frame(width: barW, height: max(4, 24 * ratio))
                                if points.count <= 20 || pt.episodeNumber == 1 || pt.episodeNumber % 5 == 0 || sel {
                                    Text("\(pt.episodeNumber)")
                                        .font(.system(size: 8.5, weight: sel ? .bold : .regular, design: .monospaced))
                                        .foregroundStyle(sel ? CinemaIOSTheme.primary : CinemaIOSTheme.tertiary)
                                        .frame(width: max(barW, 13))
                                        .lineLimit(1)
                                } else {
                                    Color.clear.frame(width: barW, height: 10)
                                }
                            }
                            .frame(height: 38, alignment: .bottom)
                            .contentShape(Rectangle())
                            .onTapGesture {
                                selectedID = pt.id
                                onSelect?(pt)
                            }
                        }
                    }
                }
            }
            .padding(.vertical, 2)
        }
    }

    private func barRatio(for pt: CinemaIOSEpisodeScorePoint, maxComments: Double) -> CGFloat {
        if useRatings {
            guard let sc = pt.score, sc > 0 else { return 0.14 }
            let clamped = min(10.0, max(5.5, sc))
            return CGFloat(0.18 + ((clamped - 5.5) / 4.5) * 0.82)
        }
        guard let c = pt.comments, c > 0, maxComments > 0 else { return 0.14 }
        return CGFloat(0.18 + (Double(c) / maxComments) * 0.82)
    }

    private func barColor(for pt: CinemaIOSEpisodeScorePoint, selected: Bool) -> Color {
        if useRatings {
            guard let sc = pt.score, sc > 0 else { return Color.white.opacity(0.14) }
            if sc >= 9.0 { return CinemaIOSTheme.amberGlow.opacity(selected ? 1.0 : 0.92) }
            if sc >= 8.5 { return CinemaIOSTheme.amberGlow.opacity(selected ? 0.90 : 0.62) }
            if sc >= 7.5 { return Color.white.opacity(selected ? 0.78 : 0.45) }
            return Color.white.opacity(selected ? 0.55 : 0.25)
        }
        if pt.isHot { return CinemaIOSTheme.amberGlow.opacity(selected ? 1.0 : 0.90) }
        return Color.white.opacity(selected ? 0.65 : 0.30)
    }
}
