import SwiftUI

/// 海报墙主视图（1:1 复原原版放映厅 + Swiftfin 交互细节）：
/// - 整页全视口 `CinemaBackdropStage` 氛围剧照铺底（Metal 离屏缓存，滚动零重算）；
/// - 使用 `safeAreaInset(edge: .top)` 留出顶栏 56pt 安全区，内容无硬裁切无缝滑入顶栏下方；
/// - 极简无框文字页签 + 单箭头筛选胶囊 + 「随便看 / 换一批影片」+「恢复默认」+ 单点翻页预取。
struct PosterWallView: View {
    @Environment(CinemaStore.self) private var store
    @Bindable var scrollState: WallScrollState
    @State private var resetScrollToken = 0

    private var isSearchActive: Bool {
        !store.searchText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    private var currentCards: [CinemaCard] {
        if isSearchActive { return store.searchResults }
        switch store.lastLibrarySection {
        case .continueWatching:
            return store.continueItems
        case .library:
            return store.libraryItems
        case .discover, .schedule, .ingest:
            return []
        }
    }

    private var activeLibraryView: CinemaLibraryView? {
        if case let .library(v) = store.lastLibrarySection { return v }
        return nil
    }

    private var usesWideStillCards: Bool {
        !isSearchActive && store.lastLibrarySection == .continueWatching
    }

    private var canUseCollectionWall: Bool {
        store.connected && !(isSearchActive && store.isSearchDirectLink) && !currentCards.isEmpty
    }

    private var hasCollectionFooter: Bool {
        if isSearchActive { return true }
        guard activeLibraryView != nil else { return false }
        return store.isLoadingMore || store.loadMoreError != nil || store.libraryItems.count < store.libraryTotal
    }

    var body: some View {
        ZStack(alignment: .top) {
            // 隔离 heroCard + scrollState 观察：滚屏与悬停全程零触发 PosterWallView.body 重算！
            PosterWallBackdropHost(fallbackCard: currentCards.first, isSearchActive: isSearchActive, scrollState: scrollState)

            if canUseCollectionWall {
                PosterCollectionWall(
                    cards: currentCards,
                    wideMode: usesWideStillCards,
                    showKindLabel: isSearchActive,
                    showHero: !isSearchActive,
                    posterScale: store.posterScale,
                    hasFooter: hasCollectionFooter,
                    resetScrollToken: resetScrollToken,
                    focusedCardID: store.focusedWallCardID,
                    scrollState: scrollState,
                    makeHeroView: {
                        PosterWallHeroHost()
                            .environment(store)
                    },
                    makeStickyHeaderView: {
                        PosterWallStickyHeaderHost(scrollState: scrollState)
                            .environment(store)
                    },
                    makeFooterView: {
                        PosterWallFooterHost()
                            .environment(store)
                    },
                    onOpenDetail: { card in
                        store.openDetail(itemID: card.detailTargetID)
                    },
                    onPlayPrimary: { card in
                        store.playPrimary(card: card)
                    },
                    onPlayDirect: { card, fromStart in
                        Task { await store.playItem(id: card.id, fromStart: fromStart) }
                    },
                    onTogglePlayed: { card in
                        Task { await store.setPlayed(itemID: card.id, played: !card.progress.played) }
                    },
                    onHideContinue: { card in
                        Task { await store.hideFromContinue(itemID: card.id) }
                    },
                    onAskNijika: { card in
                        store.openAskNijika(
                            itemID: card.detailTargetID,
                            title: card.displayTitle,
                            subtitle: card.subtitleLine,
                            summary: card.overview,
                            prefill: "我想和你聊聊《\(card.displayTitle)》："
                        )
                    },
                    onDwell: { card in
                        guard store.nowPlayingTitle == nil, store.detailStack.isEmpty, let client = store.client else { return }
                        CinemaWarmup.shared.prepare(card.id, client: client, fromPoster: true, series: card.type == "Series")
                    },
                    onHoverHero: { card in
                        store.previewHero(card)
                    },
                    onCancelHover: {
                        store.cancelHeroPreview()
                    },
                    onReachBottom: {
                        if let view = activeLibraryView,
                           !isSearchActive,
                           store.libraryItems.count < store.libraryTotal,
                           !store.isLoadingMore,
                           store.loadMoreError == nil {
                            store.startLibraryLoad(view: view, reset: false)
                        }
                    }
                )
                .ignoresSafeArea(edges: .top)
            } else {
                ScrollView {
                    VStack(alignment: .leading, spacing: 0) {
                        Color.clear.frame(height: 12)
                        PosterWallStickyHeaderHost(scrollState: scrollState)
                        VStack(alignment: .leading, spacing: 18) {
                            if isSearchActive && store.isSearchDirectLink {
                                directLinkBanner
                            } else if isSearchActive && store.searchRelated {
                                infoPillBanner(
                                    icon: "sparkle.magnifyingglass",
                                    text: "没找到完全匹配的年份，以下为相近结果"
                                )
                            }
                            contentGrid
                        }
                        .padding(.horizontal, CinemaTheme.gutter)
                        .padding(.top, 14)
                        .padding(.bottom, 64)
                    }
                }
                .safeAreaInset(edge: .top, spacing: 0) {
                    Color.clear.frame(height: 56)
                }
                .ignoresSafeArea(edges: .top)
            }

            // 顶栏 0..58pt 托底幕布（独立叶节点观察 scrollState，不触发 PosterWallView 重算）
            PosterWallTopCurtain(isSearchActive: isSearchActive, scrollState: scrollState)
        }
        .onChange(of: store.lastLibrarySection) { _, _ in
            scrollState.isBackdropDeep = false
            scrollState.scrollProgress = 0
            scrollState.isHeaderPinned = false
            store.focusedWallCardID = nil
            resetScrollToken += 1
        }
        .onChange(of: store.selectedGenre) { _, _ in
            store.focusedWallCardID = nil
            resetScrollToken += 1
        }
        .onChange(of: store.watchedFilter) { _, _ in
            store.focusedWallCardID = nil
            resetScrollToken += 1
        }
        .onChange(of: store.sortOption) { _, _ in
            store.focusedWallCardID = nil
            resetScrollToken += 1
        }
    }

    private var directLinkBanner: some View {
        HStack(spacing: 12) {
            Image(systemName: "link.badge.plus")
                .font(.system(size: 15))
                .foregroundStyle(CinemaTheme.amberGlow)
            VStack(alignment: .leading, spacing: 2) {
                Text("检测到分享链接")
                    .font(.system(size: 13.5, weight: .semibold))
                    .foregroundStyle(CinemaTheme.primary)
                Text("按回车打开入库任务。")
                    .font(.system(size: 12))
                    .foregroundStyle(CinemaTheme.secondary)
            }
            Spacer()
            Button("立即解析") {
                store.submitSearchImmediately()
            }
            .font(.system(size: 12.5, weight: .semibold))
            .foregroundStyle(.white)
            .padding(.horizontal, 14)
            .frame(height: 30)
            .background(CinemaTheme.amber, in: Capsule())
            .buttonStyle(.plain)
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 12)
        .background(Color.white.opacity(0.08), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }

    private func infoPillBanner(icon: String, text: String) -> some View {
        HStack(spacing: 8) {
            Image(systemName: icon)
                .font(.system(size: 12.5))
                .foregroundStyle(CinemaTheme.amberGlow)
            Text(text)
                .font(.system(size: 12.5))
                .foregroundStyle(CinemaTheme.secondary)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 8)
        .background(Color.white.opacity(0.07), in: Capsule())
    }

    // MARK: - 垂直海报墙内容

    @ViewBuilder
    private var contentGrid: some View {
        if !store.connected {
            emptyState(
                icon: "film.stack",
                title: store.disconnectDetail ?? "还没接上影视库",
                subtitle: "请检查片库连接后重试。"
            ) {
                Button("重新连接") { Task { await store.loadHome(preserveLibrary: false) } }
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(.white)
                    .padding(.horizontal, 18)
                    .frame(height: 34)
                    .background(CinemaTheme.amber, in: Capsule())
                    .buttonStyle(.plain)
            }
        } else if isSearchActive && store.isSearchDirectLink {
            EmptyView()
        } else if isSearchActive, let serr = store.searchError, store.searchResults.isEmpty {
            emptyState(icon: "exclamationmark.triangle", title: "暂时搜不了片库", subtitle: serr) {
                Button("重试搜索") { store.retrySearch() }
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(.white)
                    .padding(.horizontal, 18)
                    .frame(height: 34)
                    .background(CinemaTheme.amber, in: Capsule())
                    .buttonStyle(.plain)
            }
        } else if (store.isLoadingHome || store.isLoadingLibrary || store.isSearching) && currentCards.isEmpty {
            CinemaSkeletonGrid(wide: usesWideStillCards)
                .padding(.top, 4)
        } else if let err = store.homeError, currentCards.isEmpty {
            emptyState(icon: "exclamationmark.triangle", title: "暂时读不到片库", subtitle: err) {
                Button("重新加载") { Task { await store.loadHome(preserveLibrary: false) } }
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(.white)
                    .padding(.horizontal, 18)
                    .frame(height: 34)
                    .background(CinemaTheme.amber, in: Capsule())
                    .buttonStyle(.plain)
            }
        } else if currentCards.isEmpty {
            if isSearchActive {
                emptyState(
                    icon: "magnifyingglass",
                    title: "片库里没搜到「\(store.searchText)」",
                    subtitle: "在探索里查看作品、演职员和入库状态。"
                ) {
                    Button("去探索看看") {
                        store.openExplore(store.searchText)
                    }
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(.white)
                    .padding(.horizontal, 18)
                    .frame(height: 34)
                    .background(CinemaTheme.amber, in: Capsule())
                    .buttonStyle(.plain)
                }
            } else if activeLibraryView != nil && store.hasActiveLibraryFilters {
                let allWatchedOnly = (store.watchedFilter == .unplayed && store.selectedGenre.isEmpty)
                emptyState(
                    icon: allWatchedOnly ? "checkmark.seal" : "line.3.horizontal.decrease.circle",
                    title: allWatchedOnly ? "这一栏都看完啦" : "当前筛选下没有匹配的影片",
                    subtitle: allWatchedOnly ? "可以切回「全部」重温，或换别的片库看看。" : "试试放宽类型或状态筛选，或一键恢复默认。"
                ) {
                    Button("恢复默认筛选") {
                        store.resetLibraryFilters()
                    }
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(CinemaTheme.primary)
                    .padding(.horizontal, 18)
                    .frame(height: 34)
                    .cinemaNavGlassCapsule(interactive: true)
                    .buttonStyle(.plain)
                }
            } else {
                emptyState(icon: "sparkles.tv", title: "这里还没有片子", subtitle: "切换上方片库分类，或去探索看看。")
            }
        }
    }

    private func emptyState<Actions: View>(
        icon: String,
        title: String,
        subtitle: String,
        @ViewBuilder actions: () -> Actions = { EmptyView() }
    ) -> some View {
        VStack(spacing: 12) {
            Image(systemName: icon)
                .font(.system(size: 32, weight: .light))
                .foregroundStyle(CinemaTheme.tertiary)
            Text(title)
                .font(.system(size: 17, weight: .semibold))
                .foregroundStyle(CinemaTheme.primary)
            Text(subtitle)
                .font(.system(size: 13.5))
                .foregroundStyle(CinemaTheme.secondary)
                .multilineTextAlignment(.center)
                .frame(maxWidth: 420)
            actions().padding(.top, 6)
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 90)
    }
}

// MARK: - 零 GeometryReader 轻量进度条

struct CinemaProgressBar: View {
    let percent: Double
    var height: CGFloat = 3

    private var clamped: CGFloat {
        CGFloat(min(1, max(0, percent / 100.0)))
    }

    var body: some View {
        ZStack(alignment: .leading) {
            Capsule().fill(Color.white.opacity(0.28))
            Capsule()
                .fill(CinemaTheme.amberGlow)
                .scaleEffect(x: clamped, y: 1, anchor: .leading)
        }
        .frame(height: height)
    }
}

// MARK: - 独立观察叶节点（隔离 heroCard / scrollState / footer 变动，滚屏期 PosterWallView 与 updateNSView 零重算）

private struct PosterWallTopCurtain: View {
    let isSearchActive: Bool
    let scrollState: WallScrollState

    var body: some View {
        let pinned = isSearchActive || scrollState.isHeaderPinned
        Group {
            if pinned {
                CinemaTheme.canvas
                    .frame(height: 58)
            } else {
                LinearGradient(
                    stops: [
                        .init(color: CinemaTheme.canvas.opacity(0.54), location: 0.0),
                        .init(color: CinemaTheme.canvas.opacity(0.0), location: 1.0),
                    ],
                    startPoint: .top,
                    endPoint: .bottom
                )
                .frame(height: 76)
            }
        }
        .ignoresSafeArea(edges: .top)
        .allowsHitTesting(false)
    }
}

private struct PosterWallBackdropHost: View {
    @Environment(CinemaStore.self) private var store
    let fallbackCard: CinemaCard?
    let isSearchActive: Bool
    let scrollState: WallScrollState

    var body: some View {
        let card = store.heroCard ?? fallbackCard
        let url: String? = {
            guard let card else { return nil }
            if let bd = card.backdrop, !bd.isEmpty { return bd }
            if let st = card.still, !st.isEmpty { return st }
            if let ps = card.poster, !ps.isEmpty { return ps }
            return nil
        }()
        let isPoster = (card?.backdrop?.isEmpty != false && card?.still?.isEmpty != false && card?.poster?.isEmpty == false)
        CinemaBackdropStage(
            urlString: url,
            isPosterFallback: isPoster,
            isDeep: isSearchActive || scrollState.isBackdropDeep
        )
    }
}

private struct PosterWallHeroHost: View {
    @Environment(CinemaStore.self) private var store

    var body: some View {
        let fallback: CinemaCard? = {
            switch store.lastLibrarySection {
            case .continueWatching: return store.continueItems.first
            case .library: return store.libraryItems.first
            case .discover, .schedule, .ingest: return nil
            }
        }()
        if let hero = store.heroCard ?? fallback {
            HeroBackdropView(card: hero)
                .id(hero.id)
        }
    }
}

private struct PosterWallStickyHeaderHost: View {
    @Environment(CinemaStore.self) private var store
    let scrollState: WallScrollState

    private var isSearchActive: Bool {
        !store.searchText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    private var activeLibraryView: CinemaLibraryView? {
        if case let .library(v) = store.lastLibrarySection { return v }
        return nil
    }

    var body: some View {
        let showCurtain = isSearchActive || scrollState.isHeaderPinned
        HStack(spacing: 12) {
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 6) {
                    tabBtn(
                        title: "继续观看",
                        count: store.continueItems.count,
                        selected: !isSearchActive && store.lastLibrarySection == .continueWatching
                    ) {
                        store.selectSection(.continueWatching)
                    }
                    ForEach(store.views) { view in
                        tabBtn(
                            title: view.name,
                            count: nil,
                            selected: !isSearchActive && store.lastLibrarySection == .library(view)
                        ) {
                            store.selectSection(.library(view))
                        }
                    }
                }
                .padding(.vertical, 2)
            }

            Spacer(minLength: 10)

            if isSearchActive {
                searchControls
            } else if activeLibraryView != nil {
                libraryControls
            }
        }
        .padding(.horizontal, CinemaTheme.gutter)
        .padding(.top, 8)
        .padding(.bottom, 12)
        .background {
            if showCurtain {
                LinearGradient(
                    stops: [
                        .init(color: CinemaTheme.canvas, location: 0.0),
                        .init(color: CinemaTheme.canvas, location: 0.64),
                        .init(color: CinemaTheme.canvas.opacity(0.62), location: 0.84),
                        .init(color: CinemaTheme.canvas.opacity(0.0), location: 1.0),
                    ],
                    startPoint: .top,
                    endPoint: .bottom
                )
                .padding(.bottom, -24)
                .allowsHitTesting(false)
            }
        }
    }

    private func tabBtn(title: String, count: Int?, selected: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 5) {
                Text(verbatim: title)
                    .font(.system(size: 14.5, weight: selected ? .bold : .medium))
                if let count, count > 0 {
                    Text(verbatim: "\(count)")
                        .font(.system(size: 11, weight: .semibold, design: .monospaced))
                        .foregroundStyle(selected ? CinemaTheme.primary.opacity(0.75) : CinemaTheme.tertiary)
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
            .contentShape(Capsule())
        }
        .buttonStyle(CinemaTactileButtonStyle())
    }

    private var searchControls: some View {
        HStack(spacing: 10) {
            if store.isSearchDirectLink {
                Button {
                    store.submitSearchImmediately()
                } label: {
                    HStack(spacing: 5) {
                        Image(systemName: "arrow.down.circle.fill")
                        Text("打开入库任务")
                    }
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(.white)
                    .padding(.horizontal, 12)
                    .frame(height: 28)
                    .background(CinemaTheme.amber, in: Capsule())
                    .contentShape(Capsule())
                }
                .buttonStyle(CinemaTactileButtonStyle())
            } else {
                Text(verbatim: store.isSearching ? "搜索中…" : "共 \(store.searchResults.count) 条结果")
                    .font(.system(size: 12.5, design: .monospaced))
                    .foregroundStyle(CinemaTheme.secondary)
                Button("去探索看看") {
                    store.openExplore(store.searchText)
                }
                .font(.system(size: 12.5, weight: .medium))
                .foregroundStyle(CinemaTheme.amberGlow)
                .buttonStyle(CinemaTactileButtonStyle())
            }
        }
    }

    private var libraryControls: some View {
        HStack(spacing: 8) {
            if store.sortOption == .random {
                Button {
                    store.reshuffleRandom()
                } label: {
                    HStack(spacing: 5) {
                        Image(systemName: "shuffle").font(.system(size: 11, weight: .semibold))
                        Text(store.isReshuffling ? "换批中…" : "换一批影片")
                            .font(.system(size: 12, weight: .semibold))
                    }
                    .foregroundStyle(.white)
                    .padding(.horizontal, 12)
                    .frame(height: 28)
                    .background(CinemaTheme.amber.opacity(0.92), in: Capsule())
                    .contentShape(Capsule())
                }
                .buttonStyle(CinemaTactileButtonStyle())
                .disabled(store.isReshuffling)
            }

            if !store.libraryGenres.isEmpty {
                CinemaPopupMenu {
                    var entries: [CinemaMenuEntry] = [
                        .item(title: "全部类型", checked: store.selectedGenre.isEmpty) { store.updateLibraryFilter(genre: "") },
                        .divider,
                    ]
                    entries += store.libraryGenres.map { g in
                        CinemaMenuEntry.item(title: g, checked: store.selectedGenre == g) {
                            store.updateLibraryFilter(genre: g)
                        }
                    }
                    return entries
                } label: {
                    chipLabel(store.selectedGenre.isEmpty ? "类型" : store.selectedGenre, active: !store.selectedGenre.isEmpty)
                }
            }

            CinemaPopupMenu {
                CinemaWatchedFilter.allCases.map { f in
                    CinemaMenuEntry.item(title: f.label, checked: store.watchedFilter == f) {
                        store.updateLibraryFilter(watched: f)
                    }
                }
            } label: {
                chipLabel(store.watchedFilter == .all ? "状态" : store.watchedFilter.label, active: store.watchedFilter != .all)
            }

            CinemaPopupMenu(alignTrailing: true) {
                CinemaSortField.allCases.map { field in
                    CinemaMenuEntry.item(title: field.label, checked: store.sortOption.field == field) {
                        if field == .random && store.sortOption == .random {
                            store.reshuffleRandom()
                        } else if field == store.sortOption.field, field.supportsDirection {
                            store.updateLibraryFilter(sort: store.sortOption.toggledDirection())
                        } else {
                            store.updateLibraryFilter(sort: .forField(field))
                        }
                    }
                }
            } label: {
                chipLabel(store.sortOption.field.label, active: store.sortOption != .added)
            }

            if store.sortOption.supportsDirection {
                CinemaSortDirectionButton(
                    ascending: store.sortOption.isAscending,
                    active: store.sortOption != .added
                ) {
                    store.updateLibraryFilter(sort: store.sortOption.toggledDirection())
                }
            } else if store.sortOption == .random {
                Button {
                    store.reshuffleRandom()
                } label: {
                    Image(systemName: "shuffle")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(CinemaTheme.amberGlow)
                        .frame(width: 30, height: 30)
                        .background(CinemaTheme.amber.opacity(0.16), in: Capsule())
                        .overlay(Capsule().strokeBorder(CinemaTheme.amberGlow.opacity(0.45), lineWidth: 0.75))
                }
                .buttonStyle(CinemaTactileButtonStyle())
                .help("换一批随机影片")
            }

            if store.hasActiveLibraryFilters {
                Button("恢复默认") {
                    store.resetLibraryFilters()
                }
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(CinemaTheme.secondary)
                .padding(.horizontal, 8)
                .frame(height: 28)
                .buttonStyle(CinemaTactileButtonStyle())
            }

            if store.libraryTotal > 0 {
                Text(verbatim: "\(store.libraryTotal)")
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(CinemaTheme.tertiary)
                    .padding(.leading, 2)
            }
        }
    }

    private func chipLabel(_ text: String, active: Bool) -> some View {
        CinemaDropdownLabel(text: text, active: active)
    }
}

private struct PosterWallFooterHost: View {
    @Environment(CinemaStore.self) private var store

