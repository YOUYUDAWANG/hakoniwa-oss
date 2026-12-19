import SwiftUI

struct ShuxiSignInView: View {
    @Environment(ShuxiModel.self) private var life
    @State private var showManual = false
    @State private var serverInput = ""
    @State private var apiKeyInput = ""
    @State private var activeSignInMethod: String? = nil

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                Image(systemName: "books.vertical")
                    .font(.system(size: 40, weight: .light))
                    .foregroundStyle(ShuxiTheme.primary)
                    .accessibilityHidden(true)
                Text("书箱")
                    .font(.largeTitle.weight(.semibold))
                    .tracking(-0.7)
                    .foregroundStyle(ShuxiTheme.primary)
                Text("读与听合一的箱庭私人书房。")
                    .font(.subheadline)
                    .foregroundStyle(ShuxiTheme.secondary)

                if !life.bundledAPIKey.isEmpty {
                    let busy = life.signingIn && activeSignInMethod == "bundled"
                    Button {
                        activeSignInMethod = "bundled"
                        Task {
                            await life.signInWithAPIKey(server: life.configuredServer, apiKey: life.bundledAPIKey)
                            activeSignInMethod = nil
                        }
                    } label: {
                        HStack(spacing: 8) {
                            if busy { ProgressView().tint(ShuxiTheme.primaryButtonFg) }
                            Text(busy ? "正在连接书库" : "一键连接箱庭书库")
                                .font(.body.weight(.semibold))
                        }
                        .foregroundStyle(ShuxiTheme.primaryButtonFg)
                        .padding(.horizontal, 22)
                        .frame(minHeight: 48)
                        .background(ShuxiTheme.primaryButtonBg, in: Capsule())
                    }
                    .buttonStyle(.plain)
                    .disabled(life.signingIn)
                }

                let passkeyBusy = life.signingIn && activeSignInMethod == "passkey"
                Button {
                    activeSignInMethod = "passkey"
                    Task {
                        await life.signInWithPasskey()
                        activeSignInMethod = nil
                    }
                } label: {
                    HStack(spacing: 8) {
                        if passkeyBusy {
                            ProgressView().tint(life.bundledAPIKey.isEmpty ? ShuxiTheme.primaryButtonFg : ShuxiTheme.primary)
                        }
                        Text(passkeyBusy ? "正在验证通行密钥" : "使用通行密钥登录")
                            .font(.body.weight(.semibold))
                    }
                    .foregroundStyle(life.bundledAPIKey.isEmpty ? ShuxiTheme.primaryButtonFg : ShuxiTheme.primary)
                    .padding(.horizontal, 22)
                    .frame(minHeight: 48)
                    .background(life.bundledAPIKey.isEmpty ? ShuxiTheme.primaryButtonBg : ShuxiTheme.surfaceSubtle, in: Capsule())
                }
                .buttonStyle(.plain)
                .disabled(life.signingIn)

                Button(showManual ? "收起手动连接" : "用其他地址或密钥登录") {
                    if serverInput.isEmpty { serverInput = life.configuredServer }
                    showManual.toggle()
                }
                .font(.footnote.weight(.medium))
                .foregroundStyle(ShuxiTheme.secondary)
                .buttonStyle(.plain)

