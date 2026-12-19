import AppKit
import SwiftUI
import UniformTypeIdentifiers

enum MacReaderPaperTheme {
    static func background(for theme: BookPrefs.Theme, colorScheme: ColorScheme) -> Color {
        switch theme {
        case .paper:
            // 与 books-core.js THEMES.paper (#F7F4EE) 逐字节对齐，杜绝接缝色差
            return Color(red: 0xF7 / 255, green: 0xF4 / 255, blue: 0xEE / 255)
        case .sepia:
            // 与 books-core.js THEMES.sepia (#F2EAD6) 逐字节对齐
            return Color(red: 0xF2 / 255, green: 0xEA / 255, blue: 0xD6 / 255)
        case .night:
            // 与 books-core.js THEMES.night (#171615) 逐字节对齐
            return Color(red: 0x17 / 255, green: 0x16 / 255, blue: 0x15 / 255)
        case .auto:
            return colorScheme == .dark
                ? Color(red: 0x17 / 255, green: 0x16 / 255, blue: 0x15 / 255)
                : Color(red: 0xF7 / 255, green: 0xF4 / 255, blue: 0xEE / 255)
        }
    }

    static func preferredScheme(for theme: BookPrefs.Theme) -> ColorScheme? {
        switch theme {
        case .paper, .sepia: return .light
        case .night: return .dark
        case .auto: return nil
        }
    }
}

