import SwiftUI

@main
struct ShuxiApp: App {
    private let store: ShuxiModel
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.colorScheme) private var colorScheme

    init() {
        #if DEBUG
        if ProcessInfo.processInfo.arguments.contains("-ui-preview") {
            let dir = FileManager.default.temporaryDirectory.appendingPathComponent("ShuxiPreview")
            let cache = LocalSnapshotCache(directory: dir)
            let local = BookLocalStore(pendingURL: dir.appendingPathComponent("pending.json"))
            let outbox = BookOutboxStore(url: dir.appendingPathComponent("outbox.json"))
            let model = ShuxiModel(books: BooksStore(local: local, outbox: outbox), snapshotCache: cache)
            ShuxiPreviewFixture.install(in: model)
            self.store = model
            return
        }
        if ProcessInfo.processInfo.environment["XCTestConfigurationFilePath"] != nil {
            self.store = ShuxiModel()
            return
        }
        #endif
        self.store = ShuxiModel.liveShared
    }

    var body: some Scene {
        WindowGroup {
            Group {
                if store.canEnterApp {
                    ShuxiRootView()
                } else {
                    ShuxiSignInView()
                }
            }
            .environment(store)
            .environment(\.hkPalette, HakoniwaPalette(isLight: colorScheme != .dark))
            .tint(ShuxiTheme.primary)
            .task(id: store.authEpoch) {
                #if DEBUG
                if ProcessInfo.processInfo.arguments.contains("-ui-preview") { return }
                #endif
                await store.launchSession()
            }
            .onChange(of: scenePhase) { _, phase in
                if phase == .active {
                    Task { await store.flushAllOfflineBookData() }
                }
            }
            .onOpenURL { url in
                store.handleIncomingURL(url)
            }
        }
    }
}

private struct ShuxiRootView: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var showingSignIn = false

    var body: some View {
        let books = life.books
        let miniVisible = books.ttsPlayer.isActive

        ZStack(alignment: .top) {
            Group {
                if #available(iOS 26.1, *) {
                    baseTabView
                        .tabBarMinimizeBehavior(.onScrollDown)
                        .tabViewBottomAccessory(isEnabled: miniVisible) {
                            ShuxiMiniPlayerBar(player: books.ttsPlayer, usesSystemGlass: true) {
                                HibiHaptics.light()
                                life.presentDramaStage()
                            }
                        }
                } else {
                    baseTabView
                        .safeAreaInset(edge: .bottom, spacing: 0) {
                            if miniVisible {
                                ShuxiMiniPlayerBar(player: books.ttsPlayer, usesSystemGlass: false) {
                                    HibiHaptics.light()
                                    life.presentDramaStage()
                                }
                                .padding(.horizontal, 14)
                                .padding(.bottom, 54)
                            }
                        }
                }
            }

            if let notice = life.noticeMessage, !notice.isEmpty {
                Text(notice)
                    .font(.footnote.weight(.medium))
                    .foregroundStyle(ShuxiTheme.primaryButtonFg)
                    .padding(.horizontal, 16)
                    .padding(.vertical, 9)
                    .background(ShuxiTheme.primaryButtonBg, in: Capsule())
                    .padding(.top, 8)
                    .transition(.move(edge: .top).combined(with: .opacity))
            }
        }
        .animation(reduceMotion ? nil : .easeOut(duration: 0.16), value: life.noticeMessage)
        .fullScreenCover(isPresented: Binding(
            get: { books.presentation != nil },
            set: { if !$0 { books.presentation = nil } }
        )) {
            Group {
                switch books.presentation {
                case .listening:
                    ShuxiNowPlayingView()
                case .reading(let book, let followPlayback):
                    Group {
                        if book.isOnlineManga {
                            let mangaId = -book.id
                            let title = books.mangaStore.shelfById[mangaId]
                                ?? books.mangaShelf.first(where: { $0.id == mangaId })
                                ?? MangaTitle(id: mangaId, title: book.displayTitle, lang: books.mangaStore.selectedLang.rawValue)
                            BookComicReaderView(source: .onlineManga(book: title))
                        } else if book.isPDFFile { BookPDFReader(book: book) }
                        else if book.isComicFile { BookComicReaderView(book: book) }
                        else { BookReaderView(book: book, followPlayback: followPlayback) }
                    }
                    .id(book.id)
                case nil:
                    Color.clear
                }
            }
            .environment(life)
            .environment(\.hkPalette, palette)
        }
        .sheet(isPresented: $showingSignIn, onDismiss: {
            life.reAuthRequested = false
        }) {
            NavigationStack {
                ShuxiSignInView()
                    .environment(life)
                    .toolbar {
                        ToolbarItem(placement: .cancellationAction) {
                            Button("稍后") { showingSignIn = false }
                        }
                    }
            }
        }
        .onChange(of: life.reAuthRequested) { _, requested in
            if requested { showingSignIn = true }
        }
        .onChange(of: life.authExpired) { _, expired in
            if !expired && life.hasCredential { showingSignIn = false }
        }
    }

    private var baseTabView: some View {
        @Bindable var store = life
        return TabView(selection: $store.selectedTab) {
            Tab(ShuxiTab.shelf.title, systemImage: ShuxiTab.shelf.icon, value: ShuxiTab.shelf) {
                NavigationStack {
                    BooksSpaceView()
                }
            }

            Tab(ShuxiTab.notes.title, systemImage: ShuxiTab.notes.icon, value: ShuxiTab.notes) {
                BooksNotesAndStatsSheet(embeddedInTab: true)
            }

            Tab(ShuxiTab.discover.title, systemImage: ShuxiTab.discover.icon, value: ShuxiTab.discover) {
                BookSearchSheet(embeddedInTab: true)
            }
        }
    }
}

