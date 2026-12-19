import SwiftUI
import Vision

/// 手机端四态外观：跟随系统 / 暖纸白 / 暖黑 / 画境壁纸。
enum HakoniwaAppearanceMode: String, CaseIterable, Identifiable {
    case system
    case light
    case dark
    case wallpaper

    var id: String { rawValue }

    var title: String {
        switch self {
        case .system: "自动"
        case .light: "暖纸"
        case .dark: "暖黑"
        case .wallpaper: "壁纸"
        }
    }

    var symbol: String {
        switch self {
        case .system: "circle.lefthalf.filled"
        case .light: "sun.max"
        case .dark: "moon"
        case .wallpaper: "photo"
        }
    }
}

/// 语义色盘：跟随系统自动切换暖纸白 / 暖黑，或手动锁定暖纸 / 暖黑 / 无框浮字壁纸。
struct HakoniwaPalette: Equatable {
    var mode: HakoniwaAppearanceMode
    var systemScheme: ColorScheme = .light

    var isWallpaper: Bool { mode == .wallpaper }
    var isLight: Bool {
        switch mode {
        case .light: true
        case .dark, .wallpaper: false
        case .system: systemScheme == .light
        }
    }

    /// 跟随系统时返回 nil，交由 iOS 系统深浅外观驱动。
    var preferredColorScheme: ColorScheme? {
        switch mode {
        case .system: nil
        case .light: .light
        case .dark, .wallpaper: .dark
        }
    }

    /// 页面底色（暖纸白 #FAF9F7 接近纯净呼吸白，暖黑 #121110）
    var canvas: Color {
        isLight
            ? Color(red: 0xFA / 255.0, green: 0xF9 / 255.0, blue: 0xF7 / 255.0)
            : HakoniwaTheme.warmBlack
    }

    /// 侧边栏与弹窗底色
    var sidebarCanvas: Color {
        isLight
            ? Color(red: 0xF5 / 255.0, green: 0xF4 / 255.0, blue: 0xF1 / 255.0)
            : Color(red: 0x16 / 255.0, green: 0x15 / 255.0, blue: 0x14 / 255.0)
    }

    /// 轻抬升表面（浅色纯白卡面，暖黑暖炭，壁纸轻薄纱）
    var surface: Color {
        if isWallpaper { return Color.white.opacity(0.10) }
        return isLight
            ? Color.white
            : Color(red: 0x1C / 255.0, green: 0x1B / 255.0, blue: 0x19 / 255.0)
    }

    /// 降低透明度模式下的真正不透明表面（杜绝壁纸态 10% 白仍然透明）
    var opaqueSurface: Color {
        isLight
            ? Color.white
            : Color(red: 0x1C / 255.0, green: 0x1B / 255.0, blue: 0x19 / 255.0)
    }

    /// 虹夏聊天气泡底色（柔和浅灰气泡 / 暖炭气泡 / 壁纸无框）
    var assistantBubble: Color {
        if isWallpaper { return Color.clear }
        return isLight
            ? Color(red: 0xEE / 255.0, green: 0xED / 255.0, blue: 0xEB / 255.0)
            : Color(red: 0x1E / 255.0, green: 0x1D / 255.0, blue: 0x1B / 255.0)
    }

    /// 次级胶囊/按钮底色
    var surfaceMuted: Color {
        if isWallpaper { return Color.white.opacity(0.13) }
        return isLight
            ? Color(red: 0x1C / 255.0, green: 0x1B / 255.0, blue: 0x19 / 255.0).opacity(0.06)
            : Color.white.opacity(0.09)
    }

    /// 用户发出的消息气泡底色（浅色沉稳墨黑气泡白字，深色暖碳灰清晰区分，壁纸无框淡金字）
    var userBubble: Color {
        if isWallpaper { return Color.clear }
        return isLight
            ? Color(red: 0x1C / 255.0, green: 0x1B / 255.0, blue: 0x19 / 255.0)
            : Color(red: 0x3A / 255.0, green: 0x37 / 255.0, blue: 0x32 / 255.0)
    }

    var userBubbleInk: Color {
        if isWallpaper { return wallpaperUserInk }
        return isLight ? Color.white : HakoniwaTheme.inkPrimary
    }

    /// 墨色次级主按钮（用于单屏内除第一条以外的推荐动作，与拒绝纯文字拉开清晰层次）
    var inkButtonFill: Color {
        isLight
            ? Color(red: 0x1C / 255.0, green: 0x1B / 255.0, blue: 0x19 / 255.0)
            : Color(red: 1.0, green: 0.985, blue: 0.96).opacity(0.92)
    }

