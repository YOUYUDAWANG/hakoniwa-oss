import Nuke
import SwiftUI

/// 内存色板缓存（上限 120 条，避免长期浏览增长内存）：0 闪烁顺滑变色。
@MainActor
final class MacPaletteCache {
    static let shared = MacPaletteCache()
    private var cache: [String: ArtworkPalette] = [:]
    private var order: [String] = []
    private let maxEntries = 120

    func cached(for coverID: String?) -> ArtworkPalette? {
        guard let coverID, !coverID.isEmpty else { return nil }
        if coverID.hasPrefix("demo-") { return ArtworkPalette.demoPalette(for: coverID) }
        return cache[coverID]
    }

    func resolve(coverID: String?, pipeline: ImagePipeline, http: MusicHTTP) async -> ArtworkPalette {
        guard let coverID, !coverID.isEmpty else { return .fallback }
        if let hit = cached(for: coverID) { return hit }
        let extracted = await ArtworkPalette.extract(coverID: coverID, pipeline: pipeline, http: http)
        if cache[coverID] == nil {
            order.append(coverID)
            if order.count > maxEntries, let evicted = order.first {
                order.removeFirst()
                cache.removeValue(forKey: evicted)
            }
        }
        cache[coverID] = extracted
        return extracted
    }
}

/// 隔离主页悬停色板状态：只有顶部光幕观察它，且滚动期间彻底屏蔽 hover 抖动，实现 120fps 零重算滚动。
@MainActor
@Observable
final class MacHomeAmbientModel {
    var hoveredCoverID: String? = nil
    @ObservationIgnored var isScrolling: Bool = false

    func updateHover(coverID: String?, hovering: Bool) {
        guard !isScrolling else { return }
        if hovering {
            if hoveredCoverID != coverID { hoveredCoverID = coverID }
        } else if hoveredCoverID == coverID {
            hoveredCoverID = nil
        }
    }
}

/// 详情页与主页顶部流动氛围光幕：单层 Metal 光栅化，极低 GPU 开销。
struct MacAmbientHeaderWash: View {
    let coverID: String?
    let pipeline: ImagePipeline
    let http: MusicHTTP
    var height: CGFloat = 340
    var intensity: Double = 1.0

    @Environment(\.colorScheme) private var colorScheme
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var palette: ArtworkPalette = .fallback

    var body: some View {
        let isDark = colorScheme == .dark
        let leadColor = isDark ? palette.topLeading : palette.softHeaderTint
        let accentColor = isDark ? palette.accentTint : palette.softHeaderTint
        let peakOpacity = (isDark ? 0.38 : 0.22) * intensity
        let midOpacity = (isDark ? 0.14 : 0.08) * intensity

        LinearGradient(
            stops: [
                .init(color: leadColor.opacity(peakOpacity), location: 0.0),
                .init(color: accentColor.opacity(midOpacity), location: 0.45),
                .init(color: YinqiTheme.canvas.opacity(0.0), location: 1.0)
            ],
            startPoint: .top,
            endPoint: .bottom
        )
        .frame(height: height)
        .allowsHitTesting(false)
        .animation(reduceMotion ? nil : .easeInOut(duration: 0.42), value: palette)
        .task(id: coverID) {
            if let hit = MacPaletteCache.shared.cached(for: coverID) {
                palette = hit
                return
            }
            let resolved = await MacPaletteCache.shared.resolve(coverID: coverID, pipeline: pipeline, http: http)
            if !Task.isCancelled {
                palette = resolved
            }
        }
    }
}

/// 主页顶部独立氛围观察视图：仅本视图订阅 `ambient.hoveredCoverID`，避免鼠标悬停触发整页重绘。
struct MacHomeDynamicAmbientWash: View {
    let ambient: MacHomeAmbientModel
    let fallbackCoverID: String?
    let pipeline: ImagePipeline
    let http: MusicHTTP

    var body: some View {
        MacAmbientHeaderWash(
            coverID: ambient.hoveredCoverID ?? fallbackCoverID,
            pipeline: pipeline,
            http: http,
            height: 360,
            intensity: 1.0
        )
    }
}

/// 仅用于全页唯一主封面（详情页大封面 / Hero 主封面）的单层彩色弥散阴影 + 极细高光内描边。
/// 禁止挂在海量网格卡片上，避免滚动时数十个离屏高斯阴影拖垮 GPU。
struct MacColoredCoverGlowModifier: ViewModifier {
    let coverID: String?
    let pipeline: ImagePipeline
    let http: MusicHTTP
    var cornerRadius: CGFloat = 12
    var hovered: Bool = false
    var prominent: Bool = true

