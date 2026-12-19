import SwiftUI
import UniformTypeIdentifiers

// MARK: - 书架排序与筛选工具（可单测）

enum MacShelfMediaFilter: String, CaseIterable {
    case all, books, audio, comics

    var label: String {
        switch self {
        case .all: "全部图书与漫画"
        case .books: "图书"
        case .audio: "可听"
        case .comics: "漫画"
        }
    }

    var shortLabel: String? {
        switch self {
        case .all: nil
        case .books: "图书"
        case .audio: "可听"
        case .comics: "漫画"
        }
    }
}

enum MacShelfStatusFilter: String, CaseIterable {
    case all, reading, finished, want

    var label: String {
        switch self {
        case .all: "全部状态"
        case .reading: "在读"
        case .finished: "已读"
        case .want: "想读"
        }
    }

    var shortLabel: String? {
        switch self {
        case .all: nil
        case .reading: "在读"
        case .finished: "已读"
        case .want: "想读"
        }
    }
}

enum MacShelfSortMode: String, CaseIterable {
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

enum MacShelfFiltering {
    static func collectTags(from books: [LibraryBook]) -> [String] {
        var seen = Set<String>()
        var out: [String] = []
        for book in books {
            for tag in book.shelfTags where !tag.isEmpty && seen.insert(tag).inserted {
                out.append(tag)
            }
        }
        return out
    }