    var inkButtonText: Color {
        isLight
            ? Color(red: 0xF6 / 255.0, green: 0xF4 / 255.0, blue: 0xF0 / 255.0)
            : HakoniwaTheme.warmBlack
    }

    /// 主文字
    var inkPrimary: Color {
        isLight
            ? Color(red: 0x1C / 255.0, green: 0x1B / 255.0, blue: 0x19 / 255.0)
            : HakoniwaTheme.inkPrimary
    }

    /// 壁纸模式预期话淡金色（对齐网页版箱庭 ref）
    var wallpaperUserInk: Color {
        Color(red: 1.0, green: 0.89, blue: 0.68)
    }

    /// 次要文字
    var inkSecondary: Color {
        isLight
            ? Color(red: 0x4A / 255.0, green: 0x46 / 255.0, blue: 0x40 / 255.0)
            : HakoniwaTheme.inkSecondary
    }

    /// 辅助说明文字
    var inkMuted: Color {
        isLight
            ? Color(red: 0x6F / 255.0, green: 0x6A / 255.0, blue: 0x62 / 255.0)
            : HakoniwaTheme.inkMuted
    }

    /// 极细分隔线
    var divider: Color {
        if isWallpaper { return Color.white.opacity(0.18) }
        return isLight
            ? Color(red: 0x1C / 255.0, green: 0x1B / 255.0, blue: 0x19 / 255.0).opacity(0.09)
            : Color.white.opacity(0.09)
    }

    /// 唯一强调色（浅色 #A85C0B 白字对比度 5.00:1，深色暖琥珀）
    var accent: Color {
        isLight
            ? Color(red: 0xA8 / 255.0, green: 0x5C / 255.0, blue: 0x0B / 255.0)
            : HakoniwaTheme.amber
    }

    /// 强调文字（暖纸底保证 ≥ 5.3:1 对比度）
    var accentText: Color {
        isLight
            ? Color(red: 0x9E / 255.0, green: 0x54 / 255.0, blue: 0x06 / 255.0)
            : HakoniwaTheme.amberText
    }

    /// 实心强调按钮上的文字
    var accentInk: Color {
        isLight ? Color.white : HakoniwaTheme.amberInk
    }

    /// 状态：正面/在线/趋势曲线薄荷绿（浅色 #147247 对比度 5.66:1）
    var mint: Color {
        isLight
            ? Color(red: 0x14 / 255.0, green: 0x72 / 255.0, blue: 0x47 / 255.0)
            : HakoniwaTheme.mint
    }

    /// 状态：警示/错误/红心
    var coral: Color {
        isLight
            ? Color(red: 0xC2 / 255.0, green: 0x27 / 255.0, blue: 0x23 / 255.0)
            : HakoniwaTheme.coral
    }
}

private struct HakoniwaPaletteKey: EnvironmentKey {
    static let defaultValue = HakoniwaPalette(mode: .light)
}

private struct HardwareBottomInsetKey: EnvironmentKey {
    static let defaultValue: CGFloat = 0
}

extension EnvironmentValues {
    var hkPalette: HakoniwaPalette {
        get { self[HakoniwaPaletteKey.self] }
        set { self[HakoniwaPaletteKey.self] = newValue }
    }

    /// 设备真实底部安全区（不受键盘升起影响，如 iPhone 17 Pro 为 34pt）。
    var hkHardwareBottomInset: CGFloat {
        get { self[HardwareBottomInsetKey.self] }
        set { self[HardwareBottomInsetKey.self] = newValue }
    }
}

/// 全局顶底悬浮玻璃栏统一几何真源（消灭各页拍脑袋硬编码 padding）。
enum MuseChromeMetrics {
    static let tabBarHeight: CGFloat = 52
    static let tabBarHorizontalInset: CGFloat = 28

    /// 底部胶囊下沿距屏幕物理底边的距离（有 Home Indicator 设备为 20pt，紧贴指示条上沿留出呼吸空气；无指示条设备为 10pt）。
    static func tabBarBottomOffset(hardwareBottom: CGFloat) -> CGFloat {
        hardwareBottom > 0 ? 20 : 10
    }

