import PhotosUI
import SwiftUI

struct GalleryIOSContentView: View {
    @Bindable var store: GalleryIOSStore
    @Binding var preferredScheme: String
    @Environment(\.colorScheme) private var colorScheme

    @State private var showSettings = false
    @State private var lightboxItems: [GalleryIOSItem] = []
    @State private var lightboxIndex: Int?
    @State private var searchText = ""
    @State private var showSearchSheet = false

    @State private var selectionMode = false
    @State private var selectedIDs: Set<String> = []
    @State private var showBatchDeleteConfirm = false
    @State private var importPhotoItem: PhotosPickerItem?

    private var surfaceBG: Color { GalleryIOSPalette.background(for: colorScheme) }
    private var primaryInk: Color { GalleryIOSPalette.primaryInk(for: colorScheme) }
    private var secondaryInk: Color { GalleryIOSPalette.secondaryInk(for: colorScheme) }
    private var inverseInk: Color { GalleryIOSPalette.inverseInk(for: colorScheme) }

    var body: some View {
        ZStack(alignment: .bottom) {
            TabView(selection: $store.selectedTab) {
                mineTab
                    .tabItem { Label(GalleryIOSTab.mine.rawValue, systemImage: GalleryIOSTab.mine.symbol) }
                    .tag(GalleryIOSTab.mine)

                pixivTab
                    .tabItem { Label(GalleryIOSTab.pixiv.rawValue, systemImage: GalleryIOSTab.pixiv.symbol) }
                    .tag(GalleryIOSTab.pixiv)

                pinterestTab
                    .tabItem { Label(GalleryIOSTab.pinterest.rawValue, systemImage: GalleryIOSTab.pinterest.symbol) }
                    .tag(GalleryIOSTab.pinterest)

                GalleryIOSMangaView(store: store, onOpenAuth: { showSettings = true })
                    .tabItem { Label(GalleryIOSTab.manga.rawValue, systemImage: GalleryIOSTab.manga.symbol) }
                    .tag(GalleryIOSTab.manga)
            }
            .tint(primaryInk)
            .onChange(of: store.selectedTab) { _, newTab in
                exitSelectionMode()
                Task {
                    switch newTab {
                    case .mine:
                        if store.mineItems.isEmpty { await store.loadMine() }
                    case .pixiv:
                        if store.pixivItems.isEmpty { await store.loadPixiv(reset: true) }
                    case .pinterest:
                        if store.pinterestBoards.isEmpty { await store.loadPinterestBoards() }
                        if store.pinterestItems.isEmpty { await store.loadPinterest(reset: true) }
                    case .manga:
                        if store.mangaShelf.isEmpty { await store.loadMangaShelf() }
                    }
                }
            }

            if selectionMode && store.selectedTab != .manga {
                selectionActionBar
                    .padding(.bottom, 58)
                    .transition(.move(edge: .bottom).combined(with: .opacity))
            }

            if let toast = store.toastMessage, lightboxIndex == nil {
                GalleryIOSToastPill(message: toast)
                    .padding(.bottom, selectionMode ? 118 : 64)
                    .transition(.move(edge: .bottom).combined(with: .opacity))
            }
        }
        .animation(.easeInOut(duration: 0.18), value: store.toastMessage)
        .animation(.easeInOut(duration: 0.18), value: selectionMode)
        .confirmationDialog(
            "删除选中的 \(selectedIDs.count) 张图片？",
            isPresented: $showBatchDeleteConfirm,
            titleVisibility: .visible
        ) {
            Button("确认删除", role: .destructive) {
                let picked = activeTabItems.filter { selectedIDs.contains($0.id) }
                exitSelectionMode()
                Task { await store.deleteMineItems(picked) }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("壁纸将移至「已删除」，画作与曲绘将永久删除。")
        }
        .onChange(of: importPhotoItem) { _, newItem in
            guard let newItem else { return }
            Task {
                defer { importPhotoItem = nil }
                if let data = try? await newItem.loadTransferable(type: Data.self) {
                    _ = await store.importImageToAtelier(data: data)
                } else {
                    store.showToast("无法读取所选图片")
                }
            }
        }
        .sheet(isPresented: $showSettings) {
            GalleryIOSSettingsSheet(store: store, preferredScheme: $preferredScheme)
        }
        .sheet(isPresented: $showSearchSheet) {
            GalleryIOSSearchSheet(store: store, query: $searchText)
        }
        .fullScreenCover(isPresented: Binding(
            get: { lightboxIndex != nil },
            set: { if !$0 { lightboxIndex = nil } }
        )) {
            if let idx = lightboxIndex, !lightboxItems.isEmpty {
                GalleryIOSLightboxView(
                    store: store,
                    items: $lightboxItems,
                    currentIndex: idx,
                    onTagTap: { tag, source in
                        lightboxIndex = nil
                        if source == "pinterest" {
                            store.selectedTab = .pinterest
                            store.pinterestFeed = "search"
                            store.pinterestQuery = tag
                            store.recordSearch(source: "pinterest", query: tag)
                            Task { await store.loadPinterest(reset: true) }
                        } else if source == "mine" {
                            store.selectedTab = .mine
                            store.mineQuery = tag
                            store.recordSearch(source: "mine", query: tag)
                            Task { await store.loadMine() }
                        } else {
                            store.selectedTab = .pixiv
                            store.pixivFeed = "search"
                            store.pixivQuery = tag
                            store.recordSearch(source: "pixiv", query: tag)
                            Task { await store.loadPixiv(reset: true) }
                        }
                    },
                    onAuthorTap: { id, name, avatar, followed in
                        lightboxIndex = nil
                        Task { await store.openPixivAuthor(id: id, name: name, avatar: avatar, followed: followed) }
                    },
                    onDismiss: { lightboxIndex = nil }
                )
            }
        }
    }

    // MARK: - 多选整理操作条（全选 / 批量收藏 / 批量删除 / 存相册）

    private var activeTabItems: [GalleryIOSItem] {
        switch store.selectedTab {
        case .mine: return store.mineItems
        case .pixiv: return store.pixivItems
        case .pinterest: return store.pinterestItems
        case .manga: return []
        }
    }

    private var selectionActionBar: some View {
        let allSelected = !activeTabItems.isEmpty && selectedIDs.count == activeTabItems.count
        let isRemoteTab = (store.selectedTab == .pixiv || store.selectedTab == .pinterest)

        return HStack(spacing: 10) {
            Button(allSelected ? "取消全选" : "全选") {
                if allSelected {
                    selectedIDs.removeAll()
                } else {
                    selectedIDs = Set(activeTabItems.map(\.id))
                }
            }
            .font(.caption.weight(.semibold))
            .foregroundStyle(primaryInk)
            .buttonStyle(.plain)

            Text("\(selectedIDs.count)")
                .font(.caption.monospacedDigit().weight(.semibold))
                .foregroundStyle(secondaryInk)

            Spacer(minLength: 4)

            if isRemoteTab {
                Button {
                    let picked = activeTabItems.filter { selectedIDs.contains($0.id) }
                    exitSelectionMode()
                    Task { await store.batchFavorite(items: picked) }
                } label: {
                    Image(systemName: "heart")
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(GalleryIOSPalette.rose)
                        .frame(width: 32, height: 32)
                        .background(GalleryIOSPalette.chipFill(for: colorScheme), in: Circle())
                }
                .buttonStyle(.plain)
                .disabled(selectedIDs.isEmpty)
                .opacity(selectedIDs.isEmpty ? 0.4 : 1)
                .accessibilityLabel("批量收藏")
            } else if store.selectedTab == .mine {
                Button {
                    showBatchDeleteConfirm = true
                } label: {
                    Image(systemName: "trash")
                        .font(.subheadline.weight(.medium))
                        .foregroundStyle(GalleryIOSPalette.destructive)
                        .frame(width: 32, height: 32)
                        .background(GalleryIOSPalette.chipFill(for: colorScheme), in: Circle())
                }
                .buttonStyle(.plain)
                .disabled(selectedIDs.isEmpty)
                .opacity(selectedIDs.isEmpty ? 0.4 : 1)
                .accessibilityLabel("批量删除")
            }

            Button {
                let picked = activeTabItems.filter { selectedIDs.contains($0.id) }
                exitSelectionMode()
                Task { await store.saveMultipleToPhotos(items: picked) }
            } label: {
                Label("存相册", systemImage: "square.and.arrow.down")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(inverseInk)
                    .padding(.horizontal, 12)
                    .padding(.vertical, 7)
                    .background(primaryInk, in: Capsule())
            }
            .buttonStyle(.plain)
            .disabled(selectedIDs.isEmpty)
            .opacity(selectedIDs.isEmpty ? 0.42 : 1)

            Button("完成") {
                exitSelectionMode()
            }
            .font(.caption.weight(.medium))
            .foregroundStyle(secondaryInk)
            .buttonStyle(.plain)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 8)
        .background(.ultraThinMaterial, in: Capsule())
        .background(GalleryIOSPalette.chromeTint(for: colorScheme), in: Capsule())
        .overlay(Capsule().strokeBorder(GalleryIOSPalette.hairline(for: colorScheme), lineWidth: 0.5))
        .shadow(color: GalleryIOSPalette.chromeShadow(for: colorScheme), radius: 12, y: 4)
        .padding(.horizontal, 12)
    }

    private func exitSelectionMode() {
        selectionMode = false
        selectedIDs.removeAll()
    }

    // MARK: - 浮层精简顶栏

    private func floatingHeader<Chips: View>(
        showSearch: Bool,
        showImport: Bool = false,
        showShuffle: Bool = false,
        @ViewBuilder chips: () -> Chips
    ) -> some View {
        HStack(spacing: 8) {
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 4) {
                    chips()
                }
                .padding(.horizontal, 4)
            }
            .padding(.horizontal, 3)
            .padding(.vertical, 4)
            .background(.ultraThinMaterial, in: Capsule())
            .background(GalleryIOSPalette.chromeTint(for: colorScheme), in: Capsule())
            .overlay(Capsule().strokeBorder(GalleryIOSPalette.hairline(for: colorScheme), lineWidth: 0.5))
            .shadow(color: GalleryIOSPalette.chromeShadow(for: colorScheme), radius: 8, y: 2)

            HStack(spacing: 1) {
                if showShuffle {
                    Button {
                        Task { await store.triggerMineShuffle() }
                    } label: {
                        Image(systemName: "shuffle")
                            .font(.subheadline.weight(.medium))
                            .foregroundStyle(store.mineShuffleSeed != 0 ? primaryInk : primaryInk.opacity(0.78))
                            .frame(width: 31, height: 31)
                    }
                    .accessibilityLabel("随机逛逛")
                }

                if showImport {
                    PhotosPicker(selection: $importPhotoItem, matching: .images) {
                        Image(systemName: "plus")
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(primaryInk)
                            .frame(width: 31, height: 31)
                    }
                    .accessibilityLabel("导入图片到画作")
                }

                Button {
                    if selectionMode {
                        exitSelectionMode()
                    } else {
                        selectionMode = true
                    }
                } label: {
                    Image(systemName: selectionMode ? "checkmark.circle.fill" : "checkmark.circle")
                        .font(.subheadline.weight(.medium))
                        .foregroundStyle(selectionMode ? primaryInk : primaryInk.opacity(0.78))
                        .frame(width: 31, height: 31)
                }
                .accessibilityLabel(selectionMode ? "退出多选" : "多选整理")

                if showSearch {
                    Button {
                        switch store.selectedTab {
                        case .mine: searchText = store.mineQuery
                        case .pinterest: searchText = store.pinterestQuery
                        default: searchText = store.pixivQuery
                        }
                        showSearchSheet = true
                    } label: {
                        Image(systemName: "magnifyingglass")
                            .font(.subheadline.weight(.medium))
                            .foregroundStyle(primaryInk)
                            .frame(width: 31, height: 31)
                    }
                    .accessibilityLabel("搜索")
                }

                Button {
                    showSettings = true
                } label: {
                    Image(systemName: store.client.authStatus.isAuthenticated ? "person.crop.circle.fill" : "person.crop.circle")
                        .font(.subheadline.weight(.medium))
                        .foregroundStyle(primaryInk)
                        .frame(width: 31, height: 31)
                }
                .accessibilityLabel("账号与设置")
            }
            .padding(.horizontal, 4)
            .padding(.vertical, 4)
            .background(.ultraThinMaterial, in: Capsule())
            .background(GalleryIOSPalette.chromeTint(for: colorScheme), in: Capsule())
            .overlay(Capsule().strokeBorder(GalleryIOSPalette.hairline(for: colorScheme), lineWidth: 0.5))
            .shadow(color: GalleryIOSPalette.chromeShadow(for: colorScheme), radius: 8, y: 2)
        }
        .padding(.horizontal, 10)
        .padding(.top, 6)
    }

    // MARK: - 我的图（全部混排 / 主题壁纸 / 画作 / 曲绘 + 搜索 + 随机逛逛）

    private var mineTab: some View {
        let hasSubBar = store.mineQuery.isEmpty && store.mineCategory == "walls" && !store.wallThemes.isEmpty
        return ZStack(alignment: .top) {
            surfaceBG.ignoresSafeArea()

            feedBody(
                items: store.mineItems,
                isLoading: store.mineLoading,
                topInset: hasSubBar ? 86 : 52,
                hasMore: false,
                onLoadMore: {}
            ) {
                await store.loadMine(force: true)
            }

            VStack(spacing: 6) {
                floatingHeader(
                    showSearch: true,
                    showImport: true,
                    showShuffle: store.mineCategory == "all" && store.mineQuery.isEmpty
                ) {
                    if !store.mineQuery.isEmpty {
                        categoryChip("「\(store.mineQuery)」 ×", active: true) {
                            store.mineQuery = ""
                            Task { await store.loadMine() }
                        }
                    }
                    categoryChip("全部", active: store.mineQuery.isEmpty && store.mineCategory == "all") {
                        store.mineQuery = ""
                        if store.mineCategory == "all" && store.mineShuffleSeed != 0 {
                            store.mineShuffleSeed = 0
                        }
                        store.mineCategory = "all"
                        Task { await store.loadMine() }
                    }
                    categoryChip("壁纸", active: store.mineQuery.isEmpty && store.mineCategory == "walls") {
                        store.mineQuery = ""
                        store.mineCategory = "walls"
                        Task { await store.loadMine() }
                    }
                    categoryChip("画作", active: store.mineQuery.isEmpty && store.mineCategory == "works") {
                        store.mineQuery = ""
                        store.mineCategory = "works"
                        Task { await store.loadMine() }
                    }
                    categoryChip("曲绘", active: store.mineQuery.isEmpty && store.mineCategory == "song_art") {
                        store.mineQuery = ""
                        store.mineCategory = "song_art"
                        Task { await store.loadMine() }
                    }
                }

                if hasSubBar {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 6) {
                            subChip("全部主题", active: store.mineWallTheme.isEmpty) {
                                store.mineWallTheme = ""
                                Task { await store.loadMine() }
                            }
                            ForEach(store.wallThemes) { theme in
                                subChip(theme.label, active: store.mineWallTheme == theme.id) {
                                    store.mineWallTheme = theme.id
                                    Task { await store.loadMine() }
                                }
                            }
                        }
                        .padding(.horizontal, 12)
                    }
                }
            }
        }
    }

    // MARK: - Pixiv（完整子榜 + 画师流 + 搜索）

    private var pixivHasSubBar: Bool {
        store.pixivFeed == "ranking" || store.pixivFeed == "r18" || store.pixivFeed == "author"
    }

    private var pixivTab: some View {
        ZStack(alignment: .top) {
            surfaceBG.ignoresSafeArea()

            feedBody(
                items: store.pixivItems,
                isLoading: store.pixivLoading,
                topInset: pixivHasSubBar ? 88 : 52,
                hasMore: !store.pixivNext.isEmpty,
                onLoadMore: {
                    Task { await store.loadPixiv(reset: false) }
                }
            ) {
                await store.loadPixiv(reset: true)
            }

            VStack(spacing: 6) {
                floatingHeader(showSearch: true) {
                    if store.pixivFeed == "author" {
                        let authorName = store.pixivAuthorInfo?.name.isEmpty == false ? store.pixivAuthorInfo!.name : "画师"
                        categoryChip("画师：\(authorName) ×", active: true) {
                            store.pixivFeed = "recommended"
                            Task { await store.loadPixiv(reset: true) }
                        }
                    }
                    if store.pixivFeed == "search", !store.pixivQuery.isEmpty {
                        categoryChip("「\(store.pixivQuery)」 ×", active: true) {
                            store.pixivFeed = "recommended"
                            Task { await store.loadPixiv(reset: true) }
                        }
                    }
                    ForEach(pixivTopFeeds, id: \.0) { id, label in
                        categoryChip(label, active: store.pixivFeed == id) {
                            store.pixivFeed = id
                            Task { await store.loadPixiv(reset: true) }
                        }
                    }
                }

                if store.pixivFeed == "ranking" {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 6) {
                            ForEach(GalleryIOSStore.pixivRankModes, id: \.id) { mode in
                                subChip(mode.label, active: store.pixivRankMode == mode.id) {
                                    store.pixivRankMode = mode.id
                                    Task { await store.loadPixiv(reset: true) }
                                }
                            }
                        }
                        .padding(.horizontal, 12)
                    }
                } else if store.pixivFeed == "r18" {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 6) {
                            ForEach(GalleryIOSStore.pixivR18Modes, id: \.id) { mode in
                                subChip(mode.label, active: store.pixivR18Mode == mode.id) {
                                    store.pixivR18Mode = mode.id
                                    Task { await store.loadPixiv(reset: true) }
                                }
                            }
                        }
                        .padding(.horizontal, 12)
                    }
                } else if store.pixivFeed == "author", let info = store.pixivAuthorInfo {
                    HStack(spacing: 8) {
                        Text(info.name.isEmpty ? "画师作品" : info.name)
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(primaryInk)
                            .lineLimit(1)
                        if info.totalIllusts > 0 {
                            Text("\(info.totalIllusts) 作品")
                                .font(.caption2)
                                .foregroundStyle(secondaryInk)
                        }
                        Spacer()
                        Button {
                            Task {
                                _ = await store.toggleFollowAuthor(authorID: info.id, name: info.name, currentlyFollowed: info.followed)
                            }
                        } label: {
                            Text(info.followed ? "已关注" : "关注画师")
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(info.followed ? primaryInk : inverseInk)
                                .padding(.horizontal, 12)
                                .padding(.vertical, 4)
                                .background(info.followed ? GalleryIOSPalette.chipFill(for: colorScheme) : primaryInk, in: Capsule())
                        }
                        .buttonStyle(.plain)
                    }
                    .padding(.horizontal, 12)
                    .padding(.vertical, 5)
                    .background(.ultraThinMaterial, in: Capsule())
                    .background(GalleryIOSPalette.chromeTint(for: colorScheme), in: Capsule())
                    .overlay(Capsule().strokeBorder(GalleryIOSPalette.hairline(for: colorScheme), lineWidth: 0.5))
                    .padding(.horizontal, 12)
                }
            }
        }
    }

    private var pixivTopFeeds: [(String, String)] {
        var list: [(String, String)] = [
            ("recommended", "推荐"),
            ("follow", "关注"),
            ("ranking", "排行"),
            ("ugoira", "动图"),
            ("manga", "漫画"),
            ("bookmarks", "收藏"),
        ]
        if store.showSensitive {
            list.append(("r18", "R18"))
        }
        return list
    }

    // MARK: - Pinterest（严格对齐后端 home / board / search）

    private var pinterestTab: some View {
        ZStack(alignment: .top) {
            surfaceBG.ignoresSafeArea()

            feedBody(
                items: store.pinterestItems,
                isLoading: store.pinterestLoading,
                topInset: 52,
                hasMore: !store.pinterestNext.isEmpty,
                onLoadMore: {
                    Task { await store.loadPinterest(reset: false) }
                }
            ) {
                await store.loadPinterestBoards()
                await store.loadPinterest(reset: true)
            }

            floatingHeader(showSearch: true) {
                if store.pinterestFeed == "search", !store.pinterestQuery.isEmpty {
                    categoryChip("「\(store.pinterestQuery)」 ×", active: true) {
                        store.pinterestFeed = "home"
                        Task { await store.loadPinterest(reset: true) }
                    }
                }
                categoryChip("推荐", active: store.pinterestFeed == "home") {
                    store.pinterestFeed = "home"
                    store.pinterestBoardID = ""
                    Task { await store.loadPinterest(reset: true) }
                }
                ForEach(store.pinterestBoards) { board in
                    categoryChip(board.name, active: store.pinterestFeed == "board" && store.pinterestBoardID == board.id) {
                        store.pinterestFeed = "board"
                        store.pinterestBoardID = board.id
                        Task { await store.loadPinterest(reset: true) }
                    }
                }
            }
        }
    }

    // MARK: - 通用瀑布流与空态

    @ViewBuilder
    private func feedBody(
        items: [GalleryIOSItem],
        isLoading: Bool,
        topInset: CGFloat,
        hasMore: Bool,
        onLoadMore: @escaping () -> Void,
        onRefresh: @escaping () async -> Void
    ) -> some View {
        if items.isEmpty && isLoading {
            VStack {
                Spacer()
                ProgressView("正在加载…")
                    .tint(primaryInk)
                    .foregroundStyle(secondaryInk)
                Spacer()
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if items.isEmpty, let err = store.errorMessage {
            VStack(spacing: 12) {
                Spacer()
                Image(systemName: store.needsAuth ? "person.crop.circle.badge.exclamationmark" : "photo.badge.exclamationmark")
                    .font(.system(size: 36, weight: .light))
                    .foregroundStyle(secondaryInk)
                Text(err)
                    .font(.subheadline)
                    .foregroundStyle(secondaryInk)
                    .multilineTextAlignment(.center)
                if store.needsAuth {
                    Button {
                        showSettings = true
                    } label: {
                        Text("登录箱庭")
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(inverseInk)
                            .padding(.horizontal, 18)
                            .padding(.vertical, 8)
                            .background(primaryInk, in: Capsule())
                    }
                    .buttonStyle(.plain)
                } else {
                    Button {
                        Task { await onRefresh() }
                    } label: {
                        Text("重试")
                            .font(.subheadline.weight(.medium))
                            .foregroundStyle(primaryInk)
                            .padding(.horizontal, 18)
                            .padding(.vertical, 8)
                            .background(GalleryIOSPalette.chipFill(for: colorScheme), in: Capsule())
                            .overlay(Capsule().strokeBorder(GalleryIOSPalette.hairline(for: colorScheme), lineWidth: 0.5))
                    }
                    .buttonStyle(.plain)
                }
                Spacer()
            }
            .padding()
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if items.isEmpty {
            VStack(spacing: 8) {
                Spacer()
                Image(systemName: "photo.on.rectangle.angled")
                    .font(.system(size: 30, weight: .light))
                    .foregroundStyle(secondaryInk.opacity(0.65))
                Text("这里还没有图片")
                    .font(.subheadline)
                    .foregroundStyle(secondaryInk)
                Spacer()
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else {
            GalleryIOSMasonryGrid(
                items: items,
                loader: store.imageLoader,
                isLoadingMore: isLoading,
                topInset: topInset,
                hasMore: hasMore,
                selectionMode: selectionMode,
                selectedIDs: selectedIDs,
                onTapItem: { index, item in
                    if selectionMode {
                        if selectedIDs.contains(item.id) {
                            selectedIDs.remove(item.id)
                        } else {
                            selectedIDs.insert(item.id)
                        }
                    } else {
                        lightboxItems = items
                        lightboxIndex = index
                    }
                },
                onLoadMore: onLoadMore,
                onRefresh: onRefresh
            )
        }
    }

    private func categoryChip(_ title: String, active: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(.subheadline.weight(active ? .semibold : .medium))
                .lineLimit(1)
                .padding(.horizontal, 11)
                .padding(.vertical, 5)
                .background(active ? primaryInk : Color.clear, in: Capsule())
                .foregroundStyle(active ? inverseInk : primaryInk.opacity(0.75))
        }
        .buttonStyle(.plain)
    }

    private func subChip(_ title: String, active: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(.caption.weight(active ? .semibold : .regular))
                .lineLimit(1)
                .padding(.horizontal, 10)
                .padding(.vertical, 4.5)
                .background(
                    active
                        ? AnyShapeStyle(primaryInk)
                        : AnyShapeStyle(.ultraThinMaterial),
                    in: Capsule()
                )
                .background(active ? Color.clear : GalleryIOSPalette.chromeTint(for: colorScheme), in: Capsule())
                .overlay(Capsule().strokeBorder(GalleryIOSPalette.hairline(for: colorScheme), lineWidth: 0.5))
                .foregroundStyle(active ? inverseInk : primaryInk.opacity(0.78))
        }
        .buttonStyle(.plain)
    }
}

// MARK: - 缓存列分配的无缝瀑布流网格（双端统一 12pt 圆角 + 4pt 间距）

private struct GalleryIOSMasonryGrid: View {
    struct IndexedItem: Identifiable {
        let index: Int
        let item: GalleryIOSItem
        var id: String { item.id }
    }

    struct DistributionKey: Equatable {
        let columns: Int
        let itemIDs: [String]
    }

    let items: [GalleryIOSItem]
    let loader: GalleryIOSImageLoader
    let isLoadingMore: Bool
    let topInset: CGFloat
    let hasMore: Bool
    let selectionMode: Bool
    let selectedIDs: Set<String>
    let onTapItem: (Int, GalleryIOSItem) -> Void
    let onLoadMore: () -> Void
    let onRefresh: () async -> Void

    @State private var cachedKey: DistributionKey = DistributionKey(columns: 0, itemIDs: [])
    @State private var cachedBuckets: [[IndexedItem]] = []

    var body: some View {
        GeometryReader { geo in
            let cols = columnCount(for: geo.size.width)
            let key = DistributionKey(columns: cols, itemIDs: items.map(\.id))
            let buckets = (cachedKey == key && cachedBuckets.count == cols)
                ? cachedBuckets
                : Self.distribute(items: items, columns: cols)

            ScrollView {
                HStack(alignment: .top, spacing: 4) {
                    ForEach(0..<cols, id: \.self) { col in
                        LazyVStack(spacing: 4) {
                            ForEach(buckets[col]) { entry in
                                GalleryIOSTileView(
                                    item: entry.item,
                                    loader: loader,
                                    selectionMode: selectionMode,
                                    isSelected: selectedIDs.contains(entry.item.id),
                                    onTap: { onTapItem(entry.index, entry.item) }
                                )
                                .onAppear {
                                    if hasMore && entry.index >= items.count - 6 && !isLoadingMore {
                                        onLoadMore()
                                    }
                                }
                            }
                        }
                    }
                }
                .padding(.top, topInset)
                .padding(.horizontal, 4)
                .padding(.bottom, 28)

                if isLoadingMore && !items.isEmpty {
                    ProgressView()
                        .padding(.vertical, 16)
                }
            }
            .refreshable {
                await onRefresh()
            }
            .onAppear {
                updateCacheIfNeeded(key: key)
            }
            .onChange(of: key) { _, newKey in
                updateCacheIfNeeded(key: newKey)
            }
        }
    }

    private func updateCacheIfNeeded(key: DistributionKey) {
        guard cachedKey != key else { return }
        cachedKey = key
        cachedBuckets = Self.distribute(items: items, columns: key.columns)
    }

    private func columnCount(for width: CGFloat) -> Int {
        if width >= 1000 { return 5 }
        if width >= 720 { return 4 }
        if width >= 520 { return 3 }
        return 2
    }

    static func distribute(items: [GalleryIOSItem], columns: Int) -> [[IndexedItem]] {
        let count = max(1, columns)
        var buckets = Array(repeating: [IndexedItem](), count: count)
        var heights = Array(repeating: CGFloat(0), count: count)
        for (i, item) in items.enumerated() {
            var best = 0
            for c in 1..<heights.count where heights[c] < heights[best] { best = c }
            buckets[best].append(IndexedItem(index: i, item: item))
            heights[best] += 1.0 / max(0.45, item.aspectRatio)
        }
        return buckets
    }
}

private struct GalleryIOSTileView: View {
    let item: GalleryIOSItem
    let loader: GalleryIOSImageLoader
    let selectionMode: Bool
    let isSelected: Bool
    let onTap: () -> Void

    @Environment(\.colorScheme) private var colorScheme
    @State private var image: UIImage?
    @State private var didFail: Bool = false
    @State private var retryToken: Int = 0

    var body: some View {
        let primaryInk = GalleryIOSPalette.primaryInk(for: colorScheme)
        let inverseInk = GalleryIOSPalette.inverseInk(for: colorScheme)
        let displayed = image ?? loader.cachedImage(rawPath: item.thumb, cacheID: item.cacheID("t", page: 0), maxPixel: 640)

        ZStack {
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(GalleryIOSPalette.chipFill(for: colorScheme))
                .aspectRatio(item.aspectRatio, contentMode: .fit)
                .overlay {
                    if let displayed {
                        Image(uiImage: displayed)
                            .resizable()
                            .scaledToFill()
                    } else if didFail {
                        VStack(spacing: 4) {
                            Image(systemName: "arrow.clockwise")
                                .font(.caption.weight(.medium))
                            Text("点此重试")
                                .font(.caption2)
                        }
                        .foregroundStyle(GalleryIOSPalette.secondaryInk(for: colorScheme))
                    }
                }
                .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                .overlay {
                    if selectionMode && isSelected {
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .strokeBorder(primaryInk, lineWidth: 2.5)
                    }
                }

            VStack {
                HStack {
                    Spacer()
                    if selectionMode {
                        ZStack {
                            if isSelected {
                                Circle()
                                    .fill(primaryInk)
                                    .frame(width: 22, height: 22)
                                Image(systemName: "checkmark")
                                    .font(.system(size: 11, weight: .bold))
                                    .foregroundStyle(inverseInk)
                            } else {
                                Circle()
                                    .fill(Color.black.opacity(0.32))
                                    .frame(width: 22, height: 22)
                                    .overlay(Circle().strokeBorder(Color.white.opacity(0.85), lineWidth: 1.5))
                            }
                        }
                    } else if item.type == "ugoira" {
                        Text("动图")
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(.white)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 2)
                            .background(Color(red: 0.067, green: 0.067, blue: 0.063).opacity(0.50), in: Capsule())
                            .overlay(Capsule().strokeBorder(Color.white.opacity(0.14), lineWidth: 0.5))
                    } else if item.pageCount > 1 {
                        Text("\(item.pageCount)P")
                            .font(.system(size: 10, weight: .semibold).monospacedDigit())
                            .foregroundStyle(.white)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 2)
                            .background(Color(red: 0.067, green: 0.067, blue: 0.063).opacity(0.50), in: Capsule())
                            .overlay(Capsule().strokeBorder(Color.white.opacity(0.14), lineWidth: 0.5))
                    }
                }
                Spacer()
                if !selectionMode && item.isFaved {
                    HStack {
                        Spacer()
                        Image(systemName: "heart.fill")
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(GalleryIOSPalette.rose)
                            .frame(width: 20, height: 20)
                            .background(Color(red: 0.067, green: 0.067, blue: 0.063).opacity(0.50), in: Circle())
                            .overlay(Circle().strokeBorder(Color.white.opacity(0.14), lineWidth: 0.5))
                    }
                }
            }
            .padding(6)
        }
        .contentShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
        .onTapGesture {
            if didFail && !selectionMode {
                didFail = false
                retryToken += 1
            } else {
                onTap()
            }
        }
        .task(id: "\(item.id)#\(retryToken)") {
            let cid = item.cacheID("t", page: 0)
            if let hit = loader.cachedImage(rawPath: item.thumb, cacheID: cid, maxPixel: 640) {
                image = hit
                didFail = false
                return
            }
            didFail = false
            let loaded = await loader.loadImage(
                rawPath: item.thumb,
                fallbackPath: item.thumbFallback,
                cacheID: cid,
                maxPixel: 640
            )
            guard !Task.isCancelled else { return }
            if let loaded {
                image = loaded
            } else {
                didFail = true
            }
        }
    }
}

