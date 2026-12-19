import SwiftUI
import UniformTypeIdentifiers
import QuickLook

/// 书架顶部继续听读，书目按类型、阅读状态和标签组合筛选。
struct BooksSpaceView: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.colorScheme) private var colorScheme
    @Namespace private var shelfZoomNamespace
    private struct MangaSheetTarget: Identifiable {
        let id = UUID()
        let comic: MangaTitle
        let resume: Bool
    }

    @State private var activeMangaTarget: MangaSheetTarget?
    @State private var showMangaDownloads = false
    private var comics: [MangaTitle] { Array(MangaNativeStore.shared.shelfById.values) }
    @State private var mediaFilter = "all"
    @Environment(\.scenePhase) private var scenePhase
    @State private var showImporter = false
    @State private var showPronunciations = false
    @State private var showSettings = false
    @State private var startingListenBookId: Int?
    @State private var editingBook: LibraryBook?
    @State private var selectedSeries: String?
    @State private var shelfQuery = ""
    @State private var searchingShelf = false
    @Environment(\.dynamicTypeSize) private var typeSize
    private var hasFilters: Bool { mediaFilter != "all" || statusFilter != "all" || !tagFilter.isEmpty }

    private func resetFilters() {
        mediaFilter = "all"
        statusFilter = "all"
        tagFilter = ""
    }
    @State private var sortMode: ShelfSort = .recent
    @State private var statusFilter: String = "all"
    @State private var tagFilter: String = ""
    @State private var openRevision = 0
    @State private var previewURL: URL?
    @State private var deleteCandidate: LibraryBook?
    @State private var actionError: String?
    @State private var coReadingBook: LibraryBook?

    enum ShelfSort: String, CaseIterable {
        case recent, added, title, progress
        var label: String {
            switch self {
            case .recent: "最近阅读"
            case .added: "最近加入"
            case .title: "书名"
            case .progress: "进度"
            }
        }
    }

    private var columns: [GridItem] {
        Array(repeating: GridItem(.flexible(), spacing: 16, alignment: .top), count: typeSize >= .xxLarge ? 2 : 3)
    }

    private func allShelfTags(_ books: [LibraryBook]) -> [String] {
        var seen: Set<String> = []
        var out: [String] = []
        for b in books {
            for t in b.shelfTags where !t.isEmpty && !seen.contains(t) {
                seen.insert(t)
                out.append(t)
            }
        }
        return out
    }

    private func filteredBooks(_ books: [LibraryBook]) -> [LibraryBook] {
        let q = shelfQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let filtered = books.filter { b in
            if mediaFilter == "books" && b.isComicFile || mediaFilter == "comics" && !b.isComicFile { return false }
            if mediaFilter == "audio" && (!b.openableInReader || b.isComicFile) { return false }
            if statusFilter != "all" && b.readingStatus != statusFilter { return false }
            if !tagFilter.isEmpty && !b.shelfTags.contains(tagFilter) { return false }
            if !q.isEmpty {
                let hay = "\(b.title) \(b.authors) \(b.shelfTags.joined(separator: " "))".lowercased()
                if !hay.contains(q) { return false }
            }
            return true
        }
        switch sortMode {
        case .recent:
            return filtered.sorted { ($0.reading.lastReadAt ?? $0.createdAt ?? "") > ($1.reading.lastReadAt ?? $1.createdAt ?? "") }
        case .added:
            return filtered.sorted { ($0.createdAt ?? "") > ($1.createdAt ?? "") }
        case .title:
            return filtered.sorted { $0.displayTitle.localizedStandardCompare($1.displayTitle) == .orderedAscending }
        case .progress:
            return filtered.sorted { $0.reading.fraction > $1.reading.fraction }
        }
    }

    var body: some View {
        let store = life.books
        let shelf = store.library + comics.compactMap(\.shelfRow)
        let groups = BookShelfGroups(filteredBooks(shelf))
        let playingBook: LibraryBook? = store.ttsPlayer.isActive
            ? (store.ttsPlayer.activeBook.flatMap { active in shelf.first(where: { $0.id == active.id }) ?? active })
            : nil
        let recent = playingBook ?? shelf.filter { $0.reading.lastReadAt != nil && ($0.isOnlineManga || ($0.openableInReader && $0.reading.fraction < 0.995)) }
            .max { ($0.reading.lastReadAt ?? "") < ($1.reading.lastReadAt ?? "") }
        let tags = allShelfTags(store.library)
        shelfScrollContent(store: store, shelf: shelf, groups: groups, recent: recent, tags: tags)
        .background(palette.canvas.ignoresSafeArea())
        .navigationTitle("书箱")
        .searchable(text: $shelfQuery, isPresented: $searchingShelf,
                    placement: .navigationBarDrawer(displayMode: .automatic), prompt: "书名、作者或标签")
        .navigationBarTitleDisplayMode(.large)
        .navigationDestination(item: $selectedSeries) { key in
            let volumes = groups.volumes[key] ?? []
            ScrollView {
                VStack(alignment: .leading, spacing: 22) {
                    if let last = volumes.filter({ $0.reading.lastReadAt != nil && $0.openableInReader })
                        .max(by: { ($0.reading.lastReadAt ?? "") < ($1.reading.lastReadAt ?? "") }) {
                        ContinueReadingStrip(
                            book: last,
                            volumeLabel: last.series?.displayLabel,
                            startingListen: startingListenBookId == last.id,
                            open: { open(last) },
                            onListen: { triggerListen(last) }
                        )
                    }
                    LazyVGrid(columns: columns, spacing: 22) {
                        ForEach(volumes) { volume in
                            shelfTile(volume, label: volume.series?.displayLabel ?? "第 1 卷")
                        }
                    }
                }.padding(18)
            }
            .background(palette.canvas.ignoresSafeArea())
            .navigationTitle(volumes.first?.series?.title ?? "合集")
            .navigationBarTitleDisplayMode(.inline)
            .navigationTransition(.zoom(sourceID: key, in: shelfZoomNamespace))
            .onChange(of: volumes.count, initial: true) { _, count in
                if count < 2 { selectedSeries = nil }
            }
        }
        .toolbar {
            ToolbarItemGroup(placement: .topBarTrailing) {
                Button {
                    showImporter = true
                } label: {
                    if store.importing { ProgressView() } else { Image(systemName: "plus") }
                }
                .accessibilityLabel("导入本地电子书")
                .disabled(store.importing)

                Menu {
                    Button {
                        showPronunciations = true
                    } label: {
                        Label("自定义发音词典", systemImage: "character.bubble")
                    }
                    Button {
                        showMangaDownloads = true
                    } label: {
                        Label("本机漫画下载", systemImage: "arrow.down.circle")
                    }

                    if store.outboxCount > 0 {
                        Button {
                            Task { await life.flushAllOfflineBookData() }
                        } label: {
                            Label("同步离线记录 (\(store.outboxCount))", systemImage: "arrow.triangle.2.circlepath")
                        }
                    }

                    Divider()

                    Button {
                        showSettings = true
                    } label: {
                        Label("书房设置", systemImage: "gearshape")
                    }
                } label: {
                    Image(systemName: "ellipsis.circle")
                }
                .accessibilityLabel("更多书房功能")
            }
        }
        .fileImporter(
            isPresented: $showImporter,
            allowedContentTypes: BookLocalStore.uploadExts.compactMap { UTType(filenameExtension: $0) },
            allowsMultipleSelection: true
        ) { result in
            let revision = openRevision
            Task {
                do {
                    let urls = try result.get()
                    var lastImported: LibraryBook?
                    var count = 0
                    for u in urls {
                        lastImported = try await life.importBook(u)
                        count += 1
                    }
                    if count == 1, let book = lastImported, revision == openRevision, life.books.activeReader == nil {
                        open(book)
                    } else if count > 0 {
                        life.showNotice(count == 1 ? "《\(lastImported?.displayTitle ?? "")》已导入书库" : "已导入 \(count) 本电子书")
                    }
                } catch is CancellationError { }
                catch { actionError = error.localizedDescription }
            }
        }
        .onDisappear { openRevision += 1 }
        .quickLookPreview($previewURL)
        .alert("从书库删除？", isPresented: Binding(
            get: { deleteCandidate != nil }, set: { if !$0 { deleteCandidate = nil } }
        ), presenting: deleteCandidate) { book in
            Button("删除", role: .destructive) {
                Task {
                    do { try await life.deleteBook(book) }
                    catch { actionError = error.localizedDescription }
                }
            }
            Button("取消", role: .cancel) {}
        } message: { book in
            Text("《\(book.displayTitle)》及其进度、书签和划线会从箱庭书库移除。")
        }
        .alert("书库操作失败", isPresented: Binding(
            get: { actionError != nil }, set: { if !$0 { actionError = nil } }
        )) {
            Button("好", role: .cancel) {}
        } message: {
            Text(actionError ?? "")
        }
        .refreshable { await life.loadBooks(force: true); await loadComics() }
        .task { await life.loadBooks() }
        .task { await loadComics() }
        .onChange(of: scenePhase) { _, phase in
            if phase == .active && activeMangaTarget == nil { Task { await loadComics() } }
        }
        .sheet(item: $activeMangaTarget, onDismiss: { Task { await loadComics() } }) { target in
            MangaSeriesDetailSheet(comic: target.comic, autoResume: target.resume)
                .environment(life)
        }
        .sheet(isPresented: $showMangaDownloads, onDismiss: { Task { await loadComics() } }) {
            MangaDownloadsSheet()
                .environment(life)
        }
        .sheet(isPresented: $showPronunciations) {
            ReaderTTSPronunciationsSheet(player: life.books.ttsPlayer, theme: colorScheme == .dark ? .night : .paper)
                .environment(life)
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
        }
        .sheet(isPresented: $showSettings) {
            ShuxiSettingsSheet()
                .environment(life)
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
        }
        .sheet(item: $editingBook) { book in
            BookMetadataEditSheet(book: book)
                .environment(life)
                .environment(\.hkPalette, palette)
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
        }
        .sheet(item: $coReadingBook) { book in
            ReaderCoReadingSheet(
                bookId: book.id,
                bookTitle: book.displayTitle,
                chapter: book.reading.chapterTitle,
                quote: "",
                initialPrefill: "聊聊《\(book.displayTitle)》：",
                spoilerMode: "protect",
                onClose: { coReadingBook = nil }
            )
            .environment(life)
            .presentationDetents([.medium, .large])
            .presentationDragIndicator(.visible)
        }
    }

    @ViewBuilder
    private func shelfScrollContent(store: BooksStore, shelf: [LibraryBook], groups: BookShelfGroups, recent: LibraryBook?, tags: [String]) -> some View {
        ScrollView(showsIndicators: false) {
            VStack(alignment: .leading, spacing: 14) {
                if life.authExpired {
                    HStack(spacing: 10) {
                        Image(systemName: "person.crop.circle.badge.exclamationmark")
                            .font(.subheadline)
                            .foregroundStyle(palette.accent)
                        Text("登录已过期，当前仅离线可读，进度与笔记暂未同步")
                            .hkFont(12.5, .medium)
                            .foregroundStyle(palette.inkPrimary)
                            .lineLimit(2)
                        Spacer()
                        Button("重新登录") {
                            life.requestReAuthentication()
                        }
                        .hkFont(12, .semibold)
                        .foregroundStyle(ShuxiTheme.primaryButtonFg)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 5)
                        .background(ShuxiTheme.primaryButtonBg, in: Capsule())
                        .buttonStyle(.plain)
                    }
                    .padding(.horizontal, 12)
                    .padding(.vertical, 9)
                    .background(palette.accent.opacity(0.14), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                }

                if let err = store.error, !err.isEmpty {
                    SpaceStatusBanner(message: err) {
                        Task { await life.loadBooks(force: true) }
                    }
                }

                if store.outboxCount > 0 {
                    HStack(spacing: 8) {
                        Image(systemName: "arrow.triangle.2.circlepath")
                            .font(.caption)
                            .foregroundStyle(palette.accent)
                        Text("有 \(store.outboxCount) 项离线阅读记录等待联网同步")
                            .hkFont(12.5)
                            .foregroundStyle(palette.inkSecondary)
                        Spacer()
                        Button("立即同步") {
                            Task { await life.flushAllOfflineBookData() }
                        }
                        .hkFont(12, .semibold)
                        .foregroundStyle(palette.accent)
                    }
                    .padding(.horizontal, 12)
                    .padding(.vertical, 8)
                    .background(palette.surfaceMuted.opacity(0.65), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                }

                if shelfQuery.isEmpty && !searchingShelf && !hasFilters, let book = recent {
                    ContinueReadingStrip(
                        book: book,
                        startingListen: startingListenBookId == book.id,
                        open: { open(book, resume: true) },
                        onListen: { triggerListen(book) }
                    )
                }

                if !shelf.isEmpty {
                    shelfFilterBar(tags: tags)
                        .padding(.top, recent != nil && !searchingShelf && !hasFilters ? 12 : 0)
                }

                if shelf.isEmpty && store.loading {
                    ProgressView()
                        .tint(palette.inkMuted)
                        .frame(maxWidth: .infinity, minHeight: 220)
                } else if shelf.isEmpty {
                    ContentUnavailableView {
                        Label("书架还是空的", systemImage: "books.vertical")
                    } actions: {
                        Button("找书") { life.selectedTab = .discover }.buttonStyle(.borderedProminent)
                        Button("导入本机图书") { showImporter = true }.buttonStyle(.bordered)
                    }
                } else if groups.rows.isEmpty {
                    ContentUnavailableView {
                        Label("没有匹配的书", systemImage: "magnifyingglass")
                    } actions: {
                        if hasFilters { Button("清除筛选", action: resetFilters).buttonStyle(.bordered) }
                        if !shelfQuery.isEmpty {
                            Button("清除搜索") { shelfQuery = "" }.buttonStyle(.bordered)
                        }
                    }
                } else {
                    LazyVGrid(columns: columns, spacing: 22) {
                        ForEach(groups.rows) { book in
                            if let series = book.series, let volumes = groups.volumes[series.key] {
                                Button { selectedSeries = series.key } label: {
                                    SeriesTile(title: series.title, volumes: volumes)
                                }
                                .buttonStyle(HakoniwaPressStyle(scale: 0.97))
                                .matchedTransitionSource(id: series.key, in: shelfZoomNamespace)
                                .accessibilityLabel("合集《\(series.title)》，共 \(volumes.count) 册")
                            } else {
                                shelfTile(book)
                            }
                        }
                    }
                }
            }
            .padding(.horizontal, 18)
            .padding(.top, 8)
            .padding(.bottom, 28)
        }
        .scrollDismissesKeyboard(.interactively)
    }

    @ViewBuilder
    private func shelfFilterBar(tags: [String]) -> some View {
        HStack(spacing: 8) {
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 7) {
                    filterPill("全部", active: !hasFilters) {
                        HibiHaptics.selection()
                        resetFilters()
                    }
                    filterPill("在读", active: statusFilter == "reading" && mediaFilter == "all" && tagFilter.isEmpty) {
                        HibiHaptics.selection()
                        let turningOn = statusFilter != "reading"
                        resetFilters()
                        if turningOn { statusFilter = "reading" }
                    }
                    filterPill("漫画", active: mediaFilter == "comics") {
                        HibiHaptics.selection()
                        let turningOn = mediaFilter != "comics"
                        resetFilters()
                        if turningOn { mediaFilter = "comics" }
                    }
                    filterPill("可听", active: mediaFilter == "audio") {
                        HibiHaptics.selection()
                        let turningOn = mediaFilter != "audio"
                        resetFilters()
                        if turningOn { mediaFilter = "audio" }
                    }
                    ForEach(tags, id: \.self) { tag in
                        filterPill(tag, active: tagFilter == tag) {
                            HibiHaptics.selection()
                            let turningOn = tagFilter != tag
                            resetFilters()
                            if turningOn { tagFilter = tag }
                        }
                    }
                    if statusFilter == "finished" || statusFilter == "want" {
                        filterPill(statusFilter == "finished" ? "已读" : "想读", active: true) {
                            HibiHaptics.selection()
                            statusFilter = "all"
                        }
                    }
                }
            }

            Menu {
                Picker("排序", selection: $sortMode) {
                    ForEach(ShelfSort.allCases, id: \.self) { Text($0.label).tag($0) }
                }
                Divider()
                Picker("阅读状态", selection: $statusFilter) {
                    Text("全部状态").tag("all")
                    Text("在读").tag("reading")
                    Text("已读").tag("finished")
                    Text("想读").tag("want")
                }
            } label: {
                Image(systemName: "arrow.up.arrow.down")
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(palette.inkSecondary)
                    .frame(width: 34, height: 34)
                    .background(palette.surfaceMuted, in: Circle())
            }
            .accessibilityLabel("排序，\(sortMode.label)")
        }
    }

    private func filterPill(_ title: String, active: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(.subheadline.weight(active ? .semibold : .regular))
                .foregroundStyle(active ? ShuxiTheme.primaryButtonFg : palette.inkSecondary)
                .padding(.horizontal, 13)
                .frame(height: 32)
                .background(active ? ShuxiTheme.primaryButtonBg : palette.surfaceMuted, in: Capsule())
        }
        .buttonStyle(.plain)
    }

    private func shelfTile(_ book: LibraryBook, label: String? = nil) -> some View {
        BookShelfTile(book: book, label: label, open: { open(book) },
                      onInspectManga: {
                          if book.isOnlineManga, let comic = MangaNativeStore.shared.shelfById[-book.id] {
                              activeMangaTarget = MangaSheetTarget(comic: comic, resume: false)
                          }
                      },
                      onListen: { triggerListen(book) },
                      onEditMeta: { editingBook = book },
                      onAskNijika: { coReadingBook = book },
                      confirmDelete: { deleteCandidate = book })
    }

    private func loadComics() async {
        guard let client = life.client else { return }
        _ = await MangaNativeStore.shared.syncShelf(client: client)
    }

    private func triggerListen(_ book: LibraryBook) {
        guard book.id > 0, book.openableInReader, !book.isComicFile else { return }
        if life.books.ttsPlayer.isPlayingBook(book.id) {
            HibiHaptics.light()
            life.presentDramaStage()
            return
        }
        guard startingListenBookId == nil else { return }
        HibiHaptics.light()
        startingListenBookId = book.id
        Task {
            await life.startHeadlessListening(book: book)
            startingListenBookId = nil
        }
    }

    private func open(_ book: LibraryBook, resume: Bool = false) {
        if book.isOnlineManga {
            // 双端统一：轻点漫画直接进入阅读，长按菜单可查看作品详情与分话目录。
            life.books.readerDisplayMode = .originalText
            life.books.activeReader = book
            return
        }
        openRevision += 1
        if book.openableInReader {
            life.books.readerDisplayMode = .originalText
            life.books.activeReader = book
        } else {
            let revision = openRevision
            Task {
                do {
                    let url = try await life.ensureBookLocal(book)
                    if revision == openRevision { previewURL = url }
                } catch { actionError = error.localizedDescription }
            }
        }
    }

}