    /// 底部胶囊上沿距屏幕物理底边的总高度（有 Home Indicator 设备为 20 + 52 = 72pt）。
    static func tabBarTopFromScreenBottom(hardwareBottom: CGFloat) -> CGFloat {
        tabBarBottomOffset(hardwareBottom: hardwareBottom) + tabBarHeight
    }

    /// 非聊天滚动页相对于系统底部安全区还需额外让位的高度（hardwareBottom=34 时为 72 - 34 + 8 = 46pt）。
    static func tabClearance(hardwareBottom: CGFloat) -> CGFloat {
        max(0, tabBarTopFromScreenBottom(hardwareBottom: hardwareBottom) - hardwareBottom) + 8
    }
}

enum HakoniwaTheme {
    /// 箱庭深色暖黑底 #121110（非蓝黑）
    static let warmBlack = Color(red: 0x12 / 255.0, green: 0x11 / 255.0, blue: 0x10 / 255.0)
    static let warmElevated = Color(red: 0x1B / 255.0, green: 0x19 / 255.0, blue: 0x17 / 255.0)

    /// 墨白文字层级
    static let inkPrimary = Color(red: 1.0, green: 0.992, blue: 0.973)
    static let inkSecondary = Color(red: 1.0, green: 0.980, blue: 0.945).opacity(0.88)
    static let inkMuted = Color(red: 1.0, green: 0.972, blue: 0.922).opacity(0.72)

    /// 唯一强调色
    static let amber = Color(red: 0.93, green: 0.66, blue: 0.30)
    static let amberText = Color(red: 1.0, green: 0.80, blue: 0.47)
    static let amberInk = Color(red: 0x24 / 255.0, green: 0x16 / 255.0, blue: 0x08 / 255.0)

    /// 状态色
    static let coral = Color(red: 1.0, green: 0.68, blue: 0.62)
    static let mint = Color(red: 0.42, green: 0.86, blue: 0.64)

    /// 干脆过渡曲线（操作过渡 0.16s–0.22s，不回弹挡操作）
    static let snappy = Animation.snappy(duration: 0.18, extraBounce: 0)
    static let quick = Animation.easeOut(duration: 0.12)
    static let panel = Animation.spring(duration: 0.22, bounce: 0)
    static let follow = Animation.easeOut(duration: 0.10)
}

/// 跟着系统字号放大的字（支持 200% 无障碍大字）。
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

/// 统一的苹果触觉按压反馈（尊重系统「减弱动态效果」开关）。
struct HakoniwaPressStyle: ButtonStyle {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    var scale: CGFloat = 0.965

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .scaleEffect(configuration.isPressed && !reduceMotion ? scale : 1.0)
            .opacity(configuration.isPressed ? 0.80 : 1.0)
            .animation(reduceMotion ? nil : HakoniwaTheme.quick, value: configuration.isPressed)
    }
}

/// 统一收起键盘辅助函数。
@MainActor
func hkDismissKeyboard() {
    UIApplication.shared.sendAction(#selector(UIResponder.resignFirstResponder), to: nil, from: nil, for: nil)
}

private struct KeyboardDismissToolbarModifier: ViewModifier {
    func body(content: Content) -> some View {
        content.toolbar {
            ToolbarItemGroup(placement: .keyboard) {
                Spacer()
                Button {
                    HibiHaptics.light()
                    hkDismissKeyboard()
                } label: {
                    Image(systemName: "keyboard.chevron.compact.down")
                        .font(.system(size: 16, weight: .medium))
                }
                .accessibilityLabel("收起键盘")
            }
        }
    }
}

private struct SoftScrollEdgeModifier: ViewModifier {
    var edges: Edge.Set = .all
    func body(content: Content) -> some View {
        if #available(iOS 26.0, *) {
            content.scrollEdgeEffectStyle(.soft, for: edges)
        } else {
            content
        }
    }
}

/// 非聊天主标签滚动页底边柔化：仅对滚动内容做底部 Home Indicator 窄带渐隐，保持底层壁纸/暖纸 100% 原样且保留玻璃底栏内折射内容。
private struct TabBarScrollFadeModifier: ViewModifier {
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency
    var active: Bool

    func body(content: Content) -> some View {
        if active && !reduceTransparency {
            content.mask {
                VStack(spacing: 0) {
                    Color.black
                    LinearGradient(
                        stops: [
                            .init(color: .black, location: 0.0),
                            .init(color: .black.opacity(0.28), location: 0.26),
                            .init(color: .clear, location: 0.46),
                            .init(color: .clear, location: 1.0),
                        ],
                        startPoint: .top,
                        endPoint: .bottom
                    )
                    .frame(height: 88)
                }
                .ignoresSafeArea(edges: .bottom)
            }
        } else {
            content
        }
    }
}

