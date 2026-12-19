import SwiftUI

func cinemaIOSRatingPillText(primary: String?, douban: String?) -> Text {
    switch (primary, douban) {
    case let (p?, d?):
        let head = Text(p).foregroundStyle(p.hasPrefix("★") ? CinemaIOSTheme.amberGlow : Color.white)
        let tail = Text(d).foregroundStyle(CinemaIOSTheme.doubanGreen)
        return Text("\(head)  \(tail)")
    case let (p?, nil):
        return Text(p).foregroundStyle(p.hasPrefix("★") ? CinemaIOSTheme.amberGlow : Color.white)
    case let (nil, d?):
        return Text(d).foregroundStyle(CinemaIOSTheme.doubanGreen)
    case (nil, nil):
        return Text("")
    }
}

struct CinemaIOSPersonTarget: Identifiable, Hashable {
    let person: ExplorePerson
    let path: String
    var id: String { path }

    static func == (lhs: Self, rhs: Self) -> Bool { lhs.path == rhs.path }
    func hash(into hasher: inout Hasher) { hasher.combine(path) }
}

struct CinemaIOSExploreTarget: Identifiable, Hashable {
    let work: ExploreTitle
    var id: String { work.path }

    static func == (lhs: Self, rhs: Self) -> Bool { lhs.work.path == rhs.work.path }
    func hash(into hasher: inout Hasher) { hasher.combine(work.path) }
}

struct CinemaIOSDiscoveryTabView: View {
    @Environment(CinemaStore.self) private var store
    let onOpenIngest: () -> Void

    var body: some View {
        NavigationStack {
            CinemaIOSDiscoveryShelfView(shelf: store.discovery.explore, archive: false, onOpenIngest: onOpenIngest)
                .navigationTitle("探索")
                .navigationBarTitleDisplayMode(.inline)
        }
    }
}

struct CinemaIOSDiscoveryShelfView: View {
    @Environment(CinemaStore.self) private var store
    @Bindable var shelf: ExploreShelf
    var archive: Bool
    let onOpenIngest: () -> Void
    @State private var openLibraryID: String?

    private var currentYear: Int { Calendar.current.component(.year, from: Date()) }

