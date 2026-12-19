import SwiftUI
import UniformTypeIdentifiers

@main
struct ShuxiMacApp: App {
    @NSApplicationDelegateAdaptor(ShuxiMacDelegate.self) private var appDelegate
    @Environment(\.scenePhase) private var scenePhase
    private let store: ShuxiModel

    init() {
        #if DEBUG
        if ProcessInfo.processInfo.environment["XCTestConfigurationFilePath"] != nil {
            self.store = ShuxiModel()
            return
        }
        #endif
        self.store = ShuxiModel.liveShared
    }

    @State private var selectedSection: MacSection = .shelf
    /// 在主窗口打开图书期间按 ⌘1/2/3 切回书架/书城/笔记时，保留当前阅读上下文而不粗暴销毁。
    @State private var browsingShelfWhileReading = false

    var body: some Scene {
        WindowGroup("书箱", id: "main") {
            MacRootView(section: $selectedSection, browsingShelfWhileReading: $browsingShelfWhileReading)
                .environment(store)
                .onAppear { appDelegate.bind(store) }
                .frame(minWidth: 860, minHeight: 560)
                .task(id: store.authEpoch) {
                    #if DEBUG
                    if ProcessInfo.processInfo.environment["XCTestConfigurationFilePath"] != nil { return }
                    #endif
                    await store.launchSession()
                }
                // 回到前台就补传：Mac 上「切走再回来」和「退出重开」同样常见，
                // 离线写的进度、划线与书签都要在这一刻推上去。
                .onChange(of: scenePhase) { _, phase in
                    if phase == .active {
                        Task { await store.flushAllOfflineBookData() }
                    }
                }
                // Mac 没有全局提示条，书架上的离线写入结果必须在这里露出来，
                // 否则「已加入同步队列」这类回执用户根本看不到。
                .overlay(alignment: .top) {
                    if let notice = store.noticeMessage, !notice.isEmpty {
                        Text(notice)
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(MacShuxiTheme.label)
                            .padding(.horizontal, 16)
                            .padding(.vertical, 8)
                            .background(.regularMaterial, in: Capsule())
                            .padding(.top, 10)
                            .transition(.move(edge: .top).combined(with: .opacity))
                    }
                }
                .animation(.easeOut(duration: 0.16), value: store.noticeMessage)
                .onOpenURL { url in
                    appDelegate.handleOpenURLs([url])
                }
        }
        .defaultSize(width: 1120, height: 760)
        .windowToolbarStyle(.unified)
        .commands {
            CommandGroup(after: .sidebar) {
                if store.books.activeReader != nil && !browsingShelfWhileReading {
                    Button("关闭当前书籍") {
                        store.books.activeReader = nil
                        browsingShelfWhileReading = false
                    }
                    .keyboardShortcut("w", modifiers: [.command])
                    Divider()
                }

                Button("书架") {
                    if store.books.activeReader != nil {
                        browsingShelfWhileReading = true
                    }
                    selectedSection = .shelf
                }
                .keyboardShortcut("1", modifiers: [.command])

                Button("书城") {
                    if store.books.activeReader != nil {
                        browsingShelfWhileReading = true
                    }
                    selectedSection = .bookstore
                }
                .keyboardShortcut("2", modifiers: [.command])

                Button("笔记与统计") {
                    if store.books.activeReader != nil {
                        browsingShelfWhileReading = true
                    }
                    selectedSection = .notes
                }
                .keyboardShortcut("3", modifiers: [.command])

                if store.books.activeReader != nil && browsingShelfWhileReading {
                    Button("回到当前阅读") {
                        browsingShelfWhileReading = false
                    }
                    .keyboardShortcut("0", modifiers: [.command, .shift])
                }

                Divider()

                Button("展开 / 收起广播剧台本") {
                    let tts = store.books.ttsPlayer
                    if tts.isActive {
                        withAnimation(.easeOut(duration: 0.2)) {
                            tts.isDramaStagePresented.toggle()
                        }
                    }
                }
                .keyboardShortcut("l", modifiers: [.command, .shift])
                .disabled(!store.books.ttsPlayer.isActive)

                Button("刷新书架") {
                    Task {
                        async let library: Void = store.loadBooks(force: true)
                        async let manga: Bool = store.loadMangaShelf()
                        _ = await library
                        _ = await manga
                    }
                }
                .keyboardShortcut("r", modifiers: [.command])
            }
        }

        WindowGroup("阅读", id: "reader", for: Int.self) { $bookId in
            MacStandaloneReaderWindow(bookId: bookId)
                .environment(store)
                .frame(minWidth: 680, minHeight: 520)
        }
        .defaultSize(width: 980, height: 740)
        .windowToolbarStyle(.unified)

        Settings {
            MacShuxiSettingsView()
                .environment(store)
        }
    }
}

