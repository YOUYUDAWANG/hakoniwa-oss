import Nuke
import NukeUI
import SwiftUI
import UIKit

// MARK: - Gallery View Mode & Song Stack Model

private enum SongArtGalleryViewMode: String, CaseIterable, Identifiable {
    case bySong
    case masonry

    var id: String { rawValue }
    var label: String {
        switch self {
        case .bySong: "按曲目"
        case .masonry: "全部作品"
        }
    }
}

private struct SongArtSongStack: Identifiable, Equatable {
    let songId: String
    let title: String
    let artist: String
    let leadItem: SongArtGalleryItem
    let items: [SongArtGalleryItem]
    let totalCount: Int
    let hasCover: Bool
    let defectCount: Int

    var id: String { songId.isEmpty ? "img-\(leadItem.imageId)" : songId }
}

private struct LightboxLaunchPayload: Identifiable {
    let id = UUID()
    let initialItem: SongArtGalleryItem
    let scopedSongID: String?
    let scopedItems: [SongArtGalleryItem]?
}

// MARK: - Redesigned 120Hz Song Art Gallery View

struct SongArtGalleryView: View {
    @Bindable var store: YinqiStore

    @State private var viewMode: SongArtGalleryViewMode = .bySong
    @State private var filterMode: SongArtGalleryFilterMode = .all
    @State private var orientationFilter: SongArtOrientation? = nil
    @State private var selectedStyleKey: String = ""
    @State private var selectedAlbumID: String = ""
    @State private var searchText: String = ""

    @State private var isBatchSelecting = false
    @State private var batchSelectedIDs: Set<Int> = []
    @State private var isRunningBatchAction = false
    @State private var showBatchDefectSheet = false
    @State private var confirmBatchDelete = false

    @State private var lightboxPayload: LightboxLaunchPayload?
    @State private var defectTargetItem: SongArtGalleryItem?
    @State private var pendingDeleteItem: SongArtGalleryItem?
    @State private var shouldOpenPlayerOnDismiss = false
    @State private var haptic = 0