    var body: some View {
        ScrollViewReader { scrollProxy in
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    Color.clear.frame(height: 0).id("ios-discover-top")

                    controls
                    if shelf.filter.query.isEmpty { facets }

                    if let err = shelf.error, shelf.items.isEmpty {
                        HStack {
                            Text(err).font(.system(size: 13)).foregroundStyle(CinemaIOSTheme.secondary)
                            Spacer()
                            Button("重试") { Task { await shelf.retry(store.client) } }
                                .foregroundStyle(CinemaIOSTheme.primary)
                        }
                        .padding(.horizontal, CinemaIOSTheme.gutter)
                    }

                    let visibleItems = shelf.filter.source == .anime ? shelf.displayedItems(using: store.discovery) : shelf.items
                    if visibleItems.isEmpty {
                        if shelf.loading {
                            CinemaIOSSkeletonGrid()
                                .padding(.horizontal, CinemaIOSTheme.gutter)
                        } else if shelf.error == nil {
                            ContentUnavailableView("没有匹配的作品", systemImage: "film.stack",
                                                   description: Text("换个片名或筛选条件试试。"))
                                .padding(.top, 40)
                        }
                    } else {
                        let cols = [GridItem(.adaptive(minimum: 108, maximum: 168), spacing: 11)]
                        LazyVGrid(columns: cols, spacing: 18) {
                            ForEach(visibleItems) { item in
                                Button {
                                    store.discovery.open(item, client: store.client)
                                } label: {
                                    explorePoster(item)
                                }
                                .buttonStyle(.plain)
                                .onAppear {
                                    Task { await shelf.nearEnd(item.id, client: store.client) }
                                }
                            }
                        }
                        .padding(.horizontal, CinemaIOSTheme.gutter)
                    }
                }
                .padding(.top, 8)
                .padding(.bottom, 36)
            }
            .background(CinemaIOSTheme.canvas)
            .refreshable {
                await shelf.start(store.client, fresh: true)
            }
            .onChange(of: shelf.filter, initial: true) { oldVal, newVal in
                if oldVal != newVal {
                    scrollProxy.scrollTo("ios-discover-top", anchor: .top)
                }
                Task { await shelf.start(store.client) }
            }
            .navigationDestination(
                isPresented: Binding(
                    get: { store.discovery.selected != nil },
                    set: { if !$0 { store.discovery.close() } }
                )
            ) {
                if let selected = store.discovery.selected {
                    CinemaIOSExploreDetailView(
                        preview: selected,
                        onOpenLibrary: { id in openLibraryID = id },
                        onOpenIngest: onOpenIngest
                    )
                    .id(selected.path)
                }
            }
            .navigationDestination(item: $openLibraryID) { id in
                CinemaIOSDetailView(itemID: id)
            }
            .onChange(of: openLibraryID) { oldVal, newVal in
                if newVal == nil, let oldVal, store.detailStack.last == oldVal {
                    store.popDetail()
                }
            }
        }
    }

    private var controls: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 10) {
                if archive {
                    Menu {
                        ForEach(stride(from: currentYear / 10 * 10, through: 1900, by: -10).map { $0 }, id: \.self) { decade in
                            Menu("\(String(decade)) 年代") {
                                ForEach((decade...min(decade + 9, currentYear)).reversed(), id: \.self) { y in
                                    Button(String(y)) { shelf.filter.year = y }
                                }
                            }
                        }
                    } label: {
                        chipLabel("\(shelf.filter.year) 年", active: true)
                    }

                    Menu {
                        Button("全年") { shelf.filter.quarter = 0 }
                        ForEach(1...4, id: \.self) { q in
                            Button(["冬 · 1 月", "春 · 4 月", "夏 · 7 月", "秋 · 10 月"][q - 1]) {
                                shelf.filter.quarter = q
                            }
                        }
                    } label: {
                        let qTitle = shelf.filter.quarter == 0 ? "全年" : ["冬·1月", "春·4月", "夏·7月", "秋·10月"][shelf.filter.quarter - 1]
                        chipLabel(qTitle, active: shelf.filter.quarter > 0)
                    }
                } else {
                    ForEach(ExploreKind.allCases, id: \.self) { kind in
                        let active = kind == shelf.filter.kind
                        Button(kind.label) {
                            if !active {
                                shelf.filter.resetFacets()
                                shelf.filter.kind = kind
                            }
                        }
                        .font(.system(size: 16, weight: active ? .bold : .medium))
                        .foregroundStyle(active ? CinemaIOSTheme.primary : CinemaIOSTheme.tertiary)
                    }
                }
                Spacer()
                if shelf.filter.query.isEmpty {
                    let availableSorts = ExploreSortOrder.available(for: shelf.filter.source, archive: archive)
                    let currentSort = availableSorts.contains(shelf.filter.effectiveSort) ? shelf.filter.effectiveSort : .hot
                    let sortActive = currentSort != .hot
                    Menu {
                        ForEach(availableSorts) { opt in
                            Button {
                                shelf.sortOrder = opt
                                shelf.filter.sort = opt
                                shelf.filter.rated = (opt == .ratingDesc)
                            } label: {
                                HStack {
                                    Text(opt.label)
                                    if currentSort == opt { Image(systemName: "checkmark") }
                                }
                            }
                        }
                    } label: {
                        HStack(spacing: 4) {
                            Text(currentSort.label)
                            Image(systemName: "chevron.down")
                                .font(.system(size: 10, weight: .semibold))
                        }
                        .font(.system(size: 12.5, weight: sortActive ? .semibold : .medium))
                        .foregroundStyle(sortActive ? CinemaIOSTheme.amberGlow : CinemaIOSTheme.secondary)
                        .padding(.horizontal, 11)
                        .frame(height: 30)
                        .background(sortActive ? CinemaIOSTheme.amber.opacity(0.18) : Color.white.opacity(0.07), in: Capsule())
                        .overlay(Capsule().strokeBorder(sortActive ? CinemaIOSTheme.amberGlow.opacity(0.45) : .clear, lineWidth: 0.75))
                    }
                }
            }

            HStack(spacing: 8) {
                Image(systemName: "magnifyingglass").foregroundStyle(CinemaIOSTheme.secondary)
                TextField(archive ? "搜这一季" : "搜\(shelf.filter.kind.label)作品", text: $shelf.draft)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .submitLabel(.search)
                    .onSubmit {
                        shelf.filter.query = shelf.draft.trimmingCharacters(in: .whitespacesAndNewlines)
                    }
                    .onChange(of: shelf.draft) { _, val in
                        if val.isEmpty { shelf.filter.query = "" }
                    }
                if !shelf.draft.isEmpty {
                    Button {
                        shelf.draft = ""
                        shelf.filter.query = ""
                    } label: {
                        Image(systemName: "xmark.circle.fill").foregroundStyle(CinemaIOSTheme.tertiary)
                    }
                }
            }
            .padding(.horizontal, 12)
            .frame(height: 38)
            .cinemaGlassCapsule()
        }
        .padding(.horizontal, CinemaIOSTheme.gutter)
    }

    private var genres: [(String, String)] {
        switch shelf.filter.source {
        case .anime:
            return "恋爱 喜剧 搞笑 日常 治愈 校园 青春 科幻 奇幻 冒险 悬疑 推理 战斗 运动 音乐 机战 历史 百合 异世界"
                .split(separator: " ").map { (String($0), String($0)) }
        case .movie:
            return [("18", "剧情"), ("35", "喜剧"), ("28", "动作"), ("10749", "爱情"), ("878", "科幻"), ("9648", "悬疑"),
                    ("80", "犯罪"), ("53", "惊悚"), ("27", "恐怖"), ("12", "冒险"), ("14", "奇幻"), ("10751", "家庭"),
                    ("99", "纪录片"), ("36", "历史"), ("10752", "战争")]
        case .tv:
            return [("18", "剧情"), ("35", "喜剧"), ("10759", "动作冒险"), ("10765", "科幻奇幻"), ("9648", "悬疑"),
                    ("80", "犯罪"), ("99", "纪录片"), ("10751", "家庭")]
        }
    }

    private var countries: [(String, String)] {
        [("CN", "中国大陆"), ("HK", "中国香港"), ("TW", "中国台湾"), ("JP", "日本"), ("KR", "韩国"),
         ("US", "美国"), ("GB", "英国"), ("FR", "法国"), ("DE", "德国")]
    }

    private var facets: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                Menu {
                    Button("全部类型") { shelf.filter.genre = "" }
                    ForEach(genres, id: \.0) { code, label in
                        Button(label) { shelf.filter.genre = code }
                    }
                } label: {
                    let text = genres.first(where: { $0.0 == shelf.filter.genre })?.1 ?? "类型"
                    chipLabel(text, active: !shelf.filter.genre.isEmpty)
                }

                Menu {
                    Button("全部地区") { shelf.filter.country = "" }
                    ForEach(countries, id: \.0) { code, label in
                        Button(label) { shelf.filter.country = code }
                    }
                } label: {
                    let text = countries.first(where: { $0.0 == shelf.filter.country })?.1 ?? "地区"
                    chipLabel(text, active: !shelf.filter.country.isEmpty)
                }

                if !archive {
                    Menu {
                        Button("全部年代") { shelf.filter.decade = 0 }
                        ForEach(stride(from: currentYear / 10 * 10, through: 1950, by: -10).map { $0 }, id: \.self) { d in
                            Button("\(d) 年代") { shelf.filter.decade = d }
                        }
                    } label: {
                        chipLabel(shelf.filter.decade == 0 ? "年代" : "\(shelf.filter.decade)s", active: shelf.filter.decade > 0)
                    }
                }

                if shelf.filter.filtered {
                    Button("重置") {
                        if archive { shelf.filter.genre = ""; shelf.filter.country = "" }
                        else { shelf.filter.resetFacets() }
                    }
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundStyle(CinemaIOSTheme.secondary)
                }
            }
            .padding(.horizontal, CinemaIOSTheme.gutter)
        }
    }

    private func chipLabel(_ title: String, active: Bool) -> some View {
        Text(title)
            .font(.system(size: 12.5, weight: active ? .semibold : .medium))
            .foregroundStyle(active ? Color.black.opacity(0.92) : CinemaIOSTheme.secondary)
            .padding(.horizontal, 11)
            .frame(height: 30)
            .background(active ? CinemaIOSTheme.primary : Color.white.opacity(0.07), in: Capsule())
    }

    private func explorePoster(_ item: ExploreTitle) -> some View {
        let rated = store.discovery.rated(item)
        let db = rated.douban ?? rated.imdbId.flatMap { store.discovery.douban[$0] }
        let primaryScore = rated.scoreLabel
        let doubanText = (primaryScore?.contains("豆瓣") != true) ? db?.label : nil
        let metaLine: String = {
            var parts: [String] = []
            if !item.year.isEmpty { parts.append(item.year) }
            if let plat = item.platform, !plat.isEmpty { parts.append(plat) }
            return parts.joined(separator: " · ")
        }()

        return VStack(alignment: .leading, spacing: 6) {
            Color.clear
                .aspectRatio(2.0 / 3.0, contentMode: .fit)
                .overlay {
                    CinemaIOSRemoteImage(urlString: item.poster, targetPixelSize: CGSize(width: 360, height: 540))
                }
                .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .strokeBorder(Color.white.opacity(0.08), lineWidth: 0.5)
                )
                .overlay(alignment: .topTrailing) {
                    if item.embyId != nil {
                        Text("在库")
                            .font(.system(size: 9.5, weight: .semibold))
                            .foregroundStyle(CinemaIOSTheme.primary.opacity(0.94))
                            .padding(.horizontal, 6.5)
                            .padding(.vertical, 2)
                            .background(CinemaIOSTheme.canvas.opacity(0.68), in: Capsule())
                            .overlay(Capsule().strokeBorder(Color.white.opacity(0.16), lineWidth: 0.5))
                            .padding(6)
                    }
                }
                .overlay(alignment: .bottomLeading) {
                    if primaryScore != nil || doubanText != nil {
                        cinemaIOSRatingPillText(primary: primaryScore, douban: doubanText)
                            .font(.system(size: 10, weight: .semibold))
                            .monospacedDigit()
                            .lineLimit(1)
                            .padding(.horizontal, 6.5)
                            .padding(.vertical, 3)
                            .background(Color.black.opacity(0.76), in: Capsule())
                            .padding(6)
                    }
                }
            Text(item.title)
                .font(.system(size: 12.5, weight: .semibold))
                .foregroundStyle(CinemaIOSTheme.primary)
                .lineLimit(1)
            if !metaLine.isEmpty {
                Text(metaLine)
                    .font(.system(size: 11))
                    .foregroundStyle(CinemaIOSTheme.secondary)
                    .lineLimit(1)
            }
        }
    }
}

