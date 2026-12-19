import SwiftUI

/// 影视详情页（1:1 复原原版整页剧照铺底 + Swiftfin 双层规格徽章与响应式流式排布）：
/// - 整页 `CinemaBackdropStage` 剧照铺底，零生硬小海报拼接；
/// - 支持先切版本预览规格 + 恢复默认版本、从头播放、匹配有误起草给虹夏、分季「下一集」高亮、自动回到默认季、失败重试。
struct ItemDetailView: View {
    @Environment(CinemaStore.self) private var store
    @State private var showMatchCorrection = false
    @State private var showSubtitleList = false
    @State private var isScrolledDeep = false
    @State private var isPlayButtonHovered = false
    @State private var selectedEpisodeChunk = 0
    @State private var overviewExpanded = false
    @State private var richPeople: [ExplorePerson] = []

    private static let episodeChunkSize = 50
    private static let finishFormatter: DateFormatter = {
        let df = DateFormatter()
        df.dateFormat = "HH:mm"
        return df
    }()

    var body: some View {
        ZStack(alignment: .topLeading) {
            if let d = store.currentDetail {
                let bgURL = d.backdrop ?? d.poster
                let isPoster = (d.backdrop == nil || d.backdrop?.isEmpty == true)
                CinemaBackdropStage(
                    urlString: bgURL,
                    isPosterFallback: isPoster,
                    isDeep: isScrolledDeep
                )
                detailScroll(d)
            } else {
                // 对照 tsukimi：冷启动未命中缓存时先用触发卡片的大剧照铺底，消除黑屏闪烁
                if let preview = store.detailPreviewCard, let bg = preview.backdrop ?? preview.still ?? preview.poster {
                    CinemaBackdropStage(
                        urlString: bg,
                        isPosterFallback: preview.backdrop == nil && preview.still == nil,
                        isDeep: false
                    )
                } else {
                    CinemaTheme.canvas.ignoresSafeArea()
                }
                if store.isLoadingDetail {
                    // 左上角对齐预览骨架，与正式详情页完全同锚点，零冷启跳变
                    VStack(alignment: .leading, spacing: 14) {
                        if let preview = store.detailPreviewCard {
                            CinemaLogoOrTitle(
                                logoURL: preview.logo,
                                title: preview.displayTitle,
                                maxWidth: 460,
                                maxHeight: 112,
                                fontSize: 40
                            )
                            if !preview.subtitleLine.isEmpty {
                                Text(preview.subtitleLine)
                                    .font(.system(size: 13.5, weight: .medium))
                                    .foregroundStyle(CinemaTheme.secondary)
                            }
                            if !preview.overview.isEmpty {
                                Text(preview.overview)
                                    .font(.system(size: 14.5))
                                    .lineSpacing(4.5)
                                    .lineLimit(3)
                                    .frame(maxWidth: 660, alignment: .leading)
                                    .foregroundStyle(CinemaTheme.primary.opacity(0.84))
                            }
                        } else {
                            HStack(spacing: 8) {
                                ProgressView().controlSize(.small)
                                Text("正在读取详情…").foregroundStyle(CinemaTheme.secondary)
                            }
                        }
                        Spacer()
                    }
                    .padding(.horizontal, CinemaTheme.gutter)
                    .padding(.top, 82)
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
                } else if let err = store.detailError {
                    VStack(spacing: 14) {
                        Spacer()
                        Image(systemName: "exclamationmark.triangle")
                            .font(.system(size: 30, weight: .light))
                            .foregroundStyle(CinemaTheme.tertiary)
                        Text("读不到这部片的详情")
                            .font(.system(size: 17, weight: .semibold))
                            .foregroundStyle(CinemaTheme.primary)
                        Text(err)
                            .font(.system(size: 13))
                            .foregroundStyle(CinemaTheme.secondary)
                        HStack(spacing: 10) {
                            Button("重试详情") { store.retryDetail() }
                                .font(.system(size: 13, weight: .semibold))
                                .foregroundStyle(.white)
                                .padding(.horizontal, 18)
                                .frame(height: 34)
                                .background(CinemaTheme.amber, in: Capsule())
                                .buttonStyle(.plain)
                            Button("返回") { store.popDetail() }
                                .font(.system(size: 13, weight: .medium))
                                .foregroundStyle(CinemaTheme.primary)
                                .padding(.horizontal, 16)
                                .frame(height: 34)
                                .cinemaNavGlassCapsule(interactive: true)
                                .buttonStyle(.plain)
                        }
                        .padding(.top, 4)
                        Spacer()
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                }
            }
        }
        .overlay {
            if let ap = store.detailPerson {
                PersonWall(person: ap.person, path: ap.path) { work in
                    store.visitWorkFromDetailPerson(work)
                }
                .id(ap.path)
                .transition(.opacity)
            }
        }
        .task(id: store.currentDetail?.id) {
            richPeople = []
            store.detailPerson = nil
            guard let d = store.currentDetail,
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

    /// 当前正在预览/选中的版本（切版本先刷新规格，点播放才播该版）
    private func activeVersion(for d: CinemaItemDetail) -> CinemaVersionMeta? {
        if let sel = store.selectedVersionID, let hit = d.versions.first(where: { $0.id == sel }) {
            return hit
        }
        return d.versions.first(where: \.selected) ?? d.versions.first
    }

    private func effectiveSpecs(for d: CinemaItemDetail) -> CinemaSpecs? {
        activeVersion(for: d)?.specs ?? d.specs
    }

    private func detailScroll(_ d: CinemaItemDetail) -> some View {
        let specs = effectiveSpecs(for: d)
        let activeVer = activeVersion(for: d)
        let isCustomVersion = (store.selectedVersionID != nil && store.selectedVersionID != d.versions.first(where: \.selected)?.id)

        return ScrollViewReader { scrollProxy in
            ScrollView {
                VStack(alignment: .leading, spacing: 0) {
                    // 左侧大剧照上的焦点内容块（对齐原版 .sp-cin-hero.is-detail）
                    VStack(alignment: .leading, spacing: 14) {
                        CinemaLogoOrTitle(
                            logoURL: d.logo,
                            title: d.name,
                            maxWidth: 460,
                            maxHeight: 128,
                            fontSize: 40
                        )

                    if !d.original.isEmpty && d.original != d.name {
                        Text(d.original)
                            .font(.system(size: 13.5, weight: .medium))
                            .foregroundStyle(CinemaTheme.tertiary)
                    }

                    // 剧集待播单集副标题（对照 tsukimi：点击播放前一眼看清接下来要看哪一集）
                    if d.type == "Series", let nextEp = d.next {
                        HStack(spacing: 8) {
                            if let code = nextEp.episodeCode {
                                Text(code)
                                    .font(.system(size: 13, weight: .semibold, design: .monospaced))
                                    .foregroundStyle(CinemaTheme.primary.opacity(0.92))
                            }
                            if !nextEp.name.isEmpty {
                                Text(nextEp.name)
                                    .font(.system(size: 14, weight: .medium))
                                    .foregroundStyle(CinemaTheme.secondary)
                                    .lineLimit(1)
                            }
                            if let remain = nextEp.remainText {
                                Text("· \(remain)")
                                    .font(.system(size: 12.5, design: .monospaced))
                                    .foregroundStyle(CinemaTheme.tertiary)
                            }
                        }
                    }

                    // 元信息一行（年份 / 评分 / 季数 / 时长 / 分级 / 流派）
                    CinemaFlowLayout(spacing: 10, lineSpacing: 6) {
                        if let year = d.year {
                            metaText(String(year), mono: true)
                        }
                        if let score = d.displayScore {
                            Text(score)
                                .font(.system(size: 13.5, weight: .semibold, design: .monospaced))
                                .foregroundStyle(CinemaTheme.primary.opacity(0.90))
                        }
                        if d.displayScore?.contains("豆瓣") != true {
                            DoubanLabel(id: d.imdbId, initial: d.douban, showVotes: true).font(.system(size: 13, weight: .medium))
                        }
                        if let cnt = d.childCount, cnt > 0, d.type == "Series" {
                            metaText("\(cnt) 季")
                        } else if !d.seasons.isEmpty, d.type == "Series" {
                            metaText("\(d.seasons.count) 季")
                        }
                        if let runtime = d.runtime, runtime > 0 {
                            metaText("\(runtime / 60) 分钟")
                        }
                        if let off = d.official, !off.isEmpty {
                            CinemaSpecBadge(text: off, style: .outlined)
                        }
                        if !d.genres.isEmpty {
                            HStack(spacing: 5) {
                                ForEach(Array(d.genres.enumerated()), id: \.offset) { idx, g in
                                    if idx > 0 {
                                        Text("/")
                                            .font(.system(size: 12.5))
                                            .foregroundStyle(CinemaTheme.tertiary)
                                    }
                                    ClickableGenreLink(genre: g) {
                                        store.quickSearchFromTag(g)
                                    }
                                }
                            }
                        }
                    }

                    // 技术规格与字幕微标（Apple TV 式低调单色等宽微标，零五彩噪块）
                    if let specs {
                        CinemaFlowLayout(spacing: 6, lineSpacing: 6) {
                            ForEach(specs.badges, id: \.self) { badge in
                                CinemaSpecBadge(text: badge, style: .solid)
                            }
                            if let gb = specs.sizeGb, gb > 0 {
                                CinemaSpecBadge(text: String(format: "%.1f GB", gb), style: .outlined)
                            }
                            if !specs.subs.isEmpty {
                                ForEach(specs.subs.prefix(5), id: \.self) { sub in
                                    let isChinese = sub.contains("中") || sub.contains("简") || sub.contains("繁") || sub.contains("双语")
                                    CinemaSpecBadge(text: sub, style: isChinese ? .accent : .outlined)
                                }
                            } else if d.type != "Series" {
                                CinemaSpecBadge(
                                    text: d.imageSubsOnly == true ? "图形字幕" : "可在线搜字幕",
                                    style: .outlined
                                )
                            }
                            if !d.subtitles.isEmpty {
                                Button {
                                    withAnimation(.easeOut(duration: 0.16)) { showSubtitleList.toggle() }
                                } label: {
                                    HStack(spacing: 4) {
                                        Text("字幕 \(d.subtitles.count)")
                                        Image(systemName: showSubtitleList ? "chevron.up" : "chevron.down")
                                            .font(.system(size: 9, weight: .semibold))
                                    }
                                    .font(.system(size: 10.5, weight: .medium))
                                    .foregroundStyle(CinemaTheme.secondary)
                                    .padding(.horizontal, 7)
                                    .padding(.vertical, 2.5)
                                    .background(Color.white.opacity(0.06), in: RoundedRectangle(cornerRadius: 4.5, style: .continuous))
                                }
                                .buttonStyle(CinemaTactileButtonStyle())
                            }
                            if let imdb = d.imdbId, imdb.hasPrefix("tt"),
                               let url = URL(string: "https://www.imdb.com/title/\(imdb)/") {
                                Link("IMDb ↗", destination: url)
                                    .font(.system(size: 11.5, weight: .medium))
                                    .foregroundStyle(CinemaTheme.secondary)
                                    .padding(.leading, 4)
                            }
                        }

                        if showSubtitleList && !d.subtitles.isEmpty {
                            CinemaFlowLayout(spacing: 6, lineSpacing: 6) {
                                ForEach(Array(d.subtitles.enumerated()), id: \.offset) { _, sub in
                                    let extTag = sub.external ? " · 外挂" : ""
                                    CinemaSpecBadge(text: "\(sub.label)\(extTag)", style: .outlined)
                                }
                            }
                            .padding(10)
                            .background(Color.white.opacity(0.05), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                        }
                    }

                    if activeVer?.playable == false || (d.type != "Series" && d.playable == false) {
                        HStack(spacing: 8) {
                            Image(systemName: "exclamationmark.triangle.fill")
                                .font(.system(size: 12))
                                .foregroundStyle(CinemaTheme.amberGlow)
                            Text(d.why?.isEmpty == false ? d.why! : "当前片源可能需要使用原生播放器直连播放")
                                .font(.system(size: 12.5))
                                .foregroundStyle(CinemaTheme.secondary)
                        }
                        .padding(.horizontal, 12)
                        .padding(.vertical, 7)
                        .background(CinemaTheme.amberGlow.opacity(0.11), in: RoundedRectangle(cornerRadius: 9, style: .continuous))
                    }

                    if let tagline = d.tagline, !tagline.isEmpty {
                        Text(tagline)
                            .font(.system(size: 14, weight: .medium))
                            .foregroundStyle(CinemaTheme.primary.opacity(0.9))
                    }

                    if !d.overview.isEmpty {
                        let isLongOverview = d.overview.count > 110 || d.overview.contains("\n")
                        VStack(alignment: .leading, spacing: 5) {
                            Text(d.overview)
                                .font(.system(size: 14.5))
                                .lineSpacing(4.5)
                                .foregroundStyle(CinemaTheme.primary.opacity(0.84))
                                .lineLimit(overviewExpanded || !isLongOverview ? nil : 3)
                                .frame(maxWidth: 660, alignment: .leading)
                            if isLongOverview {
                                Button(overviewExpanded ? "收起简介" : "展开全部") {
                                    withAnimation(.snappy(duration: 0.2)) {
                                        overviewExpanded.toggle()
                                    }
                                }
                                .font(.system(size: 12, weight: .medium))
                                .foregroundStyle(CinemaTheme.tertiary)
                                .buttonStyle(.plain)
                            }
                        }
                    }

                    // 单一多版本切换条
                    if d.versions.count > 1 {
                        versionSelectorStrip(d: d, activeVersionID: activeVer?.id, isCustomVersion: isCustomVersion)
                    }

                    // 动作按钮条（自动换行，防窄窗溢出）
                    actionBar(d, activeVersion: activeVer, isCustomVersion: isCustomVersion)
                        .padding(.top, 6)

                    // 演职员：优先渲染带圆形头像的人物墙入口（点任一导演/演员/声优直接看作品海报墙），无头像时回退极简胶囊
                    if !richPeople.isEmpty {
                        VStack(alignment: .leading, spacing: 10) {
                            HStack(spacing: 12) {
                                Text("演职人员")
                                    .font(.system(size: 12, weight: .semibold))
                                    .foregroundStyle(CinemaTheme.tertiary)
                                if let raw = d.tmdbId, let id = Int(raw), id > 0, d.type == "Movie" || d.type == "Series" {
                                    CinemaInlineLinkButton(title: "在探索中查看完整资料 ↗", accent: true) {
                                        let item = ExploreTitle(kind: d.type == "Movie" ? .movie : .tv,
                                                                id: id, title: d.name, poster: d.poster)
                                        store.selectSection(.discover)
                                        store.discovery.open(item, client: store.client)
                                    }
                                }
                            }
                            ScrollView(.horizontal, showsIndicators: false) {
                                HStack(alignment: .top, spacing: 14) {
                                    ForEach(Array(richPeople.prefix(16).enumerated()), id: \.offset) { _, person in
                                        Button {
                                            if let pid = person.id, pid > 0 {
                                                let path = "api/cinema/discover/person/\(pid)"
                                                withAnimation(.easeOut(duration: 0.16)) {
                                                    store.openDetailPerson(person, path: path)
                                                }
                                            } else {
                                                store.quickSearchFromTag(person.name)
                                            }
                                        } label: {
                                            VStack(spacing: 6) {
                                                Color.clear.frame(width: 68, height: 68).overlay {
                                                    RemoteImage(
                                                        urlString: person.image,
                                                        targetPixelSize: CGSize(width: 160, height: 180),
                                                        fallbackSymbol: "person.fill"
                                                    ).equatable()
                                                }.clipShape(Circle())
                                                    .overlay(Circle().strokeBorder(Color.white.opacity(0.12), lineWidth: 0.6))
                                                Text(person.name)
                                                    .font(.system(size: 12, weight: .medium))
                                                    .foregroundStyle(CinemaTheme.primary)
                                                    .lineLimit(1)
                                                Text(person.role)
                                                    .font(.system(size: 10.5))
                                                    .foregroundStyle(CinemaTheme.tertiary)
                                                    .lineLimit(1)
                                            }
                                            .frame(width: 86)
                                            .contentShape(Rectangle())
                                        }
                                        .buttonStyle(CinemaTactileButtonStyle())
                                        .help("\(person.name) · \(person.role)")
                                    }
                                }
                            }
                        }
                        .padding(.top, 8)
                    } else if !d.people.isEmpty {
                        VStack(alignment: .leading, spacing: 6) {
                            HStack(spacing: 14) {
                                Text("演职员")
                                    .font(.system(size: 11.5, weight: .semibold))
                                    .foregroundStyle(CinemaTheme.tertiary)
                                if let raw = d.tmdbId, let id = Int(raw), id > 0, d.type == "Movie" || d.type == "Series" {
                                    CinemaInlineLinkButton(title: "探索演职员作品 ↗", accent: true) {
                                        let item = ExploreTitle(kind: d.type == "Movie" ? .movie : .tv,
                                                                id: id, title: d.name, poster: d.poster)
                                        store.selectSection(.discover)
                                        store.discovery.open(item, client: store.client)
                                    }
                                }
                            }
                            CinemaFlowLayout(spacing: 6, lineSpacing: 6) {
                                ForEach(d.people.prefix(12), id: \.self) { person in
                                    Button {
                                        store.quickSearchFromTag(person)
                                    } label: {
                                        Text(person)
                                            .font(.system(size: 12, weight: .medium))
                                            .foregroundStyle(CinemaTheme.secondary)
                                            .padding(.horizontal, 10)
                                            .padding(.vertical, 4)
                                            .background(Color.white.opacity(0.07), in: Capsule())
                                    }
                                    .buttonStyle(CinemaTactileButtonStyle())
                                    .help("在片库中搜索「\(person)」")
                                }
                            }
                        }
                        .frame(maxWidth: 720, alignment: .leading)
                        .padding(.top, 6)
                    }

                    // 匹配有误核对块仅在点击 ⋯ 菜单后展开，保持详情页英雄区干净无冗余
                    if showMatchCorrection {
                        VStack(alignment: .leading, spacing: 8) {
                            let verText = activeVer?.label.isEmpty == false ? "（\(activeVer!.label)）" : ""
                            Text("可先让虹夏核对当前条目\(verText)的作品匹配信息；确认前不会改片库和进度。")
                                .font(.system(size: 12.5))
                                .foregroundStyle(CinemaTheme.secondary)
                            HStack(spacing: 10) {
                                Button {
                                    store.draftMatchCorrection(for: d)
                                } label: {
                                    HStack(spacing: 6) {
                                        Image(systemName: "sparkles")
                                        Text("起草给虹夏的纠错请求")
                                    }
                                    .font(.system(size: 12.5, weight: .medium))
                                    .foregroundStyle(CinemaTheme.primary)
                                    .padding(.horizontal, 14)
                                    .frame(height: 32)
                                    .cinemaNavGlassCapsule(interactive: true)
                                }
                                .buttonStyle(CinemaTactileButtonStyle())

                                Button("收起") {
                                    withAnimation(.easeOut(duration: 0.16)) { showMatchCorrection = false }
                                }
                                .font(.system(size: 12))
                                .foregroundStyle(CinemaTheme.tertiary)
                                .buttonStyle(.plain)
                            }
                        }
                        .padding(12)
                        .frame(maxWidth: 520, alignment: .leading)
                        .background(Color.white.opacity(0.06), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                        .padding(.top, 4)
                    }
                }
                .padding(.horizontal, CinemaTheme.gutter)
                .padding(.top, 26)
                .padding(.bottom, 32)

                // 分季与选集网格
                if d.type == "Series" {
                    seasonsAndEpisodesSection(d, onScrollToEpisode: { epID in
                        if d.episodes.count > Self.episodeChunkSize,
                           let idx = d.episodes.firstIndex(where: { $0.id == epID }) {
                            let targetChunk = idx / Self.episodeChunkSize
                            if selectedEpisodeChunk != targetChunk {
                                selectedEpisodeChunk = targetChunk
                                DispatchQueue.main.async {
                                    withAnimation(.snappy(duration: 0.35)) {
                                        scrollProxy.scrollTo("ep-\(epID)", anchor: .center)
                                    }
                                }
                                return
                            }
                        }
                        withAnimation(.snappy(duration: 0.35)) {
                            scrollProxy.scrollTo("ep-\(epID)", anchor: .center)
                        }
                    })
                    .padding(.horizontal, CinemaTheme.gutter)
                    .padding(.top, 8)
                }

                Spacer(minLength: 64)
            }
            }
            .safeAreaInset(edge: .top, spacing: 0) {
                Color.clear.frame(height: 56)
            }
            .ignoresSafeArea(edges: .top)
            .onScrollGeometryChange(for: Bool.self) { geo in
                (geo.contentOffset.y + geo.contentInsets.top) > 190
            } action: { _, deepNow in
                if isScrolledDeep != deepNow {
                    isScrolledDeep = deepNow
                }
            }
            .overlay(alignment: .top) {
                LinearGradient(
                    stops: [
                        .init(color: CinemaTheme.canvas.opacity(isScrolledDeep ? 0.94 : 0.28), location: 0.0),
                        .init(color: CinemaTheme.canvas.opacity(isScrolledDeep ? 0.72 : 0.0), location: 0.58),
                        .init(color: CinemaTheme.canvas.opacity(0.0), location: 1.0),
                    ],
                    startPoint: .top,
                    endPoint: .bottom
                )
                .frame(height: 78)
                .ignoresSafeArea(edges: .top)
                .allowsHitTesting(false)
                .animation(.easeOut(duration: 0.22), value: isScrolledDeep)
            }
            .onAppear {
                syncEpisodeChunk(for: d)
            }
            .onChange(of: d.id) { _, _ in
                overviewExpanded = false
                showMatchCorrection = false
                isScrolledDeep = false
                syncEpisodeChunk(for: d)
            }
            .onChange(of: d.seasonId) { _, _ in
                syncEpisodeChunk(for: d)
            }
            .onChange(of: d.episodes.count) { _, _ in
                syncEpisodeChunk(for: d)
            }
        }
    }

    @ViewBuilder
    private func versionSelectorStrip(d: CinemaItemDetail, activeVersionID: String?, isCustomVersion: Bool) -> some View {
        CinemaFlowLayout(spacing: 6, lineSpacing: 6) {
            ForEach(d.versions) { v in
                let isSel = (activeVersionID == v.id)
                Button {
                    store.selectedVersionID = v.id
                } label: {
                    HStack(spacing: 5) {
                        Text(v.label)
                            .font(.system(size: 11.5, weight: isSel ? .semibold : .regular))
                        if let gb = v.sizeGb, gb > 0 {
                            Text(String(format: "%.1fG", gb))
                                .font(.system(size: 10.5, design: .monospaced))
                                .foregroundStyle(isSel ? CinemaTheme.amberGlow.opacity(0.84) : CinemaTheme.tertiary)
                        }
                    }
                    .foregroundStyle(isSel ? CinemaTheme.amberGlow : CinemaTheme.secondary)
                    .padding(.horizontal, 11)
                    .frame(height: 26)
                    .background(
                        isSel ? CinemaTheme.amber.opacity(0.18) : Color.white.opacity(0.08),
                        in: Capsule()
                    )
                    .overlay(Capsule().strokeBorder(isSel ? CinemaTheme.amberGlow.opacity(0.45) : .clear, lineWidth: 0.75))
                }
                .buttonStyle(.plain)
            }
            if isCustomVersion {
                Button("恢复默认") {
                    store.selectedVersionID = nil
                }
                .font(.system(size: 11.5, weight: .medium))
                .foregroundStyle(CinemaTheme.tertiary)
                .padding(.horizontal, 8)
                .frame(height: 26)
                .buttonStyle(.plain)
            }
        }
    }

    private func syncEpisodeChunk(for d: CinemaItemDetail) {
        guard d.episodes.count > Self.episodeChunkSize else {
            selectedEpisodeChunk = 0
            return
        }
        if let nextID = d.next?.id, let idx = d.episodes.firstIndex(where: { $0.id == nextID }) {
            selectedEpisodeChunk = idx / Self.episodeChunkSize
        } else {
            let maxChunk = max(0, (d.episodes.count - 1) / Self.episodeChunkSize)
            if selectedEpisodeChunk > maxChunk { selectedEpisodeChunk = 0 }
        }
    }

    private func computeFinishAt(for d: CinemaItemDetail) -> String? {
        let targetProgress = d.type == "Series" ? (d.next?.progress ?? d.episodes.first?.progress) : d.progress
        let targetRuntime = d.type == "Series" ? (d.next?.runtime ?? d.episodes.first?.runtime ?? d.runtime) : d.runtime
        let total: Double? = {
            if let dur = targetProgress?.duration, dur > 60 { return dur }
            if let rt = targetRuntime, rt > 60 { return Double(rt) }
            return nil
        }()
        guard let total else { return nil }
        let pos = (targetProgress?.played == true) ? 0 : (targetProgress?.position ?? 0)
        let remain = max(60, total - pos)
        return "预计 \(Self.finishFormatter.string(from: Date().addingTimeInterval(remain))) 看完"
    }

    private func metaText(_ text: String, mono: Bool = false) -> some View {
        Text(text)
            .font(mono ? .system(size: 13.5, weight: .medium, design: .monospaced) : .system(size: 13.5, weight: .medium))
            .foregroundStyle(CinemaTheme.secondary)
    }

    private func actionBar(_ d: CinemaItemDetail, activeVersion: CinemaVersionMeta?, isCustomVersion: Bool) -> some View {
        let playTargetID = d.type == "Series" ? (d.next?.id ?? d.episodes.first?.id ?? d.id) : d.id
        let sourceID = d.type == "Series" ? "" : (activeVersion?.id ?? "")
        let playLabel: String = {
            if d.type == "Series", let nxt = d.next {
                let code = nxt.episodeCode ?? "下一集"
                if nxt.progress.position > 10 && !nxt.progress.played {
                    return "继续 \(code) · \(cinemaFmtTime(nxt.progress.position))"
                }
                return "继续 \(code)"
            }
            if d.progress.position > 10 && !d.progress.played {
                if isCustomVersion, let vl = activeVersion?.label, !vl.isEmpty {
                    return "继续 · \(vl)"
                }
                return "继续 \(cinemaFmtTime(d.progress.position))"
            }
            if isCustomVersion, let vl = activeVersion?.label, !vl.isEmpty {
                return "播放 · \(vl)"
            }
            return "立即播放"
        }()
        let showFromStart: Bool = {
            if d.type == "Series" {
                return d.next != nil && (d.next?.id != d.episodes.first?.id || (d.next?.progress.position ?? 0) > 10)
            }
            return d.progress.position > 10
        }()

        let finishAt = computeFinishAt(for: d)
        return CinemaFlowLayout(spacing: 10, lineSpacing: 8) {
            // 主播放按钮（暖琥珀 + 精确断点；悬停浮现柔和预计看完时刻，零尺寸推挤）
            Button {
                Task { await store.playItem(id: playTargetID, sourceID: sourceID) }
            } label: {
                HStack(spacing: 7) {
                    Image(systemName: "play.fill")
                        .font(.system(size: 13))
                    Text(verbatim: (isPlayButtonHovered && finishAt != nil) ? (finishAt ?? playLabel) : playLabel)
                        .font(.system(size: 14, weight: .semibold))
                        .monospacedDigit()
                }
                .foregroundStyle(.white)
                .padding(.horizontal, 22)
                .frame(minWidth: 162, minHeight: 40, maxHeight: 40)
                .background(CinemaTheme.amber, in: Capsule())
                .contentShape(Capsule())
            }
            .buttonStyle(CinemaTactileButtonStyle())
            .onHover { isPlayButtonHovered = $0 }
            .help(finishAt ?? playLabel)

            // 从头看 / 从头放
            if showFromStart {
                Button {
                    let firstID = (d.type == "Series" ? d.episodes.first?.id : nil) ?? playTargetID
                    Task { await store.playItem(id: firstID, sourceID: sourceID, fromStart: true) }
                } label: {
                    HStack(spacing: 5) {
                        Image(systemName: "backward.end.fill").font(.system(size: 11.5))
                        Text(d.type == "Series" ? "从头看" : "从头放")
                    }
                    .font(.system(size: 13.5, weight: .medium))
                    .foregroundStyle(CinemaTheme.primary)
                    .padding(.horizontal, 16)
                    .frame(height: 40)
                    .cinemaNavGlassCapsule(interactive: true)
                }
                .buttonStyle(CinemaTactileButtonStyle())
            }

            Button {
                Task { await store.setPlayed(itemID: d.id, played: !d.progress.played) }
            } label: {
                HStack(spacing: 5) {
                    Image(systemName: d.progress.played ? "checkmark.circle.fill" : "checkmark.circle")
                    Text(d.progress.played ? "已看过" : "标为已看")
                }
                .font(.system(size: 13.5, weight: .medium))
                .foregroundStyle(CinemaTheme.primary)
                .padding(.horizontal, 16)
                .frame(height: 40)
                .cinemaNavGlassCapsule(interactive: true)
            }
            .buttonStyle(CinemaTactileButtonStyle())

            // 问虹夏与纠错收纳进低存在感 ⋯ 菜单，主动作栏仅保留纯影院控制
            CinemaPopupMenu {
                [
                    .item(title: "问虹夏聊聊这部") {
                        store.openAskNijika(
                            itemID: d.id,
                            title: d.name,
                            subtitle: [d.year.map(String.init), d.genres.prefix(2).joined(separator: "/")].compactMap { $0 }.joined(separator: " · "),
                            summary: d.overview,
                            prefill: "我在看《\(d.name)》，想和你聊聊："
                        )
                    },
                    .item(title: "匹配有误 · 核对刮削") {
                        showMatchCorrection.toggle()
                    },
                ]
            } label: {
                Image(systemName: "ellipsis")
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundStyle(CinemaTheme.secondary)
                    .frame(width: 40, height: 40)
                    .cinemaNavGlassCapsule(interactive: true)
            }

            if let finishAt {
                Text(verbatim: finishAt)
                    .font(.system(size: 12, weight: .medium, design: .monospaced))
                    .foregroundStyle(CinemaTheme.tertiary)
                    .frame(height: 40)
                    .padding(.leading, 4)
            }
        }
    }

    private func seasonsAndEpisodesSection(_ d: CinemaItemDetail, onScrollToEpisode: @escaping (String) -> Void) -> some View {
        let seasonBestScore: Double? = d.episodes.compactMap { $0.epRating?.score }.max()
        let hasImdbEpScores = d.episodes.contains { $0.epRating != nil }
        let hasBgmEpBuzz = !hasImdbEpScores && d.episodes.contains { $0.epBuzz?.hot == true }
        let scorePoints: [EpisodeScorePoint] = d.episodes.enumerated().map { idx, ep in
            EpisodeScorePoint(
                id: ep.id,
                episodeNumber: ep.episode ?? (idx + 1),
                title: ep.name,
                score: ep.epRating?.score,
                votes: ep.epRating?.votes,
                comments: ep.epBuzz?.comments,
                isHot: ep.epBuzz?.hot ?? false,
                isNextUp: d.next?.id == ep.id,
                isPlayed: ep.progress.played
            )
        }

        return VStack(alignment: .leading, spacing: 16) {
            if !d.seasons.isEmpty {
                HStack(spacing: 10) {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 6) {
                            ForEach(d.seasons) { season in
                                let selected = (store.selectedSeasonID ?? d.seasonId) == season.id
                                Button {
                                    store.selectSeason(seriesID: d.id, seasonID: season.id)
                                } label: {
                                    HStack(spacing: 5) {
                                        Text(season.name)
                                            .font(.system(size: 14.5, weight: selected ? .bold : .medium))
                                        if let unp = season.unplayed, unp > 0 {
                                            Text("\(unp)")
                                                .font(.system(size: 11.5, design: .monospaced))
                                                .foregroundStyle(selected ? CinemaTheme.amberGlow : CinemaTheme.tertiary)
                                        }
                                    }
                                    .foregroundStyle(selected ? CinemaTheme.primary : CinemaTheme.tertiary)
                                    .padding(.horizontal, 13)
                                    .frame(height: 30)
                                    .background(
                                        selected ? Color.white.opacity(0.12) : Color.clear,
                                        in: Capsule()
                                    )
                                    .overlay(
                                        Capsule().strokeBorder(selected ? Color.white.opacity(0.14) : Color.clear, lineWidth: 0.6)
                                    )
                                }
                                .buttonStyle(.plain)
                            }
                        }
                    }

                    if hasImdbEpScores {
                        Text("单集 · IMDb")
                            .font(.system(size: 11, weight: .medium))
                            .foregroundStyle(CinemaTheme.tertiary)
                    } else if hasBgmEpBuzz {
                        Text("热议 · Bangumi")
                            .font(.system(size: 11, weight: .medium))
                            .foregroundStyle(CinemaTheme.tertiary)
                    }

                    if let nextID = d.next?.id, d.episodes.contains(where: { $0.id == nextID }), d.episodes.count > 6 {
                        Button("定位下一集") {
                            onScrollToEpisode(nextID)
                        }
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(CinemaTheme.secondary)
                        .buttonStyle(.plain)
                    }

                    if let def = store.defaultSeasonID,
                       let cur = store.selectedSeasonID,
                       def != cur {
                        Button("回到默认季") {
                            store.selectSeason(seriesID: d.id, seasonID: def)
                        }
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(CinemaTheme.amberGlow)
                        .buttonStyle(.plain)
                    }

                    if let activeSeasonID = store.selectedSeasonID ?? d.seasonId, !activeSeasonID.isEmpty, !d.episodes.isEmpty {
                        let allPlayed = d.episodes.allSatisfy(\.progress.played)
                        Button(allPlayed ? "整季标未看" : "整季标已看") {
                            Task { await store.setPlayed(itemID: activeSeasonID, played: !allPlayed) }
                        }
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(CinemaTheme.tertiary)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 5)
                        .buttonStyle(CinemaTactileButtonStyle())
                    }

                    // 对照 Fladder：未看集防剧透轻开关（只对 nextUp 之后的未来未看集柔焦剧照与简介，已看与下一集不遮）
                    Button {
                        withAnimation(.easeOut(duration: 0.18)) {
                            store.toggleHideUnwatchedSpoilers()
                        }
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: store.hideUnwatchedSpoilers ? "eye.slash.fill" : "eye")
                                .font(.system(size: 11.5))
                            Text(store.hideUnwatchedSpoilers ? "防剧透开" : "防剧透")
                                .font(.system(size: 11.5, weight: .medium))
                        }
                        .foregroundStyle(store.hideUnwatchedSpoilers ? CinemaTheme.primary : CinemaTheme.tertiary)
                        .padding(.horizontal, 9)
                        .padding(.vertical, 5)
                        .background(
                            store.hideUnwatchedSpoilers ? Color.white.opacity(0.11) : Color.clear,
                            in: Capsule()
                        )
                    }
                    .buttonStyle(.plain)
                    .help("开启后自动模糊未看后续分集的剧照与简介（悬停可临时查看）")
                }
            }

            // 整季单集口碑 / Bangumi 讨论迷你走势条（点击任意一集平滑定位）
            if !store.isLoadingEpisodes {
                EpisodeScoreStripView(points: scorePoints) { pt in
                    onScrollToEpisode(pt.id)
                }
            }

            // 长篇番剧/剧集 50 集区间切分器（对照 tsukimi：柯南/海贼/死神等百集长番瞬切不卡顿）
            if !store.isLoadingEpisodes && d.episodes.count > Self.episodeChunkSize {
                let totalChunks = (d.episodes.count + Self.episodeChunkSize - 1) / Self.episodeChunkSize
                let nextChunk: Int? = d.next.flatMap { nxt in
                    d.episodes.firstIndex(where: { $0.id == nxt.id }).map { $0 / Self.episodeChunkSize }
                }
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(0..<totalChunks, id: \.self) { chunk in
                            let start = chunk * Self.episodeChunkSize + 1
                            let end = min(d.episodes.count, (chunk + 1) * Self.episodeChunkSize)
                            let active = (chunk == selectedEpisodeChunk)
                            Button {
                                selectedEpisodeChunk = chunk
                            } label: {
                                HStack(spacing: 5) {
                                    Text("\(start)–\(end)")
                                        .font(.system(size: 12.5, weight: active ? .semibold : .regular, design: .monospaced))
                                    if nextChunk == chunk {
                                        Circle()
                                            .fill(CinemaTheme.amberGlow)
                                            .frame(width: 5, height: 5)
                                    }
                                }
                                .foregroundStyle(active ? CinemaTheme.primary : CinemaTheme.tertiary)
                                .padding(.horizontal, 10)
                                .padding(.vertical, 5)
                                .background(
                                    active ? Color.white.opacity(0.09) : Color.clear,
                                    in: RoundedRectangle(cornerRadius: 8, style: .continuous)
                                )
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
            }

            if store.isLoadingEpisodes {
                CinemaSkeletonGrid(wide: true)
                    .padding(.vertical, 12)
            } else {
                let displayedEpisodes: [CinemaCard] = {
                    guard d.episodes.count > Self.episodeChunkSize else { return d.episodes }
                    let start = min(d.episodes.count, selectedEpisodeChunk * Self.episodeChunkSize)
                    let end = min(d.episodes.count, start + Self.episodeChunkSize)
                    return Array(d.episodes[start..<end])
                }()
                let nextIndexInAll = d.next.flatMap { nxt in d.episodes.firstIndex(where: { $0.id == nxt.id }) }
                let chunkOffset = d.episodes.count > Self.episodeChunkSize ? selectedEpisodeChunk * Self.episodeChunkSize : 0
                let cols = [GridItem(.adaptive(minimum: 244, maximum: 320), spacing: 16)]
                LazyVGrid(columns: cols, alignment: .leading, spacing: 26) {
                    ForEach(Array(displayedEpisodes.enumerated()), id: \.element.id) { localIdx, ep in
                        let absIdx = chunkOffset + localIdx
                        let isNext = (d.next?.id == ep.id)
                        let isFutureUnwatched = !ep.progress.played
                            && !isNext
                            && ep.progress.percent < 1
                            && (nextIndexInAll == nil || absIdx > nextIndexInAll!)
                        EpisodeGridTile(
                            ep: ep,
                            isNextUp: isNext,
                            isSeasonBest: seasonBestScore != nil && ep.epRating?.score == seasonBestScore && (seasonBestScore ?? 0) >= 8.5,
                            maskSpoiler: store.hideUnwatchedSpoilers && isFutureUnwatched
                        )
                        .id("ep-\(ep.id)")
                    }
                }
            }
        }
    }
}

private struct ClickableGenreLink: View {
    let genre: String
    let action: () -> Void
    @State private var hovered = false

    var body: some View {
        Button(action: action) {
            Text(genre)
                .font(.system(size: 13.5, weight: .medium))
                .foregroundStyle(hovered ? CinemaTheme.primary : CinemaTheme.secondary)
                .underline(hovered, color: CinemaTheme.primary.opacity(0.45))
        }
        .buttonStyle(.plain)
        .onHover { hovered = $0 }
        .help("搜索「\(genre)」相关影片")
    }
}

private struct EpisodeGridTile: View {
    @Environment(CinemaStore.self) private var store
    let ep: CinemaCard
    let isNextUp: Bool
    var isSeasonBest: Bool = false
    var maskSpoiler: Bool = false
    @State private var hovered = false

    private var spoilerActive: Bool { maskSpoiler && !hovered }

    var body: some View {
        Button {
            Task { await store.playItem(id: ep.id) }
        } label: {
            VStack(alignment: .leading, spacing: 8) {
                ZStack {
                    RemoteImage(
                        candidates: [ep.still, ep.backdrop, ep.poster],
                        contentMode: .fill,
                        cornerRadius: 11,
                        targetPixelSize: CGSize(width: 480, height: 270),
                        fallbackSymbol: "play.rectangle",
                        loadDelayMs: 40
                    )
                    .equatable()
                    .aspectRatio(16.0 / 9.0, contentMode: .fit)
                    .clipShape(RoundedRectangle(cornerRadius: 11, style: .continuous))
                    .overlay {
                        if spoilerActive {
                            // 零实时高斯模糊掉帧的防剧透暗幕，悬停立刻透视剧照
                            ZStack {
                                CinemaTheme.surface.opacity(0.92)
                                VStack(spacing: 4) {
                                    Image(systemName: "eye.slash")
                                        .font(.system(size: 15, weight: .light))
                                        .foregroundStyle(CinemaTheme.tertiary)
                                    Text("防剧透 · 悬停预览")
                                        .font(.system(size: 10.5, weight: .medium))
                                        .foregroundStyle(CinemaTheme.tertiary)
                                }
                            }
                            .clipShape(RoundedRectangle(cornerRadius: 11, style: .continuous))
                        }
                    }
                    .overlay(alignment: .bottom) {
                        if ep.progress.percent > 0 && !ep.progress.played {
                            CinemaProgressBar(percent: ep.progress.percent, height: 3.5)
                                .padding(.horizontal, 9)
                                .padding(.bottom, 9)
                        }
                    }
                    .overlay(alignment: .topLeading) {
                        if isNextUp {
                            Text("下一集")
                                .font(.system(size: 10.5, weight: .bold))
                                .foregroundStyle(.white)
                                .padding(.horizontal, 8)
                                .padding(.vertical, 3)
                                .background(CinemaTheme.amber, in: Capsule())
                                .padding(8)
                        }
                    }
                    .overlay(alignment: .topTrailing) {
                        if ep.progress.played {
                            Image(systemName: "checkmark")
                                .font(.system(size: 10.5, weight: .bold))
                                .foregroundStyle(.white)
                                .frame(width: 22, height: 22)
                                .background(Color.black.opacity(0.65), in: RoundedRectangle(cornerRadius: 7, style: .continuous))
                                .padding(8)
                        }
                    }
                    .overlay {
                        RoundedRectangle(cornerRadius: 11, style: .continuous)
                            .strokeBorder(
                                isNextUp ? CinemaTheme.amberGlow.opacity(hovered ? 0.85 : 0.55) : (hovered ? Color.white.opacity(0.36) : Color.white.opacity(0.08)),
                                lineWidth: isNextUp ? 1.4 : (hovered ? 1.0 : 0.5)
                            )
                    }
                    .overlay(alignment: .bottomTrailing) {
                        if hovered {
                            Image(systemName: "play.fill")
                                .font(.system(size: 12.5))
                                .foregroundStyle(.white)
                                .frame(width: 32, height: 32)
                                .background(CinemaTheme.amber.opacity(0.94), in: Circle())
                                .shadow(color: .black.opacity(0.38), radius: 6, y: 2)
                                .padding(ep.progress.percent > 0 && !ep.progress.played ? 16 : 9)
                                .allowsHitTesting(false)
                        }
                    }
                    .scaleEffect(hovered ? 1.022 : 1.0)
                    .animation(.easeOut(duration: 0.16), value: hovered)
                }

                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    if let num = ep.episode {
                        Text(verbatim: "E\(String(format: "%02d", num))")
                            .font(.system(size: 11.5, weight: .semibold, design: .monospaced))
                            .foregroundStyle(isNextUp ? CinemaTheme.amberGlow : CinemaTheme.amber)
                    }
                    Text(verbatim: ep.name)
                        .font(.system(size: 13.5, weight: .semibold))
                        .foregroundStyle(ep.progress.played ? CinemaTheme.secondary : CinemaTheme.primary)
                        .lineLimit(2)
                    Spacer(minLength: 4)
                    if let epR = ep.epRating, epR.score > 0 {
                        let highlight = epR.score >= 9.0 || isSeasonBest
                        Text(verbatim: "★ \(String(format: "%.1f", epR.score))")
                            .font(.system(size: 11.5, weight: highlight ? .bold : .semibold, design: .monospaced))
                            .foregroundStyle(highlight ? CinemaTheme.amberGlow : CinemaTheme.primary.opacity(0.84))
                            .help("IMDb \(String(format: "%.1f", epR.score)) · \(epR.votes.formatted()) 人评")
                    } else if let buzz = ep.epBuzz, buzz.hot {
                        HStack(spacing: 2) {
                            Image(systemName: "flame.fill")
                                .font(.system(size: 9))
                            Text("热议")
                                .font(.system(size: 10.5, weight: .semibold))
                        }
                        .foregroundStyle(CinemaTheme.amberGlow)
                        .help("Bangumi 热议集 · \(buzz.comments) 条讨论")
                    }
                    if let rt = ep.runtime, rt > 0 {
                        Text(verbatim: "\(rt / 60)m")
                            .font(.system(size: 11.5, design: .monospaced))
                            .foregroundStyle(CinemaTheme.tertiary)
                    }
                }

                if !ep.overview.isEmpty {
                    Text(verbatim: spoilerActive ? "未看分集 · 悬停可预览剧照与简介" : ep.overview)
                        .font(.system(size: 12))
                        .foregroundStyle(CinemaTheme.tertiary)
                        .lineLimit(2)
                }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(CinemaTactileButtonStyle())
        .onHover { hovered = $0 }
        .contextMenu {
            Button("播放这一集") { Task { await store.playItem(id: ep.id) } }
            Button("从头播放") { Task { await store.playItem(id: ep.id, fromStart: true) } }
            if let imdb = ep.epRating?.imdbId, imdb.hasPrefix("tt"),
               let url = URL(string: "https://www.imdb.com/title/\(imdb)/") {
                Button("在 IMDb 查看本集 ↗") { NSWorkspace.shared.open(url) }
            }
            Divider()
            Button(ep.progress.played ? "标为未看" : "标为已看") {
                Task { await store.setPlayed(itemID: ep.id, played: !ep.progress.played) }
            }
        }
    }
}

// MARK: - 整季口碑 / 讨论热度迷你走势条（片库详情与未入库发现页共用）

struct EpisodeScorePoint: Identifiable, Equatable {
    let id: String
    let episodeNumber: Int
    let title: String
    let score: Double?
    let votes: Int?
    let comments: Int?
    let isHot: Bool
    let isNextUp: Bool
    let isPlayed: Bool
}

struct EpisodeScoreStripView: View {
    let points: [EpisodeScorePoint]
    var subtitle: String? = nil
    var onSelect: ((EpisodeScorePoint) -> Void)? = nil
    @State private var hoveredID: String?

    private var ratedPoints: [EpisodeScorePoint] {
        points.filter { ($0.score ?? 0) > 0 }
    }

    private var buzzPoints: [EpisodeScorePoint] {
        points.filter { ($0.comments ?? 0) > 0 }
    }

    private var useRatings: Bool { ratedPoints.count >= 2 }
    private var useBuzz: Bool { !useRatings && buzzPoints.count >= 4 }

    var body: some View {
        if useRatings || useBuzz {
            VStack(alignment: .leading, spacing: 8) {
                headerRow
                barsStrip
            }
            .padding(.vertical, 4)
        }
    }

    private var hoveredPoint: EpisodeScorePoint? {
        guard let hoveredID else { return nil }
        return points.first(where: { $0.id == hoveredID })
    }

    private var headerRow: some View {
        HStack(spacing: 10) {
            if useRatings {
                let avg = ratedPoints.compactMap(\.score).reduce(0, +) / Double(ratedPoints.count)
                let peak = ratedPoints.max(by: { ($0.score ?? 0) < ($1.score ?? 0) })
                Text(subtitle ?? "本季口碑")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(CinemaTheme.secondary)
                Text(String(format: "均分 %.1f", avg))
                    .font(.system(size: 12, weight: .semibold, design: .monospaced))
                    .foregroundStyle(CinemaTheme.primary.opacity(0.9))
                if let peak, let sc = peak.score {
                    Text(String(format: "最高 E%02d %.1f", peak.episodeNumber, sc))
                        .font(.system(size: 11.5, weight: .medium, design: .monospaced))
                        .foregroundStyle(sc >= 9.0 ? CinemaTheme.amberGlow : CinemaTheme.secondary)
                }
            } else {
                let hotCount = buzzPoints.filter(\.isHot).count
                Text(subtitle ?? "本季讨论走势 · Bangumi")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(CinemaTheme.secondary)
                if hotCount > 0 {
                    Text("\(hotCount) 集热议")
                        .font(.system(size: 11.5, weight: .semibold, design: .monospaced))
                        .foregroundStyle(CinemaTheme.amberGlow)
                }
            }

            Spacer(minLength: 8)

            if let pt = hoveredPoint {
                hoverSummary(pt)
            } else if useRatings {
                Text("IMDb · \(ratedPoints.count) 集有分")
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(CinemaTheme.tertiary)
            }
        }
    }

    @ViewBuilder
    private func hoverSummary(_ pt: EpisodeScorePoint) -> some View {
        let epCode = String(format: "E%02d", pt.episodeNumber)
        let titlePart = pt.title.isEmpty ? "" : " \(pt.title)"
        if let sc = pt.score, sc > 0 {
            let votesPart = (pt.votes ?? 0) > 0 ? " · \((pt.votes ?? 0).formatted()) 人评" : ""
            Text("\(epCode)\(titlePart) · IMDb \(String(format: "%.1f", sc))\(votesPart)")
                .font(.system(size: 11.5, weight: .medium, design: .monospaced))
                .foregroundStyle(sc >= 9.0 ? CinemaTheme.amberGlow : CinemaTheme.primary)
                .lineLimit(1)
        } else if let c = pt.comments, c > 0 {
            let hotTag = pt.isHot ? " · 热议集" : ""
            Text("\(epCode)\(titlePart) · \(c) 条讨论\(hotTag)")
                .font(.system(size: 11.5, weight: .medium, design: .monospaced))
                .foregroundStyle(pt.isHot ? CinemaTheme.amberGlow : CinemaTheme.primary)
                .lineLimit(1)
        } else {
            Text("\(epCode)\(titlePart) · 暂无评分")
                .font(.system(size: 11.5, design: .monospaced))
                .foregroundStyle(CinemaTheme.tertiary)
                .lineLimit(1)
        }
    }

    private var barsStrip: some View {
        let maxComments = Double(buzzPoints.compactMap(\.comments).max() ?? 1)
        let barW: CGFloat = points.count <= 16 ? 18 : (points.count <= 30 ? 12 : 8)
        let barSpacing: CGFloat = points.count <= 24 ? 5 : 3

        return ScrollView(.horizontal, showsIndicators: false) {
            HStack(alignment: .bottom, spacing: barSpacing) {
                ForEach(points) { pt in
                    let isHov = hoveredID == pt.id
                    let ratio = barRatio(for: pt, maxComments: maxComments)
                    let fill = barColor(for: pt, hovered: isHov)
                    VStack(spacing: 3) {
                        RoundedRectangle(cornerRadius: 3, style: .continuous)
                            .fill(fill)
                            .frame(width: barW, height: max(4, 28 * ratio))
                            .overlay {
                                if pt.isNextUp {
                                    RoundedRectangle(cornerRadius: 3, style: .continuous)
                                        .strokeBorder(Color.white.opacity(0.85), lineWidth: 1)
                                }
                            }
                        if points.count <= 26 || pt.episodeNumber == 1 || pt.episodeNumber % 5 == 0 || isHov {
                            Text(verbatim: "\(pt.episodeNumber)")
                                .font(.system(size: 9, weight: isHov ? .bold : .regular, design: .monospaced))
                                .foregroundStyle(isHov ? CinemaTheme.primary : CinemaTheme.tertiary.opacity(0.75))
                                .frame(width: max(barW, 14))
                                .lineLimit(1)
                        } else {
                            Color.clear.frame(width: barW, height: 11)
                        }
                    }
                    .frame(height: 44, alignment: .bottom)
                    .contentShape(Rectangle())
                    .onHover { over in
                        hoveredID = over ? pt.id : (hoveredID == pt.id ? nil : hoveredID)
                    }
                    .onTapGesture {
                        onSelect?(pt)
                    }
                }
            }
            .padding(.horizontal, 1)
        }
    }

    private func barRatio(for pt: EpisodeScorePoint, maxComments: Double) -> CGFloat {
        if useRatings {
            guard let sc = pt.score, sc > 0 else { return 0.14 }
            let clamped = min(10.0, max(5.5, sc))
            return CGFloat(0.18 + ((clamped - 5.5) / 4.5) * 0.82)
        }
        guard let c = pt.comments, c > 0, maxComments > 0 else { return 0.14 }
        return CGFloat(0.18 + (Double(c) / maxComments) * 0.82)
    }

    private func barColor(for pt: EpisodeScorePoint, hovered: Bool) -> Color {
        if useRatings {
            guard let sc = pt.score, sc > 0 else { return Color.white.opacity(hovered ? 0.30 : 0.12) }
            if sc >= 9.0 { return CinemaTheme.amberGlow.opacity(hovered ? 1.0 : 0.92) }
            if sc >= 8.5 { return CinemaTheme.amberGlow.opacity(hovered ? 0.85 : 0.62) }
            if sc >= 7.5 { return Color.white.opacity(hovered ? 0.72 : 0.44) }
            return Color.white.opacity(hovered ? 0.48 : 0.24)
        }
        if pt.isHot { return CinemaTheme.amberGlow.opacity(hovered ? 1.0 : 0.90) }
        return Color.white.opacity(hovered ? 0.62 : 0.30)
    }
}