                if showManual {
                    VStack(alignment: .leading, spacing: 10) {
                        TextField("服务器地址", text: $serverInput)
                            .textInputAutocapitalization(.never)
                            .autocorrectionDisabled()
                            .keyboardType(.URL)
                            .padding(.horizontal, 14)
                            .frame(height: 44)
                            .background(ShuxiTheme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                        SecureField("箱庭访问密钥（API Key）", text: $apiKeyInput)
                            .textInputAutocapitalization(.never)
                            .autocorrectionDisabled()
                            .padding(.horizontal, 14)
                            .frame(height: 44)
                            .background(ShuxiTheme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                        Button("连接并登录") {
                            activeSignInMethod = "manual"
                            Task {
                                await life.signInWithAPIKey(server: serverInput, apiKey: apiKeyInput)
                                activeSignInMethod = nil
                            }
                        }
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(ShuxiTheme.primaryButtonFg)
                        .padding(.horizontal, 18)
                        .frame(height: 40)
                        .background(ShuxiTheme.primaryButtonBg, in: Capsule())
                        .buttonStyle(.plain)
                        .disabled(life.signingIn || apiKeyInput.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    }
                }

                if let err = life.error, !err.isEmpty {
                    Text(err)
                        .font(.footnote.weight(.medium))
                        .foregroundStyle(BookHighlightPalette.color("rose"))
                }
            }
            .padding(32)
            .padding(.top, 44)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .scrollDismissesKeyboard(.interactively)
        .background(ShuxiTheme.canvas.ignoresSafeArea())
    }
}

struct ShuxiSettingsSheet: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.dismiss) private var dismiss
    @State private var dictMgr = BookOfflineDictionaryManager.shared
    @State private var localBookBytes: Int64 = 0
    @State private var syncing = false
    @State private var confirmSignOut = false
    @State private var confirmCleanup = false
    @State private var confirmDeleteDict = false
    @State private var showStorageSync = false
    @State private var showCognitionProfile = false

    @State private var defaultTheme: BookPrefs.Theme = ShuxiReadingDefaults.theme
    @State private var defaultFont: Int = ShuxiReadingDefaults.font
    @State private var defaultFlow: BookPrefs.Flow = ShuxiReadingDefaults.flow
    @State private var keepAwake: Bool = ShuxiReadingDefaults.keepAwake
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
        NavigationStack {
            List {
                Section("默认阅读偏好") {
                    VStack(alignment: .leading, spacing: 10) {
                        Text("默认纸色")
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                        HStack(spacing: 10) {
                            ForEach(BookPrefs.Theme.allCases, id: \.self) { t in
                                let selected = defaultTheme == t
                                Button {
                                    HibiHaptics.selection()
                                    defaultTheme = t
                                    ShuxiReadingDefaults.theme = t
                                } label: {
                                    VStack(spacing: 5) {
                                        ZStack {
                                            if t == .auto {
                                                HStack(spacing: 0) {
                                                    BookPrefs.Theme.paper.paper
                                                    BookPrefs.Theme.night.paper
                                                }
                                                HStack(spacing: 0) {
                                                    Text("A").font(.system(size: 15, weight: .medium, design: .serif)).foregroundStyle(BookPrefs.Theme.paper.ink).frame(maxWidth: .infinity)
                                                    Text("a").font(.system(size: 15, weight: .medium, design: .serif)).foregroundStyle(BookPrefs.Theme.night.ink).frame(maxWidth: .infinity)
                                                }
                                            } else {
                                                t.paper
                                                Text("Aa").font(.system(size: 15, weight: .medium, design: .serif)).foregroundStyle(t.ink)
                                            }
                                        }
                                        .frame(height: 38)
                                        .clipShape(RoundedRectangle(cornerRadius: 9, style: .continuous))
                                        .overlay(
                                            RoundedRectangle(cornerRadius: 9, style: .continuous)
                                                .strokeBorder(selected ? ShuxiTheme.accent : ShuxiTheme.hairline, lineWidth: selected ? 1.8 : 0.7)
                                        )
                                        Text(t.label)
                                            .font(.caption2.weight(selected ? .semibold : .regular))
                                            .foregroundStyle(selected ? ShuxiTheme.accent : ShuxiTheme.secondary)
                                    }
                                    .frame(maxWidth: .infinity)
                                }
                                .buttonStyle(.plain)
                            }
                        }
                    }
                    .padding(.vertical, 4)

                    HStack {
                        Text("默认字号")
                        Spacer()
                        HStack(spacing: 12) {
                            Button {
                                HibiHaptics.light()
                                defaultFont = max(BookPrefs.fontRange.lowerBound, defaultFont - BookPrefs.fontStep)
                                ShuxiReadingDefaults.font = defaultFont
                            } label: {
                                Text("A−")
                                    .font(.system(size: 14, weight: .medium, design: .serif))
                                    .frame(width: 36, height: 28)
                                    .background(ShuxiTheme.surfaceSubtle, in: Capsule())
                            }
                            .buttonStyle(.plain)
                            .disabled(defaultFont <= BookPrefs.fontRange.lowerBound)

                            Text("\(defaultFont)%")
                                .font(.subheadline.weight(.medium).monospacedDigit())
                                .frame(minWidth: 44)

                            Button {
                                HibiHaptics.light()
                                defaultFont = min(BookPrefs.fontRange.upperBound, defaultFont + BookPrefs.fontStep)
                                ShuxiReadingDefaults.font = defaultFont
                            } label: {
                                Text("A+")
                                    .font(.system(size: 15, weight: .medium, design: .serif))
                                    .frame(width: 36, height: 28)
                                    .background(ShuxiTheme.surfaceSubtle, in: Capsule())
                            }
                            .buttonStyle(.plain)
                            .disabled(defaultFont >= BookPrefs.fontRange.upperBound)
                        }
                    }

                    Picker("默认翻阅方式", selection: $defaultFlow) {
                        Text("翻页").tag(BookPrefs.Flow.paginated)
                        Text("滚动").tag(BookPrefs.Flow.scrolled)
                    }
                    .onChange(of: defaultFlow) { _, next in ShuxiReadingDefaults.flow = next }

                    Picker("共读防剧透", selection: $defaultSpoiler) {
                        Text("保护进度").tag("protect")
                        Text("重读放开").tag("reread_open")
                        Text("全部放开").tag("unlocked")
                    }
                    .onChange(of: defaultSpoiler) { _, next in ShuxiReadingDefaults.spoilerMode = next }

                    Toggle("阅读时屏幕常亮", isOn: $keepAwake)
                        .tint(ShuxiTheme.accent)
                        .onChange(of: keepAwake) { _, next in ShuxiReadingDefaults.keepAwake = next }
                }

                Section {
                    Button {
                        showCognitionProfile = true
                    } label: {
                        HStack {
                            Text("语言学习与阅读观察")
                                .foregroundStyle(ShuxiTheme.primary)
                            Spacer()
                            Image(systemName: "chevron.right")
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(ShuxiTheme.tertiary)
                        }
                    }
                    .buttonStyle(.plain)
                }

                Section {
                    DisclosureGroup("存储与同步", isExpanded: $showStorageSync) {
                        LabeledContent("已缓存书籍", value: "\(localBooks.count) 本 · \(formattedBookBytes)")
                        if !finishedLocalBooks.isEmpty {
                            Button("清理已读完的本机缓存（\(finishedLocalBooks.count) 本）") {
                                confirmCleanup = true
                            }
                            .confirmationDialog("仅清理设备上的副本，书架和阅读记录会保留。", isPresented: $confirmCleanup, titleVisibility: .visible) {
                                Button("清理缓存", role: .destructive) {
                                    let books = finishedLocalBooks
                                    for book in books { life.deleteLocalBook(book) }
                                    localBookBytes = life.books.local.totalSize()
                                    life.showNotice("已清理 \(books.count) 本书的缓存")
                                }
                            }
                        }

                        HStack(spacing: 12) {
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
                                ProgressView(value: dictMgr.progress).frame(width: 60)
                            } else if dictMgr.isInstalled {
                                Button("清理", role: .destructive) {
                                    confirmDeleteDict = true
                                }
                                .font(.subheadline)
                                .confirmationDialog("删除离线三语词典？删除后需重新下载才能离线查词。", isPresented: $confirmDeleteDict, titleVisibility: .visible) {
                                    Button("删除离线词典", role: .destructive) {
                                        dictMgr.deleteLocal()
                                        life.showNotice("已清理离线词典")
                                    }
                                }
                            } else {
                                Button("下载") {
                                    if let client = life.client {
                                        Task { await dictMgr.download(client: client) }
                                    }
                                }
                                .font(.subheadline.weight(.medium))
                                .disabled(life.client == nil)
                            }
                        }

                        if life.books.outboxCount > 0 {
                            LabeledContent("待同步记录", value: "\(life.books.outboxCount) 条")
                            Button {
                                Task {
                                    syncing = true
                                    await life.flushAllOfflineBookData()
                                    syncing = false
                                }
                            } label: {
                                HStack {
                                    Text(syncing ? "正在同步…" : "立即同步离线记录")
                                    if syncing { Spacer(); ProgressView().controlSize(.small) }
                                }
                            }
                            .disabled(syncing)
                        }

                        Button {
                            Task {
                                syncing = true
                                await life.loadBooks(force: true)
                                await life.fetchTTSVoices()
                                syncing = false
                                localBookBytes = life.books.local.totalSize()
                                HibiHaptics.success()
                                life.showNotice("书库与音色已刷新")
                            }
                        } label: {
                            HStack {
                                Text(syncing ? "正在刷新…" : "刷新书库与音色")
                                if syncing { Spacer(); ProgressView().controlSize(.small) }
                            }
                        }
                        .disabled(syncing)
                    }
                }

                Section {
                    Button("退出登录", role: .destructive) { confirmSignOut = true }
                        .confirmationDialog("退出书箱？", isPresented: $confirmSignOut, titleVisibility: .visible) {
                            Button("退出登录", role: .destructive) {
                                life.signOut()
                                dismiss()
                            }
                        }
                }
            }
            .navigationTitle("书房设置")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("完成") { dismiss() }
                }
            }
            .sheet(isPresented: $showCognitionProfile) {
                NavigationStack {
                    ReaderCognitionProfileSheet()
                        .environment(life)
                }
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
            }
            .onAppear {
                localBookBytes = life.books.local.totalSize()
                dictMgr.refreshLocalState()
            }
        }
    }
}

