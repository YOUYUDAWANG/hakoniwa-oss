import AppKit
import SwiftUI

/// 信箱视觉系统：暖黑 / 暖纸双主题、无框极细线、高对比墨/白主键、唯一克制琥珀强调色。
/// 彻底告别系统冷灰、电光蓝与塑料灰盒。
enum MailTheme {
    // MARK: - Dynamic Color Factory

    private static func dynamic(light: (CGFloat, CGFloat, CGFloat, CGFloat), dark: (CGFloat, CGFloat, CGFloat, CGFloat)) -> Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            let isDark = appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
            let c = isDark ? dark : light
            return NSColor(srgbRed: c.0, green: c.1, blue: c.2, alpha: c.3)
        })
    }

    private static func dynamicHex(light: UInt32, dark: UInt32, lightAlpha: CGFloat = 1, darkAlpha: CGFloat = 1) -> Color {
        func rgb(_ hex: UInt32, _ a: CGFloat) -> (CGFloat, CGFloat, CGFloat, CGFloat) {
            (
                CGFloat((hex >> 16) & 0xFF) / 255.0,
                CGFloat((hex >> 8) & 0xFF) / 255.0,
                CGFloat(hex & 0xFF) / 255.0,
                a
            )
        }
        return dynamic(light: rgb(light, lightAlpha), dark: rgb(dark, darkAlpha))
    }

    // MARK: - Surfaces (暖纸 / 暖黑)

    /// 全局暖纸 `#F6F4F0` / 暖黑 `#111110`
    static let canvas = dynamicHex(light: 0xF6F4F0, dark: 0x111110)

    /// 侧栏微暖底 `#F0EDE7` / `#141312`
    static let sidebarCanvas = dynamicHex(light: 0xF0EDE7, dark: 0x141312)

    /// 邮件列表画布 `#F6F4F0` / `#121110`
    static let listCanvas = dynamicHex(light: 0xF6F4F0, dark: 0x121110)

    /// 读信/写信纸面 `#FDFCFA` / `#121110`
    static let readerCanvas = dynamicHex(light: 0xFDFCFA, dark: 0x121110)

    /// 抬升面 `#FDFCFA` / `#1A1917`
    static let elevatedSurface = dynamicHex(light: 0xFDFCFA, dark: 0x1A1917)

    /// 原纸白强切阅读底 `#FAF8F4`（恒定暖纸色，深色态点选「原纸白」时铺满阅读区）
    static let forcedPaperSurface = Color(red: 0xFA / 255.0, green: 0xF8 / 255.0, blue: 0xF4 / 255.0)

    /// 半透明暖玻璃浮层底（搭配 `.ultraThinMaterial` 使用）
    static let floatingGlass = dynamicHex(light: 0xFDFCFA, dark: 0x1A1917, lightAlpha: 0.84, darkAlpha: 0.86)

    /// 极轻中性底（无卡片边框感）
    static let subtleFill = dynamicHex(light: 0x1C1B19, dark: 0xF3F0EA, lightAlpha: 0.048, darkAlpha: 0.06)

    /// 悬停微底
    static let hoverFill = dynamicHex(light: 0x1C1B19, dark: 0xF3F0EA, lightAlpha: 0.07, darkAlpha: 0.09)

    /// 选中行中性暖底（取代刺眼系统蓝选中块）
    static let selectedFill = dynamicHex(light: 0x1C1B19, dark: 0xF3F0EA, lightAlpha: 0.095, darkAlpha: 0.125)

    /// `0.5pt` 暖色极细分隔线
    static let hairline = dynamicHex(light: 0xE4DFD6, dark: 0x282623)

    // MARK: - Ink Hierarchy (字重与明度阶差)

    /// 主文字 `#1C1B19` / `#F3F0EA`
    static let inkPrimary = dynamicHex(light: 0x1C1B19, dark: 0xF3F0EA)

    /// 次文字 `#6B665E` / `#A39E96`
    static let inkSecondary = dynamicHex(light: 0x6B665E, dark: 0xA39E96)

    /// 轻辅助文字 `#9A948A` / `#6E6A63`
    static let inkMuted = dynamicHex(light: 0x9A948A, dark: 0x6E6A63)

    // MARK: - High-Contrast Primary Button (墨色 / 暖白)

    static let primaryButtonBg = dynamicHex(light: 0x1C1B19, dark: 0xF3F0EA)
    static let primaryButtonFg = dynamicHex(light: 0xF6F4F0, dark: 0x111110)

    // MARK: - Sparing Accent & Semantic States

    /// 唯一克制强调色：温润琥珀（仅极省用于未读原点、旗标与必要焦点）
    static let subtleAccent = dynamicHex(light: 0xC47922, dark: 0xE5A04A)

    /// 警示暖琥珀
    static let warning = dynamicHex(light: 0xB36818, dark: 0xE5A04A)

    /// 克制语义红（仅用于删除、非法邮箱、钓鱼高危与同步失败）
    static let danger = dynamicHex(light: 0xB83B35, dark: 0xE2645D)

    /// 克制语义绿
    static let success = dynamicHex(light: 0x2E6B52, dark: 0x6BB595)

    // MARK: - Compatibility Aliases

    static let sidebarBackground = sidebarCanvas
    static let surface = elevatedSurface
    static let avatarFill = subtleFill
    static let primaryText = inkPrimary
    static let secondaryText = inkSecondary
    static let tertiaryText = inkMuted
    static let accent = subtleAccent

    /// 低饱和克制莫兰迪色标：仅用于账号微圆点与账号管理，绝不喧宾夺主。
    static func accountColor(_ tag: String) -> Color {
        switch tag.lowercased() {
        case "sky": return Color(red: 0.42, green: 0.56, blue: 0.68)
        case "emerald": return Color(red: 0.40, green: 0.58, blue: 0.50)
        case "violet": return Color(red: 0.56, green: 0.50, blue: 0.65)
        case "rose": return Color(red: 0.68, green: 0.47, blue: 0.51)
        case "teal": return Color(red: 0.39, green: 0.56, blue: 0.58)
        default: return Color(red: 0.72, green: 0.55, blue: 0.34)
        }
    }

    static func platformColor(for _: String) -> Color {
        inkSecondary
    }
}

