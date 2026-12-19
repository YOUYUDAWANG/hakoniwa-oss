import AppKit
import SwiftUI

/// 影厅视觉令牌（严格对齐 user-taste、原版 `space-cinema.css` 与 Apple Liquid Glass 导航/内容分层原则）：
/// - 暖黑画布 `#121110`，绝不用冷蓝黑；
/// - 内容占满，剧照整页铺底，海报本身即视觉单元，不套外框卡片；
/// - 强调色极克制：暖琥珀 `#D98632`（播放主按钮与进度条），其余全部留给暖白字重与透明度层级。
enum CinemaTheme {
    static let canvas = Color(red: 0.071, green: 0.067, blue: 0.063)           // #121110（对齐原版 space-cinema.css）
    static let surface = Color(red: 0.114, green: 0.110, blue: 0.102)          // #1D1C1A
    static let surfaceRaised = Color(red: 0.155, green: 0.149, blue: 0.141)    // #272624
    static let hairline = Color(red: 0.953, green: 0.941, blue: 0.918).opacity(0.11)
    static let primary = Color(red: 0.953, green: 0.941, blue: 0.918)          // #F3F0EA 暖白主字
    static let secondary = Color(red: 0.953, green: 0.941, blue: 0.918).opacity(0.68)
    static let tertiary = Color(red: 0.953, green: 0.941, blue: 0.918).opacity(0.46)
    static let amber = Color(red: 0.851, green: 0.525, blue: 0.196)            // #D98632 影院琥珀主播放键
    static let amberGlow = Color(red: 0.910, green: 0.659, blue: 0.286)        // #E8A849 进度条
    static let doubanGreen = Color(red: 0.51, green: 0.86, blue: 0.64)         // 豆瓣绿统一令牌
    static let emerald = Color(red: 0.35, green: 0.78, blue: 0.56)
    static let danger = Color(red: 0.92, green: 0.36, blue: 0.34)
    static let gutter: CGFloat = 44
}

// MARK: - 全站统一暖黑下拉胶囊与轻链接原语（消灭原生系统灰 Picker / 蓝字 .link 视觉割裂）

struct CinemaDropdownLabel: View {
    let text: String
    var active: Bool = false
    var icon: String? = nil
    @State private var hovered = false

    var body: some View {
        HStack(spacing: 5) {
            if let icon {
                Image(systemName: icon)
                    .font(.system(size: 10.5, weight: .semibold))
            }
            Text(verbatim: text)
                .font(.system(size: 12.5, weight: active ? .semibold : .medium))
                .lineLimit(1)
            Image(systemName: "chevron.down")
                .font(.system(size: 9.5, weight: .semibold))
                .opacity(0.75)
        }
        .foregroundStyle(active ? CinemaTheme.amberGlow : (hovered ? CinemaTheme.primary : CinemaTheme.secondary))
        .padding(.horizontal, 12)
        .frame(height: 30)
        .background(
            active
                ? CinemaTheme.amber.opacity(hovered ? 0.24 : 0.16)
                : Color.white.opacity(hovered ? 0.13 : 0.08),
            in: Capsule()
        )
        .overlay(
            Capsule().strokeBorder(active ? CinemaTheme.amberGlow.opacity(0.45) : CinemaTheme.hairline, lineWidth: 0.75)
        )
        .contentShape(Capsule())
        .onHover { hovered = $0 }
    }
}

// MARK: - 原生 AppKit NSMenu 下拉锚点（彻底规避 macOS 26 SwiftUI Menu(.borderlessButton) 剥离胶囊背景与左置箭头 Bug）

enum CinemaMenuEntry {
    case item(title: String, checked: Bool = false, destructive: Bool = false, disabled: Bool = false, action: () -> Void)
    case label(String)
    case divider
    case submenu(title: String, entries: [CinemaMenuEntry])
}

@MainActor
private final class CinemaMenuActionBox: NSObject {
    let action: () -> Void
    init(_ action: @escaping () -> Void) { self.action = action }
    @objc func invoke(_ sender: Any?) { action() }
}

private final class CinemaMenuAnchorView: NSView {
    override var isFlipped: Bool { true }
    override func hitTest(_ point: NSPoint) -> NSView? { nil }
}

@MainActor
private final class CinemaMenuAnchorBox {
    weak var view: NSView?
}

private struct CinemaMenuAnchorRepresentable: NSViewRepresentable {
    let box: CinemaMenuAnchorBox

    func makeNSView(context: Context) -> NSView {
        let v = CinemaMenuAnchorView(frame: .zero)
        v.wantsLayer = false
        box.view = v
        return v
    }

    func updateNSView(_ nsView: NSView, context: Context) {
        box.view = nsView
    }
}

/// 像素级保真下拉菜单按钮：用真正的 SwiftUI Button 渲染任意胶囊外观，点击时就地弹出原生暗黑 NSMenu。
struct CinemaPopupMenu<Label: View>: View {
    let alignTrailing: Bool
    let entries: () -> [CinemaMenuEntry]
    @ViewBuilder let label: () -> Label
    @State private var anchorBox = CinemaMenuAnchorBox()