    static func filterAndSort(
        books: [LibraryBook],
        media: MacShelfMediaFilter,
        status: MacShelfStatusFilter,
        tag: String,
        downloadedOnly: Bool,
        query: String,
        sort: MacShelfSortMode,
        isOfflineAvailable: (LibraryBook) -> Bool
    ) -> [LibraryBook] {
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let filtered = books.filter { b in
            switch media {
            case .all: break
            case .books:
                if b.isComicFile || b.localExt == "manga" { return false }
            case .audio:
                if !b.openableInReader || b.isComicFile || b.localExt == "manga" || b.id < 0 { return false }
            case .comics:
                if !b.isComicFile && b.localExt != "manga" { return false }
            }
            if status != .all && b.readingStatus != status.rawValue { return false }
            if !tag.isEmpty && !b.shelfTags.contains(tag) { return false }
            if downloadedOnly && !isOfflineAvailable(b) { return false }
            if !q.isEmpty {
                let hay = "\(b.displayTitle) \(b.authors) \(b.series?.title ?? "") \(b.shelfTags.joined(separator: " "))".lowercased()
                if !hay.contains(q) { return false }
            }
            return true
        }
        switch sort {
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
}

func macBookPercent(_ fraction: Double) -> String {
    "\(Int((min(max(fraction, 0), 1) * 100).rounded()))%"
}

// MARK: - 主书架视图（对齐 iPhone `BooksSpaceView` + `user-taste`）

struct MacShelfView: View {
    @Environment(ShuxiModel.self) private var life

    @State private var query = ""
    @AppStorage("example.com.shelf.media") private var mediaRaw = MacShelfMediaFilter.all.rawValue
    @AppStorage("example.com.shelf.status") private var statusRaw = MacShelfStatusFilter.all.rawValue
    @AppStorage("example.com.shelf.tag") private var tagFilter = ""
    @AppStorage("example.com.shelf.sort") private var sortRaw = MacShelfSortMode.recent.rawValue
    @AppStorage("example.com.shelf.downloadedOnly") private var downloadedOnly = false

    @State private var selectedSeriesKey: String?
    @State private var importingFiles = false
    @State private var isDropTargeted = false
    @State private var startingListenBookId: Int?
    @State private var editingBook: LibraryBook?
    @State private var coReadingQuestion: MacReadingQuestion?
    @State private var deleteCandidate: LibraryBook?
    @State private var actionError: String?
    @State private var inspectingManga: MangaTitle?

    private var mediaFilter: MacShelfMediaFilter {
        MacShelfMediaFilter(rawValue: mediaRaw) ?? .all
    }
    private var statusFilter: MacShelfStatusFilter {
        MacShelfStatusFilter(rawValue: statusRaw) ?? .all
    }
    private var sortMode: MacShelfSortMode {
        MacShelfSortMode(rawValue: sortRaw) ?? .recent
    }
    private var hasFilters: Bool {
        mediaFilter != .all || statusFilter != .all || !tagFilter.isEmpty || downloadedOnly
    }
    private var filterTitle: String {
        let parts = [
            mediaFilter.shortLabel,
            statusFilter.shortLabel,
            tagFilter.isEmpty ? nil : tagFilter,
            downloadedOnly ? "已下载" : nil,
        ].compactMap { $0 }
        return parts.isEmpty ? "我的书架" : parts.joined(separator: " · ")
    }

    private var allRows: [LibraryBook] {
        life.books.library + life.books.mangaShelf.compactMap(\.shelfRow)
    }

    private func isOfflineAvailable(_ book: LibraryBook) -> Bool {
        if book.id < 0, book.localExt == "manga" {
            return !life.books.mangaStore.downloadedChapters(for: -book.id).isEmpty
        }
        return life.books.isLocal(book)
    }

    private var filteredRows: [LibraryBook] {
        MacShelfFiltering.filterAndSort(
            books: allRows,
            media: mediaFilter,
            status: statusFilter,
            tag: tagFilter,
            downloadedOnly: downloadedOnly,
            query: query,
            sort: sortMode,
            isOfflineAvailable: isOfflineAvailable
        )
    }

    private var continueBook: LibraryBook? {
        let tts = life.books.ttsPlayer
        if tts.isActive, let active = tts.activeBook {
            return allRows.first(where: { $0.id == active.id }) ?? active
        }
        return allRows
            .filter { $0.reading.lastReadAt != nil && ($0.isOnlineManga || ($0.openableInReader && $0.reading.fraction < 0.995)) }
            .max { ($0.reading.lastReadAt ?? "") < ($1.reading.lastReadAt ?? "") }
    }

    private var gridColumns: [GridItem] {
        [GridItem(.adaptive(minimum: 132, maximum: 158), spacing: 24, alignment: .top)]
    }

    private func resetFilters() {
        mediaRaw = MacShelfMediaFilter.all.rawValue
        statusRaw = MacShelfStatusFilter.all.rawValue
        tagFilter = ""
        downloadedOnly = false
    }

    var body: some View {
        let groups = BookShelfGroups(filteredRows)
        let tags = MacShelfFiltering.collectTags(from: life.books.library)

        Group {
            if let seriesKey = selectedSeriesKey, let volumes = groups.volumes[seriesKey], volumes.count >= 2 {
                seriesDetailView(title: volumes.first?.series?.title ?? "合集", volumes: volumes)
            } else {
                mainShelfView(groups: groups, tags: tags)
            }
        }
        .background(MacShuxiTheme.canvas)
        .navigationTitle(selectedSeriesKey == nil ? "书架" : (groups.volumes[selectedSeriesKey ?? ""]?.first?.series?.title ?? "合集"))
        .toolbar {
            ToolbarItemGroup {
                Toggle(isOn: $downloadedOnly) {
                    Label("已下载", systemImage: "arrow.down.circle")
                }
                .toggleStyle(.button)
                .help("只显示这台 Mac 上能离线打开的书")

                Button {
                    importingFiles = true
                } label: {
                    Label("导入", systemImage: "plus")
                }
                .keyboardShortcut("i", modifiers: [.command])
                .help("从 Finder 导入 EPUB、PDF、CBZ 等文件（⌘I）；先存本机，不上传")

                Button {
                    Task {
                        async let library: Void = life.loadBooks(force: true)
                        async let manga: Bool = life.loadMangaShelf()
                        _ = await library
                        _ = await manga
                    }
                } label: {
                    if life.books.loading { ProgressView().controlSize(.small) }
                    else { Label("刷新", systemImage: "arrow.clockwise") }
                }
            }
        }
        .searchable(text: $query, placement: .toolbar, prompt: "书名、作者、系列或标签")
        .fileImporter(isPresented: $importingFiles, allowedContentTypes: MacBookImportTypes.all, allowsMultipleSelection: true) { result in
            guard case let .success(urls) = result else { return }
            for url in urls {
                Task { await life.importLocalFileCopy(url, askBeforeCloudSync: true) }
            }
        }
        .onDrop(of: [.fileURL], isTargeted: $isDropTargeted) { providers in
            for provider in providers {
                _ = provider.loadObject(ofClass: URL.self) { url, _ in
                    guard let url else { return }
                    Task { await life.importLocalFileCopy(url, askBeforeCloudSync: true) }
                }
            }
            return !providers.isEmpty
        }
        .overlay {
            if isDropTargeted {
                ZStack {
                    MacShuxiTheme.canvas.opacity(0.86)
                    VStack(spacing: 10) {
                        Image(systemName: "tray.and.arrow.down")
                            .font(.system(size: 32, weight: .light))
                            .foregroundStyle(MacShuxiTheme.accentAdaptive)
                        Text("松开导入到书箱本机书架")
                            .font(.system(size: 16, weight: .semibold))
                            .foregroundStyle(MacShuxiTheme.label)
                        Text("支持 EPUB、PDF、CBZ、TXT 等，先仅存这台 Mac")
                            .font(.system(size: 12.5))
                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                    }
                    .padding(32)
                    .background(MacShuxiTheme.elevated, in: RoundedRectangle(cornerRadius: 18, style: .continuous))
                    .overlay {
                        RoundedRectangle(cornerRadius: 18, style: .continuous)
                            .strokeBorder(MacShuxiTheme.accentAdaptive.opacity(0.55), style: StrokeStyle(lineWidth: 1.5, dash: [6, 5]))
                    }
                }
                .allowsHitTesting(false)
                .transition(.opacity)
            }
        }
        .animation(.easeOut(duration: 0.14), value: isDropTargeted)
        .sheet(item: $editingBook) { book in
            MacBookMetadataSheet(book: book)
        }
        .sheet(item: $coReadingQuestion) { q in
            MacCoReadingSheet(question: q)
        }
        .sheet(item: $inspectingManga) { comic in
            MacMangaDetailSheet(comic: comic) { chosen, chapter, preserveProgress in
                if let chapter {
                    let sameChapter = chosen.progress?.chapter.id == chapter.id
                    if !(preserveProgress && sameChapter) {
                        life.books.mangaStore.saveProgress(book: chosen, chapter: chapter, page: 0, count: 1, client: life.client)
                    }
                }
                var row = LibraryBook(id: -chosen.id, title: chosen.title, authors: "漫画", fileExtension: "manga", readable: false)
                row.coverUrl = "/api/books/manga/\(chosen.id)/cover"
                life.books.activeReader = row
            }
        }
        .alert("从书库删除？", isPresented: Binding(
            get: { deleteCandidate != nil },
            set: { if !$0 { deleteCandidate = nil } }
        ), presenting: deleteCandidate) { book in
            Button("删除", role: .destructive) {
                Task {
                    do {
                        try await life.deleteBook(book)
                    } catch {
                        actionError = error.localizedDescription
                    }
                }
            }
            Button("取消", role: .cancel) {}
        } message: { book in
            Text("《\(book.displayTitle)》及其进度、书签和划线会从箱庭书库移除。")
        }
        .alert("书库操作失败", isPresented: Binding(
            get: { actionError != nil },
            set: { if !$0 { actionError = nil } }
        )) {
            Button("好", role: .cancel) {}
        } message: {
            Text(actionError ?? "")
        }
    }

    // MARK: - 主书架滚动内容

    private func mainShelfView(groups: BookShelfGroups, tags: [String]) -> some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 26) {
                statusBanners

                if query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && !hasFilters,
                   let book = continueBook {
                    VStack(alignment: .leading, spacing: 22) {
                        MacContinueReadingStrip(
                            book: book,
                            startingListen: startingListenBookId == book.id,
                            onOpen: { open(book) },
                            onListen: { triggerListen(book) }
                        )
                        Rectangle()
                            .fill(MacShuxiTheme.hairline)
                            .frame(height: 0.5)
                    }
                }

                if !allRows.isEmpty {
                    shelfFilterBar(tags: tags, visibleCount: groups.rows.count)
                }

                if allRows.isEmpty && life.books.loading {
                    HStack(spacing: 10) {
                        ProgressView().controlSize(.small)
                        Text("正在整理书架…")
                            .font(.system(size: 13.5))
                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 96)
                } else if allRows.isEmpty {
                    emptyShelfState
                } else if groups.rows.isEmpty {
                    noFilterMatchState
                } else {
                    LazyVGrid(columns: gridColumns, spacing: 28) {
                        ForEach(groups.rows) { book in
                            if let series = book.series, let volumes = groups.volumes[series.key] {
                                MacSeriesTile(title: series.title, volumes: volumes) {
                                    withAnimation(.easeOut(duration: 0.18)) {
                                        selectedSeriesKey = series.key
                                    }
                                }
                            } else {
                                makeShelfTile(book)
                            }
                        }
                    }
                }
            }
            .padding(.horizontal, 36)
            .padding(.top, 26)
            .padding(.bottom, 44)
        }
    }

