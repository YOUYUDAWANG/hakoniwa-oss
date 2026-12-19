import SwiftUI

// MARK: - Native 60/120fps Hakoniwa Velvet Optical TextRenderer (Soft-Edge Ink Sweep + Lift + Warm Halo)

struct LyricWordIndexAttribute: TextAttribute {
    let index: Int
}

/// A timed word may wrap or change fonts. Its runs share a single feathered edge.
struct LyricWordSweep {
    var width: CGFloat = 0
    var offset: CGFloat = 0

    mutating func edge(progress: Double, runWidth: CGFloat, characterCount: Int) -> ClosedRange<CGFloat> {
        let soft = min(0.38, max(0.20, 0.42 / sqrt(Double(max(1, characterCount)))))
        let feather = min(width * CGFloat(soft), 32)
        let center = CGFloat(progress) * (width + 2 * feather) - feather - offset
        offset += runWidth
        return (center - feather)...(center + feather)
    }
}

struct HakoniwaWordSweepRenderer: TextRenderer {
    let states: [WordMotionState]
    let charCounts: [Int]
    let fontSize: CGFloat
    let ink: LyricInkTheme
    let showsOpticalShadows: Bool
    let reduceMotion: Bool

    func draw(layout: Text.Layout, in context: inout GraphicsContext) {
        var sweeps = Array(repeating: LyricWordSweep(), count: states.count)
        for line in layout {
            for run in line {
                guard let idx = run[LyricWordIndexAttribute.self]?.index, sweeps.indices.contains(idx),
                      states[idx].progress > 0, states[idx].progress < 1 else { continue }
                sweeps[idx].width += run.typographicBounds.rect.width
            }
        }
        for line in layout {
            for run in line {
                guard let idx = run[LyricWordIndexAttribute.self]?.index, states.indices.contains(idx) else {
                    context.draw(run, options: .disablesSubpixelQuantization)
                    continue
                }
                let state = states[idx]
                let bounds = run.typographicBounds.rect
                #if os(macOS)
                let liftY: CGFloat = reduceMotion ? 0 : -CGFloat(state.lift) * fontSize * 0.068
                let unlitOpacity = 0.40
                let totalScale: CGFloat = reduceMotion ? 1.0 : 1.0 + CGFloat(state.glow) * 0.028
                let pivot = CGPoint(x: bounds.midX, y: bounds.minY + bounds.height * 0.78)
                #else
                let liftY: CGFloat = reduceMotion ? 0 : -CGFloat(state.lift) * fontSize * 0.105
                let unlitOpacity = ink.unlitOpacity
                let totalScale: CGFloat = reduceMotion ? 1.0 : 1.0 + CGFloat(state.glow) * 0.042
                let pivot = CGPoint(x: bounds.midX, y: bounds.minY + bounds.height * 0.78)
                #endif

                func applyRunTransform(_ ctx: inout GraphicsContext) {
                    if abs(liftY) > 0.01 {
                        ctx.translateBy(x: 0, y: liftY)
                    }
                    if abs(totalScale - 1.0) > 0.001 {
                        ctx.translateBy(x: pivot.x, y: pivot.y)
                        ctx.scaleBy(x: totalScale, y: totalScale)
                        ctx.translateBy(x: -pivot.x, y: -pivot.y)
                    }
                }

                func applyLitOptics(_ ctx: inout GraphicsContext) {
                    guard showsOpticalShadows else { return }
                    #if os(macOS)
                    if state.glow > 0.02 && !reduceMotion {
                        ctx.addFilter(.shadow(color: ink.glowColor.opacity(0.26 * state.glow), radius: 8 + CGFloat(state.glow) * 8))
                    }
                    #else
                    ctx.addFilter(.shadow(color: ink.shadowColor, radius: 10, x: 0, y: 2))
                    if ink == .warmWhite {
                        let haloOpacity = 0.16 + state.glow * 0.42
                        let haloRadius: CGFloat = 10 + CGFloat(state.glow) * 16
                        ctx.addFilter(.shadow(color: ink.glowColor.opacity(haloOpacity), radius: haloRadius))
                    } else if state.glow > 0.02 {
                        ctx.addFilter(.shadow(color: ink.glowColor.opacity(0.28 + state.glow * 0.32), radius: 8 + CGFloat(state.glow) * 8))
                    }
                    #endif
                }

                let edge: ClosedRange<CGFloat>
                if state.progress >= 1 {
                    edge = bounds.width...bounds.width
                } else if state.progress <= 0 {
                    edge = 0...0
                } else {
                    edge = sweeps[idx].edge(
                        progress: state.progress, runWidth: bounds.width,
                        characterCount: charCounts.indices.contains(idx) ? charCounts[idx] : 1
                    )
                }
                if edge.lowerBound >= bounds.width {
                    var lit = context
                    applyRunTransform(&lit)
                    applyLitOptics(&lit)
                    lit.draw(run, options: .disablesSubpixelQuantization)
                    continue
                }

                var base = context
                applyRunTransform(&base)
                base.opacity = unlitOpacity
                #if !os(macOS)
                if showsOpticalShadows {
                    base.addFilter(.shadow(color: ink.shadowColor.opacity(0.45), radius: 8, x: 0, y: 1.5))
                }
                #endif
                base.draw(run, options: .disablesSubpixelQuantization)
                guard edge.upperBound > 0 else { continue }

                let startPt = CGPoint(x: bounds.minX + edge.lowerBound, y: bounds.midY)
                let endPt = CGPoint(x: bounds.minX + edge.upperBound, y: bounds.midY)

                var litCtx = context
                applyRunTransform(&litCtx)
                let maskRect = bounds.insetBy(dx: -18, dy: -16)
                litCtx.drawLayer { layer in
                    applyLitOptics(&layer)
                    layer.draw(run, options: .disablesSubpixelQuantization)

                    layer.blendMode = .destinationIn
                    layer.fill(
                        Path(maskRect),
                        with: .linearGradient(
                            Gradient(colors: [.black, .clear]),
                            startPoint: startPt,
                            endPoint: endPt
                        )
                    )
                }
            }
        }
    }
}

