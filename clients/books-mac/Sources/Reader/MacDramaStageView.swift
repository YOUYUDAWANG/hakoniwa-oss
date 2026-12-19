import AppKit
import SwiftUI

// MARK: - 音栖风广播剧台本色板（与 iOS `ShuxiDramaPalette` 逐色对齐）

enum MacDramaPalette {
    static let backdropBase = Color(red: 20 / 255, green: 19 / 255, blue: 18 / 255)
    static let spokenAmber = Color(red: 240 / 255, green: 179 / 255, blue: 90 / 255)
    static let inkOnLight = Color(red: 22 / 255, green: 21 / 255, blue: 19 / 255)
    static let pillFill = Color.white.opacity(0.11)
    static let pillHover = Color.white.opacity(0.18)
    static let hairline = Color.white.opacity(0.12)
}

/// 逐字暖琥珀染色台词（对齐 iOS `SpokenLine`）
struct MacSpokenLine: View {
    let spokenCount: Int
    let text: String
    let active: Bool
    let accent: Color

    var body: some View {
        let count = active ? min(max(0, spokenCount), text.count) : 0
        var prefix = AttributedString(text.prefix(count))
        prefix.foregroundColor = accent
        return Text(prefix + AttributedString(text.dropFirst(count)))
    }
}

// MARK: - 音栖风全屏角色广播剧台本舞台