    private var isSearchActive: Bool {
        !store.searchText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    private var activeLibraryView: CinemaLibraryView? {
        if case let .library(v) = store.lastLibrarySection { return v }
        return nil
    }

    var body: some View {
        if let view = activeLibraryView, !isSearchActive {
            Group {
                if store.isLoadingMore {
                    HStack {
                        Spacer()
                        Text("加载更多影片…").font(.caption).foregroundStyle(CinemaTheme.secondary).padding(.vertical, 16)
                        Spacer()
                    }
                } else if let err = store.loadMoreError {
                    HStack(spacing: 12) {
                        Spacer()
                        Text(verbatim: err)
                            .font(.system(size: 12.5))
                            .foregroundStyle(CinemaTheme.secondary)
                        Button("重试") {
                            store.startLibraryLoad(view: view, reset: false)
                        }
                        .font(.system(size: 12.5, weight: .semibold))
                        .foregroundStyle(CinemaTheme.primary)
                        .padding(.horizontal, 14)
                        .frame(height: 30)
                        .cinemaNavGlassCapsule(interactive: true)
                        .buttonStyle(CinemaTactileButtonStyle())
                        Spacer()
                    }
                    .padding(.vertical, 14)
                } else if store.libraryItems.count < store.libraryTotal {
                    HStack {
                        Spacer()
                        Button("加载更多（已显示 \(store.libraryItems.count) / \(store.libraryTotal)）") {
                            store.startLibraryLoad(view: view, reset: false)
                        }
                        .font(.system(size: 12.5, weight: .medium))
                        .foregroundStyle(CinemaTheme.secondary)
                        .padding(.horizontal, 16)
                        .frame(height: 32)
                        .cinemaNavGlassCapsule(interactive: true)
                        .buttonStyle(CinemaTactileButtonStyle())
                        Spacer()
                    }
                    .padding(.vertical, 12)
                }
            }
            .padding(.horizontal, CinemaTheme.gutter)
        } else if isSearchActive {
            HStack {
                Button {
                    store.openExplore(store.searchText)
                } label: {
                    Text("没找到想看的？去探索看看 →")
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(CinemaTheme.secondary)
                        .underline(color: CinemaTheme.primary.opacity(0.28))
                }
                .buttonStyle(CinemaTactileButtonStyle())
                Spacer()
            }
            .padding(.horizontal, CinemaTheme.gutter)
        }
    }
}