struct MacEPUBReaderView: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.colorScheme) private var colorScheme
    @State private var vm: MacEPUBReaderViewModel
    @FocusState private var searchFieldFocused: Bool
    @State private var inspectorTab = 0 // 0: 目录, 1: 书签, 2: 划线
    @State private var customFonts: [BookCustomFont] = []
    @State private var customFontError: String?
    @State private var showTypographyFineTune = false
    @State private var scrubbing = false
    @State private var scrubFraction: Double = 0
    private let dictManager = BookOfflineDictionaryManager.shared

    init(book: LibraryBook, localStore: BookLocalStore = .shared, fontStore: BookCustomFontStore? = nil) {
        _vm = State(initialValue: MacEPUBReaderViewModel(book: book, localStore: localStore, fontStore: fontStore))
    }

    var body: some View {
        let paperBg = MacReaderPaperTheme.background(for: vm.prefs.theme, colorScheme: colorScheme)
        GeometryReader { geo in
            ZStack {
                paperBg.ignoresSafeArea()
                MacReaderWebView(
                    controller: vm.controller,
                    prefsProvider: { vm.prefs },
                    onEscape: { vm.dismissTopOverlay() }
                )
                .opacity(vm.opened ? 1 : 0)

                if vm.loading || vm.opening {
                    VStack(spacing: 12) {
                        ProgressView()
                        Text(vm.loading ? "正在把书放到这台 Mac…" : "正在排版…")
                            .font(.system(size: 13))
                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .background(MacShuxiTheme.canvas.opacity(0.72))
                }

                if let failure = vm.failure {
                    failureOverlay(failure)
                }

                VStack(spacing: 8) {
                    if let remote = activeRemoteConflict {
                        remoteBanner(remote, maxWidth: min(560, max(320, geo.size.width - 48)))
                            .padding(.top, 12)
                    }
                    Spacer()
                    if let notice = vm.notice, !notice.isEmpty {
                        Text(notice)
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(MacShuxiTheme.label)
                            .padding(.horizontal, 14)
                            .padding(.vertical, 7)
                            .background(.regularMaterial, in: Capsule())
                            .transition(.opacity)
                    }
                    if vm.opened, vm.currentFraction >= 0.96, let nextVol = life.nextSeriesVolume(after: vm.book) {
                        nextVolumeCapsule(nextVol)
                            .transition(.move(edge: .bottom).combined(with: .opacity))
                    }
                    if vm.chrome, vm.opened {
                        bottomStatus
                            .padding(.bottom, 12)
                    }
                }

                if let selection = vm.selection {
                    let cardWidth = min(312, max(250, geo.size.width - 32))
                    let pt = anchoredOverlayPoint(
                        rect: selection.rect,
                        cardSize: CGSize(width: cardWidth, height: 82),
                        viewport: geo.size,
                        preferAbove: true
                    )
                    selectionCard(selection, width: cardWidth)
                        .position(x: pt.x, y: pt.y)
                        .transition(.opacity.combined(with: .scale(scale: 0.97)))
                }

                if vm.lookupLoading || vm.lookupEntry != nil || vm.lookupUnavailableReason != nil || vm.systemDictionaryDefinition != nil {
                    let cardWidth = min(360, max(260, geo.size.width - 32))
                    let pt = anchoredOverlayPoint(
                        rect: vm.lookupContext?.rect ?? vm.selection?.rect,
                        cardSize: CGSize(width: cardWidth, height: 210),
                        viewport: geo.size,
                        preferAbove: false
                    )
                    lookupCard(width: cardWidth)
                        .position(x: pt.x, y: pt.y)
                        .transition(.opacity.combined(with: .scale(scale: 0.97)))
                }

                if vm.showingTOC || vm.showingBookmarks {
                    ZStack(alignment: .leading) {
                        Color.black.opacity(0.08)
                            .ignoresSafeArea()
                            .onTapGesture {
                                withAnimation(.easeOut(duration: 0.16)) {
                                    vm.showingTOC = false
                                    vm.showingBookmarks = false
                                }
                            }
                        sidePanel
                            .frame(width: min(316, max(248, geo.size.width * 0.34)))
                            .background(.regularMaterial)
                    }
                    .transition(.opacity)
                }

                if vm.searchActive {
                    let panelWidth = min(430, max(300, geo.size.width - 32))
                    searchPanel(width: panelWidth)
                        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
                        .padding(.top, 16)
                        .transition(.move(edge: .top).combined(with: .opacity))
                }

                if let footnote = vm.footnote {
                    textModal(title: "脚注", text: footnote, maxWidth: min(440, geo.size.width - 40)) {
                        vm.footnote = nil
                    }
                }

                if let dataURL = vm.imageDataURL {
                    MacReaderImageLightbox(dataURL: dataURL, containerSize: geo.size) {
                        vm.imageDataURL = nil
                    } onNotice: { msg in
                        vm.showTransientNotice(msg)
                    }
                }
            }
        }
        .preferredColorScheme(MacReaderPaperTheme.preferredScheme(for: vm.prefs.theme))
        .navigationTitle(vm.book.displayTitle)
        .toolbar { readerToolbar }
        .background { keyboardShortcutHooks }
        .task {
            dictManager.refreshLocalState()
            customFonts = life.books.fonts.list()
            vm.controller.onWebContentTerminated = {
                vm.retryOpen(life: life)
            }
            vm.bootstrap(life: life)
        }
        .onChange(of: vm.showingSettings) { _, open in
            if open {
                customFonts = life.books.fonts.list()
                customFontError = nil
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: .shuxiWillTerminateFlushReaders)) { _ in
            vm.reportCurrent(life: life, force: true)
        }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didResignActiveNotification)) { _ in
            vm.pauseReadingClock(life: life)
        }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            vm.resumeReadingClock()
        }
        .onReceive(NSWorkspace.shared.notificationCenter.publisher(for: NSWorkspace.willSleepNotification)) { _ in
            vm.pauseReadingClock(life: life)
        }
        .onReceive(NSWorkspace.shared.notificationCenter.publisher(for: NSWorkspace.didWakeNotification)) { _ in
            vm.resumeReadingClock()
        }
        .onChange(of: vm.bridgeReady) { _, ready in
            if ready { vm.bridgeBecameReady(life: life) }
        }
        .onChange(of: vm.opened) { _, opened in
            if opened, !vm.searchActive, vm.editingHighlight == nil {
                vm.focusReader()
            }
            if opened, let ch = vm.currentChapterIndex {
                vm.loadChapterEnhancement(chapter: ch, life: life)
            }
            if opened, life.books.ttsPlayer.isPlayingBook(vm.book.id) {
                syncEPUBToActiveTTS()
            }
        }
        .onChange(of: life.books.ttsPlayer.activeChapterIndex) { _, _ in
            syncEPUBToActiveTTS()
        }
        .onChange(of: life.books.ttsPlayer.isDramaStagePresented) { _, presented in
            if !presented { syncEPUBToActiveTTS() }
        }
        .onChange(of: life.books.ttsPlayer.currentSentenceIndex) { _, _ in
            let tts = life.books.ttsPlayer
            guard vm.opened, tts.isPlayingBook(vm.book.id), !tts.isDramaStagePresented else { return }
            if vm.currentChapterIndex != tts.activeChapterIndex {
                syncEPUBToActiveTTS()
            } else if let sent = tts.currentSentence {
                vm.controller.highlightTtsSentence(sent.id, scroll: true)
            }
        }
        .onChange(of: life.books.ttsPlayer.isActive) { _, active in
            if !active && vm.opened { vm.controller.clearTtsHighlight() }
        }
        .onChange(of: vm.currentChapterIndex) { _, ch in
            if let ch, vm.opened {
                vm.loadChapterEnhancement(chapter: ch, life: life)
            }
        }
        .onChange(of: life.books.pendingJump?.cfi) { _, _ in
            guard vm.opened, let cfi = life.consumePendingJump(for: vm.book.id), !cfi.isEmpty else { return }
            vm.hasUserNavigated = true
            vm.controller.goTo(cfi)
        }
        .onChange(of: vm.searchActive) { _, active in
            if active {
                searchFieldFocused = true
            } else if vm.opened, vm.editingHighlight == nil {
                vm.focusReader()
            }
        }
        .onChange(of: vm.lookupContext) { _, context in
            if context != nil { vm.lookupSelectionOrWord(life: life) }
        }
        .task(id: vm.searchText) {
            guard vm.searchActive else { return }
            try? await Task.sleep(for: .milliseconds(280))
            if !Task.isCancelled { vm.performSearch() }
        }
        .sheet(item: $vm.editingHighlight) { highlight in
            MacHighlightEditor(highlight: highlight) { note, color in
                vm.saveHighlight(highlight, note: note, color: color, life: life)
            } onDelete: {
                vm.deleteHighlight(highlight, life: life)
            }
        }
        .sheet(item: $vm.coReadingQuestion) { question in
            MacCoReadingSheet(question: question)
        }
        .sheet(item: $vm.explainTarget) { target in
            MacPassageExplainSheet(
                target: target,
                spoilerMode: vm.spoilerMode,
                onHighlight: {
                    if vm.selection != nil {
                        vm.addSelection(color: "amber", withNote: false, life: life)
                    } else if !vm.currentCFI.isEmpty {
                        Task {
                            do {
                                let h = try await life.addBookHighlight(
                                    bookId: target.bookId,
                                    cfi: vm.currentCFI,
                                    quote: target.quote,
                                    chapterTitle: target.chapterTitle,
                                    color: "amber"
                                )
                                vm.highlights.removeAll { $0.id == h.id }
                                vm.highlights.insert(h, at: 0)
                                vm.controller.addHighlight(h)
                                vm.showTransientNotice("已收入划线")
                            } catch {
                                vm.showTransientNotice("收入划线失败：\(error.localizedDescription)")
                            }
                        }
                    }
                },
                onAskXiaoxia: { prefill in
                    vm.coReadingQuestion = MacReadingQuestion(
                        bookId: target.bookId,
                        bookTitle: target.bookTitle,
                        chapter: target.chapterTitle,
                        quote: target.quote,
                        initialPrefill: prefill
                    )
                }
            )
        }
        .onDisappear {
            vm.finish(life: life)
        }
    }

    private func syncEPUBToActiveTTS() {
        let tts = life.books.ttsPlayer
        guard vm.opened, tts.isPlayingBook(vm.book.id), !tts.isDramaStagePresented else { return }
        let targetChapter = tts.activeChapterIndex
        Task {
            if vm.currentChapterIndex != targetChapter {
                let moved = await vm.controller.goToChapterIndex(targetChapter)
                if moved {
                    vm.currentChapterIndex = targetChapter
                }
            }
            _ = await vm.controller.loadChapterSentencesForTTS()
            guard vm.opened, tts.isPlayingBook(vm.book.id), tts.activeChapterIndex == targetChapter else { return }
            if let sent = tts.currentSentence {
                vm.controller.highlightTtsSentence(sent.id, scroll: true)
            }
        }
    }

    /// 开书远端刷新发现新位置，或后台补传被服务端判为冲突，统一驱动同一条顶部横幅。
    private var activeRemoteConflict: BookReadingState? {
        if let conflict = life.books.pendingConflict, conflict.bookId == vm.book.id {
            return conflict.remote
        }
        return vm.remoteCandidate
    }

    /// 隐藏快捷键入口：保证字号增减重置、书签与跳转返回在任何焦点下都响应。
    private var keyboardShortcutHooks: some View {
        Group {
            Button("") { vm.setFont(BookPrefs.fontStep, life: life) }
                .keyboardShortcut("+", modifiers: [.command])
            Button("") { vm.setFont(BookPrefs.fontStep, life: life) }
                .keyboardShortcut("=", modifiers: [.command])
            Button("") { vm.setFont(-BookPrefs.fontStep, life: life) }
                .keyboardShortcut("-", modifiers: [.command])
            Button("") { vm.resetFont(life: life) }
                .keyboardShortcut("0", modifiers: [.command])
            Button("") { vm.toggleBookmark(life: life) }
                .keyboardShortcut("d", modifiers: [.command])
            Button("") { vm.goBack() }
                .keyboardShortcut("[", modifiers: [.command])
            Button("") { vm.stepSearchHit(delta: 1, life: life) }
                .keyboardShortcut("g", modifiers: [.command])
            Button("") { vm.stepSearchHit(delta: -1, life: life) }
                .keyboardShortcut("g", modifiers: [.command, .shift])
            Button("") { _ = vm.dismissTopOverlay() }
                .keyboardShortcut(.escape, modifiers: [])
        }
        .labelsHidden()
        .opacity(0)
        .frame(width: 0, height: 0)
        .allowsHitTesting(false)
    }

    @ToolbarContentBuilder
    private var readerToolbar: some ToolbarContent {
        ToolbarItemGroup(placement: .navigation) {
            Button {
                vm.finish(life: life)
                life.books.activeReader = nil
            } label: {
                Label("书架", systemImage: "chevron.left")
            }
            .help("回到书架")

            if vm.canGoBack {
                Button {
                    vm.goBack()
                } label: {
                    Label("返回原处", systemImage: "arrow.uturn.backward")
                }
                .help("返回跳转前的位置 (⌘[)")
            }
        }
        ToolbarItemGroup(placement: .primaryAction) {
            let dimmed: Double = vm.chrome ? 1.0 : 0.22
            Button {
                withAnimation(.easeOut(duration: 0.16)) {
                    let open = !(vm.showingTOC || vm.showingBookmarks)
                    vm.showingTOC = open
                    vm.showingBookmarks = false
                }
            } label: {
                Label("目录与笔记", systemImage: "sidebar.left")
            }
            .opacity(dimmed)
            .help("展开目录、书签与划线")

            Button {
                vm.searchActive.toggle()
                if !vm.searchActive { vm.stopSearch() }
            } label: {
                Label("搜索", systemImage: "magnifyingglass")
            }
            .opacity(dimmed)
            .keyboardShortcut("f", modifiers: [.command])

            Button {
                vm.toggleBookmark(life: life)
            } label: {
                Label("标记本页", systemImage: vm.bookmarkLocation.ids.isEmpty ? "bookmark" : "bookmark.fill")
                    .foregroundStyle(vm.bookmarkLocation.ids.isEmpty ? MacShuxiTheme.label : MacShuxiTheme.accentAdaptive)
            }
            .opacity(vm.bookmarkLocation.ids.isEmpty ? dimmed : 1.0)
            .disabled(vm.bookmarkLocation.cfi.isEmpty)
            .help("添加或取消本页书签 (⌘D)")

            Button {
                vm.startListening(life: life)
            } label: {
                let active = life.books.ttsPlayer.isPlayingBook(vm.book.id) && life.books.ttsPlayer.isPlaying
                Label(active ? "暂停听读" : "听读", systemImage: active ? "pause.circle" : "headphones")
            }
            .opacity(dimmed)
            .disabled(!vm.opened)
            .help("原生听读当前章节（跨章自动续播）")

            if life.books.ttsPlayer.isPlayingBook(vm.book.id) {
                Button {
                    withAnimation(.easeOut(duration: 0.2)) {
                        life.books.ttsPlayer.presentDramaStage()
                    }
                } label: {
                    Label("台本", systemImage: "waveform")
                }
                .opacity(dimmed)
                .help("展开全屏广播剧台本舞台（⌘⇧L）")
            }

            Button {
                vm.askXiaoxia(quote: vm.selection?.quote ?? "")
            } label: {
                Label("问小夏", systemImage: "bubble.left.and.text.bubble.right")
            }
            .opacity(dimmed)
            .disabled(!vm.opened || life.client == nil || vm.book.id <= 0)
            .help("在已读防剧透范围内与小夏共读")

            Button {
                vm.showingSettings.toggle()
            } label: {
                Label("阅读设置", systemImage: "textformat.size")
            }
            .opacity(vm.showingSettings ? 1.0 : dimmed)
            .popover(isPresented: $vm.showingSettings, arrowEdge: .bottom) {
                settingsPopover
            }
        }
    }

    private var settingsPopover: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                // 1) 四张可视化纸色预览卡
                HStack(spacing: 8) {
                    ForEach(BookPrefs.Theme.allCases, id: \.self) { t in
                        paperThemeSwatchCard(t)
                    }
                }

                Rectangle().fill(MacShuxiTheme.hairline).frame(height: 0.5)

                // 2) 字号步进
                HStack(spacing: 8) {
                    Button { vm.setFont(-BookPrefs.fontStep, life: life) } label: {
                        Text("A−")
                            .font(.system(size: 13.5, weight: .medium, design: .serif))
                            .frame(maxWidth: .infinity)
                            .frame(height: 30)
                            .background(MacShuxiTheme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 8, style: .continuous))
                    }
                    .buttonStyle(.plain)
                    .disabled(vm.prefs.font <= BookPrefs.fontRange.lowerBound)

                    Button { vm.resetFont(life: life) } label: {
                        Text("\(vm.prefs.font)%")
                            .font(.system(size: 12, weight: .semibold, design: .monospaced))
                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                            .frame(width: 54, height: 30)
                    }
                    .buttonStyle(.plain)
                    .help("点击重置为 100% (⌘0)")

                    Button { vm.setFont(BookPrefs.fontStep, life: life) } label: {
                        Text("A+")
                            .font(.system(size: 15.5, weight: .medium, design: .serif))
                            .frame(maxWidth: .infinity)
                            .frame(height: 30)
                            .background(MacShuxiTheme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 8, style: .continuous))
                    }
                    .buttonStyle(.plain)
                    .disabled(vm.prefs.font >= BookPrefs.fontRange.upperBound)
                }

                // 3) 常用字体 + 自选字体
                settingRow(title: "字体") {
                    Picker("", selection: Binding(
                        get: { vm.prefs.face },
                        set: { vm.setFace($0, life: life) }
                    )) {
                        Text("原书").tag(BookPrefs.Face.book)
                        Text("明朝").tag(BookPrefs.Face.mincho)
                        Text("黑体").tag(BookPrefs.Face.gothic)
                    }
                    .pickerStyle(.segmented)
                    .labelsHidden()
                    .frame(width: 184)
                }

                settingRow(title: "自选字体") {
                    HStack(spacing: 6) {
                        Menu {
                            Button {
                                vm.setCustomFont("", life: life)
                            } label: {
                                Label("跟随上方字形", systemImage: vm.prefs.customFont.isEmpty ? "checkmark" : "")
                            }
                            if !customFonts.isEmpty {
                                Divider()
                                ForEach(customFonts) { font in
                                    Button {
                                        vm.setCustomFont(font.fileName, life: life)
                                    } label: {
                                        Label(font.displayName, systemImage: vm.prefs.customFont == font.fileName ? "checkmark" : "")
                                    }
                                }
                                if let current = customFonts.first(where: { $0.fileName == vm.prefs.customFont }) {
                                    Divider()
                                    Button("移除「\(current.displayName)」", role: .destructive) {
                                        deleteCustomFont(current)
                                    }
                                }
                            }
                            Divider()
                            Button("导入字体文件…") {
                                importCustomFontPanel()
                            }
                        } label: {
                            HStack(spacing: 4) {
                                Text(vm.prefs.customFont.isEmpty
                                     ? (customFonts.isEmpty ? "导入字体…" : "系统预设")
                                     : (vm.prefs.customFont as NSString).deletingPathExtension)
                                    .font(.system(size: 11.5, weight: .medium))
                                    .lineLimit(1)
                                Spacer(minLength: 2)
                                Image(systemName: "chevron.up.chevron.down")
                                    .font(.system(size: 9.5))
                                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                            }
                            .padding(.horizontal, 9)
                            .frame(width: 184, height: 26)
                            .background(MacShuxiTheme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 7, style: .continuous))
                        }
                        .menuStyle(.borderlessButton)
                    }
                }

                if let customFontError, !customFontError.isEmpty {
                    Text(customFontError)
                        .font(.system(size: 11))
                        .foregroundStyle(MacShuxiTheme.rose)
                }

                // 4) 翻页 / 滚动切换
                settingRow(title: "翻阅方式") {
                    Picker("", selection: Binding(
                        get: { vm.prefs.flow },
                        set: { vm.setFlow($0, life: life) }
                    )) {
                        Text("翻页").tag(BookPrefs.Flow.paginated)
                        Text("滚动").tag(BookPrefs.Flow.scrolled)
                    }
                    .pickerStyle(.segmented)
                    .labelsHidden()
                    .frame(width: 184)
                }

                // 5) 仅日文书显示振假名 / 注音样式 / 生词提示
                if vm.isJapaneseBook {
                    Rectangle().fill(MacShuxiTheme.hairline).frame(height: 0.5)

                    settingRow(title: "振假名") {
                        Picker("", selection: Binding(
                            get: { vm.prefs.furiganaMode },
                            set: { vm.setFuriganaMode($0, life: life) }
                        )) {
                            Text("按需").tag(BookPrefs.FuriganaMode.smart)
                            Text("全部").tag(BookPrefs.FuriganaMode.all)
                            Text("关闭").tag(BookPrefs.FuriganaMode.off)
                        }
                        .pickerStyle(.segmented)
                        .labelsHidden()
                        .frame(width: 184)
                    }

                    if vm.prefs.furiganaMode != .off {
                        settingRow(title: "注音样式") {
                            Picker("", selection: Binding(
                                get: { vm.prefs.furiganaStyle },
                                set: { vm.setFuriganaStyle($0, life: life) }
                            )) {
                                Text("融入正文").tag(BookPrefs.FuriganaStyle.blend)
                                Text("轻淡").tag(BookPrefs.FuriganaStyle.subtle)
                            }
                            .pickerStyle(.segmented)
                            .labelsHidden()
                            .frame(width: 184)
                        }
                    }

                    settingRow(title: "生词提示") {
                        Picker("", selection: Binding(
                            get: { vm.prefs.aidMode },
                            set: { vm.setAidMode($0, life: life) }
                        )) {
                            Text("开启").tag(BookPrefs.AidMode.adaptive)
                            Text("关闭").tag(BookPrefs.AidMode.off)
                        }
                        .pickerStyle(.segmented)
                        .labelsHidden()
                        .frame(width: 184)
                    }
                }

                Rectangle().fill(MacShuxiTheme.hairline).frame(height: 0.5)

                // 6) 排版微调折叠区（行距、字距、段距、版心、栏数、横竖排、翻页方向）
                DisclosureGroup(isExpanded: $showTypographyFineTune) {
                    VStack(alignment: .leading, spacing: 11) {
                        settingRow(title: "行距") {
                            Picker("", selection: Binding(
                                get: { vm.prefs.lineHeight },
                                set: { vm.setLineHeight($0, life: life) }
                            )) {
                                Text("紧").tag(1.5)
                                Text("适中").tag(1.75)
                                Text("松").tag(2.0)
                            }
                            .pickerStyle(.segmented)
                            .labelsHidden()
                            .frame(width: 184)
                        }

                        settingRow(title: "字距") {
                            Picker("", selection: Binding(
                                get: { vm.prefs.letterSpacing },
                                set: { vm.setLetterSpacing($0, life: life) }
                            )) {
                                Text("紧").tag(BookPrefs.SpacingScale.tight)
                                Text("标准").tag(BookPrefs.SpacingScale.normal)
                                Text("宽").tag(BookPrefs.SpacingScale.wide)
                            }
                            .pickerStyle(.segmented)
                            .labelsHidden()
                            .frame(width: 184)
                        }

                        settingRow(title: "段距") {
                            Picker("", selection: Binding(
                                get: { vm.prefs.paraSpacing },
                                set: { vm.setParaSpacing($0, life: life) }
                            )) {
                                Text("紧").tag(BookPrefs.SpacingScale.tight)
                                Text("标准").tag(BookPrefs.SpacingScale.normal)
                                Text("宽").tag(BookPrefs.SpacingScale.wide)
                            }
                            .pickerStyle(.segmented)
                            .labelsHidden()
                            .frame(width: 184)
                        }

                        settingRow(title: "版心") {
                            Picker("", selection: Binding(
                                get: { vm.prefs.margin },
                                set: { vm.setMargin($0, life: life) }
                            )) {
                                Text("宽").tag(BookPrefs.Margin.narrow)
                                Text("适中").tag(BookPrefs.Margin.medium)
                                Text("窄").tag(BookPrefs.Margin.wide)
                            }
                            .pickerStyle(.segmented)
                            .labelsHidden()
                            .frame(width: 184)
                        }

                        if vm.prefs.flow == .paginated && !vm.vertical {
                            settingRow(title: "栏数") {
                                Picker("", selection: Binding(
                                    get: { vm.twoColumn },
                                    set: { vm.setTwoColumn($0) }
                                )) {
                                    Text("单页").tag(false)
                                    Text("双页").tag(true)
                                }
                                .pickerStyle(.segmented)
                                .labelsHidden()
                                .frame(width: 184)
                            }
                        }

                        if vm.bookHasVertical || vm.vertical || vm.prefs.writingMode == .horizontal {
                            settingRow(title: "排版方向") {
                                Picker("", selection: Binding(
                                    get: { vm.prefs.writingMode },
                                    set: { vm.setWritingMode($0, life: life) }
                                )) {
                                    Text("按原书").tag(BookPrefs.WritingMode.auto)
                                    Text("强制横排").tag(BookPrefs.WritingMode.horizontal)
                                }
                                .pickerStyle(.segmented)
                                .labelsHidden()
                                .frame(width: 184)
                            }
                        }

                        if vm.prefs.flow == .paginated {
                            settingRow(title: "翻页方向") {
                                Picker("", selection: Binding(
                                    get: { vm.prefs.turnMode },
                                    set: { vm.setTurnMode($0, life: life) }
                                )) {
                                    Text("随书").tag(BookPrefs.TurnMode.book)
                                    Text("固定左开").tag(BookPrefs.TurnMode.ltr)
                                }
                                .pickerStyle(.segmented)
                                .labelsHidden()
                                .frame(width: 184)
                            }
                        }
                    }
                    .padding(.top, 10)
                } label: {
                    Text("排版微调")
                        .font(.system(size: 12.5, weight: .semibold))
                        .foregroundStyle(MacShuxiTheme.label)
                }
            }
            .padding(16)
        }
        .frame(width: 312)
        .frame(maxHeight: 520)
    }

    private func paperThemeSwatchCard(_ item: BookPrefs.Theme) -> some View {
        let selected = vm.prefs.theme == item
        let label: String
        switch item {
        case .auto: label = "自动"
        case .paper: label = "暖纸"
        case .sepia: label = "米黄"
        case .night: label = "暖黑"
        }
        return Button {
            vm.setTheme(item, life: life)
        } label: {
            VStack(spacing: 5) {
                ZStack {
                    if item == .auto {
                        HStack(spacing: 0) {
                            MacReaderPaperTheme.background(for: .paper, colorScheme: .light)
                            MacReaderPaperTheme.background(for: .night, colorScheme: .dark)
                        }
                        HStack(spacing: 0) {
                            Text("A")
                                .font(.system(size: 15, weight: .medium, design: .serif))
                                .foregroundStyle(Color(red: 0x23 / 255, green: 0x20 / 255, blue: 0x1C / 255))
                                .frame(maxWidth: .infinity)
                            Text("a")
                                .font(.system(size: 15, weight: .medium, design: .serif))
                                .foregroundStyle(Color(red: 0xD8 / 255, green: 0xD3 / 255, blue: 0xC8 / 255))
                                .frame(maxWidth: .infinity)
                        }
                    } else {
                        MacReaderPaperTheme.background(for: item, colorScheme: item == .night ? .dark : .light)
                        Text("Aa")
                            .font(.system(size: 15, weight: .medium, design: .serif))
                            .foregroundStyle(
                                item == .night
                                    ? Color(red: 0xD8 / 255, green: 0xD3 / 255, blue: 0xC8 / 255)
                                    : (item == .sepia ? Color(red: 0x3B / 255, green: 0x31 / 255, blue: 0x24 / 255) : Color(red: 0x23 / 255, green: 0x20 / 255, blue: 0x1C / 255))
                            )
                    }
                }
                .frame(height: 40)
                .clipShape(RoundedRectangle(cornerRadius: 9, style: .continuous))
                .overlay {
                    RoundedRectangle(cornerRadius: 9, style: .continuous)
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

    private func importCustomFontPanel() {
        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = false
        panel.prompt = "导入字体"
        panel.message = "选择 .ttf / .otf / .woff2 字体文件导入到当前箱庭账号书库"
        panel.allowedContentTypes = [
            .font,
            UTType(filenameExtension: "ttf"),
            UTType(filenameExtension: "otf"),
            UTType(filenameExtension: "woff2"),
            UTType(filenameExtension: "woff"),
        ].compactMap { $0 }
        guard panel.runModal() == .OK, let url = panel.url else { return }
        do {
            let imported = try life.books.fonts.importFont(from: url)
            customFontError = nil
            customFonts = life.books.fonts.list()
            vm.setCustomFont(imported.fileName, life: life)
            vm.showTransientNotice("已导入并应用字体「\(imported.displayName)」")
        } catch {
            customFontError = error.localizedDescription
            vm.showTransientNotice("字体导入失败：\(error.localizedDescription)")
        }
    }

    private func deleteCustomFont(_ font: BookCustomFont) {
        let removed = life.books.fonts.deleteFont(named: font.fileName)
        guard removed else {
            customFontError = "未能删除字体「\(font.displayName)」"
            return
        }
        customFontError = nil
        customFonts = life.books.fonts.list()
        if vm.prefs.customFont == font.fileName {
            vm.setCustomFont("", life: life)
        }
        vm.showTransientNotice("已删除自定义字体「\(font.displayName)」")
    }

    private func settingRow<Content: View>(title: String, @ViewBuilder content: () -> Content) -> some View {
        HStack {
            Text(title)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(MacShuxiTheme.labelSecondary)
            Spacer()
            content()
        }
    }

    private func failureOverlay(_ failure: String) -> some View {
        VStack(spacing: 16) {
            Image(systemName: "exclamationmark.triangle")
                .font(.system(size: 34, weight: .light))
                .foregroundStyle(MacShuxiTheme.accentAdaptive)
            Text("这本书暂时打不开")
                .font(.system(size: 18, weight: .semibold))
                .foregroundStyle(MacShuxiTheme.label)
            Text(failure)
                .font(.system(size: 13))
                .foregroundStyle(MacShuxiTheme.labelSecondary)
                .multilineTextAlignment(.center)
                .frame(maxWidth: 420)
            HStack(spacing: 10) {
                Button("重试") {
                    vm.retryOpen(life: life)
                }
                if vm.book.id > 0, life.client != nil {
                    Button("重新下载") {
                        vm.redownloadBook(life: life)
                    }
                }
                Button("回书架") {
                    vm.finish(life: life)
                    life.books.activeReader = nil
                }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(MacShuxiTheme.canvas)
    }

    private func remoteBanner(_ remote: BookReadingState, maxWidth: CGFloat) -> some View {
        HStack(spacing: 12) {
            Image(systemName: "arrow.triangle.2.circlepath")
                .foregroundStyle(MacShuxiTheme.accentAdaptive)
            VStack(alignment: .leading, spacing: 2) {
                Text("另一台设备读到了更后面")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(MacShuxiTheme.label)
                Text(remote.chapterTitle.isEmpty ? "要跳到那边的位置吗？" : "要跳到「\(remote.chapterTitle)」吗？")
                    .font(.system(size: 12))
                    .foregroundStyle(MacShuxiTheme.labelSecondary)
            }
            Spacer()
            Button("留在这里") { vm.stayHere(life: life) }
            Button {
                vm.jumpToRemote(life: life)
            } label: {
                Text("跳过去")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(MacShuxiTheme.primaryButtonFg)
                    .padding(.horizontal, 12)
                    .frame(height: 26)
                    .background(MacShuxiTheme.primaryButtonBg, in: Capsule())
            }
            .buttonStyle(MacShuxiPressStyle())
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .frame(maxWidth: maxWidth)
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .padding(.horizontal, 24)
    }

    private var bottomStatus: some View {
        let shownFraction = scrubbing ? scrubFraction : vm.currentFraction
        let pctText = "\(Int((min(max(shownFraction, 0), 1) * 100).rounded()))%"
        let chapTitle = scrubbing ? vm.previewChapterTitle(for: scrubFraction) : vm.currentChapterTitle
        let isRTL = vm.prefs.turnMode == .book && vm.vertical && vm.prefs.writingMode != .horizontal

        return VStack(spacing: 6) {
            if scrubbing && !chapTitle.isEmpty {
                Text("\(chapTitle) · \(pctText)")
                    .font(.system(size: 11.5, weight: .medium).monospacedDigit())
                    .foregroundStyle(MacShuxiTheme.label)
                    .lineLimit(1)
                    .padding(.horizontal, 12)
                    .padding(.vertical, 5)
                    .background(.regularMaterial, in: Capsule())
                    .transition(.opacity)
            }

            HStack(spacing: 12) {
                Text(pctText)
                    .font(.system(size: 11.5, weight: .semibold, design: .monospaced))
                    .foregroundStyle(MacShuxiTheme.label)
                    .frame(minWidth: 34, alignment: .leading)

                MacSlimScrubber(
                    value: Binding(
                        get: { scrubbing ? scrubFraction : vm.currentFraction },
                        set: { scrubFraction = $0 }
                    ),
                    range: 0...1,
                    isRTL: isRTL,
                    trackColor: MacShuxiTheme.hairline,
                    fillColor: MacShuxiTheme.accentAdaptive,
                    onEditingChanged: { editing in
                        if editing {
                            scrubFraction = vm.currentFraction
                            scrubbing = true
                        } else {
                            scrubbing = false
                            vm.scrubToFraction(scrubFraction, life: life)
                        }
                    }
                )
                .frame(minWidth: 160, maxWidth: 300)

                if !vm.currentChapterTitle.isEmpty {
                    Text(vm.currentChapterTitle)
                        .font(.system(size: 11))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                        .lineLimit(1)
                        .frame(maxWidth: 180, alignment: .trailing)
                } else if !vm.pageLabel.isEmpty {
                    Text(vm.pageLabel)
                        .font(.system(size: 11, design: .monospaced))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                }
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 6)
            .background(.regularMaterial, in: Capsule())
            .shadow(color: .black.opacity(0.10), radius: 10, x: 0, y: 3)
        }
    }

    private func selectionCard(_ sel: ReaderSelection, width: CGFloat) -> some View {
        VStack(spacing: 0) {
            HStack(spacing: 14) {
                ForEach(BookHighlight.colors, id: \.self) { color in
                    Button {
                        vm.addSelection(color: color, withNote: false, life: life)
                    } label: {
                        Circle()
                            .fill(MacShuxiTheme.highlight(color))
                            .frame(width: 19, height: 19)
                            .overlay(Circle().strokeBorder(Color.black.opacity(0.12), lineWidth: 0.6))
                    }
                    .buttonStyle(MacShuxiPressStyle(scale: 0.9))
                    .help("划线")
                }
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 9)

            Rectangle().fill(MacShuxiTheme.hairline).frame(height: 0.5)

            HStack(spacing: 4) {
                selectionBarButton("查词") { vm.lookupSelectionOrWord(life: life) }
                selectionBarButton("想法") { vm.addSelection(color: "amber", withNote: true, life: life) }
                if life.client != nil, vm.book.id > 0 {
                    selectionBarButton("精解") { vm.openExplainForSelection() }
                }
                selectionBarButton("复制") {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(sel.quote, forType: .string)
                    vm.controller.deselect()
                    vm.selection = nil
                    vm.showTransientNotice("已复制到剪贴板")
                }
                if life.client != nil, vm.book.id > 0 {
                    selectionBarButton("问小夏") { vm.askXiaoxia(quote: sel.quote) }
                }
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 6)
        }
        .fixedSize()
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 14, style: .continuous).strokeBorder(MacShuxiTheme.hairline, lineWidth: 0.5))
        .shadow(color: .black.opacity(0.18), radius: 18, x: 0, y: 8)
    }

    private func selectionBarButton(_ title: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(MacShuxiTheme.label)
                .padding(.horizontal, 9)
                .frame(height: 26)
                .contentShape(Rectangle())
        }
        .buttonStyle(MacShuxiPressStyle())
    }

    private func lookupCard(width: CGFloat) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .top) {
                if vm.lookupLoading {
                    HStack(spacing: 8) {
                        ProgressView().controlSize(.small)
                        Text("正在查「\(vm.lookupQuerySurface)」…")
                            .font(.system(size: 13))
                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                    }
                } else if let entry = vm.lookupEntry {
                    VStack(alignment: .leading, spacing: 5) {
                        HStack(alignment: .firstTextBaseline, spacing: 8) {
                            Text(entry.surface)
                                .font(.system(size: 18, weight: .semibold, design: .serif))
                            if !entry.reading.isEmpty, entry.reading != entry.surface {
                                Text(entry.reading)
                                    .font(.system(size: 12))
                                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                            }
                            if !vm.lookupSourceLabel.isEmpty {
                                Text(vm.lookupSourceLabel)
                                    .font(.system(size: 10, weight: .medium))
                                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                                    .padding(.horizontal, 6)
                                    .padding(.vertical, 2)
                                    .background(MacShuxiTheme.elevated, in: Capsule())
                            }
                        }
                        if !entry.l1WithoutReadingPrefix.isEmpty {
                            Text(entry.l1WithoutReadingPrefix)
                                .font(.system(size: 13, weight: .medium))
                        }
                        if !entry.l2.isEmpty {
                            Text(entry.l2)
                                .font(.system(size: 12))
                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        if !entry.senses.isEmpty {
                            Text(entry.senses.prefix(3).joined(separator: "；"))
                                .font(.system(size: 12))
                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        if let sysDef = vm.systemDictionaryDefinition {
                            Divider().padding(.vertical, 2)
                            VStack(alignment: .leading, spacing: 3) {
                                Text("macOS 系统词典")
                                    .font(.system(size: 10.5, weight: .semibold))
                                    .foregroundStyle(MacShuxiTheme.labelTertiary)
                                Text(String(sysDef.prefix(220)))
                                    .font(.system(size: 11.5))
                                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                                    .lineLimit(4)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                        }
                    }
                } else if let sysDef = vm.systemDictionaryDefinition {
                    VStack(alignment: .leading, spacing: 6) {
                        HStack(alignment: .firstTextBaseline, spacing: 8) {
                            Text(vm.lookupQuerySurface)
                                .font(.system(size: 17, weight: .semibold, design: .serif))
                            Text("系统词典")
                                .font(.system(size: 10, weight: .medium))
                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                                .padding(.horizontal, 6)
                                .padding(.vertical, 2)
                                .background(MacShuxiTheme.surfaceSubtle, in: Capsule())
                        }
                        ScrollView {
                            Text(String(sysDef.prefix(480)))
                                .font(.system(size: 12))
                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        .frame(maxHeight: 140)
                    }
                } else if let reason = vm.lookupUnavailableReason {
                    VStack(alignment: .leading, spacing: 8) {
                        if !vm.lookupQuerySurface.isEmpty {
                            Text(vm.lookupQuerySurface)
                                .font(.system(size: 16, weight: .semibold, design: .serif))
                        }
                        Text(reason)
                            .font(.system(size: 12))
                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                            .fixedSize(horizontal: false, vertical: true)
                        if !dictManager.isInstalled, let client = life.client {
                            if dictManager.downloading {
                                ProgressView(value: dictManager.progress)
                            } else {
                                Button("下载离线词典") {
                                    Task { await dictManager.download(client: client) }
                                }
                                .controlSize(.small)
                            }
                        }
                    }
                }
                Spacer(minLength: 8)
                Button {
                    vm.dismissLookup()
                } label: {
                    Image(systemName: "xmark")
                }
                .buttonStyle(.plain)
            }

            if !vm.lookupLoading && (!vm.lookupQuerySurface.isEmpty || vm.lookupEntry != nil) {
                let surface = vm.lookupEntry?.surface.isEmpty == false ? vm.lookupEntry!.surface : vm.lookupQuerySurface
                HStack(spacing: 8) {
                    if surface.unicodeScalars.contains(where: { (0x4E00...0x9FFF).contains($0.value) }) {
                        Button("读音我会") {
                            vm.markLookupWordKnown(life: life)
                        }
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(MacShuxiTheme.accentAdaptive)
                        .padding(.horizontal, 9)
                        .padding(.vertical, 4)
                        .background(MacShuxiTheme.accentAdaptive.opacity(0.14), in: Capsule())
                        .buttonStyle(.plain)
                    }
                    Button("复制") {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(surface, forType: .string)
                        vm.showTransientNotice("已复制「\(surface)」")
                    }
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                    .padding(.horizontal, 9)
                    .padding(.vertical, 4)
                    .background(MacShuxiTheme.surfaceSubtle, in: Capsule())
                    .buttonStyle(.plain)

                    if life.client != nil, vm.book.id > 0 {
                        Button("问小夏") {
                            let q = vm.lookupContext?.sentence.isEmpty == false ? vm.lookupContext!.sentence : surface
                            vm.dismissLookup()
                            vm.askXiaoxia(quote: q)
                        }
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                        .padding(.horizontal, 9)
                        .padding(.vertical, 4)
                        .background(MacShuxiTheme.surfaceSubtle, in: Capsule())
                        .buttonStyle(.plain)
                    }
                    Spacer()
                }
            }
        }
        .padding(14)
        .frame(width: width)
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .shadow(color: .black.opacity(0.16), radius: 16, x: 0, y: 7)
    }

    private func anchoredOverlayPoint(rect: CGRect?, cardSize: CGSize, viewport: CGSize, preferAbove: Bool) -> CGPoint {
        let pad: CGFloat = 18
        let halfW = cardSize.width / 2
        let halfH = cardSize.height / 2
        guard let r = rect, r.width > 0 || r.height > 0 else {
            let fallbackX = viewport.width - halfW - pad
            let fallbackY = preferAbove ? (viewport.height - halfH - 72) : (halfH + pad)
            return CGPoint(
                x: min(max(fallbackX, halfW + pad), max(halfW + pad, viewport.width - halfW - pad)),
                y: min(max(fallbackY, halfH + pad), max(halfH + pad, viewport.height - halfH - pad))
            )
        }
        let targetX = min(max(r.midX, halfW + pad), max(halfW + pad, viewport.width - halfW - pad))
        let aboveY = r.minY - halfH - 14
        let belowY = r.maxY + halfH + 14
        let chosenY: CGFloat
        if preferAbove {
            chosenY = aboveY >= halfH + pad ? aboveY : belowY
        } else {
            chosenY = belowY <= viewport.height - halfH - pad ? belowY : aboveY
        }
        return CGPoint(
            x: targetX,
            y: min(max(chosenY, halfH + pad), max(halfH + pad, viewport.height - halfH - pad))
        )
    }

    private var sidePanel: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 10) {
                Picker("", selection: $inspectorTab) {
                    Text("目录").tag(0)
                    Text("书签").tag(1)
                    Text("划线").tag(2)
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                Spacer(minLength: 6)
                Button {
                    vm.showingTOC = false
                    vm.showingBookmarks = false
                } label: { Image(systemName: "xmark") }
                .buttonStyle(.plain)
            }
            .padding(14)
            Divider()
            List {
                if inspectorTab == 0 {
                    if vm.toc.isEmpty {
                        Text("这本书没有内嵌目录")
                            .font(.system(size: 12))
                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                            .padding(.vertical, 12)
                    } else {
                        ForEach(vm.toc) { entry in
                            let isCurrent = !vm.currentChapterTitle.isEmpty && entry.label == vm.currentChapterTitle
                            Button {
                                vm.goToTOC(entry, life: life)
                            } label: {
                                HStack(spacing: 6) {
                                    if isCurrent {
                                        Circle().fill(MacShuxiTheme.accentAdaptive).frame(width: 5, height: 5)
                                    }
                                    Text(entry.label)
                                        .font(.system(size: 13, weight: isCurrent ? .semibold : .regular))
                                        .foregroundStyle(isCurrent ? MacShuxiTheme.accentAdaptive : MacShuxiTheme.label)
                                        .lineLimit(2)
                                }
                                .padding(.leading, CGFloat(entry.depth) * 14)
                            }
                            .buttonStyle(.plain)
                        }
                    }
                } else if inspectorTab == 1 {
                    if vm.bookmarks.isEmpty {
                        Text("还没有书签，按 ⌘D 可随时标记当前页")
                            .font(.system(size: 12))
                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                            .padding(.vertical, 12)
                    } else {
                        ForEach(vm.bookmarks) { mark in
                            HStack(alignment: .top, spacing: 8) {
                                Button {
                                    vm.hasUserNavigated = true
                                    vm.controller.goTo(mark.cfi)
                                    vm.showingTOC = false
                                    vm.showingBookmarks = false
                                } label: {
                                    VStack(alignment: .leading, spacing: 4) {
                                        Text(mark.chapterTitle.isEmpty ? "书签" : mark.chapterTitle)
                                            .font(.system(size: 13, weight: .medium))
                                        if !mark.excerpt.isEmpty {
                                            Text(mark.excerpt)
                                                .font(.system(size: 12))
                                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                                                .lineLimit(2)
                                        }
                                    }
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                }
                                .buttonStyle(.plain)
                                Button {
                                    vm.deleteBookmark(mark, life: life)
                                } label: {
                                    Image(systemName: "trash")
                                        .font(.system(size: 11))
                                        .foregroundStyle(MacShuxiTheme.labelTertiary)
                                }
                                .buttonStyle(.plain)
                                .help("删除书签")
                            }
                        }
                    }
                } else {
                    if vm.highlights.isEmpty {
                        Text("选中正文即可划线并写想法")
                            .font(.system(size: 12))
                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                            .padding(.vertical, 12)
                    } else {
                        ForEach(vm.highlights) { hl in
                            Button {
                                vm.hasUserNavigated = true
                                vm.controller.goTo(hl.cfi)
                                vm.showingTOC = false
                                vm.showingBookmarks = false
                            } label: {
                                HStack(alignment: .top, spacing: 8) {
                                    RoundedRectangle(cornerRadius: 1.5)
                                        .fill(MacShuxiTheme.highlight(hl.color))
                                        .frame(width: 3)
                                    VStack(alignment: .leading, spacing: 3) {
                                        Text(hl.quote)
                                            .font(.system(size: 12.5, design: .serif))
                                            .lineLimit(3)
                                        if !hl.note.isEmpty {
                                            Text(hl.note)
                                                .font(.system(size: 11.5))
                                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                                                .lineLimit(2)
                                        }
                                    }
                                }
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
            }
            .listStyle(.sidebar)
        }
    }

    private func searchPanel(width: CGFloat) -> some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                Image(systemName: "magnifyingglass")
                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                TextField("搜索正文", text: $vm.searchText)
                    .textFieldStyle(.plain)
                    .font(.system(size: 14))
                    .focused($searchFieldFocused)
                    .onSubmit { vm.stepSearchHit(delta: 1, life: life) }
                if vm.searching {
                    ProgressView().controlSize(.small)
                } else if !vm.searchHits.isEmpty {
                    let cur = (vm.activeSearchHitIndex ?? 0) + 1
                    Text("\(cur)/\(vm.searchHits.count)")
                        .font(.system(size: 11, design: .monospaced))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                    Button { vm.stepSearchHit(delta: -1, life: life) } label: {
                        Image(systemName: "chevron.up").font(.system(size: 11))
                    }
                    .buttonStyle(.plain)
                    .help("上一处 (⌘⇧G)")
                    Button { vm.stepSearchHit(delta: 1, life: life) } label: {
                        Image(systemName: "chevron.down").font(.system(size: 11))
                    }
                    .buttonStyle(.plain)
                    .help("下一处 (⌘G)")
                }
                Button {
                    vm.stopSearch()
                } label: { Image(systemName: "xmark") }
                .buttonStyle(.plain)
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 11)

            if !vm.searchHits.isEmpty {
                Divider()
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 0) {
                        ForEach(vm.searchHits) { hit in
                            Button {
                                vm.goToHit(hit, life: life)
                            } label: {
                                VStack(alignment: .leading, spacing: 4) {
                                    Text(hit.chapterTitle)
                                        .font(.system(size: 11, weight: .medium))
                                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                                    (Text(hit.excerpt.pre) + Text(hit.excerpt.match).bold().foregroundColor(MacShuxiTheme.accentAdaptive) + Text(hit.excerpt.post))
                                        .font(.system(size: 13))
                                        .foregroundStyle(MacShuxiTheme.label)
                                        .lineLimit(2)
                                }
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .padding(.horizontal, 14)
                                .padding(.vertical, 9)
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
                .frame(maxHeight: 280)
            } else if vm.searchDone, !vm.searchText.isEmpty {
                Text("没有找到")
                    .font(.system(size: 12))
                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                    .padding(12)
            }
        }
        .frame(width: width)
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 15, style: .continuous))
        .shadow(color: .black.opacity(0.18), radius: 18, x: 0, y: 8)
    }

    private func textModal(title: String, text: String, maxWidth: CGFloat, close: @escaping () -> Void) -> some View {
        ZStack {
            Color.black.opacity(0.18).ignoresSafeArea()
                .onTapGesture(perform: close)
            VStack(alignment: .leading, spacing: 12) {
                HStack {
                    Text(title).font(.system(size: 15, weight: .semibold))
                    Spacer()
                    Button(action: close) { Image(systemName: "xmark") }
                        .buttonStyle(.plain)
                }
                Text(text)
                    .font(.system(size: 14, design: .serif))
                    .fixedSize(horizontal: false, vertical: true)
            }
            .padding(18)
            .frame(width: maxWidth)
            .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        }
    }

    private func nextVolumeCapsule(_ nextBook: LibraryBook) -> some View {
        Button {
            vm.finish(life: life)
            life.books.activeReader = nextBook
        } label: {
            HStack(spacing: 8) {
                Text("本卷已近尾声 · 续读《\(nextBook.series?.displayLabel ?? nextBook.displayTitle)》")
                    .font(.system(size: 12.5, weight: .semibold))
                Image(systemName: "arrow.right")
                    .font(.system(size: 11.5, weight: .semibold))
            }
            .foregroundStyle(MacShuxiTheme.primaryButtonFg)
            .padding(.horizontal, 16)
            .frame(height: 34)
            .background(MacShuxiTheme.primaryButtonBg, in: Capsule())
            .shadow(color: .black.opacity(0.18), radius: 10, x: 0, y: 4)
        }
        .buttonStyle(MacShuxiPressStyle())
    }
}

/// 可缩放、可拖拽、可保存原图的插画灯箱。
private struct MacReaderImageLightbox: View {
    let dataURL: String
    let containerSize: CGSize
    let onClose: () -> Void
    var onNotice: ((String) -> Void)? = nil

    @State private var scale: CGFloat = 1.0
    @State private var offset: CGSize = .zero
    @State private var dragStart: CGSize = .zero

    private var decodedImage: NSImage? {
        guard let comma = dataURL.firstIndex(of: ",") else { return nil }
        let base64 = String(dataURL[dataURL.index(after: comma)...])
        guard let data = Data(base64Encoded: base64) else { return nil }
        return NSImage(data: data)
    }

    var body: some View {
        ZStack {
            Color.black.opacity(0.76)
                .ignoresSafeArea()
                .onTapGesture {
                    if scale > 1.01 {
                        withAnimation(.easeOut(duration: 0.16)) {
                            scale = 1.0
                            offset = .zero
                        }
                    } else {
                        onClose()
                    }
                }

            if let image = decodedImage {
                Image(nsImage: image)
                    .resizable()
                    .scaledToFit()
                    .frame(
                        maxWidth: max(320, containerSize.width - 96),
                        maxHeight: max(240, containerSize.height - 110)
                    )
                    .scaleEffect(scale)
                    .offset(offset)
                    .shadow(radius: 24)
                    .gesture(
                        MagnifyGesture()
                            .onChanged { val in
                                scale = min(3.5, max(0.75, val.magnification))
                            }
                    )
                    .gesture(
                        DragGesture()
                            .onChanged { val in
                                guard scale > 1.01 else { return }
                                offset = CGSize(
                                    width: dragStart.width + val.translation.width,
                                    height: dragStart.height + val.translation.height
                                )
                            }
                            .onEnded { _ in dragStart = offset }
                    )
                    .onTapGesture(count: 2) {
                        withAnimation(.easeOut(duration: 0.18)) {
                            if scale > 1.2 {
                                scale = 1.0
                                offset = .zero
                                dragStart = .zero
                            } else {
                                scale = 2.0
                            }
                        }
                    }
            }

            VStack {
                HStack(spacing: 10) {
                    Spacer()
                    lightboxButton("minus.magnifyingglass", help: "缩小") {
                        withAnimation(.easeOut(duration: 0.14)) {
                            scale = max(0.75, scale - 0.25)
                            if scale <= 1.0 { offset = .zero; dragStart = .zero }
                        }
                    }
                    Text("\(Int((scale * 100).rounded()))%")
                        .font(.system(size: 11.5, weight: .medium, design: .monospaced))
                        .foregroundStyle(.white.opacity(0.86))
                        .frame(minWidth: 44)
                    lightboxButton("plus.magnifyingglass", help: "放大") {
                        withAnimation(.easeOut(duration: 0.14)) {
                            scale = min(3.5, scale + 0.25)
                        }
                    }
                    if decodedImage != nil {
                        lightboxButton("square.and.arrow.down", help: "保存插画到本机…") {
                            saveImage()
                        }
                    }
                    lightboxButton("xmark", help: "关闭（Esc）", action: onClose)
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 8)
                .background(Color.black.opacity(0.55), in: Capsule())
                .padding(.top, 18)
                .padding(.trailing, 24)
                Spacer()
            }
        }
    }

    private func lightboxButton(_ icon: String, help: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: icon)
                .font(.system(size: 13, weight: .medium))
                .foregroundStyle(.white)
                .frame(width: 28, height: 28)
        }
        .buttonStyle(.plain)
        .help(help)
    }

    private func saveImage() {
        guard let comma = dataURL.firstIndex(of: ",") else { return }
        let base64 = String(dataURL[dataURL.index(after: comma)...])
        guard let data = Data(base64Encoded: base64) else { return }
        let panel = NSSavePanel()
        panel.allowedContentTypes = [.png, .jpeg]
        panel.nameFieldStringValue = "书箱插画.png"
        if panel.runModal() == .OK, let url = panel.url {
            do {
                try data.write(to: url, options: .atomic)
                onNotice?("已保存插画到 \(url.lastPathComponent)")
            } catch {
                onNotice?("保存插画失败：\(error.localizedDescription)")
            }
        }
    }
}

struct MacHighlightEditor: View {
    let highlight: BookHighlight
    let onSave: (String, String) -> Void
    let onDelete: () -> Void
    @State private var note: String
    @State private var color: String
    @Environment(\.dismiss) private var dismiss

    init(highlight: BookHighlight, onSave: @escaping (String, String) -> Void, onDelete: @escaping () -> Void) {
        self.highlight = highlight
        self.onSave = onSave
        self.onDelete = onDelete
        _note = State(initialValue: highlight.note)
        _color = State(initialValue: BookHighlight.normalizedColor(highlight.color))
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text("想法")
                .font(.system(size: 18, weight: .semibold))
            Text(highlight.quote)
                .font(.system(size: 13, design: .serif))
                .foregroundStyle(MacShuxiTheme.labelSecondary)
                .lineLimit(5)
            TextEditor(text: $note)
                .font(.system(size: 14))
                .frame(minHeight: 130)
                .scrollContentBackground(.hidden)
                .padding(8)
                .background(MacShuxiTheme.elevated, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
            HStack {
                ForEach(BookHighlight.colors, id: \.self) { name in
                    Button {
                        color = name
                    } label: {
                        Circle()
                            .fill(MacShuxiTheme.highlight(name))
                            .frame(width: 22, height: 22)
                            .overlay {
                                if color == name {
                                    Circle().strokeBorder(MacShuxiTheme.label, lineWidth: 1.5)
                                }
                            }
                    }
                    .buttonStyle(.plain)
                }
                Spacer()
                Button("删除", role: .destructive) {
                    onDelete()
                    dismiss()
                }
                .foregroundStyle(MacShuxiTheme.rose)
                Button("取消") { dismiss() }
                    .keyboardShortcut(.cancelAction)
                Button {
                    onSave(note, color)
                    dismiss()
                } label: {
                    Text("保存")
                        .font(.system(size: 12.5, weight: .semibold))
                        .foregroundStyle(MacShuxiTheme.primaryButtonFg)
                        .padding(.horizontal, 16)
                        .frame(height: 28)
                        .background(MacShuxiTheme.primaryButtonBg, in: Capsule())
                }
                .buttonStyle(MacShuxiPressStyle())
                .keyboardShortcut(.defaultAction)
            }
        }
        .padding(22)
        .frame(width: 470)
        .background(MacShuxiTheme.canvas)
    }
}
