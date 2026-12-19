import AppKit
import Nuke
import NukeUI
import SwiftUI
import UniformTypeIdentifiers

// MARK: - Gallery View Mode & Song Stack Models

enum MacArtGalleryViewMode: String, CaseIterable, Identifiable {
    case masonry
    case bySong

    var id: String { rawValue }
    var label: String {
        switch self {
        case .masonry: "瀑布流"
        case .bySong: "按曲目"
        }
    }
    var icon: String {
        switch self {
        case .masonry: "rectangle.3.group"
        case .bySong: "square.stack.3d.up"
        }
    }
}

private struct MacArtSongStack: Identifiable, Equatable {
    let songId: String
    let title: String
    let artist: String
    let album: String
    let leadItem: SongArtGalleryItem
    let previewItems: [SongArtGalleryItem]
    let items: [SongArtGalleryItem]
    let totalCount: Int
    let hasCover: Bool
    let defectCount: Int

    var id: String { songId.isEmpty ? "img-\(leadItem.imageId)" : songId }
}

private struct MacArtPreviewLaunch: Identifiable {
    let id = UUID()
    let initial: SongArtGalleryItem
    let scopedSongID: String?
    let scopedItems: [SongArtGalleryItem]?
}

// MARK: - Flagship PinPix-Style macOS Song Art Gallery

struct MacArtGallery: View {
    let store: YinqiStore
    var onOpenArtStage: ((Int?) -> Void)? = nil

    @State private var viewMode: MacArtGalleryViewMode = .masonry
    @State private var query = SongArtGalleryQuery(orientation: "")
    @State private var previewLaunch: MacArtPreviewLaunch?
    @State private var feedbackTarget: SongArtGalleryItem?
    @State private var studioTarget: (song: Song, source: SongArtImage?)?
    @State private var pendingDeleteItem: SongArtGalleryItem?

    // Batch Organize Mode
    @State private var isBatchSelecting = false
    @State private var batchSelectedIDs = Set<Int>()
    @State private var isRunningBatch = false
    @State private var batchProgressText = ""
    @State private var showBatchDefectSheet = false
    @State private var confirmBatchDelete = false

    private var effectiveViewMode: MacArtGalleryViewMode {
        isBatchSelecting ? .masonry : viewMode
    }

    private var facets: SongArtGalleryFacets? { store.songArtGalleryFacets }

    private var styleChoices: [(key: String, label: String, count: Int?)] {
        if let list = facets?.styles, !list.isEmpty {
            return list.map { ($0.styleKey, $0.styleLabel, $0.count) }
        }
        let catalog = store.songArtSettings?.styleCatalog ?? []
        let source = catalog.isEmpty ? SongArtStyleFamily.allDefaultCatalog : catalog
        return source.map { ($0.key, $0.label, nil) }
    }

    private var artistChoices: [SongArtGalleryArtistFacet] {
        facets?.artists ?? []
    }

    private var albumChoices: [SongArtGalleryAlbumFacet] {
        facets?.albums ?? []
    }