struct MacDramaStageView: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    let onCollapse: () -> Void
    let onSwitchToOriginal: () -> Void

    @State private var showingVoices = false
    @State private var showingContents = false
    @State private var showingPronunciations = false
    @State private var quickPronunciationSource: String?
    @State private var coReadingQuestion: MacReadingQuestion?
    @State private var hoveredIndex: Int?
    @State private var userScrolledAway = false
    @State private var scrubbing = false
    @State private var scrubIndex: Double = 0
    @State private var scrollMonitor: Any?
    @FocusState private var stageFocused: Bool

    private var tts: BookTTSPlayer { life.books.ttsPlayer }

    private struct FollowTarget: Equatable {
        let chapter: Int
        let index: Int
        let count: Int
    }

    var body: some View {
        ZStack {
            backdropLayer

            VStack(spacing: 0) {
                topBar
                transcriptStage
                controlsDeck
            }
        }
        .preferredColorScheme(.dark)
        .focusable()
        .focused($stageFocused)
        .onAppear {
            stageFocused = true
            if scrollMonitor == nil {
                scrollMonitor = NSEvent.addLocalMonitorForEvents(matching: .scrollWheel) { event in
                    if abs(event.scrollingDeltaY) > 1.5, !showingVoices, !showingContents, !showingPronunciations {
                        Task { @MainActor in
                            if !userScrolledAway { userScrolledAway = true }
                        }
                    }
                    return event
                }
            }
        }
        .onDisappear {
            if let m = scrollMonitor {
                NSEvent.removeMonitor(m)
                scrollMonitor = nil
            }
        }
        .onKeyPress(.space) {
            tts.togglePlayPause()
            return .handled
        }
        .onKeyPress(.leftArrow) {
            tts.previousSentence()
            return .handled
        }
        .onKeyPress(.rightArrow) {
            tts.nextSentence()
            return .handled
        }
        .onKeyPress(.escape) {
            onCollapse()
            return .handled
        }
        .sheet(isPresented: $showingVoices) {
            MacTTSCastAndVoicesSheet(player: tts)
        }
        .sheet(isPresented: $showingContents) {
            MacTTSChapterTOCSheet(player: tts)
        }
        .sheet(isPresented: $showingPronunciations) {
            MacTTSPronunciationsSheet(player: tts)
        }
        .sheet(isPresented: Binding(
            get: { quickPronunciationSource != nil },
            set: { if !$0 { quickPronunciationSource = nil } }
        )) {
            if let src = quickPronunciationSource, let book = tts.activeBook {
                MacTTSPronunciationQuickSheet(
                    initialSource: src,
                    bookId: book.id,
                    lang: tts.currentBookLangCode,
                    player: tts
                )
            }
        }
        .sheet(item: $coReadingQuestion) { q in
            MacCoReadingSheet(question: q)
        }
        .onChange(of: tts.isActive) { _, active in
            if !active { onCollapse() }
        }
    }

    // MARK: - 封面模糊沉浸暗底

    @ViewBuilder
    private var backdropLayer: some View {
        MacDramaPalette.backdropBase.ignoresSafeArea()
        if let art = tts.activeBookArtwork {
            GeometryReader { geo in
                Image(nsImage: art)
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
                    colors: [
                        Color.black.opacity(0.66),
                        Color.black.opacity(0.46),
                        Color.black.opacity(0.74),
                    ],
                    startPoint: .top,
                    endPoint: .bottom
                )
                .ignoresSafeArea()
            )
        } else {
            RadialGradient(
                colors: [MacDramaPalette.spokenAmber.opacity(0.18), .clear],
                center: .top,
                startRadius: 30,
                endRadius: 560
            )
            .ignoresSafeArea()
        }
    }

    // MARK: - 顶栏：极简无框收起 + 封面书目章节 + 单一原文切换

    private var topBar: some View {
        HStack(spacing: 14) {
            Button(action: onCollapse) {
                Image(systemName: "chevron.down")
                    .font(.system(size: 13.5, weight: .semibold))
                    .foregroundStyle(.white.opacity(0.92))
                    .frame(width: 34, height: 34)
                    .background(MacDramaPalette.pillFill, in: Circle())
            }
            .buttonStyle(MacShuxiPressStyle())
            .help("收起台本舞台（Esc），音频继续播放")

            Button {
                showingContents = true
            } label: {
                HStack(spacing: 10) {
                    Group {
                        if let art = tts.activeBookArtwork {
                            Image(nsImage: art)
                                .resizable()
                                .scaledToFill()
                        } else {
                            ZStack {
                                Color.white.opacity(0.10)
                                Image(systemName: "book.closed.fill")
                                    .font(.system(size: 12))
                                    .foregroundStyle(.white.opacity(0.65))
                            }
                        }
                    }
                    .frame(width: 28, height: 40)
                    .clipShape(RoundedRectangle(cornerRadius: 5, style: .continuous))
                    .overlay(RoundedRectangle(cornerRadius: 5, style: .continuous).strokeBorder(.white.opacity(0.16), lineWidth: 0.5))

                    VStack(alignment: .leading, spacing: 2) {
                        Text(tts.activeBook?.displayTitle ?? "正在朗读")
                            .font(.system(size: 14.5, weight: .semibold))
                            .foregroundStyle(.white.opacity(0.96))
                            .lineLimit(1)
                        HStack(spacing: 5) {
                            let ch = tts.activeChapterTitle.isEmpty ? "第 \(tts.activeChapterIndex + 1) 章" : tts.activeChapterTitle
                            Text(tts.scriptLoading ? "\(ch) · 正在分析角色…" : ch)
                                .lineLimit(1)
                            Image(systemName: "chevron.right")
                                .font(.system(size: 9, weight: .semibold))
                        }
                        .font(.system(size: 11.5))
                        .foregroundStyle(.white.opacity(0.60))
                    }
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .help("打开章节目录并切换朗读章节")

            Spacer(minLength: 12)

            if tts.activeBook != nil {
                Button(action: onSwitchToOriginal) {
                    Label("原文", systemImage: "book")
                        .font(.system(size: 12.5, weight: .semibold))
                        .foregroundStyle(.white.opacity(0.94))
                        .padding(.horizontal, 13)
                        .frame(height: 32)
                        .background(MacDramaPalette.pillFill, in: Capsule())
                }
                .buttonStyle(MacShuxiPressStyle())
                .help("切换到原文阅读器，音频继续后台播放")
            }
        }
        .padding(.horizontal, 28)
        .padding(.top, 16)
        .padding(.bottom, 10)
    }

    // MARK: - 中央逐句台本舞台

    private var transcriptStage: some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 0) {
                    if tts.sentencesSnapshot.isEmpty {
                        VStack(spacing: 12) {
                            if tts.isBuffering || tts.scriptLoading {
                                ProgressView().tint(.white)
                                Text("正在准备本章台本…")
                                    .font(.system(size: 14))
                                    .foregroundStyle(.white.opacity(0.65))
                            } else {
                                Text("当前章节暂无可朗读的正文")
                                    .font(.system(size: 14))
                                    .foregroundStyle(.white.opacity(0.55))
                            }
                        }
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 96)
                    } else {
                        ForEach(Array(tts.sentencesSnapshot.enumerated()), id: \.element.id) { idx, sent in
                            sentenceRow(index: idx, sentence: sent)
                                .id(idx)
                        }
                    }
                }
                .frame(maxWidth: 760, alignment: .leading)
                .frame(maxWidth: .infinity)
                .padding(.horizontal, 36)
                .padding(.top, 28)
                .padding(.bottom, 72)
            }
            .onChange(of: tts.activeChapterIndex) { _, _ in
                userScrolledAway = false
            }
            .task(id: FollowTarget(chapter: tts.activeChapterIndex, index: tts.currentSentenceIndex, count: tts.sentencesSnapshot.count)) {
                await Task.yield()
                guard !Task.isCancelled, !userScrolledAway,
                      tts.sentencesSnapshot.indices.contains(tts.currentSentenceIndex) else { return }
                withAnimation(reduceMotion ? nil : .easeOut(duration: 0.28)) {
                    proxy.scrollTo(tts.currentSentenceIndex, anchor: .center)
                }
            }
            .overlay(alignment: .bottomTrailing) {
                if userScrolledAway && !tts.sentencesSnapshot.isEmpty {
                    Button {
                        userScrolledAway = false
                        withAnimation(reduceMotion ? nil : .easeOut(duration: 0.22)) {
                            proxy.scrollTo(tts.currentSentenceIndex, anchor: .center)
                        }
                    } label: {
                        Label("回到当前句", systemImage: "location.fill")
                            .font(.system(size: 12.5, weight: .medium))
                            .foregroundStyle(.white)
                            .padding(.horizontal, 14)
                            .frame(height: 34)
                            .background(Color.white.opacity(0.18), in: Capsule())
                    }
                    .buttonStyle(MacShuxiPressStyle())
                    .padding(.trailing, 28)
                    .padding(.bottom, 16)
                    .transition(.opacity)
                }
            }
        }
    }

    @ViewBuilder
    private func sentenceRow(index: Int, sentence: ReaderTTSSentence) -> some View {
        let active = index == tts.currentSentenceIndex
        let hovered = hoveredIndex == index
        let dist = abs(index - tts.currentSentenceIndex)
        let alpha: Double = active ? 1.0 : (hovered ? 0.86 : (dist == 1 ? 0.66 : 0.40))

        let spk = tts.speakerName(for: sentence)
        let prevSpk = (index > 0 && tts.sentencesSnapshot.indices.contains(index - 1))
            ? tts.speakerName(for: tts.sentencesSnapshot[index - 1])
            : ""
        let showSpeaker = (tts.multiVoice || tts.dualVoice) && spk != "旁白" && (index == 0 || spk != prevSpk)
        let newPara = index > 0 && tts.sentencesSnapshot.indices.contains(index - 1)
            && tts.sentencesSnapshot[index - 1].pIdx != sentence.pIdx

        VStack(alignment: .leading, spacing: 6) {
            if showSpeaker {
                let badgeText = (!sentence.isDialogue && spk != "旁白") ? "\(spk) · 心声" : spk
                Text(badgeText)
                    .font(.system(size: 13.5, weight: .semibold))
                    .foregroundStyle(active ? MacDramaPalette.spokenAmber : Color.white.opacity(0.62))
            }

            Button {
                userScrolledAway = false
                tts.jumpToSentence(index)
            } label: {
                MacSpokenLine(
                    spokenCount: tts.spokenCount,
                    text: sentence.text,
                    active: active,
                    accent: MacDramaPalette.spokenAmber
                )
                .font(.system(size: active ? 22 : 19.5, weight: active ? .semibold : .regular, design: .serif))
                .lineSpacing(7)
                .foregroundStyle(Color.white.opacity(alpha))
                .multilineTextAlignment(.leading)
                .frame(maxWidth: .infinity, alignment: .leading)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
        }
        .padding(.vertical, newPara ? 16 : 10)
        .overlay(alignment: .topTrailing) {
            if hovered {
                inlineLineActions(sentence, active: active)
                    .padding(.horizontal, 6)
                    .padding(.vertical, 4)
                    .background(Color.black.opacity(0.55), in: Capsule())
                    .padding(.top, newPara ? 12 : 6)
                    .transition(.opacity)
            }
        }
        .onHover { isOver in
            hoveredIndex = isOver ? index : (hoveredIndex == index ? nil : hoveredIndex)
        }
        .contextMenu {
            contextLineActions(sentence, active: active)
        }
        .animation(reduceMotion ? nil : .easeOut(duration: 0.18), value: active)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.14), value: hovered)
    }

    private func inlineLineActions(_ sentence: ReaderTTSSentence, active: Bool) -> some View {
        HStack(spacing: 4) {
            if active {
                quickIconButton(
                    icon: "tortoise",
                    help: tts.slowReplayActive ? "恢复原速重听" : "慢听 0.8×",
                    emphasized: tts.slowReplayActive
                ) {
                    tts.replayCurrentSentence(slow: !tts.slowReplayActive)
                }
            }
            quickIconButton(icon: "highlighter", help: "划线收句") {
                highlightSentence(sentence)
            }
            quickIconButton(icon: "character.bubble", help: "给这句里的词纠音") {
                quickPronunciationSource = String(sentence.text.prefix(12))
            }
            quickIconButton(icon: "bubble.left", help: "问小夏这一句") {
                askSentence(sentence)
            }
        }
        .padding(.top, 2)
    }

    private func quickIconButton(icon: String, help: String, emphasized: Bool = false, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: icon)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(emphasized ? MacDramaPalette.spokenAmber : .white.opacity(0.78))
                .frame(width: 28, height: 28)
                .background(
                    (emphasized ? MacDramaPalette.spokenAmber.opacity(0.18) : MacDramaPalette.pillFill),
                    in: Circle()
                )
        }
        .buttonStyle(MacShuxiPressStyle())
        .help(help)
    }

    @ViewBuilder
    private func contextLineActions(_ sentence: ReaderTTSSentence, active: Bool) -> some View {
        if active {
            Button(tts.slowReplayActive ? "恢复原速" : "慢听 0.8×") {
                tts.replayCurrentSentence(slow: !tts.slowReplayActive)
            }
        }
        Button("划线收句") { highlightSentence(sentence) }
        Button("纠音…") { quickPronunciationSource = String(sentence.text.prefix(12)) }
        Button("问小夏") { askSentence(sentence) }
        Divider()
        Button("复制本句") {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(sentence.text, forType: .string)
            life.showNotice("已复制本句")
        }
    }

    // MARK: - 底部播控甲板（对齐 iOS `ShuxiDramaControlsDeck`）

    private var scrubSentenceIndex: Int {
        min(max(0, Int(scrubIndex.rounded())), max(0, tts.sentencesSnapshot.count - 1))
    }

    private var scrubPreview: String {
        guard tts.sentencesSnapshot.indices.contains(scrubSentenceIndex) else { return "" }
        let s = tts.sentencesSnapshot[scrubSentenceIndex]
        let sp = tts.speakerName(for: s)
        return ((tts.multiVoice || tts.dualVoice) && sp != "旁白") ? "[\(sp)] \(s.text)" : s.text
    }

    private var sleepActive: Bool {
        tts.sleepAtChapterEnd || tts.sleepRemainingSeconds != nil || tts.sentenceLoop
    }

    private var sleepLabel: String {
        if tts.sentenceLoop { return "单句循环" }
        if tts.sleepAtChapterEnd { return "本章止" }
        if let rem = tts.sleepRemainingSeconds {
            return "\(max(1, (rem + 59) / 60)) 分"
        }
        return "定时"
    }

    private var controlsDeck: some View {
        let total = tts.sentencesSnapshot.count
        let last = max(0, total - 1)
        let displayedIdx = scrubbing ? (scrubSentenceIndex + 1) : min(total, tts.currentSentenceIndex + 1)

        return VStack(spacing: 12) {
            if scrubbing && !scrubPreview.isEmpty {
                Text(scrubPreview)
                    .font(.system(size: 12.5, design: .serif))
                    .foregroundStyle(.white)
                    .lineLimit(2)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 14)
                    .padding(.vertical, 8)
                    .background(Color.white.opacity(0.12), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
            } else if let msg = tts.statusMessage, !msg.isEmpty {
                Text(msg)
                    .font(.system(size: 12))
                    .foregroundStyle(MacDramaPalette.spokenAmber)
                    .lineLimit(1)
            } else if tts.usingOfflineFallback {
                Button {
                    tts.retryCloudPlayback()
                } label: {
                    Text("\(tts.fallbackReason ?? "当前为离线系统音色") · 点击重试云端声线")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(MacDramaPalette.spokenAmber)
                }
                .buttonStyle(.plain)
            }

            VStack(spacing: 4) {
                MacSlimScrubber(
                    value: Binding(
                        get: { scrubbing ? min(scrubIndex, Double(last)) : Double(min(last, max(0, tts.currentSentenceIndex))) },
                        set: { scrubIndex = $0 }
                    ),
                    range: 0...Double(max(1, last)),
                    trackColor: Color.white.opacity(0.18),
                    fillColor: MacDramaPalette.spokenAmber,
                    thumbColor: Color(white: 0.96),
                    disabled: last == 0,
                    onEditingChanged: { editing in
                        if editing {
                            scrubIndex = Double(tts.currentSentenceIndex)
                            scrubbing = true
                        } else if scrubbing {
                            scrubbing = false
                            userScrolledAway = false
                            tts.jumpToSentence(scrubSentenceIndex)
                        }
                    }
                )

                HStack {
                    Text(total == 0 ? "准备中" : "\(displayedIdx) / \(total) 句")
                    if tts.slowReplayActive {
                        Text("· 慢听 0.8×")
                            .foregroundStyle(MacDramaPalette.spokenAmber)
                    }
                    Spacer()
                    let rem = tts.estimatedRemainingMinutes
                    Text(rem > 0 ? "本章约剩 \(rem) 分" : "第 \(tts.activeChapterIndex + 1) 章")
                }
                .font(.system(size: 11.5).monospacedDigit())
                .foregroundStyle(.white.opacity(0.56))
            }

            // 五键核心播控
            HStack(spacing: 28) {
                transportButton("上一章", icon: "backward.end.alt.fill", enabled: tts.canGoPrevChapter) {
                    Task { await tts.advanceChapter(delta: -1) }
                }
                transportButton("上一句", icon: "backward.end.fill", enabled: total > 0) {
                    tts.previousSentence()
                }
                Button {
                    tts.togglePlayPause()
                } label: {
                    ZStack {
                        Circle()
                            .fill(Color(white: 0.96))
                            .frame(width: 58, height: 58)
                        if tts.isBuffering {
                            ProgressView().controlSize(.small)
                        } else {
                            Image(systemName: tts.isPlaying ? "pause.fill" : "play.fill")
                                .font(.system(size: 21, weight: .semibold))
                                .foregroundStyle(MacDramaPalette.inkOnLight)
                                .offset(x: tts.isPlaying ? 0 : 1.5)
                        }
                    }
                }
                .buttonStyle(MacShuxiPressStyle(scale: 0.94))
                .help(tts.isPlaying ? "暂停（空格）" : "播放（空格）")

                transportButton("下一句", icon: "forward.end.fill", enabled: total > 0) {
                    tts.nextSentence()
                }
                transportButton("下一章", icon: "forward.end.alt.fill", enabled: tts.canGoNextChapter) {
                    Task { await tts.advanceChapter(delta: 1) }
                }
            }

            // 底部极简无框工具行：语速 / 定时 / 声优 / 更多（纠音、结束听读）
            HStack(spacing: 24) {
                Menu {
                    Picker("播放速度", selection: Binding(
                        get: { tts.playbackRate },
                        set: { tts.playbackRate = $0 }
                    )) {
                        ForEach(BookTTSPlayer.rates, id: \.self) { r in
                            Text(BookTTSPlayer.rateLabel(r)).tag(r)
                        }
                    }
                } label: {
                    deckToolLabel(
                        BookTTSPlayer.rateLabel(tts.playbackRate),
                        icon: nil,
                        emphasized: abs(tts.playbackRate - 1.0) > 0.01
                    )
                }
                .menuStyle(.borderlessButton)
                .fixedSize()

                Menu {
                    Toggle("单句循环", isOn: Binding(
                        get: { tts.sentenceLoop },
                        set: { _ in tts.toggleSentenceLoop() }
                    ))
                    Divider()
                    Button("15 分钟后停止") { tts.setSleepMinutes(15) }
                    Button("30 分钟后停止") { tts.setSleepMinutes(30) }
                    Button("60 分钟后停止") { tts.setSleepMinutes(60) }
                    Toggle("本章读完停止", isOn: Binding(
                        get: { tts.sleepAtChapterEnd },
                        set: { _ in tts.toggleSleepAtChapterEnd() }
                    ))
                    if tts.sleepAtChapterEnd || tts.sleepRemainingSeconds != nil {
                        Divider()
                        Button("取消定时") { tts.setSleepMinutes(nil) }
                    }
                } label: {
                    deckToolLabel(
                        sleepLabel,
                        icon: tts.sentenceLoop ? "repeat.1" : "moon",
                        emphasized: sleepActive
                    )
                }
                .menuStyle(.borderlessButton)
                .fixedSize()

                Button {
                    showingVoices = true
                } label: {
                    let voiceTitle = (tts.multiVoice && !tts.chapterSpeakers.isEmpty)
                        ? "声优 · \(tts.chapterSpeakers.count)"
                        : "声优"
                    deckToolLabel(voiceTitle, icon: "theatermasks")
                }
                .buttonStyle(MacShuxiPressStyle())

                Menu {
                    Button("章节目录…", systemImage: "list.bullet") { showingContents = true }
                    Button("发音词典…", systemImage: "character.bubble") { showingPronunciations = true }
                    Divider()
                    Button("结束听读", systemImage: "stop.fill", role: .destructive) {
                        tts.stop()
                        onCollapse()
                    }
                } label: {
                    deckToolLabel("更多", icon: "ellipsis")
                }
                .menuStyle(.borderlessButton)
                .fixedSize()
            }
        }
        .frame(maxWidth: 660)
        .frame(maxWidth: .infinity)
        .padding(.horizontal, 36)
        .padding(.top, 12)
        .padding(.bottom, 18)
        .onChange(of: tts.activeChapterIndex) { _, _ in scrubbing = false }
    }

    private func transportButton(_ help: String, icon: String, enabled: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: icon)
                .font(.system(size: 18, weight: .medium))
                .foregroundStyle(.white.opacity(enabled ? 0.90 : 0.25))
                .frame(width: 40, height: 40)
                .contentShape(Rectangle())
        }
        .buttonStyle(MacShuxiPressStyle())
        .disabled(!enabled)
        .help(help)
    }

    private func deckToolLabel(_ title: String, icon: String?, emphasized: Bool = false) -> some View {
        HStack(spacing: 5) {
            if let icon {
                Image(systemName: icon)
                    .font(.system(size: 12))
            }
            Text(title)
                .font(.system(size: 12.5, weight: .semibold).monospacedDigit())
        }
        .foregroundStyle(emphasized ? MacDramaPalette.spokenAmber : .white.opacity(0.76))
        .padding(.horizontal, 6)
        .frame(height: 30)
        .contentShape(Rectangle())
    }

    // MARK: - 划线与问小夏

    private func highlightSentence(_ sentence: ReaderTTSSentence) {
        guard let book = tts.activeBook else { return }
        let cfi = "epubcfi(/6/\((tts.activeChapterIndex + 1) * 2)!)"
        let chap = tts.activeChapterTitle
        Task {
            do {
                _ = try await life.addBookHighlight(bookId: book.id, cfi: cfi, quote: sentence.text, chapterTitle: chap)
                life.showNotice("已划线收句")
            } catch {
                life.showNotice("划线没存上：\(error.localizedDescription)")
            }
        }
    }

    private func askSentence(_ sentence: ReaderTTSSentence) {
        guard let book = tts.activeBook else { return }
        let ch = tts.activeChapterTitle
        let prefill = sentence.text.isEmpty
            ? "我在听《\(book.displayTitle)》\(ch.isEmpty ? "" : "「\(ch)」")，想和你聊聊"
            : "我在听《\(book.displayTitle)》\(ch.isEmpty ? "" : "「\(ch)」")，听到这句想和你聊聊：\n「\(String(sentence.text.prefix(360)))」"
        coReadingQuestion = MacReadingQuestion(
            bookId: book.id,
            bookTitle: book.displayTitle,
            chapter: ch,
            quote: sentence.text,
            initialPrefill: prefill
        )
    }
}