/// 1:1 port of Hakoniwa `sp-lyric-line-bloom` (`space-music.css:610-616`) for standard line-timed LRC without word timing:
/// gentle 380ms velvet optical focus bloom (opacity 0.54->1, translateY +3->0, blur 1->0) instead of cheesy fake KTV wipes.
struct HakoniwaLineBloomText: View {
    let text: String
    let bloomKey: String
    let font: Font
    let tracking: CGFloat
    let lineSpacing: CGFloat
    let alignment: TextAlignment
    let ink: LyricInkTheme
    var reduceMotion: Bool = false
    var showsOpticalShadows = true
    var lineLimit: Int? = nil

    @State private var bloomed = false

    var body: some View {
        Text(verbatim: text)
            .font(font)
            .tracking(tracking)
            .lineSpacing(lineSpacing)
            .foregroundStyle(ink.primaryColor)
            .multilineTextAlignment(alignment)
            .shadow(color: showsOpticalShadows ? ink.shadowColor : .clear, radius: 10, y: 2)
            .shadow(
                color: showsOpticalShadows && ink == .warmWhite ? ink.glowColor.opacity(0.16) : .clear,
                radius: 10
            )
            .opacity(reduceMotion || bloomed ? 1.0 : 0.54)
            .offset(y: reduceMotion || bloomed || !showsOpticalShadows ? 0 : 3.0)
            .blur(radius: reduceMotion || bloomed ? 0 : 1.0)
            .lineLimit(lineLimit)
            .fixedSize(horizontal: false, vertical: true)
            .onAppear { triggerBloom() }
            .onChange(of: bloomKey) { _, _ in triggerBloom() }
    }

    private func triggerBloom() {
        if reduceMotion {
            bloomed = true
            return
        }
        bloomed = false
        withAnimation(.timingCurve(0.22, 1.0, 0.36, 1.0, duration: 0.38)) {
            bloomed = true
        }
    }
}

/// Reusable luminous Hakoniwa lyric line:
/// - Word-timed (`w`) lyrics use velvety soft-edge `HakoniwaWordSweepRenderer` (sustained lift + long-note bloom).
/// - Standard line-timed LRC uses Hakoniwa's optical focus-bloom (`HakoniwaLineBloomText`) — never fake linear KTV bars.
struct HakoniwaActiveLyricText: View {
    let text: String
    let words: [LyricWord]
    let lineStartMS: Double?
    let lineEndMS: Double?
    let nowMS: Double
    let font: Font
    let fontSize: CGFloat
    let tracking: CGFloat
    let lineSpacing: CGFloat
    let alignment: TextAlignment
    let ink: LyricInkTheme
    var singing = true
    var reduceMotion: Bool = false
    var showsOpticalShadows = true
    var lineLimit: Int? = nil