    private var hasActiveExtraFilters: Bool {
        query.filter != "all"
            || !query.style.isEmpty
            || !query.artist.isEmpty
            || !query.albumID.isEmpty
            || !query.query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    private var totalDisplayCount: Int {
        max(store.songArtGalleryTotal, store.songArtGallery.count)
    }

    private var songStacks: [MacArtSongStack] {
        var order: [String] = []
        var grouped: [String: [SongArtGalleryItem]] = [:]
        for item in store.songArtGallery {
            let key = item.songId.isEmpty ? "single-\(item.imageId)" : item.songId
            if grouped[key] == nil { order.append(key) }
            grouped[key, default: []].append(item)
        }
        return order.compactMap { key in
            guard let list = grouped[key], let first = list.first else { return nil }
            let lead = list.first(where: { $0.isCover == true })
                ?? list.max(by: { ($0.rating ?? 0) < ($1.rating ?? 0) })
                ?? first
            let maxReported = list.compactMap(\.songImageCount).max() ?? list.count
            let totalCount = (query.filter == "all" && query.orientation.isEmpty && query.style.isEmpty)
                ? max(list.count, maxReported)
                : list.count
            let others = list.filter { $0.imageId != lead.imageId }
            let previewItems = [lead] + Array(others.prefix(2))
            return MacArtSongStack(
                songId: first.songId,
                title: lead.title.isEmpty ? "曲绘作品" : lead.title,
                artist: lead.artist,
                album: lead.album,
                leadItem: lead,
                previewItems: previewItems,
                items: list,
                totalCount: totalCount,
                hasCover: list.contains(where: { $0.isCover == true }),
                defectCount: list.filter { !$0.defectTags.isEmpty }.count
            )
        }
    }

    var body: some View {
        ZStack(alignment: .bottom) {
            VStack(alignment: .leading, spacing: 14) {
                headerRow
                filterStrip

                if store.galleryLoadFailed {
                    HStack(spacing: 10) {
                        Image(systemName: "exclamationmark.triangle")
                            .foregroundStyle(YinqiTheme.secondary)
                        Text("画册未能刷新，请检查网络连接")
                            .font(.system(size: 12.5))
                            .foregroundStyle(YinqiTheme.secondary)
                        Button("重试") { Task { await reload() } }
                            .font(.system(size: 12.5, weight: .semibold))
                            .foregroundStyle(YinqiTheme.primary)
                            .padding(.horizontal, 12)
                            .frame(height: 26)
                            .background(YinqiTheme.buttonSoft, in: Capsule())
                            .buttonStyle(.plain)
                    }
                    .padding(.vertical, 4)
                }

                ScrollView {
                    if effectiveViewMode == .bySong {
                        bySongStackGrid
                    } else {
                        masonryWaterfallGrid
                    }

                    if store.songArtGalleryNextOffset != nil && !store.galleryLoadFailed {
                        ProgressView()
                            .controlSize(.small)
                            .padding(.vertical, 20)
                            .task(id: store.songArtGalleryNextOffset) {
                                guard query == store.lastGalleryQuery else { return }
                                await store.loadMoreSongArtGalleryIfNeeded()
                            }
                    }

                    Color.clear.frame(height: isBatchSelecting ? 140 : 100)
                }
                .scrollIndicators(.hidden)
                .overlay {
                    if store.isLoadingSongArtGallery && store.songArtGallery.isEmpty {
                        ProgressView()
                    } else if store.songArtGallery.isEmpty && !store.galleryLoadFailed {
                        emptyGalleryState
                    }
                }
            }
            .padding(.horizontal, 36)
            .padding(.top, 44)
            .background(YinqiTheme.canvas)

            if isBatchSelecting {
                batchOrganizeFloatingBar
                    .padding(.bottom, 22)
                    .transition(.opacity.combined(with: .move(edge: .bottom)))
            }
        }
        .animation(.easeOut(duration: 0.16), value: isBatchSelecting)
        .task(id: query) {
            batchSelectedIDs.removeAll()
            do { try await Task.sleep(for: .milliseconds(220)) } catch { return }
            await reload()
            if store.songArtGallery.isEmpty && isBatchSelecting {
                isBatchSelecting = false
            }
        }
        .sheet(item: $previewLaunch) { launch in
            MacArtPreview(
                store: store,
                initial: launch.initial,
                scopedSongID: launch.scopedSongID,
                scopedItems: launch.scopedItems,
                includeArchived: query.filter == "archived",
                onOpenArtStage: onOpenArtStage
            )
        }
        .sheet(item: $feedbackTarget) { target in
            MacArtFeedbackSheet(
                store: store,
                imageID: target.imageId,
                songID: target.songId,
                title: target.title,
                subtitle: target.styleLabel ?? target.artist,
                imagePath: target.thumbUrl ?? target.url,
                initialRating: target.rating ?? 0,
                initialTasteTags: target.tasteTags,
                initialDefects: target.defectTags
            )
        }
        .sheet(isPresented: Binding(
            get: { studioTarget != nil },
            set: { if !$0 { studioTarget = nil } }
        )) {
            if let target = studioTarget {
                MacArtStudio(store: store, song: target.song, source: target.source)
            }
        }
        .sheet(isPresented: $showBatchDefectSheet) {
            MacBatchDefectSheet(
                count: batchSelectedIDs.count,
                isSubmitting: isRunningBatch
            ) { tags in
                Task { await runBatchDefects(tags: tags) }
            }
        }
        .confirmationDialog(
            "确定永久删除这张曲绘吗？",
            isPresented: Binding(
                get: { pendingDeleteItem != nil },
                set: { if !$0 { pendingDeleteItem = nil } }
            ),
            titleVisibility: .visible
        ) {
            if let target = pendingDeleteItem {
                Button("永久删除", role: .destructive) {
                    pendingDeleteItem = nil
                    Task { _ = await store.deleteSongArtImage(target.asSongArtImage, songID: target.songId) }
                }
            }
            Button("取消", role: .cancel) { pendingDeleteItem = nil }
        } message: {
            Text("将从本地与服务器永久删除，无法恢复。")
        }
        .confirmationDialog(
            "确定永久删除选中的 \(batchSelectedIDs.count) 张曲绘吗？",
            isPresented: $confirmBatchDelete,
            titleVisibility: .visible
        ) {
            Button("永久删除 \(batchSelectedIDs.count) 张", role: .destructive) {
                Task { await runBatchDelete() }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("将从本地与服务器永久删除，无法恢复。")
        }
    }

    // MARK: - Editorial Header & Multi-Dimensional Filters

    private var headerRow: some View {
        HStack(alignment: .center, spacing: 12) {
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                Text("曲绘画册")
                    .font(.system(size: 32, weight: .bold))
                    .tracking(-0.7)
                    .foregroundStyle(YinqiTheme.primary)
                if totalDisplayCount > 0 {
                    Text("\(totalDisplayCount) 张")
                        .font(.system(size: 13, weight: .medium).monospacedDigit())
                        .foregroundStyle(YinqiTheme.secondary)
                }
            }

            Spacer(minLength: 10)

            // View mode switch (Masonry / By Song)
            if !isBatchSelecting {
                HStack(spacing: 2) {
                    ForEach(MacArtGalleryViewMode.allCases) { mode in
                        let active = viewMode == mode
                        Button {
                            withAnimation(.easeOut(duration: 0.15)) { viewMode = mode }
                        } label: {
                            Label(mode.label, systemImage: mode.icon)
                                .font(.system(size: 12, weight: active ? .semibold : .medium))
                                .foregroundStyle(active ? YinqiTheme.primaryButtonFg : YinqiTheme.secondary)
                                .padding(.horizontal, 10)
                                .frame(height: 26)
                                .background(active ? YinqiTheme.primaryButtonBg : .clear, in: Capsule())
                        }
                        .buttonStyle(.plain)
                    }
                }
                .padding(3)
                .background(YinqiTheme.buttonSoft, in: Capsule())
            }

            // Gallery Radio button
            if !isBatchSelecting && !store.songArtGallery.isEmpty && query.filter != "defects" && query.filter != "archived" {
                Button {
                    playGalleryRadio()
                } label: {
                    Label("画展电台", systemImage: "play.fill")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(YinqiTheme.primaryButtonFg)
                        .padding(.horizontal, 13)
                        .frame(height: 32)
                        .background(YinqiTheme.primaryButtonBg, in: Capsule())
                }
                .buttonStyle(.plain)
                .help("按当前筛选画册开启沉浸画展电台")
            }

            // Batch Organize toggle
            if isBatchSelecting || !store.songArtGallery.isEmpty {
                Button {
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
                    Label(isBatchSelecting ? "完成整理" : "整理", systemImage: isBatchSelecting ? "checkmark" : "checkmark.circle")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(isBatchSelecting ? YinqiTheme.primaryButtonFg : YinqiTheme.primary)
                        .padding(.horizontal, 12)
                        .frame(height: 32)
                        .background(isBatchSelecting ? YinqiTheme.amber : YinqiTheme.buttonSoft, in: Capsule())
                }
                .buttonStyle(.plain)
            }

            // Search bar
            HStack(spacing: 6) {
                Image(systemName: "magnifyingglass")
                    .font(.system(size: 11.5))
                    .foregroundStyle(YinqiTheme.secondary)
                TextField("搜索歌曲、艺人或画风", text: $query.query)
                    .textFieldStyle(.plain)
                    .font(.system(size: 12.5))
                if !query.query.isEmpty {
                    Button { query.query = "" } label: {
                        Image(systemName: "xmark.circle.fill")
                            .font(.system(size: 11.5))
                            .foregroundStyle(YinqiTheme.tertiary)
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.horizontal, 11)
            .frame(width: 214, height: 32)
            .background(YinqiTheme.surfaceSubtle, in: Capsule())
        }
    }

    private var filterStrip: some View {
        let counts = facets?.counts
        let filters: [(tag: String, label: String, count: Int?)] = [
            ("all", "作品", counts?.all),
            ("starred", "收藏", counts?.starred),
            ("defects", "待修补", counts?.defects),
            ("archived", "已归档", counts?.archived)
        ]

        return HStack(spacing: 7) {
            ForEach(filters, id: \.tag) { item in
                let active = query.filter == item.tag
                Button {
                    query.filter = item.tag
                } label: {
                    HStack(spacing: 4) {
                        Text(item.label)
                        if let c = item.count, c > 0 {
                            Text("\(c)")
                                .font(.system(size: 10.5, weight: .medium).monospacedDigit())
                                .opacity(active ? 0.80 : 0.62)
                        }
                    }
                    .font(.system(size: 12, weight: active ? .semibold : .medium))
                    .foregroundStyle(active ? YinqiTheme.primaryButtonFg : YinqiTheme.secondary)
                    .padding(.horizontal, 12)
                    .frame(height: 28)
                    .background(active ? YinqiTheme.primaryButtonBg : YinqiTheme.buttonSoft, in: Capsule())
                }
                .buttonStyle(.plain)
            }

            Spacer(minLength: 8)

            // Style Facet Filter
            let styleActive = !query.style.isEmpty
            Menu {
                Button { query.style = "" } label: {
                    if query.style.isEmpty { Label("全部画风", systemImage: "checkmark") } else { Text("全部画风") }
                }
                Divider()
                ForEach(styleChoices, id: \.key) { st in
                    Button {
                        query.style = st.key
                    } label: {
                        let text = st.count.map { "\(st.label) (\($0))" } ?? st.label
                        if query.style == st.key { Label(text, systemImage: "checkmark") } else { Text(text) }
                    }
                }
            } label: {
                let currentLabel = styleChoices.first { $0.key == query.style }?.label ?? "画风"
                facetPillLabel(label: styleActive ? currentLabel : "画风", icon: "paintpalette", active: styleActive)
            }
            .menuStyle(.borderlessButton)
            .menuIndicator(.hidden)
            .fixedSize()
            .padding(.horizontal, 11)
            .frame(height: 28)
            .background(styleActive ? YinqiTheme.primaryButtonBg : YinqiTheme.buttonSoft, in: Capsule())

            // Artist Facet Filter
            if !artistChoices.isEmpty || !query.artist.isEmpty {
                let artistActive = !query.artist.isEmpty
                Menu {
                    Button { query.artist = "" } label: {
                        if query.artist.isEmpty { Label("全部艺人", systemImage: "checkmark") } else { Text("全部艺人") }
                    }
                    Divider()
                    ForEach(artistChoices) { item in
                        Button {
                            query.artist = item.artist
                        } label: {
                            let text = "\(item.artist) (\(item.count))"
                            if query.artist == item.artist { Label(text, systemImage: "checkmark") } else { Text(text) }
                        }
                    }
                } label: {
                    facetPillLabel(label: artistActive ? query.artist : "艺人", icon: "music.mic", active: artistActive)
                }
                .menuStyle(.borderlessButton)
                .menuIndicator(.hidden)
                .fixedSize()
                .padding(.horizontal, 11)
                .frame(height: 28)
                .background(artistActive ? YinqiTheme.primaryButtonBg : YinqiTheme.buttonSoft, in: Capsule())
            }

            // Album Facet Filter
            if !albumChoices.isEmpty || !query.albumID.isEmpty {
                let albumActive = !query.albumID.isEmpty
                Menu {
                    Button { query.albumID = "" } label: {
                        if query.albumID.isEmpty { Label("全部专辑", systemImage: "checkmark") } else { Text("全部专辑") }
                    }
                    Divider()
                    ForEach(albumChoices) { item in
                        Button {
                            query.albumID = item.albumKey
                        } label: {
                            let text = "\(item.album) (\(item.count))"
                            if query.albumID == item.albumKey { Label(text, systemImage: "checkmark") } else { Text(text) }
                        }
                    }
                } label: {
                    let currentLabel = albumChoices.first { $0.albumKey == query.albumID }?.album ?? "专辑"
                    facetPillLabel(label: albumActive ? currentLabel : "专辑", icon: "square.stack", active: albumActive)
                }
                .menuStyle(.borderlessButton)
                .menuIndicator(.hidden)
                .fixedSize()
                .padding(.horizontal, 11)
                .frame(height: 28)
                .background(albumActive ? YinqiTheme.primaryButtonBg : YinqiTheme.buttonSoft, in: Capsule())
            }

            // Orientation Filter
            let orientActive = !query.orientation.isEmpty
            Menu {
                Button { query.orientation = "" } label: {
                    if query.orientation.isEmpty { Label("全部方向", systemImage: "checkmark") } else { Text("全部方向") }
                }
                Button { query.orientation = "landscape" } label: {
                    if query.orientation == "landscape" { Label("横图", systemImage: "checkmark") } else { Text("横图") }
                }
                Button { query.orientation = "portrait" } label: {
                    if query.orientation == "portrait" { Label("竖图", systemImage: "checkmark") } else { Text("竖图") }
                }
            } label: {
                let label = query.orientation == "landscape" ? "横图" : (query.orientation == "portrait" ? "竖图" : "全部方向")
                facetPillLabel(label: label, icon: "aspectratio", active: orientActive)
            }
            .menuStyle(.borderlessButton)
            .menuIndicator(.hidden)
            .fixedSize()
            .padding(.horizontal, 11)
            .frame(height: 28)
            .background(orientActive ? YinqiTheme.primaryButtonBg : YinqiTheme.buttonSoft, in: Capsule())

            if hasActiveExtraFilters {
                Button {
                    query.filter = "all"
                    query.style = ""
                    query.artist = ""
                    query.albumID = ""
                    query.query = ""
                } label: {
                    Image(systemName: "arrow.counterclockwise")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(YinqiTheme.secondary)
                        .frame(width: 28, height: 28)
                        .background(YinqiTheme.buttonSoft, in: Circle())
                }
                .buttonStyle(.plain)
                .help("重置筛选条件")
            }
        }
    }

    private func facetPillLabel(label: String, icon: String, active: Bool) -> some View {
        HStack(spacing: 4) {
            Image(systemName: icon)
                .font(.system(size: 10.5, weight: .medium))
            Text(label)
                .lineLimit(1)
            Image(systemName: "chevron.down")
                .font(.system(size: 8.5, weight: .bold))
                .opacity(0.65)
        }
        .font(.system(size: 12, weight: active ? .semibold : .medium))
        .foregroundStyle(active ? YinqiTheme.primaryButtonFg : YinqiTheme.secondary)
    }

    // MARK: - 1. True Adaptive Waterfall Masonry Grid

    private var masonryWaterfallGrid: some View {
        MacMasonryLayout(spacing: 10, minColumnWidth: 212, maxColumns: 5) {
            ForEach(store.songArtGallery) { item in
                let ratio = Self.tileAspectRatio(for: item)
                MacPinPixArtTile(
                    store: store,
                    item: item,
                    isSelecting: isBatchSelecting,
                    isSelected: batchSelectedIDs.contains(item.imageId),
                    onOpen: {
                        if isBatchSelecting {
                            toggleBatchSelect(item.imageId)
                        } else {
                            previewLaunch = MacArtPreviewLaunch(initial: item, scopedSongID: nil, scopedItems: nil)
                        }
                    },
                    onPlaySong: { playSong(for: item) },
                    onQuickRate: { feedbackTarget = item }
                )
                .macMasonryAspectRatio(ratio)
                .contextMenu {
                    tileContextMenu(for: item)
                }
            }
        }
    }

    // MARK: - 2. By-Song Layered Stack Grid

    private var bySongStackGrid: some View {
        LazyVGrid(columns: [GridItem(.adaptive(minimum: 224), spacing: 18)], spacing: 22) {
            ForEach(songStacks) { stack in
                MacArtSongStackCard(store: store, stack: stack, showDefectBadge: query.filter == "defects") {
                    previewLaunch = MacArtPreviewLaunch(
                        initial: stack.leadItem,
                        scopedSongID: stack.songId.isEmpty ? nil : stack.songId,
                        scopedItems: stack.items
                    )
                }
                .contextMenu {
                    Button {
                        playSong(for: stack.leadItem)
                    } label: {
                        Label("播放这首歌", systemImage: "play.fill")
                    }
                    Button {
                        previewLaunch = MacArtPreviewLaunch(
                            initial: stack.leadItem,
                            scopedSongID: stack.songId.isEmpty ? nil : stack.songId,
                            scopedItems: stack.items
                        )
                    } label: {
                        Label("查看全部 \(stack.totalCount) 张曲绘", systemImage: "photo.on.rectangle.angled")
                    }
                    if let song = store.database.song(id: stack.songId) {
                        Divider()
                        Button {
                            studioTarget = (song, stack.leadItem.asSongArtImage)
                        } label: {
                            Label("为这首创作新曲绘…", systemImage: "sparkles")
                        }
                    }
                }
            }
        }
        .padding(.top, 4)
    }

    // MARK: - Context Menu & Empty State

    @ViewBuilder
    private func tileContextMenu(for item: SongArtGalleryItem) -> some View {
        let song = store.database.song(id: item.songId)

        if song != nil {
            Button { playSong(for: item) } label: {
                Label("播放这首歌", systemImage: "play.fill")
            }
        }

        Button {
            previewLaunch = MacArtPreviewLaunch(initial: item, scopedSongID: nil, scopedItems: nil)
        } label: {
            Label("查看大图", systemImage: "arrow.up.left.and.arrow.down.right")
        }

        Divider()

        if item.archived != true {
            Button {
                feedbackTarget = item
            } label: {
                Label("评价与标感觉…", systemImage: "heart.text.square")
            }

            Button {
                store.pinSongArtWithOrientation(songID: item.songId, imageID: item.imageId, isPortrait: item.isPortrait, song: song)
            } label: {
                Label(item.isCover == true ? "当前主图" : (item.isPortrait ? "设为竖屏主图" : "设为横屏主图"), systemImage: item.isCover == true ? "star.fill" : "star")
            }
            .disabled(item.isCover == true)

            if let song {
                Button {
                    studioTarget = (song, item.asSongArtImage)
                } label: {
                    Label("创作与局部修补…", systemImage: "sparkles")
                }
            }

            Divider()
        }

        Button {
            Task { await MacArtExportHelper.setAsDesktopWallpaper(store: store, imageID: item.imageId, title: item.title, path: item.url) }
        } label: {
            Label("设为桌面壁纸", systemImage: "macwindow")
        }

        Button {
            Task { await MacArtExportHelper.exportOriginalImage(store: store, imageID: item.imageId, title: item.title, path: item.url) }
        } label: {
            Label("导出原图…", systemImage: "square.and.arrow.down")
        }

        if let song {
            Button {
                Task { await MacArtExportHelper.addToCharacterDeck(store: store, song: song, imageID: item.imageId) }
            } label: {
                Label("设为角色参考图", systemImage: "person.crop.rectangle.stack")
            }
        }

        Divider()

        Button {
            Task { _ = await store.archiveSongArtImage(imageID: item.imageId, archived: item.archived != true, songID: item.songId) }
        } label: {
            Label(item.archived == true ? "恢复作品" : "归档隐藏", systemImage: item.archived == true ? "eye" : "archivebox")
        }

        Button(role: .destructive) {
            pendingDeleteItem = item
        } label: {
            Label("永久删除…", systemImage: "trash")
        }
    }

    private var emptyGalleryState: some View {
        VStack(spacing: 12) {
            Image(systemName: "photo.on.rectangle.angled")
                .font(.system(size: 30))
                .foregroundStyle(YinqiTheme.tertiary)
            Text("没有符合条件的曲绘作品")
                .font(.system(size: 14, weight: .medium))
                .foregroundStyle(YinqiTheme.secondary)
            if hasActiveExtraFilters || !query.orientation.isEmpty {
                Button("清除筛选条件") {
                    query = SongArtGalleryQuery(orientation: "")
                }
                .buttonStyle(.plain)
                .font(.system(size: 12.5, weight: .semibold))
                .foregroundStyle(YinqiTheme.primary)
                .padding(.horizontal, 14)
                .frame(height: 30)
                .background(YinqiTheme.buttonSoft, in: Capsule())
            }
        }
    }

    // MARK: - Floating Batch Organize Bar

    private var batchOrganizeFloatingBar: some View {
        let count = batchSelectedIDs.count
        let allSelected = !store.songArtGallery.isEmpty && count == store.songArtGallery.count
        let isArchivedView = query.filter == "archived"

        return HStack(spacing: 12) {
            if isRunningBatch {
                ProgressView().controlSize(.small)
                Text(batchProgressText.isEmpty ? "正在处理…" : batchProgressText)
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundStyle(YinqiTheme.primary)
            } else {
                Text(count > 0 ? "已选 \(count) 张" : "点击画作多选")
                    .font(.system(size: 12.5, weight: .semibold).monospacedDigit())
                    .foregroundStyle(YinqiTheme.primary)

                Button(allSelected ? "取消全选" : "全选当前") {
                    if allSelected {
                        batchSelectedIDs.removeAll()
                    } else {
                        batchSelectedIDs = Set(store.songArtGallery.map(\.imageId))
                    }
                }
                .buttonStyle(.plain)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(YinqiTheme.secondary)

                Divider().frame(height: 16)

                if !isArchivedView {
                    Button {
                        showBatchDefectSheet = true
                    } label: {
                        Label("标畸形并归档", systemImage: "flag")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(Color(red: 0.90, green: 0.34, blue: 0.36))
                    }
                    .buttonStyle(.plain)
                    .disabled(count == 0)
                }

                Button {
                    Task { await runBatchArchive(archived: !isArchivedView) }
                } label: {
                    Label(isArchivedView ? "恢复显示" : "归档隐藏", systemImage: isArchivedView ? "eye" : "archivebox")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(YinqiTheme.primary)
                }
                .buttonStyle(.plain)
                .disabled(count == 0)

                Button {
                    confirmBatchDelete = true
                } label: {
                    Label("删除", systemImage: "trash")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(Color(red: 0.90, green: 0.34, blue: 0.36))
                }
                .buttonStyle(.plain)
                .disabled(count == 0)
            }
        }
        .padding(.horizontal, 18)
        .frame(height: 44)
        .macLiquidGlass(in: Capsule(), interactive: true)
        .shadow(color: .black.opacity(0.18), radius: 18, y: 8)
    }

    // MARK: - Actions

    static func tileAspectRatio(for item: SongArtGalleryItem) -> CGFloat {
        if let w = item.width, let h = item.height, w > 0, h > 0 {
            return min(max(CGFloat(w) / CGFloat(h), 0.56), 1.82)
        }
        return item.isPortrait ? 0.68 : 1.48
    }

    private func reload() async {
        await store.loadSongArtGalleryFiltered(
            filter: query.filter,
            orientation: query.orientation,
            style: query.style,
            albumID: query.albumID,
            artist: query.artist,
            query: query.query
        )
    }

    private func toggleBatchSelect(_ id: Int) {
        if batchSelectedIDs.contains(id) {
            batchSelectedIDs.remove(id)
        } else {
            batchSelectedIDs.insert(id)
        }
    }

    private func playSong(for item: SongArtGalleryItem) {
        guard let song = store.database.song(id: item.songId) else {
            store.showToast("本地曲库中未找到该曲目")
            return
        }
        store.player.replaceQueue([song], at: 0, playSource: "gallery")
        onOpenArtStage?(item.imageId)
    }

    private func playGalleryRadio() {
        var seen = Set<String>()
        var queue: [Song] = []
        for item in store.songArtGallery {
            guard !item.songId.isEmpty, seen.insert(item.songId).inserted else { continue }
            if let song = store.database.song(id: item.songId) {
                queue.append(song)
            }
        }
        guard !queue.isEmpty else {
            store.showToast("当前画册没有可播放的曲库歌曲")
            return
        }
        store.player.replaceQueue(queue, at: 0, playSource: "gallery-radio")
        store.showToast("已开启画展电台 · \(queue.count) 首")
        onOpenArtStage?(store.songArtGallery.first?.imageId)
    }

    private func runBatchDefects(tags: [String]) async {
        let targets = store.songArtGallery.filter { batchSelectedIDs.contains($0.imageId) }
        guard !targets.isEmpty else { return }
        isRunningBatch = true
        var done = 0
        for item in targets {
            batchProgressText = "标畸形归档 \(done + 1)/\(targets.count)…"
            _ = await store.saveSongArtDefects(imageID: item.imageId, defectTags: tags, archive: true, songID: item.songId)
            done += 1
        }
        isRunningBatch = false
        batchProgressText = ""
        showBatchDefectSheet = false
        batchSelectedIDs.removeAll()
        isBatchSelecting = false
        await reload()
    }

    private func runBatchArchive(archived: Bool) async {
        let targets = store.songArtGallery.filter { batchSelectedIDs.contains($0.imageId) }
        guard !targets.isEmpty else { return }
        isRunningBatch = true
        var done = 0
        for item in targets {
            batchProgressText = "\(archived ? "归档" : "恢复") \(done + 1)/\(targets.count)…"
            _ = await store.archiveSongArtImage(imageID: item.imageId, archived: archived, songID: item.songId)
            done += 1
        }
        isRunningBatch = false
        batchProgressText = ""
        batchSelectedIDs.removeAll()
        isBatchSelecting = false
        await reload()
    }

    private func runBatchDelete() async {
        let targets = store.songArtGallery.filter { batchSelectedIDs.contains($0.imageId) }
        guard !targets.isEmpty else { return }
        isRunningBatch = true
        var done = 0
        for item in targets {
            batchProgressText = "删除 \(done + 1)/\(targets.count)…"
            _ = await store.deleteSongArtImage(item.asSongArtImage, songID: item.songId)
            done += 1
        }
        isRunningBatch = false
        batchProgressText = ""
        batchSelectedIDs.removeAll()
        isBatchSelecting = false
        await reload()
    }
}

// MARK: - PinPix Pure Art Tile (Hover Quick Actions + Selection Ring)

private struct MacPinPixArtTile: View {
    let store: YinqiStore
    let item: SongArtGalleryItem
    let isSelecting: Bool
    let isSelected: Bool
    let onOpen: () -> Void
    let onPlaySong: () -> Void
    let onQuickRate: () -> Void

    @State private var hovered = false

    var body: some View {
        ZStack {
            MacGalleryImage(store: store, item: item, thumbnail: true)
                .scaleEffect(hovered && !isSelecting ? 1.022 : 1.0)
                .animation(.easeOut(duration: 0.16), value: hovered)

            // Subtle selection dim in batch mode
            if isSelecting {
                Color.black.opacity(isSelected ? 0.22 : 0.06)
            }
        }
        .overlay(alignment: .bottomLeading) {
            if hovered && !isSelecting {
                LinearGradient(
                    colors: [.clear, .black.opacity(0.76)],
                    startPoint: .top,
                    endPoint: .bottom
                )
                .frame(height: 72)
                .overlay(alignment: .bottomLeading) {
                    HStack(alignment: .bottom, spacing: 6) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(item.title)
                                .font(.system(size: 12.5, weight: .semibold))
                                .foregroundStyle(.white)
                                .lineLimit(1)
                            let sub = [item.artist, item.styleLabel ?? ""]
                                .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
                                .filter { !$0.isEmpty }
                                .joined(separator: " · ")
                            if !sub.isEmpty {
                                Text(sub)
                                    .font(.system(size: 10.5))
                                    .foregroundStyle(.white.opacity(0.76))
                                    .lineLimit(1)
                            }
                        }
                        Spacer(minLength: 4)

                        // Hover quick actions
                        HStack(spacing: 5) {
                            Button(action: onQuickRate) {
                                Image(systemName: item.starred ? "heart.fill" : "heart")
                                    .font(.system(size: 10.5, weight: .semibold))
                                    .foregroundStyle(item.starred ? YinqiTheme.amberOnDark : .white)
                                    .frame(width: 24, height: 24)
                                    .background(.black.opacity(0.45), in: Circle())
                            }
                            .buttonStyle(.plain)
                            .help("评价与标感觉")

                            Button(action: onPlaySong) {
                                Image(systemName: "play.fill")
                                    .font(.system(size: 9.5, weight: .bold))
                                    .foregroundStyle(Color(red: 17 / 255, green: 17 / 255, blue: 16 / 255))
                                    .frame(width: 24, height: 24)
                                    .background(.white.opacity(0.94), in: Circle())
                            }
                            .buttonStyle(.plain)
                            .help("播放这首歌")
                        }
                    }
                    .padding(.horizontal, 10)
                    .padding(.bottom, 9)
                }
                .transition(.opacity)
            }
        }
        .overlay(alignment: .topLeading) {
            if isSelecting {
                Image(systemName: isSelected ? "checkmark.circle.fill" : "circle")
                    .font(.system(size: 18, weight: .semibold))
                    .foregroundStyle(isSelected ? YinqiTheme.amberOnDark : .white.opacity(0.85))
                    .shadow(color: .black.opacity(0.45), radius: 3)
                    .padding(8)
            } else if !item.defectTags.isEmpty {
                Text("待修补")
                    .font(.system(size: 9.5, weight: .semibold))
                    .foregroundStyle(.white)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 3)
                    .background(Color(red: 0.85, green: 0.24, blue: 0.28).opacity(0.86), in: Capsule())
                    .padding(7)
            } else if item.isCover == true {
                Image(systemName: "star.fill")
                    .font(.system(size: 9.5, weight: .bold))
                    .foregroundStyle(YinqiTheme.amberOnDark)
                    .padding(5)
                    .background(.black.opacity(0.44), in: Circle())
                    .padding(7)
            }
        }
        .overlay(alignment: .topTrailing) {
            if !isSelecting && item.starred && !hovered {
                HStack(spacing: 3) {
                    Image(systemName: "heart.fill")
                        .font(.system(size: 9.5))
                        .foregroundStyle(YinqiTheme.amberOnDark)
                    if let r = item.rating, r >= 4 {
                        Text("\(r)")
                            .font(.system(size: 9.5, weight: .bold).monospacedDigit())
                            .foregroundStyle(.white.opacity(0.94))
                    }
                }
                .padding(.horizontal, 6)
                .padding(.vertical, 3.5)
                .background(.black.opacity(0.44), in: Capsule())
                .padding(7)
            }
        }
        .clipShape(.rect(cornerRadius: 10, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .strokeBorder(
                    isSelecting && isSelected ? YinqiTheme.amberOnDark : .clear,
                    lineWidth: isSelecting && isSelected ? 2.5 : 0
                )
        )
        .contentShape(.rect(cornerRadius: 10, style: .continuous))
        .onTapGesture(perform: onOpen)
        .onHover { inside in
            withAnimation(.easeOut(duration: 0.14)) { hovered = inside }
        }
    }
}

// MARK: - By-Song Layered Stack Card

private struct MacArtSongStackCard: View {
    let store: YinqiStore
    let stack: MacArtSongStack
    let showDefectBadge: Bool
    let onOpen: () -> Void

