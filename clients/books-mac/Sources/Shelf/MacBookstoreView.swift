import SwiftUI

struct MacBookstoreView: View {
    @Environment(ShuxiModel.self) private var life
    @State private var mode: StoreMode = .books
    @State private var query = ""
    @State private var formatExt = ""
    @State private var expandedRef: String? = nil

    @State private var mangaItems: [MangaCatalogBook] = []
    @State private var mangaPage = 1
    @State private var mangaHasMore = false
    @State private var mangaLoading = false
    @State private var mangaError: String?
    @State private var mangaLoadedLang: MangaSourceLang?
    @State private var mangaLoadedQuery = ""
    @State private var inspectingManga: MangaTitle?

    private enum StoreMode: String, CaseIterable, Identifiable {
        case books = "图书"
        case manga = "漫画"
        var id: String { rawValue }
    }

    private let discoveryTerms: [(String, [String])] = [
        ("日文文库与轻小说", ["入間人間", "西尾維新", "米澤穂信", "村上春樹"]),
        ("华语与世界文学", ["鲁迅", "夏目漱石", "芥川龙之介", "卡夫卡"]),
    ]

    private var mangaStore: MangaNativeStore { life.books.mangaStore }

    var body: some View {
        Group {
            if mode == .books {
                booksResultsBody
            } else {
                mangaCatalogBody
            }
        }
        .background(MacShuxiTheme.canvas)
        .navigationTitle("书城")
        .searchable(
            text: $query,
            placement: .toolbar,
            prompt: mode == .books ? "书名、作者或 ISBN" : "搜漫画作品名"
        )
        .onSubmit(of: .search) { runSearch() }
        .onChange(of: query) { _, next in
            let trimmed = next.trimmingCharacters(in: .whitespacesAndNewlines)
            if trimmed.isEmpty {
                if mode == .books {
                    life.books.clearSearch()
                } else if !mangaLoadedQuery.isEmpty {
                    Task { await loadMangaCatalog(reset: true) }
                }
            }
        }
        .toolbar {
            ToolbarItem(placement: .principal) {
                Picker("", selection: $mode) {
                    ForEach(StoreMode.allCases) { m in
                        Text(m.rawValue).tag(m)
                    }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .frame(width: 152)
            }
            ToolbarItem(placement: .primaryAction) {
                if mode == .books {
                    Picker("格式", selection: $formatExt) {
                        Text("全部格式").tag("")
                        Text("EPUB").tag("epub")
                        Text("PDF").tag("pdf")
                    }
                    .frame(width: 112)
                    .onChange(of: formatExt) { _, _ in
                        if !query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                            runSearch()
                        }
                    }
                } else {
                    Picker("漫画源", selection: Binding(
                        get: { mangaStore.selectedLang },
                        set: { next in
                            mangaStore.selectedLang = next
                            Task { await loadMangaCatalog(reset: true) }
                        }
                    )) {
                        ForEach(MangaSourceLang.allCases) { src in
                            Text(src.displayName).tag(src)
                        }
                    }
                    .frame(width: 136)
                }
            }
        }
        .onChange(of: mode) { _, next in
            if next == .manga && mangaItems.isEmpty && !mangaLoading {
                Task { await loadMangaCatalog(reset: true) }
            }
        }
        .sheet(item: $inspectingManga) { comic in
            MacMangaDetailSheet(comic: comic) { chosen, chapter, preserveProgress in
                openOnlineManga(chosen, chapter: chapter, preserveProgress: preserveProgress)
            }
        }
    }

    private func openOnlineManga(_ comic: MangaTitle, chapter: MangaChapter?, preserveProgress: Bool = false) {
        var title = comic
        if let chapter {
            let sameChapter = title.progress?.chapter.id == chapter.id
            if !(preserveProgress && sameChapter) {
                life.books.mangaStore.saveProgress(book: title, chapter: chapter, page: 0, count: 1, client: life.client)
            }
            title = life.books.mangaStore.shelfById[comic.id] ?? title
        }
        if !life.books.mangaShelf.contains(where: { $0.id == title.id }) {
            life.books.mangaShelf.insert(title, at: 0)
        }
        var row = LibraryBook(id: -title.id, title: title.title, authors: "漫画", fileExtension: "manga", readable: false)
        row.coverUrl = "/api/books/manga/\(title.id)/cover"
        life.books.activeReader = row
    }

