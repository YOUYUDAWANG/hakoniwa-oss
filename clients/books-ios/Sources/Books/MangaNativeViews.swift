import SwiftUI

struct ComicReaderLaunchPayload: Identifiable {
    let id = UUID()
    let source: ComicReaderSource
}

enum ComicReaderSource {
    case cbz(LibraryBook)
    case onlineManga(book: MangaTitle, chapters: [MangaChapter] = [], initialChapter: MangaChapter? = nil, initialPage: Int? = nil)

    var titleText: String {
        switch self {
        case .cbz(let bk): return bk.displayTitle
        case .onlineManga(let m, _, _, _): return m.title
        }
    }

    var languageHint: String {
        switch self {
        case .cbz(let bk):
            return bk.language.isEmpty ? "ja" : bk.language
        case .onlineManga(let m, _, _, _):
            return (MangaSourceLang(rawValue: m.lang) ?? .copy).ocrLanguageHint
        }
    }
}

struct MangaAuthenticatedCoverView: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.hkPalette) private var palette
    let bookId: Int
    let title: String

    @State private var image: UIImage?

    var body: some View {
        Color.clear
            .background(palette.surfaceMuted)
            .overlay {
                if let image {
                    Image(uiImage: image)
                        .resizable()
                        .scaledToFill()
                } else {
                    Text(title)
                        .hkFont(12, .medium)
                        .foregroundStyle(palette.inkMuted)
                        .multilineTextAlignment(.center)
                        .lineLimit(3)
                        .padding(8)
                }
            }
            .aspectRatio(0.7, contentMode: .fit)
            .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
        .task(id: bookId) {
            guard let client = life.client else { return }
            image = await MangaNativeStore.shared.loadCoverImage(client: client, bookId: bookId)
        }
    }
}