private struct MacStandaloneReaderWindow: View {
    @Environment(ShuxiModel.self) private var life
    let bookId: Int?

    private var resolvedBook: LibraryBook? {
        guard let bookId else { return nil }
        if let found = life.books.library.first(where: { $0.id == bookId }) {
            return found
        }
        if bookId < 0, let manga = life.books.mangaStore.shelfById[-bookId] ?? life.books.mangaShelf.first(where: { $0.id == -bookId }) {
            return manga.shelfRow
        }
        return nil
    }

    var body: some View {
        Group {
            if let book = resolvedBook {
                MacReaderContainer(book: book)
                    .id(book.id)
            } else {
                VStack(spacing: 12) {
                    Text("这本书已不在当前书架中")
                        .font(.system(size: 14))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(MacShuxiTheme.canvas)
            }
        }
    }
}

private struct MacRootView: View {
    @Environment(ShuxiModel.self) private var life
    @Binding var section: MacSection
    @Binding var browsingShelfWhileReading: Bool
    @State private var columnVisibility: NavigationSplitViewVisibility = .automatic
    @State private var showingSignIn = false
    @State private var showingPronunciations = false
    @State private var confirmingSignOut = false

    private var showingActiveReader: Bool {
        life.books.activeReader != nil && !browsingShelfWhileReading
    }

