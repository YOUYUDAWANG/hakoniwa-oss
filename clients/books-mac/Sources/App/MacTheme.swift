import AppKit
import CoreGraphics
import SwiftUI

/// 书箱 Mac 视觉令牌：与 iPhone 版 `ShuxiTheme.swift` 及 `user-taste` 逐色对齐
/// （暖纸 `#F9F7F3` / 暖黑 `#111110`、墨色主按钮、唯一琥珀强调色、无多余边框）。
enum MacShuxiTheme {
    static let warmPaper = Color(red: 249 / 255, green: 247 / 255, blue: 243 / 255)
    static let paper = warmPaper
    static let paperDeep = Color(red: 238 / 255, green: 234 / 255, blue: 226 / 255)
    static let warmBlack = Color(red: 17 / 255, green: 17 / 255, blue: 16 / 255)
    static let ink = Color(red: 28 / 255, green: 27 / 255, blue: 25 / 255)
    static let secondary = Color(red: 111 / 255, green: 106 / 255, blue: 98 / 255)
    static let accent = Color(red: 181 / 255, green: 104 / 255, blue: 8 / 255)
    static let accentDark = Color(red: 232 / 255, green: 168 / 255, blue: 73 / 255)

    // 划线五色调色板：与 iOS BookHighlightPalette 一致
    static let amberHighlight = Color(red: 232 / 255, green: 170 / 255, blue: 60 / 255)
    static let rose = Color(red: 232 / 255, green: 110 / 255, blue: 130 / 255)
    static let mint = Color(red: 90 / 255, green: 196 / 255, blue: 150 / 255)
    static let sky = Color(red: 96 / 255, green: 160 / 255, blue: 230 / 255)
    static let violet = Color(red: 160 / 255, green: 130 / 255, blue: 230 / 255)

    /// 无封面时四色克制书脊（与 iOS BookCoverView 完全一致）
    static let spineTones: [Color] = [
        Color(red: 0.55, green: 0.47, blue: 0.38),
        Color(red: 0.36, green: 0.42, blue: 0.40),
        Color(red: 0.45, green: 0.38, blue: 0.44),
        Color(red: 0.32, green: 0.36, blue: 0.45),
    ]

    static var canvas: Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            appearance.isDark
                ? NSColor(srgbRed: 17 / 255, green: 17 / 255, blue: 16 / 255, alpha: 1)
                : NSColor(srgbRed: 249 / 255, green: 247 / 255, blue: 243 / 255, alpha: 1)
        })
    }

    static var elevated: Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            appearance.isDark
                ? NSColor(srgbRed: 29 / 255, green: 28 / 255, blue: 26 / 255, alpha: 1)
                : NSColor.white
        })
    }

    static var surfaceSubtle: Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            appearance.isDark
                ? NSColor.white.withAlphaComponent(0.08)
                : NSColor.black.withAlphaComponent(0.045)
        })
    }

    static var hairline: Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            appearance.isDark
                ? NSColor.white.withAlphaComponent(0.11)
                : NSColor.black.withAlphaComponent(0.08)
        })
    }

    static var label: Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            appearance.isDark
                ? NSColor(srgbRed: 249 / 255, green: 247 / 255, blue: 243 / 255, alpha: 1)
                : NSColor(srgbRed: 28 / 255, green: 27 / 255, blue: 25 / 255, alpha: 1)
        })
    }

    static var labelSecondary: Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            appearance.isDark
                ? NSColor.white.withAlphaComponent(0.62)
                : NSColor(srgbRed: 111 / 255, green: 106 / 255, blue: 98 / 255, alpha: 1)
        })
    }

    static var labelTertiary: Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            appearance.isDark
                ? NSColor.white.withAlphaComponent(0.36)
                : NSColor(srgbRed: 142 / 255, green: 136 / 255, blue: 127 / 255, alpha: 1)
        })
    }

    /// 唯一强调色：浅色深琥珀、深色暖琥珀
    static var accentAdaptive: Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            appearance.isDark
                ? NSColor(srgbRed: 232 / 255, green: 168 / 255, blue: 73 / 255, alpha: 1)
                : NSColor(srgbRed: 181 / 255, green: 104 / 255, blue: 8 / 255, alpha: 1)
        })
    }

    /// 主按钮遵循 user-taste：浅色墨黑底白字，深色暖白底暖黑字。
    static var primaryButtonBg: Color { label }

    static var primaryButtonFg: Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            appearance.isDark
                ? NSColor(srgbRed: 17 / 255, green: 17 / 255, blue: 16 / 255, alpha: 1)
                : NSColor.white
        })
    }

    static func highlight(_ name: String) -> Color {
        switch name {
        case "rose", "pink": return rose
        case "mint", "green": return mint
        case "sky", "blue": return sky
        case "violet": return violet
        default: return amberHighlight
        }
    }

    /// 提取封面主色调，用于继续阅读或听书舞台的极克制氛围晕。
    static func coverAuraColor(for image: ShuxiImage?) -> Color? {
        guard let cg = image?.shuxiCGImage,
              let ctx = CGContext(
                data: nil, width: 1, height: 1, bitsPerComponent: 8, bytesPerRow: 4,
                space: CGColorSpaceCreateDeviceRGB(),
                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
              ) else { return nil }
        ctx.draw(cg, in: CGRect(x: 0, y: 0, width: 1, height: 1))
        guard let raw = ctx.data?.assumingMemoryBound(to: UInt8.self) else { return nil }
        return Color(red: Double(raw[0]) / 255, green: Double(raw[1]) / 255, blue: Double(raw[2]) / 255)
    }
}

