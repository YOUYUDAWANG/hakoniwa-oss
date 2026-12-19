import SwiftUI

/// 全局无头播放展开模态：直接复用全App唯一一套 `ShuxiDramaStageView` 台本舞台。
struct ShuxiNowPlayingView: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.dismiss) private var dismiss
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        ShuxiDramaStageView(
            collapseIcon: "chevron.down",
            collapseLabel: "收起台本",
            allowInteractiveDismiss: true,
            onCollapse: { dismiss() },
            onSwitchToOriginal: {
                if let book = life.books.ttsPlayer.activeBook {
                    withAnimation(reduceMotion ? nil : .easeOut(duration: 0.18)) {
                        life.openReaderFromNowPlaying(book)
                    }
                } else {
                    dismiss()
                }
            }
        )
        .environment(life)
        .overlay(alignment: .top) {
            if let notice = life.noticeMessage {
                Text(notice).font(.footnote).padding(12).background(.regularMaterial, in: Capsule())
                    .padding(.top, 64).allowsHitTesting(false)
            }
        }
        .onChange(of: life.books.ttsPlayer.isActive) { _, active in
            if !active && life.isNowPlayingPresented { dismiss() }
        }
    }
}

/// 音栖样板全屏角色广播剧台本舞台：封面模糊暗底、逐字染色、原文⇄台本切换、五键播控、直达声优配置。
struct ShuxiDramaStageView: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    let collapseIcon: String
    let collapseLabel: String
    var allowInteractiveDismiss: Bool = false
    let onCollapse: () -> Void
    let onSwitchToOriginal: () -> Void
    var onHighlight: ((ReaderTTSSentence) -> Void)? = nil
    var onAsk: ((ReaderTTSSentence) -> Void)? = nil

    @State private var showingVoices = false
    @State private var showingContents = false
    @State private var dragOffsetY: CGFloat = 0
    @State private var pronunciationTarget: String?
    @State private var coReadingPrompt: (book: LibraryBook, chapter: String, quote: String, prefill: String)?
    @State private var userScrolledAway = false

    private var tts: BookTTSPlayer { life.books.ttsPlayer }

    var body: some View {
        let scale = dragOffsetY > 0 && !reduceMotion ? max(0.92, 1.0 - dragOffsetY / 2200.0) : 1.0

        ZStack {
            backdropLayer
            VStack(spacing: 0) {
                topBar
                transcriptStage
                ShuxiDramaControlsDeck(tts: tts) {
                    showingVoices = true
                }
            }
        }
        .scaleEffect(scale)
        .offset(y: dragOffsetY)
        .preferredColorScheme(.dark)
        .sheet(isPresented: $showingVoices) {
            ReaderTTSVoicesSheet(player: tts, theme: .night)
                .environment(life)
                .presentationDetents([.large])
                .presentationDragIndicator(.visible)
        }
        .sheet(isPresented: $showingContents) {
            ShuxiHeadlessTOCSheet(tts: tts)
                .environment(life)
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
        }
        .sheet(isPresented: Binding(
            get: { pronunciationTarget != nil },
            set: { if !$0 { pronunciationTarget = nil } }
        )) {
            if let source = pronunciationTarget, let book = tts.activeBook {
                ReaderTTSPronunciationQuickSheet(
                    initialSource: source,
                    bookId: book.id,
                    lang: tts.currentBookLangCode,
                    theme: .night,
                    player: tts
                )
                .environment(life)
                .presentationDetents([.height(340), .medium])
                .presentationDragIndicator(.visible)
            }
        }
        .sheet(isPresented: Binding(
            get: { coReadingPrompt != nil },
            set: { if !$0 { coReadingPrompt = nil } }
        )) {
            if let item = coReadingPrompt {
                ReaderCoReadingSheet(
                    bookId: item.book.id,
                    bookTitle: item.book.displayTitle,
                    chapter: item.chapter,
                    quote: item.quote,
                    initialPrefill: item.prefill,
                    spoilerMode: "protect",
                    onClose: { coReadingPrompt = nil }
                )
                .environment(life)
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
            }
        }
    }

    @ViewBuilder
    private var backdropLayer: some View {
        ShuxiDramaPalette.backdropBase.ignoresSafeArea()
        if let art = tts.activeBookArtwork {
            GeometryReader { geo in
                Image(uiImage: art)
                    .resizable()
                    .scaledToFill()
                    .frame(width: geo.size.width, height: geo.size.height)
                    .blur(radius: 78)
                    .saturation(0.86)
                    .clipped()
            }
            .ignoresSafeArea()
            .overlay(
                LinearGradient(
                    colors: [Color.black.opacity(0.64), Color.black.opacity(0.44), Color.black.opacity(0.70)],
                    startPoint: .top,
                    endPoint: .bottom
                )
                .ignoresSafeArea()
            )
        } else {
            let aura = ShuxiTheme.coverAuraColor(for: nil) ?? ShuxiTheme.accent
            RadialGradient(
                colors: [aura.opacity(0.20), .clear],
                center: .top,
                startRadius: 20,
                endRadius: 460
            )
            .ignoresSafeArea()
        }
    }

    private var topBar: some View {
        HStack(spacing: 10) {
            Button {
                HibiHaptics.light()
                onCollapse()
            } label: {
                Image(systemName: collapseIcon)
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundStyle(.white)
                    .frame(width: 44, height: 44)
                    .background(ShuxiDramaPalette.pillFill, in: Circle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel(collapseLabel)

            bookHeaderIdentity

            Spacer(minLength: 6)

            if tts.activeBook != nil {
                Button(action: onSwitchToOriginal) {
                    Label("原文", systemImage: "book")
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(.white)
                        .padding(.horizontal, 12)
                        .frame(minHeight: 44)
                        .background(ShuxiDramaPalette.pillFill, in: Capsule())
                }
                .buttonStyle(.plain)
                .fixedSize()
                .accessibilityIdentifier("transcript.original")
            }
        }
        .padding(.horizontal, 18)
        .padding(.top, 10)
        .padding(.bottom, 8)
        .contentShape(Rectangle())
        .gesture(
            DragGesture(minimumDistance: 12)
                .onChanged { g in
                    guard allowInteractiveDismiss,
                          g.translation.height > 0,
                          abs(g.translation.height) > abs(g.translation.width) else { return }
                    dragOffsetY = g.translation.height
                }
                .onEnded { g in
                    guard allowInteractiveDismiss else { return }
                    if g.translation.height > 95 || g.predictedEndTranslation.height > 240 {
                        HibiHaptics.light()
                        dragOffsetY = 0
                        onCollapse()
                    } else {
                        withAnimation(reduceMotion ? nil : .snappy(duration: 0.22)) {
                            dragOffsetY = 0
                        }
                    }
                }
        )
    }

    private var bookHeaderIdentity: some View {
        Button {
            HibiHaptics.light()
            showingContents = true
        } label: {
            HStack(spacing: 9) {
                Group {
                    if let art = tts.activeBookArtwork {
                        Image(uiImage: art).resizable().scaledToFill()
                    } else {
                        ZStack {
                            Color.white.opacity(0.10)
                            Image(systemName: "book.closed.fill").font(.system(size: 12)).foregroundStyle(.white.opacity(0.65))
                        }
                    }
                }
                .frame(width: 28, height: 40)
                .clipShape(RoundedRectangle(cornerRadius: 5, style: .continuous))
                .overlay(RoundedRectangle(cornerRadius: 5, style: .continuous).strokeBorder(.white.opacity(0.16), lineWidth: 0.5))

                VStack(alignment: .leading, spacing: 1.5) {
                    Text(tts.activeBook?.displayTitle ?? "正在朗读")
                        .font(.headline)
                        .foregroundStyle(.white.opacity(0.95))
                        .lineLimit(1)
                    let baseCh = tts.activeChapterTitle.isEmpty ? "第 \(tts.activeChapterIndex + 1) 章" : tts.activeChapterTitle
                    let sub = (tts.prepareStatus?.running == true) ? "\(baseCh) · 正在准备音频" : baseCh
                    HStack(spacing: 4) {
                        Text(sub).lineLimit(1)
                        Image(systemName: "chevron.right").font(.system(size: 9, weight: .semibold))
                    }
                    .font(.caption)
                    .foregroundStyle(.white.opacity(0.62))
                }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("打开章节目录")
    }

    private struct FollowTarget: Equatable {
        let chapter: Int
        let index: Int
        let count: Int
    }

    private var transcriptStage: some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 0) {
                    if tts.sentencesSnapshot.isEmpty {
                        if tts.isBuffering || tts.scriptLoading {
                            VStack(spacing: 12) {
                                ProgressView().tint(.white)
                                Text("正在准备本章台本…")
                                    .font(.subheadline)
                                    .foregroundStyle(.white.opacity(0.65))
                            }
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 64)
                        } else {
                            Text("当前章节暂无可朗读的正文")
                                .font(.subheadline)
                                .foregroundStyle(.white.opacity(0.55))
                                .frame(maxWidth: .infinity, alignment: .center)
                                .padding(.vertical, 56)
                        }
                    } else {
                        ForEach(Array(tts.sentencesSnapshot.enumerated()), id: \.element.id) { idx, sent in
                            sentenceRow(index: idx, sentence: sent).id(idx)
                        }
                    }
                }
                .padding(.horizontal, 22)
                .padding(.top, 24)
                .padding(.bottom, 56)
            }
            .scrollIndicators(.hidden)
            .onScrollPhaseChange { _, phase in
                if phase == .interacting { userScrolledAway = true }
            }
            .onChange(of: tts.activeChapterIndex) { _, _ in userScrolledAway = false }
            .task(id: FollowTarget(chapter: tts.activeChapterIndex, index: tts.currentIndex,
                                   count: tts.sentencesSnapshot.count)) {
                await Task.yield()
                guard !Task.isCancelled, !userScrolledAway,
                      tts.sentencesSnapshot.indices.contains(tts.currentIndex) else { return }
                withAnimation(reduceMotion ? nil : .snappy(duration: 0.28)) {
                    proxy.scrollTo(tts.currentIndex, anchor: .center)
                }
            }
            .overlay(alignment: .bottomTrailing) {
                if userScrolledAway && !tts.sentencesSnapshot.isEmpty {
                    Button {
                        HibiHaptics.light()
                        userScrolledAway = false
                        withAnimation(reduceMotion ? nil : .snappy(duration: 0.22)) {
                            proxy.scrollTo(tts.currentIndex, anchor: .center)
                        }
                    } label: {
                        Label("回到当前句", systemImage: "location.fill")
                            .font(.system(size: 12.5, weight: .medium))
                            .foregroundStyle(.white)
                            .padding(.horizontal, 13)
                            .frame(minHeight: 44)
                            .background(Color.white.opacity(0.16), in: Capsule())
                    }
                    .buttonStyle(.plain)
                    .padding(.trailing, 18)
                    .padding(.bottom, 12)
                    .transition(.opacity)
                }
            }
        }
    }

    @ViewBuilder
    private func sentenceRow(index: Int, sentence: ReaderTTSSentence) -> some View {
        let active = index == tts.currentIndex
        let dist = abs(index - tts.currentIndex)
        let alpha: Double = active ? 1 : (dist == 1 ? 0.76 : 0.56)
        let spk = tts.speakerName(for: sentence)
        let prevSpk = (index > 0 && tts.sentencesSnapshot.indices.contains(index - 1))
            ? tts.speakerName(for: tts.sentencesSnapshot[index - 1])
            : ""
        let showSpeaker = (tts.multiVoice || tts.dualVoice) && spk != "旁白" && (index == 0 || spk != prevSpk)
        let newPara = index > 0 && tts.sentencesSnapshot.indices.contains(index - 1)
            && tts.sentencesSnapshot[index - 1].pIdx != sentence.pIdx

        HStack(alignment: .center, spacing: 0) {
            Button {
                HibiHaptics.selection()
                userScrolledAway = false
                tts.jumpToSentence(index: index, scrollReader: true)
            } label: {
                VStack(alignment: .leading, spacing: 7) {
                    if showSpeaker {
                        Text((!sentence.isDialogue && spk != "旁白") ? "\(spk) · 心声" : spk)
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(active ? ShuxiDramaPalette.spokenAmber : .white.opacity(0.7))
                    }
                    SpokenLine(player: tts, text: sentence.text, active: active, accent: ShuxiDramaPalette.spokenAmber)
                        .font(.title3.weight(.semibold))
                        .lineSpacing(6)
                        .foregroundStyle(Color.white.opacity(alpha))
                        .multilineTextAlignment(.leading)
                }
                .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityAddTraits(active ? .isSelected : [])
            .contextMenu { lineActions(sentence, active: active) }

            // 保留相同的行宽与高度，换句时不重排正文。
            Color.clear.frame(width: 44, height: 44).overlay {
                if active {
                    Menu {
                        lineActions(sentence, active: true)
                    } label: {
                        Image(systemName: "ellipsis.circle")
                            .font(.title3)
                            .foregroundStyle(.white.opacity(0.8))
                            .frame(width: 44, height: 44)
                            .contentShape(Rectangle())
                    }
                    .accessibilityLabel("当前句操作")
                }
            }
        }
        .padding(.vertical, newPara ? 14 : 9)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.18), value: active)
    }

    @ViewBuilder
    private func lineActions(_ sentence: ReaderTTSSentence, active: Bool) -> some View {
        if active {
            Button(tts.slowReplayActive ? "恢复原速" : "慢听 0.8×", systemImage: "tortoise") {
                tts.replayCurrentSentence(slow: !tts.slowReplayActive)
            }
        }
        Button("划线", systemImage: "highlighter") { highlightSentence(sentence) }
        Button("纠音", systemImage: "character.bubble") { pronunciationTarget = String(sentence.text.prefix(12)) }
        Button("问小夏", systemImage: "bubble.left") { askSentence(sentence) }
        Button("复制", systemImage: "doc.on.doc") { UIPasteboard.general.string = sentence.text }
    }

    private func highlightSentence(_ sentence: ReaderTTSSentence) {
        if let onHighlight {
            onHighlight(sentence)
            return
        }
        guard let book = tts.activeBook else { return }
        let cfi = "epubcfi(/6/\((tts.activeChapterIndex + 1) * 2)!)"
        let chap = tts.activeChapterTitle
        Task {
            do {
                _ = try await life.addBookHighlight(bookId: book.id, cfi: cfi, quote: sentence.text, chapterTitle: chap)
                HibiHaptics.success()
                life.showNotice("已划线收句")
            } catch {
                life.showNotice("划线没存上：\(error.localizedDescription)")
            }
        }
    }

    private func askSentence(_ sentence: ReaderTTSSentence) {
        if let onAsk {
            onAsk(sentence)
            return
        }
        guard let book = tts.activeBook else { return }
        let ch = tts.activeChapterTitle
        let prefill = sentence.text.isEmpty
            ? "我在听《\(book.displayTitle)》\(ch.isEmpty ? "" : "「\(ch)」")，想和你聊聊"
            : "我在听《\(book.displayTitle)》\(ch.isEmpty ? "" : "「\(ch)」")，听到这句想和你聊聊：\n「\(String(sentence.text.prefix(360)))」"
        coReadingPrompt = (book, ch, sentence.text, prefill)
    }
}