// MARK: - 继续阅读

private struct ContinueReadingStrip: View {
    @Environment(ShuxiModel.self) private var life
    let book: LibraryBook
    var volumeLabel: String? = nil
    var startingListen: Bool = false
    var open: () -> Void
    var onListen: () -> Void = {}

    var body: some View {
        let tts = life.books.ttsPlayer
        let isListening = tts.isPlayingBook(book.id)
        // 与书架网格使用同一份位置。按章节数估算的听书进度会把序章插画也算进去。
        let displayFraction = book.reading.fraction
        let canListen = book.id > 0 && book.openableInReader && !book.isComicFile
        let chap = book.reading.chapterTitle.isEmpty && isListening ? tts.activeChapterTitle : book.reading.chapterTitle

        let layout = typeSize.isAccessibilitySize
            ? AnyLayout(VStackLayout(alignment: .leading, spacing: 16))
            : AnyLayout(HStackLayout(alignment: .center, spacing: 18))
        layout {
            Button(action: open) {
                BookCoverView(book: book)
                    .frame(width: 106, height: 156)
            }
            .buttonStyle(HakoniwaPressStyle(scale: 0.97))
            .accessibilityLabel("阅读《\(book.displayTitle)》")

            VStack(alignment: .leading, spacing: 12) {
                Button(action: open) {
                    VStack(alignment: .leading, spacing: 5) {
                        Text(volumeLabel ?? book.displayTitle)
                            .font(.title3.bold()).lineLimit(2)
                        if !book.authors.isEmpty {
                            Text(book.authors).font(.subheadline).foregroundStyle(.secondary).lineLimit(1)
                        }
                        HStack(spacing: 5) {
                            if !chap.isEmpty && chap != book.displayTitle {
                                Text(chap).lineLimit(1)
                                Text("·")
                            }
                            Text(bookPercent(displayFraction)).monospacedDigit().fixedSize()
                        }
                        .font(.footnote).foregroundStyle(.secondary)
                    }
                    .multilineTextAlignment(.leading)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .contentShape(Rectangle())
                }.buttonStyle(.plain)

                ViewThatFits(in: .horizontal) {
                    HStack(spacing: 10) { actions(canListen, isListening) }.fixedSize()
                    VStack(alignment: .leading, spacing: 4) { actions(canListen, isListening) }
                }
            }
        }
    }