struct CinemaIOSExploreDetailView: View {
    @Environment(CinemaStore.self) private var store
    let preview: ExploreTitle
    let onOpenLibrary: (String) -> Void
    let onOpenIngest: () -> Void
    @State private var extra: MovieSupplement?
    @State private var selectedPerson: CinemaIOSPersonTarget?
    @State private var nestedWork: CinemaIOSExploreTarget?

    private var model: CinemaDiscovery { store.discovery }
    private var item: ExploreTitle {
        var result = model.rated(model.details ?? preview)
        if result.imdbId == preview.imdbId { result.douban = result.douban ?? preview.douban }
        return result
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                // 全幅顶出血大剧照舞台（与影库详情页统一，告别纯黑底贴小海报）
                ZStack(alignment: .bottomLeading) {
                    Color.clear
                        .frame(height: 340)
                        .overlay {
                            CinemaIOSRemoteImage(
                                urlString: (item.backdrop?.isEmpty == false ? item.backdrop : item.poster),
                                targetPixelSize: CGSize(width: 1200, height: 675)
                            )
                        }
                        .clipped()
                        .overlay(
                            LinearGradient(
                                stops: [
                                    .init(color: CinemaIOSTheme.canvas.opacity(0.45), location: 0.0),
                                    .init(color: .clear, location: 0.24),
                                    .init(color: CinemaIOSTheme.canvas.opacity(0.70), location: 0.72),
                                    .init(color: CinemaIOSTheme.canvas, location: 1.0),
                                ],
                                startPoint: .top,
                                endPoint: .bottom
                            )
                        )

                    VStack(alignment: .leading, spacing: 6) {
                        Text(item.title)
                            .font(.system(size: 28, weight: .bold))
                            .tracking(-0.5)
                            .foregroundStyle(CinemaIOSTheme.primary)
                            .lineLimit(2)
                            .shadow(color: .black.opacity(0.5), radius: 10, y: 2)
                        if let orig = item.original, !orig.isEmpty, orig != item.title {
                            Text(orig)
                                .font(.system(size: 13))
                                .foregroundStyle(CinemaIOSTheme.tertiary)
                                .lineLimit(1)
                        }
                    }
                    .padding(.horizontal, CinemaIOSTheme.gutter)
                    .padding(.bottom, 10)
                }

                VStack(alignment: .leading, spacing: 16) {
                    CinemaIOSFlowLayout(spacing: 10, lineSpacing: 5) {
                        Text(item.meta)
                            .font(.system(size: 13, weight: .medium, design: .monospaced))
                            .foregroundStyle(CinemaIOSTheme.secondary)
                        CinemaIOSDoubanLabel(id: item.imdbId, initial: item.douban, showVotes: true)
                            .font(.system(size: 13, weight: .medium))
                    }

                    if let genres = item.genres, !genres.isEmpty {
                        Text(genres.prefix(5).joined(separator: " · "))
                            .font(.system(size: 13))
                            .foregroundStyle(CinemaIOSTheme.secondary)
                    }

                    if model.loading {
                        HStack(spacing: 8) {
                            ProgressView().controlSize(.small)
                            Text("正在核对片库…").font(.system(size: 13)).foregroundStyle(CinemaIOSTheme.secondary)
                        }
                    } else if let err = model.error {
                        HStack {
                            Text(err).font(.system(size: 13)).foregroundStyle(CinemaIOSTheme.danger)
                            Spacer()
                            Button("重试") { model.open(preview, client: store.client, fresh: true) }
                                .foregroundStyle(CinemaIOSTheme.primary)
                        }
                    } else {
                        actionBlock
                    }

                    if let synopsis = (item.supplement ?? extra)?.synopsis ?? item.overview, !synopsis.isEmpty {
                        VStack(alignment: .leading, spacing: 6) {
                            Text("简介")
                                .font(.system(size: 14, weight: .semibold))
                                .foregroundStyle(CinemaIOSTheme.primary)
                            Text(synopsis)
                                .font(.system(size: 14))
                                .lineSpacing(4)
                                .foregroundStyle(CinemaIOSTheme.primary.opacity(0.84))
                        }
                    }

                    exploreEpisodeScoreSection(item)

                    if let people = item.people, !people.isEmpty {
                        VStack(alignment: .leading, spacing: 10) {
                            Text(item.kind == .anime ? "制作与声优" : "演职人员")
                                .font(.system(size: 14, weight: .semibold))
                                .foregroundStyle(CinemaIOSTheme.primary)
                            ScrollView(.horizontal, showsIndicators: false) {
                                HStack(alignment: .top, spacing: 14) {
                                    ForEach(people.indices, id: \.self) { i in
                                        let person = people[i]
                                        Button {
                                            if let pid = person.id, pid > 0 {
                                                let kind = item.kind == .anime ? "voice" : "person"
                                                selectedPerson = CinemaIOSPersonTarget(
                                                    person: person,
                                                    path: "api/cinema/discover/\(kind)/\(pid)"
                                                )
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
                                                    .lineLimit(2)
                                                    .multilineTextAlignment(.center)
                                                Text(person.role)
                                                    .font(.system(size: 10.5))
                                                    .foregroundStyle(CinemaIOSTheme.tertiary)
                                                    .lineLimit(1)
                                            }
                                            .frame(width: 78)
                                        }
                                        .buttonStyle(.plain)
                                        .disabled(person.id == nil)
                                    }
                                }
                            }
                        }
                    }
                }
                .padding(.horizontal, CinemaIOSTheme.gutter)
            }
            .padding(.bottom, 36)
        }
        .ignoresSafeArea(edges: .top)
        .background(CinemaIOSTheme.canvas)
        .navigationTitle("")
        .navigationBarTitleDisplayMode(.inline)
        .toolbarBackground(.hidden, for: .navigationBar)
        .navigationDestination(item: $selectedPerson) { target in
            CinemaIOSPersonWallView(
                person: target.person,
                path: target.path,
                onOpenLibrary: onOpenLibrary,
                onOpenExplore: { work in
                    store.discovery.open(work, client: store.client)
                    nestedWork = CinemaIOSExploreTarget(work: work)
                }
            )
        }
        .navigationDestination(item: $nestedWork) { target in
            CinemaIOSExploreDetailView(
                preview: target.work,
                onOpenLibrary: onOpenLibrary,
                onOpenIngest: onOpenIngest
            )
            .id(target.id)
        }
        .task(id: model.details?.path) {
            guard let work = model.details, work.kind != .anime, work.supplement == nil,
                  work.imdbId != nil, let client = store.client else { return }
            guard let data = try? await client.get(work.path + "?info=1", as: DetailSupplement.self),
                  !Task.isCancelled, data.kind == work.kind, data.id == work.id else { return }
            extra = data.supplement
        }
        .task(id: model.receipts[model.key(item, model.season)]?.jobId) {
            // 提交一键入库后在详情页原地每 6 秒静默跟进任务进度，一旦入库立刻自动刷新出「打开影库」入口
            guard let jid = model.receipts[model.key(item, model.season)]?.jobId, jid > 0 else { return }
            for _ in 0..<40 {
                try? await Task.sleep(for: .seconds(6))
                guard !Task.isCancelled else { return }
                await store.loadMediaJobs(refresh: false, silent: true)
                if let job = store.mediaJobs?.jobs.first(where: { $0.id == jid }) {
                    if job.status == "in_library" {
                        model.open(preview, client: store.client, fresh: true)
                        store.showToast("《\(item.title)》已入库，现在可以看啦")
                        return
                    }
                    if ["failed", "cancelled"].contains(job.status) {
                        return
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func exploreEpisodeScoreSection(_ d: ExploreTitle) -> some View {
        let curSeason = model.season
        let seasonRatings = (d.episodeRatings ?? []).filter { $0.season == curSeason || curSeason == 0 }
        let points: [CinemaIOSEpisodeScorePoint] = {
            if !seasonRatings.isEmpty {
                return seasonRatings.map { r in
                    CinemaIOSEpisodeScorePoint(
                        id: "s\(r.season)e\(r.episode)",
                        episodeNumber: r.episode,
                        title: "",
                        score: r.score,
                        votes: r.votes,
                        comments: nil,
                        isHot: false,
                        isNextUp: false
                    )
                }
            }
            if let buzz = d.episodeBuzz, !buzz.isEmpty {
                return buzz.map { b in
                    CinemaIOSEpisodeScorePoint(
                        id: "b\(b.episode)",
                        episodeNumber: b.episode,
                        title: "",
                        score: nil,
                        votes: nil,
                        comments: b.comments,
                        isHot: b.hot,
                        isNextUp: false
                    )
                }
            }
            return []
        }()
        if !points.isEmpty {
            let label = !seasonRatings.isEmpty
                ? (curSeason > 0 ? "第 \(curSeason) 季单集口碑" : "单集口碑")
                : "Bangumi 单集讨论走势"
            CinemaIOSEpisodeScoreStripView(points: points, subtitle: label)
        }
    }

    @ViewBuilder
    private var actionBlock: some View {
        let d = item
        let n = model.season
        let target = model.key(d, n)
        let waiting = model.pending.contains(target)
        let receipt = model.receipts[target]
        let season = d.seasons?.first(where: { $0.number == n })
        let available = d.targetKind == "movie" ? d.embyId != nil : season?.complete == true

        VStack(alignment: .leading, spacing: 10) {
            if let seasons = d.seasons, !seasons.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        ForEach(seasons, id: \.number) { s in
                            let sel = model.season == s.number
                            let label = "第 \(s.number) 季" + (s.avgScore.map { String(format: " · %.1f", $0) } ?? "")
                            Button(label) { model.season = s.number }
                                .font(.system(size: 13, weight: sel ? .semibold : .medium))
                                .foregroundStyle(sel ? Color.black.opacity(0.92) : CinemaIOSTheme.secondary)
                                .padding(.horizontal, 12)
                                .frame(height: 30)
                                .background(sel ? CinemaIOSTheme.primary : Color.white.opacity(0.08), in: Capsule())
                        }
                    }
                }
            }

            CinemaIOSFlowLayout(spacing: 10, lineSpacing: 8) {
                if let id = d.embyId {
                    Button {
                        onOpenLibrary(id)
                    } label: {
                        Label("打开影库", systemImage: "play.fill")
                            .font(.system(size: 14, weight: .semibold))
                            .foregroundStyle(.white)
                            .padding(.horizontal, 18)
                            .frame(height: 40)
                            .background(available ? CinemaIOSTheme.amber : Color.white.opacity(0.14), in: Capsule())
                    }
                }

                if store.me?.isOwner == true, !available, d.tmdbId != nil, d.targetKind == "movie" || season?.canSave == true {
                    Button {
                        Task { await model.perform("save", item: d, number: n, store: store) }
                    } label: {
                        Label(receipt?.jobId != nil ? "已加入任务" : (season == nil ? "一键入库" : "整季入库"),
                              systemImage: receipt?.jobId != nil ? "checkmark" : "plus")
                            .font(.system(size: 14, weight: .semibold))
                            .foregroundStyle(Color.black.opacity(0.92))
                            .padding(.horizontal, 18)
                            .frame(height: 40)
                            .background(CinemaIOSTheme.primary, in: Capsule())
                    }
                    .disabled(waiting || receipt?.stop == true)
                }

                if store.me?.isOwner == true, season != nil, !available, d.tmdbId != nil {
                    Button {
                        Task { await model.perform("follow", item: d, number: n, store: store) }
                    } label: {
                        Text(season?.ongoing == true ? (d.kind == .anime ? "追番" : "追剧") : "同版补集")
                            .font(.system(size: 14, weight: .medium))
                            .foregroundStyle(CinemaIOSTheme.primary)
                            .padding(.horizontal, 16)
                            .frame(height: 40)
                            .cinemaGlassCapsule(interactive: true)
                    }
                    .disabled(waiting || receipt?.stop == true)
                }

                if receipt?.jobId != nil || receipt?.status == "unconfirmed" {
                    Button("查看任务") { onOpenIngest() }
                        .font(.system(size: 13.5, weight: .medium))
                        .foregroundStyle(CinemaIOSTheme.primary)
                        .padding(.horizontal, 14)
                        .frame(height: 36)
                        .cinemaGlassCapsule(interactive: true)
                }
                if receipt?.status == "unconfirmed" {
                    Button("已核对，重试") { model.clearUnconfirmedReceipt(for: target) }
                        .font(.system(size: 13.5, weight: .medium))
                        .foregroundStyle(CinemaIOSTheme.amberGlow)
                }
            }

            if waiting {
                Text("正在登记，可继续浏览…")
                    .font(.system(size: 12.5))
                    .foregroundStyle(CinemaIOSTheme.secondary)
            } else if let receipt {
                Text(receipt.message)
                    .font(.system(size: 12.5))
                    .foregroundStyle(receipt.ok ? CinemaIOSTheme.emerald : CinemaIOSTheme.amberGlow)
            }
        }
    }
}