    private var trimmedSearch: String {
        searchText.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private var querySignature: String {
        "\(filterMode.rawValue)|\(orientationFilter?.rawValue ?? "")|\(selectedStyleKey)|\(selectedAlbumID)|\(trimmedSearch)"
    }

    private var styleChoices: [(key: String, label: String, count: Int?)] {
        if let facets = store.songArtGalleryFacets, !facets.styles.isEmpty {
            return facets.styles.map { ($0.styleKey, $0.styleLabel, $0.count) }
        }
        let catalog = store.songArtSettings?.styleCatalog ?? []
        let source = catalog.isEmpty ? SongArtStyleFamily.allDefaultCatalog : catalog
        return source.map { ($0.key, $0.label, nil) }
    }

    private var albumChoices: [SongArtGalleryAlbumFacet] {
        store.songArtGalleryFacets?.albums ?? []
    }

    private var songStacks: [SongArtSongStack] {
        var order: [String] = []
        var grouped: [String: [SongArtGalleryItem]] = [:]
        for item in store.songArtGallery {
            let key = item.songId.isEmpty ? "single-\(item.imageId)" : item.songId
            if grouped[key] == nil {
                order.append(key)
            }
            grouped[key, default: []].append(item)
        }
        return order.compactMap { key in
            guard let list = grouped[key], let first = list.first else { return nil }
            let lead = list.first(where: { $0.isCover == true })
                ?? list.max(by: { ($0.rating ?? 0) < ($1.rating ?? 0) })
                ?? first
            let maxReported = list.compactMap(\.songImageCount).max() ?? list.count
            let totalCount = (filterMode == .all && orientationFilter == nil && selectedStyleKey.isEmpty)
                ? max(list.count, maxReported)
                : list.count
            let hasCover = list.contains(where: { $0.isCover == true })
            let defectCount = list.filter { !$0.defectTags.isEmpty }.count
            return SongArtSongStack(
                songId: first.songId,
                title: lead.title.isEmpty ? "曲绘作品" : lead.title,
                artist: lead.artist,
                leadItem: lead,
                items: list,
                totalCount: totalCount,
                hasCover: hasCover,
                defectCount: defectCount
            )
        }
    }

    private var effectiveViewMode: SongArtGalleryViewMode {
        isBatchSelecting ? .masonry : viewMode
    }

    var body: some View {
        ZStack {
            YinqiTheme.canvas.ignoresSafeArea()

            if store.isLoadingSongArtGallery && store.songArtGallery.isEmpty {
                ProgressView()
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if store.songArtGallery.isEmpty {
                ScrollView {
                    emptyStateView
                }
                .refreshable { await reloadGallery(debounce: false) }
            } else if effectiveViewMode == .bySong {
                bySongGridView
            } else {
                PinPixMasonryCollectionView(
                    items: store.songArtGallery,
                    hasMore: store.songArtGalleryNextOffset != nil,
                    isLoadingMore: store.isLoadingMoreGallery,
                    resetScrollToken: querySignature,
                    isSelecting: isBatchSelecting,
                    selectedIDs: batchSelectedIDs,
                    pipeline: store.library.imagePipeline,
                    http: store.library.http,
                    aspectRatioForItem: tileAspectRatio,
                    onSelect: { item in
                        haptic += 1
                        lightboxPayload = LightboxLaunchPayload(initialItem: item, scopedSongID: nil, scopedItems: nil)
                    },
                    onToggleBatchSelect: { item in
                        haptic += 1
                        if batchSelectedIDs.contains(item.imageId) {
                            batchSelectedIDs.remove(item.imageId)
                        } else {
                            batchSelectedIDs.insert(item.imageId)
                        }
                    },
                    onRefresh: {
                        await reloadGallery(debounce: false)
                    },
                    onNearEnd: {
                        Task { await store.loadMoreSongArtGalleryIfNeeded() }
                    },
                    onContextAction: { item, action in
                        handleContextAction(action, for: item)
                    }
                )
                .ignoresSafeArea(edges: .bottom)
            }
        }
        .safeAreaInset(edge: .top, spacing: 0) {
            filterBar
                .padding(.top, 4)
                .padding(.bottom, 8)
                .background(YinqiTheme.canvas.opacity(0.96))
        }
        .overlay(alignment: .bottom) {
            if isBatchSelecting {
                batchActionBar
                    .padding(.horizontal, 16)
                    .padding(.bottom, 94)
                    .transition(.opacity)
            } else if store.isLoadingMoreGallery && !store.songArtGallery.isEmpty {
                ProgressView()
                    .controlSize(.small)
                    .padding(.horizontal, 12)
                    .padding(.vertical, 6)
                    .glassEffect(.regular, in: .capsule)
                    .padding(.bottom, 96)
            }
        }
        .navigationTitle("曲绘画册")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItemGroup(placement: .topBarTrailing) {
                if isBatchSelecting || !store.songArtGallery.isEmpty {
                    Button {
                        haptic += 1
                        withAnimation(.easeOut(duration: 0.16)) {
                            if isBatchSelecting {
                                isBatchSelecting = false
                                batchSelectedIDs.removeAll()
                            } else {
                                isBatchSelecting = true
                                viewMode = .masonry
                            }
                        }
                    } label: {
                        Text(isBatchSelecting ? "完成" : "整理")
                            .font(.subheadline.weight(.semibold))
                    }
                }
                if !isBatchSelecting && !store.songArtGallery.isEmpty && filterMode != .defects && filterMode != .archived {
                    Button {
                        playFilteredGalleryRadio()
                    } label: {
                        Label("画展电台", systemImage: "play.fill")
                            .font(.subheadline.weight(.semibold))
                    }
                    .accessibilityLabel("按当前筛选曲绘开启画展电台")
                }
            }
        }
        .searchable(text: $searchText, placement: .navigationBarDrawer(displayMode: .automatic), prompt: "搜歌名、歌手、画风")
        .task(id: querySignature) {
            batchSelectedIDs.removeAll()
            await reloadGallery(debounce: !trimmedSearch.isEmpty)
            if store.songArtGallery.isEmpty && isBatchSelecting {
                isBatchSelecting = false
            }
        }
        .sheet(item: $defectTargetItem) { target in
            SongArtDefectSheet(
                imageID: target.imageId,
                songID: target.songId,
                initialRating: target.rating ?? 0,
                initialTasteTags: target.tasteTags,
                initialDefects: target.defectTags,
                store: store,
                onDismiss: { defectTargetItem = nil }
            )
            .presentationDetents([.height(550), .large])
            .presentationDragIndicator(.visible)
        }
        .sheet(isPresented: $showBatchDefectSheet) {
            BatchSongArtDefectSheet(
                count: batchSelectedIDs.count,
                isSubmitting: isRunningBatchAction
            ) { tags in
                Task { await runBatchDefects(tags: tags) }
            }
            .presentationDetents([.height(340), .medium])
            .presentationDragIndicator(.visible)
        }
        .fullScreenCover(item: $lightboxPayload, onDismiss: {
            if shouldOpenPlayerOnDismiss {
                shouldOpenPlayerOnDismiss = false
                store.preferredPlayerMode = .art
                store.isPlayerPopupOpen = true
            }
        }) { payload in
            SongArtLightboxSheet(
                initialItem: payload.initialItem,
                scopedSongID: payload.scopedSongID,
                scopedItems: payload.scopedItems,
                fallbackItems: store.songArtGallery,
                includeArchived: filterMode == .archived,
                canHydrateFullSong: filterMode == .all && orientationFilter == nil && selectedStyleKey.isEmpty && selectedAlbumID.isEmpty && trimmedSearch.isEmpty,
                store: store,
                onRequestPlayAfterDismiss: {
                    shouldOpenPlayerOnDismiss = true
                }
            )
        }
        .confirmationDialog(
            "彻底删除这张曲绘？",
            isPresented: Binding(
                get: { pendingDeleteItem != nil },
                set: { if !$0 { pendingDeleteItem = nil } }
            ),
            titleVisibility: .visible
        ) {
            Button("彻底删除", role: .destructive) {
                if let target = pendingDeleteItem {
                    pendingDeleteItem = nil
                    Task { await deleteGalleryItem(target) }
                }
            }
            Button("取消", role: .cancel) { pendingDeleteItem = nil }
        } message: {
            Text("将从本地与服务器永久物理删除，无法恢复。")
        }
        .confirmationDialog(
            "彻底删除选中的 \(batchSelectedIDs.count) 张曲绘？",
            isPresented: $confirmBatchDelete,
            titleVisibility: .visible
        ) {
            Button("彻底删除 \(batchSelectedIDs.count) 张", role: .destructive) {
                Task { await runBatchDelete() }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("将从本地与服务器永久物理删除，无法恢复。")
        }
        .sensoryFeedback(.impact(weight: .light), trigger: haptic)
    }

    // MARK: - By-Song 2-Column Clean Stack Grid

    private var bySongGridView: some View {
        let cols = [
            GridItem(.flexible(), spacing: 12),
            GridItem(.flexible(), spacing: 12)
        ]
        return ScrollView {
            LazyVGrid(columns: cols, spacing: 16) {
                ForEach(songStacks) { stack in
                    Button {
                        haptic += 1
                        lightboxPayload = LightboxLaunchPayload(
                            initialItem: stack.leadItem,
                            scopedSongID: stack.songId.isEmpty ? nil : stack.songId,
                            scopedItems: stack.items
                        )
                    } label: {
                        songStackCard(stack)
                    }
                    .buttonStyle(.plain)
                    .onAppear {
                        if stack.id == songStacks.last?.id,
                           store.songArtGalleryNextOffset != nil,
                           !store.isLoadingMoreGallery {
                            Task { await store.loadMoreSongArtGalleryIfNeeded() }
                        }
                    }
                }
            }
            .padding(.horizontal, 16)
            .padding(.top, 6)
            .padding(.bottom, 120)
        }
        .scrollIndicators(.hidden)
        .refreshable { await reloadGallery(debounce: false) }
    }

    private func songStackCard(_ stack: SongArtSongStack) -> some View {
        let url = store.library.http.absoluteURL(path: stack.leadItem.thumbUrl ?? stack.leadItem.url)
        let req = url.map {
            ImageRequest(url: $0, processors: [.resize(size: CGSize(width: 512, height: 384), unit: .pixels, contentMode: .aspectFill)])
        }
        return VStack(alignment: .leading, spacing: 6) {
            Color.clear
                .aspectRatio(4.0 / 3.0, contentMode: .fit)
                .overlay {
                    if let req {
                        LazyImage(request: req) { state in
                            if let img = state.image {
                                img.resizable().scaledToFill()
                            } else {
                                YinqiTheme.surfaceSubtle
                            }
                        }
                        .pipeline(store.library.imagePipeline)
                    } else {
                        YinqiTheme.surfaceSubtle
                    }
                }
                .clipped()
                .clipShape(.rect(cornerRadius: 12, style: .continuous))
                .overlay(alignment: .bottomTrailing) {
                    HStack(spacing: 4) {
                        if stack.hasCover {
                            Image(systemName: "star.fill")
                                .font(.system(size: 8.5, weight: .bold))
                                .foregroundStyle(YinqiTheme.amberOnDark)
                        }
                        Text("\(stack.totalCount) 张")
                            .font(.system(size: 10.5, weight: .semibold).monospacedDigit())
                            .foregroundStyle(.white)
                    }
                    .padding(.horizontal, 7)
                    .padding(.vertical, 3)
                    .background(Color.black.opacity(0.62), in: .capsule)
                    .padding(7)
                }
                .overlay(alignment: .topLeading) {
                    if filterMode == .defects && stack.defectCount > 0 {
                        Text("待修补 \(stack.defectCount)")
                            .font(.system(size: 9.5, weight: .semibold).monospacedDigit())
                            .foregroundStyle(.white.opacity(0.92))
                            .padding(.horizontal, 7)
                            .padding(.vertical, 3)
                            .background(Color.black.opacity(0.62), in: .capsule)
                            .padding(7)
                    }
                }

            VStack(alignment: .leading, spacing: 1.5) {
                Text(stack.title)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(YinqiTheme.primary)
                    .lineLimit(1)
                if !stack.artist.isEmpty {
                    Text(stack.artist)
                        .font(.caption)
                        .foregroundStyle(YinqiTheme.secondary)
                        .lineLimit(1)
                }
            }
            .padding(.horizontal, 2)
        }
    }

    // MARK: - Slim Zero-Jank Filter Bar

    private var filterBar: some View {
        let isAllActive = filterMode == .all
            && orientationFilter == nil
            && selectedStyleKey.isEmpty
            && selectedAlbumID.isEmpty

        return ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 7) {
                if !isBatchSelecting {
                    Button {
                        haptic += 1
                        withAnimation(.snappy(duration: 0.18, extraBounce: 0)) {
                            viewMode = (viewMode == .bySong) ? .masonry : .bySong
                        }
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: viewMode == .bySong ? "square.grid.2x2" : "rectangle.3.group")
                                .font(.system(size: 10, weight: .semibold))
                            Text(viewMode == .bySong ? "按曲目" : "瀑布流")
                        }
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(YinqiTheme.primary)
                        .padding(.horizontal, 11)
                        .padding(.vertical, 7)
                        .background(YinqiTheme.buttonSoft, in: .capsule)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("切换浏览视图：当前\(viewMode.label)")
                }

                filterPill("全部", active: isAllActive) {
                    haptic += 1
                    filterMode = .all
                    orientationFilter = nil
                    selectedStyleKey = ""
                    selectedAlbumID = ""
                }

                filterPill("好评", active: filterMode == .starred) {
                    haptic += 1
                    filterMode = (filterMode == .starred) ? .all : .starred
                }

                orientationMenuPill
                extraFilterMenuPill
            }
            .padding(.horizontal, 16)
        }
    }

    private func filterPill(_ title: String, active: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(.caption.weight(.semibold))
                .foregroundStyle(active ? YinqiTheme.primaryButtonFg : YinqiTheme.primary)
                .padding(.horizontal, 12)
                .padding(.vertical, 7)
                .background(active ? YinqiTheme.primaryButtonBg : YinqiTheme.surfaceSubtle, in: .capsule)
        }
        .buttonStyle(.plain)
    }

    private var orientationMenuPill: some View {
        let active = orientationFilter != nil
        let title: String = {
            switch orientationFilter {
            case .portrait: return "竖屏"
            case .landscape: return "横屏"
            case nil: return "方向"
            }
        }()
        return Menu {
            Button {
                haptic += 1
                orientationFilter = nil
            } label: {
                if orientationFilter == nil { Label("全部方向", systemImage: "checkmark") } else { Text("全部方向") }
            }
            Button {
                haptic += 1
                orientationFilter = .portrait
            } label: {
                if orientationFilter == .portrait { Label("手机竖屏", systemImage: "checkmark") } else { Text("手机竖屏") }
            }
            Button {
                haptic += 1
                orientationFilter = .landscape
            } label: {
                if orientationFilter == .landscape { Label("桌面横屏", systemImage: "checkmark") } else { Text("桌面横屏") }
            }
        } label: {
            HStack(spacing: 4) {
                Text(title)
                Image(systemName: "chevron.down").font(.system(size: 8.5, weight: .bold))
            }
            .font(.caption.weight(.semibold))
            .foregroundStyle(active ? YinqiTheme.primaryButtonFg : YinqiTheme.primary)
            .padding(.horizontal, 12)
            .padding(.vertical, 7)
            .background(active ? YinqiTheme.primaryButtonBg : YinqiTheme.surfaceSubtle, in: .capsule)
        }
        .buttonStyle(.plain)
    }

    private var extraFilterMenuPill: some View {
        let active = filterMode == .archived || filterMode == .defects || !selectedStyleKey.isEmpty || !selectedAlbumID.isEmpty
        let title: String = {
            if filterMode == .defects { return "待修补" }
            if filterMode == .archived { return "已隐藏" }
            if !selectedStyleKey.isEmpty {
                return styleChoices.first(where: { $0.key == selectedStyleKey })?.label ?? "画风"
            }
            if !selectedAlbumID.isEmpty {
                return albumChoices.first(where: { $0.albumId == selectedAlbumID || $0.albumKey == selectedAlbumID })?.album ?? "专辑"
            }
            return "筛选"
        }()
        let archivedCount = store.songArtGalleryFacets?.counts.archived ?? store.currentSongArtArchivedCount
        let defectCount = store.songArtGalleryFacets?.counts.defects ?? 0

        return Menu {
            Button {
                haptic += 1
                filterMode = (filterMode == .defects) ? .all : .defects
                if filterMode == .defects { viewMode = .masonry }
            } label: {
                let lbl = defectCount > 0 ? "待修补 (\(defectCount))" : "待修补"
                if filterMode == .defects { Label(lbl, systemImage: "checkmark") } else { Label(lbl, systemImage: "wand.and.stars") }
            }

            Button {
                haptic += 1
                filterMode = (filterMode == .archived) ? .all : .archived
                if filterMode == .archived { viewMode = .masonry }
            } label: {
                let lbl = archivedCount > 0 ? "已隐藏 (\(archivedCount))" : "已隐藏"
                if filterMode == .archived { Label(lbl, systemImage: "checkmark") } else { Label(lbl, systemImage: "eye.slash") }
            }

            Menu("按画风") {
                Button {
                    haptic += 1
                    selectedStyleKey = ""
                } label: {
                    if selectedStyleKey.isEmpty { Label("全部画风", systemImage: "checkmark") } else { Text("全部画风") }
                }
                Divider()
                ForEach(styleChoices, id: \.key) { choice in
                    Button {
                        haptic += 1
                        selectedStyleKey = choice.key
                    } label: {
                        let text = choice.count.map { "\(choice.label) (\($0))" } ?? choice.label
                        if selectedStyleKey == choice.key { Label(text, systemImage: "checkmark") } else { Text(text) }
                    }
                }
            }

            if !albumChoices.isEmpty {
                Menu("按专辑") {
                    Button {
                        haptic += 1
                        selectedAlbumID = ""
                    } label: {
                        if selectedAlbumID.isEmpty { Label("全部专辑", systemImage: "checkmark") } else { Text("全部专辑") }
                    }
                    Divider()
                    ForEach(albumChoices) { facet in
                        let targetID = facet.albumId.isEmpty ? facet.albumKey : facet.albumId
                        Button {
                            haptic += 1
                            selectedAlbumID = targetID
                        } label: {
                            let label = "\(facet.album) (\(facet.count))"
                            if selectedAlbumID == targetID { Label(label, systemImage: "checkmark") } else { Text(label) }
                        }
                    }
                }
            }
        } label: {
            HStack(spacing: 4) {
                Text(title).lineLimit(1).frame(maxWidth: 88, alignment: .leading)
                Image(systemName: "chevron.down").font(.system(size: 8.5, weight: .bold))
            }
            .font(.caption.weight(.semibold))
            .foregroundStyle(active ? YinqiTheme.primaryButtonFg : YinqiTheme.primary)
            .padding(.horizontal, 12)
            .padding(.vertical, 7)
            .background(active ? YinqiTheme.primaryButtonBg : YinqiTheme.surfaceSubtle, in: .capsule)
        }
        .buttonStyle(.plain)
    }

    // MARK: - Batch Organize Floating Bar

    private var batchActionBar: some View {
        let count = batchSelectedIDs.count
        let isArchivedView = (filterMode == .archived)
        return HStack(spacing: 12) {
            Text(count > 0 ? "已选 \(count) 张" : "点选曲绘批量整理")
                .font(.caption.weight(.semibold).monospacedDigit())
                .foregroundStyle(YinqiTheme.primary)
            Spacer(minLength: 4)
            if isRunningBatchAction {
                ProgressView().controlSize(.small)
            } else {
                Button("标畸形") {
                    haptic += 1
                    showBatchDefectSheet = true
                }
                .font(.caption.weight(.semibold))
                .foregroundStyle(YinqiTheme.amber)
                .disabled(count == 0)

                Button(isArchivedView ? "恢复" : "归档") {
                    haptic += 1
                    Task { await runBatchArchive(archived: !isArchivedView) }
                }
                .font(.caption.weight(.semibold))
                .foregroundStyle(YinqiTheme.primary)
                .disabled(count == 0)

                Button("删除", role: .destructive) {
                    haptic += 1
                    confirmBatchDelete = true
                }
                .font(.caption.weight(.semibold))
                .disabled(count == 0)
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 12)
        .glassEffect(.regular.interactive(), in: .capsule)
    }

    private func selectedBatchItems() -> [SongArtGalleryItem] {
        store.songArtGallery.filter { batchSelectedIDs.contains($0.imageId) }
    }

    private func runBatchDefects(tags: [String]) async {
        let targets = selectedBatchItems()
        guard !targets.isEmpty, !tags.isEmpty else { return }
        isRunningBatchAction = true
        defer { isRunningBatchAction = false }
        var okCount = 0
        for item in targets {
            if await store.saveSongArtDefects(
                imageID: item.imageId,
                defectTags: tags,
                rating: 2,
                archive: true,
                songID: item.songId
            ) {
                okCount += 1
            }
        }
        batchSelectedIDs.removeAll()
        isBatchSelecting = false
        showBatchDefectSheet = false
        if okCount > 0 { store.showToast("已将 \(okCount) 张标畸形并归档") }
    }

    private func runBatchArchive(archived: Bool) async {
        let targets = selectedBatchItems()
        guard !targets.isEmpty else { return }
        isRunningBatchAction = true
        defer { isRunningBatchAction = false }
        var okCount = 0
        for item in targets {
            if await store.archiveSongArtImage(imageID: item.imageId, archived: archived, songID: item.songId) {
                okCount += 1
            }
        }
        batchSelectedIDs.removeAll()
        isBatchSelecting = false
        if okCount > 0 { store.showToast(archived ? "已归档 \(okCount) 张曲绘" : "已恢复 \(okCount) 张曲绘") }
    }

    private func runBatchDelete() async {
        let targets = selectedBatchItems()
        guard !targets.isEmpty else { return }
        isRunningBatchAction = true
        defer { isRunningBatchAction = false }
        var okCount = 0
        for item in targets {
            if await store.deleteSongArtImage(item.asSongArtImage, songID: item.songId) {
                store.songArtGallery.removeAll { $0.imageId == item.imageId }
                store.songArtGalleryTotal = max(0, store.songArtGalleryTotal - 1)
                okCount += 1
            }
        }
        batchSelectedIDs.removeAll()
        isBatchSelecting = false
        if okCount > 0 { store.showToast("已彻底删除 \(okCount) 张曲绘") }
    }

    // MARK: - Radio, Context Actions & Helpers

    private func playFilteredGalleryRadio() {
        haptic += 1
        var seen: Set<String> = []
        var queue: [Song] = []
        for item in store.songArtGallery where !item.songId.isEmpty {
            guard seen.insert(item.songId).inserted else { continue }
            queue.append(resolvedSong(for: item))
        }
        guard !queue.isEmpty else { return }
        store.player.replaceQueue(queue, at: 0, radioStationID: nil, radioTitle: "曲绘画展", playSource: "library")
        store.openPlayerInArtMode = true
        store.isPlayerPopupOpen = true
    }

    private func handleContextAction(_ action: PinPixGalleryContextAction, for item: SongArtGalleryItem) {
        switch action {
        case .play:
            playGallerySong(for: item)
        case .pinCover:
            let song = resolvedSong(for: item)
            store.pinSongArtWithOrientation(songID: item.songId, imageID: item.imageId, isPortrait: item.isPortrait, song: song)
            markLocalCover(imageID: item.imageId, songID: item.songId, isPortrait: item.isPortrait)
        case .markDefect:
            haptic += 1
            defectTargetItem = item
        case .toggleLike:
            let nextRating = item.starred ? 0 : 5
            store.updateSongArtRating(imageID: item.imageId, rating: nextRating, songID: item.songId)
        case .saveToPhotos:
            Task { await saveToPhotos(item) }
        case .toggleArchive:
            let isArchived = item.archived == true
            Task { _ = await store.archiveSongArtImage(imageID: item.imageId, archived: !isArchived, songID: item.songId) }
        case .delete:
            pendingDeleteItem = item
        }
    }

    private func tileAspectRatio(for item: SongArtGalleryItem) -> CGFloat {
        if let w = item.width, let h = item.height, w > 0, h > 0 {
            return min(max(CGFloat(w) / CGFloat(h), 9.0 / 19.5), 16.0 / 9.0)
        }
        return item.isPortrait ? (9.0 / 16.0) : (3.0 / 2.0)
    }

    private var emptyStateView: some View {
        VStack(spacing: 8) {
            Image(systemName: "photo.artframe")
                .font(.system(size: 32, weight: .light))
                .foregroundStyle(YinqiTheme.tertiary)
            Text(emptyStateText)
                .font(.subheadline.weight(.medium))
                .foregroundStyle(YinqiTheme.secondary)
        }
        .frame(maxWidth: .infinity)
        .padding(.top, 64)
    }

    private var emptyStateText: String {
        if !trimmedSearch.isEmpty { return "没有找到匹配的曲绘" }
        if filterMode == .archived { return "暂无已隐藏曲绘" }
        if filterMode == .defects { return "暂无已标畸形曲绘" }
        if filterMode == .starred { return "还没有好评曲绘" }
        if orientationFilter == .portrait { return "还没有手机竖屏曲绘" }
        if orientationFilter == .landscape { return "还没有桌面横屏曲绘" }
        return "还没有曲绘"
    }

    private func reloadGallery(debounce: Bool) async {
        if debounce {
            try? await Task.sleep(for: .milliseconds(220))
            guard !Task.isCancelled else { return }
        }
        await store.loadSongArtGalleryFiltered(
            reset: true,
            filter: filterMode.rawValue,
            orientation: orientationFilter?.rawValue ?? "",
            style: selectedStyleKey,
            albumID: selectedAlbumID,
            query: trimmedSearch
        )
    }

    private func resolvedSong(for item: SongArtGalleryItem) -> Song {
        store.database.song(id: item.songId)
            ?? Song(id: item.songId, title: item.title, artist: item.artist, album: item.album, albumId: item.albumId)
    }

    private func playGallerySong(for item: SongArtGalleryItem) {
        guard !item.songId.isEmpty else {
            store.showToast("未关联歌曲，无法播放")
            return
        }
        var seen = Set<String>()
        let songs: [Song] = store.songArtGallery.compactMap { entry in
            guard !entry.songId.isEmpty, seen.insert(entry.songId).inserted else { return nil }
            return resolvedSong(for: entry)
        }
        if let idx = songs.firstIndex(where: { $0.id == item.songId }) {
            store.player.replaceQueue(songs, at: idx, playSource: "library")
        } else {
            store.player.replaceQueue([resolvedSong(for: item)], at: 0, playSource: "library")
        }
        store.selectActiveStory(nil, forSong: item.songId)
        store.preferredPlayerMode = .art
        store.isPlayerPopupOpen = true
    }

    private func saveToPhotos(_ item: SongArtGalleryItem) async {
        guard let fullURL = store.library.http.absoluteURL(path: item.url) else {
            store.showToast("图片地址无效")
            return
        }
        do {
            let uiImg = try await store.library.imagePipeline.image(for: fullURL)
            SongArtPhotoSaver.save(uiImg) { ok in
                store.showToast(ok ? "已保存到系统相册" : "保存相册失败，请检查相册权限")
            }
        } catch {
            store.showToast("下载原图失败，请稍后重试")
        }
    }

    private func markLocalCover(imageID: Int, songID: String, isPortrait: Bool) {
        store.songArtGallery = store.songArtGallery.map { entry in
            guard entry.songId == songID, entry.isPortrait == isPortrait else { return entry }
            return entry.withCoverFlag(entry.imageId == imageID)
        }
    }

    private func deleteGalleryItem(_ item: SongArtGalleryItem) async {
        let ok = await store.deleteSongArtImage(item.asSongArtImage, songID: item.songId)
        guard ok else { return }
        store.songArtGallery.removeAll { $0.imageId == item.imageId }
        store.songArtGalleryTotal = max(0, store.songArtGalleryTotal - 1)
    }
}