    // MARK: - 合集下钻页

    private func seriesDetailView(title: String, volumes: [LibraryBook]) -> some View {
        let seriesRecent = volumes
            .filter { $0.reading.lastReadAt != nil && $0.openableInReader }
            .max { ($0.reading.lastReadAt ?? "") < ($1.reading.lastReadAt ?? "") }

        return ScrollView {
            VStack(alignment: .leading, spacing: 26) {
                HStack(spacing: 12) {
                    Button {
                        withAnimation(.easeOut(duration: 0.18)) {
                            selectedSeriesKey = nil
                        }
                    } label: {
                        HStack(spacing: 5) {
                            Image(systemName: "chevron.left")
                                .font(.system(size: 12, weight: .semibold))
                            Text("我的书架")
                                .font(.system(size: 13, weight: .medium))
                        }
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 5)
                        .background(MacShuxiTheme.surfaceSubtle, in: Capsule())
                    }
                    .buttonStyle(MacShuxiPressStyle())

                    Text(title)
                        .font(.system(size: 22, weight: .semibold))
                        .foregroundStyle(MacShuxiTheme.label)
                        .lineLimit(1)

                    Text("共 \(volumes.count) 册")
                        .font(.system(size: 12.5).monospacedDigit())
                        .foregroundStyle(MacShuxiTheme.labelTertiary)

                    Spacer()
                }

                if let last = seriesRecent {
                    VStack(alignment: .leading, spacing: 20) {
                        MacContinueReadingStrip(
                            book: last,
                            volumeLabel: last.series?.displayLabel,
                            startingListen: startingListenBookId == last.id,
                            onOpen: { open(last) },
                            onListen: { triggerListen(last) }
                        )
                        Rectangle()
                            .fill(MacShuxiTheme.hairline)
                            .frame(height: 0.5)
                    }
                }

                LazyVGrid(columns: gridColumns, spacing: 28) {
                    ForEach(volumes) { volume in
                        makeShelfTile(volume, label: volume.series?.displayLabel ?? "第 1 卷")
                    }
                }
            }
            .padding(.horizontal, 36)
            .padding(.top, 26)
            .padding(.bottom, 44)
        }
    }

    // MARK: - 状态条与筛选排序栏

    @ViewBuilder
    private var statusBanners: some View {
        if life.authExpired {
            HStack(spacing: 10) {
                Image(systemName: "person.crop.circle.badge.exclamationmark")
                    .font(.system(size: 13.5))
                    .foregroundStyle(MacShuxiTheme.accentAdaptive)
                Text("登录已过期，当前仅离线可读，进度与笔记暂未同步")
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundStyle(MacShuxiTheme.label)
                    .lineLimit(2)
                Spacer()
                Button("重新登录") {
                    life.requestReAuthentication()
                }
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(MacShuxiTheme.primaryButtonFg)
                .padding(.horizontal, 12)
                .padding(.vertical, 5)
                .background(MacShuxiTheme.primaryButtonBg, in: Capsule())
                .buttonStyle(.plain)
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 9)
            .background(MacShuxiTheme.accentAdaptive.opacity(0.14), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        }

        if let err = life.books.error, !err.isEmpty {
            HStack(spacing: 10) {
                Image(systemName: "wifi.exclamationmark")
                    .font(.system(size: 13))
                    .foregroundStyle(MacShuxiTheme.accentAdaptive)
                Text(err)
                    .font(.system(size: 12.5))
                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                    .lineLimit(2)
                Spacer()
                Button("重试") {
                    Task { await life.loadBooks(force: true) }
                }
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(MacShuxiTheme.accentAdaptive)
                .buttonStyle(.plain)
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 9)
            .background(MacShuxiTheme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        }

        if life.books.outboxCount > 0 {
            HStack(spacing: 10) {
                Image(systemName: "arrow.triangle.2.circlepath")
                    .font(.system(size: 12.5))
                    .foregroundStyle(MacShuxiTheme.accentAdaptive)
                Text("有 \(life.books.outboxCount) 项离线阅读记录等待联网同步")
                    .font(.system(size: 12.5))
                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                Spacer()
                Button("立即同步") {
                    Task { await life.flushAllOfflineBookData() }
                }
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(MacShuxiTheme.accentAdaptive)
                .buttonStyle(.plain)
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 9)
            .background(MacShuxiTheme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        }
    }

    private func shelfFilterBar(tags: [String], visibleCount: Int) -> some View {
        HStack(spacing: 10) {
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 7) {
                    shelfFilterPill("全部", active: !hasFilters) {
                        resetFilters()
                    }
                    shelfFilterPill("在读", active: statusFilter == .reading && mediaFilter == .all && tagFilter.isEmpty && !downloadedOnly) {
                        let turningOn = statusFilter != .reading
                        resetFilters()
                        if turningOn { statusRaw = MacShelfStatusFilter.reading.rawValue }
                    }
                    shelfFilterPill("漫画", active: mediaFilter == .comics) {
                        let turningOn = mediaFilter != .comics
                        resetFilters()
                        if turningOn { mediaRaw = MacShelfMediaFilter.comics.rawValue }
                    }
                    shelfFilterPill("可听", active: mediaFilter == .audio) {
                        let turningOn = mediaFilter != .audio
                        resetFilters()
                        if turningOn { mediaRaw = MacShelfMediaFilter.audio.rawValue }
                    }
                    ForEach(tags, id: \.self) { tag in
                        shelfFilterPill(tag, active: tagFilter == tag) {
                            let turningOn = tagFilter != tag
                            resetFilters()
                            if turningOn { tagFilter = tag }
                        }
                    }
                    if statusFilter == .finished || statusFilter == .want {
                        shelfFilterPill(statusFilter.label, active: true) {
                            statusRaw = MacShelfStatusFilter.all.rawValue
                        }
                    }
                }
            }

            Text(countSubtitle(visibleCount: visibleCount))
                .font(.system(size: 11.5).monospacedDigit())
                .foregroundStyle(MacShuxiTheme.labelTertiary)
                .fixedSize()

            Menu {
                Picker("排序", selection: $sortRaw) {
                    ForEach(MacShelfSortMode.allCases, id: \.rawValue) { mode in
                        Text(mode.label).tag(mode.rawValue)
                    }
                }
                Divider()
                Picker("阅读状态", selection: $statusRaw) {
                    ForEach(MacShelfStatusFilter.allCases, id: \.rawValue) { item in
                        Text(item.label).tag(item.rawValue)
                    }
                }
            } label: {
                HStack(spacing: 5) {
                    Image(systemName: "arrow.up.arrow.down")
                        .font(.system(size: 11))
                    Text(sortMode.label)
                        .font(.system(size: 12, weight: .medium))
                }
                .foregroundStyle(MacShuxiTheme.labelSecondary)
                .padding(.horizontal, 10)
                .padding(.vertical, 5)
                .background(MacShuxiTheme.surfaceSubtle, in: Capsule())
            }
            .menuStyle(.borderlessButton)
            .fixedSize()
        }
    }

    private func shelfFilterPill(_ title: String, active: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: 12.5, weight: active ? .semibold : .regular))
                .foregroundStyle(active ? MacShuxiTheme.primaryButtonFg : MacShuxiTheme.labelSecondary)
                .padding(.horizontal, 12)
                .frame(height: 28)
                .background(active ? MacShuxiTheme.primaryButtonBg : MacShuxiTheme.surfaceSubtle, in: Capsule())
        }
        .buttonStyle(MacShuxiPressStyle())
    }

    private func countSubtitle(visibleCount: Int) -> String {
        if hasFilters || !query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return "\(visibleCount) 项"
        }
        var parts = ["\(life.books.library.count) 本"]
        if !life.books.mangaShelf.isEmpty { parts.append("\(life.books.mangaShelf.count) 部漫画") }
        if life.books.mangaError != nil { parts.append("漫画暂未连上") }
        return parts.joined(separator: " · ")
    }

    // MARK: - 空状态

    private var emptyShelfState: some View {
        VStack(spacing: 14) {
            Image(systemName: "books.vertical")
                .font(.system(size: 40, weight: .light))
                .foregroundStyle(MacShuxiTheme.labelTertiary)
            Text(life.books.error ?? "书架还是空的")
                .font(.system(size: 15, weight: .medium))
                .foregroundStyle(MacShuxiTheme.label)
            Text("登录后即可同步书库，也可以直接把 EPUB、PDF 或漫画拖进来阅读。")
                .font(.system(size: 13))
                .foregroundStyle(MacShuxiTheme.labelSecondary)
                .multilineTextAlignment(.center)
                .frame(maxWidth: 420)
            Button {
                importingFiles = true
            } label: {
                Text("导入本机图书")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(MacShuxiTheme.primaryButtonFg)
                    .padding(.horizontal, 18)
                    .padding(.vertical, 8)
                    .background(MacShuxiTheme.primaryButtonBg, in: Capsule())
            }
            .buttonStyle(MacShuxiPressStyle())
            .padding(.top, 4)
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 92)
    }

    private var noFilterMatchState: some View {
        VStack(spacing: 12) {
            Image(systemName: "magnifyingglass")
                .font(.system(size: 32, weight: .light))
                .foregroundStyle(MacShuxiTheme.labelTertiary)
            Text("没有匹配的书")
                .font(.system(size: 14.5, weight: .medium))
                .foregroundStyle(MacShuxiTheme.label)
            HStack(spacing: 10) {
                if hasFilters {
                    Button("清除筛选", action: resetFilters)
                }
                if !query.isEmpty {
                    Button("清除搜索") { query = "" }
                }
            }
            .padding(.top, 2)
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 84)
    }

    // MARK: - 动作分发

    private func makeShelfTile(_ book: LibraryBook, label: String? = nil) -> some View {
        MacShelfBookTile(
            book: book,
            label: label,
            onOpen: { open(book) },
            onInspectManga: {
                let mid = -book.id
                inspectingManga = life.books.mangaStore.shelfById[mid]
                    ?? life.books.mangaShelf.first(where: { $0.id == mid })
                    ?? MangaTitle(id: mid, title: book.displayTitle, lang: life.books.mangaStore.selectedLang.rawValue)
            },
            onListen: { triggerListen(book) },
            onEditMeta: { editingBook = book },
            onAskXiaoxia: {
                coReadingQuestion = MacReadingQuestion(
                    bookId: book.id,
                    bookTitle: book.displayTitle,
                    chapter: book.reading.chapterTitle,
                    quote: "",
                    initialPrefill: "聊聊《\(book.displayTitle)》："
                )
            },
            onConfirmDelete: { deleteCandidate = book }
        )
    }

    private func open(_ book: LibraryBook) {
        if book.id < 0 && book.localExt == "manga" {
            life.books.activeReader = book
            return
        }
        guard book.openableInReader else {
            life.showNotice("\(book.localExt.uppercased()) 格式暂时只能保存原文件，暂不支持直接阅读")
            return
        }
        life.books.activeReader = book
    }

    private func triggerListen(_ book: LibraryBook) {
        guard book.id > 0, book.openableInReader, !book.isComicFile else { return }
        let tts = life.books.ttsPlayer
        if tts.isPlayingBook(book.id) {
            withAnimation(.easeOut(duration: 0.2)) {
                tts.presentDramaStage()
            }
            return
        }
        guard startingListenBookId == nil else { return }
        startingListenBookId = book.id
        Task {
            let saved = life.localBookReading(book).state
            let chapter = saved.currentChapterIndex ?? BookReadingState.epubSpineIndex(fromCFI: book.reading.cfi) ?? 0
            let ok = await tts.start(book: book, chapterIndex: chapter, startSentence: 0, life: life, openStage: true)
            if !ok {
                life.showNotice(tts.statusMessage ?? "暂时无法开始听读")
            }
            startingListenBookId = nil
        }
    }
}