private struct TopSafeAreaBarModifier<Bar: View>: ViewModifier {
    @ViewBuilder var bar: () -> Bar
    func body(content: Content) -> some View {
        if #available(iOS 26.0, *) {
            content.safeAreaBar(edge: .top, spacing: 0, content: bar)
        } else {
            content.safeAreaInset(edge: .top, spacing: 0, content: bar)
        }
    }
}

private struct BottomSafeAreaBarModifier<Bar: View>: ViewModifier {
    @ViewBuilder var bar: () -> Bar
    func body(content: Content) -> some View {
        if #available(iOS 26.0, *) {
            content.safeAreaBar(edge: .bottom, spacing: 0, content: bar)
        } else {
            content.safeAreaInset(edge: .bottom, spacing: 0, content: bar)
        }
    }
}

private struct AdaptiveTextHalo: ViewModifier {
    @Environment(\.hkPalette) private var palette
    func body(content: Content) -> some View {
        if palette.isWallpaper {
            content
                .shadow(color: .black.opacity(0.68), radius: 3, x: 0, y: 1)
        } else {
            content
        }
    }
}

private struct AdaptiveFloatingCapsule: ViewModifier {
    @Environment(\.hkPalette) private var palette
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency
    @Environment(\.colorSchemeContrast) private var contrast
    var prominence: Double
    var interactive: Bool = false

    func body(content: Content) -> some View {
        let highContrast = (contrast == .increased)
        if #available(iOS 26.0, *), !reduceTransparency {
            content
                .glassEffect(interactive ? .regular.interactive() : .regular, in: .capsule)
        } else if palette.isWallpaper && !reduceTransparency {
            content
                .background(HakoniwaTheme.warmBlack.opacity(min(0.34, prominence * 0.42)), in: Capsule())
                .overlay(Capsule().strokeBorder(Color.white.opacity(highContrast ? 0.36 : 0.16), lineWidth: highContrast ? 1.2 : 0.75))
        } else {
            content
                .background(reduceTransparency ? palette.opaqueSurface : palette.surface, in: Capsule())
                .overlay(
                    Capsule().strokeBorder(
                        highContrast ? palette.inkPrimary.opacity(0.35) : palette.divider,
                        lineWidth: highContrast ? 1.25 : 0.85
                    )
                )
        }
    }
}

private struct AdaptiveComposerSurface: ViewModifier {
    @Environment(\.hkPalette) private var palette
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency
    @Environment(\.colorSchemeContrast) private var contrast

    func body(content: Content) -> some View {
        let highContrast = (contrast == .increased)
        if #available(iOS 26.0, *), !reduceTransparency {
            content
                .glassEffect(.regular, in: .rect(cornerRadius: 25))
        } else if palette.isWallpaper && !reduceTransparency {
            content
                .background(
                    HakoniwaTheme.warmBlack.opacity(0.32),
                    in: RoundedRectangle(cornerRadius: 24, style: .continuous)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 24, style: .continuous)
                        .strokeBorder(Color.white.opacity(highContrast ? 0.40 : 0.18), lineWidth: highContrast ? 1.25 : 0.85)
                )
        } else {
            content
                .background(reduceTransparency ? palette.opaqueSurface : palette.surface, in: RoundedRectangle(cornerRadius: 24, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: 24, style: .continuous)
                        .strokeBorder(
                            highContrast ? palette.inkPrimary.opacity(0.38) : palette.divider,
                            lineWidth: highContrast ? 1.25 : 0.85
                        )
                )
                .shadow(color: Color.black.opacity(palette.isLight ? 0.05 : 0.18), radius: 10, x: 0, y: 3)
        }
    }
}

extension View {
    func hkFont(_ size: CGFloat, _ weight: Font.Weight = .regular, design: Font.Design = .default, mono: Bool = false, maxScale: CGFloat = 2.05) -> some View {
        modifier(ScaledFont(size: size, weight: weight, design: design, monoDigits: mono, maxScale: maxScale))
    }

    /// 键盘上方统一原生收起键（适配多行输入、数字键盘及全部表单）。
    func hkKeyboardDismissToolbar() -> some View {
        modifier(KeyboardDismissToolbarModifier())
    }