    var body: some View {
        Group {
            if life.canEnterApp {
                NavigationSplitView(columnVisibility: $columnVisibility) {
                    VStack(spacing: 0) {
                        List(selection: $section) {
                            Label("书架", systemImage: "books.vertical")
                                .tag(MacSection.shelf)
                            Label("书城", systemImage: "magnifyingglass")
                                .tag(MacSection.bookstore)
                            Label("笔记与统计", systemImage: "highlighter")
                                .tag(MacSection.notes)

                            if let suspended = life.books.activeReader, browsingShelfWhileReading {
                                Section("正在阅读") {
                                    Button {
                                        withAnimation(.easeOut(duration: 0.16)) {
                                            browsingShelfWhileReading = false
                                        }
                                    } label: {
                                        HStack(spacing: 9) {
                                            MacBookCover(book: suspended)
                                                .frame(width: 22, height: 32)
                                            VStack(alignment: .leading, spacing: 1.5) {
                                                Text(suspended.displayTitle)
                                                    .font(.system(size: 12, weight: .semibold))
                                                    .foregroundStyle(MacShuxiTheme.label)
                                                    .lineLimit(1)
                                                Text("回到书页")
                                                    .font(.system(size: 10.5))
                                                    .foregroundStyle(MacShuxiTheme.accentAdaptive)
                                            }
                                            Spacer(minLength: 2)
                                            Button {
                                                withAnimation(.easeOut(duration: 0.16)) {
                                                    life.books.activeReader = nil
                                                    browsingShelfWhileReading = false
                                                }
                                            } label: {
                                                Image(systemName: "xmark")
                                                    .font(.system(size: 9.5, weight: .semibold))
                                                    .foregroundStyle(MacShuxiTheme.labelTertiary)
                                                    .frame(width: 18, height: 18)
                                            }
                                            .buttonStyle(.plain)
                                            .help("关闭这本书")
                                        }
                                        .padding(.vertical, 3)
                                        .contentShape(Rectangle())
                                    }
                                    .buttonStyle(.plain)
                                    .help("回到正在阅读的书籍，保留当前页位（⌘⇧0）")
                                }
                            }
                        }
                        .listStyle(.sidebar)
                        .navigationTitle("书箱")
                        accountFooter
                    }
                    .frame(minWidth: 188)
                } detail: {
                    ZStack {
                        if let book = life.books.activeReader {
                            MacReaderContainer(book: book)
                                .id(book.id)
                                .zIndex(showingActiveReader ? 2 : 0)
                                .opacity(showingActiveReader ? 1 : 0)
                                .allowsHitTesting(showingActiveReader)
                                .accessibilityHidden(!showingActiveReader)
                        }
                        if !showingActiveReader {
                            detailView
                                .zIndex(1)
                        }
                    }
                    .safeAreaInset(edge: .bottom, spacing: 0) {
                        MacReaderAudioBar()
                    }
                }
                .navigationSplitViewColumnWidth(min: 188, ideal: 208, max: 260)
                .onChange(of: life.books.activeReader?.id) { _, activeID in
                    if activeID != nil {
                        browsingShelfWhileReading = false
                    } else {
                        browsingShelfWhileReading = false
                    }
                    withAnimation(.easeOut(duration: 0.18)) {
                        columnVisibility = activeID == nil ? .automatic : .detailOnly
                    }
                }
                .onChange(of: life.books.pendingJump?.cfi) { _, cfi in
                    if cfi != nil, life.books.activeReader != nil {
                        browsingShelfWhileReading = false
                    }
                }
                .onChange(of: browsingShelfWhileReading) { _, browsing in
                    withAnimation(.easeOut(duration: 0.18)) {
                        columnVisibility = (browsing || life.books.activeReader == nil) ? .automatic : .detailOnly
                    }
                }
                .onChange(of: section) { _, _ in
                    if life.books.activeReader != nil {
                        browsingShelfWhileReading = true
                    }
                }
                .sheet(isPresented: $showingSignIn, onDismiss: {
                    life.reAuthRequested = false
                }) {
                    MacSignInView()
                        .frame(width: 500, height: 560)
                }
                .sheet(isPresented: $showingPronunciations) {
                    MacTTSPronunciationsSheet(player: life.books.ttsPlayer)
                }
                .confirmationDialog(
                    "确定退出当前箱庭账号吗？",
                    isPresented: $confirmingSignOut,
                    titleVisibility: .visible
                ) {
                    Button("退出登录（保留本机离线书）", role: .destructive) {
                        life.signOut()
                    }
                    Button("取消", role: .cancel) {}
                } message: {
                    Text("退出后会断开云端同步，已下载到这台 Mac 的书籍会保留。")
                }
                .onChange(of: life.reAuthRequested) { _, requested in
                    if requested { showingSignIn = true }
                }
                .onChange(of: life.hasCredential) { _, connected in
                    if connected && !life.authExpired { showingSignIn = false }
                }
                .onChange(of: life.authExpired) { _, expired in
                    if !expired && life.hasCredential { showingSignIn = false }
                }
            } else {
                MacSignInView()
            }
        }
        .background(MacShuxiTheme.canvas)
        .overlay {
            if life.books.ttsPlayer.isActive && life.books.ttsPlayer.isDramaStagePresented {
                MacDramaStageView(
                    onCollapse: {
                        withAnimation(.easeOut(duration: 0.2)) {
                            life.books.ttsPlayer.dismissDramaStage()
                        }
                    },
                    onSwitchToOriginal: {
                        let book = life.books.ttsPlayer.activeBook
                        withAnimation(.easeOut(duration: 0.2)) {
                            life.books.ttsPlayer.dismissDramaStage()
                            if let book {
                                life.books.activeReader = book
                            }
                        }
                    }
                )
                .transition(.move(edge: .bottom).combined(with: .opacity))
                .zIndex(20)
            }
        }
        .animation(.easeOut(duration: 0.22), value: life.books.ttsPlayer.isDramaStagePresented)
    }

    private var accountFooter: some View {
        VStack(spacing: 0) {
            Rectangle()
                .fill(MacShuxiTheme.hairline)
                .frame(height: 0.5)
            HStack(spacing: 9) {
                Image(systemName: life.authExpired ? "person.crop.circle.badge.exclamationmark" : (life.hasCredential ? "person.crop.circle.fill" : "person.crop.circle"))
                    .font(.system(size: 19))
                    .foregroundStyle(life.authExpired || life.hasCredential ? MacShuxiTheme.accentAdaptive : MacShuxiTheme.labelSecondary)
                VStack(alignment: .leading, spacing: 1.5) {
                    Text(life.authExpired ? "登录已过期" : (life.hasCredential ? (life.accountName.isEmpty ? "箱庭书房" : life.accountName) : "未连接箱庭"))
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(life.authExpired ? MacShuxiTheme.accentAdaptive : MacShuxiTheme.label)
                        .lineLimit(1)
                    Text(accountSubtitle)
                        .font(.system(size: 10.5))
                        .foregroundStyle(MacShuxiTheme.labelTertiary)
                        .lineLimit(1)
                }
                Spacer(minLength: 4)
                Menu {
                    if life.authExpired {
                        Button("重新登录箱庭账号…") { showingSignIn = true }
                        Divider()
                    }
                    Button("听书纠音词典…") { showingPronunciations = true }
                    Divider()
                    if life.hasCredential {
                        Button("退出登录，保留本机数据") { confirmingSignOut = true }
                    } else {
                        Button("连接箱庭账号…") { showingSignIn = true }
                    }
                } label: {
                    Image(systemName: "ellipsis.circle")
                        .font(.system(size: 14.5))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                        .frame(width: 24, height: 24)
                }
                .menuStyle(.borderlessButton)
                .help(life.hasCredential ? "账号操作" : "连接箱庭")
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 10)
        }
    }

