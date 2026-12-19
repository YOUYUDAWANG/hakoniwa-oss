import SwiftUI

struct CinemaIOSLibraryView: View {
    @Environment(CinemaStore.self) private var store
    let onOpenIngest: () -> Void
    @State private var detailItemID: String?
    @State private var searchDraft = ""
    @State private var showSearch = false
    @State private var videoCacheLabel: String?

    private var isLibraryTabActive: Bool {
        switch store.activeSection {
        case .continueWatching, .library: return true
        case .discover, .schedule, .ingest: return false
        }
    }

    private var isSearchActive: Bool {
        !store.searchText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    private var activeLibraryView: CinemaLibraryView? {
        if case let .library(v) = store.lastLibrarySection { return v }
        return nil
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 20) {
                    if showSearch || isSearchActive {
                        searchBar
                    }

                    if isSearchActive {
                        searchSection
                    } else if !store.connected {
                        disconnectedView
                    } else {
                        if let hero = store.preferredHeroCard() {
                            heroCard(hero)
                        }

                        sectionSwitcher

                        if store.lastLibrarySection == .continueWatching {
                            continueSection
                        } else if let view = activeLibraryView {
                            libraryGridSection(view)
                        }
                    }
                }
                .padding(.top, (showSearch || isSearchActive || !store.connected) ? 62 : 0)
                .padding(.bottom, 36)
            }
            .ignoresSafeArea(edges: .top)
            .background(CinemaIOSTheme.canvas)
            .refreshable {
                await store.refreshCurrentView()
            }
            .navigationTitle("")
            .navigationBarTitleDisplayMode(.inline)
            .toolbarBackground(.hidden, for: .navigationBar)
            .toolbar {
                ToolbarItemGroup(placement: .topBarTrailing) {
                    Button {
                        withAnimation(.snappy(duration: 0.2)) {
                            showSearch.toggle()
                            if !showSearch {
                                searchDraft = ""
                                store.scheduleSearch("")
                            }
                        }
                    } label: {
                        Image(systemName: showSearch ? "xmark" : "magnifyingglass")
                    }

                    Button {
                        onOpenIngest()
                    } label: {
                        Image(systemName: "tray.and.arrow.down")
                    }
                    .accessibilityLabel("找片与入库")

                    Menu {
                        if let name = store.me?.name, !name.isEmpty {
                            Text("已登录：\(name)")
                        }
                        Button {
                            store.openAskNijika(itemID: "", title: "影厅")
                        } label: {
                            Label("问虹夏", systemImage: "bubble.left")
                        }
                        Button {
                            Task { await store.triggerIngest(refreshOnly: true) }
                        } label: {
                            Label("刷新片库", systemImage: "arrow.clockwise")
                        }
                        Button {
                            Task {
                                let before = await CinemaDiskCache.shared.currentBytesAsync()
                                await CinemaDiskCache.shared.clearAsync()
                                videoCacheLabel = CinemaPlaybackPolicy.formatCacheBytes(0)
                                let freed = before > 0 ? "（已释放 \(CinemaPlaybackPolicy.formatCacheBytes(before))）" : ""
                                store.showToast("已清空本地视频缓存\(freed)")
                            }
                        } label: {
                            Label(
                                videoCacheLabel.map { "清空视频缓存（\($0)）" } ?? "清空本地视频缓存",
                                systemImage: "trash"
                            )
                        }
                        Divider()
                        Button(role: .destructive) {
                            store.signOut()
                        } label: {
                            Label("退出登录", systemImage: "rectangle.portrait.and.arrow.right")
                        }
                    } label: {
                        Image(systemName: "person.crop.circle")
                    }
                }
            }
            .navigationDestination(item: $detailItemID) { itemID in
                CinemaIOSDetailView(itemID: itemID)
            }
            .onChange(of: store.detailStack.last) { _, next in
                if next == nil {
                    detailItemID = nil
                } else if isLibraryTabActive, next != detailItemID {
                    detailItemID = next
                }
            }
            .onChange(of: detailItemID) { oldVal, newVal in
                if newVal == nil, let oldVal, store.detailStack.last == oldVal {
                    store.popDetail()
                }
            }
            .task {
                let bytes = await CinemaDiskCache.shared.currentBytesAsync()
                videoCacheLabel = CinemaPlaybackPolicy.formatCacheBytes(bytes)
            }
        }
    }

    private var searchBar: some View {
        HStack(spacing: 8) {
            Image(systemName: store.isSearchDirectLink ? "link" : "magnifyingglass")
                .foregroundStyle(store.isSearchDirectLink ? CinemaIOSTheme.amberGlow : CinemaIOSTheme.secondary)
            TextField("搜片库，或粘贴磁力 / 115 链接…", text: $searchDraft)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .submitLabel(.search)
                .onChange(of: searchDraft) { _, val in
                    store.scheduleSearch(val)
                }
                .onSubmit {
                    store.submitSearchImmediately()
                }
            if !searchDraft.isEmpty {
                Button {
                    searchDraft = ""
                    store.scheduleSearch("")
                } label: {
                    Image(systemName: "xmark.circle.fill")
                        .foregroundStyle(CinemaIOSTheme.tertiary)
                }
            }
        }
        .padding(.horizontal, 14)
        .frame(height: 42)
        .cinemaGlassCapsule()
        .padding(.horizontal, CinemaIOSTheme.gutter)
        .padding(.top, 8)
    }

    private func heroCard(_ card: CinemaCard) -> some View {
        ZStack(alignment: .bottomLeading) {
            Color.clear
                .frame(height: 360)
                .overlay {
                    CinemaIOSRemoteImage(
                        urlString: card.backdrop ?? card.still ?? card.poster,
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

            VStack(alignment: .leading, spacing: 10) {
                CinemaIOSLogoOrTitle(logoURL: card.logo, title: card.displayTitle, maxHeight: 56, fontSize: 28)

                HStack(spacing: 8) {
                    if let ep = card.episodeCode {
                        Text(ep)
                            .font(.system(size: 12, weight: .semibold, design: .monospaced))
                            .foregroundStyle(CinemaIOSTheme.primary)
                    }
                    if let score = card.displayScore {
                        Text(score)
                            .font(.system(size: 12, weight: .semibold, design: .monospaced))
                            .foregroundStyle(CinemaIOSTheme.primary.opacity(0.88))
                    }
                    if let year = card.year {
                        Text(String(year))
                            .font(.system(size: 12, design: .monospaced))
                            .foregroundStyle(CinemaIOSTheme.secondary)
                    }
                    if let rem = card.remainText {
                        Text("· \(rem)")
                            .font(.system(size: 12))
                            .foregroundStyle(CinemaIOSTheme.secondary)
                    }
                }

                HStack(spacing: 10) {
                    Button {
                        if card.type == "Series" {
                            store.playPrimary(card: card)
                        } else {
                            Task { await store.playItem(id: card.id) }
                        }
                    } label: {
                        Label(card.progress.percent > 1 ? "继续播放" : "立即播放", systemImage: "play.fill")
                            .font(.system(size: 14, weight: .semibold))
                            .foregroundStyle(.white)
                            .padding(.horizontal, 18)
                            .frame(height: 38)
                            .background(CinemaIOSTheme.amber, in: Capsule())
                    }

                    Button {
                        openDetail(card.detailTargetID)
                    } label: {
                        Label("详情", systemImage: "info.circle")
                            .font(.system(size: 14, weight: .medium))
                            .foregroundStyle(CinemaIOSTheme.primary)
                            .padding(.horizontal, 16)
                            .frame(height: 38)
                            .cinemaGlassCapsule(interactive: true)
                    }
                }
            }
            .padding(.horizontal, CinemaIOSTheme.gutter)
            .padding(.bottom, 16)
        }
    }

    private var sectionSwitcher: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                sectionPill("继续观看", active: store.lastLibrarySection == .continueWatching) {
                    store.selectSection(.continueWatching)
                }
                ForEach(store.views) { view in
                    let active: Bool = {
                        if case let .library(cur) = store.lastLibrarySection { return cur.id == view.id }
                        return false
                    }()
                    sectionPill(view.name, active: active) {
                        store.selectSection(.library(view))
                    }
                }
            }
            .padding(.horizontal, CinemaIOSTheme.gutter)
        }
    }

    private func sectionPill(_ title: String, active: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: 13.5, weight: active ? .semibold : .medium))
                .foregroundStyle(active ? .black : CinemaIOSTheme.secondary)
                .padding(.horizontal, 14)
                .frame(height: 34)
                .background(active ? Color.white : Color.white.opacity(0.08), in: Capsule())
        }
    }

    @ViewBuilder
    private var continueSection: some View {
        if store.isLoadingHome && store.continueItems.isEmpty {
            CinemaIOSSkeletonGrid(minWidth: 164, aspect: 16.0 / 9.0)
                .padding(.horizontal, CinemaIOSTheme.gutter)
        } else if store.continueItems.isEmpty {
            ContentUnavailableView("暂无正在观看", systemImage: "play.rectangle",
                                   description: Text("切换上方片库分类，或去探索挑一部新片。"))
                .padding(.top, 40)
        } else {
            let cols = [GridItem(.adaptive(minimum: 164, maximum: 280), spacing: 12)]
            LazyVGrid(columns: cols, spacing: 16) {
                ForEach(store.continueItems) { card in
                    continueCard(card)
                }
            }
            .padding(.horizontal, CinemaIOSTheme.gutter)
        }
    }

    private func continueCard(_ card: CinemaCard) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Button {
                Task { await store.playItem(id: card.id) }
            } label: {
                ZStack(alignment: .bottomLeading) {
                    Color.clear
                        .aspectRatio(16.0 / 9.0, contentMode: .fit)
                        .overlay {
                            CinemaIOSRemoteImage(
                                urlString: card.still ?? card.backdrop ?? card.poster,
                                fallbackSymbol: "play.rectangle",
                                targetPixelSize: CGSize(width: 520, height: 292)
                            )
                        }
                        .clipShape(RoundedRectangle(cornerRadius: 11, style: .continuous))
                        .overlay(
                            LinearGradient(colors: [.clear, .black.opacity(0.65)], startPoint: .center, endPoint: .bottom)
                                .clipShape(RoundedRectangle(cornerRadius: 11, style: .continuous))
                        )

                    VStack(alignment: .leading, spacing: 4) {
                        if let rem = card.remainText {
                            Text(rem)
                                .font(.system(size: 10.5, weight: .semibold, design: .monospaced))
                                .foregroundStyle(.white)
                                .padding(.horizontal, 6)
                                .padding(.vertical, 2)
                                .background(.black.opacity(0.65), in: Capsule())
                        }
                        if card.progress.percent > 0 {
                            CinemaIOSProgressBar(percent: card.progress.percent, height: 3)
                        }
                    }
                    .padding(8)
                }
            }
            .buttonStyle(.plain)

            Button {
                openDetail(card.detailTargetID)
            } label: {
                VStack(alignment: .leading, spacing: 2) {
                    Text(card.displayTitle)
                        .font(.system(size: 13.5, weight: .semibold))
                        .foregroundStyle(CinemaIOSTheme.primary)
                        .lineLimit(1)
                    Text(card.subtitleLine)
                        .font(.system(size: 11.5))
                        .foregroundStyle(CinemaIOSTheme.secondary)
                        .lineLimit(1)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .buttonStyle(.plain)
        }
        .contextMenu {
            Button("继续播放") { Task { await store.playItem(id: card.id) } }
            Button("从头播放") { Task { await store.playItem(id: card.id, fromStart: true) } }
            Button("查看详情") { openDetail(card.detailTargetID) }
            Divider()
            Button(card.progress.played ? "标为未看" : "标为已看") {
                Task { await store.setPlayed(itemID: card.id, played: !card.progress.played) }
            }
            Button("从继续观看移出", role: .destructive) {
                Task { await store.hideFromContinue(itemID: card.id) }
            }
        }
    }

    private func libraryGridSection(_ view: CinemaLibraryView) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            // 筛选胶囊行
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 8) {
                    Menu {
                        ForEach(CinemaSortField.allCases) { field in
                            Button {
                                if field == .random && store.sortOption == .random {
                                    store.reshuffleRandom()
                                } else {
                                    store.updateLibraryFilter(sort: .forField(field))
                                }
                            } label: {
                                Label(field.label, systemImage: store.sortOption.field == field ? "checkmark" : "")
                            }
                        }
                    } label: {
                        filterChip(store.sortOption.field.label, icon: "line.3.horizontal.decrease", active: store.sortOption != .added)
                    }

                    if store.sortOption.supportsDirection {
                        Button {
                            store.updateLibraryFilter(sort: store.sortOption.toggledDirection())
                        } label: {
                            filterChip(
                                store.sortOption.isAscending ? "升序" : "降序",
                                icon: store.sortOption.isAscending ? "arrow.up" : "arrow.down",
                                active: store.sortOption != .added
                            )
                        }
                    }

                    Menu {
                        ForEach(CinemaWatchedFilter.allCases) { wf in
                            Button(wf.label) { store.updateLibraryFilter(watched: wf) }
                        }
                    } label: {
                        filterChip(store.watchedFilter == .all ? "状态" : store.watchedFilter.label, icon: "eye", active: store.watchedFilter != .all)
                    }

                    if !store.libraryGenres.isEmpty {
                        Menu {
                            Button("全部类型") { store.updateLibraryFilter(genre: "") }
                            Divider()
                            ForEach(store.libraryGenres, id: \.self) { g in
                                Button(g) { store.updateLibraryFilter(genre: g) }
                            }
                        } label: {
                            filterChip(store.selectedGenre.isEmpty ? "类型" : store.selectedGenre, icon: "tag", active: !store.selectedGenre.isEmpty)
                        }
                    }

                    if store.sortOption == .random {
                        Button {
                            store.reshuffleRandom()
                        } label: {
                            filterChip(store.isReshuffling ? "换批中…" : "换一批", icon: "shuffle", active: true)
                        }
                    }

                    if store.hasActiveLibraryFilters {
                        Button("重置") { store.resetLibraryFilters() }
                            .font(.system(size: 12.5, weight: .medium))
                            .foregroundStyle(CinemaIOSTheme.amberGlow)
                            .padding(.horizontal, 6)
                    }
                }
                .padding(.horizontal, CinemaIOSTheme.gutter)
            }

            if store.isLoadingLibrary && store.libraryItems.isEmpty {
                CinemaIOSSkeletonGrid()
                    .padding(.horizontal, CinemaIOSTheme.gutter)
            } else if store.libraryItems.isEmpty {
                ContentUnavailableView("当前筛选下没有影片", systemImage: "film",
                                       description: Text("试试切换筛选条件或重置。"))
                    .padding(.top, 36)
            } else {
                let cols = [GridItem(.adaptive(minimum: 108, maximum: 168), spacing: 11)]
                LazyVGrid(columns: cols, spacing: 18) {
                    ForEach(store.libraryItems) { card in
                        posterCard(card)
                            .onAppear {
                                if card.id == store.libraryItems.suffix(6).first?.id,
                                   store.libraryItems.count < store.libraryTotal,
                                   !store.isLoadingMore {
                                    store.startLibraryLoad(view: view, reset: false)
                                }
                            }
                    }
                }
                .padding(.horizontal, CinemaIOSTheme.gutter)

                if store.isLoadingMore {
                    ProgressView()
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 16)
                }
            }
        }
    }

    private func filterChip(_ title: String, icon: String, active: Bool) -> some View {
        HStack(spacing: 4) {
            Image(systemName: icon).font(.system(size: 11))
            Text(title).font(.system(size: 12.5, weight: active ? .semibold : .medium))
        }
        .foregroundStyle(active ? Color.black.opacity(0.92) : CinemaIOSTheme.secondary)
        .padding(.horizontal, 11)
        .frame(height: 30)
        .background(active ? CinemaIOSTheme.primary : Color.white.opacity(0.07), in: Capsule())
    }

    private func posterCard(_ card: CinemaCard) -> some View {
        let primaryScore = card.displayScore
        let doubanLabel = (primaryScore?.contains("豆瓣") != true) ? card.douban?.label : nil
        let showProgress = card.progress.percent > 1 && !card.progress.played
        let metaLine: String = {
            var parts: [String] = []
            if let year = card.year { parts.append(String(year)) }
            if parts.isEmpty, !card.genres.isEmpty { parts.append(card.genres.prefix(2).joined(separator: " / ")) }
            return parts.joined(separator: " · ")
        }()
        return Button {
            openDetail(card.detailTargetID)
        } label: {
            VStack(alignment: .leading, spacing: 6) {
                ZStack(alignment: .bottomLeading) {
                    Color.clear
                        .aspectRatio(2.0 / 3.0, contentMode: .fit)
                        .overlay {
                            CinemaIOSRemoteImage(
                                urlString: card.poster ?? card.still ?? card.backdrop,
                                targetPixelSize: CGSize(width: 360, height: 540)
                            )
                        }
                        .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
                        .overlay(
                            RoundedRectangle(cornerRadius: 10, style: .continuous)
                                .strokeBorder(Color.white.opacity(0.08), lineWidth: 0.5)
                        )

                    if primaryScore != nil || doubanLabel != nil {
                        cinemaIOSRatingPillText(primary: primaryScore, douban: doubanLabel)
                            .font(.system(size: 10, weight: .semibold))
                            .monospacedDigit()
                            .lineLimit(1)
                            .padding(.horizontal, 6.5)
                            .padding(.vertical, 3)
                            .background(Color.black.opacity(0.76), in: Capsule())
                            .padding(.leading, 6)
                            .padding(.trailing, 6)
                            .padding(.bottom, showProgress ? 14 : 6)
                    }

                    if showProgress {
                        CinemaIOSProgressBar(percent: card.progress.percent, height: 3)
                            .padding(6)
                    }
                }
                .overlay(alignment: .topTrailing) {
                    if let unplayed = card.unplayed, unplayed > 0 {
                        Text("\(unplayed)")
                            .font(.system(size: 10, weight: .semibold, design: .monospaced))
                            .foregroundStyle(CinemaIOSTheme.primary.opacity(0.94))
                            .padding(.horizontal, 6.5)
                            .padding(.vertical, 2)
                            .background(CinemaIOSTheme.canvas.opacity(0.68), in: Capsule())
                            .overlay(Capsule().strokeBorder(Color.white.opacity(0.16), lineWidth: 0.5))
                            .padding(6)
                    } else if card.progress.played {
                        Image(systemName: "checkmark")
                            .font(.system(size: 9.5, weight: .bold))
                            .foregroundStyle(CinemaIOSTheme.primary.opacity(0.78))
                            .frame(width: 19, height: 19)
                            .background(CinemaIOSTheme.canvas.opacity(0.64), in: Circle())
                            .overlay(Circle().strokeBorder(Color.white.opacity(0.14), lineWidth: 0.5))
                            .padding(6)
                    }
                }

                Text(card.displayTitle)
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
        .buttonStyle(.plain)
        .contextMenu {
            Button("立即播放") { store.playPrimary(card: card) }
            Button("详情与选集") { openDetail(card.detailTargetID) }
            Button(card.progress.played ? "标为未看" : "标为已看") {
                Task { await store.setPlayed(itemID: card.id, played: !card.progress.played) }
            }
            Button("问虹夏聊聊这部") {
                store.openAskNijika(
                    itemID: card.detailTargetID,
                    title: card.displayTitle,
                    subtitle: card.subtitleLine,
                    summary: card.overview,
                    prefill: "我想和你聊聊《\(card.displayTitle)》："
                )
            }
        }
    }

    @ViewBuilder
    private var searchSection: some View {
        if store.isSearchDirectLink {
            HStack(spacing: 12) {
                Image(systemName: "link.badge.plus")
                    .foregroundStyle(CinemaIOSTheme.amberGlow)
                VStack(alignment: .leading, spacing: 2) {
                    Text("检测到分享链接")
                        .font(.system(size: 14, weight: .semibold))
                    Text("点击立即送入找片与入库解析")
                        .font(.system(size: 12))
                        .foregroundStyle(CinemaIOSTheme.secondary)
                }
                Spacer()
                Button("解析") {
                    store.submitSearchImmediately()
                    onOpenIngest()
                }
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(.white)
                .padding(.horizontal, 14)
                .frame(height: 32)
                .background(CinemaIOSTheme.amber, in: Capsule())
            }
            .padding(14)
            .background(CinemaIOSTheme.surface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
            .padding(.horizontal, CinemaIOSTheme.gutter)
        } else if store.isSearching && store.searchResults.isEmpty {
            CinemaIOSSkeletonGrid()
                .padding(.horizontal, CinemaIOSTheme.gutter)
        } else if store.searchResults.isEmpty {
            VStack(spacing: 12) {
                ContentUnavailableView("片库里没搜到「\(store.searchText)」", systemImage: "magnifyingglass")
                Button("去探索查看并入库") {
                    store.openExplore(store.searchText)
                }
                .font(.system(size: 14, weight: .semibold))
                .foregroundStyle(.white)
                .padding(.horizontal, 18)
                .frame(height: 38)
                .background(CinemaIOSTheme.amber, in: Capsule())
            }
            .padding(.top, 28)
        } else {
            let cols = [GridItem(.adaptive(minimum: 108, maximum: 168), spacing: 11)]
            LazyVGrid(columns: cols, spacing: 18) {
                ForEach(store.searchResults) { card in
                    posterCard(card)
                }
            }
            .padding(.horizontal, CinemaIOSTheme.gutter)
        }
    }

    private var disconnectedView: some View {
        VStack(spacing: 14) {
            ContentUnavailableView(
                store.disconnectDetail ?? "还没接上影视库",
                systemImage: "wifi.exclamationmark",
                description: Text("请检查片库连接后重试。")
            )
            Button("重新连接") {
                Task { await store.loadHome(preserveLibrary: false) }
            }
            .font(.system(size: 14, weight: .semibold))
            .foregroundStyle(.white)
            .padding(.horizontal, 20)
            .frame(height: 40)
            .background(CinemaIOSTheme.amber, in: Capsule())
        }
        .padding(.top, 40)
    }

    private func openDetail(_ id: String) {
        store.openDetail(itemID: id)
        detailItemID = id
    }
}