    @Environment(\.dynamicTypeSize) private var typeSize

    @ViewBuilder
    private func actions(_ canListen: Bool, _ isListening: Bool) -> some View {
        if canListen {
            Button(action: onListen) {
                HStack(spacing: 5) {
                    if startingListen { ProgressView().controlSize(.small).tint(ShuxiTheme.primaryButtonFg) }
                    else { Image(systemName: isListening ? "waveform" : "headphones") }
                    Text(isListening ? "台本" : "继续听")
                }
                .foregroundStyle(ShuxiTheme.primaryButtonFg)
                .font(.subheadline.weight(.semibold))
                .frame(minHeight: 34)
            }
            .buttonStyle(.borderedProminent)
            .buttonBorderShape(.capsule)
            .disabled(startingListen)
        }
        Button("继续读", action: open)
            .font(.subheadline.weight(.semibold))
            .buttonStyle(.bordered)
            .buttonBorderShape(.capsule)
            .controlSize(.large)
    }
}

func bookPercent(_ f: Double) -> String { "\(Int((min(max(f, 0), 1) * 100).rounded()))%" }

// MARK: - 书架上的一本

private struct SeriesTile: View {
    @Environment(\.hkPalette) private var palette
    let title: String
    let volumes: [LibraryBook]

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            Color.clear.aspectRatio(2 / 3.0, contentMode: .fit).overlay {
                ForEach(Array(volumes.prefix(3).enumerated().reversed()), id: \.element.id) { index, volume in
                    BookCoverView(book: volume)
                        .aspectRatio(2 / 3.0, contentMode: .fit)
                        .padding(.horizontal, 7)
                        .offset(x: CGFloat(index - 1) * 6, y: CGFloat(1 - index) * 4)
                }
            }
            Text(title).hkFont(13, .medium).foregroundStyle(palette.inkPrimary)
                .lineLimit(2).multilineTextAlignment(.leading)
            Text("合集 · \(volumes.count) 册").hkFont(11.5).foregroundStyle(palette.inkMuted)
        }
        .contentShape(Rectangle())
    }
}