    private var taggedWordText: Text {
        var result = Text(verbatim: "")
        for (idx, word) in words.enumerated() {
            let piece = Text(verbatim: word.text).customAttribute(LyricWordIndexAttribute(index: idx))
            result = Text("\(result)\(piece)")
        }
        return result
    }

    var body: some View {
        if !words.isEmpty, let startMS = lineStartMS {
            let states = singing ? LyricModel.wordMotion(words: words, lineStartMS: startMS, nowMS: nowMS) : []
            let counts = singing ? words.map { max(1, $0.text.trimmingCharacters(in: .whitespacesAndNewlines).count) } : []
            taggedWordText
                .font(font)
                .tracking(tracking)
                .lineSpacing(lineSpacing)
                .foregroundStyle(ink.primaryColor)
                .multilineTextAlignment(alignment)
                .textRenderer(HakoniwaWordSweepRenderer(
                    states: states,
                    charCounts: counts,
                    fontSize: fontSize,
                    ink: ink,
                    showsOpticalShadows: showsOpticalShadows,
                    reduceMotion: reduceMotion
                ))
                .lineLimit(lineLimit)
                .fixedSize(horizontal: false, vertical: true)
        } else {
            HakoniwaLineBloomText(
                text: text,
                bloomKey: "\(Int(lineStartMS ?? -1))-\(text)",
                font: font,
                tracking: tracking,
                lineSpacing: lineSpacing,
                alignment: alignment,
                ink: ink,
                reduceMotion: reduceMotion,
                showsOpticalShadows: showsOpticalShadows,
                lineLimit: lineLimit
            )
        }
    }
}

/// 1:1 port of Hakoniwa's 3-dot breathing interlude indicator with 650ms 2-phase inhale-then-collapse exit.
struct HakoniwaInterludeDots: View {
    let startMS: Double
    let untilMS: Double
    let nowMS: Double
    var ink: LyricInkTheme = .warmWhite
    var dotSize: CGFloat = 9
    var alignment: Alignment = .leading
    var color: Color? = nil
    var showsShadow = true
    var reduceMotion = false
    var beatPulse: Double = 0

    var body: some View {
        let state = LyricModel.interludeState(startMS: startMS, untilMS: untilMS, nowMS: nowMS)
        let rhythmScale: CGFloat = reduceMotion ? 1 : (1 + CGFloat(min(1, max(0, beatPulse))) * 0.08)
        HStack(spacing: dotSize * 1.05) {
            ForEach(0..<3, id: \.self) { idx in
                let op = state.dotOpacities.indices.contains(idx) ? state.dotOpacities[idx] : 0.25
                Circle()
                    .fill((color ?? ink.primaryColor).opacity(op))
                    .frame(width: dotSize, height: dotSize)
                    .shadow(color: showsShadow ? ink.shadowColor.opacity(0.65) : .clear, radius: 5, y: 1)
            }
        }
        .scaleEffect(reduceMotion ? 1 : state.scale * rhythmScale, anchor: alignment == .center ? .center : .leading)
        .opacity(state.containerOpacity)
        .frame(maxWidth: .infinity, alignment: alignment)
    }
}

// MARK: - Background Vocals Layer (Hakoniwa secondary harmony track)

struct HakoniwaBackgroundVocalsStack: View {
    let vocals: [LyricBackgroundVocal]
    let nowMS: Double
    let isRowActive: Bool
    let alignment: HorizontalAlignment
    let textAlignment: TextAlignment
    let ink: LyricInkTheme
    var fontSize: CGFloat = 15.5
    var showTranslation: Bool = true
    var reduceMotion: Bool = false