    /// iOS 26/27 原生滚动边缘软融化效果，替代手画渐变硬遮罩。
    func hkScrollEdgeSoft(_ edges: Edge.Set = .all) -> some View {
        modifier(SoftScrollEdgeModifier(edges: edges))
    }

    /// 非聊天主标签滚动页底边柔化（消除玻璃底栏下方 Home Indicator 窄带半截露字，不遮挡底层壁纸与玻璃折射）。
    func hkTabBarScrollFade(_ active: Bool = true) -> some View {
        modifier(TabBarScrollFadeModifier(active: active))
    }

    /// iOS 26/27 原生顶部安全区栏（自动推进子滚动视图 inset 与状态栏/灵动岛软融化边缘）。
    func hkTopSafeAreaBar<Bar: View>(@ViewBuilder _ bar: @escaping () -> Bar) -> some View {
        modifier(TopSafeAreaBarModifier(bar: bar))
    }

    /// iOS 26/27 原生底部安全区栏（自动推进子滚动视图底部 inset 与软边缘）。
    func hkBottomSafeAreaBar<Bar: View>(@ViewBuilder _ bar: @escaping () -> Bar) -> some View {
        modifier(BottomSafeAreaBarModifier(bar: bar))
    }

    /// 壁纸模式加柔和暗晕，纯色暖纸/暖黑干干净净无投影
    func spaceTextHalo() -> some View {
        modifier(AdaptiveTextHalo())
    }

    func spaceFloatingCapsule(prominence: Double = 0.65, interactive: Bool = false) -> some View {
        modifier(AdaptiveFloatingCapsule(prominence: prominence, interactive: interactive))
    }

    func spaceComposerSurface() -> some View {
        modifier(AdaptiveComposerSurface())
    }

    /// 壁纸模式浮字暗纱（零 GPU 离屏高斯模糊，用原生椭圆径向渐变四边柔和化开，120Hz 滚动满帧）
    func spaceReadingCloud(_ strength: Double) -> some View {
        self.background {
            if strength > 0 {
                EllipticalGradient(
                    stops: [
                        .init(color: HakoniwaTheme.warmBlack.opacity(strength * 0.88), location: 0.0),
                        .init(color: HakoniwaTheme.warmBlack.opacity(strength * 0.50), location: 0.55),
                        .init(color: .clear, location: 1.0),
                    ],
                    center: .center,
                    startRadiusFraction: 0.05,
                    endRadiusFraction: 0.52
                )
                .padding(.horizontal, -36)
                .padding(.vertical, -26)
                .allowsHitTesting(false)
            }
        }
    }
}

/// 壁纸在竖屏上怎么摆、字后面要垫多浓的暗晕。
struct WallpaperLook: Equatable {
    var focusX: CGFloat = 0.5
    var brightness: Double = 0.2

    static let phoneAspect: CGFloat = 9.0 / 19.5

    var veilStrength: Double {
        let level = brightness * 255
        guard level > 80 else { return 0 }
        return min(0.76, max(0, (level - 92) / (level - 18)))
    }

    static func visibleStrip(imageSize: CGSize, focusX: CGFloat, aspect: CGFloat = phoneAspect) -> CGRect {
        guard imageSize.width > 0, imageSize.height > 0 else { return CGRect(x: 0, y: 0, width: 1, height: 1) }
        let imageAspect = imageSize.width / imageSize.height
        guard imageAspect > aspect else { return CGRect(x: 0, y: 0, width: 1, height: 1) }
        let width = aspect / imageAspect
        let x = min(max(focusX - width / 2, 0), 1 - width)
        return CGRect(x: x, y: 0, width: width, height: 1)
    }

    static func analyze(_ image: UIImage) async -> WallpaperLook {
        await Task.detached(priority: .utility) {
            guard let cg = image.cgImage else { return WallpaperLook() }
            let size = CGSize(width: cg.width, height: cg.height)
            let focus = salientFocusX(cg) ?? 0.5
            let strip = visibleStrip(imageSize: size, focusX: focus)
            return WallpaperLook(focusX: focus, brightness: brightness(of: cg, strip: strip))
        }.value
    }

    private static func salientFocusX(_ cg: CGImage) -> CGFloat? {
        let request = VNGenerateAttentionBasedSaliencyImageRequest()
        #if targetEnvironment(simulator)
        request.usesCPUOnly = true
        #endif
        let handler = VNImageRequestHandler(cgImage: cg, options: [:])
        guard (try? handler.perform([request])) != nil,
              let boxes = request.results?.first?.salientObjects, !boxes.isEmpty else { return nil }
        return boxes.max(by: { $0.confidence < $1.confidence })?.boundingBox.midX
    }

