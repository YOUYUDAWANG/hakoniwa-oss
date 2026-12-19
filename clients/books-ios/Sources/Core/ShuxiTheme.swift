import SwiftUI
import UIKit

/// 书箱主题令牌（对齐 user-taste「音栖浅色极简纸面 + 箱庭唯一琥珀强调色」）。
enum ShuxiTheme {
    static let ink = Color(red: 28 / 255, green: 27 / 255, blue: 25 / 255)
    static let warmPaper = Color(red: 249 / 255, green: 247 / 255, blue: 243 / 255)
    static let darkCanvas = Color(red: 17 / 255, green: 17 / 255, blue: 16 / 255)

    static let canvas = Color(uiColor: UIColor { trait in
        trait.userInterfaceStyle == .dark ? UIColor(darkCanvas) : UIColor(warmPaper)
    })

    static let surfaceElevated = Color(uiColor: UIColor { trait in
        trait.userInterfaceStyle == .dark
            ? UIColor(red: 29 / 255, green: 28 / 255, blue: 26 / 255, alpha: 1)
            : UIColor.white
    })

    static let surfaceSubtle = Color(uiColor: UIColor { trait in
        trait.userInterfaceStyle == .dark
            ? UIColor.white.withAlphaComponent(0.08)
            : UIColor.black.withAlphaComponent(0.045)
    })

    static let hairline = Color(uiColor: UIColor { trait in
        trait.userInterfaceStyle == .dark
            ? UIColor.white.withAlphaComponent(0.11)
            : UIColor.black.withAlphaComponent(0.08)
    })

    static let primary = Color(uiColor: UIColor { trait in
        trait.userInterfaceStyle == .dark ? UIColor(warmPaper) : UIColor(ink)
    })

    static let secondary = Color(uiColor: UIColor { trait in
        trait.userInterfaceStyle == .dark
            ? UIColor.white.withAlphaComponent(0.62)
            : UIColor(red: 111 / 255, green: 106 / 255, blue: 98 / 255, alpha: 1)
    })

    static let tertiary = Color(uiColor: UIColor { trait in
        trait.userInterfaceStyle == .dark
            ? UIColor.white.withAlphaComponent(0.36)
            : UIColor(red: 142 / 255, green: 136 / 255, blue: 127 / 255, alpha: 1)
    })

    /// 唯一强调色：浅色用高对比深琥珀，深色用暖琥珀。
    static let accent = Color(uiColor: UIColor { trait in
        trait.userInterfaceStyle == .dark
            ? UIColor(red: 232 / 255, green: 168 / 255, blue: 73 / 255, alpha: 1)
            : UIColor(red: 181 / 255, green: 104 / 255, blue: 8 / 255, alpha: 1)
    })

    static let primaryButtonBg = primary
    static let primaryButtonFg = Color(uiColor: UIColor { trait in
        trait.userInterfaceStyle == .dark ? UIColor(darkCanvas) : UIColor.white
    })

