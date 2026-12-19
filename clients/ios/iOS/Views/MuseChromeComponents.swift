import SwiftUI

/// Muse 1:1 圆形液态玻璃按钮（左上 `=`、关闭 `✕`、右上情境操作）。
struct MuseCircleGlassButton<Label: View>: View {
    @Environment(\.hkPalette) private var palette
    var size: CGFloat = 44
    var accessibility: String
    var action: () -> Void
    @ViewBuilder var label: () -> Label

    var body: some View {
        Button {
            HibiHaptics.light()
            action()
        } label: {
            label()
                .foregroundStyle(palette.inkPrimary)
                .frame(width: size, height: size)
                .modifier(MuseGlassCircleModifier())
                .contentShape(Circle())
        }
        .buttonStyle(HakoniwaPressStyle(scale: 0.94))
        .accessibilityLabel(accessibility)
    }
}

struct MuseGlassCircleModifier: ViewModifier {
    @Environment(\.hkPalette) private var palette
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency
    @Environment(\.colorSchemeContrast) private var contrast
    func body(content: Content) -> some View {
        let highContrast = (contrast == .increased)
        if #available(iOS 26.0, *), !reduceTransparency {
            content.glassEffect(.regular.interactive(), in: .circle)
        } else {
            content
                .background((reduceTransparency ? palette.opaqueSurface : palette.surface).opacity(reduceTransparency ? 1.0 : 0.94), in: Circle())
                .overlay(
                    Circle().strokeBorder(
                        highContrast ? palette.inkPrimary.opacity(0.35) : palette.divider,
                        lineWidth: highContrast ? 1.25 : 0.8
                    )
                )
                .shadow(color: .black.opacity(palette.isLight ? 0.06 : 0.20), radius: 8, y: 2)
        }
    }
}

/// 极简双横线 `=` 图标（1:1 对齐 Muse 左上角抽屉按钮）。
struct MuseTwoLineIcon: View {
    var body: some View {
        VStack(spacing: 5.5) {
            Capsule().frame(width: 17, height: 1.8)
            Capsule().frame(width: 17, height: 1.8)
        }
    }
}

/// 顶栏正中活头像（圆头像 + 下缘压悬浮玻璃名牌 + 随状态切换虹夏动作 + 原生圆形 Zoom 锚点）。
struct MuseLiveAvatarBadge: View {
    @Environment(\.hkPalette) private var palette
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    let mood: NijikaAvatarMood
    let size: CGFloat
    var showPill: Bool = true
    var labelOverride: String? = nil
    var zoomNamespace: Namespace.ID? = nil
    var zoomSourceID: String? = nil
    var onTap: (() -> Void)? = nil
    /// 给了它，名牌就是「选模型」的菜单（点头像仍然进中控页）。
    var onPickModel: (() -> Void)? = nil
    var badge: String? = nil

    private var pillText: String {
        labelOverride ?? mood.pillLabel
    }

    var body: some View {
        if let onPickModel {
            // 头像和名牌是两个点击目标：叠在一起排版，各管各的。
            ZStack(alignment: .bottom) {
                profileButton(
                    zoomableAvatarCircle
                        .padding(.bottom, showPill ? 12 : 0)
                )
                ChatModelTitleMenu(onPickModel: onPickModel) {
                    namePill(showsChevron: true)
                }
            }
        } else {
            profileButton(
                ZStack(alignment: .bottom) {
                    zoomableAvatarCircle
                        .padding(.bottom, showPill ? 12 : 0)
                    if showPill {
                        namePill(showsChevron: false)
                    }
                }
            )
        }
    }

    @ViewBuilder
    private func profileButton(_ content: some View) -> some View {
        if let onTap {
            Button {
                HibiHaptics.light()
                onTap()
            } label: {
                content
            }
            .buttonStyle(HakoniwaPressStyle(scale: 0.94))
            .accessibilityLabel("打开虹夏中控页")
        } else {
            content
        }
    }

    private func namePill(showsChevron: Bool) -> some View {
        HStack(spacing: 5) {
            if mood.showLiveDot && labelOverride == nil {
                Circle()
                    .fill(mood == .focusing ? palette.mint : palette.accent)
                    .frame(width: 6, height: 6)
            }
            Text(pillText)
                .hkFont(12.5, .semibold, maxScale: 1.35)
                .foregroundStyle(palette.inkPrimary)
                .lineLimit(1)
                .truncationMode(.tail)
            if showsChevron {
                if let badge {
                    Text(badge)
                        .hkFont(12, .medium, maxScale: 1.35)
                        .foregroundStyle(palette.inkSecondary)
                        .lineLimit(1)
                        .layoutPriority(1)
                }
                Image(systemName: "chevron.down")
                    .font(.system(size: 8.5, weight: .bold))
                    .foregroundStyle(palette.inkMuted)
            }
        }
        .frame(maxWidth: showsChevron ? 196 : 164)
        .fixedSize(horizontal: true, vertical: false)
        .padding(.horizontal, 12)
        .padding(.vertical, showsChevron ? 5 : 4)
        .spaceFloatingCapsule(prominence: 0.65, interactive: showsChevron)
    }

