import SwiftUI

@MainActor
@Observable
private final class DiscoveryScrollState {
    var isScrolledDeep = false
    var isHeaderPinned = false
}

@MainActor
@Observable
private final class ExploreHeroState {
    var hoveredItem: ExploreTitle?
    var defaultFeatured: ExploreTitle?
    var itemCount: Int = 0

    var activeItem: ExploreTitle? { hoveredItem ?? defaultFeatured }
}

private struct DiscoveryBackdropHost: View {
    let heroState: ExploreHeroState
    let scrollState: DiscoveryScrollState
    let enabled: Bool

    var body: some View {
        if enabled, let featuredItem = heroState.activeItem {
            let bg = featuredItem.backdrop ?? featuredItem.poster
            CinemaBackdropStage(
                urlString: bg,
                isPosterFallback: featuredItem.backdrop == nil,
                isDeep: scrollState.isScrolledDeep
            )
        } else {
            CinemaTheme.canvas.ignoresSafeArea()
        }
    }
}

private struct DiscoveryStickyCurtain<Content: View>: View {
    let scrollState: DiscoveryScrollState
    @ViewBuilder let content: () -> Content

    var body: some View {
        content()
            .background {
                if scrollState.isHeaderPinned {
                    LinearGradient(
                        stops: [
                            .init(color: CinemaTheme.canvas, location: 0.0),
                            .init(color: CinemaTheme.canvas, location: 0.78),
                            .init(color: CinemaTheme.canvas.opacity(0.72), location: 0.90),
                            .init(color: CinemaTheme.canvas.opacity(0.0), location: 1.0),
                        ],
                        startPoint: .top,
                        endPoint: .bottom
                    )
                    .padding(.top, -2)
                    .padding(.bottom, -18)
                    .allowsHitTesting(false)
                }
            }
    }
}

private struct DiscoveryHeroHost: View {
    @Environment(CinemaStore.self) private var store
    @Bindable var shelf: ExploreShelf
    let heroState: ExploreHeroState

    var body: some View {
        if let item = heroState.activeItem {
            let ratedItem = store.discovery.rated(item)
            let count = heroState.itemCount
            HStack(alignment: .bottom, spacing: 20) {
                VStack(alignment: .leading, spacing: 11) {
                    Spacer(minLength: 0)
                    HStack(spacing: 10) {
                        Text(ratedItem.meta)
                        DoubanLabel(id: ratedItem.imdbId, initial: ratedItem.douban)
                    }
                    .font(.system(size: 13.5, weight: .medium, design: .monospaced))
                    .foregroundStyle(CinemaTheme.secondary)

                    Text(item.title)
                        .font(.system(size: 38, weight: .bold))
                        .tracking(-0.9)
                        .foregroundStyle(CinemaTheme.primary)
                        .lineLimit(2)
                        .shadow(color: .black.opacity(0.45), radius: 12, y: 2)

                    if let intro = item.overview, !intro.isEmpty {
                        Text(intro)
                            .font(.system(size: 14.5))
                            .lineSpacing(4)
                            .lineLimit(2)
                            .foregroundStyle(CinemaTheme.primary.opacity(0.84))
                            .frame(maxWidth: 560, alignment: .leading)
                            .shadow(color: .black.opacity(0.35), radius: 8, y: 1)
                    }

                    HStack(spacing: 10) {
                        Button {
                            if let eid = item.embyId, !eid.isEmpty {
                                store.openDetail(itemID: eid)
                            } else {
                                store.discovery.open(item, client: store.client)
                            }
                        } label: {
                            HStack(spacing: 7) {
                                Image(systemName: item.embyId != nil ? "play.fill" : "info.circle")
                                    .font(.system(size: 12.5))
                                Text(item.embyId != nil ? "打开影库 · 观看" : "查看详情与入库")
                                    .font(.system(size: 13.5, weight: .semibold))
                            }
                            .foregroundStyle(item.embyId != nil ? .white : Color.black.opacity(0.92))
                            .padding(.horizontal, 20)
                            .frame(height: 38)
                            .background(item.embyId != nil ? CinemaTheme.amber : CinemaTheme.primary, in: Capsule())
                        }
                        .buttonStyle(CinemaTactileButtonStyle())

                        if count > 1 {
                            HStack(spacing: 6) {
                                ForEach([-1, 1], id: \.self) { step in
                                    Button {
                                        let size = min(8, count)
                                        heroState.hoveredItem = nil
                                        shelf.feature = (shelf.feature + size + step) % size
                                    } label: {
                                        Image(systemName: step < 0 ? "chevron.left" : "chevron.right")
                                            .font(.system(size: 12, weight: .semibold))
                                            .foregroundStyle(CinemaTheme.primary)
                                            .frame(width: 34, height: 34)
                                            .cinemaNavGlassCapsule(interactive: true)
                                    }
                                    .buttonStyle(CinemaTactileButtonStyle())
                                    .accessibilityLabel(step < 0 ? "上一部推荐" : "下一部推荐")
                                }
                            }
                        }
                    }
                    .padding(.top, 2)
                }
                .frame(maxWidth: 660, alignment: .leading)

                Spacer(minLength: 0)
            }
            .frame(height: 296, alignment: .bottomLeading)
            .padding(.horizontal, CinemaTheme.gutter)
            .padding(.top, 12)
            .padding(.bottom, 10)
            .task(id: item.path) {
                try? await Task.sleep(for: .milliseconds(350))
                guard !Task.isCancelled else { return }
                await store.discovery.anticipate(item, client: store.client)
            }
        }
    }
}

private struct DiscoveryTopShadeHost: View {
    let scrollState: DiscoveryScrollState
    let alwaysSolid: Bool

    var body: some View {
        Group {
            if alwaysSolid || scrollState.isHeaderPinned {
                CinemaTheme.canvas
                    .frame(height: 58)
            } else {
                topShade(strength: scrollState.isScrolledDeep ? 1.0 : 0.45)
            }
        }
        .ignoresSafeArea(edges: .top)
        .allowsHitTesting(false)
    }
}

struct DiscoveryView: View {
    @Environment(CinemaStore.self) private var store
    @Bindable var shelf: ExploreShelf
    var archive = false
    @State private var scrollState = DiscoveryScrollState()
    @State private var heroState = ExploreHeroState()
    @State private var resetScrollToken = 0
    private var currentYear: Int { Calendar.current.component(.year, from: Date()) }

    private func wallCards(for visibleItems: [ExploreTitle]) -> [ExploreWallCardData] {
        visibleItems.map { item in
            let rated = store.discovery.rated(item)
            let db = rated.douban ?? rated.imdbId.flatMap { store.discovery.douban[$0] }
            let primaryScore = rated.scoreLabel
            let doubanLabel = (primaryScore?.contains("豆瓣") != true) ? db?.label : nil
            var parts: [String] = []
            if !item.year.isEmpty { parts.append(item.year) }
            if let plat = item.platform, !plat.isEmpty { parts.append(plat) }
            if parts.isEmpty { parts.append(item.kind.label) }
            return ExploreWallCardData(
                item: item,
                primaryScore: primaryScore,
                doubanLabel: doubanLabel,
                metaLine: parts.joined(separator: " · ")
            )
        }
    }

