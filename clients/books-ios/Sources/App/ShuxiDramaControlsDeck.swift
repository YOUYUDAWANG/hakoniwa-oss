import SwiftUI

enum ShuxiDramaPalette {
    static let backdropBase = Color(red: 20 / 255, green: 19 / 255, blue: 18 / 255)
    static let spokenAmber = Color(red: 240 / 255, green: 179 / 255, blue: 90 / 255)
    static let inkOnLight = Color(red: 22 / 255, green: 21 / 255, blue: 19 / 255)
    static let pillFill = Color.white.opacity(0.11)
}

extension BookTTSPlayer {
    nonisolated static func rateLabel(_ rate: Double) -> String {
        rate.formatted(.number.precision(.fractionLength(0...2)).locale(Locale(identifier: "en_US_POSIX"))) + "×"
    }
}

struct ShuxiDramaControlsDeck: View {
    @Bindable var tts: BookTTSPlayer
    let onOpenVoices: () -> Void

    @State private var scrubbing = false
    @State private var scrubIndex: Double = 0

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

    private var scrubSentenceIndex: Int {
        min(max(0, Int(scrubIndex.rounded())), max(0, tts.sentencesSnapshot.count - 1))
    }

    private var scrubPreview: String {
        guard tts.sentencesSnapshot.indices.contains(scrubSentenceIndex) else { return "" }
        let s = tts.sentencesSnapshot[scrubSentenceIndex]
        let sp = tts.speakerName(for: s)
        return ((tts.multiVoice || tts.dualVoice) && sp != "旁白") ? "[\(sp)] \(s.text)" : s.text
    }