    @State private var hovered = false

    var body: some View {
        Button(action: onOpen) {
            VStack(alignment: .leading, spacing: 8) {
                ZStack {
                    // Layered peek cards behind lead artwork when multiple artworks exist
                    if stack.totalCount > 2 {
                        RoundedRectangle(cornerRadius: 11, style: .continuous)
                            .fill(YinqiTheme.surfaceSubtle)
                            .overlay(RoundedRectangle(cornerRadius: 11, style: .continuous).strokeBorder(YinqiTheme.hairline, lineWidth: 0.6))
                            .scaleEffect(x: 0.90, y: 0.94, anchor: .top)
                            .offset(y: hovered ? -10 : -7)
                            .opacity(0.65)
                    }
                    if stack.totalCount > 1 {
                        RoundedRectangle(cornerRadius: 11, style: .continuous)
                            .fill(YinqiTheme.buttonSoft)
                            .overlay(RoundedRectangle(cornerRadius: 11, style: .continuous).strokeBorder(YinqiTheme.hairline, lineWidth: 0.6))
                            .scaleEffect(x: 0.95, y: 0.97, anchor: .top)
                            .offset(y: hovered ? -5 : -3.5)
                            .opacity(0.85)
                    }

                    Color.clear
                        .aspectRatio(16.0 / 10.5, contentMode: .fit)
                        .overlay {
                            MacGalleryImage(store: store, item: stack.leadItem, thumbnail: true)
                                .scaleEffect(hovered ? 1.025 : 1.0)
                                .animation(.easeOut(duration: 0.16), value: hovered)
                        }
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
                            .padding(.horizontal, 8)
                            .padding(.vertical, 3.5)
                            .background(.black.opacity(0.62), in: Capsule())
                            .padding(8)
                        }
                        .overlay(alignment: .topLeading) {
                            if showDefectBadge && stack.defectCount > 0 {
                                Text("待修补 \(stack.defectCount)")
                                    .font(.system(size: 9.5, weight: .semibold).monospacedDigit())
                                    .foregroundStyle(.white)
                                    .padding(.horizontal, 7)
                                    .padding(.vertical, 3)
                                    .background(Color(red: 0.85, green: 0.24, blue: 0.28).opacity(0.88), in: Capsule())
                                    .padding(8)
                            }
                        }
                        .clipShape(.rect(cornerRadius: 11, style: .continuous))
                        .overlay(
                            RoundedRectangle(cornerRadius: 11, style: .continuous)
                                .strokeBorder(Color.primary.opacity(0.08), lineWidth: 0.5)
                        )
                }
                .padding(.top, stack.totalCount > 1 ? 8 : 0)

                VStack(alignment: .leading, spacing: 2) {
                    Text(stack.title)
                        .font(.system(size: 13.5, weight: .semibold))
                        .foregroundStyle(YinqiTheme.primary)
                        .lineLimit(1)
                    let subtitle = [stack.artist, stack.album]
                        .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
                        .filter { !$0.isEmpty && $0 != stack.title }
                        .joined(separator: " · ")
                    if !subtitle.isEmpty {
                        Text(subtitle)
                            .font(.system(size: 11.5))
                            .foregroundStyle(YinqiTheme.secondary)
                            .lineLimit(1)
                    }
                }
                .padding(.horizontal, 2)
            }
        }
        .buttonStyle(.plain)
        .onHover { inside in
            withAnimation(.easeOut(duration: 0.15)) { hovered = inside }
        }
    }
}

