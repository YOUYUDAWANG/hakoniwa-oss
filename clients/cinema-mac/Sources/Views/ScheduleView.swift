import SwiftUI

enum ScheduleFilterMode: String, CaseIterable, Identifiable {
    case all = "全部"
    case updated = "有未看"
    case unsubscribed = "未追番"
    case topRated = "高分优先"
    var id: String { rawValue }
}

enum ScheduleLayoutMode: String, CaseIterable, Identifiable {
    case dayGrid = "按星期"
    case weekGrid = "全周总览"
    var id: String { rawValue }
}

/// 追番放送表（极简两行轻浮顶条 + 垂直自适应海报墙，彻底告别 2150pt 横滑看板与双文字链噪音）：
/// - 搜索收归顶栏统一入口（`store.scheduleSearchQuery`），释放首屏给番剧海报墙；
/// - 支持按星期快切海报墙与垂直自适应「全周总览」，零横滑；
/// - 海报干净克制，点击海报直达主详情，右键菜单提供片库/资料/问虹夏切换。
struct ScheduleView: View {
    @Environment(CinemaStore.self) private var store

    private static var todayBangumiWeekday: Int {
        let wd = Calendar.current.component(.weekday, from: Date())
        return wd == 1 ? 7 : wd - 1
    }

    @State private var selectedWeekday: Int = ScheduleView.todayBangumiWeekday
    @State private var filterMode: ScheduleFilterMode = .all
    @AppStorage("cinema.mac.scheduleFollowingExpanded") private var followingExpanded = true
    @AppStorage("cinema.mac.scheduleLayoutV2") private var layoutMode: ScheduleLayoutMode = .dayGrid