extension ShuxiModel {
    func handleIncomingURL(_ url: URL) {
        if url.isFileURL {
            Task {
                do {
                    let book = try await importBook(url)
                    books.activeReader = book
                } catch {
                    showNotice(error.localizedDescription)
                }
            }
            return
        }
        handleDeepLink(url)
    }
}

#if DEBUG
enum ShuxiPreviewFixture {
    @MainActor
    static func install(in model: ShuxiModel) {
        model.owner = true
        model.client = nil  // 预览只用本机样本，不加载或同步线上书库。
        func sample(id: Int, title: String, authors: String, language: String, cfi: String, fraction: Double, chapter: String, seconds: Int) -> LibraryBook {
            var b = LibraryBook(id: id, title: title, authors: authors, fileExtension: "epub", readable: true)
            b.language = language
            b.reading.cfi = cfi
            b.reading.fraction = fraction
            b.reading.chapterTitle = chapter
            b.reading.totalSeconds = seconds
            b.readingStatus = "reading"
            return b
        }
        let b1 = sample(id: 6, title: "安達としまむら", authors: "入間人間", language: "ja", cfi: "epubcfi(/6/26!)", fraction: 0.34, chapter: "体育館の二階", seconds: 1840)
        let b2 = sample(id: 27, title: "変態王子と笑わない猫。 1", authors: "さがら総", language: "ja", cfi: "", fraction: 0.12, chapter: "１．変態さんと笑わない猫", seconds: 620)
        let b3 = sample(id: 120, title: "悲剧的诞生：尼采美学文选", authors: "弗里德里希·尼采", language: "zh", cfi: "", fraction: 0.36, chapter: "悲剧的诞生（1872）", seconds: 900)
        model.books.library = [b1, b2, b3]

        Task { @MainActor in
            let art = await model.bookCover(b1)
            if model.books.ttsPlayer.isPlayingBook(b1.id) { model.books.ttsPlayer.activeBookArtwork = art }
        }
        let sents = [
            ReaderTTSSentence(id: 0, pIdx: 0, start: 0, end: 18, text: "放課後、体育館の二階は静かだった。", isDialogue: false, visible: true),
            ReaderTTSSentence(id: 1, pIdx: 1, start: 0, end: 22, text: "「ねえ、安達。今日も授業サボっちゃう？」", isDialogue: true, visible: true),
            ReaderTTSSentence(id: 2, pIdx: 2, start: 0, end: 24, text: "「……しまむらがそうするなら、わたしも。」", isDialogue: true, visible: true),
            ReaderTTSSentence(id: 3, pIdx: 3, start: 0, end: 20, text: "窓から午後の陽射しが斜めに差し込んでいた。", isDialogue: false, visible: true),
        ]
        model.books.ttsPlayer.installDebugPreviewState(
            book: b1,
            chapterIndex: 12,
            chapterTitle: "体育館の二階",
            sentences: sents,
            currentIndex: 1,
            speakers: [0: "旁白", 1: "しまむら", 2: "安達", 3: "旁白"],
            emotions: [1: "playful", 2: "shy"]
        )
    }
}
#endif