// MARK: - Gallery Image View

struct MacGalleryImage: View {
    let store: YinqiStore
    let item: SongArtGalleryItem
    var thumbnail = false
    var crop: ArtCropTransform?
    var onNaturalSize: ((CGSize) -> Void)? = nil
    @State private var retry = 0

    var body: some View {
        let path = thumbnail ? item.thumbUrl ?? item.url : item.url
        let url = MacArtExportHelper.resolvedURL(store: store, path: path)
        GeometryReader { geo in
            LazyImage(url: url) { state in
                if let image = state.image {
                    let naturalSize = state.imageContainer?.image.size ?? geo.size
                    Group {
                        if let crop {
                            let layout = crop.layout(imageSize: naturalSize, canvasSize: geo.size)
                            image
                                .resizable()
                                .frame(width: layout.renderedSize.width, height: layout.renderedSize.height)
                                .offset(layout.offset)
                        } else if thumbnail {
                            image.resizable().scaledToFill()
                        } else {
                            image.resizable().scaledToFit()
                        }
                    }
                    .onAppear { onNaturalSize?(naturalSize) }
                } else if state.error != nil {
                    if thumbnail {
                        YinqiTheme.surfaceSubtle.overlay {
                            Image(systemName: "photo").foregroundStyle(YinqiTheme.tertiary)
                        }
                    } else {
                        Button("重试") { retry += 1 }
                            .buttonStyle(.plain)
                            .foregroundStyle(.white)
                            .padding(.horizontal, 14)
                            .padding(.vertical, 7)
                            .macLiquidGlass(in: Capsule(), interactive: true)
                    }
                } else {
                    if thumbnail {
                        YinqiTheme.surfaceSubtle
                    } else {
                        ProgressView().controlSize(.small)
                    }
                }
            }
            .pipeline(store.library.imagePipeline)
            .processors(thumbnail ? [.resize(size: CGSize(width: 560, height: 560), contentMode: .aspectFill)] : [])
            .id("\(item.id)-\(retry)")
            .frame(width: geo.size.width, height: geo.size.height)
            .clipped()
        }
    }
}