    private var accountSubtitle: String {
        if life.authExpired { return "点击右侧重新登录" }
        if !life.hasCredential { return "离线阅读模式" }
        if life.books.outboxCount > 0 { return "待同步 \(life.books.outboxCount) 项" }
        return "云端已连接"
    }

    @ViewBuilder
    private var detailView: some View {
        switch section {
        case .shelf:
            MacShelfView()
        case .bookstore:
            MacBookstoreView()
        case .notes:
            MacNotesView()
        }
    }
}

enum MacSection: Hashable {
    case shelf
    case bookstore
    case notes
}

/// 原生 macOS 书房设置窗口（⌘,）：默认阅读偏好与折叠的存储同步管理。
private struct MacShuxiSettingsView: View {
    @Environment(ShuxiModel.self) private var life
    @State private var dictMgr = BookOfflineDictionaryManager.shared
    @State private var localBookBytes: Int64 = 0
    @State private var syncing = false
    @State private var confirmDeleteDict = false
    @State private var storageExpanded = false

    @State private var defaultTheme: BookPrefs.Theme = ShuxiReadingDefaults.theme
    @State private var defaultFont: Int = ShuxiReadingDefaults.font
    @State private var defaultFlow: BookPrefs.Flow = ShuxiReadingDefaults.flow
    @State private var defaultSpoiler: String = ShuxiReadingDefaults.spoilerMode

    private var localBooks: [LibraryBook] {
        life.books.library.filter { life.books.isLocal($0) }
    }

    private var finishedLocalBooks: [LibraryBook] {
        localBooks.filter { $0.id > 0 && $0.readingStatus == "finished" }
    }

    private var formattedBookBytes: String {
        ByteCountFormatter.string(fromByteCount: localBookBytes, countStyle: .file)
    }