// MARK: - 0.5pt Hairline Divider

struct MailHairline: View {
    var axis: Axis = .horizontal

    var body: some View {
        Rectangle()
            .fill(MailTheme.hairline)
            .frame(
                width: axis == .vertical ? 0.5 : nil,
                height: axis == .horizontal ? 0.5 : nil
            )
    }
}

// MARK: - Restrained Button Styles (Zero System-Blue .borderedProminent / Plastic .bordered)

/// 主操作按钮：高对比墨色（浅色态）/ 暖白色（深色态）实心胶囊
struct MailPrimaryButtonStyle: ButtonStyle {
    enum Size {
        case compact, regular, large

        var fontSize: CGFloat {
            switch self {
            case .compact: return 11.5
            case .regular: return 12.5
            case .large: return 13.5
            }
        }

        var hPad: CGFloat {
            switch self {
            case .compact: return 11
            case .regular: return 14
            case .large: return 18
            }
        }

        var vPad: CGFloat {
            switch self {
            case .compact: return 4.5
            case .regular: return 6.5
            case .large: return 10
            }
        }
    }

    var size: Size = .regular
    var destructive: Bool = false
    var fullWidth: Bool = false

    @Environment(\.isEnabled) private var isEnabled
    @State private var isHovered = false

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: size.fontSize, weight: .medium))
            .foregroundStyle(destructive ? Color.white : MailTheme.primaryButtonFg)
            .padding(.horizontal, size.hPad)
            .padding(.vertical, size.vPad)
            .frame(maxWidth: fullWidth ? .infinity : nil)
            .background(
                Capsule(style: .continuous)
                    .fill(destructive ? MailTheme.danger : MailTheme.primaryButtonBg)
                    .opacity(opacity(pressed: configuration.isPressed))
            )
            .scaleEffect(configuration.isPressed ? 0.985 : 1.0)
            .animation(.easeOut(duration: 0.12), value: configuration.isPressed)
            .animation(.easeOut(duration: 0.12), value: isHovered)
            .onHover { isHovered = $0 }
    }

    private func opacity(pressed: Bool) -> Double {
        if !isEnabled { return 0.36 }
        if pressed { return 0.78 }
        if isHovered { return 0.88 }
        return 1.0
    }
}