// MARK: - Batch Defect Sheet

private struct BatchSongArtDefectSheet: View {
    let count: Int
    let isSubmitting: Bool
    let onSubmit: ([String]) -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var selectedTags: Set<SongArtDefectTag> = []
    @State private var haptic = 0

    var body: some View {
        let defectRed = Color(red: 217 / 255, green: 56 / 255, blue: 72 / 255)
        NavigationStack {
            VStack(alignment: .leading, spacing: 16) {
                Text("为选中的 \(count) 张曲绘标记畸形并归档隐藏")
                    .font(.subheadline)
                    .foregroundStyle(YinqiTheme.secondary)

                SongArtFlowLayout(horizontalSpacing: 8, verticalSpacing: 8) {
                    ForEach(SongArtDefectTag.allCases) { tag in
                        let on = selectedTags.contains(tag)
                        Button {
                            haptic += 1
                            if on { selectedTags.remove(tag) } else { selectedTags.insert(tag) }
                        } label: {
                            Text(tag.label)
                                .font(.system(size: 13, weight: on ? .semibold : .medium))
                                .foregroundStyle(on ? .white : YinqiTheme.primary)
                                .padding(.horizontal, 12)
                                .padding(.vertical, 8)
                                .background(on ? defectRed : YinqiTheme.surfaceSubtle, in: .capsule)
                        }
                        .buttonStyle(.plain)
                    }
                }

                Spacer(minLength: 0)

                Button {
                    haptic += 1
                    onSubmit(SongArtDefectTag.allCases.filter { selectedTags.contains($0) }.map(\.rawValue))
                } label: {
                    HStack(spacing: 6) {
                        if isSubmitting { ProgressView().controlSize(.small).tint(.white) }
                        Text("标畸形并归档 \(count) 张")
                            .font(.subheadline.weight(.semibold))
                    }
                    .foregroundStyle(.white)
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 13)
                    .background(defectRed.opacity(selectedTags.isEmpty ? 0.36 : 1.0), in: .capsule)
                }
                .buttonStyle(.plain)
                .disabled(selectedTags.isEmpty || isSubmitting)
            }
            .padding(18)
            .navigationTitle("批量标畸形")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
            }
        }
        .sensoryFeedback(.impact(weight: .light), trigger: haptic)
    }
}

