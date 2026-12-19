import SwiftUI

/// 1:1 复刻 Muse「资源库」标签（`frame_023` / `frame_024` / `frame_025`）：
/// 顶部胶囊分段「空间 | 作品」，把所有重后台模块（邮箱 / 足迹复盘 / 账本 / 项目 / 全览）与自留地作品干净收纳，点入原生推入全屏。
struct MuseSpacesView: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette

    enum Segment: String, CaseIterable, Identifiable {
        case spaces, creations
        var id: String { rawValue }
        var title: String {
            switch self {
            case .spaces: "空间"
            case .creations: "作品"
            }
        }
    }

    @Binding var gridMode: Bool
    @State private var segment: Segment = .spaces
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize

    private var gridColumns: [GridItem] {
        if dynamicTypeSize.isAccessibilitySize {
            return [GridItem(.flexible())]
        }
        return [
            GridItem(.flexible(), spacing: 12),
            GridItem(.flexible(), spacing: 12),
        ]
    }

    var body: some View {
        ScrollViewReader { proxy in
        ScrollView(showsIndicators: false) {
            VStack(alignment: .leading, spacing: 20) {
                Color.clear.frame(height: 0).id("spaces-top")
                // 统一采用 iOS 27 原生液态玻璃分段控件
                SpaceSegmentedControl(items: Segment.allCases, selection: $segment) { $0.title }

                if segment == .spaces {
                    spacesBody
                } else {
                    creationsBody
                }
            }
            .padding(.horizontal, 18)
            .padding(.top, 8)
            .padding(.bottom, 16)
        }
        .hkTabBarScrollFade()
        .background {
            MusePageBackdrop()
        }
        .hkScrollEdgeSoft(.vertical)
        .refreshable {
            await life.loadSpace(.sanctuary, force: true)
            await life.loadT3Overview(force: true)
            await life.refresh()
        }
        .task(id: life.owner) {
            guard life.owner else { return }
            async let s: Void = life.loadSpace(.sanctuary)
            async let t: Void = life.loadT3OverviewIfNeeded()
            _ = await (s, t)
        }
        .onChange(of: life.tabReselectTick) { _, _ in
            withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) {
                proxy.scrollTo("spaces-top", anchor: .top)
            }
        }
        }
    }

    // MARK: - 空间（列表 / 网格自由切换）

    @ViewBuilder
    private var spacesBody: some View {
        let items: [(MuseSpaceKind, String, String, String, Color)] = [
            (.atelier, "画桌", atelierSummary, "paintbrush.pointed.fill", Color(red: 0.78, green: 0.42, blue: 0.24)),
            (.economy, "账本", economySummary, "yensign.circle.fill", Color(red: 0.84, green: 0.54, blue: 0.14)),
            (.review, "足迹与复盘", reviewSummary, "map.fill", Color(red: 0.16, green: 0.65, blue: 0.45)),
            (.projects, "项目与工坊", projectsSummary, "square.stack.3d.up.fill", Color(red: 0.48, green: 0.38, blue: 0.84)),
        ]

        if gridMode {
            LazyVGrid(columns: gridColumns, spacing: 12) {
                ForEach(items, id: \.0) { kind, title, sub, icon, tint in
                    NavigationLink(value: StageNavRoute.space(kind)) {
                        VStack(alignment: .leading, spacing: 14) {
                            MuseFeedGlyph(symbol: icon, tint: tint)
                            VStack(alignment: .leading, spacing: 3) {
                                Text(title)
                                    .hkFont(16, .semibold)
                                    .foregroundStyle(palette.inkPrimary)
                                Text(sub)
                                    .hkFont(12.5)
                                    .foregroundStyle(palette.inkMuted)
                                    .lineLimit(1)
                            }
                        }
                        .padding(16)
                        .frame(maxWidth: .infinity, minHeight: 112, alignment: .topLeading)
                        .background(palette.surface, in: RoundedRectangle(cornerRadius: 20, style: .continuous))
                    }
                    .buttonStyle(HakoniwaPressStyle())
                }
            }
        } else {
            VStack(alignment: .leading, spacing: 0) {
                ForEach(Array(items.enumerated()), id: \.element.0) { idx, item in
                    let (kind, title, sub, icon, tint) = item
                    if idx > 0 { SpaceThinRule().padding(.leading, 54) }
                    NavigationLink(value: StageNavRoute.space(kind)) {
                        HStack(spacing: 14) {
                            MuseFeedGlyph(symbol: icon, tint: tint)
                            VStack(alignment: .leading, spacing: 2) {
                                Text(title)
                                    .hkFont(16, .semibold)
                                    .foregroundStyle(palette.inkPrimary)
                                Text(sub)
                                    .hkFont(13)
                                    .foregroundStyle(palette.inkMuted)
                                    .lineLimit(1)
                            }
                            Spacer()
                            Image(systemName: "chevron.right")
                                .font(.system(size: 12, weight: .semibold))
                                .foregroundStyle(palette.inkMuted.opacity(0.6))
                        }
                        .padding(.vertical, 13)
                        .spaceTextHalo()
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(HakoniwaPressStyle())
                }
            }
        }
    }

    // MARK: - 作品（自留地手作小工具）

    @ViewBuilder
    private var creationsBody: some View {
        if !life.owner {
            Text("解锁后查看自留地作品。")
                .hkFont(14.5)
                .foregroundStyle(palette.inkMuted)
        } else if life.sanctuaryCreations.isEmpty && life.spaceLoading.contains(.sanctuary) {
            ProgressView()
                .tint(palette.inkMuted)
                .frame(maxWidth: .infinity, minHeight: 140)
        } else if life.sanctuaryCreations.isEmpty, let err = life.spaceErrors[.sanctuary], !err.isEmpty {
            SpaceStatusBanner(message: err) {
                Task { await life.loadSpace(.sanctuary, force: true) }
            }
            .padding(.top, 8)
            .spaceTextHalo()
        } else if life.sanctuaryCreations.isEmpty {
            VStack(alignment: .leading, spacing: 10) {
                Text("还没有手作作品")
                    .hkFont(16, .semibold)
                    .foregroundStyle(palette.inkPrimary)
                Text("随时跟虹夏说“帮我做一个小工具”，做完就会收在这里。")
                    .hkFont(14)
                    .foregroundStyle(palette.inkMuted)
                SpaceActionPill(label: "让虹夏做一个", style: .secondary) {
                    Task {
                        await life.askAboutSpace(.sanctuary, object: "sanctuary", label: "自留地", prefill: "帮我在自留地里做个小工具：")
                    }
                }
            }
            .padding(.top, 8)
            .spaceTextHalo()
        } else {
            VStack(alignment: .leading, spacing: 12) {
                if let err = life.spaceErrors[.sanctuary], !err.isEmpty {
                    SpaceStatusBanner(message: err) {
                        Task { await life.loadSpace(.sanctuary, force: true) }
                    }
                }
                LazyVGrid(columns: gridColumns, spacing: 12) {
                ForEach(life.sanctuaryCreations) { item in
                    Button {
                        HibiHaptics.light()
                        life.activeSanctuarySlug = item.slug
                    } label: {
                        VStack(alignment: .leading, spacing: 8) {
                            HStack {
                                Text(item.kindLabel)
                                    .hkFont(11, .semibold)
                                    .foregroundStyle(palette.inkSecondary)
                                    .padding(.horizontal, 8)
                                    .padding(.vertical, 3)
                                    .background(palette.surfaceMuted, in: Capsule())
                                Spacer()
                                if item.heart {
                                    Image(systemName: "heart.fill")
                                        .font(.system(size: 12))
                                        .foregroundStyle(palette.coral)
                                }
                            }
                            Spacer(minLength: 10)
                            Text(item.title)
                                .hkFont(15.5, .bold)
                                .foregroundStyle(palette.inkPrimary)
                                .lineLimit(2)
                                .multilineTextAlignment(.leading)
                            if !item.nijikaWords.isEmpty {
                                Text(item.nijikaWords)
                                    .hkFont(12)
                                    .foregroundStyle(palette.inkMuted)
                                    .lineLimit(2)
                                    .multilineTextAlignment(.leading)
                            }
                        }
                        .padding(14)
                        .frame(maxWidth: .infinity, minHeight: 132, alignment: .topLeading)
                        .background(palette.surface, in: RoundedRectangle(cornerRadius: 20, style: .continuous))
                    }
                    .buttonStyle(HakoniwaPressStyle())
                }
                }
            }
        }
    }

    private var reviewSummary: String {
        if let p = life.dayPage?.page {
            let bits = [
                p.places.isEmpty ? nil : "\(p.places.count) 处足迹",
                p.words.isEmpty ? nil : "\(p.words.count) 句原话",
            ].compactMap { $0 }
            if !bits.isEmpty { return bits.joined(separator: " · ") }
        }
        return "那一天手账与轨迹"
    }

    private var economySummary: String {
        if let pf = life.observatory?.personalFinance {
            if let rem = pf.budgetRemaining, pf.budgetTotal > 0 {
                return "预算余 \(SpaceMoneyFormat.format(rem, currency: pf.currency))"
            }
            if let spent = pf.monthSpent, spent > 0 {
                return "本月已花 \(SpaceMoneyFormat.format(spent, currency: pf.currency))"
            }
        }
        return "个人与经营四本账"
    }

    private var projectsSummary: String {
        let waitingCnt = life.t3ActiveThreads.filter(\.isWaiting).count
        let liveCnt = life.t3ActiveThreads.filter(\.isLive).count
        if waitingCnt > 0 { return "\(waitingCnt) 条工坊等答复" }
        if !life.visibleHandoffs.isEmpty { return "\(life.visibleHandoffs.count) 份改动待验收" }
        if liveCnt > 0 { return "\(liveCnt) 条工坊进行中" }
        let t3Total = life.t3Overview?.threads.filter { !$0.settled }.count ?? 0
        if t3Total > 0 { return "\(t3Total) 条工坊会话" }
        let count = life.observatory?.projects.count ?? 0
        if count > 0 { return "\(count) 个活跃项目" }
        return "三机 T3 会话与项目进展"
    }

    private var atelierSummary: String {
        if !life.atelierImages.isEmpty { return "已收 \(life.atelierImages.count) 幅画作" }
        return "生图与壁纸创作"
    }
}