/// 轻盈半透明暖胶囊按钮（取代塑料 `.bordered`）
struct MailCapsuleButtonStyle: ButtonStyle {
    enum Size {
        case mini, compact, regular, large

        var fontSize: CGFloat {
            switch self {
            case .mini: return 11
            case .compact: return 11.5
            case .regular: return 12.5
            case .large: return 13.5
            }
        }

        var hPad: CGFloat {
            switch self {
            case .mini: return 8
            case .compact: return 10
            case .regular: return 13
            case .large: return 16
            }
        }

        var vPad: CGFloat {
            switch self {
            case .mini: return 3.5
            case .compact: return 4.5
            case .regular: return 6
            case .large: return 9.5
            }
        }
    }

    var size: Size = .compact
    var active: Bool = false
    var destructive: Bool = false
    var fullWidth: Bool = false

    @Environment(\.isEnabled) private var isEnabled
    @State private var isHovered = false

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: size.fontSize, weight: active ? .medium : .regular))
            .foregroundStyle(foreground)
            .padding(.horizontal, size.hPad)
            .padding(.vertical, size.vPad)
            .frame(maxWidth: fullWidth ? .infinity : nil)
            .background(
                Capsule(style: .continuous)
                    .fill(background(pressed: configuration.isPressed))
            )
            .overlay(
                Capsule(style: .continuous)
                    .strokeBorder(borderColor, lineWidth: 0.5)
            )
            .opacity(isEnabled ? 1.0 : 0.42)
            .animation(.easeOut(duration: 0.12), value: isHovered)
            .onHover { isHovered = $0 }
    }

    private var foreground: Color {
        if destructive { return MailTheme.danger }
        if active { return MailTheme.inkPrimary }
        return MailTheme.inkPrimary.opacity(0.88)
    }

    private func background(pressed: Bool) -> Color {
        if destructive {
            return MailTheme.danger.opacity(pressed ? 0.18 : (isHovered ? 0.12 : 0.06))
        }
        if active {
            return pressed ? MailTheme.selectedFill : MailTheme.selectedFill.opacity(0.92)
        }
        if pressed { return MailTheme.selectedFill }
        if isHovered { return MailTheme.hoverFill }
        return MailTheme.subtleFill
    }

    private var borderColor: Color {
        if destructive { return MailTheme.danger.opacity(0.28) }
        if active { return MailTheme.inkPrimary.opacity(0.16) }
        return MailTheme.hairline
    }
}

/// 无框轻按钮：常态零边框，悬停轻底（用于次要操作与内联操作）
struct MailGhostButtonStyle: ButtonStyle {
    var active: Bool = false
    var destructive: Bool = false
    var compact: Bool = false

    @Environment(\.isEnabled) private var isEnabled
    @State private var isHovered = false

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: compact ? 11.5 : 12.5, weight: active ? .medium : .regular))
            .foregroundStyle(foreground)
            .padding(.horizontal, compact ? 7 : 9)
            .padding(.vertical, compact ? 3.5 : 5)
            .background(
                RoundedRectangle(cornerRadius: 6, style: .continuous)
                    .fill(background(pressed: configuration.isPressed))
            )
            .opacity(isEnabled ? 1.0 : 0.4)
            .animation(.easeOut(duration: 0.11), value: isHovered)
            .onHover { isHovered = $0 }
    }

    private var foreground: Color {
        if destructive { return MailTheme.danger }
        if active { return MailTheme.inkPrimary }
        return isHovered ? MailTheme.inkPrimary : MailTheme.inkSecondary
    }

    private func background(pressed: Bool) -> Color {
        if pressed { return MailTheme.selectedFill }
        if active { return MailTheme.subtleFill }
        if isHovered { return destructive ? MailTheme.danger.opacity(0.10) : MailTheme.hoverFill }
        return .clear
    }
}