    private var trimmedQuery: String {
        store.scheduleSearchQuery.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    var body: some View {
        if store.discovery.archiveOpen {
            DiscoveryView(shelf: store.discovery.archive, archive: true)
        } else {
            weekly
        }
    }

    private var weekly: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                compactHeaderBar

                if store.schedule != nil, let error = store.scheduleError {
                    HStack(spacing: 10) {
                        Image(systemName: "exclamationmark.triangle.fill")
                            .foregroundStyle(CinemaTheme.amberGlow)
                        Text(error)
                            .font(.system(size: 12.5))
                            .foregroundStyle(CinemaTheme.secondary)
                        Spacer()
                        Button("重试同步") {
                            store.ensureScheduleLoaded(forceRefresh: true)
                        }
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(CinemaTheme.primary)
                        .buttonStyle(.plain)
                    }
                    .padding(.horizontal, 14)
                    .padding(.vertical, 10)
                    .background(Color.white.opacity(0.06), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                }

                if (store.isLoadingSchedule || store.scheduleError == nil) && store.schedule == nil {
                    CinemaSkeletonGrid(wide: false)
                } else if let err = store.scheduleError, store.schedule == nil {
                    VStack(spacing: 12) {
                        Image(systemName: "calendar.badge.exclamationmark")
                            .font(.system(size: 30, weight: .light))
                            .foregroundStyle(CinemaTheme.tertiary)
                        Text("暂时读不到本周放送表")
                            .font(.system(size: 16, weight: .semibold))
                            .foregroundStyle(CinemaTheme.primary)
                        Text(err)
                            .font(.system(size: 13))
                            .foregroundStyle(CinemaTheme.secondary)
                        Button("重试") {
                            store.ensureScheduleLoaded(forceRefresh: true)
                        }
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(Color.black.opacity(0.92))
                        .padding(.horizontal, 18)
                        .frame(height: 34)
                        .background(CinemaTheme.primary, in: Capsule())
                        .buttonStyle(.plain)
                        .padding(.top, 4)
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 80)
                } else if let sc = store.schedule {
                    if !trimmedQuery.isEmpty {
                        crossWeekSearchSection(sc)
                    } else {
                        let following = Self.filterAndSort(items: sc.following, query: "", filter: filterMode)
                        if !following.isEmpty {
                            VStack(alignment: .leading, spacing: 14) {
                                Button {
                                    followingExpanded.toggle()
                                } label: {
                                    HStack(spacing: 8) {
                                        Text("我在追")
                                            .font(.system(size: 15, weight: .semibold))
                                        Text("\(following.count)")
                                            .font(.system(size: 12, design: .monospaced))
                                            .foregroundStyle(CinemaTheme.tertiary)
                                        Image(systemName: followingExpanded ? "chevron.down" : "chevron.right")
                                            .font(.system(size: 10, weight: .semibold))
                                            .foregroundStyle(CinemaTheme.tertiary)
                                    }
                                    .foregroundStyle(CinemaTheme.primary)
                                    .contentShape(Rectangle())
                                }
                                .buttonStyle(.plain)
                                .accessibilityValue(followingExpanded ? "已展开" : "已收起")
                                if followingExpanded {
                                    posterGrid(following, showDay: true)
                                }
                            }
                        }

                        if layoutMode == .weekGrid {
                            fullWeekVerticalSection(sc)
                        } else {
                            singleDaySection(sc)
                        }
                    }
                }
            }
            .padding(.horizontal, CinemaTheme.gutter)
            .padding(.top, 16)
            .padding(.bottom, 64)
        }
        .safeAreaInset(edge: .top, spacing: 0) {
            Color.clear.frame(height: 56)
        }
        .ignoresSafeArea(edges: .top)
        .overlay(alignment: .top) {
            LinearGradient(
                stops: [
                    .init(color: CinemaTheme.canvas.opacity(0.95), location: 0.0),
                    .init(color: CinemaTheme.canvas.opacity(0.80), location: 0.62),
                    .init(color: CinemaTheme.canvas.opacity(0.0), location: 1.0),
                ],
                startPoint: .top,
                endPoint: .bottom
            )
            .frame(height: 76)
            .ignoresSafeArea(edges: .top)
            .allowsHitTesting(false)
        }
        .background(CinemaTheme.canvas)
        .onAppear { store.ensureScheduleLoaded() }
        .onReceive(NotificationCenter.default.publisher(for: .NSCalendarDayChanged)) { _ in
            selectedWeekday = Self.todayBangumiWeekday
            store.ensureScheduleLoaded()
        }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            store.ensureScheduleLoaded()
        }
    }

    // MARK: - 紧凑两行轻浮条（把首屏还给番剧海报墙）

    private var compactHeaderBar: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 12) {
                HStack(alignment: .firstTextBaseline, spacing: 10) {
                    Text("本周放送")
                        .font(.system(size: 24, weight: .bold))
                        .tracking(-0.5)
                        .foregroundStyle(CinemaTheme.primary)
                    if let sc = store.schedule {
                        Text(statusSummary(sc))
                            .font(.system(size: 12))
                            .foregroundStyle(CinemaTheme.tertiary)
                            .lineLimit(1)
                    }
                }

                Spacer(minLength: 8)

                // 状态快筛胶囊
                HStack(spacing: 4) {
                    ForEach(ScheduleFilterMode.allCases) { mode in
                        let active = (filterMode == mode)
                        Button {
                            filterMode = mode
                        } label: {
                            Text(mode.rawValue)
                                .font(.system(size: 12, weight: active ? .semibold : .medium))
                                .foregroundStyle(active ? CinemaTheme.amberGlow : CinemaTheme.secondary)
                                .padding(.horizontal, 10)
                                .frame(height: 28)
                                .background(active ? CinemaTheme.amber.opacity(0.18) : Color.white.opacity(0.07), in: Capsule())
                                .overlay(Capsule().strokeBorder(active ? CinemaTheme.amberGlow.opacity(0.45) : .clear, lineWidth: 0.75))
                                .contentShape(Capsule())
                        }
                        .buttonStyle(CinemaTactileButtonStyle())
                    }
                }

                // 视图切换：按星期 / 全周总览（均垂直自适应铺开，零横滑）
                HStack(spacing: 2) {
                    ForEach(ScheduleLayoutMode.allCases) { mode in
                        let active = (layoutMode == mode)
                        Button {
                            layoutMode = mode
                        } label: {
                            Text(mode.rawValue)
                                .font(.system(size: 11.5, weight: active ? .semibold : .regular))
                                .foregroundStyle(active ? CinemaTheme.amberGlow : CinemaTheme.primary.opacity(0.80))
                                .padding(.horizontal, 9)
                                .frame(height: 24)
                                .background(active ? CinemaTheme.amber.opacity(0.20) : Color.clear, in: Capsule())
                                .overlay(Capsule().strokeBorder(active ? CinemaTheme.amberGlow.opacity(0.45) : .clear, lineWidth: 0.7))
                                .contentShape(Capsule())
                        }
                        .buttonStyle(CinemaTactileButtonStyle())
                    }
                }
                .padding(3)
                .cinemaNavGlassCapsule()

                Button {
                    store.discovery.archiveOpen = true
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "calendar.badge.clock").font(.system(size: 11))
                        Text("历季")
                    }
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(CinemaTheme.primary)
                    .padding(.horizontal, 11)
                    .frame(height: 30)
                    .cinemaNavGlassCapsule(interactive: true)
                }
                .buttonStyle(CinemaTactileButtonStyle())

                Button {
                    store.ensureScheduleLoaded(forceRefresh: true)
                } label: {
                    Image(systemName: "arrow.clockwise")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(CinemaTheme.primary)
                        .frame(width: 30, height: 30)
                        .cinemaNavGlassCapsule(interactive: true)
                }
                .buttonStyle(CinemaTactileButtonStyle())
                .disabled(store.isLoadingSchedule)
                .help("刷新放送表与入库状态（⌘R）")
            }

            // 第二行：仅在「按星期」且非搜索态时展示紧凑星期胶囊条
            if layoutMode == .dayGrid, trimmedQuery.isEmpty, let sc = store.schedule, !sc.days.isEmpty {
                weekdaySelectorRow(sc)
            }
        }
    }

    private func weekdaySelectorRow(_ sc: CinemaScheduleResponse) -> some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 6) {
                ForEach(sc.days) { day in
                    let active = day.id == selectedWeekday
                    let isToday = day.id == Self.todayBangumiWeekday
                    let dayCount = Self.filterAndSort(items: day.items, query: "", filter: filterMode).count
                    Button {
                        selectedWeekday = day.id
                    } label: {
                        HStack(spacing: 5) {
                            Text(day.label)
                            if isToday {
                                Text("今天")
                                    .font(.system(size: 10.5, weight: .semibold))
                                    .foregroundStyle(CinemaTheme.amberGlow)
                            }
                            Text("\(dayCount)")
                                .font(.system(size: 11, weight: .medium, design: .monospaced))
                                .foregroundStyle(active ? CinemaTheme.amberGlow.opacity(0.82) : CinemaTheme.tertiary)
                        }
                        .font(.system(size: 13, weight: active ? .bold : .medium))
                        .foregroundStyle(active ? CinemaTheme.amberGlow : CinemaTheme.primary.opacity(0.82))
                        .padding(.horizontal, 13)
                        .frame(height: 30)
                        .background(
                            active ? CinemaTheme.amber.opacity(0.18) : Color.white.opacity(0.07),
                            in: Capsule()
                        )
                        .overlay(Capsule().strokeBorder(active ? CinemaTheme.amberGlow.opacity(0.45) : .clear, lineWidth: 0.75))
                        .contentShape(Capsule())
                    }
                    .buttonStyle(CinemaTactileButtonStyle())
                }
            }
        }
    }

    private func posterGrid(_ rows: [CinemaScheduleItem], showDay: Bool) -> some View {
        let minW = max(116, min(220, round(154 * store.posterScale)))
        let cols = [GridItem(.adaptive(minimum: minW, maximum: round(minW * 1.32)), spacing: 16)]
        return LazyVGrid(columns: cols, alignment: .leading, spacing: 24) {
            ForEach(rows) { item in
                SchedulePosterCard(item: item, showWeekdayMeta: showDay)
            }
        }
    }

    static func searchItems(_ sc: CinemaScheduleResponse) -> [CinemaScheduleItem] {
        var seen = Set<String>()
        var rows: [CinemaScheduleItem] = []
        for day in sc.days {
            for var item in day.items where seen.insert(item.id).inserted {
                if item.weekdayLabel?.isEmpty != false { item.weekdayLabel = day.label }
                rows.append(item)
            }
        }
        return rows + sc.following.filter { seen.insert($0.id).inserted }
    }

    private func crossWeekSearchSection(_ sc: CinemaScheduleResponse) -> some View {
        let rows = Self.searchItems(sc)
        let hits = Self.filterAndSort(items: rows, query: trimmedQuery, filter: filterMode)
        return VStack(alignment: .leading, spacing: 14) {
            HStack {
                Text("搜索结果（\(hits.count)）")
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundStyle(CinemaTheme.primary)
                Spacer()
                Button("返回本周") { store.scheduleSearchQuery = "" }
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundStyle(CinemaTheme.secondary)
                    .buttonStyle(.plain)
            }
            if hits.isEmpty {
                HStack(spacing: 14) {
                    if !Self.filterAndSort(items: rows, query: trimmedQuery, filter: .all).isEmpty {
                        Text("有匹配的番剧，但被当前筛选隐藏了。")
                        Button("清除筛选") { filterMode = .all }
                            .foregroundStyle(CinemaTheme.primary)
                            .buttonStyle(.plain)
                    } else {
                        Text("本周和在追的番剧里没有找到「\(trimmedQuery)」。")
                        Button("搜全部动画") {
                            store.openExplore(trimmedQuery, kind: .anime)
                        }
                        .foregroundStyle(CinemaTheme.primary)
                        .buttonStyle(.plain)
                    }
                }
                .font(.system(size: 13.5))
                .foregroundStyle(CinemaTheme.secondary)
                .padding(.vertical, 36)
            } else {
                posterGrid(hits, showDay: true)
            }
        }
    }

    private func singleDaySection(_ sc: CinemaScheduleResponse) -> some View {
        Group {
            if let day = sc.days.first(where: { $0.id == selectedWeekday }) ?? sc.days.first {
                let sorted = Self.filterAndSort(items: day.items, query: "", filter: filterMode)
                if sorted.isEmpty {
                    Text(filterMode == .all ? "这一天暂时没有放送条目。" : "这一天在「\(filterMode.rawValue)」筛选下暂无番剧。")
                        .font(.system(size: 13.5))
                        .foregroundStyle(CinemaTheme.secondary)
                        .padding(.vertical, 40)
                } else {
                    posterGrid(sorted, showDay: false)
                }
            }
        }
    }

    /// 垂直自适应「全周总览」：以今天为首，整面无框海报墙垂直往下铺开，彻底告别横向滚动 7 列看板。
    private func fullWeekVerticalSection(_ sc: CinemaScheduleResponse) -> some View {
        let orderedDays: [CinemaScheduleDay] = {
            guard !sc.days.isEmpty else { return [] }
            let today = Self.todayBangumiWeekday
            if let idx = sc.days.firstIndex(where: { $0.id == today }) {
                return Array(sc.days[idx...]) + Array(sc.days[..<idx])
            }
            return sc.days
        }()

        return LazyVStack(alignment: .leading, spacing: 28) {
            ForEach(orderedDays) { day in
                let isToday = (day.id == Self.todayBangumiWeekday)
                let items = Self.filterAndSort(items: day.items, query: "", filter: filterMode)
                if !items.isEmpty || filterMode == .all {
                    VStack(alignment: .leading, spacing: 14) {
                        HStack(spacing: 8) {
                            Text(day.label)
                                .font(.system(size: 16, weight: .bold))
                                .foregroundStyle(CinemaTheme.primary)
                            if isToday {
                                Text("今天")
                                    .font(.system(size: 10.5, weight: .semibold))
                                    .foregroundStyle(CinemaTheme.amberGlow)
                                    .padding(.horizontal, 7)
                                    .padding(.vertical, 2)
                                    .background(CinemaTheme.amber.opacity(0.16), in: Capsule())
                            }
                            Text("\(items.count) 部")
                                .font(.system(size: 12, design: .monospaced))
                                .foregroundStyle(CinemaTheme.tertiary)
                            Spacer()
                        }
                        .padding(.bottom, 2)
                        .overlay(alignment: .bottom) {
                            Rectangle()
                                .fill(CinemaTheme.hairline)
                                .frame(height: 0.6)
                        }

                        if items.isEmpty {
                            Text("这一天暂时没有放送条目。")
                                .font(.system(size: 12.5))
                                .foregroundStyle(CinemaTheme.tertiary)
                                .padding(.vertical, 8)
                        } else {
                            posterGrid(items, showDay: false)
                        }
                    }
                }
            }
        }
    }

    /// 纯函数过滤 + 排序（可单元测试）：在库未看 → 在库/已追 → 其余（或高分优先）。
    static func filterAndSort(
        items: [CinemaScheduleItem],
        query: String,
        filter: ScheduleFilterMode
    ) -> [CinemaScheduleItem] {
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let filtered = items.filter { item in
            if !q.isEmpty {
                let hitZh = item.name.lowercased().contains(q)
                let hitJp = item.nameJp.lowercased().contains(q)
                guard hitZh || hitJp else { return false }
            }
            switch filter {
            case .all, .topRated:
                return true
            case .updated:
                return item.inLibrary && (item.unplayed ?? 0) > 0
            case .unsubscribed:
                return !item.inLibrary && !item.subscribed
            }
        }

        if filter == .topRated {
            return filtered.enumerated().sorted { lhs, rhs in
                let sl = lhs.element.score ?? 0
                let sr = rhs.element.score ?? 0
                if abs(sl - sr) > 0.01 { return sl > sr }
                return lhs.offset < rhs.offset
            }.map(\.element)
        }

        func priority(_ item: CinemaScheduleItem) -> Int {
            if item.inLibrary && (item.unplayed ?? 0) > 0 { return 0 }
            if item.inLibrary || item.subscribed { return 1 }
            return 2
        }
        return filtered.enumerated().sorted { lhs, rhs in
            let pl = priority(lhs.element)
            let pr = priority(rhs.element)
            if pl != pr { return pl < pr }
            return lhs.offset < rhs.offset
        }.map(\.element)
    }

    private func statusSummary(_ sc: CinemaScheduleResponse) -> String {
        let total = sc.days.reduce(0) { $0 + $1.items.count }
        guard let date = store.scheduleLoadedAt else { return "共 \(total) 部" }
        let stamp = date.formatted(date: Calendar.current.isDateInToday(date) ? .omitted : .abbreviated,
                                   time: .shortened)
        return "共 \(total) 部 · \(stamp) 更新"
    }
}

