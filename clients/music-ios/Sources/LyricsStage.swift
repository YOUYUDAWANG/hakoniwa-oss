import SwiftUI
#if os(macOS)
import AppKit
#else
import UIKit
#endif

struct LyricFocus: Equatable {
    var primary: Int?
    var active: Set<Int> = []
}

private enum LyricStageMotion: Equatable {
    case instant
    case follow(intervalMS: Double?)
    case seek
}

private struct LyricStageMetrics {
    #if os(macOS)
    let anchor: CGFloat = 0.50
    let sharpRange = 0.09...0.86
    let bloomPlainLines = false
    let browseTimeout: Duration = .seconds(8)
    let inactiveScale: CGFloat = 0.94
    let mainSize: CGFloat = 30
    let weight: Font.Weight = .bold
    let measureWeight: PlatformFont.Weight = .bold
    let tracking: CGFloat = -0.45
    let lineSpacing: CGFloat = 5
    let innerSpacing: CGFloat = 5
    let translationSpacing: CGFloat = 4
    let subSize: CGFloat = 17
    let rowSpacing: CGFloat = 32
    let horizontalPadding: CGFloat = 12
    #else
    let anchor: CGFloat = 0.36
    let sharpRange = 0.16...0.76
    let bloomPlainLines = true
    let browseTimeout: Duration = .seconds(4)
    let inactiveScale: CGFloat = 0.90
    let mainSize: CGFloat = 28
    let weight: Font.Weight = .bold
    let measureWeight: PlatformFont.Weight = .bold
    let tracking: CGFloat = -0.48
    let lineSpacing: CGFloat = 4.5
    let innerSpacing: CGFloat = 6
    let translationSpacing: CGFloat = 2.5
    let subSize: CGFloat = 15
    let rowSpacing: CGFloat = 30
    let horizontalPadding: CGFloat = 26
    #endif
    let vocalSize: CGFloat = 16.5
    let dotsHeight: CGFloat = 34
    let dotSize: CGFloat = 9.5
    let duetInset: CGFloat = 34
}

private struct LyricDepth: Equatable {
    let opacity: Double
    let blur: CGFloat
}

private final class LyricHeightEstimates {
    private var key = ""
    private var values: [Int: CGFloat] = [:]

    func height(for id: Int, key newKey: String, compute: () -> CGFloat) -> CGFloat {
        if newKey != key {
            key = newKey
            values.removeAll(keepingCapacity: true)
        }
        if let hit = values[id] { return hit }
        let value = compute()
        values[id] = value
        return value
    }
}