/// 极简图标动作按钮（读信顶部动作行 & 列表行 Hover 快扫微动作）
struct MailIconActionButtonStyle: ButtonStyle {
    var active: Bool = false
    var accentActive: Bool = false
    var destructive: Bool = false
    var diameter: CGFloat = 26

    @Environment(\.isEnabled) private var isEnabled
    @State private var isHovered = false

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: diameter <= 24 ? 11.5 : 12.5, weight: .regular))
            .foregroundStyle(foreground)
            .frame(width: diameter, height: diameter)
            .background(
                RoundedRectangle(cornerRadius: 6, style: .continuous)
                    .fill(background(pressed: configuration.isPressed))
            )
            .opacity(isEnabled ? 1.0 : 0.35)
            .animation(.easeOut(duration: 0.10), value: isHovered)
            .onHover { isHovered = $0 }
    }

    private var foreground: Color {
        if destructive && isHovered { return MailTheme.danger }
        if accentActive { return MailTheme.subtleAccent }
        if active { return MailTheme.inkPrimary }
        return isHovered ? MailTheme.inkPrimary : MailTheme.inkSecondary
    }

    private func background(pressed: Bool) -> Color {
        if pressed { return MailTheme.selectedFill }
        if isHovered { return destructive ? MailTheme.danger.opacity(0.11) : MailTheme.hoverFill }
        if active { return MailTheme.subtleFill }
        return .clear
    }
}

/// 兼容保留：映射到新版克制胶囊样式
struct MailPillButtonStyle: ButtonStyle {
    var active: Bool = false
    var prominent: Bool = false
    var destructive: Bool = false

    func makeBody(configuration: Configuration) -> some View {
        if prominent {
            MailPrimaryButtonStyle(size: .compact, destructive: destructive)
                .makeBody(configuration: configuration)
        } else {
            MailCapsuleButtonStyle(size: .compact, active: active, destructive: destructive)
                .makeBody(configuration: configuration)
        }
    }
}

/// 极简无框分段选择器（暖底胶囊滑块，替代生硬系统蓝分段条）
struct MailSegmentedControl<Option: Identifiable & Hashable>: View {
    let options: [Option]
    @Binding var selection: Option
    let label: (Option) -> String
    var compact: Bool = false

    var body: some View {
        HStack(spacing: 2) {
            ForEach(options) { opt in
                let isSelected = (selection == opt)
                Button {
                    withAnimation(.easeOut(duration: 0.14)) {
                        selection = opt
                    }
                } label: {
                    Text(label(opt))
                        .font(.system(size: compact ? 11 : 12, weight: isSelected ? .medium : .regular))
                        .foregroundStyle(isSelected ? MailTheme.inkPrimary : MailTheme.inkSecondary)
                        .padding(.horizontal, compact ? 8 : 11)
                        .padding(.vertical, compact ? 3.5 : 5)
                        .background(
                            Capsule(style: .continuous)
                                .fill(isSelected ? MailTheme.elevatedSurface : Color.clear)
                                .shadow(color: isSelected ? .black.opacity(0.08) : .clear, radius: 2, y: 1)
                        )
                        .contentShape(Capsule())
                }
                .buttonStyle(.plain)
            }
        }
        .padding(2.5)
        .background(MailTheme.subtleFill, in: Capsule(style: .continuous))
        .overlay(
            Capsule(style: .continuous)
                .strokeBorder(MailTheme.hairline, lineWidth: 0.5)
        )
    }
}