// MARK: - Museum-Grade Immersive Lightbox (Inspect Zoom + Filmstrip + Inspector + Inline Repair + Crop)

struct MacArtPreview: View {
    let store: YinqiStore
    let initial: SongArtGalleryItem
    var scopedSongID: String? = nil
    var scopedItems: [SongArtGalleryItem]? = nil
    var includeArchived: Bool = false
    var onOpenArtStage: ((Int?) -> Void)? = nil

    @State private var selectedID: Int?
    @State private var hydratedSongItems: [SongArtGalleryItem]?
    @State private var crop: ArtCropTransform?
    @State private var cropAnchor: ArtCropTransform?
    @State private var naturalImageSize: CGSize = CGSize(width: 1600, height: 1000)

    // Inspect zoom & pan (separate from framing crop)
    @State private var inspectScale: CGFloat = 1.0
    @State private var inspectOffset: CGSize = .zero
    @State private var inspectDragAnchor: CGSize = .zero

    @State private var showInspector = false
    @State private var showFilmstrip = true
    @State private var showingRepair = false
    @State private var saving = false
    @State private var studio = false
    @State private var confirmsDelete = false
    @Environment(\.dismiss) private var dismiss

    private var liveItems: [SongArtGalleryItem] {
        let base = hydratedSongItems ?? scopedItems ?? store.songArtGallery
        // Merge latest feedback/star/cover updates from store.songArtGallery when present
        let liveByID = Dictionary(uniqueKeysWithValues: store.songArtGallery.map { ($0.imageId, $0) })
        let merged = base.map { liveByID[$0.imageId] ?? $0 }
        return merged.isEmpty ? [initial] : merged
    }

    private var item: SongArtGalleryItem {
        liveItems.first { $0.id == (selectedID ?? initial.id) } ?? liveItems.first ?? initial
    }

    private var currentIndex: Int {
        liveItems.firstIndex(where: { $0.id == item.id }) ?? 0
    }

    /// Adaptive sheet sizing derived from the active window / screen bounds.
    static func adaptivePreviewSize(containerSize: CGSize) -> CGSize {
        let width = min(1240, max(700, (containerSize.width * 0.80).rounded()))
        let height = min(860, max(520, (containerSize.height * 0.82).rounded()))
        return CGSize(width: width, height: height)
    }

    private var resolvedIdealSize: CGSize {
        let hostSize = NSApp.keyWindow?.frame.size
            ?? (NSScreen.main ?? NSScreen.screens.first)?.visibleFrame.size
            ?? CGSize(width: 1240, height: 800)
        return Self.adaptivePreviewSize(containerSize: hostSize)
    }