    private func makeStickyKey(isEmpty: Bool, itemCount: Int) -> Int {
        var h = Hasher()
        h.combine(archive)
        h.combine(shelf.filter)
        h.combine(shelf.loading)
        h.combine(shelf.error)
        h.combine(isEmpty)
        h.combine(itemCount)
        return h.finalize()
    }

    private func makeFooterKey(showRelaxFooter: Bool, showErrorFooter: Bool) -> Int {
        var h = Hasher()
        h.combine(showRelaxFooter)
        h.combine(showErrorFooter)
        h.combine(shelf.error)
        h.combine(shelf.filter)
        return h.finalize()
    }

    var body: some View {
        let visibleItems = shelf.items
        let defaultFeatured: ExploreTitle? = (!archive && visibleItems.indices.contains(shelf.feature) && shelf.filter.query.isEmpty) ? visibleItems[shelf.feature] : nil
        let showHero = (!archive && shelf.filter.query.isEmpty && defaultFeatured != nil)
        let cards = wallCards(for: visibleItems)
        let showRelaxFooter = !archive && shelf.filter.filtered && shelf.filter.query.isEmpty && shelf.items.count < 12
            && !shelf.more && !shelf.loading && shelf.error == nil
        let showErrorFooter = (shelf.error != nil && !shelf.items.isEmpty)
        let hasFooter = showRelaxFooter || showErrorFooter
        let stickyKey = makeStickyKey(isEmpty: visibleItems.isEmpty, itemCount: visibleItems.count)
        let footerKey = makeFooterKey(showRelaxFooter: showRelaxFooter, showErrorFooter: showErrorFooter)

        ZStack(alignment: .top) {
            DiscoveryBackdropHost(
                heroState: heroState,
                scrollState: scrollState,
                enabled: showHero
            )

            ExploreCollectionWall(
                cards: cards,
                posterScale: store.posterScale,
                hasHero: showHero,
                heroKey: showHero ? 1 : 0,
                stickyKey: stickyKey,
                hasFooter: hasFooter,
                footerKey: footerKey,
                resetScrollToken: resetScrollToken,
                onDeepChange: { deep in
                    if scrollState.isScrolledDeep != deep {
                        scrollState.isScrolledDeep = deep
                    }
                },
                onPinnedChange: { pinned in
                    if scrollState.isHeaderPinned != pinned {
                        scrollState.isHeaderPinned = pinned
                    }
                },
                makeHeroView: {
                    DiscoveryHeroHost(shelf: shelf, heroState: heroState)
                        .environment(store)
                },
                makeStickyView: {
                    stickyHeader(isEmpty: visibleItems.isEmpty)
                },
                makeFooterView: {
                    wallFooter(showRelaxFooter: showRelaxFooter)
                },
                onOpen: { item in
                    store.discovery.open(item, client: store.client)
                },
                onOpenLibrary: { eid in
                    store.openDetail(itemID: eid)
                },
                onAskNijika: { item in
                    store.openAskNijika(
                        itemID: item.embyId ?? "",
                        title: item.title,
                        subtitle: [item.year, item.platform ?? item.kind.label].filter { !$0.isEmpty }.joined(separator: " · "),
                        summary: item.overview ?? "",
                        prefill: "我在探索里看到《\(item.title)》，想和你聊聊："
                    )
                },
                onAnticipate: { item in
                    Task { await store.discovery.anticipate(item, client: store.client) }
                },
                onHoverFeatured: { item in
                    guard !archive, shelf.filter.query.isEmpty, !scrollState.isScrolledDeep else { return }
                    if heroState.hoveredItem?.path != item.path {
                        heroState.hoveredItem = item
                    }
                },
                onReachBottom: { lastID in
                    Task { await shelf.nearEnd(lastID, client: store.client) }
                }
            )
            .onAppear {
                heroState.defaultFeatured = defaultFeatured
                heroState.itemCount = visibleItems.count
            }
            .onChange(of: defaultFeatured?.path) { _, _ in
                heroState.defaultFeatured = defaultFeatured
                heroState.itemCount = visibleItems.count
            }
            .onChange(of: shelf.filter, initial: true) { oldFilter, newFilter in
                if oldFilter != newFilter {
                    heroState.hoveredItem = nil
                    scrollState.isScrolledDeep = false
                    scrollState.isHeaderPinned = false
                    resetScrollToken += 1
                    let allowed = ExploreSortOrder.available(for: newFilter.source, archive: archive)
                    if !allowed.contains(newFilter.effectiveSort) {
                        shelf.sortOrder = .hot
                        shelf.filter.sort = .hot
                        shelf.filter.rated = false
                        return
                    }
                }
                Task { await shelf.start(store.client) }
            }
        }
        .ignoresSafeArea(edges: .top)
        .overlay(alignment: .top) { DiscoveryTopShadeHost(scrollState: scrollState, alwaysSolid: !showHero) }
    }