// MARK: - 顶部无框「继续阅读 / 继续听」条（对齐 iOS `ContinueReadingStrip`）

private struct MacContinueReadingStrip: View {
    @Environment(ShuxiModel.self) private var life
    let book: LibraryBook
    var volumeLabel: String? = nil
    var startingListen: Bool = false
    var onOpen: () -> Void
    var onListen: () -> Void

    @State private var hoveringCover = false

    var body: some View {
        let tts = life.books.ttsPlayer
        let isListening = tts.isPlayingBook(book.id)
        let fraction = min(max(book.reading.fraction, 0), 1)
        let canListen = book.id > 0 && book.openableInReader && !book.isComicFile
        let chap = (book.reading.chapterTitle.isEmpty && isListening) ? tts.activeChapterTitle : book.reading.chapterTitle

        HStack(alignment: .center, spacing: 24) {
            Button(action: onOpen) {
                MacBookCover(book: book)
                    .frame(width: 112, height: 168)
                    .scaleEffect(hoveringCover ? 1.02 : 1.0)
                    .animation(.easeOut(duration: 0.16), value: hoveringCover)
            }
            .buttonStyle(MacShuxiPressStyle(scale: 0.98))
            .onHover { hoveringCover = $0 }
            .accessibilityLabel("阅读《\(book.displayTitle)》")

            VStack(alignment: .leading, spacing: 14) {
                Button(action: onOpen) {
                    VStack(alignment: .leading, spacing: 6) {
                        HStack(spacing: 6) {
                            if isListening {
                                Image(systemName: "waveform")
                                    .font(.system(size: 11, weight: .semibold))
                                    .symbolEffect(.variableColor.iterative, isActive: tts.isPlaying)
                            }
                            Text(isListening ? (tts.isPlaying ? "正在听" : "已暂停听读") : "继续阅读")
                                .font(.system(size: 12, weight: .semibold))
                        }
                        .foregroundStyle(MacShuxiTheme.accentAdaptive)

                        Text(volumeLabel ?? book.displayTitle)
                            .font(.system(size: 24, weight: .semibold))
                            .foregroundStyle(MacShuxiTheme.label)
                            .lineLimit(2)

                        if !book.authors.isEmpty {
                            Text(book.authors)
                                .font(.system(size: 13.5))
                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                                .lineLimit(1)
                        }

                        HStack(spacing: 6) {
                            if !chap.isEmpty && chap != book.displayTitle {
                                Text(chap).lineLimit(1)
                                Text("·")
                            }
                            Text(macBookPercent(fraction))
                                .monospacedDigit()
                                .fixedSize()
                        }
                        .font(.system(size: 12.5))
                        .foregroundStyle(MacShuxiTheme.labelTertiary)

                        GeometryReader { geo in
                            ZStack(alignment: .leading) {
                                Capsule().fill(MacShuxiTheme.hairline)
                                Capsule()
                                    .fill(MacShuxiTheme.label.opacity(0.78))
                                    .frame(width: max(fraction > 0 ? 4 : 0, geo.size.width * fraction))
                            }
                        }
                        .frame(maxWidth: 320, maxHeight: 3)
                        .padding(.top, 2)
                    }
                    .multilineTextAlignment(.leading)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)

                HStack(spacing: 10) {
                    if canListen {
                        Button(action: onListen) {
                            HStack(spacing: 6) {
                                if startingListen {
                                    ProgressView().controlSize(.small)
                                } else {
                                    Image(systemName: isListening ? "waveform" : "headphones")
                                        .font(.system(size: 12.5, weight: .semibold))
                                        .symbolEffect(.variableColor.iterative, isActive: isListening && tts.isPlaying)
                                }
                                Text(isListening ? "台本" : "继续听")
                                    .font(.system(size: 13, weight: .semibold))
                            }
                            .foregroundStyle(MacShuxiTheme.primaryButtonFg)
                            .padding(.horizontal, 18)
                            .frame(height: 34)
                            .background(MacShuxiTheme.primaryButtonBg, in: Capsule())
                        }
                        .buttonStyle(MacShuxiPressStyle())
                        .disabled(startingListen)

                        Button(action: onOpen) {
                            Text("继续读")
                                .font(.system(size: 13, weight: .semibold))
                                .foregroundStyle(MacShuxiTheme.label)
                                .padding(.horizontal, 18)
                                .frame(height: 34)
                                .background(MacShuxiTheme.surfaceSubtle, in: Capsule())
                                .overlay {
                                    Capsule().strokeBorder(MacShuxiTheme.hairline, lineWidth: 0.7)
                                }
                        }
                        .buttonStyle(MacShuxiPressStyle())
                    } else {
                        Button(action: onOpen) {
                            HStack(spacing: 6) {
                                Image(systemName: "book.pages")
                                    .font(.system(size: 12.5, weight: .semibold))
                                Text("继续读")
                                    .font(.system(size: 13, weight: .semibold))
                            }
                            .foregroundStyle(MacShuxiTheme.primaryButtonFg)
                            .padding(.horizontal, 18)
                            .frame(height: 34)
                            .background(MacShuxiTheme.primaryButtonBg, in: Capsule())
                        }
                        .buttonStyle(MacShuxiPressStyle())
                    }
                }
            }
        }
    }
}

