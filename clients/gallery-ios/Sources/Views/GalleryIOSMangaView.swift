import SwiftUI
import UIKit

struct GalleryIOSMangaView: View {
    @Bindable var store: GalleryIOSStore
    let onOpenAuth: () -> Void

    @Environment(\.colorScheme) private var colorScheme
    @State private var selectedBook: GalleryIOSMangaBook?
    @State private var mode = 0 // 0 = 书架, 1 = 发现

    private var surfaceBG: Color { GalleryIOSPalette.background(for: colorScheme) }
    private var primaryInk: Color { GalleryIOSPalette.primaryInk(for: colorScheme) }
    private var secondaryInk: Color { GalleryIOSPalette.secondaryInk(for: colorScheme) }
    private var inverseInk: Color { GalleryIOSPalette.inverseInk(for: colorScheme) }

    var body: some View {
        NavigationStack {
            ZStack(alignment: .top) {
                surfaceBG.ignoresSafeArea()

                if mode == 0 {
                    shelfBody
                } else {
                    discoverBody
                }

                floatingMangaHeader
            }
            .toolbar(.hidden, for: .navigationBar)
            .navigationDestination(item: $selectedBook) { book in
                GalleryIOSMangaDetailView(store: store, book: book)
            }
        }
    }

    private var floatingMangaHeader: some View {
        VStack(spacing: 6) {
            HStack(spacing: 8) {
                HStack(spacing: 4) {
                    modeChip("书架", active: mode == 0) { mode = 0 }
                    modeChip("发现", active: mode == 1) {
                        mode = 1
                        if store.mangaDiscover.isEmpty {
                            Task { await store.searchManga(query: store.mangaSearchQuery) }
                        }
                    }
                }
                .padding(.horizontal, 4)
                .padding(.vertical, 4)
                .background(.ultraThinMaterial, in: Capsule())
                .background(GalleryIOSPalette.chromeTint(for: colorScheme), in: Capsule())
                .overlay(Capsule().strokeBorder(GalleryIOSPalette.hairline(for: colorScheme), lineWidth: 0.5))
                .shadow(color: GalleryIOSPalette.chromeShadow(for: colorScheme), radius: 8, y: 2)

                Spacer()

                Button {
                    Task {
                        if mode == 0 { await store.loadMangaShelf() }
                        else { await store.searchManga(query: store.mangaSearchQuery) }
                    }
                } label: {
                    Image(systemName: "arrow.clockwise")
                        .font(.subheadline.weight(.medium))
                        .foregroundStyle(primaryInk)
                        .frame(width: 36, height: 36)
                        .background(.ultraThinMaterial, in: Circle())
                        .background(GalleryIOSPalette.chromeTint(for: colorScheme), in: Circle())
                        .overlay(Circle().strokeBorder(GalleryIOSPalette.hairline(for: colorScheme), lineWidth: 0.5))
                        .shadow(color: GalleryIOSPalette.chromeShadow(for: colorScheme), radius: 8, y: 2)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("刷新")
            }
            .padding(.horizontal, 12)
            .padding(.top, 6)

            if mode == 1 {
                VStack(spacing: 6) {
                    HStack(spacing: 8) {
                        Image(systemName: "magnifyingglass")
                            .font(.subheadline)
                            .foregroundStyle(secondaryInk)
                        TextField("搜索漫画名…", text: $store.mangaSearchQuery)
                            .font(.subheadline)
                            .foregroundStyle(primaryInk)
                            .submitLabel(.search)
                            .onSubmit {
                                Task { await store.searchManga(query: store.mangaSearchQuery) }
                            }
                        if !store.mangaSearchQuery.isEmpty {
                            Button {
                                store.mangaSearchQuery = ""
                                Task { await store.searchManga(query: "") }
                            } label: {
                                Image(systemName: "xmark.circle.fill")
                                    .font(.subheadline)
                                    .foregroundStyle(secondaryInk)
                            }
                            .buttonStyle(.plain)
                        }
                        Button {
                            Task { await store.searchManga(query: store.mangaSearchQuery) }
                        } label: {
                            Text("搜索")
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(inverseInk)
                                .padding(.horizontal, 12)
                                .padding(.vertical, 5)
                                .background(primaryInk, in: Capsule())
                        }
                        .buttonStyle(.plain)
                    }
                    .padding(.leading, 14)
                    .padding(.trailing, 6)
                    .padding(.vertical, 6)
                    .background(.ultraThinMaterial, in: Capsule())
                    .background(GalleryIOSPalette.chromeTint(for: colorScheme), in: Capsule())
                    .overlay(Capsule().strokeBorder(GalleryIOSPalette.hairline(for: colorScheme), lineWidth: 0.5))
                    .padding(.horizontal, 12)

                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 6) {
                            ForEach([("copy", "拷贝漫画"), ("zh", "条漫中文"), ("ja", "日漫原版")], id: \.0) { lang, label in
                                Button {
                                    store.mangaDiscoverLang = lang
                                    Task { await store.searchManga(query: store.mangaSearchQuery, lang: lang) }
                                } label: {
                                    Text(label)
                                        .font(.caption.weight(store.mangaDiscoverLang == lang ? .semibold : .regular))
                                        .foregroundStyle(store.mangaDiscoverLang == lang ? inverseInk : primaryInk.opacity(0.76))
                                        .padding(.horizontal, 10)
                                        .padding(.vertical, 4.5)
                                        .background(
                                            store.mangaDiscoverLang == lang
                                                ? AnyShapeStyle(primaryInk)
                                                : AnyShapeStyle(.ultraThinMaterial),
                                            in: Capsule()
                                        )
                                        .overlay(Capsule().strokeBorder(GalleryIOSPalette.hairline(for: colorScheme), lineWidth: 0.5))
                                }
                                .buttonStyle(.plain)
                            }
                        }
                        .padding(.horizontal, 12)
                    }
                }
            }
        }
    }

    private func modeChip(_ title: String, active: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(.subheadline.weight(active ? .semibold : .medium))
                .foregroundStyle(active ? inverseInk : primaryInk.opacity(0.76))
                .padding(.horizontal, 14)
                .padding(.vertical, 5)
                .background(active ? primaryInk : Color.clear, in: Capsule())
        }
        .buttonStyle(.plain)
    }

    @ViewBuilder
    private var shelfBody: some View {
        if store.mangaLoading && store.mangaShelf.isEmpty {
            VStack {
                Spacer()
                ProgressView("正在同步书架…")
                    .tint(primaryInk)
                    .foregroundStyle(secondaryInk)
                Spacer()
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if let err = store.mangaError, store.mangaShelf.isEmpty {
            VStack(spacing: 12) {
                Spacer()
                Image(systemName: store.needsAuth ? "person.crop.circle.badge.exclamationmark" : "book.closed")
                    .font(.system(size: 34, weight: .light))
                    .foregroundStyle(secondaryInk)
                Text(err)
                    .font(.subheadline)
                    .foregroundStyle(secondaryInk)
                if store.needsAuth {
                    Button {
                        onOpenAuth()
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
                        Task { await store.loadMangaShelf() }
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
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if store.mangaShelf.isEmpty {
            VStack(spacing: 10) {
                Spacer()
                Image(systemName: "books.vertical")
                    .font(.system(size: 32, weight: .light))
                    .foregroundStyle(secondaryInk.opacity(0.65))
                Text("书架还是空的，切到「发现」搜一搜吧")
                    .font(.subheadline)
                    .foregroundStyle(secondaryInk)
                Spacer()
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else {
            bookGrid(store.mangaShelf, topInset: 54) {
                await store.loadMangaShelf()
            }
        }
    }

    @ViewBuilder
    private var discoverBody: some View {
        if store.mangaLoading && store.mangaDiscover.isEmpty {
            VStack {
                Spacer()
                ProgressView()
                    .tint(primaryInk)
                Spacer()
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if store.mangaDiscover.isEmpty {
            VStack(spacing: 8) {
                Spacer()
                Image(systemName: "magnifyingglass")
                    .font(.system(size: 28, weight: .light))
                    .foregroundStyle(secondaryInk.opacity(0.65))
                Text("输入漫画名搜索，或切换图源浏览")
                    .font(.subheadline)
                    .foregroundStyle(secondaryInk)
                Spacer()
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else {
            bookGrid(store.mangaDiscover, topInset: 132) {
                await store.searchManga(query: store.mangaSearchQuery)
            }
        }
    }

    private func bookGrid(_ books: [GalleryIOSMangaBook], topInset: CGFloat, onRefresh: @escaping () async -> Void) -> some View {
        ScrollView {
            LazyVGrid(columns: [GridItem(.adaptive(minimum: 108, maximum: 164), spacing: 10)], spacing: 16) {
                ForEach(books) { book in
                    Button {
                        selectedBook = book
                    } label: {
                        MangaBookCard(book: book, loader: store.imageLoader)
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.top, topInset)
            .padding(.horizontal, 12)
            .padding(.bottom, 28)
        }
        .refreshable { await onRefresh() }
    }
}

private struct MangaBookCard: View {
    let book: GalleryIOSMangaBook
    let loader: GalleryIOSImageLoader
    @Environment(\.colorScheme) private var colorScheme
    @State private var cover: UIImage?

    var body: some View {
        let primaryInk = GalleryIOSPalette.primaryInk(for: colorScheme)
        let secondaryInk = GalleryIOSPalette.secondaryInk(for: colorScheme)
        let displayed = cover ?? loader.cachedImage(rawPath: "/api/books/manga/\(book.id)/cover", maxPixel: 420)

        VStack(alignment: .leading, spacing: 6) {
            ZStack(alignment: .bottomTrailing) {
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .fill(GalleryIOSPalette.chipFill(for: colorScheme))
                    .aspectRatio(3 / 4, contentMode: .fit)
                    .overlay {
                        if let displayed {
                            Image(uiImage: displayed)
                                .resizable()
                                .scaledToFill()
                        } else {
                            Image(systemName: "book.closed")
                                .foregroundStyle(secondaryInk.opacity(0.6))
                        }
                    }
                    .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))

                if book.pinned {
                    Image(systemName: "heart.fill")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(GalleryIOSPalette.rose)
                        .frame(width: 20, height: 20)
                        .background(Color(red: 0.067, green: 0.067, blue: 0.063).opacity(0.55), in: Circle())
                        .padding(6)
                }
            }

            Text(book.title)
                .font(.caption.weight(.semibold))
                .foregroundStyle(primaryInk)
                .lineLimit(1)
            Text(book.progress?.displayText ?? book.sourceLabel)
                .font(.caption2)
                .foregroundStyle(secondaryInk)
                .lineLimit(1)
        }
        .task(id: book.id) {
            let path = "/api/books/manga/\(book.id)/cover"
            if let hit = loader.cachedImage(rawPath: path, maxPixel: 420) {
                cover = hit
                return
            }
            cover = await loader.loadImage(rawPath: path, maxPixel: 420)
        }
    }
}

/// 无框现代漫画详情页：封面海报 + 简介 + 收藏 + 醒目继续阅读胶囊大按钮 + 章节列表。
private struct GalleryIOSMangaDetailView: View {
    @Bindable var store: GalleryIOSStore
    let book: GalleryIOSMangaBook

    @Environment(\.colorScheme) private var colorScheme
    @State private var currentBook: GalleryIOSMangaBook
    @State private var info: GalleryIOSMangaBookInfo?
    @State private var cover: UIImage?
    @State private var chapters: [GalleryIOSMangaChapter] = []
    @State private var loading = true
    @State private var error: String?
    @State private var activeChapter: GalleryIOSMangaChapter?
    @State private var reversed = false
    @State private var synopsisExpanded = false

    init(store: GalleryIOSStore, book: GalleryIOSMangaBook) {
        self.store = store
        self.book = book
        _currentBook = State(initialValue: book)
    }

    private var surfaceBG: Color { GalleryIOSPalette.background(for: colorScheme) }
    private var primaryInk: Color { GalleryIOSPalette.primaryInk(for: colorScheme) }
    private var secondaryInk: Color { GalleryIOSPalette.secondaryInk(for: colorScheme) }
    private var inverseInk: Color { GalleryIOSPalette.inverseInk(for: colorScheme) }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                // 封面 + 标题 + 元信息
                HStack(alignment: .top, spacing: 16) {
                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                        .fill(GalleryIOSPalette.chipFill(for: colorScheme))
                        .frame(width: 112, height: 150)
                        .overlay {
                            if let cover {
                                Image(uiImage: cover)
                                    .resizable()
                                    .scaledToFill()
                            } else {
                                Image(systemName: "book.closed")
                                    .font(.title2)
                                    .foregroundStyle(secondaryInk.opacity(0.6))
                            }
                        }
                        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))

                    VStack(alignment: .leading, spacing: 7) {
                        Text(currentBook.title)
                            .font(.title3.weight(.semibold))
                            .foregroundStyle(primaryInk)
                            .lineLimit(3)

                        Text(metaLine)
                            .font(.caption)
                            .foregroundStyle(secondaryInk)

                        if let pos = currentBook.progress {
                            Text("上次读到：\(pos.displayText)")
                                .font(.caption.weight(.medium))
                                .foregroundStyle(primaryInk.opacity(0.85))
                        }

                        Spacer(minLength: 4)
                    }
                }

                // 主操作条：醒目继续阅读大胶囊 + 收藏胶囊
                HStack(spacing: 10) {
                    Button {
                        openResumeChapter()
                    } label: {
                        HStack(spacing: 6) {
                            Image(systemName: "book.open")
                            Text(currentBook.progress == nil ? "开始阅读" : "继续阅读")
                        }
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(inverseInk)
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 12)
                        .background(primaryInk, in: Capsule())
                    }
                    .buttonStyle(.plain)
                    .disabled(chapters.first(where: { !$0.locked }) == nil)
                    .opacity(chapters.first(where: { !$0.locked }) == nil ? 0.45 : 1)

                    Button {
                        Task {
                            currentBook.pinned = await store.toggleMangaPin(book: currentBook)
                        }
                    } label: {
                        HStack(spacing: 5) {
                            Image(systemName: currentBook.pinned ? "heart.fill" : "heart")
                                .foregroundStyle(currentBook.pinned ? GalleryIOSPalette.rose : primaryInk)
                            Text(currentBook.pinned ? "已收藏" : "收藏")
                                .foregroundStyle(primaryInk)
                        }
                        .font(.subheadline.weight(.medium))
                        .padding(.horizontal, 18)
                        .padding(.vertical, 12)
                        .background(GalleryIOSPalette.chipFill(for: colorScheme), in: Capsule())
                        .overlay(Capsule().strokeBorder(GalleryIOSPalette.hairline(for: colorScheme), lineWidth: 0.5))
                    }
                    .buttonStyle(.plain)
                }

                // 作品简介
                if let desc = info?.description, !desc.isEmpty {
                    VStack(alignment: .leading, spacing: 5) {
                        Text(desc)
                            .font(.subheadline)
                            .foregroundStyle(secondaryInk)
                            .lineLimit(synopsisExpanded ? nil : 3)
                        if desc.count > 80 {
                            Button(synopsisExpanded ? "收起简介" : "展开简介") {
                                withAnimation(.easeInOut(duration: 0.16)) { synopsisExpanded.toggle() }
                            }
                            .font(.caption.weight(.medium))
                            .foregroundStyle(primaryInk.opacity(0.8))
                            .buttonStyle(.plain)
                        }
                    }
                }

                Divider().overlay(GalleryIOSPalette.hairline(for: colorScheme))

                // 章节列表头
                HStack {
                    Text(chapters.isEmpty ? "章节目录" : "全部章节（\(chapters.count)）")
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(primaryInk)
                    Spacer()
                    Button {
                        reversed.toggle()
                    } label: {
                        Label(reversed ? "正序" : "倒序", systemImage: "arrow.up.arrow.down")
                            .font(.caption.weight(.medium))
                            .foregroundStyle(secondaryInk)
                            .padding(.horizontal, 10)
                            .padding(.vertical, 5)
                            .background(GalleryIOSPalette.chipFill(for: colorScheme), in: Capsule())
                    }
                    .buttonStyle(.plain)
                }

                if loading {
                    HStack {
                        Spacer()
                        ProgressView("加载章节目录…")
                            .tint(primaryInk)
                            .foregroundStyle(secondaryInk)
                        Spacer()
                    }
                    .padding(.vertical, 24)
                } else if let error {
                    Text(error)
                        .font(.subheadline)
                        .foregroundStyle(secondaryInk)
                        .padding(.vertical, 16)
                } else {
                    let displayed = reversed ? Array(chapters.reversed()) : chapters
                    LazyVStack(spacing: 0) {
                        ForEach(displayed) { ch in
                            let isCurrent = currentBook.progress?.chapter.id == ch.id
                            Button {
                                if !ch.locked { activeChapter = ch }
                            } label: {
                                HStack(spacing: 10) {
                                    if isCurrent {
                                        Circle()
                                            .fill(primaryInk)
                                            .frame(width: 6, height: 6)
                                    }
                                    Text(ch.title)
                                        .font(.subheadline.weight(isCurrent ? .semibold : .regular))
                                        .foregroundStyle(ch.locked ? secondaryInk.opacity(0.6) : primaryInk)
                                        .lineLimit(1)
                                    Spacer()
                                    if isCurrent {
                                        Text("上次看到")
                                            .font(.caption2.weight(.medium))
                                            .foregroundStyle(secondaryInk)
                                    }
                                    if ch.locked {
                                        Image(systemName: "lock.fill")
                                            .font(.caption2)
                                            .foregroundStyle(secondaryInk.opacity(0.6))
                                    }
                                }
                                .padding(.vertical, 13)
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            .disabled(ch.locked)
                            Divider().overlay(GalleryIOSPalette.hairline(for: colorScheme))
                        }
                    }
                }
            }
            .padding(.horizontal, 18)
            .padding(.top, 12)
            .padding(.bottom, 32)
        }
        .background(surfaceBG.ignoresSafeArea())
        .navigationTitle(currentBook.title)
        .navigationBarTitleDisplayMode(.inline)
        .task(id: book.id) {
            if let shelfHit = store.mangaShelf.first(where: { $0.id == book.id }) {
                currentBook = shelfHit
            }
            async let coverLoad = store.imageLoader.loadImage(rawPath: "/api/books/manga/\(book.id)/cover", maxPixel: 480)
            async let infoLoad = store.fetchMangaInfo(bookID: book.id)
            do {
                chapters = try await store.fetchMangaChapters(bookID: book.id)
                loading = false
            } catch {
                self.error = error.localizedDescription
                loading = false
            }
            cover = await coverLoad
            info = await infoLoad
        }
        .fullScreenCover(item: $activeChapter) { ch in
            GalleryIOSMangaReaderView(
                store: store,
                book: currentBook,
                chapters: chapters,
                initialChapter: ch
            ) { updatedProgress in
                if let updatedProgress {
                    currentBook.progress = updatedProgress
                }
                activeChapter = nil
            }
        }
    }

    private var metaLine: String {
        var parts = [currentBook.sourceLabel]
        if let sub = info?.subtitleText, !sub.isEmpty {
            parts.append(sub)
        }
        return parts.joined(separator: " · ")
    }

    private func openResumeChapter() {
        if let curID = currentBook.progress?.chapter.id,
           let ch = chapters.first(where: { $0.id == curID && !$0.locked }) {
            activeChapter = ch
            return
        }
        if let first = chapters.first(where: { !$0.locked }) {
            activeChapter = first
        }
    }
}

/// 现代沉浸漫画阅读器：支持双指缩放 + 双击放大 + 上/下一话切换 + 底部单色胶囊跳页滑杆，修复回滑页码错乱。
private struct GalleryIOSMangaReaderView: View {
    @Bindable var store: GalleryIOSStore
    let book: GalleryIOSMangaBook
    let chapters: [GalleryIOSMangaChapter]
    let initialChapter: GalleryIOSMangaChapter
    let onClose: (GalleryIOSMangaProgress?) -> Void

    @State private var activeChapter: GalleryIOSMangaChapter
    @State private var pageCount = 0
    @State private var currentPage = 0
    @State private var visiblePages: Set<Int> = []
    @State private var loading = true
    @State private var loadError: String?
    @State private var showChrome = true
    @State private var didScrollInitial = false
    @State private var isScrubbing = false
    @State private var pendingJumpPage: Int?

    // 双指缩放 + 双击放大状态
    @State private var zoomScale: CGFloat = 1.0
    @State private var gestureBaseZoom: CGFloat = 1.0
    @State private var panOffset: CGSize = .zero
    @State private var panBase: CGSize = .zero

    init(
        store: GalleryIOSStore,
        book: GalleryIOSMangaBook,
        chapters: [GalleryIOSMangaChapter],
        initialChapter: GalleryIOSMangaChapter,
        onClose: @escaping (GalleryIOSMangaProgress?) -> Void
    ) {
        self.store = store
        self.book = book
        self.chapters = chapters.isEmpty ? [initialChapter] : chapters
        self.initialChapter = initialChapter
        self.onClose = onClose
        _activeChapter = State(initialValue: initialChapter)
    }

    private var activeChapterIndex: Int {
        chapters.firstIndex(where: { $0.id == activeChapter.id }) ?? 0
    }

    private var prevChapter: GalleryIOSMangaChapter? {
        let idx = activeChapterIndex - 1
        guard idx >= 0, idx < chapters.count, !chapters[idx].locked else { return nil }
        return chapters[idx]
    }

    private var nextChapter: GalleryIOSMangaChapter? {
        let idx = activeChapterIndex + 1
        guard idx >= 0, idx < chapters.count, !chapters[idx].locked else { return nil }
        return chapters[idx]
    }

    var body: some View {
        ZStack {
            GalleryIOSPalette.darkInk.ignoresSafeArea()

            if loading {
                ProgressView("正在加载漫画页…")
                    .tint(GalleryIOSPalette.darkText)
                    .foregroundStyle(GalleryIOSPalette.darkText.opacity(0.75))
            } else if let loadError {
                VStack(spacing: 12) {
                    Text(loadError)
                        .font(.subheadline)
                        .foregroundStyle(GalleryIOSPalette.darkText.opacity(0.78))
                    Button("点击重试") {
                        Task { await loadPages(for: activeChapter, startPage: currentPage) }
                    }
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(GalleryIOSPalette.darkInk)
                    .padding(.horizontal, 18)
                    .padding(.vertical, 8)
                    .background(GalleryIOSPalette.darkText, in: Capsule())
                }
            } else if pageCount == 0 {
                Text("本章暂无可读页面")
                    .foregroundStyle(GalleryIOSPalette.darkText.opacity(0.75))
            } else {
                ScrollViewReader { proxy in
                    ScrollView {
                        LazyVStack(spacing: 2) {
                            ForEach(0..<pageCount, id: \.self) { idx in
                                MangaReaderPageImage(
                                    path: "/api/books/manga/\(book.id)/\(activeChapter.id)/\(idx)",
                                    pageNumber: idx + 1,
                                    loader: store.imageLoader
                                )
                                .id(idx)
                                .onAppear {
                                    visiblePages.insert(idx)
                                    recomputeCurrentPage()
                                }
                                .onDisappear {
                                    visiblePages.remove(idx)
                                    recomputeCurrentPage()
                                }
                            }

                            if let nextCh = nextChapter {
                                Button {
                                    switchToChapter(nextCh, startPage: 0)
                                } label: {
                                    HStack(spacing: 6) {
                                        Text("下一话：\(nextCh.title)")
                                        Image(systemName: "chevron.right")
                                    }
                                    .font(.subheadline.weight(.semibold))
                                    .foregroundStyle(GalleryIOSPalette.darkInk)
                                    .padding(.horizontal, 22)
                                    .padding(.vertical, 12)
                                    .background(GalleryIOSPalette.darkText, in: Capsule())
                                }
                                .buttonStyle(.plain)
                                .padding(.vertical, 32)
                            }
                        }
                    }
                    .scaleEffect(zoomScale, anchor: .center)
                    .offset(x: panOffset.width, y: zoomScale > 1.02 ? panOffset.height : 0)
                    .gesture(
                        MagnifyGesture()
                            .onChanged { val in
                                let next = min(3.5, max(1.0, gestureBaseZoom * val.magnification))
                                zoomScale = next
                                if next <= 1.02 { panOffset = .zero; panBase = .zero }
                            }
                            .onEnded { _ in
                                if zoomScale < 1.06 {
                                    withAnimation(.easeOut(duration: 0.16)) {
                                        zoomScale = 1.0
                                        panOffset = .zero
                                    }
                                    gestureBaseZoom = 1.0
                                    panBase = .zero
                                } else {
                                    gestureBaseZoom = zoomScale
                                }
                            }
                    )
                    .simultaneousGesture(
                        DragGesture()
                            .onChanged { val in
                                guard zoomScale > 1.02 else { return }
                                panOffset = CGSize(
                                    width: panBase.width + val.translation.width,
                                    height: panBase.height + val.translation.height
                                )
                            }
                            .onEnded { _ in
                                guard zoomScale > 1.02 else { return }
                                panBase = panOffset
                            }
                    )
                    .onTapGesture(count: 2) {
                        withAnimation(.easeOut(duration: 0.18)) {
                            if zoomScale > 1.05 {
                                zoomScale = 1.0
                                gestureBaseZoom = 1.0
                                panOffset = .zero
                                panBase = .zero
                            } else {
                                zoomScale = 2.2
                                gestureBaseZoom = 2.2
                            }
                        }
                    }
                    .onTapGesture(count: 1) {
                        withAnimation(.easeInOut(duration: 0.16)) { showChrome.toggle() }
                    }
                    .onAppear {
                        if !didScrollInitial, currentPage > 0, currentPage < pageCount {
                            didScrollInitial = true
                            proxy.scrollTo(currentPage, anchor: .top)
                        }
                    }
                    .onChange(of: pendingJumpPage) { _, target in
                        guard let target, target >= 0, target < pageCount else { return }
                        proxy.scrollTo(target, anchor: .top)
                        pendingJumpPage = nil
                    }
                }
            }

            if showChrome {
                VStack {
                    readerTopBar
                    Spacer()
                    if pageCount > 0 {
                        readerBottomDock
                    }
                }
                .transition(.opacity)
            }
        }
        .statusBarHidden(!showChrome)
        .task {
            let start = (book.progress?.chapter.id == activeChapter.id) ? (book.progress?.page ?? 0) : 0
            await loadPages(for: activeChapter, startPage: start)
        }
    }

    private var readerTopBar: some View {
        HStack(spacing: 10) {
            Button(action: closeAndSave) {
                Image(systemName: "xmark")
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(GalleryIOSPalette.darkText)
                    .frame(width: 36, height: 36)
                    .background(.ultraThinMaterial, in: Circle())
                    .background(GalleryIOSPalette.darkInk.opacity(0.65), in: Circle())
                    .overlay(Circle().strokeBorder(Color.white.opacity(0.14), lineWidth: 0.5))
            }
            .buttonStyle(.plain)

            VStack(alignment: .leading, spacing: 1) {
                Text(book.title)
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(GalleryIOSPalette.darkText)
                    .lineLimit(1)
                Text(activeChapter.title)
                    .font(.caption2)
                    .foregroundStyle(GalleryIOSPalette.darkText.opacity(0.72))
                    .lineLimit(1)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 6)
            .background(.ultraThinMaterial, in: Capsule())
            .background(GalleryIOSPalette.darkInk.opacity(0.65), in: Capsule())
            .overlay(Capsule().strokeBorder(Color.white.opacity(0.14), lineWidth: 0.5))

            Spacer()

            if zoomScale > 1.05 {
                Button {
                    withAnimation(.easeOut(duration: 0.16)) {
                        zoomScale = 1.0
                        gestureBaseZoom = 1.0
                        panOffset = .zero
                        panBase = .zero
                    }
                } label: {
                    Text("\(Int(round(zoomScale * 100)))%")
                        .font(.caption.monospacedDigit().weight(.semibold))
                        .foregroundStyle(GalleryIOSPalette.darkText)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 6)
                        .background(.ultraThinMaterial, in: Capsule())
                        .background(GalleryIOSPalette.darkInk.opacity(0.65), in: Capsule())
                }
                .buttonStyle(.plain)
            }
        }
        .padding(.horizontal, 14)
        .padding(.top, 10)
    }

    private var readerBottomDock: some View {
        HStack(spacing: 10) {
            Button {
                if let prev = prevChapter { switchToChapter(prev, startPage: 0) }
            } label: {
                Image(systemName: "chevron.left")
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(GalleryIOSPalette.darkText.opacity(prevChapter == nil ? 0.3 : 0.95))
                    .frame(width: 30, height: 30)
            }
            .buttonStyle(.plain)
            .disabled(prevChapter == nil)
            .accessibilityLabel("上一话")

            GalleryIOSCapsuleSlider(
                value: Binding(
                    get: { Double(currentPage) },
                    set: { newVal in
                        let target = min(max(0, pageCount - 1), max(0, Int(round(newVal))))
                        if target != currentPage {
                            currentPage = target
                            pendingJumpPage = target
                        }
                    }
                ),
                range: 0...Double(max(1, pageCount - 1)),
                onEditingChanged: { editing in
                    isScrubbing = editing
                }
            )
            .environment(\.colorScheme, .dark)

            Text("\(currentPage + 1)/\(pageCount)")
                .font(.caption.monospacedDigit().weight(.semibold))
                .foregroundStyle(GalleryIOSPalette.darkText)
                .frame(minWidth: 44, alignment: .trailing)

            Button {
                if let next = nextChapter { switchToChapter(next, startPage: 0) }
            } label: {
                Image(systemName: "chevron.right")
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(GalleryIOSPalette.darkText.opacity(nextChapter == nil ? 0.3 : 0.95))
                    .frame(width: 30, height: 30)
            }
            .buttonStyle(.plain)
            .disabled(nextChapter == nil)
            .accessibilityLabel("下一话")
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
        .background(.ultraThinMaterial, in: Capsule())
        .background(GalleryIOSPalette.darkInk.opacity(0.72), in: Capsule())
        .overlay(Capsule().strokeBorder(Color.white.opacity(0.14), lineWidth: 0.5))
        .padding(.horizontal, 16)
        .padding(.bottom, 18)
    }

    /// 用可见页集合的最小索引稳健计算当前页，彻底修复向上回滑时 onAppear 造成页码错乱的问题。
    private func recomputeCurrentPage() {
        guard !isScrubbing, !visiblePages.isEmpty else { return }
        if let topVisible = visiblePages.min() {
            currentPage = min(max(0, topVisible), max(0, pageCount - 1))
        }
    }

    private func switchToChapter(_ target: GalleryIOSMangaChapter, startPage: Int) {
        saveProgressAsync()
        activeChapter = target
        zoomScale = 1.0
        gestureBaseZoom = 1.0
        panOffset = .zero
        panBase = .zero
        didScrollInitial = false
        visiblePages.removeAll()
        Task { await loadPages(for: target, startPage: startPage) }
    }

    private func loadPages(for chapter: GalleryIOSMangaChapter, startPage: Int) async {
        loading = true
        loadError = nil
        visiblePages.removeAll()
        didScrollInitial = false
        do {
            let count = try await store.fetchMangaPageCount(bookID: book.id, chapterID: chapter.id)
            pageCount = count
            currentPage = min(max(0, startPage), max(0, count - 1))
        } catch {
            loadError = error.localizedDescription
            pageCount = 0
        }
        loading = false
    }

    private func saveProgressAsync() {
        guard pageCount > 0 else { return }
        let ch = activeChapter
        let p = currentPage
        let c = pageCount
        Task { await store.saveMangaProgress(book: book, chapter: ch, page: p, count: c) }
    }

    private func closeAndSave() {
        var progress: GalleryIOSMangaProgress?
        if pageCount > 0 {
            progress = GalleryIOSMangaProgress(
                chapter: activeChapter,
                page: currentPage,
                count: pageCount,
                at: Int64(Date().timeIntervalSince1970 * 1000)
            )
            saveProgressAsync()
        }
        onClose(progress)
    }
}

private struct MangaReaderPageImage: View {
    let path: String
    let pageNumber: Int
    let loader: GalleryIOSImageLoader
    @State private var image: UIImage?
    @State private var didFail = false
    @State private var retryToken = 0

    var body: some View {
        let displayed = image ?? loader.cachedImage(rawPath: path, maxPixel: 2048)
        Group {
            if let displayed {
                Image(uiImage: displayed)
                    .resizable()
                    .scaledToFit()
                    .frame(maxWidth: .infinity)
            } else if didFail {
                Rectangle()
                    .fill(Color.white.opacity(0.05))
                    .frame(height: 360)
                    .overlay {
                        VStack(spacing: 8) {
                            Image(systemName: "arrow.clockwise")
                                .font(.title3)
                            Text("第 \(pageNumber) 页加载失败 · 点击重试")
                                .font(.caption)
                        }
                        .foregroundStyle(GalleryIOSPalette.darkText.opacity(0.7))
                    }
                    .onTapGesture {
                        didFail = false
                        retryToken += 1
                    }
            } else {
                Rectangle()
                    .fill(Color.white.opacity(0.06))
                    .frame(height: 520)
                    .overlay { ProgressView().tint(GalleryIOSPalette.darkText) }
            }
        }
        .task(id: "\(path)#\(retryToken)") {
            if let hit = loader.cachedImage(rawPath: path, maxPixel: 2048) {
                image = hit
                didFail = false
                return
            }
            didFail = false
            let loaded = await loader.loadImage(rawPath: path, maxPixel: 2048)
            guard !Task.isCancelled else { return }
            if let loaded {
                image = loaded
            } else {
                didFail = true
            }
        }
    }
}

extension GalleryIOSMangaBook: Hashable {
    func hash(into hasher: inout Hasher) { hasher.combine(id) }
}