    @ViewBuilder
    private func stickyHeader(isEmpty: Bool) -> some View {
        DiscoveryStickyCurtain(scrollState: scrollState) {
            VStack(alignment: .leading, spacing: 12) {
                controls.zIndex(1)
                if shelf.filter.query.isEmpty { facets }
                if let message = shelf.error, shelf.items.isEmpty {
                    HStack(spacing: 12) {
                        Text(message).lineLimit(2).foregroundStyle(CinemaTheme.secondary)
                        Button("重试") { Task { await shelf.retry(store.client) } }
                            .font(.system(size: 12.5, weight: .semibold))
                            .foregroundStyle(.white)
                            .padding(.horizontal, 14)
                            .frame(height: 30)
                            .background(CinemaTheme.amber, in: Capsule())
                            .buttonStyle(CinemaTactileButtonStyle())
                    }
                }
                if isEmpty {
                    if shelf.loading {
                        CinemaSkeletonGrid(wide: false)
                    } else if shelf.error == nil {
                        VStack(spacing: 10) {
                            Image(systemName: "film.stack")
                                .font(.system(size: 30, weight: .light))
                                .foregroundStyle(CinemaTheme.tertiary)
                            Text("没有匹配的作品")
                                .font(.system(size: 16, weight: .semibold))
                                .foregroundStyle(CinemaTheme.primary)
                            Text("换个片名或放宽筛选条件试试。")
                                .font(.system(size: 13))
                                .foregroundStyle(CinemaTheme.secondary)
                        }
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 80)
                    }
                }
            }
            .padding(.horizontal, CinemaTheme.gutter)
            .padding(.top, 10)
            .padding(.bottom, 12)
        }
        .environment(store)
    }

    @ViewBuilder
    private func wallFooter(showRelaxFooter: Bool) -> some View {
        VStack(spacing: 14) {
            if showRelaxFooter {
                HStack(spacing: 10) {
                    if !shelf.filter.genre.isEmpty {
                        relaxChip("不限类型") { shelf.filter.genre = "" }
                    }
                    if !shelf.filter.country.isEmpty {
                        relaxChip("不限地区") { shelf.filter.country = "" }
                    }
                    if shelf.filter.decade > 0 {
                        relaxChip("不限年代") { shelf.filter.decade = 0 }
                    }
                    if !shelf.filter.language.isEmpty {
                        relaxChip("不限语言") {
                            shelf.filter.changeAnimationSource(language: "", movie: shelf.filter.animationMovie)
                        }
                    }
                }.frame(maxWidth: .infinity)
            }
            if let message = shelf.error, !shelf.items.isEmpty {
                HStack(spacing: 12) {
                    Text(message).foregroundStyle(CinemaTheme.secondary)
                    Button("重试这一页") { Task { await shelf.retry(store.client) } }
                        .font(.system(size: 12.5, weight: .medium))
                        .foregroundStyle(CinemaTheme.primary)
                        .padding(.horizontal, 14)
                        .frame(height: 30)
                        .cinemaNavGlassCapsule(interactive: true)
                        .buttonStyle(CinemaTactileButtonStyle())
                }.frame(maxWidth: .infinity)
            }
        }
        .padding(.horizontal, CinemaTheme.gutter)
        .environment(store)
    }

    private func relaxChip(_ title: String, action: @escaping () -> Void) -> some View {
        Button(title, action: action)
            .font(.system(size: 12.5, weight: .medium))
            .foregroundStyle(CinemaTheme.primary)
            .padding(.horizontal, 14)
            .frame(height: 30)
            .cinemaNavGlassCapsule(interactive: true)
            .buttonStyle(CinemaTactileButtonStyle())
    }

    private var controls: some View {
        HStack(spacing: 12) {
            if archive {
                Button {
                    store.discovery.archiveOpen = false
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "chevron.left").font(.system(size: 11.5, weight: .semibold))
                        Text("本周放送").font(.system(size: 12.5, weight: .medium))
                    }
                    .foregroundStyle(CinemaTheme.primary)
                    .padding(.horizontal, 12)
                    .frame(height: 30)
                    .cinemaNavGlassCapsule(interactive: true)
                }
                .buttonStyle(CinemaTactileButtonStyle())

                Text("历季番剧")
                    .font(.system(size: 22, weight: .bold))
                    .foregroundStyle(CinemaTheme.primary)

                // 快捷近年胶囊（今年 / 去年 / 前年），一键直切无需点进 13 层年代子菜单
                HStack(spacing: 5) {
                    ForEach([currentYear, currentYear - 1, currentYear - 2], id: \.self) { y in
                        let active = (shelf.filter.year == y)
                        Button {
                            shelf.filter.year = y
                        } label: {
                            Text(String(y))
                                .font(.system(size: 12, weight: active ? .semibold : .medium, design: .monospaced))
                                .foregroundStyle(active ? CinemaTheme.amberGlow : CinemaTheme.secondary)
                                .padding(.horizontal, 10)
                                .frame(height: 28)
                                .background(active ? CinemaTheme.amber.opacity(0.18) : Color.white.opacity(0.07), in: Capsule())
                                .overlay(Capsule().strokeBorder(active ? CinemaTheme.amberGlow.opacity(0.45) : .clear, lineWidth: 0.75))
                        }
                        .buttonStyle(CinemaTactileButtonStyle())
                    }
                }

                let isRecent = [currentYear, currentYear - 1, currentYear - 2].contains(shelf.filter.year)
                CinemaPopupMenu {
                    stride(from: currentYear / 10 * 10, through: 1900, by: -10).map { decade in
                        let years = (decade...min(decade + 9, currentYear)).reversed().map { y in
                            CinemaMenuEntry.item(title: String(y), checked: shelf.filter.year == y) {
                                shelf.filter.year = y
                            }
                        }
                        return CinemaMenuEntry.submenu(title: "\(String(decade)) 年代", entries: years)
                    }
                } label: {
                    CinemaDropdownLabel(text: isRecent ? "更早年份" : "\(String(shelf.filter.year)) 年", active: !isRecent)
                }

                let quarterLabels = ["全年", "冬 · 1 月", "春 · 4 月", "夏 · 7 月", "秋 · 10 月"]
                CinemaPopupMenu {
                    (0...4).map { i in
                        CinemaMenuEntry.item(title: quarterLabels[i], checked: shelf.filter.quarter == i) {
                            shelf.filter.quarter = i
                        }
                    }
                } label: {
                    CinemaDropdownLabel(text: quarterLabels[max(0, min(4, shelf.filter.quarter))], active: shelf.filter.quarter != 0)
                }
            } else {
                HStack(spacing: 6) {
                    ForEach(ExploreKind.allCases, id: \.self) { category in
                        let active = category == shelf.filter.kind
                        Button {
                            if !active {
                                shelf.filter.resetFacets()
                                shelf.filter.kind = category
                            }
                        } label: {
                            Text(category.label)
                                .font(.system(size: 15, weight: active ? .bold : .medium))
                                .foregroundStyle(active ? CinemaTheme.primary : CinemaTheme.tertiary)
                                .padding(.horizontal, 13)
                                .frame(height: 30)
                                .background(active ? Color.white.opacity(0.12) : Color.clear, in: Capsule())
                                .overlay(Capsule().strokeBorder(active ? Color.white.opacity(0.14) : Color.clear, lineWidth: 0.6))
                                .contentShape(Capsule())
                        }
                        .buttonStyle(CinemaTactileButtonStyle())
                    }
                }
                if shelf.filter.kind == .anime {
                    Button {
                        store.discovery.archiveOpen = true
                        store.selectSection(.schedule)
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: "calendar.badge.clock").font(.system(size: 11))
                            Text("历季番剧")
                        }
                        .font(.system(size: 12.5, weight: .medium))
                        .foregroundStyle(CinemaTheme.secondary)
                        .padding(.horizontal, 11)
                        .frame(height: 30)
                        .cinemaNavGlassCapsule(interactive: true)
                    }
                    .buttonStyle(CinemaTactileButtonStyle())
                }
            }
            Spacer(minLength: 2)
            if shelf.filter.query.isEmpty {
                let availableSorts = ExploreSortOrder.available(for: shelf.filter.source, archive: archive)
                let currentSort = availableSorts.contains(shelf.filter.effectiveSort) ? shelf.filter.effectiveSort : .hot
                CinemaPopupMenu(alignTrailing: true) {
                    availableSorts.map { opt in
                        CinemaMenuEntry.item(title: opt.label, checked: currentSort == opt) {
                            shelf.sortOrder = opt
                            shelf.filter.sort = opt
                            shelf.filter.rated = (opt == .ratingDesc)
                        }
                    }
                } label: {
                    CinemaDropdownLabel(text: currentSort.label, active: currentSort != .hot)
                }
            } else {
                HStack(spacing: 8) {
                    Text("搜索「\(shelf.filter.query)」")
                        .font(.system(size: 12.5, weight: .medium))
                        .foregroundStyle(CinemaTheme.secondary)
                    Button("清除") {
                        shelf.draft = ""
                        shelf.filter.query = ""
                    }
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(CinemaTheme.primary)
                    .padding(.horizontal, 10)
                    .frame(height: 28)
                    .cinemaNavGlassCapsule(interactive: true)
                    .buttonStyle(CinemaTactileButtonStyle())
                }
            }
        }
    }

    private var genres: [(String,String)] {
        switch shelf.filter.source {
        case .anime:
            return "恋爱 喜剧 搞笑 日常 治愈 校园 青春 科幻 奇幻 冒险 悬疑 推理 战斗 运动 音乐 机战 历史 百合 异世界"
                .split(separator: " ").map { (String($0), String($0)) }
        case .movie:
            return [("18","剧情"),("35","喜剧"),("28","动作"),("10749","爱情"),("878","科幻"),("9648","悬疑"),
                    ("80","犯罪"),("53","惊悚"),("27","恐怖"),("12","冒险"),("14","奇幻"),("10751","家庭"),
                    ("99","纪录片"),("36","历史"),("10752","战争"),("10402","音乐"),("37","西部")]
        case .tv:
            return [("18","剧情"),("35","喜剧"),("10759","动作冒险"),("10765","科幻奇幻"),("9648","悬疑"),
                    ("80","犯罪"),("99","纪录片"),("10751","家庭"),("10762","儿童"),("10768","战争政治"),("37","西部")]
        }
    }

    private var countries: [(String,String)] {
        var list = [("CN","中国大陆"),("JP","日本"),("KR","韩国"),("US","美国"),("GB","英国"),("FR","法国"),("CA","加拿大")]
        if shelf.filter.source == .anime { list[0] = ("CN","中国") }
        else {
            list.insert(contentsOf: [("HK","中国香港"),("TW","中国台湾")], at: 1)
            list += [("DE","德国"),("IT","意大利"),("ES","西班牙"),("TH","泰国"),("IN","印度"),("AU","澳大利亚"),
                     ("RU","俄罗斯"),("SE","瑞典"),("BR","巴西"),("MX","墨西哥"),("TR","土耳其"),("SG","新加坡")]
        }
        return list
    }

    private func facet(_ title: String, _ choices: [(String,String)], _ value: Binding<String>) -> some View {
        let selectedLabel = choices.first(where: { $0.0 == value.wrappedValue })?.1 ?? title
        let isActive = !value.wrappedValue.isEmpty
        return CinemaPopupMenu {
            var entries: [CinemaMenuEntry] = [
                .item(title: title, checked: !isActive) { value.wrappedValue = "" },
                .divider,
            ]
            entries += choices.map { entry in
                CinemaMenuEntry.item(title: entry.1, checked: value.wrappedValue == entry.0) {
                    value.wrappedValue = entry.0
                }
            }
            return entries
        } label: {
            CinemaDropdownLabel(text: selectedLabel, active: isActive)
        }
        .accessibilityLabel(title)
    }

    private var facets: some View {
        CinemaFlowLayout(spacing: 8, lineSpacing: 8) {
            facet("全部类型", genres, $shelf.filter.genre)
            facet("国家或地区", countries, $shelf.filter.country)
            if !archive {
                facet("原始语言", [("zh","普通话"),("cn","粤语"),("en","英语"),("ja","日语"),("ko","韩语"),
                              ("fr","法语"),("es","西班牙语"),("de","德语"),("it","意大利语"),("ru","俄语"),
                              ("th","泰语"),("hi","印地语"),("pt","葡萄牙语"),("ar","阿拉伯语"),("tr","土耳其语")],
                      Binding(get: { shelf.filter.language }, set: { language in
                          shelf.filter.changeAnimationSource(language: language, movie: shelf.filter.animationMovie)
                      }))
                if shelf.filter.localizedAnime {
                    CinemaPopupMenu {
                        [
                            .item(title: "动画剧集", checked: !shelf.filter.animationMovie) {
                                shelf.filter.changeAnimationSource(language: shelf.filter.language, movie: false)
                            },
                            .item(title: "动画电影", checked: shelf.filter.animationMovie) {
                                shelf.filter.changeAnimationSource(language: shelf.filter.language, movie: true)
                            },
                        ]
                    } label: {
                        CinemaDropdownLabel(text: shelf.filter.animationMovie ? "动画电影" : "动画剧集", active: true)
                    }
                }
                CinemaPopupMenu {
                    var entries: [CinemaMenuEntry] = [
                        .item(title: "全部年代", checked: shelf.filter.decade == 0) { shelf.filter.decade = 0 },
                        .divider,
                    ]
                    entries += stride(from: currentYear / 10 * 10, through: 1900, by: -10).map { decade in
                        CinemaMenuEntry.item(title: "\(String(decade)) 年代", checked: shelf.filter.decade == decade) {
                            shelf.filter.decade = decade
                        }
                    }
                    return entries
                } label: {
                    CinemaDropdownLabel(text: shelf.filter.decade == 0 ? "全部年代" : "\(String(shelf.filter.decade)) 年代", active: shelf.filter.decade != 0)
                }
            }
            if shelf.filter.filtered && (!archive || !shelf.filter.genre.isEmpty || !shelf.filter.country.isEmpty) {
                Button("恢复默认") {
                    if archive { shelf.filter.genre = ""; shelf.filter.country = "" }
                    else { shelf.filter.resetFacets() }
                }
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(CinemaTheme.secondary)
                .padding(.horizontal, 8)
                .frame(height: 30)
                .buttonStyle(CinemaTactileButtonStyle())
            }
            if !shelf.items.isEmpty {
                Text("已显示 \(shelf.items.count) 部")
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(CinemaTheme.tertiary)
                    .frame(height: 30)
                    .padding(.leading, 4)
            }
        }
    }
}