    @Environment(\.colorScheme) private var colorScheme
    @State private var palette: ArtworkPalette = .fallback

    func body(content: Content) -> some View {
        let glowColor = colorScheme == .dark ? palette.accentTint : palette.softHeaderTint
        let glowOpacity: Double = prominent
            ? (colorScheme == .dark ? (hovered ? 0.50 : 0.36) : (hovered ? 0.36 : 0.22))
            : (colorScheme == .dark ? 0.28 : 0.14)
        let glowRadius: CGFloat = prominent ? (hovered ? 26 : 18) : 10

        content
            .overlay(
                RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
                    .strokeBorder(
                        Color.white.opacity(colorScheme == .dark ? 0.16 : 0.42),
                        lineWidth: 0.5
                    )
                    .allowsHitTesting(false)
            )
            .shadow(color: glowColor.opacity(glowOpacity), radius: glowRadius, x: 0, y: prominent ? 12 : 5)
            .task(id: coverID) {
                if let hit = MacPaletteCache.shared.cached(for: coverID) {
                    palette = hit
                    return
                }
                let resolved = await MacPaletteCache.shared.resolve(coverID: coverID, pipeline: pipeline, http: http)
                if !Task.isCancelled {
                    palette = resolved
                }
            }
    }
}

extension View {
    func macColoredCoverGlow(
        coverID: String?,
        pipeline: ImagePipeline,
        http: MusicHTTP,
        cornerRadius: CGFloat = 12,
        hovered: Bool = false,
        prominent: Bool = true
    ) -> some View {
        modifier(
            MacColoredCoverGlowModifier(
                coverID: coverID,
                pipeline: pipeline,
                http: http,
                cornerRadius: cornerRadius,
                hovered: hovered,
                prominent: prominent
            )
        )
    }

    /// macOS 26+ 原生 Liquid Glass：严格只用于小尺寸悬浮胶囊/按钮，绝不套在大面积侧栏面板上。
    @ViewBuilder
    func macLiquidGlass<S: InsettableShape>(
        in shape: S,
        interactive: Bool = false,
        tint: Color? = nil
    ) -> some View {
        if #available(macOS 26.0, *) {
            if let tint {
                if interactive {
                    self.glassEffect(.regular.tint(tint).interactive(), in: shape)
                } else {
                    self.glassEffect(.regular.tint(tint), in: shape)
                }
            } else if interactive {
                self.glassEffect(.regular.interactive(), in: shape)
            } else {
                self.glassEffect(.regular, in: shape)
            }
        } else {
            self
                .background(.regularMaterial, in: shape)
                .overlay(shape.strokeBorder(Color.primary.opacity(0.08), lineWidth: 0.5))
        }
    }
}

/// 零布局开销的 3 根动态音频脉冲条：固定几何尺寸 + 纯 GPU `scaleEffect(y:)` + 12fps + Metal 单层光栅化。
/// 彻底杜绝在 `LazyVStack` / `LazyVGrid` 中触发每秒 24 次全列表重新排版。
struct MacPlayingWaveformBars: View {
    let isPlaying: Bool
    var color: Color = YinqiTheme.primary
    var height: CGFloat = 12

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 12.0, paused: !isPlaying || reduceMotion)) { tick in
            let t = tick.date.timeIntervalSinceReferenceDate
            HStack(alignment: .bottom, spacing: 2) {
                bar(phase: 0.0, speed: 5.2, t: t)
                bar(phase: 1.9, speed: 6.4, t: t)
                bar(phase: 3.7, speed: 4.8, t: t)
            }
            .frame(width: 11, height: height, alignment: .bottom)
            .drawingGroup()
        }
        .frame(width: 11, height: height)
        .accessibilityHidden(true)
    }

    private func bar(phase: Double, speed: Double, t: Double) -> some View {
        let ratio: CGFloat = (isPlaying && !reduceMotion)
            ? CGFloat(0.28 + 0.72 * (0.5 + 0.5 * sin(t * speed + phase)))
            : 0.34
        return RoundedRectangle(cornerRadius: 1, style: .continuous)
            .fill(color)
            .frame(width: 2.2, height: height)
            .scaleEffect(x: 1, y: ratio, anchor: .bottom)
    }
}