    var body: some View {
        let total = tts.sentencesSnapshot.count
        let displayedIdx = scrubbing ? (scrubSentenceIndex + 1) : min(total, tts.currentIndex + 1)

        VStack(spacing: 10) {
            if scrubbing && !scrubPreview.isEmpty {
                Text(scrubPreview)
                    .font(.system(size: 12.5))
                    .foregroundStyle(.white)
                    .lineLimit(2)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 12)
                    .padding(.vertical, 8)
                    .background(Color.white.opacity(0.12), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                    .transition(.opacity)
            } else if let err = tts.errorMessage, !err.isEmpty {
                Text(err).font(.caption).foregroundStyle(ShuxiDramaPalette.spokenAmber).lineLimit(1)
            } else if tts.usingOfflineFallback {
                Button {
                    HibiHaptics.light()
                    tts.retryCloudPlayback()
                } label: {
                    let why = tts.fallbackReason ?? "当前为离线系统音色"
                    Text("\(why) · 点击重试云端")
                        .font(.caption.weight(.medium))
                        .foregroundStyle(ShuxiDramaPalette.spokenAmber)
                }
                .buttonStyle(.plain)
            }

            VStack(spacing: 0) {
                sentenceScrubber
                HStack {
                    Text(total == 0 ? "准备中" : "\(displayedIdx) / \(total) 句")
                    Spacer()
                    let rem = tts.estimatedRemainingMinutes
                    Text(rem > 0 ? "本章约剩 \(rem) 分" : (tts.activeChapterTitle.isEmpty ? "" : "第 \(tts.activeChapterIndex + 1) 章"))
                }
                .font(.caption.monospacedDigit())
                .foregroundStyle(Color.white.opacity(0.58))
            }

            HStack(spacing: 0) {
                transport("上一章", "backward.end.alt.fill", enabled: tts.canGoPrevChapter) {
                    HibiHaptics.light()
                    tts.prevChapter()
                }
                transport("上一句", "backward.end.fill", enabled: total > 0) {
                    HibiHaptics.selection()
                    tts.prevSentence()
                }
                Button {
                    HibiHaptics.light()
                    tts.togglePlayPause()
                } label: {
                    ZStack {
                        Circle().fill(Color(white: 0.96)).frame(width: 62, height: 62)
                        if tts.isBuffering {
                            ProgressView().tint(ShuxiDramaPalette.inkOnLight)
                        } else {
                            Image(systemName: tts.isPlaying ? "pause.fill" : "play.fill")
                                .font(.system(size: 22, weight: .semibold))
                                .foregroundStyle(ShuxiDramaPalette.inkOnLight)
                                .offset(x: tts.isPlaying ? 0 : 1.2)
                        }
                    }
                    .frame(width: 72, height: 62)
                }
                .accessibilityLabel(tts.isPlaying ? "暂停" : "播放")

                transport("下一句", "forward.end.fill", enabled: total > 0) {
                    HibiHaptics.selection()
                    tts.nextSentence()
                }
                transport("下一章", "forward.end.alt.fill", enabled: tts.canGoNextChapter) {
                    HibiHaptics.light()
                    tts.nextChapter()
                }
            }
            .buttonStyle(.plain)

            HStack(spacing: 4) {
                Menu {
                    Picker("播放速度", selection: Binding(get: { tts.rate }, set: tts.setRate)) {
                        ForEach(BookTTSPlayer.rates, id: \.self) { r in
                            Text(BookTTSPlayer.rateLabel(r)).tag(r)
                        }
                    }
                } label: {
                    toolLabel(BookTTSPlayer.rateLabel(tts.rate), emphasized: abs(tts.rate - 1.0) > 0.01)
                }
                .accessibilityLabel("播放速度")
                .accessibilityValue(BookTTSPlayer.rateLabel(tts.rate))

                Menu {
                    Toggle("单句循环", isOn: Binding(get: { tts.sentenceLoop }, set: { _ in tts.toggleSentenceLoop() }))
                    Divider()
                    Button("15 分钟后停止") { tts.setSleepMinutes(15) }
                    Button("30 分钟后停止") { tts.setSleepMinutes(30) }
                    Button("60 分钟后停止") { tts.setSleepMinutes(60) }
                    Toggle("本章读完停止", isOn: Binding(get: { tts.sleepAtChapterEnd }, set: { _ in tts.toggleSleepAtChapterEnd() }))
                    if tts.sleepAtChapterEnd || tts.sleepRemainingSeconds != nil {
                        Button("取消定时") { tts.setSleepMinutes(nil) }
                    }
                } label: {
                    toolLabel(sleepLabel, icon: tts.sentenceLoop ? "repeat.1" : "moon", emphasized: sleepActive)
                }

                Button {
                    HibiHaptics.light()
                    tts.precacheUpcomingChapters(count: 3)
                } label: {
                    let label = tts.precaching ? (tts.precacheProgressText.isEmpty ? "缓存中" : tts.precacheProgressText) : "缓存"
                    toolLabel(label, icon: "arrow.down.circle", emphasized: tts.precaching)
                }
                .buttonStyle(.plain)

                Button {
                    HibiHaptics.light()
                    onOpenVoices()
                } label: {
                    toolLabel("声优", icon: "theatermasks")
                }
                .buttonStyle(.plain)
            }
        }
        .padding(.horizontal, 20)
        .padding(.top, 10)
        .padding(.bottom, 8)
        .onChange(of: tts.activeChapterIndex) { _, _ in scrubbing = false }
    }