private struct SchedulePosterCard: View {
    @Environment(CinemaStore.self) private var store
    let item: CinemaScheduleItem
    let showWeekdayMeta: Bool
    @State private var hovered = false

    private var scheduleMeta: String {
        var parts: [String] = []
        if showWeekdayMeta, let wd = item.weekdayLabel, !wd.isEmpty {
            parts.append(wd)
        } else if !item.airDate.isEmpty {
            parts.append(item.airDate)
        }
        return parts.joined(separator: " · ")
    }

    private func openPrimary() {
        if item.inLibrary && !item.embyId.isEmpty {
            store.openDetail(itemID: item.embyId)
        } else {
            store.openAnime(item)
        }
    }

    var body: some View {
        Button(action: openPrimary) {
            VStack(alignment: .leading, spacing: 7) {
                Color.clear
                    .aspectRatio(2.0 / 3.0, contentMode: .fit)
                    .overlay {
                        RemoteImage(
                            urlString: item.poster,
                            contentMode: .fill,
                            targetPixelSize: CGSize(width: 340, height: 510),
                            fallbackSymbol: "tv",
                            loadDelayMs: 50
                        )
                        .equatable()
                    }
                    .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                    .overlay(alignment: .topTrailing) {
                        if item.inLibrary {
                            Text(verbatim: item.unplayed.map { $0 > 0 ? "\($0)" : "在库" } ?? "在库")
                                .font(.system(size: 10, weight: .semibold, design: .monospaced))
                                .foregroundStyle(CinemaTheme.primary.opacity(0.94))
                                .padding(.horizontal, 7)
                                .padding(.vertical, 2.5)
                                .background(CinemaTheme.canvas.opacity(0.68), in: Capsule())
                                .overlay(Capsule().strokeBorder(Color.white.opacity(0.16), lineWidth: 0.5))
                                .padding(7)
                        } else if item.subscribed {
                            Text("追番")
                                .font(.system(size: 10, weight: .medium))
                                .foregroundStyle(CinemaTheme.primary.opacity(0.86))
                                .padding(.horizontal, 7)
                                .padding(.vertical, 2.5)
                                .background(CinemaTheme.canvas.opacity(0.64), in: Capsule())
                                .overlay(Capsule().strokeBorder(Color.white.opacity(0.14), lineWidth: 0.5))
                                .padding(7)
                        }
                    }
                    .overlay(alignment: .bottomLeading) {
                        if let score = item.score, score > 0 {
                            Text(String(format: "★ %.1f", score))
                                .font(.system(size: 11, weight: .semibold, design: .monospaced))
                                .foregroundStyle(CinemaTheme.amberGlow)
                                .padding(.horizontal, 8)
                                .frame(height: 22)
                                .background(Color.black.opacity(0.76), in: Capsule())
                                .overlay(Capsule().strokeBorder(Color.white.opacity(0.14), lineWidth: 0.5))
                                .padding(7)
                        }
                    }
                    .overlay(alignment: .bottomTrailing) {
                        if hovered && item.inLibrary && !item.embyId.isEmpty {
                            Button {
                                store.openAnime(item)
                            } label: {
                                Image(systemName: "info")
                                    .font(.system(size: 11, weight: .semibold))
                                    .foregroundStyle(CinemaTheme.primary)
                                    .frame(width: 26, height: 26)
                                    .background(CinemaTheme.canvas.opacity(0.76), in: Circle())
                                    .overlay(Circle().strokeBorder(Color.white.opacity(0.18), lineWidth: 0.6))
                            }
                            .buttonStyle(CinemaTactileButtonStyle())
                            .padding(7)
                            .help("查看番剧资料与分季")
                        }
                    }
                    .overlay {
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .strokeBorder(
                                hovered ? Color.white.opacity(0.36) : Color.white.opacity(0.07),
                                lineWidth: hovered ? 1.0 : 0.5
                            )
                    }
                    .scaleEffect(hovered ? 1.026 : 1.0)
                    .animation(.easeOut(duration: 0.16), value: hovered)

                Text(verbatim: item.name)
                    .font(.system(size: 13.5, weight: .semibold))
                    .foregroundStyle(hovered ? .white : CinemaTheme.primary.opacity(0.92))
                    .lineLimit(1)

                if !scheduleMeta.isEmpty {
                    Text(verbatim: scheduleMeta)
                        .font(.system(size: 11.5))
                        .foregroundStyle(CinemaTheme.tertiary)
                        .lineLimit(1)
                }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(CinemaTactileButtonStyle())
        .help(item.nameJp.isEmpty || item.nameJp == item.name ? item.name : item.name + "\n" + item.nameJp)
        .onHover { hovered = $0 }
        .contextMenu {
            if item.inLibrary && !item.embyId.isEmpty {
                Button("打开影库详情") { store.openDetail(itemID: item.embyId) }
            }
            Button("查看番剧资料与入库") { store.openAnime(item) }
            Divider()
            Button("问虹夏聊聊这部") {
                store.openAskNijika(
                    itemID: item.embyId,
                    title: item.name,
                    subtitle: item.weekdayLabel ?? "本周新番",
                    summary: item.nameJp,
                    prefill: "我在追番表看到《\(item.name)》，想和你聊聊："
                )
            }
        }
    }
}