struct MacShuxiPressStyle: ButtonStyle {
    var scale: CGFloat = 0.97

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .scaleEffect(configuration.isPressed ? scale : 1.0)
            .opacity(configuration.isPressed ? 0.86 : 1.0)
            .animation(.easeOut(duration: 0.12), value: configuration.isPressed)
    }
}

private extension NSAppearance {
    var isDark: Bool {
        bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
    }
}

/// 轻量流式换行布局：书城推荐词、书目已有标签胶囊共用。
struct MacFlowWrapLayout: Layout {
    var spacing: CGFloat = 8

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        arrange(maxWidth: proposal.width ?? 420, subviews: subviews).size
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        let layout = arrange(maxWidth: bounds.width, subviews: subviews)
        for (idx, origin) in layout.origins.enumerated() where idx < subviews.count {
            subviews[idx].place(
                at: CGPoint(x: bounds.minX + origin.x, y: bounds.minY + origin.y),
                proposal: ProposedViewSize(width: bounds.width, height: nil)
            )
        }
    }

    private func arrange(maxWidth: CGFloat, subviews: Subviews) -> (size: CGSize, origins: [CGPoint]) {
        var origins: [CGPoint] = []
        var x: CGFloat = 0
        var y: CGFloat = 0
        var rowHeight: CGFloat = 0
        for sub in subviews {
            let sz = sub.sizeThatFits(ProposedViewSize(width: maxWidth, height: nil))
            if x > 0 && x + sz.width > maxWidth {
                x = 0
                y += rowHeight + spacing
                rowHeight = 0
            }
            origins.append(CGPoint(x: x, y: y))
            x += sz.width + spacing
            rowHeight = max(rowHeight, sz.height)
        }
        return (CGSize(width: maxWidth, height: y + rowHeight), origins)
    }
}

/// 统一 3pt 极细胶囊进度滑轨（广播剧台本、EPUB、PDF、漫画共用，替代原生粗陋 Slider）。
struct MacSlimScrubber: View {
    @Binding var value: Double
    var range: ClosedRange<Double> = 0...1
    var isRTL: Bool = false
    var trackColor: Color = MacShuxiTheme.hairline
    var fillColor: Color = MacShuxiTheme.accentAdaptive
    var thumbColor: Color = .white
    var disabled: Bool = false
    var onEditingChanged: (Bool) -> Void = { _ in }

    @State private var dragging = false
    @State private var hovering = false

    private var span: Double { max(0.0001, range.upperBound - range.lowerBound) }
    private var fraction: Double {
        min(max((value - range.lowerBound) / span, 0), 1)
    }

    var body: some View {
        GeometryReader { geo in
            let w = max(1, geo.size.width)
            let visualRatio = isRTL ? (1 - fraction) : fraction
            let thumbX = visualRatio * w
            let trackH: CGFloat = (dragging || hovering) ? 4 : 3
            let thumbD: CGFloat = dragging ? 13 : (hovering ? 11 : 9)

            ZStack(alignment: .leading) {
                Capsule()
                    .fill(trackColor)
                    .frame(height: trackH)

                Capsule()
                    .fill(fillColor.opacity(disabled ? 0.35 : 0.94))
                    .frame(width: max(trackH, fraction * w), height: trackH)
                    .frame(maxWidth: .infinity, alignment: isRTL ? .trailing : .leading)

                if !disabled {
                    Circle()
                        .fill(thumbColor)
                        .frame(width: thumbD, height: thumbD)
                        .overlay(Circle().strokeBorder(Color.black.opacity(0.14), lineWidth: 0.5))
                        .shadow(color: .black.opacity(dragging ? 0.32 : 0.18), radius: dragging ? 4 : 2, x: 0, y: 1)
                        .position(x: min(max(thumbX, thumbD / 2), w - thumbD / 2), y: geo.size.height / 2)
                }
            }
            .frame(maxHeight: .infinity)
            .contentShape(Rectangle())
            .animation(.easeOut(duration: 0.12), value: dragging)
            .animation(.easeOut(duration: 0.12), value: hovering)
            .onHover { hovering = $0 }
            .gesture(
                DragGesture(minimumDistance: 0)
                    .onChanged { g in
                        guard !disabled else { return }
                        if !dragging {
                            dragging = true
                            onEditingChanged(true)
                        }
                        let raw = min(max(Double(g.location.x / w), 0), 1)
                        let f = isRTL ? (1 - raw) : raw
                        value = range.lowerBound + f * span
                    }
                    .onEnded { g in
                        guard !disabled else { return }
                        let raw = min(max(Double(g.location.x / w), 0), 1)
                        let f = isRTL ? (1 - raw) : raw
                        value = range.lowerBound + f * span
                        dragging = false
                        onEditingChanged(false)
                    }
            )
        }
        .frame(height: 22)
    }
}