// MARK: - 系列三层叠放封面卡片（对齐 iOS `SeriesTile`）

private struct MacSeriesTile: View {
    let title: String
    let volumes: [LibraryBook]
    var onOpen: () -> Void

    @State private var hovering = false

    var body: some View {
        Button(action: onOpen) {
            VStack(alignment: .leading, spacing: 8) {
                Color.clear
                    .aspectRatio(2.0 / 3.0, contentMode: .fit)
                    .overlay {
                        ForEach(Array(volumes.prefix(3).enumerated().reversed()), id: \.element.id) { index, volume in
                            MacBookCover(book: volume)
                                .aspectRatio(2.0 / 3.0, contentMode: .fit)
                                .padding(.horizontal, 8)
                                .offset(
                                    x: CGFloat(index - 1) * (hovering ? 9 : 6),
                                    y: CGFloat(1 - index) * (hovering ? 5 : 4)
                                )
                        }
                    }
                    .animation(.easeOut(duration: 0.18), value: hovering)

                Text(title)
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(MacShuxiTheme.label)
                    .lineLimit(2, reservesSpace: true)
                    .multilineTextAlignment(.leading)

                Text("合集 · \(volumes.count) 册")
                    .font(.system(size: 11.5).monospacedDigit())
                    .foregroundStyle(MacShuxiTheme.labelTertiary)
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(MacShuxiPressStyle(scale: 0.97))
        .onHover { hovering = $0 }
        .accessibilityLabel("合集《\(title)》，共 \(volumes.count) 册")
    }
}

// MARK: - 书架单本封面格（对齐 iOS `BookShelfTile`）

private struct MacShelfBookTile: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.openWindow) private var openWindow
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    let book: LibraryBook
    var label: String? = nil
    var onOpen: () -> Void
    var onInspectManga: () -> Void = {}
    var onListen: () -> Void
    var onEditMeta: () -> Void
    var onAskXiaoxia: () -> Void
    var onConfirmDelete: () -> Void

