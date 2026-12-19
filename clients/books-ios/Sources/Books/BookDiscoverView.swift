import SwiftUI

/// 搜索图书和漫画，加入书架后可直接阅读或听书。
struct BookSearchSheet: View {
    var embeddedInTab: Bool = false
    @Environment(ShuxiModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.dismiss) private var dismiss

    @State private var query = ""
    @FocusState private var focused: Bool
    @State private var manga = false
    @State private var mangaStore = MangaNativeStore.shared
    @State private var formatExt = ""
    @State private var submittedMangaQuery = ""
    @State private var acquired = [String: LibraryBook]()
    @State private var listeningRef: String?
    @State private var expandedRef: String?
    @State private var recentSearches: [String] = BookSearchSheet.loadRecentSearches()

    private static let recentDefaultsKey = "shuxi.recentSearches"

    private let discoverySections: [(title: String, terms: [String])] = [
        ("日文文库与轻小说", ["入間人間", "西尾維新", "米澤穂信", "村上春樹"]),
        ("华语与世界文学", ["鲁迅", "夏目漱石", "芥川龙之介", "卡夫卡"]),
        ("思想与艺术史", ["尼采", "哲学", "艺术史", "自然科学"]),
    ]

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                headerFilters
                    .padding(.horizontal, 18)
                    .padding(.top, 6)
                    .padding(.bottom, 8)
                if manga && life.client == nil {
                    ContentUnavailableView("连接书库后查看漫画", systemImage: "wifi.slash")
                } else if manga {
                    MangaDiscoverCatalogView(query: submittedMangaQuery, source: mangaStore.selectedLang)
                        .id("\(mangaStore.selectedLang.rawValue)|\(submittedMangaQuery)")
                } else {
                    discoverAndResultsBody
                }
            }
            .background(palette.canvas.ignoresSafeArea())
            .searchable(
                text: $query,
                placement: .navigationBarDrawer(displayMode: .always),
                prompt: manga ? "搜漫画作品名或作者" : "书名、作者或 ISBN"
            )
            .searchFocused($focused)
            .onSubmit(of: .search) { performSearch(query) }
            .onChange(of: query) { _, next in
                let trimmed = next.trimmingCharacters(in: .whitespacesAndNewlines)
                if trimmed != life.books.searchTerm {
                    life.books.clearSearch()
                }
                if trimmed.isEmpty {
                    submittedMangaQuery = ""
                }
            }
            .onChange(of: manga) { _, isManga in
                if isManga {
                    submittedMangaQuery = query.trimmingCharacters(in: .whitespacesAndNewlines)
                }
            }
            .onAppear { if !embeddedInTab { focused = true } }
            .navigationTitle("找书")
            .navigationBarTitleDisplayMode(embeddedInTab ? .large : .inline)
            .toolbar {
                if !embeddedInTab {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("完成") { dismiss() }
                    }
                }
            }
        }
    }

    private var headerFilters: some View {
        HStack(spacing: 14) {
            Picker("内容类型", selection: $manga) {
                Text("图书").tag(false)
                Text("漫画").tag(true)
            }.pickerStyle(.segmented)
            if manga {
                Menu {
                    Picker("漫画来源", selection: $mangaStore.selectedLang) {
                        ForEach(MangaSourceLang.allCases) { source in
                            Text(source.displayName).tag(source)
                        }
                    }
                } label: {
                    HStack(spacing: 5) {
                        Text(mangaStore.selectedLang.displayName).font(.subheadline.weight(.medium))
                        Image(systemName: "chevron.down").font(.caption.weight(.semibold))
                    }
                    .fixedSize().frame(minHeight: 44)
                }
                .accessibilityLabel("漫画来源")
                .accessibilityValue(mangaStore.selectedLang.displayName)
            } else {
                Menu {
                    Picker("文件格式", selection: $formatExt) {
                        Text("全部格式").tag("")
                        Text("EPUB").tag("epub")
                        Text("PDF").tag("pdf")
                    }
                } label: {
                    Label(formatExt.isEmpty ? "全部格式" : formatExt.uppercased(),
                          systemImage: "line.3.horizontal.decrease")
                        .font(.subheadline).fixedSize().frame(minHeight: 44)
                }
                .onChange(of: formatExt) { _, _ in performSearch(query) }
            }
        }
    }

    private var discoverAndResultsBody: some View {
        let store = life.books
        return ScrollView(showsIndicators: false) {
            VStack(alignment: .leading, spacing: 20) {
                if store.searching {
                    HStack(spacing: 10) {
                        ProgressView().tint(palette.inkSecondary)
                        Text("正在搜索…").hkFont(14).foregroundStyle(palette.inkSecondary)
                    }
                    .frame(maxWidth: .infinity, minHeight: 140)
                } else if let err = store.searchError {
                    ContentUnavailableView {
                        Label("未找到图书", systemImage: "magnifyingglass")
                    } description: { Text(err) } actions: {
                        Button("重试") { performSearch(query) }.buttonStyle(.bordered)
                    }
                } else if store.searchResults.isEmpty {
                    discoverySectionsView
                } else {
                    LazyVStack(spacing: 0) {
                        ForEach(store.searchResults) { item in
                            resultRow(item)
                            if item.id != store.searchResults.last?.id {
                                Divider().overlay(palette.inkMuted.opacity(0.14)).padding(.leading, 66)
                            }
                        }
                    }
                }
            }
            .padding(.horizontal, 18)
            .padding(.top, 4)
            .padding(.bottom, 28)
        }
        .scrollDismissesKeyboard(.interactively)
    }

    @ViewBuilder
    private var discoverySectionsView: some View {
        if !recentSearches.isEmpty {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Text("最近搜索").font(.headline).foregroundStyle(palette.inkPrimary)
                    Spacer()
                    Button("清除") { clearRecentSearches() }
                        .hkFont(12.5)
                        .foregroundStyle(palette.inkMuted)
                        .buttonStyle(.plain)
                }
                DiscoverFlowLayout(spacing: 8) {
                    ForEach(recentSearches, id: \.self) { term in
                        termChip(term, icon: "clock")
                    }
                }
            }
        }
        ForEach(discoverySections, id: \.title) { section in
            VStack(alignment: .leading, spacing: 10) {
                Text(section.title).font(.headline).foregroundStyle(palette.inkPrimary)
                DiscoverFlowLayout(spacing: 8) {
                    ForEach(section.terms, id: \.self) { term in
                        termChip(term, icon: nil)
                    }
                }
            }
        }
    }

    private func termChip(_ term: String, icon: String?) -> some View {
        Button {
            HibiHaptics.selection()
            query = term
            focused = false
            performSearch(term)
        } label: {
            HStack(spacing: 5) {
                if let icon { Image(systemName: icon).font(.system(size: 11)).foregroundStyle(palette.inkMuted) }
                Text(term).font(.subheadline).foregroundStyle(palette.inkPrimary).lineLimit(1)
            }
            .padding(.horizontal, 12)
            .frame(minHeight: 38)
            .background(palette.surfaceMuted, in: Capsule())
            .frame(minHeight: 44)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private func resultRow(_ item: BookSearchItem) -> some View {
        let fetching = life.books.fetchingRefs.contains(item.ref)
        let book = acquired[item.ref]
        let isExpanded = expandedRef == item.ref
        return VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .center, spacing: 14) {
                Button {
                    HibiHaptics.selection()
                    withAnimation(.easeOut(duration: 0.16)) {
                        expandedRef = isExpanded ? nil : item.ref
                    }
                } label: {
                    HStack(alignment: .center, spacing: 14) {
                        AsyncImage(url: URL(string: item.cover)) { phase in
                            if let img = phase.image {
                                img.resizable().scaledToFill()
                            } else {
                                ZStack(alignment: .topLeading) {
                                    palette.surfaceMuted
                                    Text(item.title.prefix(2))
                                        .font(.system(size: 12, weight: .medium, design: .serif))
                                        .foregroundStyle(palette.inkMuted)
                                        .padding(6)
                                }
                            }
                        }
                        .frame(width: isExpanded ? 62 : 52, height: isExpanded ? 92 : 76)
                        .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
                        .overlay(RoundedRectangle(cornerRadius: 6, style: .continuous).strokeBorder(palette.inkPrimary.opacity(0.08), lineWidth: 0.5))

                        VStack(alignment: .leading, spacing: 4) {
                            Text(item.title.isEmpty ? "未命名" : item.title)
                                .hkFont(15, .semibold)
                                .foregroundStyle(palette.inkPrimary)
                                .lineLimit(isExpanded ? 4 : 2)
                                .multilineTextAlignment(.leading)
                            let authorLine = [item.authorsText, item.year].filter { !$0.isEmpty }.joined(separator: " · ")
                            if !authorLine.isEmpty {
                                Text(authorLine)
                                    .hkFont(12.5)
                                    .foregroundStyle(palette.inkSecondary)
                                    .lineLimit(isExpanded ? 2 : 1)
                            }
                            Text([item.fileExtension.uppercased(), item.size, item.language].filter { !$0.isEmpty }.joined(separator: " · "))
                                .hkFont(11.5, mono: true)
                                .foregroundStyle(palette.inkMuted)
                                .lineLimit(1)
                            if isExpanded && !item.publisher.isEmpty {
                                Text("出版：\(item.publisher)")
                                    .hkFont(11.5)
                                    .foregroundStyle(palette.inkMuted)
                                    .lineLimit(2)
                                    .padding(.top, 2)
                            }
                        }
                        Spacer(minLength: 6)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)

                if let book {
                    HStack(spacing: 6) {
                        if book.openableInReader && !book.isComicFile {
                            Button {
                                HibiHaptics.light()
                                listeningRef = item.ref
                                Task {
                                    await life.startHeadlessListening(book: book)
                                    listeningRef = nil
                                }
                            } label: {
                                Group {
                                    if listeningRef == item.ref {
                                        ProgressView().controlSize(.mini).tint(palette.inkPrimary)
                                    } else {
                                        Image(systemName: "headphones").font(.system(size: 12.5, weight: .semibold))
                                    }
                                }
                                .foregroundStyle(palette.inkPrimary)
                                .frame(width: 32, height: 32)
                                .background(palette.surfaceMuted, in: Circle())
                            }
                            .buttonStyle(.plain)
                            .disabled(listeningRef != nil)
                            .accessibilityLabel("立即听《\(book.displayTitle)》")
                        }
                        Button { openAcquired(book) } label: {
                            Text("阅读")
                                .hkFont(13, .semibold)
                                .foregroundStyle(palette.inkButtonText)
                                .padding(.horizontal, 13)
                                .frame(height: 32)
                                .background(palette.inkButtonFill, in: Capsule())
                        }
                        .buttonStyle(.plain)
                        .disabled(!book.openableInReader)
                    }
                } else {
                    Button {
                        HibiHaptics.light()
                        Task {
                            if let fetched = await life.fetchSearchedBook(item) {
                                HibiHaptics.success()
                                acquired[item.ref] = fetched
                            }
                        }
                    } label: {
                        Group {
                            if fetching {
                                ProgressView().controlSize(.small).tint(palette.inkButtonText)
                            } else {
                                Text("加入书架").hkFont(13, .semibold)
                            }
                        }
                        .foregroundStyle(palette.inkButtonText)
                        .padding(.horizontal, 13)
                        .frame(height: 32)
                        .background(palette.inkButtonFill, in: Capsule())
                    }
                    .buttonStyle(.plain)
                    .disabled(fetching)
                }
            }
        }
        .padding(.vertical, 10)
    }

    private func openAcquired(_ book: LibraryBook) {
        HibiHaptics.light()
        life.books.readerDisplayMode = .originalText
        if embeddedInTab {
            life.books.activeReader = book
        } else {
            dismiss()
            Task {
                try? await Task.sleep(for: .milliseconds(320))
                life.books.activeReader = book
            }
        }
    }

    private func performSearch(_ raw: String) {
        let clean = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty else { return }
        recordRecentSearch(clean)
        if manga {
            submittedMangaQuery = clean
        } else {
            life.searchBooks(clean, ext: formatExt)
        }
    }

    private static func loadRecentSearches() -> [String] {
        UserDefaults.standard.stringArray(forKey: recentDefaultsKey) ?? []
    }

    private func recordRecentSearch(_ term: String) {
        var next = recentSearches.filter { $0 != term }
        next.insert(term, at: 0)
        if next.count > 8 { next = Array(next.prefix(8)) }
        recentSearches = next
        UserDefaults.standard.set(next, forKey: Self.recentDefaultsKey)
    }

    private func clearRecentSearches() {
        HibiHaptics.light()
        recentSearches = []
        UserDefaults.standard.removeObject(forKey: Self.recentDefaultsKey)
    }
}

private struct DiscoverFlowLayout: Layout {
    var spacing: CGFloat = 8

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        arrange(maxWidth: proposal.width ?? 360, subviews: subviews).size
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        let res = arrange(maxWidth: bounds.width, subviews: subviews)
        for (idx, pt) in res.origins.enumerated() where idx < subviews.count {
            subviews[idx].place(at: CGPoint(x: bounds.minX + pt.x, y: bounds.minY + pt.y), proposal: ProposedViewSize(width: bounds.width, height: nil))
        }
    }

    private func arrange(maxWidth: CGFloat, subviews: Subviews) -> (size: CGSize, origins: [CGPoint]) {
        var origins: [CGPoint] = []
        var x: CGFloat = 0
        var y: CGFloat = 0
        var rowH: CGFloat = 0
        for sub in subviews {
            let sz = sub.sizeThatFits(ProposedViewSize(width: maxWidth, height: nil))
            if x > 0 && x + sz.width > maxWidth {
                x = 0
                y += rowH + spacing
                rowH = 0
            }
            origins.append(CGPoint(x: x, y: y))
            x += sz.width + spacing
            rowH = max(rowH, sz.height)
        }
        return (CGSize(width: maxWidth, height: y + rowH), origins)
    }
}