private func topShade(strength: Double = 1.0) -> some View {
    LinearGradient(
        stops: [
            .init(color: CinemaTheme.canvas.opacity(0.28 + strength * 0.70), location: 0.0),
            .init(color: CinemaTheme.canvas.opacity(strength * 0.72), location: 0.58),
            .init(color: .clear, location: 1.0),
        ],
        startPoint: .top,
        endPoint: .bottom
    )
    .frame(height: 76)
    .ignoresSafeArea(edges: .top)
    .allowsHitTesting(false)
}

private struct ExplorePoster: View {
    @Environment(CinemaStore.self) private var store
    let item: ExploreTitle
    var onHoverChange: ((Bool) -> Void)? = nil
    let open: () -> Void
    @State private var hover = false

    private var subtitleMeta: String {
        var parts: [String] = []
        if !item.year.isEmpty { parts.append(item.year) }
        if let plat = item.platform, !plat.isEmpty { parts.append(plat) }
        if parts.isEmpty { parts.append(item.kind.label) }
        return parts.joined(separator: " · ")
    }

    @ViewBuilder
    private var ratingOverlay: some View {
        let rated = store.discovery.rated(item)
        let db = rated.douban ?? rated.imdbId.flatMap { store.discovery.douban[$0] }
        let primaryScore = rated.scoreLabel
        let doubanText = (primaryScore?.contains("豆瓣") != true) ? db?.label : nil
        if primaryScore != nil || doubanText != nil {
            ratingPillText(primary: primaryScore, douban: doubanText)
                .font(.system(size: 11, weight: .semibold))
                .monospacedDigit()
                .lineLimit(1)
                .padding(.horizontal, 7.5)
                .padding(.vertical, 3.5)
                .background(Color.black.opacity(0.76), in: Capsule())
                .padding(7)
        }
    }