// MARK: - 120Hz Zoomable Song Art Lightbox

private struct SongArtLightboxSheet: View {
    let initialItem: SongArtGalleryItem
    let scopedSongID: String?
    let scopedItems: [SongArtGalleryItem]?
    let fallbackItems: [SongArtGalleryItem]
    let includeArchived: Bool
    let canHydrateFullSong: Bool
    @Bindable var store: YinqiStore
    var onActiveIDChange: (Int) -> Void = { _ in }
    var onRequestPlayAfterDismiss: () -> Void = {}

    @Environment(\.dismiss) private var dismiss

    @State private var selectedImageID: Int
    @State private var hydratedSongItems: [SongArtGalleryItem]? = nil
    @State private var chromeVisible = true
    @State private var isZoomed = false
    @State private var isEditingFraming = false
    @State private var draftCropTransform: ArtCropTransform = .identity
    @State private var showInlineRepair = false
    @State private var isSaving = false
    @State private var confirmDeleteCurrent = false
    @State private var showDefectSheet = false
    @State private var showCreationParams = false
    @State private var pendingNextAfterDefectID: Int? = nil
    @State private var didMutateGallery = false
    @State private var haptic = 0
    @GestureState private var pullDismissY: CGFloat = 0

    init(
        initialItem: SongArtGalleryItem,
        scopedSongID: String? = nil,
        scopedItems: [SongArtGalleryItem]? = nil,
        fallbackItems: [SongArtGalleryItem],
        includeArchived: Bool = false,
        canHydrateFullSong: Bool = true,
        store: YinqiStore,
        onActiveIDChange: @escaping (Int) -> Void = { _ in },
        onRequestPlayAfterDismiss: @escaping () -> Void = {}
    ) {
        self.initialItem = initialItem
        self.scopedSongID = scopedSongID
        self.scopedItems = scopedItems
        self.fallbackItems = fallbackItems
        self.includeArchived = includeArchived
        self.canHydrateFullSong = canHydrateFullSong
        self.store = store
        self.onActiveIDChange = onActiveIDChange
        self.onRequestPlayAfterDismiss = onRequestPlayAfterDismiss
        self._selectedImageID = State(initialValue: initialItem.imageId)
    }