    private func transport(_ label: String, _ icon: String, enabled: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: icon)
                .font(.system(size: 18, weight: .medium))
                .foregroundStyle(Color.white.opacity(enabled ? 0.92 : 0.28))
                .frame(maxWidth: .infinity, minHeight: 44)
                .contentShape(Rectangle())
        }
        .disabled(!enabled)
        .accessibilityLabel(label)
    }

    private var sentenceScrubber: some View {
        let last = max(0, tts.sentencesSnapshot.count - 1)
        return DramaCapsuleScrubber(
            value: Binding(
                get: { scrubbing ? min(scrubIndex, Double(last)) : Double(min(last, max(0, tts.currentIndex))) },
                set: { scrubIndex = $0 }
            ),
            maxValue: Double(max(1, last)),
            disabled: last == 0,
            onEditingChanged: { editing in
                if editing {
                    scrubIndex = Double(tts.currentIndex)
                    scrubbing = true
                } else if scrubbing {
                    scrubbing = false
                    tts.jumpToSentence(index: scrubSentenceIndex, scrollReader: true)
                }
            }
        )
        .accessibilityLabel("本章台词进度")
        .accessibilityValue(tts.totalSentences == 0 ? "准备中" : "第 \(tts.currentIndex + 1) 句，共 \(tts.totalSentences) 句")
        .accessibilityAdjustableAction { direction in
            let delta = direction == .increment ? 1 : -1
            tts.jumpToSentence(index: max(0, min(last, tts.currentIndex + delta)), scrollReader: true)
        }
    }

    private func toolLabel(_ text: String, icon: String? = nil, emphasized: Bool = false) -> some View {
        HStack(spacing: 4) {
            if let icon { Image(systemName: icon).font(.subheadline) }
            Text(text).font(.subheadline.weight(.semibold)).monospacedDigit().lineLimit(1).minimumScaleFactor(0.82)
        }
        .foregroundStyle(emphasized ? ShuxiDramaPalette.spokenAmber : Color.white.opacity(0.84))
        .frame(maxWidth: .infinity, minHeight: 44)
        .contentShape(Rectangle())
    }
}

/// 音栖风 3pt 纤细胶囊进度滑轨（替代原生粗重 Slider，对齐 `ReaderProgressScrubber`）。
struct DramaCapsuleScrubber: View {
    @Binding var value: Double
    var maxValue: Double
    var isRTL: Bool = false
    var trackColor: Color = Color.white.opacity(0.18)
    var fillColor: Color = ShuxiDramaPalette.spokenAmber
    var thumbColor: Color = Color(white: 0.96)
    var disabled: Bool = false
    var onEditingChanged: (Bool) -> Void

    @State private var dragging = false

    private var ratio: Double {
        guard maxValue > 0 else { return 0 }
        return min(max(value / maxValue, 0), 1)
    }

    var body: some View {
        GeometryReader { geo in
            let w = max(1, geo.size.width)
            let visualRatio = isRTL ? (1 - ratio) : ratio
            let thumbX = visualRatio * w
            let trackH: CGFloat = dragging ? 4.5 : 3
            let thumbD: CGFloat = dragging ? 16 : 11

            ZStack(alignment: .leading) {
                Capsule()
                    .fill(trackColor)
                    .frame(height: trackH)

                Capsule()
                    .fill(fillColor.opacity(disabled ? 0.35 : 0.94))
                    .frame(width: max(trackH, ratio * w), height: trackH)
                    .frame(maxWidth: .infinity, alignment: isRTL ? .trailing : .leading)

                if !disabled {
                    Circle()
                        .fill(thumbColor)
                        .frame(width: thumbD, height: thumbD)
                        .shadow(color: .black.opacity(dragging ? 0.42 : 0.22), radius: dragging ? 5 : 2.5, x: 0, y: 1.5)
                        .position(x: min(max(thumbX, thumbD / 2), w - thumbD / 2), y: geo.size.height / 2)
                }
            }
            .frame(maxHeight: .infinity)
            .contentShape(Rectangle())
            .animation(.spring(response: 0.22, dampingFraction: 0.78), value: dragging)
            .gesture(
                DragGesture(minimumDistance: 0)
                    .onChanged { g in
                        guard !disabled else { return }
                        if !dragging {
                            dragging = true
                            onEditingChanged(true)
                            HibiHaptics.light()
                        }
                        let raw = min(max(Double(g.location.x / w), 0), 1)
                        let f = isRTL ? (1 - raw) : raw
                        value = f * maxValue
                    }
                    .onEnded { g in
                        guard !disabled else { return }
                        let raw = min(max(Double(g.location.x / w), 0), 1)
                        let f = isRTL ? (1 - raw) : raw
                        value = f * maxValue
                        dragging = false
                        onEditingChanged(false)
                        HibiHaptics.selection()
                    }
            )
        }
        .frame(height: 36)
        .accessibilityElement(children: .ignore)
    }
}