    var body: some View {
        if !vocals.isEmpty {
            VStack(alignment: alignment, spacing: 2) {
                ForEach(Array(vocals.enumerated()), id: \.offset) { _, bg in
                    let isBGActive: Bool = {
                        guard isRowActive else { return false }
                        guard let bt = bg.t else { return true }
                        let withinEnd = bg.endMS.map { nowMS <= $0 + 260 } ?? true
                        return (nowMS + 35 >= bt - 80) && withinEnd
                    }()
                    VStack(alignment: alignment, spacing: 1) {
                        if isRowActive, let words = bg.w, !words.isEmpty, let bt = bg.t {
                            HakoniwaActiveLyricText(
                                text: bg.text,
                                words: words,
                                lineStartMS: bt,
                                lineEndMS: bg.endMS,
                                nowMS: nowMS,
                                font: .system(size: fontSize, weight: .semibold),
                                fontSize: fontSize,
                                tracking: 0.05,
                                lineSpacing: 2,
                                alignment: textAlignment,
                                ink: ink,
                                reduceMotion: reduceMotion
                            )
                        } else {
                            Text(verbatim: bg.text)
                                .font(.system(size: fontSize, weight: .semibold))
                                .foregroundStyle(ink.primaryColor.opacity(isBGActive ? 0.86 : 0.50))
                                .multilineTextAlignment(textAlignment)
                                .shadow(color: ink.shadowColor.opacity(0.6), radius: 6, y: 1)
                        }
                        if showTranslation, let sub = bg.sub, !sub.isEmpty {
                            Text(verbatim: sub)
                                .font(.system(size: max(11.5, fontSize - 3.5), weight: .regular))
                                .foregroundStyle(ink.translationColor.opacity(isBGActive ? 0.82 : 0.55))
                                .multilineTextAlignment(textAlignment)
                        }
                    }
                    .opacity(isBGActive ? 0.96 : 0.58)
                    .animation(reduceMotion ? nil : .easeOut(duration: 0.20), value: isBGActive)
                }
            }
            .padding(.top, 2)
        }
    }
}

// MARK: - Japanese Furigana (Ruby) Flow Typography (Cross-Platform iOS & macOS)

/// Renders Japanese lyrics with Furigana readings centered cleanly above Kanji compounds.
/// Plain kana runs keep an invisible ruby spacer so every base character sits on a straight baseline.
struct RubyLyricFlowView: View {
    let segments: [LyricRubySegment]
    let font: Font
    let fontSize: CGFloat
    let tracking: CGFloat
    let alignment: HorizontalAlignment
    let color: Color
    let rubyColor: Color
    var words: [LyricWord] = []
    var lineStartMS: Double? = nil
    var nowMS: Double = 0
    var isActive: Bool = true
    var reduceMotion: Bool = false

    private struct Token: Identifiable {
        let id: Int
        let base: String
        let ruby: String?
        let compactStart: Int
        let compactLength: Int
    }

    private var tokens: [Token] {
        var out: [Token] = []
        var id = 0
        var compactCursor = 0
        for seg in segments {
            if let ruby = seg.ruby, !ruby.isEmpty {
                let len = seg.base.filter { !$0.isWhitespace }.count
                out.append(Token(id: id, base: seg.base, ruby: ruby, compactStart: compactCursor, compactLength: max(1, len)))
                id += 1
                compactCursor += len
            } else {
                // Split plain text into natural wrap units (each CJK char wraps cleanly; ASCII words stay intact).
                var latinBuffer = ""
                func flushLatin() {
                    guard !latinBuffer.isEmpty else { return }
                    let len = latinBuffer.filter { !$0.isWhitespace }.count
                    out.append(Token(id: id, base: latinBuffer, ruby: nil, compactStart: compactCursor, compactLength: max(0, len)))
                    id += 1
                    compactCursor += len
                    latinBuffer = ""
                }
                for ch in seg.base {
                    if ch.isASCII && (ch.isLetter || ch.isNumber || ch == "'" || ch == "-") {
                        latinBuffer.append(ch)
                    } else {
                        flushLatin()
                        let s = String(ch)
                        let len = ch.isWhitespace ? 0 : 1
                        out.append(Token(id: id, base: s, ruby: nil, compactStart: compactCursor, compactLength: len))
                        id += 1
                        compactCursor += len
                    }
                }
                flushLatin()
            }
        }
        return out
    }

    private var rubySize: CGFloat {
        min(13.0, max(9.0, (fontSize * 0.37).rounded()))
    }