/// iOS 演职员作品墙（对齐 Mac `PersonWall`，支持按身份筛选、评分/年份排序及直达影库或探索详情）。
struct CinemaIOSPersonWallView: View {
    @Environment(CinemaStore.self) private var store
    let person: ExplorePerson
    let path: String
    let onOpenLibrary: (String) -> Void
    let onOpenExplore: (ExploreTitle) -> Void

    @State private var profile: Filmography?
    @State private var failed = false
    @State private var attempt = 0
    @State private var expandedBio = false
    @State private var workFilter = "全部"
    @State private var workSort = "推荐"

    private var works: [ExploreTitle] {
        let cards = (profile?.works ?? []).filter {
            workFilter == "全部" || $0.kind.label == workFilter || $0.roles?.contains(workFilter) == true
        }
        func sortOpt<T: Comparable>(_ values: [ExploreTitle], ascending: Bool, key: (ExploreTitle) -> T?) -> [ExploreTitle] {
            values.enumerated().sorted { lhs, rhs in
                let a = key(lhs.element), b = key(rhs.element)
                switch (a, b) {
                case let (x?, y?) where x != y: return ascending ? x < y : x > y
                case (_?, nil): return true
                case (nil, _?): return false
                default: return lhs.offset < rhs.offset
                }
            }.map(\.element)
        }
        switch workSort {
        case "日期降序":
            return sortOpt(cards, ascending: false) { let d = ($0.date ?? "").trimmingCharacters(in: .whitespacesAndNewlines); return d.isEmpty ? nil : d }
        case "日期升序":
            return sortOpt(cards, ascending: true) { let d = ($0.date ?? "").trimmingCharacters(in: .whitespacesAndNewlines); return d.isEmpty ? nil : d }
        case "IMDb 降序":
            return sortOpt(cards, ascending: false) { let s = store.discovery.rated($0).imdbScore; return (s ?? 0) > 0 ? s : nil }
        case "豆瓣降序":
            return sortOpt(cards, ascending: false) { let s = store.discovery.rated($0).douban?.score; return (s ?? 0) > 0 ? s : nil }
        default:
            return cards
        }
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                HStack(alignment: .top, spacing: 16) {
                    Color.clear
                        .frame(width: 96, height: 132)
                        .overlay {
                            CinemaIOSRemoteImage(
                                urlString: (profile?.image.isEmpty == false ? profile?.image : person.image),
                                fallbackSymbol: "person.fill",
                                targetPixelSize: CGSize(width: 240, height: 330)
                            )
                        }
                        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                        .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).strokeBorder(Color.white.opacity(0.10), lineWidth: 0.6))