    init(
        alignTrailing: Bool = false,
        entries: @escaping () -> [CinemaMenuEntry],
        @ViewBuilder label: @escaping () -> Label
    ) {
        self.alignTrailing = alignTrailing
        self.entries = entries
        self.label = label
    }

    var body: some View {
        Button {
            presentMenu()
        } label: {
            label()
        }
        .buttonStyle(CinemaTactileButtonStyle())
        .background(CinemaMenuAnchorRepresentable(box: anchorBox))
        .fixedSize()
    }

    @MainActor
    private func presentMenu() {
        guard let anchor = anchorBox.view else { return }
        let menu = Self.buildMenu(from: entries())
        menu.appearance = NSAppearance(named: .darkAqua)
        menu.autoenablesItems = false
        let x: CGFloat = alignTrailing ? max(0, anchor.bounds.width - menu.size.width) : 0
        let pt = NSPoint(x: x, y: anchor.bounds.height + 4)
        menu.popUp(positioning: nil, at: pt, in: anchor)
    }

    @MainActor
    private static func buildMenu(from entries: [CinemaMenuEntry]) -> NSMenu {
        let menu = NSMenu()
        menu.autoenablesItems = false
        for entry in entries {
            switch entry {
            case .divider:
                menu.addItem(.separator())
            case .label(let text):
                let item = NSMenuItem(title: text, action: nil, keyEquivalent: "")
                item.isEnabled = false
                menu.addItem(item)
            case let .item(title, checked, destructive, disabled, action):
                let box = CinemaMenuActionBox(action)
                let item = NSMenuItem(title: title, action: #selector(CinemaMenuActionBox.invoke(_:)), keyEquivalent: "")
                item.target = box
                item.representedObject = box
                item.state = checked ? .on : .off
                item.isEnabled = !disabled
                if destructive {
                    item.attributedTitle = NSAttributedString(
                        string: title,
                        attributes: [
                            .foregroundColor: NSColor(srgbRed: 0.94, green: 0.40, blue: 0.38, alpha: 1.0),
                            .font: NSFont.menuFont(ofSize: 0),
                        ]
                    )
                }
                menu.addItem(item)
            case let .submenu(title, subEntries):
                let item = NSMenuItem(title: title, action: nil, keyEquivalent: "")
                item.submenu = buildMenu(from: subEntries)
                item.isEnabled = !subEntries.isEmpty
                menu.addItem(item)
            }
        }
        return menu
    }
}

/// 独立排序方向切换胶囊（↓ 降序 / ↑ 升序），与排序字段菜单配对使用。
struct CinemaSortDirectionButton: View {
    let ascending: Bool
    var active: Bool = false
    let action: () -> Void
    @State private var hovered = false

    var body: some View {
        Button(action: action) {
            Image(systemName: ascending ? "arrow.up" : "arrow.down")
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(active ? CinemaTheme.amberGlow : (hovered ? CinemaTheme.primary : CinemaTheme.secondary))
                .frame(width: 30, height: 30)
                .background(
                    active
                        ? CinemaTheme.amber.opacity(hovered ? 0.24 : 0.16)
                        : Color.white.opacity(hovered ? 0.13 : 0.08),
                    in: Capsule()
                )
                .overlay(
                    Capsule().strokeBorder(active ? CinemaTheme.amberGlow.opacity(0.45) : CinemaTheme.hairline, lineWidth: 0.75)
                )
                .contentShape(Capsule())
        }
        .buttonStyle(CinemaTactileButtonStyle())
        .help(ascending ? "当前升序，点击切为降序" : "当前降序，点击切为升序")
        .onHover { hovered = $0 }
    }
}

struct CinemaInlineLinkButton: View {
    let title: String
    var icon: String? = nil
    var accent: Bool = false
    let action: () -> Void
    @State private var hovered = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 4) {
                if let icon {
                    Image(systemName: icon)
                        .font(.system(size: 11, weight: .medium))
                }
                Text(verbatim: title)
                    .font(.system(size: 13, weight: .medium))
                    .underline(hovered, color: (accent ? CinemaTheme.amberGlow : CinemaTheme.primary).opacity(0.45))
            }
            .foregroundStyle(accent ? CinemaTheme.amberGlow : (hovered ? CinemaTheme.primary : CinemaTheme.secondary))
            .contentShape(Rectangle())
        }
        .buttonStyle(CinemaTactileButtonStyle())
        .onHover { hovered = $0 }
    }
}

// MARK: - SwiftUI 原生流式自动换行布局（用于详情页规格徽章与操作条，防窄窗溢出）

struct CinemaFlowLayout: Layout {
    var spacing: CGFloat = 8
    var lineSpacing: CGFloat = 8

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let maxWidth = proposal.width ?? .infinity
        var curX: CGFloat = 0
        var curY: CGFloat = 0
        var rowHeight: CGFloat = 0
        var totalWidth: CGFloat = 0