/// Synced lyrics as one stack of rows: a single layout pass decides where every row rests,
/// and system springs carry each row there, so a line change never fights a scroll view.
struct LyricsStage: View {
    @Bindable var store: YinqiStore
    var ink: LyricInkTheme = .warmWhite
    var onBrowsingChanged: (Bool) -> Void = { _ in }

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.colorSchemeContrast) private var contrast

    @State private var focus = LyricFocus()
    @State private var motion: LyricStageMotion = .instant
    @State private var hasPlaced = false
    @State private var measured: [Int: CGFloat] = [:]
    @State private var measuredWidth: CGFloat = 0
    @State private var estimates = LyricHeightEstimates()
    @State private var browseY: CGFloat?
    @State private var dragBase: CGFloat?
    @State private var dragRejected = false
    @State private var resumeToken = 0
    @State private var lastSeekAt = Date.distantPast
    @State private var tapHaptic = 0
    @GestureState private var isTouching = false
    #if os(macOS)
    @State private var hoveredRow: Int?
    #endif

    private var items: [LyricDisplayItem] { store.currentLyricItems }
    private var synced: Bool { store.currentLyrics?.synced == true }
    private var metrics: LyricStageMetrics { LyricStageMetrics() }
    private var hasDuet: Bool { items.contains(where: \.isDuet) }
    private var isBrowsing: Bool { browseY != nil }

    var body: some View {
        Group {
            if synced {
                followStage
            } else {
                staticList
            }
        }
        .onChange(of: store.currentLyricsSongID) { _, _ in resetForNewLyrics() }
        .onChange(of: items) { _, _ in resetForNewLyrics() }
        .onChange(of: store.showLyricTranslation) { _, _ in measured.removeAll(keepingCapacity: true) }
        .onDisappear { store.isLyricGestureActive = false }
        .sensoryFeedback(.selection, trigger: tapHaptic)
    }

    // MARK: - Follow stage

    private var followStage: some View {
        GeometryReader { geo in
            let size = geo.size
            let rowWidth = max(1, size.width - metrics.horizontalPadding * 2)
            let layout = makeLayout(rowWidth: rowWidth)
            scrollingRows(size: size, rowWidth: rowWidth, layout: layout, range: layout.scrollRange)
        }
    }

    // Keep the per-drag offset out of the height calculation for the full document.
    private func scrollingRows(size: CGSize, rowWidth: CGFloat, layout: LyricStageLayout, range: ClosedRange<CGFloat>) -> some View {
        GeometryReader { _ in
            let scrollY = browseY ?? followY(in: layout)
            #if os(macOS)
            // Move the stack as a unit while browsing. Follow mode retains per-line springs.
            let rowOrigin = followY(in: layout)
            #else
            let rowOrigin = scrollY
            #endif
            let anchorY = size.height * metrics.anchor
            let visible = visibleRows(layout: layout, scrollY: scrollY, anchorY: anchorY, height: size.height)
            let delays = staggerDelays(layout: layout, scrollY: scrollY, anchorY: anchorY)

            ZStack(alignment: .topLeading) {
                Color.clear
                ForEach(visible, id: \.self) { index in
                    let item = items[index]
                    row(item: item, index: index)
                        .frame(width: rowWidth, alignment: .leading)
                        .onGeometryChange(for: CGFloat.self) { proxy in
                            proxy.size.height
                        } action: { height in
                            record(height: height, for: item, rowWidth: rowWidth)
                        }
                        #if !os(macOS)
                        .modifier(LyricRowDepth(depth: depth(for: index), animate: !reduceMotion))
                        #endif
                        .scaleEffect(rowScale(index: index, item: item), anchor: item.isDuet ? .trailing : .leading)
                        .offset(x: metrics.horizontalPadding, y: layout.tops[index] - rowOrigin + anchorY)
                        .animation(rowAnimation(index: index, item: item, delays: delays), value: focus.primary)
                }
            }
            .frame(width: size.width, height: size.height, alignment: .topLeading)
            #if os(macOS)
            .offset(y: rowOrigin - scrollY)
            .frame(width: size.width, height: size.height)
            #endif
            .contentShape(Rectangle())
            .mask(edgeFade)
            .simultaneousGesture(browseGesture(layout: layout, range: range))
            #if os(macOS)
            .background {
                MacLyricScrollInput { delta in
                    guard dragBase == nil else { return }
                    let y = (browseY ?? followY(in: layout)) - delta
                    if !isBrowsing { hoveredRow = nil; onBrowsingChanged(true) }
                    browseY = min(range.upperBound, max(range.lowerBound, y))
                    resumeToken &+= 1
                }
            }
            #endif
            .overlay(alignment: .top) {
                browseCrosshair(layout: layout, scrollY: scrollY, anchorY: anchorY)
            }
            .overlay(alignment: .bottom) { followPill }
            .background { ticker }
            .onChange(of: isTouching) { _, touching in
                if !touching { endDragIfNeeded(layout: layout, velocity: 0, predicted: nil) }
            }
            .task(id: resumeToken) {
                guard isBrowsing, dragBase == nil else { return }
                try? await Task.sleep(for: metrics.browseTimeout)
                guard !Task.isCancelled, dragBase == nil else { return }
                resumeFollowing()
            }
        }
    }

    /// Resolves which line is being sung (15Hz = 66ms precision, 4x fewer AttributeGraph wakeups; word karaoke stays 60fps).
    private var ticker: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 15.0, paused: !store.player.isPlaying)) { context in
            let seconds = store.player.interpolatedPosition(at: context.date)
            let resolved = LyricModel.activeIndices(in: items, atSeconds: seconds, offsetSeconds: store.lyricOffsetSeconds)
            Color.clear
                .onChange(of: LyricFocus(primary: resolved.primary, active: resolved.active), initial: true) { _, new in
                    apply(new)
                }
        }
        .allowsHitTesting(false)
        .accessibilityHidden(true)
    }

    private func apply(_ new: LyricFocus) {
        guard new != focus || !hasPlaced else { return }
        let previous = focus.primary
        if !hasPlaced || reduceMotion {
            motion = .instant
        } else if new.primary != previous {
            let sequential = previous.map { $0 + 1 == new.primary } ?? (new.primary == firstPlayableIndex)
            let recentSeek = Date().timeIntervalSince(lastSeekAt) < 0.75
            if sequential, !recentSeek, let next = new.primary {
                let interval: Double? = {
                    guard let previous, let t0 = items[previous].startMS, let t1 = items[next].startMS else { return nil }
                    return t1 - t0
                }()
                motion = .follow(intervalMS: interval)
            } else {
                motion = .seek
            }
        }
        focus = new
        hasPlaced = true
    }

    private var firstPlayableIndex: Int? {
        items.firstIndex { !$0.isCredit && $0.startMS != nil }
    }

    private func resetForNewLyrics() {
        hasPlaced = false
        motion = .instant
        focus = LyricFocus()
        measured.removeAll()
        dragBase = nil
        dragRejected = false
        store.isLyricGestureActive = false
        if browseY != nil {
            browseY = nil
            onBrowsingChanged(false)
        }
        let resolved = LyricModel.activeIndices(
            in: items, atSeconds: store.player.position, offsetSeconds: store.lyricOffsetSeconds
        )
        apply(LyricFocus(primary: resolved.primary, active: resolved.active))
    }

    // MARK: - Layout

    private func isShown(_ item: LyricDisplayItem, index: Int) -> Bool {
        switch item.kind {
        case .interlude: focus.primary == index
        case .line(_, _, let isCredit, _, _): !isCredit
        }
    }

    private func makeLayout(rowWidth: CGFloat) -> LyricStageLayout {
        let key = "\(Int(rowWidth))-\(store.showLyricTranslation)-\(items.count)-\(store.currentLyricsSongID ?? "")"
        let heights: [CGFloat] = items.enumerated().map { index, item in
            guard isShown(item, index: index) else { return 0 }
            if case .interlude = item.kind { return metrics.dotsHeight }
            if measuredWidth == rowWidth, let hit = measured[item.id] { return hit }
            return estimates.height(for: item.id, key: key) { estimatedHeight(of: item, rowWidth: rowWidth) }
        }
        return LyricStageLayout(heights: heights, spacing: metrics.rowSpacing)
    }

    private func record(height: CGFloat, for item: LyricDisplayItem, rowWidth: CGFloat) {
        guard item.isPlayableLine, height > 0 else { return }
        if measuredWidth != rowWidth {
            measuredWidth = rowWidth
            measured.removeAll(keepingCapacity: true)
        }
        if abs((measured[item.id] ?? -1) - height) > 0.5 {
            measured[item.id] = height
        }
    }

    private func followY(in layout: LyricStageLayout) -> CGFloat {
        if let primary = focus.primary, layout.heights.indices.contains(primary), layout.heights[primary] > 0 {
            return layout.center(primary)
        }
        return layout.scrollRange.lowerBound
    }

    private func visibleRows(layout: LyricStageLayout, scrollY: CGFloat, anchorY: CGFloat, height: CGFloat) -> [Int] {
        #if os(macOS)
        let overscan = isBrowsing ? height * 0.35 : height * 0.8
        let lower = -overscan
        let upper = height + overscan
        #else
        let lower = -height * 0.8
        let upper = height * 1.8
        #endif
        // Row bottoms are monotonic even for hidden credits and interludes.
        var lo = 0
        var hi = layout.tops.count
        while lo < hi {
            let mid = (lo + hi) / 2
            if layout.tops[mid] + layout.heights[mid] <= lower + scrollY - anchorY { lo = mid + 1 }
            else { hi = mid }
        }
        var rows: [Int] = []
        for index in lo..<layout.tops.count {
            if layout.tops[index] >= upper + scrollY - anchorY { break }
            if layout.heights[index] > 0 { rows.append(index) }
        }
        return rows
    }

    private func staggerDelays(layout: LyricStageLayout, scrollY: CGFloat, anchorY: CGFloat) -> [Double] {
        #if os(macOS)
        if isBrowsing { return [] }
        #endif
        guard case .follow = motion, let primary = focus.primary else { return [] }
        let firstVisible = items.indices.first { index in
            layout.heights[index] > 0 && layout.tops[index] + layout.heights[index] - scrollY + anchorY >= 0
        } ?? 0
        return LyricModel.computeStaggerDelays(rowCount: items.count, focalIndex: primary, visibleFrom: firstVisible)
    }

    private func estimatedHeight(of item: LyricDisplayItem, rowWidth: CGFloat) -> CGFloat {
        guard case .line(let text, let translation, _, _, _) = item.kind else { return 0 }
        let width = rowWidth - (hasDuet ? metrics.duetInset : 0)
        var total = Self.textHeight(
            text, font: .systemFont(ofSize: metrics.mainSize, weight: metrics.measureWeight),
            kern: metrics.tracking, lineSpacing: metrics.lineSpacing, width: width
        )
        if store.showLyricTranslation, let translation, !translation.isEmpty {
            total += metrics.innerSpacing + Self.textHeight(
                translation, font: .systemFont(ofSize: metrics.subSize, weight: .medium),
                kern: 0, lineSpacing: metrics.translationSpacing, width: width
            )
        }
        if !item.backgroundVocals.isEmpty {
            total += metrics.innerSpacing + 2
            for vocal in item.backgroundVocals {
                total += Self.textHeight(
                    vocal.text, font: .systemFont(ofSize: metrics.vocalSize, weight: .semibold),
                    kern: 0.05, lineSpacing: 2, width: width
                ) + 2
                if store.showLyricTranslation, let sub = vocal.sub, !sub.isEmpty {
                    total += 1 + Self.textHeight(
                        sub, font: .systemFont(ofSize: max(11.5, metrics.vocalSize - 3.5), weight: .regular),
                        kern: 0, lineSpacing: 0, width: width
                    )
                }
            }
        }
        return ceil(total)
    }

    private static func textHeight(_ text: String, font: PlatformFont, kern: CGFloat, lineSpacing: CGFloat, width: CGFloat) -> CGFloat {
        let paragraph = NSMutableParagraphStyle()
        paragraph.lineSpacing = lineSpacing
        let rect = (text as NSString).boundingRect(
            with: CGSize(width: max(1, width), height: .greatestFiniteMagnitude),
            options: [.usesLineFragmentOrigin, .usesFontLeading],
            attributes: [.font: font, .kern: kern, .paragraphStyle: paragraph],
            context: nil
        )
        return ceil(rect.height)
    }

    // MARK: - Motion

    private func rowAnimation(index: Int, item: LyricDisplayItem, delays: [Double]) -> Animation? {
        #if os(macOS)
        if isBrowsing { return nil }
        #endif
        switch motion {
        case .instant:
            return nil
        case .seek:
            let spec = LyricSpringSpec.velvetSeek
            return .interpolatingSpring(mass: 1, stiffness: spec.stiffness, damping: spec.damping)
        case .follow(let intervalMS):
            let landsOnInterlude: Bool = {
                guard let primary = focus.primary, items.indices.contains(primary), case .interlude = items[primary].kind else { return false }
                return true
            }()
            let spec = LyricModel.posYSpringPolicy(isInterlude: landsOnInterlude, intervalMS: intervalMS)
            let delay = delays.indices.contains(index) ? delays[index] : 0
            return .interpolatingSpring(mass: 1, stiffness: spec.stiffness, damping: spec.damping).delay(delay)
        }
    }

    private func rowScale(index: Int, item: LyricDisplayItem) -> CGFloat {
        #if os(macOS)
        if hoveredRow == index { return 1 }
        #endif
        if isBrowsing || focus.primary == index || focus.active.contains(index) { return 1 }
        if case .interlude = item.kind { return 1 }
        return metrics.inactiveScale
    }

    private func depth(for index: Int) -> LyricDepth {
        if focus.primary == index { return LyricDepth(opacity: 1, blur: 0) }
        if focus.active.contains(index) { return LyricDepth(opacity: 0.88, blur: 0) }
        #if os(macOS)
        if hoveredRow == index { return LyricDepth(opacity: 0.94, blur: 0) }
        if isBrowsing { return LyricDepth(opacity: 0.88, blur: 0) }
        let sharp = reduceMotion || contrast == .increased
        let blurScale: CGFloat = sharp ? 0 : 1
        let distance = index - (focus.primary ?? -1)
        let (opacity, blur): (Double, CGFloat) = switch distance {
        case 1: (0.56, 1.0)
        case 2: (0.38, 1.8)
        case 3: (0.26, 2.5)
        case 4...: (0.18, 3.2)
        case -1: (0.42, 1.2)
        case -2: (0.26, 2.2)
        default: (0.16, 3.0)
        }
        return LyricDepth(opacity: contrast == .increased ? max(0.68, opacity) : opacity, blur: blur * blurScale)
        #else
        if isBrowsing { return LyricDepth(opacity: 0.84, blur: 0) }
        let sharp = reduceMotion || contrast == .increased
        let blurScale: CGFloat = sharp ? 0 : 1
        let distance = index - (focus.primary ?? -1)
        let (opacity, blur): (Double, CGFloat) = switch distance {
        case 1: (0.50, 1.0)
        case 2: (0.34, 1.8)
        case 3: (0.24, 2.6)
        case 4...: (0.16, 3.2)
        case -1: (0.36, 1.2)
        case -2: (0.22, 2.2)
        default: (0.14, 3.0)
        }
        return LyricDepth(opacity: opacity, blur: blur * blurScale)
        #endif
    }

    // MARK: - Browsing

    private func browseGesture(layout: LyricStageLayout, range: ClosedRange<CGFloat>) -> some Gesture {
        DragGesture(minimumDistance: 6)
            .updating($isTouching) { _, touching, _ in touching = true }
            .onChanged { value in
                guard !dragRejected else { return }
                if dragBase == nil {
                    guard abs(value.translation.height) > abs(value.translation.width) else {
                        dragRejected = true
                        return
                    }
                    #if os(macOS)
                    hoveredRow = nil
                    #endif
                    dragBase = browseY ?? followY(in: layout)
                    store.isLyricGestureActive = true
                    resumeToken &+= 1
                    if browseY == nil { onBrowsingChanged(true) }
                }
                guard let dragBase else { return }
                browseY = Self.rubberBand(dragBase - value.translation.height, in: range)
            }
            .onEnded { value in
                endDragIfNeeded(layout: layout, velocity: -value.velocity.height, predicted: value.predictedEndTranslation.height)
            }
    }

    private func endDragIfNeeded(layout: LyricStageLayout, velocity: CGFloat, predicted: CGFloat?) {
        dragRejected = false
        guard let base = dragBase else { return }
        dragBase = nil
        store.isLyricGestureActive = false
        let current = browseY ?? base
        let range = layout.scrollRange
        let target = min(range.upperBound, max(range.lowerBound, predicted.map { base - $0 } ?? current))
        let distance = target - current
        if abs(distance) > 0.5 {
            let relative = max(-30, min(30, Double(velocity / distance)))
            withAnimation(reduceMotion ? nil : .interpolatingSpring(mass: 1, stiffness: 80, damping: 18, initialVelocity: relative)) {
                browseY = target
            }
        }
        resumeToken &+= 1
    }

    private static func rubberBand(_ value: CGFloat, in range: ClosedRange<CGFloat>) -> CGFloat {
        if value < range.lowerBound { return range.lowerBound - (range.lowerBound - value) * 0.35 }
        if value > range.upperBound { return range.upperBound + (value - range.upperBound) * 0.35 }
        return value
    }

    private func resumeFollowing() {
        guard isBrowsing else { return }
        let spec = LyricSpringSpec.velvetSeek
        withAnimation(reduceMotion ? nil : .interpolatingSpring(mass: 1, stiffness: spec.stiffness, damping: spec.damping)) {
            browseY = nil
        }
        onBrowsingChanged(false)
    }

    private func browsedIndex(layout: LyricStageLayout, scrollY: CGFloat) -> Int? {
        guard !items.isEmpty else { return nil }
        var bestIdx: Int?
        var bestDist = CGFloat.greatestFiniteMagnitude
        for index in items.indices where items[index].startSeconds != nil {
            let center = layout.tops[index] + layout.heights[index] * 0.5
            let dist = abs(center - scrollY)
            if dist < bestDist {
                bestDist = dist
                bestIdx = index
            }
        }
        return bestIdx
    }

    @ViewBuilder
    private func browseCrosshair(layout: LyricStageLayout, scrollY: CGFloat, anchorY: CGFloat) -> some View {
        if isBrowsing,
           let targetIdx = browsedIndex(layout: layout, scrollY: scrollY),
           let targetSecs = items[targetIdx].startSeconds {
            let targetItem = items[targetIdx]
            let displaySecs = max(0, targetSecs - store.lyricOffsetSeconds)
            HStack(spacing: 8) {
                LinearGradient(
                    colors: [.clear, ink.primaryColor.opacity(0.24), ink.primaryColor.opacity(0.14)],
                    startPoint: .leading,
                    endPoint: .trailing
                )
                .frame(height: 0.75)
                .allowsHitTesting(false)

                Button {
                    seek(to: targetItem, index: targetIdx)
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "play.fill")
                            .font(.system(size: 8.5, weight: .bold))
                        Text(formatDuration(displaySecs))
                            .font(.system(size: 11, weight: .semibold).monospacedDigit())
                    }
                    .foregroundStyle(ink.primaryColor.opacity(0.92))
                    .padding(.horizontal, 9)
                    .padding(.vertical, 4)
                    .background(ink.primaryColor.opacity(0.14), in: .capsule)
                    .overlay(Capsule().strokeBorder(ink.primaryColor.opacity(0.20), lineWidth: 0.5))
                }
                .buttonStyle(.plain)
                .accessibilityLabel("跳转到 \(formatDuration(displaySecs))")
            }
            .padding(.horizontal, metrics.horizontalPadding * 0.7)
            .offset(y: max(18, anchorY - 12))
            #if os(iOS)
            .sensoryFeedback(.selection, trigger: targetIdx)
            #endif
            .transition(.opacity)
        }
    }

    @ViewBuilder
    private var followPill: some View {
        if isBrowsing {
            Button {
                tapHaptic += 1
                resumeFollowing()
            } label: {
                Label("回到当前句", systemImage: "arrow.uturn.backward")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(ink.primaryColor)
                    .padding(.horizontal, 14)
                    .padding(.vertical, 8)
                    .glassEffect(.regular.interactive(), in: .capsule)
            }
            .buttonStyle(.plain)
            .padding(.bottom, 12)
            .transition(.opacity)
        }
    }

    // MARK: - Rows

    @ViewBuilder
    private func row(item: LyricDisplayItem, index: Int) -> some View {
        switch item.kind {
        case .interlude(let untilMS):
            TimelineView(.animation(paused: !store.player.isPlaying)) { context in
                let secs = store.player.interpolatedPosition(at: context.date)
                let pulse = (store.currentAudioIntel?.songID == store.player.current?.id)
                    ? (store.currentAudioIntel?.beatPulse(at: secs) ?? 0)
                    : 0
                HakoniwaInterludeDots(
                    startMS: item.startMS ?? 0,
                    untilMS: untilMS,
                    nowMS: (secs + store.lyricOffsetSeconds) * 1000,
                    ink: ink,
                    dotSize: metrics.dotSize,
                    alignment: .leading,
                    reduceMotion: reduceMotion,
                    beatPulse: pulse
                )
            }
            .frame(height: metrics.dotsHeight)

        case .line(let text, let translation, _, let duet, let words):
            let isActive = focus.primary == index || focus.active.contains(index)
            let timed = !words.isEmpty || !item.backgroundVocals.isEmpty
            HStack(spacing: 0) {
                if duet { Spacer(minLength: metrics.duetInset) }
                Group {
                    // Keep the same row alive across focus changes. Swapping the entire
                    // timeline for a static row would fade a second copy in mid-spring.
                    if timed {
                        TimelineView(.animation(paused: !isActive || !store.player.isPlaying)) { context in
                            lineBody(
                                item: item, text: text, translation: translation, duet: duet, words: words,
                                index: index, isActive: isActive, nowMS: isActive ? nowMS(at: context.date) : 0
                            )
                        }
                    } else {
                        lineBody(
                            item: item, text: text, translation: translation, duet: duet, words: words,
                            index: index, isActive: isActive, nowMS: 0
                        )
                    }
                }
                // A tap gesture, not a Button: the row travels with the finger while browsing,
                // and a Button would read the lift at the end of a drag as a press.
                .onTapGesture { seek(to: item, index: index) }
                #if os(macOS)
                .accessibilityHint("跳转到这一句")
                .onHover { inside in
                    guard !isBrowsing else { return }
                    if inside { hoveredRow = index }
                    else if hoveredRow == index { hoveredRow = nil }
                }
                #endif
                .contextMenu { lyricContextMenu(text: text, translation: translation) }
                .accessibilityAddTraits(.isButton)
                if !duet && hasDuet { Spacer(minLength: metrics.duetInset) }
            }
        }
    }

    private func seek(to item: LyricDisplayItem, index: Int) {
        guard dragBase == nil, let seconds = item.startSeconds else { return }
        tapHaptic += 1
        lastSeekAt = Date()
        store.player.seek(to: max(0, seconds - store.lyricOffsetSeconds))
        motion = reduceMotion ? .instant : .seek
        focus = LyricFocus(primary: index, active: [index])
        resumeFollowing()
    }

    private func nowMS(at date: Date) -> Double {
        (store.player.interpolatedPosition(at: date) + store.lyricOffsetSeconds) * 1000
    }

    private func lineBody(
        item: LyricDisplayItem,
        text: String,
        translation: String?,
        duet: Bool,
        words: [LyricWord],
        index: Int,
        isActive: Bool,
        nowMS: Double
    ) -> some View {
        let alignment: HorizontalAlignment = duet ? .trailing : .leading
        let textAlignment: TextAlignment = duet ? .trailing : .leading
        return VStack(alignment: alignment, spacing: metrics.innerSpacing) {
            Group {
                if item.hasRuby {
                    RubyLyricFlowView(
                        segments: item.rubySegments,
                        font: .system(size: metrics.mainSize, weight: metrics.weight),
                        fontSize: metrics.mainSize,
                        tracking: metrics.tracking,
                        alignment: alignment,
                        color: ink.primaryColor,
                        rubyColor: ink.primaryColor.opacity(isActive ? 0.78 : 0.56),
                        words: words,
                        lineStartMS: item.startMS,
                        nowMS: nowMS,
                        isActive: isActive,
                        reduceMotion: reduceMotion
                    )
                } else if !words.isEmpty || (isActive && metrics.bloomPlainLines) {
                    HakoniwaActiveLyricText(
                        text: text,
                        words: words,
                        lineStartMS: item.startMS,
                        lineEndMS: item.endMS,
                        nowMS: nowMS,
                        font: .system(size: metrics.mainSize, weight: metrics.weight),
                        fontSize: metrics.mainSize,
                        tracking: metrics.tracking,
                        lineSpacing: metrics.lineSpacing,
                        alignment: textAlignment,
                        ink: ink,
                        singing: isActive,
                        reduceMotion: reduceMotion
                    )
                } else {
                    Text(verbatim: text)
                        .font(.system(size: metrics.mainSize, weight: metrics.weight))
                        .tracking(metrics.tracking)
                        .lineSpacing(metrics.lineSpacing)
                        .foregroundStyle(ink.primaryColor)
                        .multilineTextAlignment(textAlignment)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }

            if store.showLyricTranslation, let translation, !translation.isEmpty {
                Text(verbatim: translation)
                    .font(.system(size: metrics.subSize, weight: .medium))
                    .lineSpacing(metrics.translationSpacing)
                    #if os(macOS)
                    .foregroundStyle(ink.primaryColor)
                    .opacity(contrast == .increased ? 0.94 : 0.75)
                    #else
                    .foregroundStyle(ink.translationColor)
                    #endif
                    .multilineTextAlignment(textAlignment)
                    .fixedSize(horizontal: false, vertical: true)
            }

            if !item.backgroundVocals.isEmpty {
                HakoniwaBackgroundVocalsStack(
                    vocals: item.backgroundVocals,
                    nowMS: nowMS,
                    isRowActive: isActive,
                    alignment: alignment,
                    textAlignment: textAlignment,
                    ink: ink,
                    fontSize: metrics.vocalSize,
                    showTranslation: store.showLyricTranslation,
                    reduceMotion: reduceMotion
                )
            }
        }
        .frame(maxWidth: .infinity, alignment: duet ? .trailing : .leading)
        #if os(macOS)
        .modifier(LyricRowDepth(depth: depth(for: index), animate: !reduceMotion && !isBrowsing))
        #endif
        .contentShape(Rectangle())
    }

    // MARK: - Unsynced lyrics

    private var staticList: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: metrics.rowSpacing) {
                ForEach(items) { item in
                    if case .line(let text, let translation, let isCredit, _, _) = item.kind {
                        VStack(alignment: .leading, spacing: metrics.innerSpacing) {
                            Text(verbatim: text)
                                .font(.system(size: isCredit ? 13.5 : metrics.mainSize, weight: isCredit ? .medium : metrics.weight))
                                .tracking(isCredit ? 0 : metrics.tracking)
                                .lineSpacing(metrics.lineSpacing)
                                .foregroundStyle(ink.primaryColor.opacity(isCredit ? 0.45 : 0.92))
                            if store.showLyricTranslation, let translation, !translation.isEmpty, !isCredit {
                                Text(verbatim: translation)
                                    .font(.system(size: metrics.subSize, weight: .medium))
                                    .lineSpacing(metrics.translationSpacing)
                                    .foregroundStyle(ink.translationColor)
                            }
                            if !isCredit && !item.backgroundVocals.isEmpty {
                                HakoniwaBackgroundVocalsStack(
                                    vocals: item.backgroundVocals,
                                    nowMS: 0,
                                    isRowActive: false,
                                    alignment: .leading,
                                    textAlignment: .leading,
                                    ink: ink,
                                    fontSize: metrics.vocalSize,
                                    showTranslation: store.showLyricTranslation,
                                    reduceMotion: reduceMotion
                                )
                            }
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .contextMenu {
                            if !isCredit {
                                lyricContextMenu(text: text, translation: translation)
                            }
                        }
                    }
                }
            }
            .padding(.horizontal, metrics.horizontalPadding)
            .padding(.vertical, 96)
        }
        .scrollIndicators(.hidden)
        .mask(edgeFade)
        .onScrollPhaseChange { _, phase in
            store.isLyricGestureActive = phase == .interacting || phase == .decelerating
        }
    }

    @ViewBuilder
    private func lyricContextMenu(text: String, translation: String?) -> some View {
        #if os(iOS)
        Button {
            store.pendingArtLyricSeed = text
        } label: {
            Label("为这一句画曲绘", systemImage: "sparkles")
        }
        #endif
        Button {
            saveLyricPostcard(text: text, translation: translation)
        } label: {
            Label("存为歌词明信片", systemImage: "photo.on.rectangle")
        }
        Button {
            let full = (store.showLyricTranslation && !(translation?.isEmpty ?? true))
                ? "\(text)\n\(translation!)"
                : text
            #if os(macOS)
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(full, forType: .string)
            #else
            UIPasteboard.general.string = full
            store.showToast("已复制歌词")
            #endif
        } label: {
            Label("复制这句歌词", systemImage: "doc.on.doc")
        }
    }

    private func saveLyricPostcard(text: String, translation: String?) {
        guard let song = store.player.current else { return }
        let sub = store.showLyricTranslation ? translation : nil
        let artURL = store.currentPortraitSongArtImages.first.flatMap { store.library.http.absoluteURL(path: $0.url) }
            ?? store.currentSongArtImages.first.flatMap { store.library.http.absoluteURL(path: $0.url) }
        Task {
            var backdrop: PlatformImage? = nil
            if let artURL {
                backdrop = try? await store.library.imagePipeline.image(for: artURL)
            }
            if backdrop == nil {
                backdrop = store.player.artwork
            }
            guard let rendered = LyricPostcardRenderer.render(
                lyric: text,
                translation: sub,
                title: song.title,
                artist: song.artist,
                backdrop: backdrop,
                palette: store.player.artworkPalette
            ) else {
                store.showToast("生成明信片失败")
                return
            }
            #if os(iOS)
            SongArtPhotoSaver.save(rendered) { ok in
                store.showToast(ok ? "歌词明信片已存到相册" : "保存失败，请检查相册权限")
            }
            #else
            // 桌面：不自动落盘，交给保存面板由用户选位置。
            let panel = NSSavePanel()
            panel.allowedContentTypes = [.png]
            panel.canCreateDirectories = true
            panel.nameFieldStringValue = "歌词明信片 - \(song.title).png"
            guard panel.runModal() == .OK, let target = panel.url else { return }
            guard let tiff = rendered.tiffRepresentation,
                  let bitmap = NSBitmapImageRep(data: tiff),
                  let png = bitmap.representation(using: .png, properties: [:]) else {
                store.showToast("保存明信片失败")
                return
            }
            do {
                try png.write(to: target)
                store.showToast("歌词明信片已保存")
            } catch {
                store.showToast("保存明信片失败")
            }
            #endif
        }
    }


    private var edgeFade: some View {
        LinearGradient(
            stops: [
                .init(color: .clear, location: 0.0),
                .init(color: .black, location: metrics.sharpRange.lowerBound),
                .init(color: .black, location: metrics.sharpRange.upperBound),
                .init(color: .clear, location: 0.98)
            ],
            startPoint: .top,
            endPoint: .bottom
        )
    }
}