                    VStack(alignment: .leading, spacing: 6) {
                        Text(profile?.name ?? person.name)
                            .font(.system(size: 24, weight: .bold))
                            .foregroundStyle(CinemaIOSTheme.primary)
                        Text(person.role)
                            .font(.system(size: 13, weight: .medium))
                            .foregroundStyle(CinemaIOSTheme.secondary)
                        if let bio = profile?.bio, !bio.isEmpty {
                            Text(bio)
                                .font(.system(size: 13))
                                .lineSpacing(3.5)
                                .foregroundStyle(CinemaIOSTheme.secondary)
                                .lineLimit(expandedBio ? nil : 4)
                            if bio.count > 100 {
                                Button(expandedBio ? "收起简介" : "展开简介") {
                                    withAnimation(.snappy(duration: 0.2)) { expandedBio.toggle() }
                                }
                                .font(.system(size: 12, weight: .medium))
                                .foregroundStyle(CinemaIOSTheme.tertiary)
                            }
                        }
                    }
                    Spacer(minLength: 0)
                }

                if let profile {
                    let list = works
                    let filters = ["全部", "电影", "电视剧", "出演", "导演", "主创", "配音", "原作"].filter { key in
                        key == "全部" || profile.works.contains { $0.kind.label == key || $0.roles?.contains(key) == true }
                    }

                    HStack {
                        Text("作品 \(list.count)")
                            .font(.system(size: 16, weight: .bold))
                            .monospacedDigit()
                            .foregroundStyle(CinemaIOSTheme.primary)
                        Spacer()
                        if !path.contains("/voice/") {
                            Menu {
                                ForEach(["推荐", "日期降序", "日期升序", "IMDb 降序", "豆瓣降序"], id: \.self) { opt in
                                    Button {
                                        workSort = opt
                                    } label: {
                                        HStack {
                                            Text(opt)
                                            if workSort == opt { Image(systemName: "checkmark") }
                                        }
                                    }
                                }
                            } label: {
                                HStack(spacing: 4) {
                                    Text(workSort)
                                    Image(systemName: "chevron.down").font(.system(size: 10, weight: .semibold))
                                }
                                .font(.system(size: 12.5, weight: workSort != "推荐" ? .semibold : .medium))
                                .foregroundStyle(workSort != "推荐" ? Color.black.opacity(0.92) : CinemaIOSTheme.secondary)
                                .padding(.horizontal, 11)
                                .frame(height: 28)
                                .background(workSort != "推荐" ? CinemaIOSTheme.primary : Color.white.opacity(0.07), in: Capsule())
                            }
                        }
                    }

                    if filters.count > 1 {
                        ScrollView(.horizontal, showsIndicators: false) {
                            HStack(spacing: 6) {
                                ForEach(filters, id: \.self) { key in
                                    let active = workFilter == key
                                    Button(key) { workFilter = key }
                                        .font(.system(size: 12, weight: active ? .semibold : .medium))
                                        .foregroundStyle(active ? Color.black.opacity(0.92) : CinemaIOSTheme.secondary)
                                        .padding(.horizontal, 11)
                                        .frame(height: 28)
                                        .background(active ? CinemaIOSTheme.primary : Color.white.opacity(0.07), in: Capsule())
                                }
                            }
                        }
                    }

                    if list.isEmpty {
                        ContentUnavailableView("暂无作品记录", systemImage: "film")
                            .padding(.top, 28)
                    } else {
                        let cols = [GridItem(.adaptive(minimum: 108, maximum: 168), spacing: 11)]
                        LazyVGrid(columns: cols, spacing: 18) {
                            ForEach(list, id: \.path) { work in
                                Button {
                                    if let eid = work.embyId, !eid.isEmpty {
                                        onOpenLibrary(eid)
                                    } else {
                                        onOpenExplore(work)
                                    }
                                } label: {
                                    let rated = store.discovery.rated(work)
                                    let db = rated.douban ?? rated.imdbId.flatMap { store.discovery.douban[$0] }
                                    let primaryScore = rated.scoreLabel
                                    let doubanText = (primaryScore?.contains("豆瓣") != true) ? db?.label : nil
                                    VStack(alignment: .leading, spacing: 6) {
                                        Color.clear
                                            .aspectRatio(2.0 / 3.0, contentMode: .fit)
                                            .overlay {
                                                CinemaIOSRemoteImage(urlString: work.poster, targetPixelSize: CGSize(width: 360, height: 540))
                                            }
                                            .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
                                            .overlay(alignment: .topTrailing) {
                                                if work.embyId != nil {
                                                    Text("在库")
                                                        .font(.system(size: 9.5, weight: .semibold))
                                                        .foregroundStyle(CinemaIOSTheme.primary.opacity(0.94))
                                                        .padding(.horizontal, 6.5)
                                                        .padding(.vertical, 2)
                                                        .background(CinemaIOSTheme.canvas.opacity(0.68), in: Capsule())
                                                        .overlay(Capsule().strokeBorder(Color.white.opacity(0.16), lineWidth: 0.5))
                                                        .padding(6)
                                                }
                                            }
                                            .overlay(alignment: .bottomLeading) {
                                                if primaryScore != nil || doubanText != nil {
                                                    cinemaIOSRatingPillText(primary: primaryScore, douban: doubanText)
                                                        .font(.system(size: 10, weight: .semibold))
                                                        .monospacedDigit()
                                                        .lineLimit(1)
                                                        .padding(.horizontal, 6.5)
                                                        .padding(.vertical, 3)
                                                        .background(Color.black.opacity(0.76), in: Capsule())
                                                        .padding(6)
                                                }
                                            }
                                        Text(work.title)
                                            .font(.system(size: 12.5, weight: .semibold))
                                            .foregroundStyle(CinemaIOSTheme.primary)
                                            .lineLimit(1)
                                        if !work.year.isEmpty {
                                            Text(work.year)
                                                .font(.system(size: 11))
                                                .foregroundStyle(CinemaIOSTheme.secondary)
                                                .lineLimit(1)
                                        }
                                    }
                                }
                                .buttonStyle(.plain)
                            }
                        }
                    }
                } else if failed {
                    VStack(spacing: 12) {
                        ContentUnavailableView("未能读取作品", systemImage: "exclamationmark.triangle")
                        Button("重新加载") { attempt += 1 }
                            .font(.system(size: 13.5, weight: .semibold))
                            .foregroundStyle(Color.black.opacity(0.92))
                            .padding(.horizontal, 18)
                            .frame(height: 36)
                            .background(CinemaIOSTheme.primary, in: Capsule())
                    }
                    .padding(.top, 24)
                } else {
                    CinemaIOSSkeletonGrid()
                }
            }
            .padding(CinemaIOSTheme.gutter)
            .padding(.bottom, 36)
        }
        .background(CinemaIOSTheme.canvas)
        .navigationTitle(profile?.name ?? person.name)
        .navigationBarTitleDisplayMode(.inline)
        .task(id: attempt) {
            guard let client = store.client else { return }
            failed = false
            do {
                let data = try await store.discovery.profile(path, client: client)
                try Task.checkCancellation()
                profile = data
                for i in stride(from: 0, to: data.works.count, by: 8) {
                    try Task.checkCancellation()
                    await store.discovery.fillScores(Array(data.works.dropFirst(i).prefix(8)), client: client)
                }
            } catch {
                if !Task.isCancelled { failed = true }
            }
        }
    }
}