    var body: some View {
        let art = item
        let song = store.database.song(id: art.songId)
        let ideal = resolvedIdealSize

        HStack(spacing: 0) {
            // Left: Immersive Artwork Canvas + Floating Glass HUD + Filmstrip
            GeometryReader { geo in
                ZStack {
                    Color(red: 16 / 255, green: 16 / 255, blue: 15 / 255)
                        .ignoresSafeArea()

                    artworkStage(art: art, canvasSize: geo.size)

                    VStack(spacing: 0) {
                        topFloatingBar(art: art, song: song)
                            .padding(.horizontal, 18)
                            .padding(.top, 16)

                        Spacer()

                        if let activeCrop = crop {
                            cropFloatingDock(activeCrop: activeCrop, art: art)
                                .padding(.bottom, 18)
                        } else if showingRepair {
                            MacArtInlineRepairBar(
                                target: SongArtRepairTarget(
                                    imageId: art.imageId,
                                    songId: art.songId,
                                    title: art.title,
                                    styleLabel: art.styleLabel,
                                    imagePath: art.thumbUrl ?? art.url,
                                    isPortrait: art.isPortrait,
                                    styleKey: art.styleKey
                                ),
                                store: store,
                                onFollowStyle: { _ in
                                    showingRepair = false
                                    studio = true
                                },
                                onDismiss: {
                                    withAnimation(.easeOut(duration: 0.16)) { showingRepair = false }
                                }
                            )
                            .padding(.horizontal, 20)
                            .padding(.bottom, 18)
                            .transition(.opacity)
                        } else {
                            VStack(spacing: 10) {
                                if inspectScale > 1.02 {
                                    Button {
                                        withAnimation(.easeOut(duration: 0.18)) {
                                            inspectScale = 1.0
                                            inspectOffset = .zero
                                        }
                                    } label: {
                                        Text(String(format: "%.1f× · 双击或点击还原", inspectScale))
                                            .font(.system(size: 11, weight: .semibold).monospacedDigit())
                                            .foregroundStyle(.white.opacity(0.90))
                                            .padding(.horizontal, 12)
                                            .frame(height: 26)
                                            .background(.black.opacity(0.56), in: Capsule())
                                    }
                                    .buttonStyle(.plain)
                                }

                                if showFilmstrip && liveItems.count > 1 {
                                    lightboxFilmstrip(activeID: art.id)
                                        .transition(.opacity)
                                }

                                browseFloatingDock(art: art, song: song)
                            }
                            .padding(.bottom, 16)
                        }
                    }
                }
            }

            // Right: Collapsible Info & Feedback Inspector Panel
            if showInspector {
                Rectangle().fill(.white.opacity(0.10)).frame(width: 0.5)
                inspectorPanel(art: art, song: song)
                    .frame(width: 308)
                    .transition(.move(edge: .trailing).combined(with: .opacity))
            }
        }
        .animation(.easeOut(duration: 0.20), value: showInspector)
        .animation(.easeOut(duration: 0.16), value: showingRepair)
        .environment(\.colorScheme, .dark)
        .foregroundStyle(.white)
        .frame(
            minWidth: 740,
            idealWidth: ideal.width,
            maxWidth: 1480,
            minHeight: 520,
            idealHeight: ideal.height,
            maxHeight: 960
        )
        .task {
            await hydrateScopedSongIfNeeded()
        }
        .onChange(of: selectedID) { _, _ in
            inspectScale = 1.0
            inspectOffset = .zero
            crop = nil
        }
        .confirmationDialog(
            "确定永久删除这张曲绘吗？",
            isPresented: $confirmsDelete,
            titleVisibility: .visible
        ) {
            Button("永久删除", role: .destructive) {
                Task { await deleteCurrentArt(art) }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("删除后无法恢复，仅删除当前这张曲绘。")
        }
    }

    // MARK: - Artwork Canvas (Inspect Zoom + Framing Crop)

    @ViewBuilder
    private func artworkStage(art: SongArtGalleryItem, canvasSize: CGSize) -> some View {
        ZStack {
            MacGalleryImage(store: store, item: art, crop: crop) { sz in
                if sz.width > 1 && sz.height > 1 { naturalImageSize = sz }
            }
            .id(art.id)
            .scaleEffect(crop == nil ? inspectScale : 1.0)
            .offset(crop == nil ? inspectOffset : .zero)
            .frame(width: canvasSize.width, height: canvasSize.height)
            .clipped()
            .transition(.opacity)
            .animation(.easeInOut(duration: 0.20), value: art.id)

            if crop != nil {
                cropInteractiveLayer(canvasSize: canvasSize)
            } else if !showingRepair {
                // Inspect zoom & pan overlay
                MacCropWheelZoomOverlay(enabled: !showInspector || inspectScale > 1.01) { delta in
                    let next = max(1.0, min(3.5, inspectScale * (1.0 + delta)))
                    inspectScale = next
                    if next <= 1.01 { inspectOffset = .zero }
                }
                .contentShape(Rectangle())
                .onTapGesture(count: 2) {
                    withAnimation(.easeOut(duration: 0.18)) {
                        if inspectScale > 1.15 {
                            inspectScale = 1.0
                            inspectOffset = .zero
                        } else {
                            inspectScale = 2.0
                        }
                    }
                }
                .gesture(
                    DragGesture(minimumDistance: 2)
                        .onChanged { value in
                            guard inspectScale > 1.02 else { return }
                            if inspectDragAnchor == .zero && inspectOffset != .zero {
                                inspectDragAnchor = inspectOffset
                            }
                            let maxX = canvasSize.width * (inspectScale - 1.0) * 0.5
                            let maxY = canvasSize.height * (inspectScale - 1.0) * 0.5
                            let nextX = max(-maxX, min(maxX, inspectDragAnchor.width + value.translation.width))
                            let nextY = max(-maxY, min(maxY, inspectDragAnchor.height + value.translation.height))
                            inspectOffset = CGSize(width: nextX, height: nextY)
                        }
                        .onEnded { _ in
                            inspectDragAnchor = inspectOffset
                        }
                )
            }
        }
    }

    // MARK: - Top Bar

    private func topFloatingBar(art: SongArtGalleryItem, song: Song?) -> some View {
        HStack(spacing: 10) {
            HStack(spacing: 10) {
                VStack(alignment: .leading, spacing: 1) {
                    Text(art.title)
                        .font(.system(size: 13.5, weight: .semibold))
                        .foregroundStyle(.white)
                        .lineLimit(1)
                    let meta = [art.artist, art.formLabel ?? "", art.styleLabel ?? art.styleKey ?? ""]
                        .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
                        .filter { !$0.isEmpty }
                        .joined(separator: " · ")
                    if !meta.isEmpty {
                        Text(meta)
                            .font(.system(size: 11))
                            .foregroundStyle(.white.opacity(0.68))
                            .lineLimit(1)
                    }
                }
                if liveItems.count > 1 {
                    Text("\(currentIndex + 1)/\(liveItems.count)")
                        .font(.system(size: 11, weight: .semibold).monospacedDigit())
                        .foregroundStyle(.white.opacity(0.60))
                        .padding(.leading, 4)
                }
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 7)
            .macLiquidGlass(in: Capsule())

            Spacer()

            HStack(spacing: 6) {
                if let song, crop == nil {
                    lightboxPillButton("听这首", icon: "play.fill", accent: true) {
                        store.player.replaceQueue([song], at: 0, playSource: "gallery")
                        dismiss()
                        onOpenArtStage?(art.imageId)
                    }
                    lightboxPillButton("创作…", icon: "sparkles") { studio = true }
                        .sheet(isPresented: $studio) { MacArtStudio(store: store, song: song, source: art.asSongArtImage) }
                }

                if crop == nil {
                    Button {
                        withAnimation(.easeOut(duration: 0.18)) { showInspector.toggle() }
                    } label: {
                        Image(systemName: showInspector ? "sidebar.right" : "info.circle")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(showInspector ? YinqiTheme.amberOnDark : .white.opacity(0.92))
                            .frame(width: 32, height: 32)
                            .macLiquidGlass(in: Circle(), interactive: true)
                    }
                    .buttonStyle(.plain)
                    .help(showInspector ? "收起详情与评价面板" : "展开详情与评价面板")

                    Button { dismiss() } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundStyle(.white.opacity(0.92))
                            .frame(width: 32, height: 32)
                            .macLiquidGlass(in: Circle(), interactive: true)
                    }
                    .buttonStyle(.plain)
                    .keyboardShortcut(.cancelAction)
                    .help("关闭 (Esc)")
                }
            }
        }
    }

    // MARK: - Filmstrip