private struct GalleryIOSSearchSheet: View {
    @Bindable var store: GalleryIOSStore
    @Binding var query: String
    @Environment(\.colorScheme) private var colorScheme
    @Environment(\.dismiss) private var dismiss
    @State private var suggestTask: Task<Void, Never>?

    private var activeSourceKey: String {
        switch store.selectedTab {
        case .mine: return "mine"
        case .pinterest: return "pinterest"
        default: return "pixiv"
        }
    }

    private var navTitle: String {
        switch store.selectedTab {
        case .mine: return "搜索我的图"
        case .pinterest: return "搜索 Pinterest"
        default: return "搜索 Pixiv"
        }
    }

    private var promptText: String {
        switch store.selectedTab {
        case .mine: return "搜索壁纸、画作、曲绘…"
        case .pinterest: return "搜索 Pinterest 灵感"
        default: return "搜索标签或关键词"
        }
    }

    var body: some View {
        let surfaceBG = GalleryIOSPalette.background(for: colorScheme)
        let primaryInk = GalleryIOSPalette.primaryInk(for: colorScheme)
        let secondaryInk = GalleryIOSPalette.secondaryInk(for: colorScheme)
        let recents = store.recentQueries(for: activeSourceKey)

        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    if store.selectedTab == .pixiv && !store.pixivSuggestions.isEmpty {
                        VStack(alignment: .leading, spacing: 8) {
                            Text("标签联想")
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(secondaryInk)
                            VStack(spacing: 0) {
                                ForEach(store.pixivSuggestions) { tag in
                                    Button {
                                        query = tag.name
                                        submit()
                                    } label: {
                                        HStack {
                                            Text("# \(tag.name)")
                                                .font(.subheadline.weight(.medium))
                                                .foregroundStyle(primaryInk)
                                            Spacer()
                                            if !tag.translated.isEmpty {
                                                Text(tag.translated)
                                                    .font(.caption)
                                                    .foregroundStyle(secondaryInk)
                                            }
                                        }
                                        .padding(.vertical, 11)
                                    }
                                    .buttonStyle(.plain)
                                    Divider().overlay(GalleryIOSPalette.hairline(for: colorScheme))
                                }
                            }
                        }
                    }

                    if !recents.isEmpty {
                        VStack(alignment: .leading, spacing: 10) {
                            Text("最近搜索")
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(secondaryInk)

                            GalleryIOSFlowLayout(spacing: 8, lineSpacing: 8) {
                                ForEach(recents, id: \.self) { recent in
                                    HStack(spacing: 4) {
                                        Button {
                                            query = recent
                                            submit()
                                        } label: {
                                            Text(recent)
                                                .font(.caption.weight(.medium))
                                                .foregroundStyle(primaryInk)
                                                .lineLimit(1)
                                        }
                                        .buttonStyle(.plain)

                                        Button {
                                            store.deleteRecentSearch(source: activeSourceKey, query: recent)
                                        } label: {
                                            Image(systemName: "xmark")
                                                .font(.system(size: 9, weight: .bold))
                                                .foregroundStyle(secondaryInk)
                                                .padding(3)
                                        }
                                        .buttonStyle(.plain)
                                        .accessibilityLabel("删除搜索记录 \(recent)")
                                    }
                                    .padding(.leading, 12)
                                    .padding(.trailing, 8)
                                    .padding(.vertical, 6)
                                    .background(GalleryIOSPalette.chipFill(for: colorScheme), in: Capsule())
                                    .overlay(Capsule().strokeBorder(GalleryIOSPalette.hairline(for: colorScheme), lineWidth: 0.5))
                                }
                            }
                        }
                    }
                }
                .padding(.horizontal, 18)
                .padding(.top, 12)
            }
            .background(surfaceBG.ignoresSafeArea())
            .searchable(text: $query, placement: .navigationBarDrawer(displayMode: .always), prompt: promptText)
            .onSubmit(of: .search) { submit() }
            .onChange(of: query) { _, newVal in
                guard store.selectedTab == .pixiv else { return }
                suggestTask?.cancel()
                let trimmed = newVal.trimmingCharacters(in: .whitespacesAndNewlines)
                guard !trimmed.isEmpty else {
                    store.pixivSuggestions = []
                    return
                }
                suggestTask = Task {
                    try? await Task.sleep(for: .milliseconds(250))
                    guard !Task.isCancelled else { return }
                    await store.fetchPixivSuggestions(for: trimmed)
                }
            }
            .onDisappear {
                suggestTask?.cancel()
                suggestTask = nil
            }
            .navigationTitle(navTitle)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("关闭") { dismiss() }
                        .foregroundStyle(secondaryInk)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("搜索") { submit() }
                        .foregroundStyle(primaryInk)
                        .disabled(query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
        }
    }

    private func submit() {
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty else { return }
        suggestTask?.cancel()
        store.recordSearch(source: activeSourceKey, query: q)
        dismiss()
        switch store.selectedTab {
        case .mine:
            store.mineQuery = q
            Task { await store.loadMine() }
        case .pinterest:
            store.pinterestFeed = "search"
            store.pinterestQuery = q
            Task { await store.loadPinterest(reset: true) }
        default:
            store.selectedTab = .pixiv
            store.pixivFeed = "search"
            store.pixivQuery = q
            Task { await store.loadPixiv(reset: true) }
        }
    }
}