    private var liveItems: [SongArtGalleryItem] {
        if let scopedSongID, !scopedSongID.isEmpty {
            let storeMatches = store.songArtGallery.filter { $0.songId == scopedSongID }
            if let hydrated = hydratedSongItems {
                let storeByID = Dictionary(uniqueKeysWithValues: storeMatches.map { ($0.imageId, $0) })
                return hydrated.map { h in storeByID[h.imageId] ?? h }
            }
            if !storeMatches.isEmpty { return storeMatches }
            if !didMutateGallery, let scopedItems, !scopedItems.isEmpty { return scopedItems }
            return []
        }
        let source = didMutateGallery ? store.songArtGallery : (store.songArtGallery.isEmpty ? fallbackItems : store.songArtGallery)
        return source
    }

    private var currentItem: SongArtGalleryItem {
        liveItems.first(where: { $0.imageId == selectedImageID }) ?? liveItems.first ?? initialItem
    }

    private var currentIndex: Int {
        liveItems.firstIndex(where: { $0.imageId == currentItem.imageId }) ?? 0
    }

    private var isCurrentCover: Bool {
        if currentItem.isCover == true { return true }
        if store.currentSongArtSongID == currentItem.songId {
            let coverID = currentItem.isPortrait ? store.currentPortraitSongArtCoverID : store.currentLandscapeSongArtCoverID
            return coverID == currentItem.imageId
        }
        return false
    }