private struct ShuxiMiniPlayerBar: View {
    @Bindable var player: BookTTSPlayer
    let usesSystemGlass: Bool
    let onTap: () -> Void

    var body: some View {
        if #available(iOS 26.0, *) {
            ShuxiMiniPlayerBarContent(player: player, usesSystemGlass: usesSystemGlass, onTap: onTap)
        } else {
            barBody(isInline: false)
        }
    }

    private func barBody(isInline: Bool) -> some View {
        ShuxiMiniPlayerBarLayout(player: player, usesSystemGlass: usesSystemGlass, isInline: isInline, onTap: onTap)
    }
}

@available(iOS 26.0, *)
private struct ShuxiMiniPlayerBarContent: View {
    @Environment(\.tabViewBottomAccessoryPlacement) private var placement
    @Bindable var player: BookTTSPlayer
    let usesSystemGlass: Bool
    let onTap: () -> Void

    var body: some View {
        ShuxiMiniPlayerBarLayout(player: player, usesSystemGlass: usesSystemGlass, isInline: placement == .inline, onTap: onTap)
    }
}

private struct ShuxiMiniPlayerBarLayout: View {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Bindable var player: BookTTSPlayer
    let usesSystemGlass: Bool
    let isInline: Bool
    let onTap: () -> Void

    var body: some View {
        HStack(spacing: 0) {
            Button(action: onTap) {
                HStack(spacing: isInline ? 8 : 10) {
                    if let art = player.activeBookArtwork {
                        Image(uiImage: art)
                            .resizable()
                            .scaledToFill()
                            .frame(width: isInline ? 24 : 30, height: isInline ? 32 : 42)
                            .clipShape(RoundedRectangle(cornerRadius: 5, style: .continuous))
                    } else {
                        RoundedRectangle(cornerRadius: 5, style: .continuous)
                            .fill(ShuxiTheme.surfaceSubtle)
                            .frame(width: isInline ? 24 : 30, height: isInline ? 32 : 42)
                            .overlay(
                                Image(systemName: "waveform")
                                    .font(.caption2)
                                    .foregroundStyle(ShuxiTheme.accent)
                                    .symbolEffect(.variableColor.iterative, isActive: player.isPlaying && !reduceMotion)
                            )
                    }

                    VStack(alignment: .leading, spacing: 1.5) {
                        let spk = (player.multiVoice || player.dualVoice) && !player.currentSpeaker.isEmpty && player.currentSpeaker != "旁白"
                            ? "\(player.currentSpeaker) · "
                            : ""
                        Text(spk + (player.activeBook?.displayTitle ?? "正在朗读"))
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(ShuxiTheme.primary)
                            .lineLimit(1)
                        Text(player.currentText.isEmpty ? player.activeChapterTitle : player.currentText)
                            .font(.caption2)
                            .foregroundStyle(ShuxiTheme.secondary)
                            .lineLimit(1)
                    }
                    Spacer(minLength: 2)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityHint("展开台本")
            .accessibilityIdentifier("mini.open")
            .contextMenu {
                Button("停止听书", systemImage: "stop.fill") { player.stop() }
            }

            // 橙色全 App 只给底部迷你播放条的播放键（nenrin ref）
            Button {
                HibiHaptics.light()
                player.togglePlayPause()
            } label: {
                ZStack {
                    Circle().fill(ShuxiTheme.accent)
                    if player.isBuffering {
                        ProgressView().controlSize(.mini).tint(.white)
                    } else {
                        Image(systemName: player.isPlaying ? "pause.fill" : "play.fill")
                            .font(.system(size: isInline ? 11.5 : 13, weight: .semibold))
                            .foregroundStyle(.white)
                            .offset(x: player.isPlaying ? 0 : 0.8)
                    }
                }
                .frame(width: isInline ? 30 : 34, height: isInline ? 30 : 34)
                .frame(width: 44, height: 44)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel(player.isPlaying ? "暂停" : "播放")

            if !isInline {
                Button {
                    HibiHaptics.selection()
                    player.nextSentence()
                } label: {
                    Image(systemName: "forward.end.fill")
                        .font(.system(size: 13.5, weight: .medium))
                        .foregroundStyle(ShuxiTheme.primary.opacity(0.75))
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("下一句")
            }
        }
        .padding(.horizontal, isInline ? 10 : 12)
        .padding(.vertical, usesSystemGlass ? 0 : 4)
        .modifier(MiniBarBackgroundModifier(usesSystemGlass: usesSystemGlass))
    }
}

private struct MiniBarBackgroundModifier: ViewModifier {
    let usesSystemGlass: Bool

    func body(content: Content) -> some View {
        if usesSystemGlass {
            content
        } else {
            content
                .background(.ultraThinMaterial, in: Capsule())
                .overlay(Capsule().strokeBorder(ShuxiTheme.hairline, lineWidth: 0.5))
                .shadow(color: .black.opacity(0.08), radius: 14, x: 0, y: 6)
        }
    }
}