    @ViewBuilder
    private var zoomableAvatarCircle: some View {
        if #available(iOS 18.0, *), let zoomNamespace, let zoomSourceID {
            avatarCircle
                .matchedTransitionSource(id: zoomSourceID, in: zoomNamespace)
        } else {
            avatarCircle
        }
    }

    private var avatarCircle: some View {
        ZStack {
            Circle()
                .fill(
                    LinearGradient(
                        colors: palette.isLight
                            ? [Color(red: 0.99, green: 0.96, blue: 0.90), Color(red: 0.96, green: 0.93, blue: 0.87)]
                            : [Color(red: 0.22, green: 0.20, blue: 0.18), Color(red: 0.15, green: 0.14, blue: 0.13)],
                        startPoint: .topLeading,
                        endPoint: .bottomTrailing
                    )
                )

            Group {
                if mood.isFullPortrait {
                    Image(mood.imageName)
                        .resizable()
                        .scaledToFill()
                } else {
                    Image(mood.imageName)
                        .resizable()
                        .scaledToFit()
                        .padding(size * 0.08)
                }
            }
            .id(mood.imageName)
            .transition(.opacity.combined(with: .scale(scale: 0.92)))
        }
        .frame(width: size, height: size)
        .clipShape(Circle())
        .overlay(
            Circle().strokeBorder(
                mood == .thinking || mood == .working
                    ? palette.accent.opacity(0.65)
                    : Color.white.opacity(palette.isLight ? 0.92 : 0.22),
                lineWidth: (mood == .thinking || mood == .working) ? 2 : 1.2
            )
        )
        .shadow(color: .black.opacity(palette.isLight ? 0.10 : 0.35), radius: 10, y: 4)
        .animation(reduceMotion ? nil : HakoniwaTheme.snappy, value: mood)
    }
}

/// 全局悬浮顶栏（左 `=` 圆钮 + 中精简模型/模式下拉胶囊或页面标题 + 右情境钮；无头像圆框，通过原生 safeAreaBar 挂载）。
struct MuseFloatingTopBar<Trailing: View>: View {
    @Environment(\.hkPalette) private var palette
    let mood: NijikaAvatarMood
    let avatarNamespace: Namespace.ID
    var avatarSourceID: String = "nijika-profile-avatar"
    var titleOverride: String? = nil
    var onOpenDrawer: () -> Void
    var onOpenProfile: () -> Void
    var modelBadge: String? = nil
    var onPickModel: (() -> Void)? = nil
    @ViewBuilder var trailing: () -> Trailing

    private var pillText: String {
        titleOverride ?? mood.pillLabel
    }

    var body: some View {
        let row = HStack(alignment: .center) {
            MuseCircleGlassButton(accessibility: "打开导航抽屉", action: onOpenDrawer) {
                MuseTwoLineIcon()
            }

            Spacer(minLength: 8)

            centerContent

            Spacer(minLength: 8)

            trailing()
                .frame(minWidth: 44, minHeight: 44, alignment: .trailing)
        }
        .padding(.horizontal, 16)
        .padding(.top, 2)
        .padding(.bottom, 6)

        if #available(iOS 26.0, *) {
            GlassEffectContainer(spacing: 20) {
                row
            }
        } else {
            row
        }
    }

    @ViewBuilder
    private var centerContent: some View {
        if let onPickModel {
            ChatModelTitleMenu(onPickModel: onPickModel) {
                HStack(spacing: 5) {
                    if mood.showLiveDot && titleOverride == nil {
                        Circle()
                            .fill(mood == .focusing ? palette.mint : palette.accent)
                            .frame(width: 6, height: 6)
                    }
                    VStack(spacing: 1) {
                        Text(pillText)
                            .hkFont(13.5, .semibold, maxScale: 1.35)
                            .foregroundStyle(palette.inkPrimary)
                            .lineLimit(1)
                            .truncationMode(.tail)
                        if let modelBadge {
                            Text(modelBadge)
                                .hkFont(11, .medium, maxScale: 1.35)
                                .foregroundStyle(palette.inkSecondary)
                                .lineLimit(1)
                                .minimumScaleFactor(0.85)
                        }
                    }
                    Image(systemName: "chevron.down")
                        .font(.system(size: 9, weight: .bold))
                        .foregroundStyle(palette.inkMuted)
                }
                .frame(maxWidth: 210)
                .fixedSize(horizontal: true, vertical: false)
                .padding(.horizontal, 13)
                .padding(.vertical, 7)
                .spaceFloatingCapsule(prominence: 0.65, interactive: true)
            }
        } else if let title = titleOverride, !title.isEmpty {
            Text(title)
                .hkFont(16.5, .semibold, maxScale: 1.3)
                .foregroundStyle(palette.inkPrimary)
                .lineLimit(1)
                .spaceTextHalo()
        } else {
            Color.clear.frame(width: 1, height: 1)
        }
    }
}