private struct BookShelfTile: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    let book: LibraryBook
    var label: String? = nil
    var open: () -> Void
    var onInspectManga: () -> Void = {}
    var onListen: () -> Void = {}
    var onEditMeta: () -> Void = {}
    var onAskNijika: () -> Void = {}
    var confirmDelete: () -> Void

    var body: some View {
        let local = book.id > 0 && life.books.isLocal(book)
        let downloading = life.books.downloadProgress[book.id]
        let isPlaying = book.id > 0 && life.books.ttsPlayer.isPlayingBook(book.id)
        let fraction = min(max(book.reading.fraction, 0), 1)
        Button {
            HibiHaptics.light()
            open()
        } label: {
            VStack(alignment: .leading, spacing: 7) {
                BookCoverView(book: book)
                    .aspectRatio(2.0 / 3.0, contentMode: .fit)
                    .overlay(alignment: .bottom) {
                        if fraction > 0.005 {
                            GeometryReader { geo in
                                ZStack(alignment: .leading) {
                                    Rectangle().fill(Color.black.opacity(0.28))
                                    Rectangle()
                                        .fill(isPlaying ? ShuxiTheme.accent : Color.white.opacity(0.92))
                                        .frame(width: max(4, geo.size.width * fraction))
                                }
                            }
                            .frame(height: 2.5)
                        }
                    }
                    .overlay(alignment: .topTrailing) {
                        if let downloading {
                            Text("\(Int(downloading * 100))%")
                                .font(.system(size: 10, weight: .semibold).monospacedDigit())
                                .foregroundStyle(.white)
                                .padding(.horizontal, 6)
                                .padding(.vertical, 2.5)
                                .background(Color.black.opacity(0.55), in: Capsule())
                                .padding(6)
                        } else if isPlaying {
                            Image(systemName: "waveform")
                                .font(.system(size: 9.5, weight: .semibold))
                                .foregroundStyle(.white)
                                .symbolEffect(.variableColor.iterative, isActive: life.books.ttsPlayer.isPlaying && !reduceMotion)
                                .padding(5)
                                .background(ShuxiTheme.accent, in: Circle())
                                .padding(6)
                                .accessibilityLabel("正在听这本书")
                        }
                    }
                    .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
                Text(label ?? book.displayTitle)
                    .font(.footnote.weight(.medium))
                    .foregroundStyle(palette.inkPrimary)
                    .lineLimit(2, reservesSpace: true)
                    .multilineTextAlignment(.leading)
                if book.isOnlineManga && !book.reading.chapterTitle.isEmpty {
                    Text(book.reading.chapterTitle).hkFont(11.5).foregroundStyle(palette.inkMuted).lineLimit(1)
                } else if fraction > 0.005 {
                    Text(bookPercent(fraction))
                        .hkFont(11.5, mono: true)
                        .foregroundStyle(palette.inkMuted)
                } else if label != nil || !book.authors.isEmpty {
                    Text(label != nil ? "未读" : book.authors)
                        .hkFont(11.5)
                        .foregroundStyle(palette.inkMuted)
                        .lineLimit(1)
                }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(HakoniwaPressStyle(scale: 0.97))
        .contextMenu {
            if book.isOnlineManga {
                Button("继续阅读", action: open)
                Button("作品与目录", action: onInspectManga)
            } else {
            if book.openableInReader && !book.isComicFile {
                Button(action: onListen) {
                    Label("立即听书", systemImage: "headphones")
                }
            }
            if book.fileExists {
                if local {
                    Button(role: .destructive) {
                        life.deleteLocalBook(book)
                    } label: {
                        Label("删除本机缓存", systemImage: "trash")
                    }
                } else {
                    Button {
                        Task { await life.downloadBookForOffline(book) }
                    } label: {
                        Label("存到本机，离线可读", systemImage: "arrow.down.circle")
                    }
                }
            }
            Button {
                onEditMeta()
            } label: {
                Label("编辑书名、标签与封面", systemImage: "pencil")
            }
            if book.readingStatus != "finished" {
                Button {
                    Task { _ = await life.updateBookMetadata(bookId: book.id, readingStatus: "finished") }
                } label: {
                    Label("标记为已读完", systemImage: "checkmark.circle")
                }
            } else {
                Button {
                    Task { _ = await life.updateBookMetadata(bookId: book.id, readingStatus: "reading") }
                } label: {
                    Label("移回在读", systemImage: "book")
                }
            }
            Button {
                Task { await life.sendBookToWeread(book) }
            } label: {
                Label(book.wereadSent ? "再推一次到微信读书" : "推到微信读书", systemImage: "paperplane")
            }
            Button(action: onAskNijika) {
                Label("问小夏这本书", systemImage: "bubble.left")
            }
            Button(role: .destructive, action: confirmDelete) {
                Label("从书库删除", systemImage: "trash")
            }
            .disabled(downloading != nil)
            }
        }
    }

    private func badge<V: View>(_ content: V) -> some View {
        content
            .font(.system(size: 10.5, weight: .semibold))
            .foregroundStyle(.white)
            .padding(.horizontal, 5)
            .padding(.vertical, 3)
            .background(Color.black.opacity(0.48), in: RoundedRectangle(cornerRadius: 6, style: .continuous))
            .padding(5)
    }
}

// MARK: - 封面（没有封面时排一个克制的书脊）

struct BookCoverView: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.hkPalette) private var palette
    let book: LibraryBook
    @State private var image: UIImage?

    var body: some View {
        Color.clear
            .overlay {
                if let image {
                    Image(uiImage: image)
                        .resizable()
                        .scaledToFill()
                } else {
                    spine
                }
            }
            .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 8, style: .continuous).strokeBorder(Color.black.opacity(0.06), lineWidth: 0.5))
            .shadow(color: .black.opacity(0.12), radius: 6, x: 0, y: 3)
            .task(id: "\(book.id)-\(book.coverUrl)-\(book.coverUpdatedAt ?? "")-\(life.books.localTick)") {
                if book.isOnlineManga {
                    image = life.books.cachedCover(book.id)
                    if image == nil, let client = life.client {
                        image = await MangaNativeStore.shared.loadCoverImage(client: client, bookId: -book.id)
                    }
                    return
                }
                image = life.books.cachedCover(book.id)
                if image == nil { image = await life.bookCover(book) }
            }
    }

    private var spine: some View {
        let tones: [Color] = [
            Color(red: 0.55, green: 0.47, blue: 0.38), Color(red: 0.36, green: 0.42, blue: 0.40),
            Color(red: 0.45, green: 0.38, blue: 0.44), Color(red: 0.32, green: 0.36, blue: 0.45),
        ]
        let tone = tones[abs(book.id) % tones.count]
        return ZStack(alignment: .topLeading) {
            tone
            VStack(alignment: .leading, spacing: 4) {
                Text(book.displayTitle)
                    .font(.system(size: 13, weight: .semibold, design: .serif))
                    .foregroundStyle(.white.opacity(0.92))
                    .lineLimit(4)
                if !book.authors.isEmpty {
                    Text(book.authors)
                        .font(.system(size: 10))
                        .foregroundStyle(.white.opacity(0.65))
                        .lineLimit(2)
                }
            }
            .padding(10)
        }
    }
}