struct MangaDiscoverCatalogView: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.hkPalette) private var palette

    let query: String
    let source: MangaSourceLang
    @State private var store = MangaNativeStore.shared
    @State private var items: [MangaCatalogBook] = []
    @State private var page = 1
    @State private var hasMore = false
    @State private var loading = true
    @State private var requestID = UUID()
    @State private var errorText: String?
    @State private var selectedComic: MangaTitle?

    private let columns = [GridItem(.adaptive(minimum: 96, maximum: 146), spacing: 14, alignment: .top)]

    var body: some View {
        ScrollView(showsIndicators: false) {
            VStack(alignment: .leading, spacing: 14) {
                if loading && items.isEmpty {
                    ProgressView("正在加载漫画…")
                        .frame(maxWidth: .infinity, minHeight: 240)
                } else if let errorText, items.isEmpty {
                    ContentUnavailableView {
                        Label("暂时无法加载", systemImage: "wifi.exclamationmark")
                    } description: {
                        Text(errorText)
                    } actions: {
                        Button("重试") { Task { await reload(reset: true) } }
                            .buttonStyle(.bordered)
                    }
                } else if items.isEmpty {
                    ContentUnavailableView("没有找到漫画", systemImage: "books.vertical",
                                           description: Text("换个关键词或漫画来源试试"))
                } else {
                    LazyVGrid(columns: columns, alignment: .leading, spacing: 16) {
                        ForEach(items) { item in
                            let saved = store.shelfById[item.id]
                            let comic = saved ?? MangaTitle(id: item.id, title: item.title, lang: source.rawValue)
                            Button {
                                HibiHaptics.selection()
                                selectedComic = comic
                            } label: {
                                VStack(alignment: .leading, spacing: 6) {
                                    MangaAuthenticatedCoverView(bookId: item.id, title: item.title)
                                        .overlay(alignment: .topTrailing) {
                                            if let p = saved?.progress, p.count > 0 {
                                                Text(p.chapter.title)
                                                    .font(.caption2.weight(.medium))
                                                    .lineLimit(1)
                                                    .foregroundStyle(.white)
                                                    .padding(.horizontal, 7).padding(.vertical, 4)
                                                    .background(.black.opacity(0.64), in: Capsule())
                                                    .padding(6)
                                            } else if saved?.pinned == true {
                                                Image(systemName: "bookmark.fill")
                                                    .font(.system(size: 11))
                                                    .foregroundStyle(.white)
                                                    .padding(6)
                                                    .background(.black.opacity(0.45), in: Circle())
                                                    .padding(6)
                                            }
                                        }
                                        .overlay(alignment: .bottomLeading) {
                                            if let p = saved?.progress, p.count > 0 {
                                                ProgressView(value: min(1, max(0, Double(p.page + 1) / Double(p.count))))
                                                    .tint(.orange)
                                                    .padding(.horizontal, 5)
                                                    .accessibilityHidden(true)
                                            }
                                        }
                                    Text(item.title)
                                        .font(.subheadline.weight(.medium))
                                        .foregroundStyle(palette.inkPrimary)
                                        .lineLimit(2, reservesSpace: true)
                                        .multilineTextAlignment(.leading)
                                        .frame(maxWidth: .infinity, alignment: .leading)
                                }
                            }
                            .buttonStyle(HakoniwaPressStyle())
                        }
                    }

                    if hasMore {
                        Button {
                            Task { await reload(reset: false) }
                        } label: {
                            HStack(spacing: 6) {
                                if loading { ProgressView().controlSize(.small) }
                                Text(loading ? "加载中…" : (errorText == nil ? "加载更多" : "加载失败，点此重试"))
                                    .hkFont(13.5, .semibold)
                            }
                            .foregroundStyle(palette.inkPrimary)
                            .frame(maxWidth: .infinity)
                            .frame(height: 40)
                            .background(palette.surfaceMuted, in: Capsule())
                        }
                        .buttonStyle(.plain)
                        .disabled(loading)
                        .padding(.top, 4)
                    }
                }
            }
            .padding(.horizontal, 18)
            .padding(.bottom, life.books.ttsPlayer.isActive ? 92 : 28)
        }
        .task { await reload(reset: true) }
        .refreshable { await reload(reset: true) }
        .sheet(item: $selectedComic) { comic in
            MangaSeriesDetailSheet(comic: comic, autoResume: false)
                .environment(life)
        }
    }

    private func reload(reset: Bool) async {
        guard let client = life.client else { return }
        if loading && !reset { return }
        let token = UUID()
        requestID = token
        loading = true
        errorText = nil
        let targetPage = reset ? 1 : page + 1
        defer { if requestID == token { loading = false } }
        do {
            let res = try await store.fetchCatalog(client: client, lang: source, page: targetPage, query: query)
            guard requestID == token, !Task.isCancelled else { return }
            if reset {
                items = res.items
                page = 1
            } else {
                let existingIds = Set(items.map(\.id))
                items.append(contentsOf: res.items.filter { !existingIds.contains($0.id) })
                page = targetPage
            }
            hasMore = res.more
        } catch {
            guard requestID == token, !Task.isCancelled else { return }
            errorText = "\(source.displayName)暂时无法提供目录"
            if reset { items = []; hasMore = false }
        }
    }
}

// MARK: - 原生漫画作品详情页（接替 books-manga/shelf.js 弹窗，直开统一阅读器）