    private func tokenProgress(for token: Token, wordStates: [WordMotionState], wordRanges: [Range<Int>]) -> Double {
        guard isActive, !words.isEmpty, lineStartMS != nil else { return 1.0 }
        let targetMid = token.compactStart + max(0, token.compactLength / 2)
        for (idx, range) in wordRanges.enumerated() where range.contains(targetMid) {
            return wordStates.indices.contains(idx) ? wordStates[idx].progress : 1.0
        }
        return 1.0
    }

    var body: some View {
        let wordStates: [WordMotionState] = {
            guard isActive, !words.isEmpty, let startMS = lineStartMS else { return [] }
            return LyricModel.wordMotion(words: words, lineStartMS: startMS, nowMS: nowMS)
        }()
        let wordRanges: [Range<Int>] = {
            guard !wordStates.isEmpty else { return [] }
            var ranges: [Range<Int>] = []
            var cursor = 0
            for w in words {
                let len = w.text.filter { !$0.isWhitespace }.count
                let end = cursor + max(1, len)
                ranges.append(cursor..<end)
                cursor += len
            }
            return ranges
        }()

        RubyWrapLayout(alignment: alignment, lineSpacing: 5) {
            ForEach(tokens) { token in
                let prog = tokenProgress(for: token, wordStates: wordStates, wordRanges: wordRanges)
                let litOpacity: Double = (isActive && !wordStates.isEmpty) ? (0.42 + 0.58 * prog) : 1.0
                let liftY: CGFloat = (isActive && !wordStates.isEmpty && !reduceMotion && prog > 0.05)
                    ? -CGFloat(min(1.0, prog)) * 1.4
                    : 0

                VStack(spacing: 1) {
                    Text(verbatim: token.ruby ?? "あ")
                        .font(.system(size: rubySize, weight: .medium))
                        .foregroundStyle(rubyColor)
                        .lineLimit(1)
                        .fixedSize()
                        .opacity(token.ruby == nil ? 0 : 1)
                        .accessibilityHidden(true)

                    Text(verbatim: token.base)
                        .font(font)
                        .tracking(tracking)
                        .foregroundStyle(color)
                        .lineLimit(1)
                        .fixedSize()
                }
                .opacity(litOpacity)
                .offset(y: liftY)
            }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(segments.map(\.base).joined())
    }
}

private struct RubyWrapLayout: Layout {
    let alignment: HorizontalAlignment
    let lineSpacing: CGFloat

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let maxWidth = proposal.width ?? .infinity
        let lines = arrange(subviews: subviews, maxWidth: maxWidth)
        let width = lines.map(\.width).max() ?? 0
        let totalHeight = lines.enumerated().reduce(CGFloat(0)) { acc, pair in
            acc + pair.element.height + (pair.offset > 0 ? lineSpacing : 0)
        }
        let resolvedWidth = proposal.width.map { min($0, max(width, 1)) } ?? width
        return CGSize(width: resolvedWidth, height: max(1, totalHeight))
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        let lines = arrange(subviews: subviews, maxWidth: bounds.width)
        var y = bounds.minY
        for line in lines {
            var x: CGFloat
            switch alignment {
            case .trailing:
                x = bounds.maxX - line.width
            case .center:
                x = bounds.midX - line.width * 0.5
            default:
                x = bounds.minX
            }
            for item in line.items {
                let itemY = y + (line.height - item.size.height)
                item.subview.place(
                    at: CGPoint(x: x, y: itemY),
                    anchor: .topLeading,
                    proposal: ProposedViewSize(item.size)
                )
                x += item.size.width
            }
            y += line.height + lineSpacing
        }
    }

    private struct LineItem {
        let subview: LayoutSubview
        let size: CGSize
    }

    private struct Line {
        var items: [LineItem] = []
        var width: CGFloat = 0
        var height: CGFloat = 0
    }

    private func arrange(subviews: Subviews, maxWidth: CGFloat) -> [Line] {
        let limit = maxWidth.isFinite && maxWidth > 0 ? maxWidth : .greatestFiniteMagnitude
        var lines: [Line] = []
        var current = Line()
        for subview in subviews {
            let size = subview.sizeThatFits(.unspecified)
            if !current.items.isEmpty && current.width + size.width > limit {
                lines.append(current)
                current = Line()
            }
            current.items.append(LineItem(subview: subview, size: size))
            current.width += size.width
            current.height = max(current.height, size.height)
        }
        if !current.items.isEmpty {
            lines.append(current)
        }
        return lines
    }
}