    var body: some View {
        let dragProgress = min(1.0, max(0.0, pullDismissY / 260.0))
        ZStack {
            Color(red: 17 / 255, green: 17 / 255, blue: 16 / 255)
                .opacity(max(0.20, 1.0 - dragProgress * 0.72))
                .ignoresSafeArea()

            if isEditingFraming {
                framingCanvas(for: currentItem)
            } else {
                let items = liveItems
                let curIdx = currentIndex
                TabView(selection: $selectedImageID) {
                    ForEach(Array(items.enumerated()), id: \.element.imageId) { idx, pageItem in
                        Group {
                            if abs(idx - curIdx) <= 1 {
                                ZoomableLightboxImageView(
                                    thumbURL: store.library.http.absoluteURL(path: pageItem.thumbUrl ?? pageItem.url),
                                    fullURL: store.library.http.absoluteURL(path: pageItem.url),
                                    pipeline: store.library.imagePipeline,
                                    isActive: pageItem.imageId == selectedImageID,
                                    onSingleTap: {
                                        if !showInlineRepair {
                                            withAnimation(.easeOut(duration: 0.12)) {
                                                chromeVisible.toggle()
                                            }
                                        }
                                    },
                                    onZoomChange: { zoomed in
                                        if pageItem.imageId == selectedImageID {
                                            isZoomed = zoomed
                                        }
                                    }
                                )
                            } else {
                                Color.clear
                            }
                        }
                        .tag(pageItem.imageId)
                        .ignoresSafeArea()
                    }
                }
                .tabViewStyle(.page(indexDisplayMode: .never))
                .scrollDisabled(isZoomed)
                .ignoresSafeArea()
            }
        }
        .offset(y: pullDismissY)
        .scaleEffect(1.0 - dragProgress * 0.06)
        .simultaneousGesture(
            DragGesture(minimumDistance: 22)
                .updating($pullDismissY) { value, state, _ in
                    guard !isEditingFraming && !showInlineRepair && !isZoomed else { return }
                    guard value.translation.height > 0,
                          value.translation.height > abs(value.translation.width) * 1.45 else { return }
                    state = min(240, value.translation.height * 0.72)
                }
                .onEnded { value in
                    guard !isEditingFraming && !showInlineRepair && !isZoomed else { return }
                    guard value.translation.height > abs(value.translation.width) * 1.3 else { return }
                    if value.translation.height > 92 || value.predictedEndTranslation.height > 210 {
                        dismiss()
                    }
                }
        )
        .overlay(alignment: .top) {
            VStack(spacing: 8) {
                if chromeVisible && !isEditingFraming {
                    topBar
                        .transition(.opacity)
                }
                if let toast = store.toast {
                    ToastBannerView(toast: toast, store: store, darkSurface: true)
                        .transition(.opacity)
                }
            }
            .animation(.easeOut(duration: 0.16), value: store.toast?.id)
        }
        .overlay(alignment: .bottom) {
            if isEditingFraming {
                framingBottomBar
                    .transition(.opacity)
            } else if showInlineRepair {
                SongArtInlineRepairBar(
                    target: SongArtRepairTarget(
                        imageId: currentItem.imageId,
                        songId: currentItem.songId,
                        title: currentItem.title,
                        styleLabel: currentItem.styleLabel,
                        imagePath: currentItem.thumbUrl ?? currentItem.url,
                        isPortrait: currentItem.isPortrait,
                        styleKey: currentItem.styleKey
                    ),
                    store: store,
                    onFollowStyle: { styleKey in
                        followStyleAndRedraw(styleKey: styleKey, item: currentItem)
                    },
                    onDismiss: {
                        withAnimation(.snappy(duration: 0.18, extraBounce: 0)) {
                            showInlineRepair = false
                        }
                    }
                )
                .padding(.horizontal, 14)
                .padding(.bottom, 14)
                .transition(.opacity)
            } else if chromeVisible {
                bottomControls
                    .transition(.opacity)
            }
        }
        .interactiveDismissDisabled(isEditingFraming || showInlineRepair || isZoomed)
        .task {
            await hydrateScopedSongIfNeeded()
        }
        .onChange(of: selectedImageID) { _, nextID in
            isZoomed = false
            onActiveIDChange(nextID)
            if scopedSongID == nil && nextID == liveItems.last?.imageId {
                Task { await store.loadMoreSongArtGalleryIfNeeded() }
            }
        }
        .sheet(isPresented: $showDefectSheet) {
            let item = currentItem
            SongArtDefectSheet(
                imageID: item.imageId,
                songID: item.songId,
                initialRating: item.rating ?? 0,
                initialTasteTags: item.tasteTags,
                initialDefects: item.defectTags,
                store: store,
                onSavedFeedback: { newRating, newTaste, newDefects, archived in
                    didMutateGallery = true
                    if var hydrated = hydratedSongItems {
                        if archived && !includeArchived {
                            hydrated.removeAll { $0.imageId == item.imageId }
                        } else {
                            hydrated = hydrated.map {
                                $0.imageId == item.imageId
                                    ? $0.withFeedback(tasteTags: newTaste, defectTags: newDefects, rating: newRating, archived: archived ? true : nil)
                                    : $0
                            }
                        }
                        hydratedSongItems = hydrated
                    }
                    let remaining = liveItems
                    if remaining.isEmpty {
                        dismiss()
                    } else if !remaining.contains(where: { $0.imageId == item.imageId }) {
                        if let next = pendingNextAfterDefectID,
                           remaining.contains(where: { $0.imageId == next }) {
                            selectedImageID = next
                        } else if let first = remaining.first {
                            selectedImageID = first.imageId
                        } else {
                            dismiss()
                        }
                    }
                    pendingNextAfterDefectID = nil
                },
                onDismiss: {
                    showDefectSheet = false
                    pendingNextAfterDefectID = nil
                }
            )
            .presentationDetents([.height(550), .large])
            .presentationDragIndicator(.visible)
        }
        .sheet(isPresented: $showCreationParams) {
            let item = currentItem
            SongArtCreationParamsSheet(
                title: item.title,
                artist: item.artist,
                params: item.asSongArtImage.displayCreationParams
            )
            .preferredColorScheme(.dark)
            .presentationDetents([.medium, .large])
            .presentationDragIndicator(.visible)
        }
        .confirmationDialog("彻底删除这张曲绘？", isPresented: $confirmDeleteCurrent, titleVisibility: .visible) {
            Button("彻底删除", role: .destructive) {
                let target = currentItem
                Task { await performDelete(target) }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("将从本地与服务器永久物理删除，无法恢复。")
        }
        .sensoryFeedback(.impact(weight: .light), trigger: haptic)
        .environment(\.colorScheme, .dark)
        .preferredColorScheme(.dark)
    }

    private func hydrateScopedSongIfNeeded() async {
        guard canHydrateFullSong,
              let sid = scopedSongID, !sid.isEmpty, !store.isDemoMode,
              store.library.signedIn, store.player.network.isOnline else { return }
        let expected = scopedItems?.compactMap(\.songImageCount).max() ?? 0
        guard expected > (scopedItems?.count ?? 0) else { return }
        do {
            let res = try await store.library.authed {
                try await $0.fetchSongArtImages(songID: sid, includeArchived: includeArchived, token: $1)
            }
            let coverP = res.portraitCoverImageId ?? res.coverImageId
            let coverL = res.landscapeCoverImageId ?? res.coverImageId
            let existingByID = Dictionary(uniqueKeysWithValues: (scopedItems ?? []).map { ($0.imageId, $0) })
            let converted: [SongArtGalleryItem] = res.images.map { img in
                if let hit = existingByID[img.imageId] { return hit }
                let isCov = img.isPortrait ? (coverP == img.imageId) : (coverL == img.imageId)
                return SongArtGalleryItem(
                    imageId: img.imageId,
                    songId: sid,
                    title: initialItem.title,
                    artist: initialItem.artist,
                    album: initialItem.album,
                    url: img.url,
                    thumbUrl: img.thumbUrl,
                    width: img.width,
                    height: img.height,
                    styleLabel: img.styleLabel,
                    formLabel: img.formLabel,
                    creationParams: img.creationParams,
                    starred: img.starred ?? false,
                    orientation: img.orientation,
                    songImageCount: res.images.count,
                    styleKey: img.styleKey,
                    archived: img.archived,
                    isCover: isCov,
                    albumId: initialItem.albumId,
                    rating: img.rating,
                    defectTags: img.defectTags
                )
            }
            if !converted.isEmpty {
                hydratedSongItems = converted
            }
        } catch {
            // 保留已加载的本地子集
        }
    }

    // MARK: - Top Bar

    private var topBar: some View {
        let subtitle: String = {
            var parts: [String] = []
            if !currentItem.artist.isEmpty { parts.append(currentItem.artist) }
            if let form = currentItem.formLabel, !form.isEmpty { parts.append(form) }
            if let style = currentItem.styleLabel, !style.isEmpty { parts.append(style) }
            if parts.count <= 1 { parts.append(currentItem.isPortrait ? "竖屏" : "横屏") }
            return parts.joined(separator: " · ")
        }()

        return GlassEffectContainer(spacing: 10) {
            HStack(spacing: 10) {
                Button {
                    dismiss()
                } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundStyle(YinqiTheme.warmWhite)
                        .frame(width: 38, height: 38)
                        .glassEffect(.regular.interactive(), in: .circle)
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("关闭")

                Spacer(minLength: 8)

                HStack(spacing: 8) {
                    VStack(alignment: .trailing, spacing: 1) {
                        Text(currentItem.title.isEmpty ? "曲绘作品" : currentItem.title)
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(YinqiTheme.warmWhite.opacity(0.95))
                            .lineLimit(1)
                        Text(subtitle)
                            .font(.caption2)
                            .foregroundStyle(YinqiTheme.warmWhite.opacity(0.68))
                            .lineLimit(1)
                    }
                    if liveItems.count > 1 {
                        Text("\(currentIndex + 1)/\(liveItems.count)")
                            .font(.caption2.weight(.semibold).monospacedDigit())
                            .foregroundStyle(YinqiTheme.warmWhite.opacity(0.62))
                    }
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 6)
                .glassEffect(.regular, in: .capsule)

                Button {
                    showCreationParams = true
                } label: {
                    Image(systemName: "info.circle")
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundStyle(YinqiTheme.warmWhite)
                        .frame(width: 38, height: 38)
                        .glassEffect(.regular.interactive(), in: .circle)
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("创作参数")
            }
        }
        .padding(.horizontal, 14)
        .padding(.top, 8)
    }

    // MARK: - Bottom Action Capsule (「听歌」提升至一级首位)

    private var bottomControls: some View {
        let defectRed = Color(red: 1.0, green: 0.44, blue: 0.48)
        return GlassEffectContainer(spacing: 10) {
            HStack(spacing: 2) {
                dockButton(icon: "play.fill", label: "听这首", tint: YinqiTheme.amberOnDark) {
                    haptic += 1
                    playCurrentAndClose()
                }

                dockButton(
                    icon: isCurrentCover ? "star.fill" : "star",
                    label: isCurrentCover ? "主封面" : "设封面",
                    tint: isCurrentCover ? YinqiTheme.amberOnDark : nil
                ) {
                    haptic += 1
                    pinCurrentAsCover()
                }

                let hasDefects = !currentItem.defectTags.isEmpty
                let currentRating = currentItem.rating ?? 0
                dockButton(
                    icon: hasDefects ? "flag.fill" : "flag",
                    label: hasDefects ? "畸形(\(currentItem.defectTags.count))" : (currentRating > 0 ? "★ \(currentRating)" : "评价/畸形"),
                    tint: hasDefects ? defectRed : (currentRating >= 4 ? YinqiTheme.amberOnDark : nil)
                ) {
                    haptic += 1
                    pendingNextAfterDefectID = adjacentItemID(afterRemoving: currentItem.imageId)
                    showDefectSheet = true
                }

                dockButton(icon: "wand.and.stars", label: "修补", tint: nil) {
                    haptic += 1
                    withAnimation(.snappy(duration: 0.18, extraBounce: 0)) {
                        showInlineRepair = true
                    }
                }

                moreMenuButton
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 7)
            .glassEffect(.regular.interactive(), in: .capsule)
        }
        .padding(.horizontal, 16)
        .padding(.bottom, 16)
    }

    private func dockButton(icon: String, label: String, tint: Color?, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            VStack(spacing: 3) {
                Image(systemName: icon)
                    .font(.system(size: 16, weight: .medium))
                Text(label)
                    .font(.system(size: 10, weight: .medium))
            }
            .foregroundStyle(tint ?? YinqiTheme.warmWhite.opacity(0.92))
            .frame(maxWidth: .infinity)
            .frame(minHeight: 44)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private var moreMenuButton: some View {
        let isArchived = currentItem.archived == true
        return Menu {
            Button {
                haptic += 1
                draftCropTransform = store.artCropTransform(for: currentItem.imageId)
                withAnimation(.snappy(duration: 0.18, extraBounce: 0)) {
                    isEditingFraming = true
                }
            } label: {
                Label("调整构图", systemImage: "crop")
            }

            Button {
                Task { await saveCurrentToPhotos() }
            } label: {
                Label(isSaving ? "正在保存…" : "存到相册", systemImage: "square.and.arrow.down")
            }
            .disabled(isSaving)

            Button {
                Task { await addCurrentToDeck() }
            } label: {
                Label("设为角色参考图", systemImage: "person.crop.rectangle.stack")
            }

            Button {
                Task { await archiveCurrent(archived: !isArchived) }
            } label: {
                Label(isArchived ? "恢复显示" : "归档隐藏", systemImage: isArchived ? "eye" : "eye.slash")
            }

            Divider()

            Button(role: .destructive) {
                confirmDeleteCurrent = true
            } label: {
                Label("彻底删除", systemImage: "trash")
            }
        } label: {
            VStack(spacing: 3) {
                Image(systemName: "ellipsis")
                    .font(.system(size: 16, weight: .medium))
                Text("更多")
                    .font(.system(size: 10, weight: .medium))
            }
            .foregroundStyle(YinqiTheme.warmWhite.opacity(0.92))
            .frame(maxWidth: .infinity)
            .frame(minHeight: 44)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("更多操作")
    }

    // MARK: - Framing Editor

    private func framingCanvas(for item: SongArtGalleryItem) -> some View {
        GeometryReader { geo in
            let canvasSize = geo.size
            let fullURL = store.library.http.absoluteURL(path: item.url)
            let fallbackSize = CGSize(
                width: CGFloat(max(1, item.width ?? Int(canvasSize.width))),
                height: CGFloat(max(1, item.height ?? Int(canvasSize.height)))
            )
            ZStack {
                if let fullURL {
                    LazyImage(url: fullURL) { state in
                        if let img = state.image {
                            let natural = state.imageContainer?.image.size ?? fallbackSize
                            let layout = draftCropTransform.layout(imageSize: natural, canvasSize: canvasSize)
                            img
                                .resizable()
                                .frame(width: layout.renderedSize.width, height: layout.renderedSize.height)
                                .offset(layout.offset)
                        }
                    }
                    .pipeline(store.library.imagePipeline)
                }

                VStack {
                    Spacer()
                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                        .strokeBorder(style: StrokeStyle(lineWidth: 1, dash: [5, 5]))
                        .foregroundStyle(.white.opacity(0.28))
                        .frame(width: canvasSize.width * 0.84, height: min(140, canvasSize.height * 0.18))
                        .padding(.bottom, 136)
                }
                .allowsHitTesting(false)

                SongArtFrameEditorSurface(
                    art: item.asSongArtImage,
                    canvasSize: canvasSize,
                    draftTransform: $draftCropTransform
                )
            }
            .frame(width: canvasSize.width, height: canvasSize.height)
            .ignoresSafeArea()
        }
        .ignoresSafeArea()
    }

    private var framingBottomBar: some View {
        HStack(spacing: 12) {
            Text(String(format: "%.1f×", draftCropTransform.scale))
                .font(.caption.weight(.semibold).monospacedDigit())
                .foregroundStyle(YinqiTheme.warmWhite.opacity(0.84))
                .padding(.horizontal, 10)

            Button("重置") {
                haptic += 1
                withAnimation(.snappy(duration: 0.20, extraBounce: 0)) {
                    draftCropTransform = .identity
                }
            }
            .font(.subheadline.weight(.medium))
            .foregroundStyle(YinqiTheme.warmWhite.opacity(draftCropTransform.isIdentity ? 0.38 : 0.92))
            .disabled(draftCropTransform.isIdentity)

            Button("取消") {
                withAnimation(.snappy(duration: 0.20, extraBounce: 0)) {
                    isEditingFraming = false
                }
            }
            .font(.subheadline.weight(.medium))
            .foregroundStyle(YinqiTheme.warmWhite.opacity(0.76))

            Button("完成") {
                haptic += 1
                store.setArtCropTransform(draftCropTransform, for: currentItem.imageId)
                store.showToast(draftCropTransform.isIdentity ? "已恢复默认构图" : "已保存这张曲绘的构图")
                withAnimation(.snappy(duration: 0.20, extraBounce: 0)) {
                    isEditingFraming = false
                }
            }
            .font(.subheadline.weight(.semibold))
            .foregroundStyle(YinqiTheme.ink)
            .padding(.horizontal, 16)
            .padding(.vertical, 8)
            .background(YinqiTheme.amberOnDark, in: .capsule)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 8)
        .glassEffect(.regular.interactive(), in: .capsule)
        .padding(.bottom, 18)
    }

    // MARK: - Actions

    private func resolvedSong(for item: SongArtGalleryItem) -> Song {
        store.database.song(id: item.songId)
            ?? Song(id: item.songId, title: item.title, artist: item.artist, album: item.album, albumId: item.albumId)
    }

    private func pinCurrentAsCover() {
        let item = currentItem
        let song = resolvedSong(for: item)
        store.pinSongArtWithOrientation(songID: item.songId, imageID: item.imageId, isPortrait: item.isPortrait, song: song)
        store.songArtGallery = store.songArtGallery.map { entry in
            guard entry.songId == item.songId, entry.isPortrait == item.isPortrait else { return entry }
            return entry.withCoverFlag(entry.imageId == item.imageId)
        }
        if let hydrated = hydratedSongItems {
            hydratedSongItems = hydrated.map { entry in
                guard entry.songId == item.songId, entry.isPortrait == item.isPortrait else { return entry }
                return entry.withCoverFlag(entry.imageId == item.imageId)
            }
        }
    }

    private func playCurrentAndClose() {
        let item = currentItem
        guard !item.songId.isEmpty else {
            store.showToast("未关联歌曲，无法播放")
            return
        }
        let source = store.songArtGallery.isEmpty ? liveItems : store.songArtGallery
        var seen = Set<String>()
        let songs: [Song] = source.compactMap { entry in
            guard !entry.songId.isEmpty, seen.insert(entry.songId).inserted else { return nil }
            return resolvedSong(for: entry)
        }
        if let idx = songs.firstIndex(where: { $0.id == item.songId }) {
            store.player.replaceQueue(songs, at: idx, playSource: "library")
        } else {
            store.player.replaceQueue([resolvedSong(for: item)], at: 0, playSource: "library")
        }
        onRequestPlayAfterDismiss()
        dismiss()
    }

    private func saveCurrentToPhotos() async {
        guard let fullURL = store.library.http.absoluteURL(path: currentItem.url) else {
            store.showToast("图片地址无效")
            return
        }
        guard !isSaving else { return }
        isSaving = true
        defer { isSaving = false }
        do {
            let uiImg = try await store.library.imagePipeline.image(for: fullURL)
            SongArtPhotoSaver.save(uiImg) { ok in
                store.showToast(ok ? "已保存到系统相册" : "保存相册失败，请检查相册权限")
            }
        } catch {
            store.showToast("下载原图失败，请稍后重试")
        }
    }

    private func addCurrentToDeck() async {
        let item = currentItem
        let song = resolvedSong(for: item)
        if store.currentSongArtDeck?.songId != song.id {
            await store.loadSongArtDeck(for: song)
        }
        let existingActive = store.currentSongArtDeck?.active
        var nextIDs = existingActive?.imageIds ?? []
        if !nextIDs.contains(item.imageId) {
            if nextIDs.count >= SongArtDeckResponse.maxLockedLooks {
                nextIDs.removeFirst()
            }
            nextIDs.append(item.imageId)
        }
        let scope = existingActive?.scope == "artist" ? "artist" : "song"
        let charName = existingActive?.characterName ?? ""
        let urls = nextIDs.compactMap { id in
            liveItems.first(where: { $0.imageId == id })?.url
        }
        _ = await store.saveSongArtDeck(
            for: song,
            scope: scope,
            characterName: charName,
            imageIDs: nextIDs,
            imageURLs: urls.isEmpty ? [item.url] : urls
        )
    }

    private func archiveCurrent(archived: Bool) async {
        let target = currentItem
        let fallbackNext = adjacentItemID(afterRemoving: target.imageId)
        let ok = await store.archiveSongArtImage(imageID: target.imageId, archived: archived, songID: target.songId)
        guard ok else { return }
        didMutateGallery = true
        if var hydrated = hydratedSongItems, archived != includeArchived {
            hydrated.removeAll { $0.imageId == target.imageId }
            hydratedSongItems = hydrated
        }
        let remaining = liveItems
        if remaining.isEmpty {
            dismiss()
        } else if !remaining.contains(where: { $0.imageId == target.imageId }) {
            if let next = fallbackNext, remaining.contains(where: { $0.imageId == next }) {
                selectedImageID = next
            } else if let first = remaining.first {
                selectedImageID = first.imageId
            }
        }
    }

    private func performDelete(_ target: SongArtGalleryItem) async {
        let fallbackNext = adjacentItemID(afterRemoving: target.imageId)
        let ok = await store.deleteSongArtImage(target.asSongArtImage, songID: target.songId)
        guard ok else { return }
        didMutateGallery = true
        store.songArtGallery.removeAll { $0.imageId == target.imageId }
        store.songArtGalleryTotal = max(0, store.songArtGalleryTotal - 1)
        if var hydrated = hydratedSongItems {
            hydrated.removeAll { $0.imageId == target.imageId }
            hydratedSongItems = hydrated
        }
        let remaining = liveItems
        if remaining.isEmpty {
            dismiss()
        } else if let next = fallbackNext, remaining.contains(where: { $0.imageId == next }) {
            selectedImageID = next
        } else if let first = remaining.first {
            selectedImageID = first.imageId
        }
    }

    private func adjacentItemID(afterRemoving imageID: Int) -> Int? {
        let items = liveItems
        guard let idx = items.firstIndex(where: { $0.imageId == imageID }) else { return items.first?.imageId }
        if idx + 1 < items.count { return items[idx + 1].imageId }
        if idx > 0 { return items[idx - 1].imageId }
        return nil
    }

    private func followStyleAndRedraw(styleKey: String, item: SongArtGalleryItem) {
        let song = resolvedSong(for: item)
        let preset: SongArtAspectPreset = item.isPortrait ? .mobileFull : .desktop3x2
        withAnimation(.snappy(duration: 0.18, extraBounce: 0)) {
            showInlineRepair = false
        }
        Task {
            _ = await store.submitCreatorDraw(
                for: song,
                mode: .single,
                styleMode: "preset",
                styleKey: styleKey,
                preset: preset
            )
        }
    }
}

// MARK: - Photos Saver Helper

enum SongArtPhotoSaver {
    @MainActor
    static func save(_ image: UIImage, completion: @escaping @MainActor (Bool) -> Void) {
        let box = SaverDelegate(completion: completion)
        box.retainSelf = box
        UIImageWriteToSavedPhotosAlbum(image, box, #selector(SaverDelegate.didSave(_:error:contextInfo:)), nil)
    }

    private final class SaverDelegate: NSObject {
        var retainSelf: SaverDelegate?
        let completion: @MainActor (Bool) -> Void
        init(completion: @escaping @MainActor (Bool) -> Void) { self.completion = completion }

        @objc func didSave(_ image: UIImage, error: NSError?, contextInfo: UnsafeRawPointer?) {
            let ok = (error == nil)
            Task { @MainActor in
                self.completion(ok)
                self.retainSelf = nil
            }
        }
    }
}