    @State private var hovering = false

    var body: some View {
        let local = book.id > 0 && life.books.isLocal(book)
        let downloading = life.books.downloadProgress[book.id]
        let isLocalOnlyImport = book.id < 0 && book.localExt != "manga"
        let isPlaying = book.id > 0 && life.books.ttsPlayer.isPlayingBook(book.id)
        let fraction = min(max(book.reading.fraction, 0), 1)

        Button(action: onOpen) {
            VStack(alignment: .leading, spacing: 8) {
                MacBookCover(book: book)
                    .aspectRatio(2.0 / 3.0, contentMode: .fit)
                    .overlay(alignment: .bottom) {
                        if fraction > 0.005 {
                            GeometryReader { geo in
                                ZStack(alignment: .leading) {
                                    Rectangle().fill(Color.black.opacity(0.28))
                                    Rectangle()
                                        .fill(isPlaying ? MacShuxiTheme.accentAdaptive : Color.white.opacity(0.92))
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
                                .background(Color.black.opacity(0.56), in: Capsule())
                                .padding(6)
                        } else if isPlaying {
                            Image(systemName: "waveform")
                                .font(.system(size: 10, weight: .semibold))
                                .foregroundStyle(.white)
                                .symbolEffect(.variableColor.iterative, isActive: life.books.ttsPlayer.isPlaying && !reduceMotion)
                                .padding(5)
                                .background(MacShuxiTheme.accentAdaptive, in: Circle())
                                .padding(6)
                                .accessibilityLabel("正在听这本书")
                        }
                    }
                    .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
                    .scaleEffect(hovering ? 1.022 : 1.0)
                    .animation(.easeOut(duration: 0.16), value: hovering)

                Text(label ?? book.displayTitle)
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(MacShuxiTheme.label)
                    .lineLimit(2, reservesSpace: true)
                    .multilineTextAlignment(.leading)

                if book.localExt == "manga" && !book.reading.chapterTitle.isEmpty {
                    Text(book.reading.chapterTitle)
                        .font(.system(size: 11.5))
                        .foregroundStyle(MacShuxiTheme.labelTertiary)
                        .lineLimit(1)
                } else if fraction > 0.005 {
                    Text(macBookPercent(fraction))
                        .font(.system(size: 11.5).monospacedDigit())
                        .foregroundStyle(MacShuxiTheme.labelTertiary)
                } else {
                    Text(label != nil ? "未读" : (book.authors.isEmpty ? book.localExt.uppercased() : book.authors))
                        .font(.system(size: 11.5))
                        .foregroundStyle(MacShuxiTheme.labelTertiary)
                        .lineLimit(1)
                }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(MacShuxiPressStyle(scale: 0.97))
        .onHover { hovering = $0 }
        .contextMenu {
            if book.openableInReader || book.isOnlineManga {
                Button {
                    openWindow(id: "reader", value: book.id)
                } label: {
                    Label("在新窗口打开", systemImage: "macwindow.badge.plus")
                }
                Divider()
            }
            if isLocalOnlyImport {
                Button {
                    Task { await life.syncLocalBookToCloud(book) }
                } label: {
                    Label("同步到箱庭书库", systemImage: "icloud.and.arrow.up")
                }
                Button(role: .destructive) {
                    life.deleteLocalBook(book)
                } label: {
                    Label("删除本机导入的书籍", systemImage: "trash")
                }
            } else if book.id < 0, book.localExt == "manga" {
                Button("打开漫画", action: onOpen)
                Button("作品详情与分话缓存", action: onInspectManga)
                if let manga = life.books.mangaStore.shelfById[-book.id] {
                    Button(manga.pinned == true ? "从书架取消固定" : "固定到书架") {
                        life.books.mangaStore.togglePin(book: manga, client: life.client)
                        life.refreshMangaShelfFromLocalStore()
                    }
                }
            } else {
                if book.openableInReader && !book.isComicFile {
                    Button(action: onListen) {
                        Label(life.books.ttsPlayer.isPlayingBook(book.id) ? "打开广播剧台本" : "立即听书", systemImage: life.books.ttsPlayer.isPlayingBook(book.id) ? "waveform" : "headphones")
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
                Divider()
                Button(action: onEditMeta) {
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
                Button(action: onAskXiaoxia) {
                    Label("问小夏这本书", systemImage: "bubble.left")
                }
                Divider()
                Button(role: .destructive, action: onConfirmDelete) {
                    Label("从书库删除", systemImage: "trash")
                }
                .disabled(downloading != nil)
            }
        }
    }

    private func cornerBadge<V: View>(_ content: V) -> some View {
        content
            .font(.system(size: 10.5, weight: .semibold))
            .foregroundStyle(.white)
            .padding(.horizontal, 5.5)
            .padding(.vertical, 3.5)
            .background(Color.black.opacity(0.48), in: RoundedRectangle(cornerRadius: 6, style: .continuous))
            .padding(6)
    }
}

// MARK: - 封面（无封面时排四色克制书脊，对齐 iOS `BookCoverView`）

struct MacBookCover: View {
    @Environment(ShuxiModel.self) private var life
    let book: LibraryBook
    @State private var image: ShuxiImage?

    var body: some View {
        Color.clear
            .overlay {
                if let image {
                    Image(nsImage: image)
                        .resizable()
                        .scaledToFill()
                } else {
                    spineFallback
                }
            }
            .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
            .overlay {
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .strokeBorder(Color.black.opacity(0.07), lineWidth: 0.5)
            }
            .shadow(color: .black.opacity(0.13), radius: 7, x: 0, y: 3)
            .task(id: "\(book.id)-\(book.coverUrl)-\(book.coverUpdatedAt ?? "")-\(life.books.localTick)") {
                await loadCover()
            }
    }

    private var spineFallback: some View {
        let tone = MacShuxiTheme.spineTones[abs(book.id) % MacShuxiTheme.spineTones.count]
        return ZStack(alignment: .topLeading) {
            tone
            VStack(alignment: .leading, spacing: 5) {
                Text(book.displayTitle)
                    .font(.system(size: 13.5, weight: .semibold, design: .serif))
                    .foregroundStyle(.white.opacity(0.92))
                    .lineLimit(4)
                    .multilineTextAlignment(.leading)
                if !book.authors.isEmpty {
                    Text(book.authors)
                        .font(.system(size: 10.5))
                        .foregroundStyle(.white.opacity(0.68))
                        .lineLimit(2)
                }
            }
            .padding(11)
        }
    }

    private func loadCover() async {
        if book.id < 0, book.localExt == "manga" {
            if let cached = life.books.cachedCover(book.id) {
                image = cached
                return
            }
            if let data = life.books.local.cachedCover(bookId: book.id), let img = ShuxiImage(data: data) {
                image = img
                return
            }
            if let client = life.client {
                if let loaded = await life.books.mangaStore.loadCoverImage(client: client, bookId: -book.id) {
                    image = loaded
                    return
                }
                if let data = try? await client.getData("api/books/manga/\(-book.id)/cover", owner: true),
                   let img = ShuxiImage(data: data) {
                    life.books.local.saveCover(data, bookId: book.id)
                    image = img
                }
            }
            return
        }
        if let cached = life.books.cachedCover(book.id) {
            image = cached
            return
        }
        image = await life.bookCover(book)
    }
}

enum MacBookImportTypes {
    static let all: [UTType] = [
        .init(importedAs: "org.idpf.epub-container"),
        .pdf,
        .plainText,
        .init(importedAs: "org.hakoniwa.ebook.mobi"),
        .init(importedAs: "org.hakoniwa.ebook.azw3"),
        .init(importedAs: "org.hakoniwa.ebook.fb2"),
        .init(importedAs: "org.hakoniwa.ebook.cbz"),
    ]
}