    private func ratingPillText(primary: String?, douban: String?) -> Text {
        switch (primary, douban) {
        case let (p?, d?):
            let head = Text(p).foregroundStyle(p.hasPrefix("★") ? CinemaTheme.amberGlow : Color.white)
            let tail = Text(d).foregroundStyle(CinemaTheme.doubanGreen)
            return Text("\(head)  \(tail)")
        case let (p?, nil):
            return Text(p).foregroundStyle(p.hasPrefix("★") ? CinemaTheme.amberGlow : Color.white)
        case let (nil, d?):
            return Text(d).foregroundStyle(CinemaTheme.doubanGreen)
        case (nil, nil):
            return Text("")
        }
    }

    var body: some View {
        Button(action: open) {
            VStack(alignment: .leading, spacing: 7) {
                Color.clear.aspectRatio(2.0 / 3, contentMode: .fit)
                    .overlay {
                        RemoteImage(urlString: item.poster, targetPixelSize: CGSize(width: 360, height: 540),
                                    fallbackSymbol: "film", loadDelayMs: 45).equatable()
                    }
                    .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                    .overlay {
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .strokeBorder(.white.opacity(hover ? 0.36 : 0.07), lineWidth: hover ? 1.0 : 0.5)
                    }
                    .overlay(alignment: .topTrailing) {
                        if item.embyId != nil {
                            Text("在库")
                                .font(.system(size: 10, weight: .semibold))
                                .foregroundStyle(CinemaTheme.primary.opacity(0.92))
                                .padding(.horizontal, 7)
                                .padding(.vertical, 2.5)
                                .background(CinemaTheme.canvas.opacity(0.68), in: Capsule())
                                .overlay(Capsule().strokeBorder(Color.white.opacity(0.16), lineWidth: 0.5))
                                .padding(7)
                        }
                    }
                    .overlay(alignment: .bottomLeading) {
                        ratingOverlay
                    }
                Text(item.title)
                    .font(.system(size: 13.5, weight: .semibold))
                    .foregroundStyle(hover ? .white : CinemaTheme.primary.opacity(0.92))
                    .lineLimit(1)
                Text(subtitleMeta)
                    .font(.system(size: 11.5))
                    .foregroundStyle(CinemaTheme.secondary)
                    .lineLimit(1)
            }.contentShape(Rectangle())
        }
        .buttonStyle(CinemaTactileButtonStyle())
        .onHover { over in
            hover = over
            onHoverChange?(over)
        }
        .help(item.title)
        .contextMenu {
            if let eid = item.embyId, !eid.isEmpty {
                Button("打开影库详情") { store.openDetail(itemID: eid) }
            }
            Button("查看探索详情与入库") { open() }
            Divider()
            Button("问虹夏聊聊这部") {
                store.openAskNijika(
                    itemID: item.embyId ?? "",
                    title: item.title,
                    subtitle: [item.year, item.platform ?? item.kind.label].filter { !$0.isEmpty }.joined(separator: " · "),
                    summary: item.overview ?? "",
                    prefill: "我在探索里看到《\(item.title)》，想和你聊聊："
                )
            }
        }
        .task(id: hover) {
            guard hover else { return }
            try? await Task.sleep(for: .milliseconds(140))
            guard !Task.isCancelled else { return }
            await store.discovery.anticipate(item, client: store.client)
        }
    }
}

struct ExploreDetailView: View {
    @Environment(CinemaStore.self) private var store
    let preview: ExploreTitle
    @State private var extra: MovieSupplement?
    @State private var isScrolledDeep = false
    private var model: CinemaDiscovery { store.discovery }
    private var item: ExploreTitle {
        var result = model.rated(model.details ?? preview)
        if result.imdbId == preview.imdbId { result.douban = result.douban ?? preview.douban }
        return result
    }