    static func brightness(of cg: CGImage, strip: CGRect) -> Double {
        let w = 24, h = 52
        var pixels = [UInt8](repeating: 0, count: w * h * 4)
        guard let ctx = CGContext(
            data: &pixels, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w * 4,
            space: CGColorSpace(name: CGColorSpace.sRGB)!,
            bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue
        ) else { return 0.2 }
        let crop = CGRect(
            x: strip.minX * CGFloat(cg.width), y: 0,
            width: strip.width * CGFloat(cg.width), height: CGFloat(cg.height)
        ).integral
        guard let part = cg.cropping(to: crop) else { return 0.2 }
        ctx.interpolationQuality = .low
        ctx.draw(part, in: CGRect(x: 0, y: 0, width: w, height: h))
        var lumas: [Double] = []
        lumas.reserveCapacity(w * h)
        for i in stride(from: 0, to: pixels.count, by: 4) {
            lumas.append((0.2126 * Double(pixels[i]) + 0.7152 * Double(pixels[i + 1]) + 0.0722 * Double(pixels[i + 2])) / 255)
        }
        lumas.sort()
        return lumas[Int(Double(lumas.count - 1) * 0.8)]
    }
}

/// 穿透 UIKit TabView / NavigationStack 不透明容器底色的页面级统一背景（纯色画布或全屏画境壁纸）。
struct MusePageBackdrop: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    var isEmptyMainChat: Bool = false

    var body: some View {
        if palette.isWallpaper {
            SpaceWallpaperBackdrop(
                image: life.wallpaperImage,
                look: life.wallpaperLook,
                dim: isEmptyMainChat ? 0 : 0.07
            )
        } else {
            palette.canvas.ignoresSafeArea()
        }
    }
}

/// 全屏无边界壁纸层（仅在壁纸模式下显示，全局压暗上限 8%，靠字后暗纱保清晰）。
struct SpaceWallpaperBackdrop: View {
    var image: UIImage?
    var look: WallpaperLook
    var dim: Double

    var body: some View {
        GeometryReader { geo in
            ZStack {
                fallbackGradient
                if let image {
                    wallpaper(image, in: geo.size)
                        .transition(.opacity)
                }
                HakoniwaTheme.warmBlack.opacity(min(dim, 0.08))
                LinearGradient(
                    colors: [HakoniwaTheme.warmBlack.opacity(0.22), .clear],
                    startPoint: .top,
                    endPoint: UnitPoint(x: 0.5, y: 0.14)
                )
                LinearGradient(
                    stops: [
                        .init(color: .clear, location: 0.0),
                        .init(color: .clear, location: 0.74),
                        .init(color: HakoniwaTheme.warmBlack.opacity(0.32), location: 1.0),
                    ],
                    startPoint: .top,
                    endPoint: .bottom
                )
            }
        }
        .ignoresSafeArea()
        .animation(HakoniwaTheme.snappy, value: dim)
        .accessibilityHidden(true)
    }

    @ViewBuilder
    private func wallpaper(_ image: UIImage, in size: CGSize) -> some View {
        let imageAspect = image.size.height > 0 ? image.size.width / image.size.height : 1
        let screenAspect = size.height > 0 ? size.width / size.height : WallpaperLook.phoneAspect
        if imageAspect > screenAspect {
            let shownWidth = size.height * imageAspect
            let strip = WallpaperLook.visibleStrip(imageSize: image.size, focusX: look.focusX, aspect: screenAspect)
            Image(uiImage: image)
                .resizable()
                .frame(width: shownWidth, height: size.height)
                .offset(x: -strip.minX * shownWidth)
                .frame(width: size.width, height: size.height, alignment: .leading)
                .clipped()
        } else {
            Image(uiImage: image)
                .resizable()
                .scaledToFill()
                .frame(width: size.width, height: size.height)
                .clipped()
        }
    }

    private var fallbackGradient: some View {
        LinearGradient(
            colors: [
                Color(red: 0.13, green: 0.11, blue: 0.10),
                HakoniwaTheme.warmBlack,
                Color(red: 0.09, green: 0.08, blue: 0.075),
            ],
            startPoint: .topTrailing,
            endPoint: .bottomLeading
        )
    }
}