    var body: some View {
        Form {
            Section("默认阅读偏好") {
                VStack(alignment: .leading, spacing: 8) {
                    Text("默认纸色")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                    HStack(spacing: 8) {
                        ForEach(BookPrefs.Theme.allCases, id: \.self) { t in
                            macThemeSwatch(t, selected: defaultTheme == t) {
                                defaultTheme = t
                                ShuxiReadingDefaults.theme = t
                            }
                        }
                    }
                }
                .padding(.vertical, 2)

                HStack {
                    Text("默认字号")
                    Spacer()
                    HStack(spacing: 8) {
                        Button("A−") {
                            defaultFont = max(BookPrefs.fontRange.lowerBound, defaultFont - BookPrefs.fontStep)
                            ShuxiReadingDefaults.font = defaultFont
                        }
                        .disabled(defaultFont <= BookPrefs.fontRange.lowerBound)
                        Text("\(defaultFont)%")
                            .font(.system(size: 12.5, weight: .medium, design: .monospaced))
                            .frame(minWidth: 44)
                        Button("A+") {
                            defaultFont = min(BookPrefs.fontRange.upperBound, defaultFont + BookPrefs.fontStep)
                            ShuxiReadingDefaults.font = defaultFont
                        }
                        .disabled(defaultFont >= BookPrefs.fontRange.upperBound)
                    }
                }

                Picker("默认翻阅方式", selection: $defaultFlow) {
                    Text("分页").tag(BookPrefs.Flow.paginated)
                    Text("滚动").tag(BookPrefs.Flow.scrolled)
                }
                .pickerStyle(.segmented)
                .onChange(of: defaultFlow) { _, next in ShuxiReadingDefaults.flow = next }

                Picker("共读防剧透", selection: $defaultSpoiler) {
                    Text("保护进度").tag("protect")
                    Text("重读放开").tag("reread_open")
                    Text("全部放开").tag("unlocked")
                }
                .pickerStyle(.segmented)
                .onChange(of: defaultSpoiler) { _, next in ShuxiReadingDefaults.spoilerMode = next }
            }

            Section {
                DisclosureGroup("存储与同步", isExpanded: $storageExpanded) {
                    LabeledContent("已缓存书籍", value: "\(localBooks.count) 本 · \(formattedBookBytes)")
                    if !finishedLocalBooks.isEmpty {
                        Button("清理已读完的本机缓存（\(finishedLocalBooks.count) 本）") {
                            let books = finishedLocalBooks
                            for b in books { life.deleteLocalBook(b) }
                            localBookBytes = life.books.local.totalSize()
                            life.showNotice("已清理 \(books.count) 本书的本机缓存")
                        }
                    }
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text("离线三语词典")
                            Text(dictMgr.isInstalled
                                 ? "已存本机（\(String(format: "%.1f", dictMgr.sizeMB)) MB）"
                                 : (dictMgr.statusText.isEmpty ? "下载后可在离线时查日/英/中释义" : dictMgr.statusText))
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                        Spacer()
                        if dictMgr.downloading {
                            ProgressView(value: dictMgr.progress).frame(width: 80)
                        } else if dictMgr.isInstalled {
                            Button("清理", role: .destructive) { confirmDeleteDict = true }
                        } else {
                            Button("下载") {
                                if let client = life.client {
                                    Task { await dictMgr.download(client: client) }
                                }
                            }
                            .disabled(life.client == nil)
                        }
                    }

                    LabeledContent("待同步记录", value: "\(life.books.outboxCount) 条")
                    HStack {
                        if life.books.outboxCount > 0 {
                            Button(syncing ? "正在同步…" : "立即同步离线记录") {
                                Task {
                                    syncing = true
                                    await life.flushAllOfflineBookData()
                                    syncing = false
                                }
                            }
                            .disabled(syncing)
                        }
                        Button("刷新书库与音色") {
                            Task {
                                syncing = true
                                await life.loadBooks(force: true)
                                await life.fetchTTSVoices()
                                syncing = false
                                localBookBytes = life.books.local.totalSize()
                                life.showNotice("书库与音色已刷新")
                            }
                        }
                        .disabled(syncing)
                    }
                }
            }
        }
        .formStyle(.grouped)
        .frame(width: 470)
        .frame(minHeight: 330, maxHeight: 520)
        .confirmationDialog("删除离线三语词典？删除后需重新下载才能离线查词。", isPresented: $confirmDeleteDict, titleVisibility: .visible) {
            Button("删除", role: .destructive) {
                dictMgr.deleteLocal()
                life.showNotice("已清理离线词典")
            }
            Button("取消", role: .cancel) {}
        }
        .onAppear {
            localBookBytes = life.books.local.totalSize()
            dictMgr.refreshLocalState()
        }
    }

    private func macThemeSwatch(_ item: BookPrefs.Theme, selected: Bool, action: @escaping () -> Void) -> some View {
        let label: String
        switch item {
        case .auto: label = "自动"
        case .paper: label = "暖纸"
        case .sepia: label = "米黄"
        case .night: label = "暖黑"
        }
        return Button(action: action) {
            VStack(spacing: 4) {
                ZStack {
                    if item == .auto {
                        HStack(spacing: 0) {
                            MacReaderPaperTheme.background(for: .paper, colorScheme: .light)
                            MacReaderPaperTheme.background(for: .night, colorScheme: .dark)
                        }
                        HStack(spacing: 0) {
                            Text("A").font(.system(size: 13, weight: .medium, design: .serif)).foregroundStyle(Color(red: 0x23/255, green: 0x20/255, blue: 0x1C/255)).frame(maxWidth: .infinity)
                            Text("a").font(.system(size: 13, weight: .medium, design: .serif)).foregroundStyle(Color(red: 0xD8/255, green: 0xD3/255, blue: 0xC8/255)).frame(maxWidth: .infinity)
                        }
                    } else {
                        MacReaderPaperTheme.background(for: item, colorScheme: item == .night ? .dark : .light)
                        Text("Aa")
                            .font(.system(size: 13, weight: .medium, design: .serif))
                            .foregroundStyle(item == .night ? Color(red: 0xD8/255, green: 0xD3/255, blue: 0xC8/255) : Color(red: 0x23/255, green: 0x20/255, blue: 0x1C/255))
                    }
                }
                .frame(height: 32)
                .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
                .overlay {
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .strokeBorder(selected ? MacShuxiTheme.accentAdaptive : MacShuxiTheme.hairline, lineWidth: selected ? 1.8 : 0.7)
                }
                Text(label)
                    .font(.system(size: 11, weight: selected ? .semibold : .regular))
                    .foregroundStyle(selected ? MacShuxiTheme.accentAdaptive : MacShuxiTheme.labelSecondary)
            }
            .frame(maxWidth: .infinity)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}