    /// 提取封面主色调用于播放舞台极淡氛围背景晕，保证前景文字始终干净清晰。
    static func coverAuraColor(for image: UIImage?) -> Color? {
        guard let cg = image?.cgImage,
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

@MainActor
enum HibiHaptics {
    static func selection() { UISelectionFeedbackGenerator().selectionChanged() }
    static func light() { UIImpactFeedbackGenerator(style: .light).impactOccurred() }
    static func medium() { UIImpactFeedbackGenerator(style: .medium).impactOccurred() }
    static func success() { UINotificationFeedbackGenerator().notificationOccurred(.success) }
    static func result(_ ok: Bool) { UINotificationFeedbackGenerator().notificationOccurred(ok ? .success : .error) }
    static func warning() { UINotificationFeedbackGenerator().notificationOccurred(.warning) }
}

/// 兼容原阅读模块 `@Environment(\.hkPalette)`，全部收束至 ShuxiTheme 统一令牌。
struct HakoniwaPalette: Sendable {
    var isLight: Bool = true
    var canvas: Color { ShuxiTheme.canvas }
    var surfaceMuted: Color { ShuxiTheme.surfaceSubtle }
    var inkPrimary: Color { ShuxiTheme.primary }
    var inkSecondary: Color { ShuxiTheme.secondary }
    var inkMuted: Color { ShuxiTheme.tertiary }
    var accent: Color { ShuxiTheme.accent }
    var inkButtonFill: Color { ShuxiTheme.primaryButtonBg }
    var inkButtonText: Color { ShuxiTheme.primaryButtonFg }
}

private struct ShuxiPaletteKey: EnvironmentKey {
    static let defaultValue = HakoniwaPalette(isLight: true)
}

extension EnvironmentValues {
    var hkPalette: HakoniwaPalette {
        get { self[ShuxiPaletteKey.self] }
        set { self[ShuxiPaletteKey.self] = newValue }
    }
}

private struct ScaledFont: ViewModifier {
    @ScaledMetric(relativeTo: .body) private var scale: CGFloat = 1
    var size: CGFloat
    var weight: Font.Weight
    var design: Font.Design
    var monoDigits: Bool
    var maxScale: CGFloat = 2.05

    func body(content: Content) -> some View {
        let clamped = min(max(scale, 0.88), maxScale)
        let font = Font.system(size: size * clamped, weight: weight, design: design)
        content.font(monoDigits ? font.monospacedDigit() : font)
    }
}

struct HakoniwaPressStyle: ButtonStyle {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    var scale: CGFloat = 0.965

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .scaleEffect(configuration.isPressed && !reduceMotion ? scale : 1.0)
            .opacity(configuration.isPressed ? 0.82 : 1.0)
            .animation(reduceMotion ? nil : .easeOut(duration: 0.12), value: configuration.isPressed)
    }
}

extension View {
    func hkFont(_ size: CGFloat, _ weight: Font.Weight = .regular, design: Font.Design = .default, mono: Bool = false, maxScale: CGFloat = 2.05) -> some View {
        modifier(ScaledFont(size: size, weight: weight, design: design, monoDigits: mono, maxScale: maxScale))
    }

    /// 导航/浮层专用液态玻璃胶囊（iOS 26+ 用系统 Liquid Glass，旧版平滑回退 regularMaterial + 细线）。
    @ViewBuilder
    func shuxiGlassCapsule(hairline: Color = ShuxiTheme.hairline, isDark: Bool = false, interactive: Bool = true) -> some View {
        if #available(iOS 26.0, *) {
            self.glassEffect(interactive ? .regular.interactive() : .regular, in: .capsule)
        } else {
            self
                .background(.regularMaterial, in: Capsule())
                .overlay(Capsule().strokeBorder(hairline, lineWidth: 0.5))
                .shadow(color: .black.opacity(isDark ? 0.34 : 0.08), radius: 10, x: 0, y: 3)
        }
    }

    /// 导航/浮层专用液态玻璃圆形按钮。
    @ViewBuilder
    func shuxiGlassCircle(hairline: Color = ShuxiTheme.hairline, isDark: Bool = false, interactive: Bool = true) -> some View {
        if #available(iOS 26.0, *) {
            self.glassEffect(interactive ? .regular.interactive() : .regular, in: .circle)
        } else {
            self
                .background(.ultraThinMaterial, in: Circle())
                .overlay(Circle().strokeBorder(hairline, lineWidth: 0.5))
                .shadow(color: .black.opacity(isDark ? 0.34 : 0.08), radius: 10, x: 0, y: 3)
        }
    }

    /// 浮动查词/注释卡液态玻璃表面。
    @ViewBuilder
    func shuxiGlassCard(cornerRadius: CGFloat = 18, hairline: Color = ShuxiTheme.hairline, isDark: Bool = false) -> some View {
        if #available(iOS 26.0, *) {
            self.glassEffect(.regular, in: .rect(cornerRadius: cornerRadius))
        } else {
            self
                .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: cornerRadius, style: .continuous))
                .overlay(RoundedRectangle(cornerRadius: cornerRadius, style: .continuous).strokeBorder(hairline, lineWidth: 0.5))
                .shadow(color: .black.opacity(isDark ? 0.42 : 0.14), radius: 22, x: 0, y: 8)
        }
    }
}

struct SpaceStatusBanner: View {
    @Environment(\.hkPalette) private var palette
    var message: String
    var onRetry: (() -> Void)? = nil

    var body: some View {
        HStack(spacing: 8) {
            Text(message)
                .hkFont(13.5, .medium)
                .foregroundStyle(palette.accent)
            Spacer(minLength: 4)
            if let onRetry {
                Button("重试", action: onRetry)
                    .hkFont(12.5, .semibold)
                    .foregroundStyle(palette.accent)
                    .buttonStyle(.plain)
            }
        }
    }
}