    // MARK: - 图书检索

    private var booksResultsBody: some View {
        Group {
            if life.books.searching {
                HStack(spacing: 10) {
                    ProgressView().controlSize(.small)
                    Text("正在找书…")
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if let error = life.books.searchError, life.books.searchResults.isEmpty {
                VStack(spacing: 12) {
                    Image(systemName: "magnifyingglass")
                        .font(.system(size: 34, weight: .light))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                    Text(error)
                        .font(.system(size: 14))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if life.books.searchResults.isEmpty {
                ScrollView {
                    VStack(alignment: .leading, spacing: 22) {
                        ForEach(discoveryTerms, id: \.0) { section, terms in
                            VStack(alignment: .leading, spacing: 10) {
                                Text(section)
                                    .font(.system(size: 14, weight: .semibold))
                                    .foregroundStyle(MacShuxiTheme.label)
                                MacFlowWrapLayout(spacing: 8) {
                                    ForEach(terms, id: \.self) { term in
                                        Button {
                                            query = term
                                            runSearch()
                                        } label: {
                                            Text(term)
                                                .font(.system(size: 12.5, weight: .medium))
                                                .foregroundStyle(MacShuxiTheme.label)
                                                .padding(.horizontal, 12)
                                                .padding(.vertical, 6)
                                                .background(MacShuxiTheme.surfaceSubtle, in: Capsule())
                                        }
                                        .buttonStyle(MacShuxiPressStyle())
                                    }
                                }
                            }
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 34)
                    .padding(.vertical, 26)
                }
            } else {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 0) {
                        ForEach(Array(life.books.searchResults.enumerated()), id: \.element.id) { index, item in
                            MacBookSearchRow(
                                item: item,
                                expanded: expandedRef == item.ref,
                                onToggleExpand: {
                                    withAnimation(.easeOut(duration: 0.16)) {
                                        expandedRef = (expandedRef == item.ref) ? nil : item.ref
                                    }
                                }
                            )
                            if index < life.books.searchResults.count - 1 {
                                Rectangle()
                                    .fill(MacShuxiTheme.hairline)
                                    .frame(height: 0.5)
                            }
                        }
                    }
                    .padding(.horizontal, 36)
                    .padding(.vertical, 10)
                }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    // MARK: - 在线漫画书城

    private var mangaCatalogBody: some View {
        Group {
            if life.client == nil {
                VStack(spacing: 10) {
                    Image(systemName: "wifi.slash")
                        .font(.system(size: 32, weight: .light))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                    Text("连接箱庭书库后即可浏览和搜索在线漫画")
                        .font(.system(size: 14))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if mangaLoading && mangaItems.isEmpty {
                HStack(spacing: 10) {
                    ProgressView().controlSize(.small)
                    Text("正在拉取 \(mangaStore.selectedLang.displayName)…")
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if let mangaError, mangaItems.isEmpty {
                VStack(spacing: 12) {
                    Image(systemName: "exclamationmark.triangle")
                        .font(.system(size: 32, weight: .light))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                    Text(mangaError)
                        .font(.system(size: 13.5))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                    Button("重试") { Task { await loadMangaCatalog(reset: true) } }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if mangaItems.isEmpty {
                VStack(spacing: 10) {
                    Image(systemName: "book.pages")
                        .font(.system(size: 32, weight: .light))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                    Text("没有找到匹配的漫画")
                        .font(.system(size: 14))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollView {
                    VStack(spacing: 22) {
                        LazyVGrid(columns: [GridItem(.adaptive(minimum: 124, maximum: 152), spacing: 20, alignment: .top)], spacing: 22) {
                            ForEach(mangaItems) { item in
                                MacMangaCatalogCell(item: item, lang: mangaStore.selectedLang) { comic in
                                    inspectingManga = comic
                                }
                            }
                        }
                        if mangaHasMore {
                            Button {
                                Task { await loadMangaCatalog(reset: false) }
                            } label: {
                                if mangaLoading { ProgressView().controlSize(.small) }
                                else { Text("加载更多") }
                            }
                            .disabled(mangaLoading)
                        }
                    }
                    .padding(.horizontal, 34)
                    .padding(.vertical, 24)
                }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private func runSearch() {
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines)
        if mode == .books {
            guard !q.isEmpty else { return }
            life.searchBooks(q, ext: formatExt)
        } else {
            Task { await loadMangaCatalog(reset: true) }
        }
    }

    private func loadMangaCatalog(reset: Bool) async {
        guard let client = life.client else { return }
        let lang = mangaStore.selectedLang
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines)
        let targetPage = reset ? 1 : (mangaPage + 1)
        mangaLoading = true
        mangaError = nil
        if reset {
            mangaItems = []
            mangaPage = 1
            mangaHasMore = false
        }
        defer { mangaLoading = false }
        do {
            let res = try await mangaStore.fetchCatalog(client: client, lang: lang, page: targetPage, query: q)
            let existing = Set(mangaItems.map(\.id))
            let appended = res.items.filter { !existing.contains($0.id) }
            mangaItems.append(contentsOf: appended)
            mangaPage = targetPage
            mangaHasMore = res.more
            mangaLoadedLang = lang
            mangaLoadedQuery = q
        } catch {
            mangaError = error.localizedDescription
        }
    }
}

private struct MacBookSearchRow: View {
    @Environment(ShuxiModel.self) private var life
    let item: BookSearchItem
    var expanded: Bool = false
    var onToggleExpand: () -> Void = {}
    @State private var adding = false
    @State private var addedBook: LibraryBook?

    private var existingBook: LibraryBook? {
        if let addedBook { return addedBook }
        let target = item.title.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !target.isEmpty else { return nil }
        return life.books.library.first {
            $0.id > 0 && $0.displayTitle.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() == target
        }
    }

    var body: some View {
        let tone = MacShuxiTheme.spineTones[abs(item.id.hashValue) % MacShuxiTheme.spineTones.count]
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .center, spacing: 16) {
                Button(action: onToggleExpand) {
                    HStack(alignment: .center, spacing: 16) {
                        ZStack(alignment: .topLeading) {
                            tone
                            if let url = URL(string: item.cover), !item.cover.isEmpty {
                                AsyncImage(url: url) { phase in
                                    if let img = phase.image {
                                        img.resizable().scaledToFill()
                                    }
                                }
                            } else {
                                Text(item.title)
                                    .font(.system(size: 9, weight: .semibold, design: .serif))
                                    .foregroundStyle(.white.opacity(0.92))
                                    .lineLimit(3)
                                    .padding(6)
                            }
                        }
                        .frame(width: expanded ? 62 : 48, height: expanded ? 93 : 72)
                        .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
                        .shadow(color: .black.opacity(0.10), radius: 4, x: 0, y: 2)

                        VStack(alignment: .leading, spacing: 5) {
                            Text(item.title)
                                .font(.system(size: 15, weight: .medium))
                                .foregroundStyle(MacShuxiTheme.label)
                                .lineLimit(expanded ? 4 : 2)
                            Text([item.authorsText, item.year, item.language, item.fileExtension.uppercased(), item.size].filter { !$0.isEmpty }.joined(separator: " · "))
                                .font(.system(size: 12))
                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                                .lineLimit(expanded ? 3 : 1)
                            if expanded {
                                HStack(spacing: 12) {
                                    if !item.publisher.isEmpty {
                                        Text("出版：\(item.publisher)")
                                    }
                                    if !item.fileExtension.isEmpty {
                                        Text("格式：\(item.fileExtension.uppercased())")
                                    }
                                    if !item.size.isEmpty {
                                        Text("大小：\(item.size)")
                                    }
                                }
                                .font(.system(size: 11.5))
                                .foregroundStyle(MacShuxiTheme.labelTertiary)
                                .padding(.top, 2)
                            }
                        }
                        Spacer(minLength: 8)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)

                if let book = existingBook {
                    Button {
                        life.books.activeReader = book
                    } label: {
                        Text("去阅读")
                            .font(.system(size: 12.5, weight: .semibold))
                            .foregroundStyle(MacShuxiTheme.label)
                            .padding(.horizontal, 14)
                            .frame(height: 30)
                            .background(MacShuxiTheme.surfaceSubtle, in: Capsule())
                    }
                    .buttonStyle(MacShuxiPressStyle())
                } else {
                    Button {
                        adding = true
                        Task {
                            if let book = await life.fetchSearchedBook(item) {
                                addedBook = book
                                life.showNotice("《\(book.displayTitle)》已加入书架")
                            }
                            adding = false
                        }
                    } label: {
                        Group {
                            if adding || life.books.fetchingRefs.contains(item.ref) {
                                ProgressView().controlSize(.small)
                            } else {
                                Text("加入书架")
                                    .font(.system(size: 12.5, weight: .semibold))
                                    .foregroundStyle(MacShuxiTheme.primaryButtonFg)
                            }
                        }
                        .padding(.horizontal, 14)
                        .frame(height: 30)
                        .background(MacShuxiTheme.primaryButtonBg, in: Capsule())
                    }
                    .buttonStyle(MacShuxiPressStyle())
                    .disabled(adding || life.books.fetchingRefs.contains(item.ref))
                }
            }
        }
        .padding(.vertical, 12)
    }
}

private struct MacMangaCatalogCell: View {
    @Environment(ShuxiModel.self) private var life
    let item: MangaCatalogBook
    let lang: MangaSourceLang
    let onInspect: (MangaTitle) -> Void
    @State private var cover: ShuxiImage?

    private var mangaTitle: MangaTitle {
        life.books.mangaStore.shelfById[item.id] ?? MangaTitle(id: item.id, title: item.title, lang: lang.rawValue)
    }

    var body: some View {
        Button {
            onInspect(mangaTitle)
        } label: {
            VStack(alignment: .leading, spacing: 8) {
                ZStack(alignment: .topLeading) {
                    if let cover {
                        Image(nsImage: cover)
                            .resizable()
                            .scaledToFill()
                    } else {
                        let tone = MacShuxiTheme.spineTones[abs(item.id) % MacShuxiTheme.spineTones.count]
                        tone
                        Text(item.title)
                            .font(.system(size: 13, weight: .semibold, design: .serif))
                            .foregroundStyle(.white.opacity(0.92))
                            .lineLimit(4)
                            .padding(10)
                    }
                }
                .frame(width: 124, height: 186)
                .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
                .overlay {
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .strokeBorder(Color.black.opacity(0.07), lineWidth: 0.5)
                }
                .shadow(color: .black.opacity(0.12), radius: 7, x: 0, y: 3)

                Text(item.title)
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(MacShuxiTheme.label)
                    .lineLimit(2)
                    .multilineTextAlignment(.leading)
                    .frame(width: 124, alignment: .leading)
            }
        }
        .buttonStyle(.plain)
        .contextMenu {
            let pinned = mangaTitle.pinned == true
            Button(pinned ? "从书架取消固定" : "固定到书架") {
                life.books.mangaStore.togglePin(book: mangaTitle, client: life.client)
                life.refreshMangaShelfFromLocalStore()
            }
        }
        .task(id: item.id) {
            guard cover == nil, let client = life.client else { return }
            cover = await life.books.mangaStore.loadCoverImage(client: client, bookId: item.id)
        }
    }

    private func openManga() {
        var title = mangaTitle
        title.pinned = title.pinned ?? true
        // 若还不在书架里，临时放入本机书架视图，进入原生漫画阅读器（翻页后自动同步到箱庭）。
        if !life.books.mangaShelf.contains(where: { $0.id == title.id }) {
            life.books.mangaShelf.insert(title, at: 0)
        }
        var row = LibraryBook(id: -title.id, title: title.title, authors: "漫画", fileExtension: "manga", readable: false)
        row.coverUrl = "/api/books/manga/\(title.id)/cover"
        life.books.activeReader = row
    }
}