    private func lightboxFilmstrip(activeID: Int) -> some View {
        ScrollViewReader { proxy in
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 6) {
                    ForEach(liveItems) { thumb in
                        let active = thumb.id == activeID
                        let url = MacArtExportHelper.resolvedURL(store: store, path: thumb.thumbUrl ?? thumb.url)
                        Button {
                            selectedID = thumb.id
                        } label: {
                            Color.white.opacity(0.08)
                                .frame(width: thumb.isPortrait ? 34 : 58, height: 42)
                                .overlay {
                                    if let url {
                                        LazyImage(url: url) { state in
                                            if let img = state.image {
                                                img.resizable().scaledToFill()
                                            }
                                        }
                                        .pipeline(store.library.imagePipeline)
                                        .processors([.resize(size: CGSize(width: 140, height: 100), contentMode: .aspectFill)])
                                    }
                                }
                                .clipShape(.rect(cornerRadius: 6, style: .continuous))
                                .overlay(
                                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                                        .strokeBorder(active ? .white : .white.opacity(0.14), lineWidth: active ? 2 : 0.5)
                                )
                                .opacity(active ? 1.0 : 0.60)
                        }
                        .buttonStyle(.plain)
                        .id(thumb.id)
                    }
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 6)
            }
            .frame(maxWidth: 640)
            .macLiquidGlass(in: RoundedRectangle(cornerRadius: 12, style: .continuous), interactive: true)
            .onChange(of: activeID, initial: true) { _, next in
                withAnimation(.easeOut(duration: 0.18)) {
                    proxy.scrollTo(next, anchor: .center)
                }
            }
        }
    }

    // MARK: - Right-Side Info & Feedback Inspector Panel

    private func inspectorPanel(art: SongArtGalleryItem, song: Song?) -> some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                VStack(alignment: .leading, spacing: 6) {
                    Text(art.title)
                        .font(.system(size: 16, weight: .bold))
                        .foregroundStyle(.white)
                    if !art.artist.isEmpty {
                        Text([art.artist, art.album].filter { !$0.isEmpty && $0 != art.title }.joined(separator: " · "))
                            .font(.system(size: 12))
                            .foregroundStyle(.white.opacity(0.64))
                    }

                    // Metadata chips
                    MacWrapChipLayout(horizontalSpacing: 6, verticalSpacing: 6) {
                        if let form = art.formLabel, !form.isEmpty {
                            metaBadge(form, accent: true)
                        }
                        if let style = art.styleLabel, !style.isEmpty {
                            metaBadge(style, accent: true)
                        }
                        metaBadge(art.isPortrait ? "竖屏" : "横屏")
                        if let w = art.width, let h = art.height, w > 0, h > 0 {
                            metaBadge("\(w) × \(h)")
                        }
                        if art.isCover == true {
                            metaBadge("当前主图", accent: true)
                        }
                    }
                    .padding(.top, 4)
                }

                let creationParams = art.asSongArtImage.displayCreationParams
                if !creationParams.isEmpty {
                    Rectangle().fill(.white.opacity(0.12)).frame(height: 0.5)

                    VStack(alignment: .leading, spacing: 6) {
                        Text("创作参数")
                            .font(.system(size: 11.5, weight: .semibold))
                            .foregroundStyle(.white.opacity(0.60))
                        MacArtCreationParamsGrid(params: creationParams)
                    }
                }

                Rectangle().fill(.white.opacity(0.12)).frame(height: 0.5)

                if art.archived != true {
                    MacArtFeedbackEditor(
                        imageID: art.imageId,
                        songID: art.songId,
                        initialRating: art.rating ?? 0,
                        initialTasteTags: art.tasteTags,
                        initialDefects: art.defectTags,
                        store: store,
                        darkSurface: true,
                        compact: true,
                        onSaved: { newRating, newTaste, newDefects, archived in
                            applyHydratedMutation(imageID: art.imageId, rating: newRating, taste: newTaste, defects: newDefects, archived: archived)
                        }
                    )

                    Rectangle().fill(.white.opacity(0.12)).frame(height: 0.5)
                }

                // Utility Actions
                VStack(alignment: .leading, spacing: 8) {
                    Text("作品操作")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(.white.opacity(0.60))

                    inspectorActionRow("设为桌面壁纸", icon: "macwindow") {
                        Task { await MacArtExportHelper.setAsDesktopWallpaper(store: store, imageID: art.imageId, title: art.title, path: art.url) }
                    }
                    inspectorActionRow("导出原图…", icon: "square.and.arrow.down") {
                        Task { await MacArtExportHelper.exportOriginalImage(store: store, imageID: art.imageId, title: art.title, path: art.url) }
                    }
                    if let song {
                        inspectorActionRow("设为角色参考图", icon: "person.crop.rectangle.stack") {
                            Task { await MacArtExportHelper.addToCharacterDeck(store: store, song: song, imageID: art.imageId) }
                        }
                        if !art.isPortrait {
                            inspectorActionRow("顺着这帧拍横屏故事", icon: "film.stack") {
                                Task { _ = await store.extendArtIntoStory(song: song, art: art.asSongArtImage, isLandscape: true) }
                            }
                        }
                    }
                }
            }
            .padding(20)
        }
        .scrollIndicators(.hidden)
        .background(Color(red: 21 / 255, green: 21 / 255, blue: 20 / 255))
    }

    private func metaBadge(_ text: String, accent: Bool = false) -> some View {
        Text(text)
            .font(.system(size: 10.5, weight: .medium))
            .foregroundStyle(accent ? YinqiTheme.amberOnDark : .white.opacity(0.76))
            .padding(.horizontal, 8)
            .padding(.vertical, 3.5)
            .background(accent ? YinqiTheme.amberOnDark.opacity(0.16) : .white.opacity(0.09), in: Capsule())
    }

    private func inspectorActionRow(_ title: String, icon: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 8) {
                Image(systemName: icon)
                    .font(.system(size: 12))
                    .foregroundStyle(.white.opacity(0.74))
                    .frame(width: 18)
                Text(title)
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundStyle(.white.opacity(0.90))
                Spacer()
            }
            .padding(.horizontal, 10)
            .frame(height: 32)
            .background(.white.opacity(0.07), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
        }
        .buttonStyle(.plain)
    }

    // MARK: - Direct-Manipulation Crop Overlay (Drag + Scroll Wheel / Pinch)

    private func cropInteractiveLayer(canvasSize: CGSize) -> some View {
        ZStack {
            GeometryReader { g in
                Path { path in
                    for i in 1...2 {
                        let x = g.size.width * CGFloat(i) / 3
                        let y = g.size.height * CGFloat(i) / 3
                        path.move(to: CGPoint(x: x, y: 0))
                        path.addLine(to: CGPoint(x: x, y: g.size.height))
                        path.move(to: CGPoint(x: 0, y: y))
                        path.addLine(to: CGPoint(x: g.size.width, y: y))
                    }
                }
                .stroke(Color.white.opacity(0.18), lineWidth: 0.5)
            }
            .allowsHitTesting(false)

            MacCropWheelZoomOverlay { delta in
                guard let cur = crop else { return }
                let factor = max(0.85, min(1.18, 1.0 + delta))
                crop = cur.applying(magnification: factor).clamped(imageSize: naturalImageSize, canvasSize: canvasSize)
            }
        }
        .contentShape(Rectangle())
        .gesture(
            DragGesture(minimumDistance: 1)
                .onChanged { value in
                    if cropAnchor == nil { cropAnchor = crop }
                    guard let base = cropAnchor else { return }
                    crop = base.applying(panDelta: value.translation, imageSize: naturalImageSize, canvasSize: canvasSize)
                }
                .onEnded { _ in cropAnchor = nil }
        )
        .simultaneousGesture(
            MagnifyGesture()
                .onChanged { value in
                    if cropAnchor == nil { cropAnchor = crop }
                    guard let base = cropAnchor else { return }
                    crop = base.applying(magnification: value.magnification).clamped(imageSize: naturalImageSize, canvasSize: canvasSize)
                }
                .onEnded { _ in cropAnchor = nil }
        )
    }

    private func cropFloatingDock(activeCrop: ArtCropTransform, art: SongArtGalleryItem) -> some View {
        HStack(spacing: 12) {
            Text("拖动画面取景 · 滚轮或双指缩放")
                .font(.system(size: 11.5, weight: .medium))
                .foregroundStyle(.white.opacity(0.76))

            HStack(spacing: 4) {
                Button { crop = activeCrop.applying(magnification: 0.9) } label: {
                    Image(systemName: "minus")
                        .font(.system(size: 10.5, weight: .bold))
                        .frame(width: 24, height: 24)
                        .background(.white.opacity(0.12), in: Circle())
                }
                .buttonStyle(.plain)

                Text(String(format: "%.1f×", activeCrop.scale))
                    .font(.system(size: 11.5, weight: .semibold).monospacedDigit())
                    .frame(width: 38, alignment: .center)

                Button { crop = activeCrop.applying(magnification: 1.12) } label: {
                    Image(systemName: "plus")
                        .font(.system(size: 10.5, weight: .bold))
                        .frame(width: 24, height: 24)
                        .background(.white.opacity(0.12), in: Circle())
                }
                .buttonStyle(.plain)
            }

            Divider().frame(height: 16).overlay(.white.opacity(0.2))

            Button("重置") { crop = .identity }
                .buttonStyle(.plain)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(.white.opacity(activeCrop.isIdentity ? 0.38 : 0.88))
                .disabled(activeCrop.isIdentity)

            Button("取消") { crop = nil }
                .buttonStyle(.plain)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(.white.opacity(0.82))
                .keyboardShortcut(.cancelAction)

            Button("保存") {
                if let crop { store.setArtCropTransform(crop, for: art.id) }
                crop = nil
            }
            .buttonStyle(.plain)
            .font(.system(size: 12, weight: .semibold))
            .foregroundStyle(Color(red: 17 / 255, green: 17 / 255, blue: 16 / 255))
            .padding(.horizontal, 14)
            .frame(height: 26)
            .background(.white, in: Capsule())
        }
        .padding(.horizontal, 16)
        .frame(height: 40)
        .macLiquidGlass(in: Capsule(), interactive: true)
    }

    // MARK: - Bottom Browse Floating Dock

    private func browseFloatingDock(art: SongArtGalleryItem, song: Song?) -> some View {
        HStack(spacing: 10) {
            HStack(spacing: 2) {
                Button { move(-1) } label: {
                    Image(systemName: "chevron.left")
                        .font(.system(size: 12.5, weight: .semibold))
                        .frame(width: 30, height: 30)
                        .contentShape(Circle())
                }
                .buttonStyle(.plain)
                .keyboardShortcut(.leftArrow, modifiers: [])
                .help("上一张 (←)")

                Button { move(1) } label: {
                    Image(systemName: "chevron.right")
                        .font(.system(size: 12.5, weight: .semibold))
                        .frame(width: 30, height: 30)
                        .contentShape(Circle())
                }
                .buttonStyle(.plain)
                .keyboardShortcut(.rightArrow, modifiers: [])
                .help("下一张 (→)")
            }

            if art.archived != true {
                Divider().frame(height: 16).overlay(.white.opacity(0.18))

                // 1-click Rating / Inspector toggle
                Button {
                    withAnimation(.easeOut(duration: 0.18)) { showInspector = true }
                } label: {
                    HStack(spacing: 5) {
                        let hasDefects = !art.defectTags.isEmpty
                        Image(systemName: hasDefects ? "flag.fill" : (art.starred ? "heart.fill" : "heart"))
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundStyle(
                                hasDefects
                                    ? Color(red: 1.0, green: 0.44, blue: 0.48)
                                    : (art.starred ? YinqiTheme.amberOnDark : .white)
                            )
                        Text(
                            hasDefects
                                ? "畸形(\(art.defectTags.count))"
                                : (art.starred ? "\(art.rating ?? 5) 星" : "评价/标感觉")
                        )
                        .font(.system(size: 12, weight: .medium))
                    }
                    .padding(.horizontal, 4)
                }
                .buttonStyle(.plain)

                // Inline Quick Repair
                Button {
                    withAnimation(.easeOut(duration: 0.16)) { showingRepair = true }
                } label: {
                    Label("修补", systemImage: "wand.and.stars")
                        .font(.system(size: 12, weight: .medium))
                }
                .buttonStyle(.plain)

                if !art.isPortrait {
                    Button {
                        crop = store.artCropTransform(for: art.id)
                    } label: {
                        Label("裁切", systemImage: "crop")
                            .font(.system(size: 12, weight: .medium))
                    }
                    .buttonStyle(.plain)
                }

                Button {
                    store.pinSongArtWithOrientation(songID: art.songId, imageID: art.id, isPortrait: art.isPortrait, song: song)
                } label: {
                    Text(art.isCover == true ? "当前主图" : (art.isPortrait ? "设为竖屏主图" : "设为横屏主图"))
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(.white.opacity(art.isCover == true ? 0.48 : 0.94))
                }
                .buttonStyle(.plain)
                .disabled(art.isCover == true)
            }

            if liveItems.count > 1 {
                Divider().frame(height: 16).overlay(.white.opacity(0.18))
                Button {
                    withAnimation(.easeOut(duration: 0.16)) { showFilmstrip.toggle() }
                } label: {
                    Image(systemName: "film")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(showFilmstrip ? YinqiTheme.amberOnDark : .white.opacity(0.76))
                        .frame(width: 26, height: 26)
                }
                .buttonStyle(.plain)
                .help(showFilmstrip ? "隐藏底部缩略图条" : "显示底部缩略图条")
            }

            Divider().frame(height: 16).overlay(.white.opacity(0.18))

            Menu {
                Button("设为桌面壁纸") {
                    Task {
                        saving = true
                        await MacArtExportHelper.setAsDesktopWallpaper(store: store, imageID: art.imageId, title: art.title, path: art.url)
                        saving = false
                    }
                }
                Button("导出原图…") {
                    Task {
                        saving = true
                        await MacArtExportHelper.exportOriginalImage(store: store, imageID: art.imageId, title: art.title, path: art.url)
                        saving = false
                    }
                }
                if let song {
                    Button("设为角色参考图") {
                        Task { await MacArtExportHelper.addToCharacterDeck(store: store, song: song, imageID: art.imageId) }
                    }
                }
                Divider()
                Button(art.archived == true ? "恢复作品" : "归档隐藏") {
                    saving = true
                    Task {
                        if await store.archiveSongArtImage(imageID: art.id, archived: art.archived != true, songID: art.songId) {
                            dismiss()
                        }
                        saving = false
                    }
                }
                Button("永久删除…", role: .destructive) { confirmsDelete = true }
            } label: {
                Image(systemName: "ellipsis")
                    .font(.system(size: 13, weight: .semibold))
                    .frame(width: 28, height: 28)
                    .contentShape(Circle())
            }
            .menuStyle(.borderlessButton)
            .menuIndicator(.hidden)
            .fixedSize()
        }
        .padding(.horizontal, 14)
        .frame(height: 40)
        .macLiquidGlass(in: Capsule(), interactive: true)
        .disabled(saving)
    }

    private func lightboxPillButton(_ title: String, icon: String, accent: Bool = false, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Label(title, systemImage: icon)
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(accent ? Color(red: 17 / 255, green: 17 / 255, blue: 16 / 255) : .white.opacity(0.94))
                .padding(.horizontal, 13)
                .frame(height: 32)
                .background {
                    if accent {
                        Capsule().fill(.white)
                    } else {
                        Color.clear.macLiquidGlass(in: Capsule(), interactive: true)
                    }
                }
        }
        .buttonStyle(.plain)
    }

    // MARK: - Helpers & Hydration

    private func move(_ step: Int) {
        selectedID = MacArtStage.advance(item.id, by: step, in: liveItems.map(\.id))
    }

    private func applyHydratedMutation(imageID: Int, rating: Int, taste: [String], defects: [String], archived: Bool) {
        guard var hydrated = hydratedSongItems else { return }
        if archived && !includeArchived {
            hydrated.removeAll { $0.imageId == imageID }
        } else {
            hydrated = hydrated.map {
                $0.imageId == imageID
                    ? $0.withFeedback(tasteTags: taste, defectTags: defects, rating: rating, archived: archived ? true : nil)
                    : $0
            }
        }
        hydratedSongItems = hydrated
        if hydrated.isEmpty { dismiss() }
    }

    private func hydrateScopedSongIfNeeded() async {
        guard let sid = scopedSongID, !sid.isEmpty,
              !store.isDemoMode,
              store.library.signedIn,
              store.player.network.isOnline else { return }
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
                    title: initial.title,
                    artist: initial.artist,
                    album: initial.album,
                    url: img.url,
                    thumbUrl: img.thumbUrl,
                    width: img.width,
                    height: img.height,
                    styleLabel: img.styleLabel,
                    starred: img.starred ?? false,
                    orientation: img.orientation,
                    songImageCount: res.images.count,
                    styleKey: img.styleKey,
                    archived: img.archived,
                    isCover: isCov,
                    albumId: initial.albumId,
                    rating: img.rating,
                    defectTags: img.defectTags,
                    tasteTags: img.tasteTags
                )
            }
            if !converted.isEmpty {
                hydratedSongItems = converted
            }
        } catch {
            // Keep locally loaded subset on failure
        }
    }

    private func deleteCurrentArt(_ art: SongArtGalleryItem) async {
        saving = true
        defer { saving = false }
        let idsBefore = liveItems.map(\.id)
        let nextID = idsBefore.count > 1 ? MacArtStage.advance(art.id, by: 1, in: idsBefore) : nil
        if await store.deleteSongArtImage(art.asSongArtImage, songID: art.songId) {
            hydratedSongItems?.removeAll { $0.imageId == art.id }
            if let nextID, nextID != art.id, liveItems.contains(where: { $0.id == nextID }) {
                selectedID = nextID
            } else {
                dismiss()
            }
        }
    }
}