private struct GalleryIOSSettingsSheet: View {
    @Bindable var store: GalleryIOSStore
    @Binding var preferredScheme: String
    @Environment(\.colorScheme) private var colorScheme
    @Environment(\.dismiss) private var dismiss
    @State private var authError: String?
    @State private var busy = false
    @State private var cacheBytes = 0

    var body: some View {
        let surfaceBG = GalleryIOSPalette.background(for: colorScheme)
        let primaryInk = GalleryIOSPalette.primaryInk(for: colorScheme)
        let secondaryInk = GalleryIOSPalette.secondaryInk(for: colorScheme)

        NavigationStack {
            Form {
                Section("箱庭账号") {
                    if store.client.authStatus.isAuthenticated {
                        HStack {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(store.client.accountDisplayName.isEmpty ? "已登录箱庭" : store.client.accountDisplayName)
                                    .font(.headline)
                                    .foregroundStyle(primaryInk)
                                Text(store.client.authStatus.method?.displayLabel ?? "")
                                    .font(.caption)
                                    .foregroundStyle(secondaryInk)
                            }
                            Spacer()
                            Button("退出登录", role: .destructive) {
                                Task {
                                    busy = true
                                    await store.client.signOut()
                                    busy = false
                                    await store.reloadCurrentTab()
                                }
                            }
                            .disabled(busy)
                        }
                    } else {
                        Button("使用通行密钥登录") {
                            Task {
                                busy = true
                                authError = nil
                                do {
                                    try await store.client.signInWithPasskey()
                                    await store.loadPrefs()
                                    await store.reloadCurrentTab()
                                    dismiss()
                                } catch {
                                    authError = error.localizedDescription
                                }
                                busy = false
                            }
                        }
                        .foregroundStyle(primaryInk)
                        .disabled(busy)

                        if store.client.oidcEnabled {
                            Button("使用 Pocket ID 登录") {
                                Task {
                                    busy = true
                                    authError = nil
                                    do {
                                        try await store.client.signInWithOIDC()
                                        await store.loadPrefs()
                                        await store.reloadCurrentTab()
                                        dismiss()
                                    } catch {
                                        authError = error.localizedDescription
                                    }
                                    busy = false
                                }
                            }
                            .foregroundStyle(primaryInk)
                            .disabled(busy)
                        }
                    }

                    if let authError {
                        Text(authError)
                            .font(.caption)
                            .foregroundStyle(GalleryIOSPalette.destructive)
                    }
                }
                .listRowBackground(GalleryIOSPalette.elevated(for: colorScheme))

                Section("浏览偏好") {
                    Picker("外观模式", selection: $preferredScheme) {
                        Text("深色画境").tag("dark")
                        Text("浅色暖纸").tag("light")
                        Text("跟随系统").tag("system")
                    }
                    Toggle("隐藏 AI 生成作品", isOn: $store.hideAI)
                        .tint(primaryInk)
                        .onChange(of: store.hideAI) { _, _ in Task { await store.savePrefs() } }
                    Toggle("显示敏感内容", isOn: $store.showSensitive)
                        .tint(primaryInk)
                        .onChange(of: store.showSensitive) { _, _ in Task { await store.savePrefs() } }
                }
                .listRowBackground(GalleryIOSPalette.elevated(for: colorScheme))

                Section("图片缓存") {
                    HStack {
                        Text("本地磁盘缓存")
                        Spacer()
                        Text(ByteCountFormatter.string(fromByteCount: Int64(cacheBytes), countStyle: .file))
                            .foregroundStyle(secondaryInk)
                    }
                    Button("清理图片缓存", role: .destructive) {
                        store.imageLoader.clearCaches()
                        cacheBytes = store.imageLoader.diskCacheUsageBytes
                        store.showToast("已清理图片缓存")
                    }
                }
                .listRowBackground(GalleryIOSPalette.elevated(for: colorScheme))
            }
            .scrollContentBackground(.hidden)
            .background(surfaceBG.ignoresSafeArea())
            .navigationTitle("账号与设置")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("完成") { dismiss() }
                        .foregroundStyle(primaryInk)
                }
            }
            .onAppear {
                cacheBytes = store.imageLoader.diskCacheUsageBytes
            }
        }
    }
}