/// Muse 底部 4 格纯图标液态玻璃胶囊（单一常驻同心滑动透镜 + 选中实心图标 + 纯净真玻璃透出底层内容）。
struct MuseGlassTabBar: View {
    @Environment(\.hkPalette) private var palette
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency
    @Environment(\.colorSchemeContrast) private var contrast
    @Binding var selection: AppTab
    var badgeTabs: Set<AppTab> = []
    var onReselect: ((AppTab) -> Void)? = nil

    @Namespace private var tabLensNS

    var body: some View {
        let tabs = AppTab.allCases
        let highContrast = (contrast == .increased)
        let lensFill = palette.isLight
            ? Color.black.opacity(highContrast ? 0.14 : 0.085)
            : Color.white.opacity(highContrast ? 0.24 : 0.16)

        let bar = HStack(spacing: 0) {
            ForEach(tabs) { tab in
                let active = (selection == tab)
                let hasBadge = badgeTabs.contains(tab)
                Button {
                    HibiHaptics.selection()
                    if selection == tab {
                        onReselect?(tab)
                    } else {
                        selection = tab
                    }
                } label: {
                    Image(systemName: active ? tab.activeSymbol : tab.symbol)
                        .font(.system(size: 19.5, weight: active ? .semibold : .regular))
                        .foregroundStyle(active ? palette.inkPrimary : palette.inkPrimary.opacity(highContrast ? 0.80 : 0.66))
                        .overlay(alignment: .topTrailing) {
                            if hasBadge {
                                Circle()
                                    .fill(palette.accent)
                                    .frame(width: 6.5, height: 6.5)
                                    .offset(x: 6, y: -3)
                            }
                        }
                        .frame(maxWidth: .infinity)
                        .frame(height: MuseChromeMetrics.tabBarHeight - 8)
                        .background {
                            if active {
                                Capsule()
                                    .fill(lensFill)
                                    .matchedGeometryEffect(id: "muse-active-tab-lens", in: tabLensNS)
                            }
                        }
                        .padding(.vertical, 4)
                        .contentShape(Rectangle())
                }
                .buttonStyle(HakoniwaPressStyle(scale: 0.92))
                .accessibilityLabel(hasBadge ? "\(tab.title)，有待处理项" : tab.title)
                .accessibilityAddTraits(active ? .isSelected : [])
            }
        }
        .padding(.horizontal, 4)
        .frame(height: MuseChromeMetrics.tabBarHeight)
        .animation(reduceMotion ? nil : HakoniwaTheme.snappy, value: selection)

        Group {
            if #available(iOS 26.0, *), !reduceTransparency {
                bar.glassEffect(.regular, in: .capsule)
            } else {
                bar
                    .background(reduceTransparency ? AnyShapeStyle(palette.opaqueSurface) : AnyShapeStyle(.ultraThinMaterial), in: Capsule())
                    .overlay(
                        Capsule().strokeBorder(
                            highContrast ? palette.inkPrimary.opacity(0.35) : palette.divider,
                            lineWidth: highContrast ? 1.25 : 0.8
                        )
                    )
                    .shadow(color: .black.opacity(palette.isLight ? 0.10 : 0.28), radius: 14, y: 4)
            }
        }
        .padding(.horizontal, MuseChromeMetrics.tabBarHorizontalInset)
    }
}

/// 动态 / 点子左侧精致彩色小图标（营造 Muse 的杂志级视觉锚点）。
struct MuseFeedGlyph: View {
    let symbol: String
    let tint: Color

    var body: some View {
        ZStack {
            RoundedRectangle(cornerRadius: 11, style: .continuous)
                .fill(tint.opacity(0.14))
            Image(systemName: symbol)
                .font(.system(size: 17, weight: .semibold))
                .foregroundStyle(tint)
        }
        .frame(width: 36, height: 36)
    }
}