        for sub in subviews {
            let size = sub.sizeThatFits(.unspecified)
            if curX > 0 && curX + size.width > maxWidth {
                curX = 0
                curY += rowHeight + lineSpacing
                rowHeight = 0
            }
            curX += size.width + spacing
            totalWidth = max(totalWidth, curX - spacing)
            rowHeight = max(rowHeight, size.height)
        }
        return CGSize(width: min(maxWidth, totalWidth), height: curY + rowHeight)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var curX = bounds.minX
        var curY = bounds.minY
        var rowHeight: CGFloat = 0

        for sub in subviews {
            let size = sub.sizeThatFits(.unspecified)
            if curX > bounds.minX && curX + size.width > bounds.maxX {
                curX = bounds.minX
                curY += rowHeight + lineSpacing
                rowHeight = 0
            }
            sub.place(at: CGPoint(x: curX, y: curY), proposal: ProposedViewSize(size))
            curX += size.width + spacing
            rowHeight = max(rowHeight, size.height)
        }
    }
}

// MARK: - 规格微标（Apple TV 式单色低调等宽微标，零五彩碎块噪音）

struct CinemaSpecBadge: View {
    enum Style {
        case solid     // 4K / HDR / DV / HEVC / Atmos
        case outlined  // 体积 / 分级 / 外挂字幕
        case accent    // 中字 / 推荐微强调（柔和暖白高亮，不抢播放键琥珀色）
    }

    let text: String
    var style: Style = .solid

    var body: some View {
        Text(text)
            .font(.system(size: 10.5, weight: style == .outlined ? .medium : .semibold, design: .monospaced))
            .foregroundStyle(foreground)
            .padding(.horizontal, 6.5)
            .padding(.vertical, 2.5)
            .background(background, in: RoundedRectangle(cornerRadius: 4.5, style: .continuous))
            .overlay {
                RoundedRectangle(cornerRadius: 4.5, style: .continuous)
                    .strokeBorder(border, lineWidth: 0.65)
            }
    }

    private var foreground: Color {
        switch style {
        case .solid: return CinemaTheme.primary.opacity(0.86)
        case .outlined: return CinemaTheme.secondary
        case .accent: return CinemaTheme.emerald
        }
    }

    private var background: Color {
        switch style {
        case .solid: return Color.white.opacity(0.09)
        case .outlined: return Color.clear
        case .accent: return CinemaTheme.emerald.opacity(0.14)
        }
    }

    private var border: Color {
        switch style {
        case .solid: return Color.white.opacity(0.14)
        case .outlined: return Color.white.opacity(0.20)
        case .accent: return CinemaTheme.emerald.opacity(0.36)
        }
    }
}

// MARK: - Liquid Glass 导航层修饰器

private struct CinemaNavGlassCapsuleModifier: ViewModifier {
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency
    let interactive: Bool
    @State private var hovered = false

    func body(content: Content) -> some View {
        if reduceTransparency || interactive {
            // 按钮交互胶囊使用零拦截、零离屏合成开销的原生半透明胶囊 + 明确 Capsule 命中区 + 柔和悬停提亮
            content
                .background(
                    (reduceTransparency ? CinemaTheme.surfaceRaised : Color.white.opacity(hovered ? 0.17 : 0.11)),
                    in: Capsule()
                )
                .overlay(Capsule().strokeBorder(Color.white.opacity(hovered ? 0.22 : 0.11), lineWidth: 0.7))
                .contentShape(Capsule())
                .onHover { hovered = $0 }
        } else {
            #if compiler(>=6.2)
            if #available(macOS 26.0, *) {
                content.glassEffect(.regular, in: .capsule)
            } else {
                content
                    .background(.ultraThinMaterial, in: Capsule())
                    .overlay(Capsule().strokeBorder(CinemaTheme.hairline, lineWidth: 0.6))
            }
            #else
            content
                .background(.ultraThinMaterial, in: Capsule())
                .overlay(Capsule().strokeBorder(CinemaTheme.hairline, lineWidth: 0.6))
            #endif
        }
    }
}

/// 零延迟跟手点击按钮样式：全区域可点、按下瞬间轻微降不透明度反馈，不偏移几何位置、不吞点击。
struct CinemaTactileButtonStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .opacity(configuration.isPressed ? 0.76 : 1.0)
            .contentShape(Rectangle())
    }
}

extension View {
    /// 导航浮层胶囊材质：macOS 26+ 使用原生 Liquid Glass，尊重降低透明度设置，旧版平滑降级为半透明 HUD 材质。
    func cinemaNavGlassCapsule(interactive: Bool = false) -> some View {
        modifier(CinemaNavGlassCapsuleModifier(interactive: interactive))
    }

    @ViewBuilder
    func cinemaGlassGroup<Content: View>(spacing: CGFloat = 10, @ViewBuilder content: () -> Content) -> some View {
        content()
    }
}