private struct LyricRowDepth: ViewModifier {
    let depth: LyricDepth
    let animate: Bool

    func body(content: Content) -> some View {
        content
            .compositingGroup()
            .opacity(depth.opacity)
            .blur(radius: depth.blur)
            .animation(animate ? .easeOut(duration: 0.24) : nil, value: depth)
    }
}

/// Renders a borderless 9:16 editorial lyric postcard (`1080×1920`) using Song Art or blurred cover artwork.
@MainActor
enum LyricPostcardRenderer {
    static func render(
        lyric: String,
        translation: String?,
        title: String,
        artist: String,
        backdrop: PlatformImage?,
        palette: ArtworkPalette
    ) -> PlatformImage? {
        let canvas = CGSize(width: 540, height: 960)
        let view = ZStack(alignment: .bottomLeading) {
            if let backdrop {
                #if os(iOS)
                Image(uiImage: backdrop)
                    .resizable()
                    .scaledToFill()
                    .frame(width: canvas.width, height: canvas.height)
                    .clipped()
                #else
                Image(nsImage: backdrop)
                    .resizable()
                    .scaledToFill()
                    .frame(width: canvas.width, height: canvas.height)
                    .clipped()
                #endif
            } else {
                let colors = palette.meshColors.count >= 3
                    ? [palette.meshColors[0], palette.meshColors[4], palette.meshColors[8]]
                    : [Color(red: 0.14, green: 0.18, blue: 0.28), Color(red: 0.08, green: 0.08, blue: 0.10)]
                LinearGradient(
                    colors: colors,
                    startPoint: .topLeading,
                    endPoint: .bottomTrailing
                )
            }
            LinearGradient(
                stops: [
                    .init(color: .clear, location: 0.36),
                    .init(color: Color.black.opacity(0.46), location: 0.72),
                    .init(color: Color.black.opacity(0.76), location: 1.0)
                ],
                startPoint: .top,
                endPoint: .bottom
            )
            VStack(alignment: .leading, spacing: 14) {
                Text(lyric)
                    .font(.custom("HiraginoMinchoProN-W6", size: 30))
                    .foregroundStyle(Color(red: 255 / 255, green: 253 / 255, blue: 248 / 255))
                    .lineSpacing(8)
                    .shadow(color: .black.opacity(0.55), radius: 12, y: 2)
                if let translation, !translation.isEmpty {
                    Text(translation)
                        .font(.system(size: 16, weight: .medium))
                        .foregroundStyle(.white.opacity(0.82))
                        .lineSpacing(4)
                }
                Rectangle()
                    .fill(.white.opacity(0.24))
                    .frame(width: 36, height: 1)
                    .padding(.top, 6)
                Text(artist.isEmpty ? title : "\(title) · \(artist)")
                    .font(.system(size: 13.5, weight: .medium))
                    .foregroundStyle(.white.opacity(0.76))
                    .lineLimit(1)
            }
            .padding(.horizontal, 44)
            .padding(.bottom, 72)
        }
        .frame(width: canvas.width, height: canvas.height)
        .clipped()

        let renderer = ImageRenderer(content: view)
        renderer.scale = 2.0 // 1080 × 1920 crisp Full HD portrait
        #if os(iOS)
        return renderer.uiImage
        #else
        return renderer.nsImage
        #endif
    }
}