struct MangaSeriesDetailSheet: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.colorScheme) private var colorScheme
    @Environment(\.dismiss) private var dismiss

    let comic: MangaTitle
    var autoResume: Bool = false

    @State private var store = MangaNativeStore.shared
    @State private var info: MangaDetailInfo?
    @State private var chapters: [MangaChapter] = []
    @State private var loadingChapters = true
    @State private var chaptersError: String?
    @State private var selectedGroup = "连载"
    @State private var reversedSort = false
    @State private var chapterQuery = ""
    @State private var locateChapter: Int?
    @FocusState private var searchingChapters: Bool
    @State private var synopsisExpanded = false
    @State private var showingDownloadSheet = false
    @State private var readerLaunch: ComicReaderLaunchPayload?
    @State private var didAutoLaunch = false

    private var liveBook: MangaTitle {
        store.shelfById[comic.id] ?? comic
    }

    private var availableGroups: [String] {
        var out: [String] = []
        for g in ["单行本", "连载", "番外"] where chapters.contains(where: { $0.groupName == g }) {
            out.append(g)
        }
        out.append("书签")
        return out
    }

    private var primaryChapter: MangaChapter? {
        for g in ["单行本", "连载", "番外"] {
            if let hit = chapters.first(where: { $0.groupName == g && !$0.locked }) { return hit }
        }
        return chapters.first(where: { !$0.locked })
    }

    private var resumeChapter: MangaChapter? {
        guard let prog = liveBook.progress else { return primaryChapter }
        return prog.chapter.resolve(in: chapters)
    }

    private var missingChapter: Bool {
        !loadingChapters && !chapters.isEmpty && liveBook.progress != nil && resumeChapter == nil
    }

    var body: some View {
        NavigationStack {
            ScrollViewReader { proxy in
                ScrollView {
                    detailBody
                }
                .scrollDismissesKeyboard(.interactively)
                .onChange(of: locateChapter) { _, id in
                    guard let id else { return }
                    withAnimation { proxy.scrollTo(id, anchor: .center) }
                    locateChapter = nil
                }
            }
            .background(palette.canvas.ignoresSafeArea())
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("关闭") { dismiss() }
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        HibiHaptics.light()
                        showingDownloadSheet = true
                    } label: {
                        Image(systemName: "arrow.down.circle")
                    }
                    .disabled(chapters.isEmpty)
                    .accessibilityLabel("下载漫画章节")
                }
            }
            .task { await loadAll() }
            .sheet(isPresented: $showingDownloadSheet) {
                MangaDownloadsSheet(scopedBook: liveBook, chapters: chapters)
                    .environment(life)
            }
            .fullScreenCover(item: $readerLaunch) { launch in
                BookComicReaderView(source: launch.source)
                    .environment(life)
            }
        }
        .presentationDragIndicator(.visible)
    }

    private var detailBody: some View {
        VStack(alignment: .leading, spacing: 18) {
            heroHeader
            if missingChapter, let progress = liveBook.progress {
                VStack(alignment: .leading, spacing: 8) {
                    Label("暂时无法打开\(progress.chapter.title)", systemImage: "bookmark")
                        .font(.subheadline.weight(.medium))
                    Text("已保留第 \(progress.page + 1) 页的位置。可重新加载目录，或选择其他章节。")
                        .font(.subheadline).foregroundStyle(.secondary)
                    HStack {
                        Button("重试") { Task { await loadAll() } }
                        if let cached = progress.chapter.resolve(in: store.downloadedChapters(for: comic.id).map(\.chapter)) {
                            Button("读已下载版本") { openChapter(cached, page: progress.page) }
                        }
                    }
                    .buttonStyle(.bordered)
                }
            }
            if let desc = info?.description?.trimmingCharacters(in: .whitespacesAndNewlines), !desc.isEmpty {
                Button {
                    withAnimation(.easeOut(duration: 0.16)) { synopsisExpanded.toggle() }
                } label: {
                    Text(desc)
                        .hkFont(13.5)
                        .foregroundStyle(palette.inkSecondary)
                        .lineSpacing(4)
                        .lineLimit(synopsisExpanded ? nil : 3)
                        .multilineTextAlignment(.leading)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .buttonStyle(.plain)
            }
            chaptersSection
        }
        .padding(.horizontal, 18)
        .padding(.top, 10)
        .padding(.bottom, 32)
    }

    private var heroHeader: some View {
        let book = liveBook
        let pinned = book.pinned ?? false
        let srcName = (MangaSourceLang(rawValue: book.lang) ?? .copy).displayName
        return HStack(alignment: .top, spacing: 16) {
            MangaAuthenticatedCoverView(bookId: book.id, title: book.title)
                .frame(width: 108)
                .shadow(color: .black.opacity(0.14), radius: 8, y: 4)

            VStack(alignment: .leading, spacing: 7) {
                let statusStr = info?.statusLabel ?? ""
                Text(statusStr.isEmpty ? srcName : "\(srcName) · \(statusStr)")
                    .hkFont(12, .medium)
                    .foregroundStyle(palette.inkMuted)

                Text(book.title)
                    .hkFont(19, .semibold)
                    .foregroundStyle(palette.inkPrimary)
                    .lineLimit(3)

                if let author = info?.author, !author.isEmpty {
                    Text(author)
                        .hkFont(13)
                        .foregroundStyle(palette.inkSecondary)
                        .lineLimit(1)
                }

                if let p = book.progress, p.count > 0 {
                    Text("\(p.chapter.title) · \(p.page + 1)/\(p.count) 页")
                        .hkFont(12, mono: true)
                        .foregroundStyle(palette.inkMuted)
                        .lineLimit(1)
                } else if !chapters.isEmpty {
                    Text("共 \(chapters.count) 话")
                        .hkFont(12)
                        .foregroundStyle(palette.inkMuted)
                }

                HStack(spacing: 8) {
                    Button {
                        if let ch = resumeChapter { openChapter(ch) }
                    } label: {
                        HStack(spacing: 5) {
                            Image(systemName: "book.pages").font(.system(size: 12.5))
                            Text(book.progress == nil ? "开始阅读" : "继续阅读").font(.subheadline.weight(.semibold))
                        }
                        .foregroundStyle(palette.inkButtonText)
                        .padding(.horizontal, 15)
                        .frame(height: 44)
                        .background(palette.inkButtonFill, in: Capsule())
                    }
                    .buttonStyle(.plain)
                    .disabled(resumeChapter == nil)
                    .opacity(resumeChapter == nil ? 0.45 : 1)

                    Button {
                        HibiHaptics.selection()
                        store.togglePin(book: book, client: life.client)
                    } label: {
                        Image(systemName: pinned ? "checkmark" : "plus")
                            .font(.system(size: 13.5, weight: .semibold))
                            .foregroundStyle(pinned ? palette.inkPrimary : palette.inkSecondary)
                            .frame(width: 44, height: 44)
                            .background(palette.surfaceMuted, in: Circle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(pinned ? "已加入书架" : "加入书架")
                }
                .padding(.top, 2)
            }
        }
    }
}

extension MangaSeriesDetailSheet {
    @ViewBuilder
    private var chaptersSection: some View {
        if loadingChapters && chapters.isEmpty {
            HStack(spacing: 10) {
                ProgressView().tint(palette.inkSecondary)
                Text("正在获取目录…").hkFont(13.5).foregroundStyle(palette.inkSecondary)
            }
            .frame(maxWidth: .infinity, minHeight: 120)
        } else if let chaptersError, chapters.isEmpty {
            VStack(spacing: 10) {
                Text(chaptersError).hkFont(13.5).foregroundStyle(palette.inkMuted)
                Button("重试") { Task { await loadAll() } }
                    .hkFont(13, .semibold)
                    .foregroundStyle(palette.inkButtonText)
                    .padding(.horizontal, 14)
                    .frame(height: 32)
                    .background(palette.inkButtonFill, in: Capsule())
                    .buttonStyle(.plain)
            }
            .frame(maxWidth: .infinity, minHeight: 120)
        } else if chapters.isEmpty {
            Text("暂无可读章节").hkFont(13.5).foregroundStyle(palette.inkMuted).padding(.top, 12)
        } else {
            HStack(spacing: 10) {
                ReaderPillPicker(
                    values: availableGroups,
                    selection: availableGroups.contains(selectedGroup) ? selectedGroup : (availableGroups.first ?? "连载"),
                    theme: colorScheme == .dark ? .night : .paper,
                    label: { $0 }
                ) { selectedGroup = $0 }

                if selectedGroup != "书签" {
                    Button {
                        HibiHaptics.selection()
                        reversedSort.toggle()
                    } label: {
                        Image(systemName: "arrow.up.arrow.down")
                            .font(.system(size: 13, weight: .medium))
                            .foregroundStyle(reversedSort ? palette.inkPrimary : palette.inkMuted)
                            .frame(width: 44, height: 44)
                            .background(palette.surfaceMuted, in: Circle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(reversedSort ? "切回正序" : "倒序排列")
                }
            }

            if selectedGroup == "书签" {
                bookmarksList
            } else {
                let term = chapterQuery.trimmingCharacters(in: .whitespacesAndNewlines)
                let rawList = chapters.filter {
                    $0.groupName == selectedGroup && (term.isEmpty || $0.title.localizedStandardContains(term))
                }
                if chapters.count > 12 {
                    HStack(spacing: 12) {
                        HStack(spacing: 8) {
                            Image(systemName: "magnifyingglass").foregroundStyle(.secondary)
                            TextField("查找话数或标题", text: $chapterQuery)
                                .focused($searchingChapters)
                                .submitLabel(.done)
                                .autocorrectionDisabled()
                            if !chapterQuery.isEmpty {
                                Button { chapterQuery = "" } label: { Image(systemName: "xmark.circle.fill") }
                                    .accessibilityLabel("清除章节搜索")
                            }
                        }
                        .padding(.horizontal, 12).frame(minHeight: 44)
                        .background(palette.surfaceMuted, in: RoundedRectangle(cornerRadius: 12))
                        if liveBook.progress != nil, let current = resumeChapter {
                            Button {
                                searchingChapters = false
                                chapterQuery = ""
                                selectedGroup = current.groupName
                                locateChapter = current.id
                            } label: {
                                Label("当前话", systemImage: "scope").frame(minHeight: 44)
                            }
                        }
                    }
                    .font(.subheadline)
                }
                if rawList.isEmpty {
                    Text("未找到匹配章节").foregroundStyle(.secondary)
                }

                let display = reversedSort ? rawList.reversed() : rawList
                LazyVStack(spacing: 0) {
                    ForEach(display) { ch in
                        chapterRow(ch).id(ch.id)
                        Divider().overlay(palette.inkMuted.opacity(0.12))
                    }
                }
            }
        }
    }

    @ViewBuilder
    private var bookmarksList: some View {
        let marks = Array((liveBook.marks ?? [:]).values).sorted { $0.at > $1.at }
        if marks.isEmpty {
            Text("阅读时点顶部书签，即可在这里直达那一页")
                .hkFont(13.5)
                .foregroundStyle(palette.inkMuted)
                .padding(.vertical, 20)
        } else {
            LazyVStack(spacing: 0) {
                ForEach(Array(marks.enumerated()), id: \.offset) { _, m in
                    let targetCh = m.chapter.resolve(in: chapters)
                    Button {
                        if let ch = targetCh, !ch.locked {
                            openChapter(ch, page: m.page)
                        }
                    } label: {
                        HStack {
                            Image(systemName: "bookmark.fill")
                                .font(.system(size: 12))
                                .foregroundStyle(ShuxiTheme.accent)
                            Text("\(m.chapter.title) · 第 \(m.page + 1)/\(max(1, m.count)) 页")
                                .hkFont(14)
                                .foregroundStyle(palette.inkPrimary)
                            Spacer()
                            Image(systemName: "chevron.right")
                                .font(.system(size: 12))
                                .foregroundStyle(palette.inkMuted)
                        }
                        .padding(.vertical, 12)
                    }
                    .buttonStyle(.plain)
                    .disabled(targetCh == nil || targetCh?.locked == true)
                    Divider().overlay(palette.inkMuted.opacity(0.12))
                }
            }
        }
    }

    private func chapterRow(_ ch: MangaChapter) -> some View {
        let book = liveBook
        let isCurrent = (book.progress?.chapter.id == ch.id)
            || (book.progress?.chapter.id == nil && book.progress?.chapter.title == ch.title)
        let savedPos = book.positions?[String(ch.id)]
        let cached = store.isChapterDownloaded(bookId: book.id, chapterId: ch.id)

        return Button {
            guard !ch.locked else { return }
            openChapter(ch)
        } label: {
            HStack(spacing: 10) {
                if isCurrent {
                    Circle()
                        .fill(ShuxiTheme.accent)
                        .frame(width: 6, height: 6)
                }
                Text(ch.title)
                    .hkFont(14.5, isCurrent ? .semibold : .regular)
                    .foregroundStyle(ch.locked ? palette.inkMuted : (isCurrent ? palette.inkPrimary : palette.inkPrimary))
                    .lineLimit(1)
                Spacer(minLength: 6)
                if ch.locked {
                    Image(systemName: "lock.fill")
                        .font(.system(size: 11))
                        .foregroundStyle(palette.inkMuted)
                } else {
                    if let savedPos, savedPos.count >= 2, savedPos[1] > 0 {
                        Text("\(savedPos[0] + 1)/\(savedPos[1])")
                            .hkFont(12, mono: true)
                            .foregroundStyle(palette.inkMuted)
                    }
                    if cached {
                        Image(systemName: "arrow.down.circle.fill")
                            .font(.system(size: 13))
                            .foregroundStyle(palette.inkSecondary)
                    }
                }
            }
            .frame(minHeight: 48)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(ch.locked)
    }

    private func loadAll() async {
        let local = store.downloadedChapters(for: comic.id).map(\.chapter).sorted { $0.id < $1.id }
        if chapters.isEmpty { chapters = local }
        guard let client = life.client else {
            finishLoading(local, offlineFallback: !local.isEmpty)
            return
        }
        loadingChapters = true
        chaptersError = nil
        async let infoTask: MangaDetailInfo? = try? store.fetchInfo(client: client, bookId: comic.id)
        async let chTask: [MangaChapter]? = try? store.fetchChapters(client: client, bookId: comic.id)
        _ = await store.syncShelf(client: client)
        let loaded = await chTask
        guard !Task.isCancelled else { return }
        if let loaded, !loaded.isEmpty {
            finishLoading(loaded, offlineFallback: false)
        } else if !local.isEmpty {
            finishLoading(local, offlineFallback: true)
        } else {
            finishLoading([], offlineFallback: false)
        }
        info = await infoTask
    }

    private func finishLoading(_ loaded: [MangaChapter], offlineFallback: Bool = false) {
        chapters = loaded
        loadingChapters = false
        if loaded.isEmpty {
            chaptersError = "目录暂时无法加载"
        } else {
            chaptersError = offlineFallback ? "当前离线，仅显示本机已下载的 \(loaded.count) 话" : nil
            if let cur = resumeChapter { selectedGroup = cur.groupName }
            else if let first = availableGroups.first { selectedGroup = first }
            if autoResume && !didAutoLaunch && readerLaunch == nil, let target = resumeChapter {
                didAutoLaunch = true
                openChapter(target)
            }
        }
    }

    private func openChapter(_ ch: MangaChapter, page overridePage: Int? = nil) {
        HibiHaptics.light()
        let book = liveBook
        didAutoLaunch = true
        let candidates = chapters.contains(where: { $0.id == ch.id })
            ? chapters : store.downloadedChapters(for: book.id).map(\.chapter).sorted { $0.id < $1.id }
        let sameGroup = candidates.filter { $0.groupName == ch.groupName }
        let startPage = overridePage ?? book.startPage(for: ch)
        readerLaunch = ComicReaderLaunchPayload(
            source: .onlineManga(book: book, chapters: sameGroup.isEmpty ? chapters : sameGroup, initialChapter: ch, initialPage: startPage)
        )
    }
}

// MARK: - 本机漫画下载管理页（接替 offline.js）

struct MangaDownloadsSheet: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.dismiss) private var dismiss

    var scopedBook: MangaTitle? = nil
    var chapters: [MangaChapter] = []

    @State private var store = MangaNativeStore.shared
    @State private var readerLaunch: ComicReaderLaunchPayload?
    @State private var confirmDeleteKey: String?

    private struct RowItem: Identifiable {
        let book: MangaTitle
        let chapter: MangaChapter
        var id: String { "\(book.id)/\(chapter.id)" }
    }

    private var rows: [RowItem] {
        if let scopedBook {
            return chapters.filter { !$0.locked }.map { RowItem(book: scopedBook, chapter: $0) }
        }
        return store.allDownloadRecords().map { rec in
            let titleObj = store.shelfById[rec.bookId] ?? MangaTitle(id: rec.bookId, title: rec.bookTitle, lang: rec.lang)
            return RowItem(book: titleObj, chapter: rec.chapter)
        }
    }

    var body: some View {
        NavigationStack {
            List {
                if rows.isEmpty {
                    Text(scopedBook == nil ? "还没有下载的漫画章节" : "暂无可下载章节")
                        .hkFont(14)
                        .foregroundStyle(palette.inkMuted)
                        .listRowBackground(Color.clear)
                }
                ForEach(rows) { item in
                    downloadRow(item)
                        .listRowBackground(Color.clear)
                }
            }
            .listStyle(.plain)
            .scrollContentBackground(.hidden)
            .background(palette.canvas.ignoresSafeArea())
            .safeAreaInset(edge: .bottom) {
                if !store.downloadNotice.isEmpty {
                    Text(store.downloadNotice).font(.footnote)
                        .padding(12).frame(maxWidth: .infinity).background(.regularMaterial)
                }
            }
            .onAppear { store.downloadNotice = "" }
            .navigationTitle(scopedBook == nil ? "本机漫画下载" : "下载章节")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("完成") { dismiss() }
                }
            }
            .fullScreenCover(item: $readerLaunch) { launch in
                BookComicReaderView(source: launch.source)
                    .environment(life)
            }
        }
        .presentationDetents([.medium, .large])
        .presentationDragIndicator(.visible)
    }

    private func downloadRow(_ item: RowItem) -> some View {
        let key = item.id
        let record = store.downloads[key]
        let isRunning = store.activeDownloads.contains(key)
        let isReady = record?.isComplete ?? false
        let displayTitle = scopedBook == nil ? "\(item.book.title) · \(item.chapter.title)" : item.chapter.title

        return HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 3) {
                Text(displayTitle)
                    .hkFont(14.5, .medium)
                    .foregroundStyle(palette.inkPrimary)
                    .lineLimit(1)
                if let record {
                    let prefix = isReady ? "已下载" : (isRunning ? "下载中" : (!record.failedPages.isEmpty ? "部分失败" : "已暂停"))
                    Text("\(prefix) \(record.savedPages)/\(max(1, record.totalPages)) · \(record.sizeMBText)")
                        .hkFont(12, mono: true)
                        .foregroundStyle(palette.inkMuted)
                }
            }
            Spacer(minLength: 8)

            if isReady {
                Button("阅读") {
                    openOfflineChapter(book: item.book, chapter: item.chapter)
                }
                .hkFont(13, .semibold)
                .foregroundStyle(palette.inkButtonText)
                .padding(.horizontal, 12)
                .frame(minHeight: 44)
                .background(palette.inkButtonFill, in: Capsule())
                .buttonStyle(.plain)
            } else if isRunning {
                Button("暂停") { store.pauseDownload(bookId: item.book.id, chapterId: item.chapter.id) }
                    .hkFont(13, .medium)
                    .foregroundStyle(palette.inkSecondary)
                    .padding(.horizontal, 12)
                    .frame(minHeight: 44)
                    .background(palette.surfaceMuted, in: Capsule())
                    .buttonStyle(.plain)
            } else if let client = life.client {
                Button(record == nil ? "下载" : (record?.failedPages.isEmpty == false ? "重试" : "继续")) {
                    store.startDownload(book: item.book, chapter: item.chapter, client: client)
                }
                .hkFont(13, .semibold)
                .foregroundStyle(palette.inkPrimary)
                .padding(.horizontal, 12)
                .frame(minHeight: 44)
                .background(palette.surfaceMuted, in: Capsule())
                .buttonStyle(.plain)
            }

            if record != nil && !isRunning {
                if confirmDeleteKey == key {
                    Button("确认移除") {
                        store.deleteDownload(bookId: item.book.id, chapterId: item.chapter.id)
                        confirmDeleteKey = nil
                    }
                    .hkFont(12.5, .semibold)
                    .foregroundStyle(.red)
                    .buttonStyle(.plain)
                } else {
                    Button {
                        confirmDeleteKey = key
                    } label: {
                        Image(systemName: "trash")
                            .font(.system(size: 13))
                            .foregroundStyle(palette.inkMuted)
                            .frame(width: 44, height: 44)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("移除下载")
                }
            }
        }
        .padding(.vertical, 4)
    }

    private func openOfflineChapter(book: MangaTitle, chapter: MangaChapter) {
        let current = store.shelfById[book.id] ?? book
        let localList = store.downloadedChapters(for: book.id).map(\.chapter).sorted { $0.id < $1.id }
        let targetPage = current.startPage(for: chapter)
        readerLaunch = ComicReaderLaunchPayload(
            source: .onlineManga(book: current, chapters: localList.isEmpty ? [chapter] : localList, initialChapter: chapter, initialPage: targetPage)
        )
    }
}