    var body: some View {
        let bgURL = (item.backdrop?.isEmpty == false) ? item.backdrop : item.poster
        let isPosterFallback = (item.backdrop == nil || item.backdrop?.isEmpty == true)
        ZStack(alignment: .topLeading) {
            CinemaBackdropStage(
                urlString: bgURL,
                isPosterFallback: isPosterFallback,
                isDeep: isScrolledDeep
            )

            ScrollView {
                VStack(alignment: .leading, spacing: 26) {
                    // 与 ItemDetailView 统一的全幅宽屏无框排版（零生硬小海报盒拼接）
                    VStack(alignment: .leading, spacing: 13) {
                        Text(item.title)
                            .font(.system(size: 40, weight: .bold))
                            .tracking(-0.9)
                            .foregroundStyle(CinemaTheme.primary)
                            .lineLimit(2)
                            .textSelection(.enabled)
                            .shadow(color: .black.opacity(0.42), radius: 12, y: 2)

                        if let original = item.original, !original.isEmpty, original != item.title {
                            Text(original)
                                .font(.system(size: 13.5, weight: .medium))
                                .foregroundStyle(CinemaTheme.tertiary)
                                .textSelection(.enabled)
                        }

                        CinemaFlowLayout(spacing: 12, lineSpacing: 5) {
                            Text(item.meta)
                                .foregroundStyle(CinemaTheme.secondary)
                            if let count = item.ratingCount, count > 0 {
                                Text("\(count.formatted()) 人评分")
                                    .foregroundStyle(CinemaTheme.tertiary)
                            }
                            DoubanLabel(id: item.imdbId, initial: item.douban, showVotes: true)
                        }
                        .font(.system(size: 13.5, weight: .medium))

                        if let genres = item.genres, !genres.isEmpty {
                            Text(genres.prefix(5).joined(separator: " · "))
                                .font(.system(size: 13.5))
                                .foregroundStyle(CinemaTheme.secondary)
                        }

                        if let people = item.people {
                            let directors = people.filter { $0.role.contains("导演") }
                            if !directors.isEmpty {
                                CinemaFlowLayout(spacing: 10, lineSpacing: 4) {
                                    Text("导演")
                                        .font(.system(size: 13))
                                        .foregroundStyle(CinemaTheme.tertiary)
                                    ForEach(people.indices.filter { people[$0].role.contains("导演") }, id: \.self) { i in
                                        CinemaInlineLinkButton(title: people[i].name) {
                                            model.show(people[i], anime: item.kind == .anime)
                                        }
                                        .disabled(people[i].id == nil)
                                    }
                                }
                            }
                        }

                        if model.loading {
                            HStack(spacing: 8) {
                                ProgressView().controlSize(.small)
                                Text("正在核对片库…").foregroundStyle(CinemaTheme.secondary).font(.system(size: 13))
                            }
                            .padding(.top, 4)
                        } else if let error = model.error {
                            HStack(spacing: 10) {
                                Text(error).lineLimit(2).foregroundStyle(CinemaTheme.secondary)
                                Button("重试") { model.open(preview, client: store.client, fresh: true) }
                                    .font(.system(size: 12.5, weight: .semibold))
                                    .foregroundStyle(Color.black.opacity(0.92))
                                    .padding(.horizontal, 14)
                                    .frame(height: 30)
                                    .background(CinemaTheme.primary, in: Capsule())
                                    .buttonStyle(CinemaTactileButtonStyle())
                            }
                        } else {
                            actions.padding(.top, 6)
                        }
                    }
                    .frame(maxWidth: 740, alignment: .leading)
                    .padding(.top, 28)

                    WorkNotes(item: item, info: item.supplement ?? extra)
                        .frame(maxWidth: 740, alignment: .leading)

                    exploreEpisodeScoreSection(item)
                        .frame(maxWidth: 740, alignment: .leading)
                    if let people = item.people, !people.isEmpty {
                        VStack(alignment: .leading, spacing: 10) {
                            Text(item.kind == .anime ? "制作与声优" : "演职人员")
                                .font(.system(size: 12.5, weight: .semibold))
                                .foregroundStyle(CinemaTheme.tertiary)
                            ScrollView(.horizontal, showsIndicators: false) {
                                HStack(alignment: .top, spacing: 14) {
                                    ForEach(people.indices, id: \.self) { i in
                                        let person = people[i]
                                        Button { model.show(person, anime: item.kind == .anime) } label: {
                                            VStack(spacing: 6) {
                                                Color.clear.frame(width: 68, height: 68).overlay {
                                                    RemoteImage(urlString: person.image, targetPixelSize: CGSize(width: 160, height: 180),
                                                                fallbackSymbol: "person.fill").equatable()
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
                                        .disabled(person.id == nil)
                                        .help(person.name + " · " + person.role)
                                    }
                                }
                            }
                        }
                    }
                }
                .padding(.horizontal, CinemaTheme.gutter)
                .padding(.top, 68)
                .padding(.bottom, 64)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .ignoresSafeArea(edges: .top)
            .onScrollGeometryChange(for: Bool.self) { geo in
                geo.contentOffset.y > 180
            } action: { _, deepNow in
                if isScrolledDeep != deepNow {
                    isScrolledDeep = deepNow
                }
            }
        }
        .overlay(alignment: .top) { topShade(strength: isScrolledDeep ? 1.0 : 0.35) }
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
        .overlay {
            if let person = model.person {
                PersonWall(person: person, path: model.personPath).id(model.personPath)
            }
        }
    }

    private func seasonMenuLabel(_ s: ExploreSeason, withSource: Bool) -> String {
        var parts = ["第 \(s.number) 季"]
        if !s.date.isEmpty { parts.append(String(s.date.prefix(4))) }
        if let avg = s.avgScore, avg > 0 {
            parts.append(withSource ? String(format: "IMDb %.1f", avg) : String(format: "%.1f", avg))
        }
        return parts.joined(separator: " · ")
    }

    @ViewBuilder
    private func exploreEpisodeScoreSection(_ d: ExploreTitle) -> some View {
        let curSeason = model.season
        let seasonRatings = (d.episodeRatings ?? []).filter { $0.season == curSeason || curSeason == 0 }
        let points: [EpisodeScorePoint] = {
            if !seasonRatings.isEmpty {
                return seasonRatings.map { r in
                    EpisodeScorePoint(
                        id: "s\(r.season)e\(r.episode)",
                        episodeNumber: r.episode,
                        title: "",
                        score: r.score,
                        votes: r.votes,
                        comments: nil,
                        isHot: false,
                        isNextUp: false,
                        isPlayed: false
                    )
                }
            }
            if let buzz = d.episodeBuzz, !buzz.isEmpty {
                return buzz.map { b in
                    EpisodeScorePoint(
                        id: "b\(b.episode)",
                        episodeNumber: b.episode,
                        title: "",
                        score: nil,
                        votes: nil,
                        comments: b.comments,
                        isHot: b.hot,
                        isNextUp: false,
                        isPlayed: false
                    )
                }
            }
            return []
        }()
        if !points.isEmpty {
            let label = !seasonRatings.isEmpty
                ? (curSeason > 0 ? "第 \(curSeason) 季单集口碑" : "单集口碑")
                : "Bangumi 单集讨论走势"
            EpisodeScoreStripView(points: points, subtitle: label)
        }
    }

    @ViewBuilder private var actions: some View {
        let d = item
        let n = model.season
        let target = model.key(d, n)
        let waiting = model.pending.contains(target)
        let receipt = model.receipts[target]
        let season = d.seasons?.first(where: { $0.number == n })
        let available = d.targetKind == "movie" ? d.embyId != nil : season?.complete == true
        if let blocked = d.blocked {
            Text(blocked).foregroundStyle(CinemaTheme.secondary)
            HStack(spacing: 10) {
                Button("重新核对") { model.open(preview, client: store.client, fresh: true) }
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundStyle(CinemaTheme.primary)
                    .padding(.horizontal, 14)
                    .frame(height: 32)
                    .cinemaNavGlassCapsule(interactive: true)
                    .buttonStyle(CinemaTactileButtonStyle())
                if let related = d.relatedId, let name = d.relatedTitle {
                    Button("查看《" + name + "》的分季") {
                        model.open(ExploreTitle(kind: .tv, id: related, title: name), client: store.client)
                    }
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundStyle(CinemaTheme.primary)
                    .padding(.horizontal, 14)
                    .frame(height: 32)
                    .cinemaNavGlassCapsule(interactive: true)
                    .buttonStyle(CinemaTactileButtonStyle())
                } else if d.kind == .anime {
                    Button(d.platform == "剧场版" ? "按片名查看电影" : "查看同名作品与分季") {
                        store.openExplore(d.title, kind: d.platform == "剧场版" ? .movie : .tv)
                    }
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundStyle(CinemaTheme.primary)
                    .padding(.horizontal, 14)
                    .frame(height: 32)
                    .cinemaNavGlassCapsule(interactive: true)
                    .buttonStyle(CinemaTactileButtonStyle())
                }
            }
        } else if d.tmdbId != nil {
            if let seasons = d.seasons, !seasons.isEmpty {
                HStack(spacing: 12) {
                    let curSeason = seasons.first(where: { $0.number == model.season }) ?? seasons.first
                    let curLabel = curSeason.map { seasonMenuLabel($0, withSource: false) } ?? "选择季"
                    CinemaPopupMenu {
                        seasons.map { s in
                            CinemaMenuEntry.item(title: seasonMenuLabel(s, withSource: true), checked: model.season == s.number) {
                                model.season = s.number
                            }
                        }
                    } label: {
                        CinemaDropdownLabel(text: curLabel, active: true)
                    }
                    if let season {
                        let count = season.count > 0 ? "共 \(season.count) 集" : "集数待定"
                        Text(count + ((season.existing ?? []).isEmpty ? "" : " · 已收 \(season.existing?.count ?? 0) 集"))
                            .font(.system(size: 13))
                            .foregroundStyle(CinemaTheme.secondary)
                    }
                }
            }
            HStack(spacing: 10) {
                if let id = d.embyId {
                    Button {
                        store.openDetail(itemID: id)
                    } label: {
                        HStack(spacing: 6) {
                            Image(systemName: "play.fill").font(.system(size: 12))
                            Text("打开影库").font(.system(size: 13.5, weight: .semibold))
                        }
                        .foregroundStyle(.white)
                        .padding(.horizontal, 18)
                        .frame(height: 38)
                        .background(available ? CinemaTheme.amber : Color.white.opacity(0.14), in: Capsule())
                    }
                    .buttonStyle(CinemaTactileButtonStyle())
                }
                if store.me?.isOwner == true, !available, d.targetKind == "movie" || season?.canSave == true {
                    Button {
                        Task { await model.perform("save", item: d, number: n, store: store) }
                    } label: {
                        HStack(spacing: 6) {
                            Image(systemName: receipt?.jobId != nil ? "checkmark" : "plus").font(.system(size: 12.5, weight: .semibold))
                            Text(receipt?.jobId != nil ? "已加入任务" : (season == nil ? "一键入库" : "整季入库"))
                                .font(.system(size: 13.5, weight: .semibold))
                        }
                        .foregroundStyle(Color.black.opacity(0.92))
                        .padding(.horizontal, 18)
                        .frame(height: 38)
                        .background(CinemaTheme.primary, in: Capsule())
                    }
                    .buttonStyle(CinemaTactileButtonStyle())
                    .disabled(waiting || receipt?.stop == true)
                }
                if store.me?.isOwner == true, season != nil, !available {
                    Button {
                        Task { await model.perform("follow", item: d, number: n, store: store) }
                    } label: {
                        Text(season?.ongoing == true ? (d.kind == .anime ? "追番" : "追剧") : "同版补集")
                            .font(.system(size: 13.5, weight: .medium))
                            .foregroundStyle(CinemaTheme.primary)
                            .padding(.horizontal, 16)
                            .frame(height: 38)
                            .cinemaNavGlassCapsule(interactive: true)
                    }
                    .buttonStyle(CinemaTactileButtonStyle())
                    .disabled(waiting || receipt?.stop == true)
                }
                if receipt?.jobId != nil || receipt?.status == "unconfirmed" {
                    Button("查看任务") { store.selectSection(.ingest) }
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(CinemaTheme.primary)
                        .padding(.horizontal, 14)
                        .frame(height: 36)
                        .cinemaNavGlassCapsule(interactive: true)
                        .buttonStyle(CinemaTactileButtonStyle())
                }
                if receipt?.status == "unconfirmed" {
                    Button("已核对，重试") { model.clearUnconfirmedReceipt(for: target) }
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(CinemaTheme.amberGlow)
                        .padding(.horizontal, 14)
                        .frame(height: 36)
                        .cinemaNavGlassCapsule(interactive: true)
                        .buttonStyle(CinemaTactileButtonStyle())
                }
            }
            if let info = season?.edition, !info.isEmpty { Text(info).foregroundStyle(CinemaTheme.amberGlow) }
            if waiting {
                Text("正在登记，可继续浏览").foregroundStyle(CinemaTheme.secondary)
            } else if let receipt {
                Text(receipt.message).foregroundStyle(receipt.ok ? CinemaTheme.emerald : CinemaTheme.amberGlow)
            } else if !available && store.me?.isOwner != true {
                Text("本人登录后可追更和入库").foregroundStyle(CinemaTheme.secondary)
            } else if !available {
                Text(season == nil ? "仅收中文字幕 · BD 优先，同源选高画质" :
                        season?.ongoing == true ? "按同组同版中字追更" : "同组同版中字 · 整季优先 BD")
                    .font(.system(size: 12.5)).foregroundStyle(CinemaTheme.secondary)
            } else if d.embyId == nil {
                Text("本季已收齐，等待影库同步").foregroundStyle(CinemaTheme.secondary)
            }
        }
    }
}

struct DoubanLabel: View {
    @Environment(CinemaStore.self) private var store
    let id: String?
    let initial: DoubanRating?
    var showVotes = false

    var body: some View {
        HStack(spacing: 5) {
            if let id, let rating = initial ?? store.discovery.douban[id], rating.imdbId == id, let label = rating.label {
                Text(label).foregroundStyle(CinemaTheme.doubanGreen)
                if showVotes, let votes = rating.votes { Text("\(votes.formatted()) 人评分") }
            }
        }
        .task(id: id) {
            guard let id, initial?.imdbId != id else { return }
            await store.discovery.loadDouban(id, client: store.client)
        }
    }
}

struct PersonWall: View {
    @Environment(CinemaStore.self) private var store
    let person: ExplorePerson
    let path: String
    var onSelectWork: ((ExploreTitle) -> Void)? = nil
    @State private var profile: Filmography?
    @State private var failed = false
    @State private var attempt = 0
    @State private var expanded = false
    private var model: CinemaDiscovery { store.discovery }

    private var works: [ExploreTitle] {
        let cards = (profile?.works ?? []).filter {
            model.workFilter == "全部" || $0.kind.label == model.workFilter || $0.roles?.contains(model.workFilter) == true
        }
        func sortByOptional<T: Comparable>(_ values: [ExploreTitle], ascending: Bool, key: (ExploreTitle) -> T?) -> [ExploreTitle] {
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
        switch model.workSort {
        case "日期降序", "年份":
            return sortByOptional(cards, ascending: false) { let d = ($0.date ?? "").trimmingCharacters(in: .whitespacesAndNewlines); return d.isEmpty ? nil : d }
        case "日期升序":
            return sortByOptional(cards, ascending: true) { let d = ($0.date ?? "").trimmingCharacters(in: .whitespacesAndNewlines); return d.isEmpty ? nil : d }
        case "IMDb 降序", "IMDb":
            return sortByOptional(cards, ascending: false) { let s = model.rated($0).imdbScore; return (s ?? 0) > 0 ? s : nil }
        case "IMDb 升序":
            return sortByOptional(cards, ascending: true) { let s = model.rated($0).imdbScore; return (s ?? 0) > 0 ? s : nil }
        case "豆瓣降序", "豆瓣":
            return sortByOptional(cards, ascending: false) { let s = model.rated($0).douban?.score; return (s ?? 0) > 0 ? s : nil }
        case "豆瓣升序":
            return sortByOptional(cards, ascending: true) { let s = model.rated($0).douban?.score; return (s ?? 0) > 0 ? s : nil }
        default: return cards
        }
    }

    var body: some View {
        @Bindable var discovery = model
        let list = works
        ScrollViewReader { proxy in
            ScrollView {
                VStack(alignment: .leading, spacing: 24) {
                    HStack(alignment: .top, spacing: 26) {
                        Color.clear.frame(width: 142, height: 196).overlay {
                            RemoteImage(urlString: profile?.image.isEmpty == false ? profile?.image : person.image,
                                        targetPixelSize: CGSize(width: 320, height: 440), fallbackSymbol: "person.fill",
                                        highPriority: true).equatable()
                        }.clipShape(RoundedRectangle(cornerRadius: 15))
                        VStack(alignment: .leading, spacing: 12) {
                            Text(profile?.name ?? person.name).font(.system(size: 32, weight: .bold))
                            Text(person.role).foregroundStyle(CinemaTheme.amberGlow)
                            if let bio = profile?.bio, !bio.isEmpty {
                                Text(bio).lineLimit(expanded ? nil : 4).lineSpacing(4).textSelection(.enabled)
                                    .foregroundStyle(CinemaTheme.secondary).fixedSize(horizontal: false, vertical: true)
                                if bio.count > 130 {
                                    CinemaInlineLinkButton(title: expanded ? "收起简介" : "展开简介") {
                                        withAnimation(.easeOut(duration: 0.16)) { expanded.toggle() }
                                    }
                                }
                            }
                        }
                    }
                    if let profile {
                        let filters = ["全部", "电影", "电视剧", "出演", "导演", "主创", "配音", "原作"].filter { key in
                            key == "全部" || profile.works.contains { $0.kind.label == key || $0.roles?.contains(key) == true }
                        }
                        HStack(spacing: 10) {
                            Text("作品  \(list.count)")
                                .font(.system(size: 20, weight: .bold))
                                .monospacedDigit()
                            Spacer()
                            ScrollView(.horizontal, showsIndicators: false) {
                                HStack(spacing: 6) {
                                    ForEach(filters, id: \.self) { key in
                                        let active = (discovery.workFilter == key)
                                        Button {
                                            discovery.workFilter = key
                                        } label: {
                                            Text(key)
                                                .font(.system(size: 12, weight: active ? .semibold : .medium))
                                                .foregroundStyle(active ? CinemaTheme.amberGlow : CinemaTheme.secondary)
                                                .padding(.horizontal, 11)
                                                .frame(height: 28)
                                                .background(active ? CinemaTheme.amber.opacity(0.18) : Color.white.opacity(0.07), in: Capsule())
                                                .overlay(Capsule().strokeBorder(active ? CinemaTheme.amberGlow.opacity(0.45) : .clear, lineWidth: 0.75))
                                                .contentShape(Capsule())
                                        }
                                        .buttonStyle(CinemaTactileButtonStyle())
                                    }
                                }
                            }
                            if !path.contains("/voice/") {
                                personSortControls(discovery: discovery)
                            }
                        }
                        if list.isEmpty { Text("暂无作品记录").foregroundStyle(CinemaTheme.secondary) }
                        let minW = max(116, min(220, round(154 * store.posterScale)))
                        LazyVGrid(columns: [GridItem(.adaptive(minimum: minW, maximum: round(minW * 1.42)), spacing: 18)], spacing: 24) {
                            ForEach(list, id: \.path) { work in
                                ExplorePoster(item: work) {
                                    if let onSelectWork {
                                        onSelectWork(work)
                                    } else {
                                        model.visit(work, client: store.client)
                                    }
                                }.id(work.path)
                            }
                        }
                    } else if failed {
                        Button("未能读取作品，重新加载") { attempt += 1 }
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(.white)
                            .padding(.horizontal, 16)
                            .frame(height: 34)
                            .background(CinemaTheme.amber, in: Capsule())
                            .buttonStyle(CinemaTactileButtonStyle())
                    } else {
                        ProgressView().controlSize(.small)
                    }
                }.frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, CinemaTheme.gutter).padding(.top, 96).padding(.bottom, 60)
            }
            .task(id: attempt) {
                guard let client = store.client else { return }
                failed = false
                do {
                    let data = try await model.profile(path, client: client)
                    try Task.checkCancellation()
                    profile = data
                    if let anchor = model.anchor {
                        await Task.yield()
                        proxy.scrollTo(anchor, anchor: .center)
                    }
                    for i in stride(from: 0, to: data.works.count, by: 8) {
                        try Task.checkCancellation()
                        await model.fillScores(Array(data.works.dropFirst(i).prefix(8)), client: client)
                    }
                } catch { if !Task.isCancelled { failed = true } }
            }
        }.background(CinemaTheme.canvas).ignoresSafeArea(edges: .top)
            .overlay(alignment: .top) { topShade() }
    }

    @ViewBuilder
    private func personSortControls(discovery: CinemaDiscovery) -> some View {
        let sortField: String = {
            if discovery.workSort.hasPrefix("日期") { return "日期" }
            if discovery.workSort.hasPrefix("IMDb") { return "IMDb" }
            if discovery.workSort.hasPrefix("豆瓣") { return "豆瓣" }
            return "推荐"
        }()
        let isAsc = discovery.workSort.hasSuffix("升序")
        CinemaPopupMenu(alignTrailing: true) {
            ["推荐", "日期", "IMDb", "豆瓣"].map { field in
                CinemaMenuEntry.item(title: field, checked: sortField == field) {
                    if field == "推荐" {
                        discovery.workSort = "推荐"
                    } else if field == sortField {
                        let sep = field == "IMDb" ? " " : ""
                        discovery.workSort = "\(field)\(sep)\(isAsc ? "降序" : "升序")"
                    } else {
                        let sep = field == "IMDb" ? " " : ""
                        discovery.workSort = "\(field)\(sep)降序"
                    }
                }
            }
        } label: {
            CinemaDropdownLabel(text: sortField, active: sortField != "推荐")
        }

        if sortField != "推荐" {
            CinemaSortDirectionButton(ascending: isAsc, active: true) {
                let sep = sortField == "IMDb" ? " " : ""
                discovery.workSort = "\(sortField)\(sep)\(isAsc ? "降序" : "升序")"
            }
        }
    }
}

private struct WorkNotes: View {
    let item: ExploreTitle
    let info: MovieSupplement?

    private var facts: [(String, String)] {
        let locale = Locale(identifier: "zh_CN")
        let regions = (item.regions ?? []).compactMap { locale.localizedString(forRegionCode: $0) }
        let duration = item.minutes.map { ($0 > 0 ? String($0) + " 分钟" : "") } ?? ""
        let dates = (info?.pubdate ?? []).joined(separator: "   ·   ")
        let times = (info?.movieDuration ?? []).joined(separator: "   ·   ")
        let countries = (info?.country ?? regions).joined(separator: "、")
        let lang = item.language.flatMap { locale.localizedString(forLanguageCode: $0) } ?? ""
        return [
            (item.kind == .movie ? "上映" : "首播", dates.isEmpty ? item.date ?? "" : dates),
            ("片长", times.isEmpty ? duration : times), ("地区", countries),
            ("语言", info?.language?.joined(separator: "、") ?? lang),
            ("编剧", info?.writer?.joined(separator: "、") ?? "")
        ].filter { !$0.1.isEmpty }
    }

    var body: some View {
        let overview = item.overview ?? ""
        let summary = info?.synopsis ?? ""
        let text = summary.count > overview.count || (!summary.isEmpty && overview.range(of: "[一-龥]", options: .regularExpression) == nil) ? summary : overview
        VStack(alignment: .leading, spacing: 14) {
            if !text.isEmpty {
                Text("剧情简介").font(.system(size: 19, weight: .semibold))
                if let line = item.tagline, !line.isEmpty { Text(line).foregroundStyle(CinemaTheme.amberGlow) }
                Text(text).textSelection(.enabled).lineSpacing(6).font(.system(size: 15))
                    .foregroundStyle(CinemaTheme.primary.opacity(0.88)).fixedSize(horizontal: false, vertical: true)
            }
            Grid(alignment: .leading, horizontalSpacing: 22, verticalSpacing: 9) {
                ForEach(facts, id: \.0) { pair in
                    GridRow(alignment: .firstTextBaseline) {
                        Text(pair.0).foregroundStyle(CinemaTheme.secondary)
                        Text(pair.1).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                    }
                }
            }.font(.system(size: 14))
            HStack(spacing: 18) {
                if let id = info?.subject, id.allSatisfy({ $0.isNumber }),
                   let url = URL(string: "https://movie.douban.com/subject/" + id + "/") {
                    Link("豆瓣  ↗", destination: url)
                }
                if let id = item.imdbId, id.hasPrefix("tt"), let url = URL(string: "https://www.imdb.com/title/" + id + "/") {
                    Link("IMDb  ↗", destination: url)
                }
            }.tint(CinemaTheme.amberGlow)
        }
    }
}
