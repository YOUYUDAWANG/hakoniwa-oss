import SwiftUI

enum CinemaIOSScheduleFilter: String, CaseIterable, Identifiable {
    case all = "全部"
    case following = "在追"
    case updated = "有未看"
    case topRated = "高分"
    var id: String { rawValue }
}

struct CinemaIOSScheduleTabView: View {
    @Environment(CinemaStore.self) private var store
    let onOpenIngest: () -> Void

    private static var todayWeekday: Int {
        let wd = Calendar.current.component(.weekday, from: Date())
        return wd == 1 ? 7 : wd - 1
    }

    @State private var selectedWeekday = CinemaIOSScheduleTabView.todayWeekday
    @State private var followingExpanded = true
    @State private var openLibraryID: String?
    @State private var showArchive = false
    @State private var query = ""
    @State private var filter: CinemaIOSScheduleFilter = .all

    private var trimmedQuery: String {
        query.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    searchAndFilterBar

                    if let err = store.scheduleError, store.schedule == nil {
                        VStack(spacing: 12) {
                            ContentUnavailableView("暂时读不到本周放送表", systemImage: "calendar.badge.exclamationmark", description: Text(err))
                            Button("重试") { store.ensureScheduleLoaded(forceRefresh: true) }
                                .font(.system(size: 14, weight: .semibold))
                                .foregroundStyle(Color.black.opacity(0.92))
                                .padding(.horizontal, 18)
                                .frame(height: 38)
                                .background(CinemaIOSTheme.primary, in: Capsule())
                        }
                        .padding(.top, 40)
                    } else if let sc = store.schedule {
                        if !trimmedQuery.isEmpty {
                            let all = Self.searchItems(sc)
                            let hits = Self.filterAndSort(items: all, query: trimmedQuery, filter: filter)
                            VStack(alignment: .leading, spacing: 12) {
                                HStack {
                                    Text("跨周搜索结果（\(hits.count)）")
                                        .font(.system(size: 14.5, weight: .semibold))
                                        .foregroundStyle(CinemaIOSTheme.primary)
                                    Spacer()
                                    Button("返回本周") { query = "" }
                                        .font(.system(size: 12.5, weight: .medium))
                                        .foregroundStyle(CinemaIOSTheme.secondary)
                                }
                                .padding(.horizontal, CinemaIOSTheme.gutter)

                                if hits.isEmpty {
                                    ContentUnavailableView(
                                        "没找到「\(trimmedQuery)」",
                                        systemImage: "magnifyingglass",
                                        description: Text("试试换个中文或日文原名，或放宽筛选。")
                                    )
                                    .padding(.top, 24)
                                } else {
                                    scheduleGrid(hits, showDay: true)
                                }
                            }
                        } else {
                            let following = Self.filterAndSort(items: sc.following, query: "", filter: filter)
                            if !following.isEmpty {
                                VStack(alignment: .leading, spacing: 12) {
                                    Button {
                                        withAnimation(.snappy(duration: 0.2)) { followingExpanded.toggle() }
                                    } label: {
                                        HStack(spacing: 6) {
                                            Text("我在追")
                                                .font(.system(size: 15.5, weight: .bold))
                                            Text("\(following.count)")
                                                .font(.system(size: 12.5, design: .monospaced))
                                                .foregroundStyle(CinemaIOSTheme.tertiary)
                                            Image(systemName: followingExpanded ? "chevron.down" : "chevron.right")
                                                .font(.system(size: 11, weight: .semibold))
                                                .foregroundStyle(CinemaIOSTheme.tertiary)
                                            Spacer()
                                        }
                                        .foregroundStyle(CinemaIOSTheme.primary)
                                    }
                                    .padding(.horizontal, CinemaIOSTheme.gutter)

                                    if followingExpanded {
                                        scheduleGrid(following, showDay: true)
                                    }
                                }
                            }

                            // 星期胶囊
                            ScrollView(.horizontal, showsIndicators: false) {
                                HStack(spacing: 8) {
                                    ForEach(sc.days) { day in
                                        let active = day.id == selectedWeekday
                                        let isToday = day.id == Self.todayWeekday
                                        let count = Self.filterAndSort(items: day.items, query: "", filter: filter).count
                                        Button {
                                            selectedWeekday = day.id
                                        } label: {
                                            HStack(spacing: 4) {
                                                Text(day.label)
                                                if isToday {
                                                    Text("今")
                                                        .font(.system(size: 10.5, weight: .bold))
                                                        .foregroundStyle(active ? Color.black.opacity(0.68) : CinemaIOSTheme.amberGlow)
                                                }
                                                Text("\(count)")
                                                    .font(.system(size: 11, design: .monospaced))
                                                    .foregroundStyle(active ? Color.black.opacity(0.55) : CinemaIOSTheme.tertiary)
                                            }
                                            .font(.system(size: 13, weight: active ? .semibold : .medium))
                                            .foregroundStyle(active ? Color.black.opacity(0.92) : CinemaIOSTheme.secondary)
                                            .padding(.horizontal, 13)
                                            .frame(height: 32)
                                            .background(active ? CinemaIOSTheme.primary : Color.white.opacity(0.08), in: Capsule())
                                        }
                                    }
                                }
                                .padding(.horizontal, CinemaIOSTheme.gutter)
                            }

                            if let day = sc.days.first(where: { $0.id == selectedWeekday }) {
                                let filtered = Self.filterAndSort(items: day.items, query: "", filter: filter)
                                if filtered.isEmpty {
                                    ContentUnavailableView(
                                        filter == .all ? "这一天暂无放送" : "这一天在「\(filter.rawValue)」下暂无番剧",
                                        systemImage: "calendar"
                                    )
                                    .padding(.top, 28)
                                } else {
                                    scheduleGrid(filtered, showDay: false)
                                }
                            }
                        }
                    } else {
                        CinemaIOSSkeletonGrid()
                            .padding(.horizontal, CinemaIOSTheme.gutter)
                            .padding(.top, 12)
                    }
                }
                .padding(.top, 8)
                .padding(.bottom, 36)
            }
            .background(CinemaIOSTheme.canvas)
            .refreshable {
                await store.ensureScheduleLoaded(forceRefresh: true)?.value
            }
            .navigationTitle("追番")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        showArchive = true
                    } label: {
                        Label("历季", systemImage: "calendar.badge.clock")
                    }
                }
            }
            .onAppear {
                store.ensureScheduleLoaded()
            }
            .navigationDestination(isPresented: $showArchive) {
                CinemaIOSDiscoveryShelfView(shelf: store.discovery.archive, archive: true, onOpenIngest: onOpenIngest)
                    .navigationTitle("历季番剧")
            }
            .navigationDestination(item: $openLibraryID) { id in
                CinemaIOSDetailView(itemID: id)
            }
            .onChange(of: openLibraryID) { oldVal, newVal in
                if newVal == nil, let oldVal, store.detailStack.last == oldVal {
                    store.popDetail()
                }
            }
            .navigationDestination(
                isPresented: Binding(
                    get: { store.activeSection == .schedule && store.discovery.selected != nil },
                    set: { if !$0 { store.discovery.close() } }
                )
            ) {
                if let sel = store.discovery.selected {
                    CinemaIOSExploreDetailView(
                        preview: sel,
                        onOpenLibrary: { id in openLibraryID = id },
                        onOpenIngest: onOpenIngest
                    )
                    .id(sel.path)
                }
            }
        }
    }

    private var searchAndFilterBar: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Image(systemName: "magnifyingglass")
                    .foregroundStyle(CinemaIOSTheme.secondary)
                TextField("跨周搜番名（中 / 日文原名）…", text: $query)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .submitLabel(.search)
                if !query.isEmpty {
                    Button { query = "" } label: {
                        Image(systemName: "xmark.circle.fill")
                            .foregroundStyle(CinemaIOSTheme.tertiary)
                    }
                }
            }
            .padding(.horizontal, 12)
            .frame(height: 38)
            .cinemaGlassCapsule()
            .padding(.horizontal, CinemaIOSTheme.gutter)

            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 7) {
                    ForEach(CinemaIOSScheduleFilter.allCases) { f in
                        let active = (filter == f)
                        Button(f.rawValue) {
                            filter = f
                        }
                        .font(.system(size: 12.5, weight: active ? .semibold : .medium))
                        .foregroundStyle(active ? Color.black.opacity(0.92) : CinemaIOSTheme.secondary)
                        .padding(.horizontal, 12)
                        .frame(height: 28)
                        .background(active ? CinemaIOSTheme.primary : Color.white.opacity(0.07), in: Capsule())
                    }
                }
                .padding(.horizontal, CinemaIOSTheme.gutter)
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

    static func filterAndSort(
        items: [CinemaScheduleItem],
        query: String,
        filter: CinemaIOSScheduleFilter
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
            case .following:
                return item.subscribed || item.inLibrary
            case .updated:
                return item.inLibrary && (item.unplayed ?? 0) > 0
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

    private func scheduleGrid(_ items: [CinemaScheduleItem], showDay: Bool) -> some View {
        let cols = [GridItem(.adaptive(minimum: 108, maximum: 168), spacing: 11)]
        return LazyVGrid(columns: cols, spacing: 18) {
            ForEach(items) { item in
                let metaLine: String = {
                    var parts: [String] = []
                    if let score = item.score, score > 0 {
                        parts.append(String(format: "★ %.1f", score))
                    }
                    if showDay, let wd = item.weekdayLabel, !wd.isEmpty {
                        parts.append(wd)
                    } else if item.subscribed {
                        parts.append("在追")
                    }
                    return parts.joined(separator: " · ")
                }()
                Button {
                    if item.inLibrary, !item.embyId.isEmpty {
                        openLibraryID = item.embyId
                    } else {
                        store.openAnime(item)
                    }
                } label: {
                    VStack(alignment: .leading, spacing: 6) {
                        Color.clear
                            .aspectRatio(2.0 / 3.0, contentMode: .fit)
                            .overlay {
                                CinemaIOSRemoteImage(urlString: item.poster, targetPixelSize: CGSize(width: 360, height: 540))
                            }
                            .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
                            .overlay(
                                RoundedRectangle(cornerRadius: 10, style: .continuous)
                                    .strokeBorder(Color.white.opacity(0.08), lineWidth: 0.5)
                            )
                            .overlay(alignment: .topTrailing) {
                                if item.inLibrary {
                                    Text(item.unplayed.map { $0 > 0 ? "\($0)" : "在库" } ?? "在库")
                                        .font(.system(size: 9.5, weight: .semibold, design: .monospaced))
                                        .foregroundStyle(CinemaIOSTheme.primary.opacity(0.94))
                                        .padding(.horizontal, 6.5)
                                        .padding(.vertical, 2)
                                        .background(CinemaIOSTheme.canvas.opacity(0.68), in: Capsule())
                                        .overlay(Capsule().strokeBorder(Color.white.opacity(0.16), lineWidth: 0.5))
                                        .padding(6)
                                } else if item.subscribed {
                                    Text("追番")
                                        .font(.system(size: 9.5, weight: .medium))
                                        .foregroundStyle(CinemaIOSTheme.primary.opacity(0.86))
                                        .padding(.horizontal, 6.5)
                                        .padding(.vertical, 2)
                                        .background(CinemaIOSTheme.canvas.opacity(0.64), in: Capsule())
                                        .overlay(Capsule().strokeBorder(Color.white.opacity(0.14), lineWidth: 0.5))
                                        .padding(6)
                                }
                            }

                        Text(item.name)
                            .font(.system(size: 12.5, weight: .semibold))
                            .foregroundStyle(CinemaIOSTheme.primary)
                            .lineLimit(1)

                        if !metaLine.isEmpty {
                            Text(metaLine)
                                .font(.system(size: 11))
                                .foregroundStyle(CinemaIOSTheme.tertiary)
                                .lineLimit(1)
                        }
                    }
                }
                .buttonStyle(.plain)
            }
        }
        .padding(.horizontal, CinemaIOSTheme.gutter)
    }
}
