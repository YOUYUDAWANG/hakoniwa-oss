import SwiftUI

/// 底栏一级「工坊」主页（对标原生 T3 iOS App）：
/// 按项目分组 / 时间流一键切换 + 三机筛选 + 全文检索 + 原生左滑收尾/归档/中断 & 右滑置顶 + 项目头 `+` 秒开新会话。
struct T3WorkshopTabView: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    enum GroupMode: String, CaseIterable {
        case byProject
        case timeline
    }

    static let manualOnlyStorageKey = "t3.workshop.manualOnly.v1"
    static let collapsedProjectsStorageKey = "t3.workshop.collapsedProjects.v1"
    static let casualExpandedStorageKey = "t3.workshop.casualExpanded.v1"
    static let casualProjectName = "随手对话"

    @State private var searchQuery: String = ""
    @State private var showSearchBar = false
    @FocusState private var searchFocused: Bool
    @State private var remoteMatches: [T3SearchMatch]?
    @State private var searching = false
    @State private var groupMode: GroupMode = .byProject
    @AppStorage(T3WorkshopTabView.manualOnlyStorageKey) private var manualOnly = false
    @AppStorage(T3WorkshopTabView.collapsedProjectsStorageKey) private var collapsedProjectsRaw = ""
    @AppStorage(T3WorkshopTabView.casualExpandedStorageKey) private var casualExplicitlyExpanded = false
    @State private var showSettled = false
    @State private var showArchivedSheet = false
    @State private var settlingBatch = false
    @State private var renamingThread: T3ThreadSummary?
    @State private var renameDraft = ""

    private var envFilter: String { life.t3SelectedEnvFilter }

    private var collapsedProjects: Set<String> {
        Self.parseCollapsedProjects(collapsedProjectsRaw)
    }

    static func parseCollapsedProjects(_ raw: String) -> Set<String> {
        Set(raw.split(separator: "\n").map(String.init).filter { !$0.isEmpty })
    }

    static func serializeCollapsedProjects(_ set: Set<String>) -> String {
        set.filter { !$0.isEmpty }.sorted().joined(separator: "\n")
    }

    static func orderedProjectGroups(from threads: [T3ThreadSummary]) -> [(project: String, threads: [T3ThreadSummary])] {
        var bucket: [String: [T3ThreadSummary]] = [:]
        var order: [String] = []
        for th in threads {
            let key = th.project.isEmpty ? "其他" : th.project
            if bucket[key] == nil { order.append(key) }
            bucket[key, default: []].append(th)
        }
        let hasRealProjects = order.contains { $0 != casualProjectName }
        if hasRealProjects, let idx = order.firstIndex(of: casualProjectName) {
            order.remove(at: idx)
            order.append(casualProjectName)
        }
        return order.map { ($0, bucket[$0] ?? []) }
    }

    static func isProjectCollapsed(
        _ project: String,
        hasRealProjects: Bool,
        explicitCollapsed: Set<String>,
        casualExpanded: Bool
    ) -> Bool {
        if project == casualProjectName && hasRealProjects {
            return !casualExpanded || explicitCollapsed.contains(project)
        }
        return explicitCollapsed.contains(project)
    }

    private var baseThreads: [T3ThreadSummary] {
        guard let ov = life.t3Overview else { return [] }
        let q = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return ov.threads.filter { item in
            if item.archived { return false }
            if manualOnly && item.isDispatch { return false }
            if !envFilter.isEmpty && item.environmentId != envFilter { return false }
            guard !q.isEmpty else { return true }
            let hay = "\(item.title) \(item.project) \(item.branch) \(item.latestMessage) \(item.deviceShortLabel) \(item.model)".lowercased()
            return hay.contains(q)
        }
    }

    private var pinnedThreads: [T3ThreadSummary] {
        baseThreads.filter { !$0.settled && !$0.needsAttention && !$0.isLive && $0.pinned }
    }

    private var regularOpenThreads: [T3ThreadSummary] {
        baseThreads.filter { !$0.settled && !$0.needsAttention && !$0.isLive && !$0.pinned }
    }

    private var settledThreads: [T3ThreadSummary] {
        baseThreads.filter { $0.settled && !$0.needsAttention && !$0.isLive }
    }

    private var settleableCount: Int {
        baseThreads.filter { !$0.settled && !$0.isLive && !$0.isWaiting && ["completed", "idle"].contains($0.normalizedStatus) }.count
    }

    private var projectGroups: [(project: String, threads: [T3ThreadSummary])] {
        Self.orderedProjectGroups(from: regularOpenThreads)
    }

    private var hasRealProjectGroups: Bool {
        projectGroups.contains { $0.project != Self.casualProjectName }
    }

    var body: some View {
        Group {
            if !life.owner {
                lockedPlaceholder
            } else {
                ScrollViewReader { proxy in
                    List {
                        // 直接定位到控制行，避免空列表行占用系统最小行高。
                        VStack(alignment: .leading, spacing: 10) {
                            topControlRow
                            if manualOnly {
                                HStack(spacing: 6) {
                                    Button {
                                        HibiHaptics.selection()
                                        withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) {
                                            manualOnly = false
                                        }
                                    } label: {
                                        HStack(spacing: 5) {
                                            Image(systemName: "person")
                                                .font(.system(size: 11, weight: .semibold))
                                            Text("仅看手动会话")
                                                .hkFont(12, .medium)
                                            Image(systemName: "xmark")
                                                .font(.system(size: 9.5, weight: .bold))
                                        }
                                        .foregroundStyle(palette.accentText)
                                        .padding(.horizontal, 10)
                                        .padding(.vertical, 5)
                                        .background(palette.accent.opacity(0.12), in: Capsule())
                                    }
                                    .buttonStyle(HakoniwaPressStyle())
                                    .accessibilityLabel("取消仅看手动会话筛选")
                                    Spacer()
                                }
                            }
                            if let ov = life.t3Overview, ov.reachable, !ov.primaryReachable {
                                HStack(spacing: 7) {
                                    Image(systemName: "wifi.exclamationmark")
                                        .font(.system(size: 12, weight: .semibold))
                                        .foregroundStyle(palette.accentText)
                                    Text(ov.engine == "kettu" ? "Mac Studio Kettu 暂离线，已显示其他设备会话" : "主工作台暂离线，已显示在线设备会话")
                                        .hkFont(12.5, .medium)
                                        .foregroundStyle(palette.inkSecondary)
                                        .lineLimit(1)
                                    Spacer()
                                }
                                .padding(.horizontal, 12)
                                .padding(.vertical, 7)
                                .background(palette.surface, in: RoundedRectangle(cornerRadius: 11, style: .continuous))
                                .overlay(
                                    RoundedRectangle(cornerRadius: 11, style: .continuous)
                                        .strokeBorder(palette.accent.opacity(0.32), lineWidth: 0.75)
                                )
                            }
                            if let deliveries = life.t3Overview?.deliveries, !deliveries.isEmpty, remoteMatches == nil, searchQuery.isEmpty {
                                activeDeliveriesStrip(deliveries)
                            }
                            if let cooling = life.t3Overview?.pool?.providers.filter(\.isCooling), !cooling.isEmpty {
                                coolingStrip(cooling)
                            }
                            if showSearchBar || !searchQuery.isEmpty || remoteMatches != nil {
                                searchBar
                                    .transition(.opacity.combined(with: .move(edge: .top)))
                            }
                            if !life.visibleHandoffs.isEmpty && remoteMatches == nil && searchQuery.isEmpty {
                                handoffBanner
                            }
                        }
                        .padding(.horizontal, 18)
                        .padding(.top, 6)
                        .padding(.bottom, 10)
                        .id("t3-workshop-top")
                        .listRowInsets(EdgeInsets())
                        .listRowBackground(Color.clear)
                        .listRowSeparator(.hidden)

                        if let err = life.t3Error, life.t3Overview == nil {
                            SpaceStatusBanner(message: err) {
                                Task { await life.loadT3Overview(force: true) }
                            }
                            .padding(.horizontal, 18)
                            .listRowInsets(EdgeInsets())
                            .listRowBackground(Color.clear)
                            .listRowSeparator(.hidden)
                        } else if let ov = life.t3Overview, !ov.reachable {
                            offlineCard(ov)
                                .padding(.horizontal, 18)
                                .listRowInsets(EdgeInsets())
                                .listRowBackground(Color.clear)
                                .listRowSeparator(.hidden)
                        } else if life.t3Loading && life.t3Overview == nil {
                            HStack {
                                Spacer()
                                ProgressView().tint(palette.inkMuted)
                                Spacer()
                            }
                            .padding(.vertical, 60)
                            .listRowBackground(Color.clear)
                            .listRowSeparator(.hidden)
                        } else if let matches = remoteMatches {
                            remoteSearchSections(matches)
                        } else if baseThreads.isEmpty {
                            emptyStateRow
                                .padding(.horizontal, 18)
                                .listRowInsets(EdgeInsets())
                                .listRowBackground(Color.clear)
                                .listRowSeparator(.hidden)
                        } else {
                            threadListSections
                        }
                    }
                    .listStyle(.plain)
                    .listSectionSpacing(8)
                    // 仅按任务归属变化动画，流式预览、计时和搜索输入不触发整表重排。
                    .animation(reduceMotion || !searchQuery.isEmpty || life.selectedTab != .workshop
                               ? nil : HakoniwaTheme.panel, value: life.t3Overview?.threads.compactMap { thread in
                        thread.priority.map { "\(thread.id):\($0.rawValue)" }
                    })
                    .scrollContentBackground(.hidden)
                    .scrollDismissesKeyboard(.interactively)
                    .hkTabBarScrollFade()
                    .hkScrollEdgeSoft(.vertical)
                    .refreshable {
                        await life.loadT3Overview(force: true)
                    }
                    .onChange(of: life.tabReselectTick) { _, _ in
                        guard life.selectedTab == .workshop else { return }
                        withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) {
                            proxy.scrollTo("t3-workshop-top", anchor: .top)
                        }
                    }
                }
            }
        }
        .background { MusePageBackdrop() }
        .task(id: life.owner) {
            guard life.owner else { return }
            await life.loadT3OverviewIfNeeded()
        }
        .task(id: life.selectedTab == .workshop && life.owner) {
            guard life.selectedTab == .workshop, life.owner, NSClassFromString("XCTestCase") == nil else { return }
            await life.loadT3Overview(force: false)
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(5))
                guard !Task.isCancelled else { break }
                if life.selectedTab == .workshop, life.activeT3Target == nil, !life.t3ActiveThreads.isEmpty {
                    await life.loadT3Overview(force: true)
                }
            }
        }
        .alert("重命名会话", isPresented: Binding(
            get: { renamingThread != nil },
            set: { if !$0 { renamingThread = nil } }
        )) {
            TextField("新标题", text: $renameDraft)
            Button("取消", role: .cancel) { renamingThread = nil }
            Button("保存") {
                guard let target = renamingThread else { return }
                let clean = renameDraft.trimmingCharacters(in: .whitespacesAndNewlines)
                renamingThread = nil
                guard !clean.isEmpty else { return }
                Task {
                    try? await life.organizeT3Thread(
                        threadId: target.threadId,
                        environmentId: target.environmentId,
                        action: "rename",
                        value: clean
                    )
                }
            }
        }
        .sheet(isPresented: $showArchivedSheet) {
            T3ArchivedThreadsSheet(environmentId: envFilter)
                .environment(life)
                .environment(\.hkPalette, palette)
        }
    }

    // MARK: - 未解锁占位

    private var lockedPlaceholder: some View {
        VStack(spacing: 14) {
            Spacer()
            Image(systemName: "terminal")
                .font(.system(size: 30, weight: .regular))
                .foregroundStyle(palette.inkMuted)
            Text("解锁后管理 Mac Studio Kettu 工坊会话")
                .hkFont(15.5, .medium)
                .foregroundStyle(palette.inkSecondary)
            SpaceActionPill(label: "解锁箱庭", style: .primary) {
                Task { await life.loginWithPasskey() }
            }
            Spacer()
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    // MARK: - 顶部控制带

    private var topControlRow: some View {
        let chips = life.t3Overview?.deviceChips ?? []
        return HStack(spacing: 8) {
            Menu {
                Picker("设备", selection: Binding(get: { envFilter }, set: { id in
                    life.t3SelectedEnvFilter = id
                    if remoteMatches != nil { Task { await performRemoteSearch() } }
                })) {
                    Text("全部设备").tag("")
                    ForEach(chips) { chip in
                        Text("\(chip.label) · \(chip.online ? "在线" : "离线")").tag(chip.id)
                    }
                }
            } label: {
                HStack(spacing: 6) {
                    if let chip = chips.first(where: { $0.id == envFilter }) {
                        Circle().fill(chip.online ? palette.mint : palette.inkMuted).frame(width: 7, height: 7)
                        Text(chip.label)
                    } else if let ov = life.t3Overview, ov.kettuOnline {
                        Circle().fill(palette.mint).frame(width: 7, height: 7)
                        Text("Studio · Kettu")
                    } else {
                        Text(envFilter.isEmpty ? "全部设备" : "设备不可用")
                    }
                    Image(systemName: "chevron.down").font(.caption2.bold())
                }
                .lineLimit(1)
                .hkFont(15, .semibold)
                .foregroundStyle(palette.inkPrimary)
                .frame(minHeight: 44)
            }
            Spacer(minLength: 0)

            // 墨色实心胶囊主按钮（对齐 user-taste 与网页端工坊）
            Button {
                HibiHaptics.light()
                let targetEnv = envFilter.isEmpty ? (life.t3Overview?.kettuOnline == true ? "kettu-studio" : "") : envFilter
                life.presentT3QuickCompose(project: "箱庭", environmentId: targetEnv)
            } label: {
                HStack(spacing: 4) {
                    Image(systemName: "plus")
                        .font(.system(size: 12, weight: .bold))
                    Text("新会话")
                        .hkFont(13, .semibold)
                }
                .foregroundStyle(palette.canvas)
                .padding(.horizontal, 13)
                .frame(height: 36)
                .background(palette.inkPrimary, in: Capsule())
            }
            .buttonStyle(HakoniwaPressStyle())
            .accessibilityLabel("新建工坊会话")

            Button {
                HibiHaptics.selection()
                withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) {
                    if showSearchBar && searchQuery.isEmpty && remoteMatches == nil {
                        showSearchBar = false
                        searchFocused = false
                    } else {
                        showSearchBar = true
                        searchFocused = true
                    }
                }
            } label: {
                Image(systemName: "magnifyingglass")
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundStyle((showSearchBar || !searchQuery.isEmpty) ? palette.accentText : palette.inkPrimary)
                    .frame(width: 44, height: 44)
                    .background(palette.surface, in: Circle())
                    .overlay(
                        Circle().strokeBorder(
                            (showSearchBar || !searchQuery.isEmpty) ? palette.accent.opacity(0.45) : palette.divider,
                            lineWidth: 0.75
                        )
                    )
            }
            .buttonStyle(HakoniwaPressStyle())
            .accessibilityLabel(showSearchBar ? "收起搜索框" : "搜索会话")

            Button {
                HibiHaptics.selection()
                withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) {
                    groupMode = (groupMode == .byProject) ? .timeline : .byProject
                }
            } label: {
                Image(systemName: groupMode == .byProject ? "folder" : "list.bullet")
                    .font(.system(size: 14.5, weight: .semibold))
                    .foregroundStyle(palette.inkPrimary)
                    .frame(width: 44, height: 44)
                    .background(palette.surface, in: Circle())
                    .overlay(Circle().strokeBorder(palette.divider, lineWidth: 0.75))
            }
            .buttonStyle(HakoniwaPressStyle())
            .accessibilityLabel(groupMode == .byProject ? "当前按项目分组，点按切换为时间流" : "当前按时间流，点按切换为按项目分组")

            moreMenu
        }
    }

    private var moreMenu: some View {
        let rel = T3TimeFormat.relative(life.t3Overview?.sampledAt ?? "")
        return Menu {
            Section(rel.isEmpty ? "" : "同步于 \(rel)") {
                Toggle(isOn: $manualOnly) {
                    Label("仅看手动会话", systemImage: "person")
                }

                if settleableCount > 0 {
                    Button {
                        guard !settlingBatch else { return }
                        settlingBatch = true
                        Task {
                            _ = try? await life.settleCompletedT3Threads(environmentId: envFilter)
                            settlingBatch = false
                        }
                    } label: {
                        Label("收尾跑完的 \(settleableCount) 条", systemImage: "checkmark.circle")
                    }
                    .disabled(settlingBatch)
                }

                Button {
                    showArchivedSheet = true
                } label: {
                    Label("查看已归档会话", systemImage: "archivebox")
                }

                Button {
                    life.projectsSegment = .projects
                    life.morePath = [.projects]
                    Task { await life.loadSpace(.projects) }
                } label: {
                    Label("项目进展与派活验收", systemImage: "square.stack.3d.up")
                }

                Divider()

                Button {
                    life.openFullT3Workbench(environmentId: envFilter, title: "完整工作台")
                } label: {
                    Label("打开网页工作台（终端/预览）", systemImage: "macwindow")
                }
            }
        } label: {
            Group {
                if settlingBatch {
                    ProgressView().controlSize(.small).tint(palette.inkMuted)
                } else {
                    Image(systemName: "ellipsis")
                        .font(.system(size: 14.5, weight: .semibold))
                        .foregroundStyle(palette.inkPrimary)
                }
            }
            .frame(width: 44, height: 44)
            .background(palette.surface, in: Circle())
            .overlay(Circle().strokeBorder(palette.divider, lineWidth: 0.75))
        }
        .accessibilityLabel("工坊更多选项")
    }

    private func coolingStrip(_ providers: [T3PoolProvider]) -> some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 6) {
                Text("冷却中")
                    .hkFont(11.5, .medium)
                    .foregroundStyle(palette.inkMuted)
                ForEach(providers) { p in
                    HStack(spacing: 4) {
                        Circle().fill(palette.accent).frame(width: 5, height: 5)
                        Text(p.displayLabel)
                            .hkFont(11.5, .medium)
                            .foregroundStyle(palette.inkMuted)
                        if !p.cooldownRemaining.isEmpty {
                            Text(p.cooldownRemaining)
                                .hkFont(11, .regular, mono: true)
                                .foregroundStyle(palette.inkMuted)
                        }
                    }
                    .padding(.horizontal, 9)
                    .padding(.vertical, 4)
                    .background(palette.surfaceMuted, in: Capsule())
                }
            }
        }
        .scrollClipDisabled()
    }

    private var searchBar: some View {
        HStack(spacing: 8) {
            Image(systemName: "magnifyingglass")
                .font(.system(size: 14, weight: .medium))
                .foregroundStyle(palette.inkMuted)
            TextField("搜会话、项目、分支或历史消息…", text: $searchQuery)
                .focused($searchFocused)
                .hkFont(14.5)
                .foregroundStyle(palette.inkPrimary)
                .submitLabel(.search)
                .onSubmit { Task { await performRemoteSearch() } }
                .onChange(of: searchQuery) { _, next in
                    if next.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                        remoteMatches = nil
                    }
                }
            if searching {
                ProgressView().controlSize(.small).tint(palette.inkMuted)
            } else if !searchQuery.isEmpty {
                Button {
                    searchQuery = ""
                    remoteMatches = nil
                } label: {
                    Image(systemName: "xmark.circle.fill")
                        .font(.system(size: 15))
                        .foregroundStyle(palette.inkMuted)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("清除搜索")
            } else {
                Button("收起") {
                    withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) {
                        searchFocused = false
                        showSearchBar = false
                    }
                }
                .hkFont(12.5, .medium)
                .foregroundStyle(palette.inkMuted)
                .buttonStyle(.plain)
            }
        }
        .padding(.horizontal, 13)
        .frame(minHeight: 40)
        .background(palette.surface, in: Capsule())
        .overlay(Capsule().strokeBorder(palette.divider, lineWidth: 0.75))
    }

    private func activeDeliveriesStrip(_ deliveries: [WorkshopDeliverySummary]) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Circle().fill(palette.accent).frame(width: 6, height: 6)
                Text("小夏的委托")
                    .hkFont(12, .semibold)
                    .foregroundStyle(palette.inkMuted)
                Spacer()
                Text("\(deliveries.count)")
                    .hkFont(11.5, .medium, mono: true)
                    .foregroundStyle(palette.inkMuted)
            }
            ForEach(deliveries.prefix(3)) { d in
                Button {
                    HibiHaptics.light()
                    life.openT3Thread(T3ThreadJumpTarget(
                        threadId: d.targetThreadId,
                        environmentId: d.environmentId,
                        title: d.displayTitle
                    ))
                } label: {
                    HStack(spacing: 8) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(d.displayTitle.isEmpty ? "工坊委托" : d.displayTitle)
                                .hkFont(14, .semibold)
                                .foregroundStyle(palette.inkPrimary)
                                .lineLimit(1)
                            Text([d.project, d.label, d.reason].filter { !$0.isEmpty }.joined(separator: " · "))
                                .hkFont(12)
                                .foregroundStyle(d.waiting ? palette.accentText : palette.inkSecondary)
                                .lineLimit(1)
                        }
                        Spacer(minLength: 4)
                        Text(d.engine == "kettu" ? "Kettu" : d.label)
                            .hkFont(11, .medium)
                            .foregroundStyle(palette.inkMuted)
                            .padding(.horizontal, 7)
                            .padding(.vertical, 2)
                            .background(palette.surfaceMuted, in: Capsule())
                        Image(systemName: "chevron.right")
                            .font(.system(size: 10.5, weight: .semibold))
                            .foregroundStyle(palette.inkMuted)
                    }
                    .padding(.vertical, 6)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
            }
        }
        .padding(.vertical, 4)
        .overlay(alignment: .bottom) { SpaceThinRule() }
    }

    private var handoffBanner: some View {
        Button {
            HibiHaptics.selection()
            life.projectsSegment = .projects
            life.morePath = [.projects]
            Task { await life.loadSpace(.projects) }
        } label: {
            HStack(spacing: 8) {
                Circle().fill(palette.accent).frame(width: 6.5, height: 6.5)
                Text("有 \(life.visibleHandoffs.count) 份派活改动等你验收")
                    .hkFont(13.5, .semibold)
                    .foregroundStyle(palette.inkPrimary)
                Spacer()
                Image(systemName: "chevron.right")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(palette.inkMuted)
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 10)
            .background(palette.surface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 14, style: .continuous)
                    .strokeBorder(palette.divider, lineWidth: 0.75)
            )
        }
        .buttonStyle(HakoniwaPressStyle())
    }

    // MARK: - 会话分组清单

    @ViewBuilder
    private var threadListSections: some View {
        ForEach(T3ThreadSummary.Priority.allCases, id: \.self) { priority in
            let rows = baseThreads.filter { $0.priority == priority }
            if !rows.isEmpty {
                Section {
                    ForEach(rows) { item in
                        threadRowCell(item, showProjectBadge: true)
                    }
                } header: {
                    sectionHeaderRow(title: priority.rawValue, count: rows.count)
                }
            }
        }

        if !pinnedThreads.isEmpty {
            Section {
                ForEach(pinnedThreads) { item in
                    threadRowCell(item, showProjectBadge: true)
                }
            } header: {
                sectionHeaderRow(title: "置顶", count: pinnedThreads.count)
            }
        }

        if groupMode == .byProject {
            let hasReal = hasRealProjectGroups
            let explicit = collapsedProjects
            ForEach(projectGroups, id: \.project) { group in
                let collapsed = Self.isProjectCollapsed(
                    group.project,
                    hasRealProjects: hasReal,
                    explicitCollapsed: explicit,
                    casualExpanded: casualExplicitlyExpanded
                )
                Section {
                    if !collapsed {
                        ForEach(group.threads) { item in
                            threadRowCell(item, showProjectBadge: false)
                        }
                    }
                } header: {
                    projectGroupHeader(project: group.project, count: group.threads.count, collapsed: collapsed)
                }
            }
        } else if !regularOpenThreads.isEmpty {
            Section {
                ForEach(regularOpenThreads) { item in
                    threadRowCell(item, showProjectBadge: true)
                }
            } header: {
                sectionHeaderRow(title: "最近会话", count: regularOpenThreads.count)
            }
        }

        if !settledThreads.isEmpty {
            Section {
                if showSettled {
                    ForEach(settledThreads) { item in
                        threadRowCell(item, showProjectBadge: true)
                    }
                }
            } header: {
                Button {
                    HibiHaptics.selection()
                    withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) {
                        showSettled.toggle()
                    }
                } label: {
                    HStack(spacing: 6) {
                        Text("已收尾")
                            .hkFont(13, .semibold)
                            .foregroundStyle(palette.inkMuted)
                        Text("\(settledThreads.count)")
                            .hkFont(12, .medium, mono: true)
                            .foregroundStyle(palette.inkMuted)
                        Image(systemName: showSettled ? "chevron.up" : "chevron.down")
                            .font(.system(size: 10.5, weight: .semibold))
                            .foregroundStyle(palette.inkMuted)
                        Spacer()
                    }
                    .padding(.vertical, 6)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .textCase(nil)
            }
        }
    }

    private func sectionHeaderRow(title: String, count: Int) -> some View {
        HStack(spacing: 6) {
            Text(title)
                .hkFont(12.5, .semibold)
                .foregroundStyle(palette.inkMuted)
            Text("\(count)")
                .hkFont(11.5, .medium, mono: true)
                .foregroundStyle(palette.inkMuted.opacity(0.85))
            Spacer()
        }
        .padding(.top, 8)
        .padding(.bottom, 2)
        .textCase(nil)
    }

    private func projectGroupHeader(project: String, count: Int, collapsed: Bool) -> some View {
        HStack(spacing: 8) {
            Button {
                HibiHaptics.selection()
                withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) {
                    var next = collapsedProjects
                    if collapsed {
                        next.remove(project)
                        if project == Self.casualProjectName {
                            casualExplicitlyExpanded = true
                        }
                    } else {
                        next.insert(project)
                        if project == Self.casualProjectName {
                            casualExplicitlyExpanded = false
                        }
                    }
                    collapsedProjectsRaw = Self.serializeCollapsedProjects(next)
                }
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: collapsed ? "chevron.right" : "chevron.down")
                        .font(.system(size: 10, weight: .bold))
                        .foregroundStyle(palette.inkMuted)
                        .frame(width: 12)
                    Text(project)
                        .hkFont(13.5, .semibold)
                        .foregroundStyle(palette.inkSecondary)
                    Text("\(count)")
                        .hkFont(11.5, .regular, mono: true)
                        .foregroundStyle(palette.inkMuted)
                    Spacer()
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            Button {
                HibiHaptics.light()
                life.presentT3QuickCompose(project: project, environmentId: envFilter)
            } label: {
                Image(systemName: "plus")
                    .font(.system(size: 12.5, weight: .semibold))
                    .foregroundStyle(palette.inkSecondary)
                    .frame(width: 28, height: 28)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("在\(project)下新开会话")
        }
        .padding(.top, 10)
        .padding(.bottom, 2)
        .textCase(nil)
    }

    private func threadRowCell(_ item: T3ThreadSummary, showProjectBadge: Bool) -> some View {
        T3WorkshopRow(item: item, showProjectBadge: showProjectBadge) {
            HibiHaptics.light()
            life.openT3Thread(item.jumpTarget)
        }
        .listRowInsets(EdgeInsets(top: 11, leading: 18, bottom: 11, trailing: 18))
        .listRowBackground(Color.clear)
        .listRowSeparatorTint(palette.divider)
        .swipeActions(edge: .trailing, allowsFullSwipe: !item.isLive) {
            if item.isLive {
                Button(role: .destructive) {
                    Task { try? await life.interruptT3Thread(threadId: item.threadId, environmentId: item.environmentId, activeRunId: item.activeRunId) }
                } label: {
                    Label("停止", systemImage: "stop.circle")
                }
                .tint(palette.coral)
            }
            if !item.settled {
                Button {
                    Task { try? await life.organizeT3Thread(threadId: item.threadId, environmentId: item.environmentId, action: "settle") }
                } label: {
                    Label("收尾", systemImage: "checkmark.circle")
                }
                .tint(palette.mint)
            } else {
                Button {
                    Task { try? await life.organizeT3Thread(threadId: item.threadId, environmentId: item.environmentId, action: "unsettle") }
                } label: {
                    Label("恢复", systemImage: "arrow.uturn.backward.circle")
                }
                .tint(palette.inkSecondary)
            }
            Button {
                Task { try? await life.organizeT3Thread(threadId: item.threadId, environmentId: item.environmentId, action: "archive") }
            } label: {
                Label("归档", systemImage: "archivebox")
            }
            .tint(.gray)
        }
        .swipeActions(edge: .leading, allowsFullSwipe: true) {
            Button {
                let act = item.pinned ? "unpin" : "pin"
                Task { try? await life.organizeT3Thread(threadId: item.threadId, environmentId: item.environmentId, action: act) }
            } label: {
                Label(item.pinned ? "取消置顶" : "置顶", systemImage: item.pinned ? "pin.slash" : "pin")
            }
            .tint(palette.accent)
        }
        .contextMenu {
            Button {
                let act = item.pinned ? "unpin" : "pin"
                Task { try? await life.organizeT3Thread(threadId: item.threadId, environmentId: item.environmentId, action: act) }
            } label: {
                Label(item.pinned ? "取消置顶" : "置顶会话", systemImage: item.pinned ? "pin.slash" : "pin")
            }
            Button {
                renameDraft = item.title
                renamingThread = item
            } label: {
                Label("重命名", systemImage: "pencil")
            }
            if item.isLive {
                Button(role: .destructive) {
                    Task { try? await life.interruptT3Thread(threadId: item.threadId, environmentId: item.environmentId, activeRunId: item.activeRunId) }
                } label: {
                    Label("停止运行", systemImage: "stop.circle")
                }
            }
            Button {
                let act = item.settled ? "unsettle" : "settle"
                Task { try? await life.organizeT3Thread(threadId: item.threadId, environmentId: item.environmentId, action: act) }
            } label: {
                Label(item.settled ? "恢复为活跃" : "收尾会话", systemImage: item.settled ? "arrow.uturn.backward.circle" : "checkmark.circle")
            }
            Button {
                Task { try? await life.organizeT3Thread(threadId: item.threadId, environmentId: item.environmentId, action: "archive") }
            } label: {
                Label("归档", systemImage: "archivebox")
            }
            Divider()
            Button {
                life.openFullT3Workbench(environmentId: item.environmentId, threadId: item.threadId, title: item.title)
            } label: {
                Label("在网页工作台打开", systemImage: "macwindow")
            }
        }
    }

    // MARK: - 搜索结果 / 离线 / 空态

    @ViewBuilder
    private func remoteSearchSections(_ matches: [T3SearchMatch]) -> some View {
        Section {
            if matches.isEmpty {
                Text("三台设备上没有搜到包含「\(searchQuery)」的历史会话。")
                    .hkFont(14)
                    .foregroundStyle(palette.inkMuted)
                    .padding(.vertical, 16)
                    .listRowBackground(Color.clear)
            } else {
                ForEach(matches) { hit in
                    Button {
                        HibiHaptics.light()
                        life.openT3Thread(T3ThreadJumpTarget(
                            threadId: hit.threadId,
                            environmentId: hit.environmentId,
                            title: hit.title
                        ))
                    } label: {
                        VStack(alignment: .leading, spacing: 5) {
                            HStack(spacing: 6) {
                                Text(hit.project)
                                    .hkFont(12, .semibold)
                                    .foregroundStyle(palette.inkSecondary)
                                Text("·")
                                    .foregroundStyle(palette.inkMuted)
                                Text(T3DeviceLabel.short(hit.environmentLabel.isEmpty ? hit.environmentId : hit.environmentLabel))
                                    .hkFont(11.5, .medium)
                                    .foregroundStyle(palette.inkMuted)
                                Spacer()
                                Image(systemName: "chevron.right")
                                    .font(.system(size: 11, weight: .semibold))
                                    .foregroundStyle(palette.inkMuted)
                            }
                            Text(hit.title)
                                .hkFont(15.5, .semibold)
                                .foregroundStyle(palette.inkPrimary)
                                .lineLimit(2)
                                .multilineTextAlignment(.leading)
                            if !hit.snippet.isEmpty {
                                Text(hit.snippet)
                                    .hkFont(13.5)
                                    .foregroundStyle(palette.inkSecondary)
                                    .lineLimit(2)
                                    .multilineTextAlignment(.leading)
                            }
                        }
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .listRowInsets(EdgeInsets(top: 10, leading: 18, bottom: 10, trailing: 18))
                    .listRowBackground(Color.clear)
                    .listRowSeparatorTint(palette.divider)
                }
            }
        } header: {
            HStack {
                Text("跨机全文搜索（\(matches.count)）")
                    .hkFont(12.5, .semibold)
                    .foregroundStyle(palette.inkMuted)
                Spacer()
                Button("返回列表") {
                    remoteMatches = nil
                }
                .hkFont(12.5, .medium)
                .foregroundStyle(palette.accentText)
            }
            .padding(.horizontal, 18)
            .padding(.vertical, 6)
            .textCase(nil)
        }
    }

    private func offlineCard(_ ov: T3OverviewResponse) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 6) {
                Circle().fill(palette.coral).frame(width: 7, height: 7)
                Text(ov.configured ? "工坊当前离线" : "工坊尚未连接")
                    .hkFont(15.5, .semibold)
                    .foregroundStyle(palette.inkPrimary)
                Spacer()
                let rel = T3TimeFormat.relative(ov.sampledAt)
                if !rel.isEmpty {
                    Text(rel)
                        .hkFont(12, .regular, mono: true)
                        .foregroundStyle(palette.inkMuted)
                }
            }
            Text(ov.detail ?? "Mac Studio Kettu 暂未连上，确认电脑已打开 Kettu 后重试。")
                .hkFont(14)
                .foregroundStyle(palette.inkSecondary)
            SpaceActionPill(label: "重新连接", style: .secondary) {
                Task { await life.loadT3Overview(force: true) }
            }
        }
        .padding(16)
        .background(palette.surface, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
    }

    private var emptyStateRow: some View {
        let quickProjects = ["箱庭", "年轮", "抽卡工坊", "日谷自拼盒"]
        return VStack(alignment: .leading, spacing: 12) {
            Text(searchQuery.isEmpty ? "今天想推进哪件事？" : "当前列表没有匹配项")
                .hkFont(17, .semibold)
                .foregroundStyle(palette.inkPrimary)
            Text(searchQuery.isEmpty
                 ? "选一个项目直接启动 Mac Studio Kettu 会话，或在聊天里让小夏全自动开发与验收。"
                 : "按键盘上的搜索键，可以在历史会话里做全文检索。")
                .hkFont(14)
                .foregroundStyle(palette.inkMuted)
            if searchQuery.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        ForEach(quickProjects, id: \.self) { proj in
                            Button {
                                HibiHaptics.light()
                                let targetEnv = envFilter.isEmpty ? (life.t3Overview?.kettuOnline == true ? "kettu-studio" : "") : envFilter
                                life.presentT3QuickCompose(project: proj, environmentId: targetEnv)
                            } label: {
                                Text(proj)
                                    .hkFont(13.5, .medium)
                                    .foregroundStyle(palette.inkPrimary)
                                    .padding(.horizontal, 14)
                                    .padding(.vertical, 7)
                                    .background(palette.surface, in: Capsule())
                                    .overlay(Capsule().strokeBorder(palette.divider, lineWidth: 0.75))
                            }
                            .buttonStyle(HakoniwaPressStyle())
                        }
                    }
                }
                .scrollClipDisabled()
            }
            if !searchQuery.isEmpty {
                SpaceActionPill(label: "全文搜「\(searchQuery)」", style: .secondary) {
                    Task { await performRemoteSearch() }
                }
            } else {
                SpaceActionPill(label: "新建 Kettu 会话", style: .primary) {
                    let targetEnv = envFilter.isEmpty ? (life.t3Overview?.kettuOnline == true ? "kettu-studio" : "") : envFilter
                    life.presentT3QuickCompose(environmentId: targetEnv)
                }
            }
        }
        .padding(.vertical, 20)
    }

    private func performRemoteSearch() async {
        let q = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty else {
            remoteMatches = nil
            return
        }
        searching = true
        defer { searching = false }
        if let hits = try? await life.searchT3Threads(query: q, environmentId: envFilter) {
            remoteMatches = hits
        }
    }
}

// MARK: - 单条工坊会话行（一行一件事、克制细线、一眼读清状态与设备）

struct T3WorkshopRow: View {
    @Environment(\.hkPalette) private var palette
    let item: T3ThreadSummary
    var showProjectBadge: Bool = true
    var onTap: () -> Void

    private var statusColor: Color {
        if item.isWaiting { return palette.accentText }
        if item.isFailed { return palette.coral }
        if item.isLive { return palette.mint }
        return palette.inkMuted
    }

    var body: some View {
        Button(action: onTap) {
            VStack(alignment: .leading, spacing: 5) {
                HStack(alignment: .center, spacing: 6) {
                    if item.isLive {
                        T3BreathingDot(color: palette.mint)
                        let startStamp = item.activeRunStartedAt.isEmpty ? item.updatedAt : item.activeRunStartedAt
                        TimelineView(.periodic(from: .now, by: 5)) { ctx in
                            let elapsed = T3TimeFormat.elapsed(since: startStamp, now: ctx.date)
                            Text(elapsed.isEmpty ? item.statusLabel : "已运行 \(elapsed)")
                                .hkFont(12, .semibold, mono: !elapsed.isEmpty)
                                .foregroundStyle(statusColor)
                        }
                    } else {
                        Circle()
                            .fill(statusColor)
                            .frame(width: 6.5, height: 6.5)
                        Text(item.statusLabel)
                            .hkFont(12, .semibold)
                            .foregroundStyle(statusColor)
                    }

                    if showProjectBadge {
                        Text("·")
                            .foregroundStyle(palette.inkMuted)
                        Text(item.project)
                            .hkFont(12, .semibold)
                            .foregroundStyle(palette.inkSecondary)
                    }

                    if item.pinned {
                        Image(systemName: "pin.fill")
                            .font(.system(size: 10))
                            .foregroundStyle(palette.accentText)
                    }

                    if item.isPlanMode {
                        Text("Plan")
                            .hkFont(10.5, .semibold, mono: true)
                            .foregroundStyle(palette.accentText)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 1.5)
                            .background(palette.accent.opacity(0.14), in: Capsule())
                    }

                    Spacer(minLength: 4)

                    if !item.isLive {
                        let rel = T3TimeFormat.relative(item.updatedAt)
                        if !rel.isEmpty {
                            Text(rel)
                                .hkFont(11.5, .regular, mono: true)
                                .foregroundStyle(palette.inkMuted)
                        }
                    }
                }

                Text(item.title)
                    .hkFont(16, .semibold)
                    .kerning(-0.2)
                    .foregroundStyle(palette.inkPrimary)
                    .lineLimit(2)
                    .multilineTextAlignment(.leading)

                let preview = item.previewLine
                if !preview.isEmpty {
                    Text(preview)
                        .hkFont(13.5)
                        .lineSpacing(2)
                        .foregroundStyle(item.isFailed ? palette.coral : (item.isWaiting ? palette.inkPrimary : palette.inkSecondary))
                        .lineLimit((item.isWaiting || item.isFailed) ? 2 : 1)
                        .multilineTextAlignment(.leading)
                }

                HStack(spacing: 7) {
                    Text(item.deviceShortLabel)
                        .hkFont(11, .medium)
                        .foregroundStyle(palette.inkMuted)
                        .padding(.horizontal, 6.5)
                        .padding(.vertical, 1.5)
                        .background(palette.surfaceMuted, in: Capsule())

                    if !item.shortModelLabel.isEmpty {
                        Text(item.shortModelLabel)
                            .hkFont(11, .regular, mono: true)
                            .foregroundStyle(palette.inkMuted)
                            .lineLimit(1)
                    }

                    if let pr = item.pullRequests.first, let num = pr.number {
                        Text("PR #\(num)")
                            .hkFont(10.5, .semibold, mono: true)
                            .foregroundStyle(palette.mint)
                    }

                    Spacer(minLength: 0)
                }
                .padding(.top, 1)
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}


// MARK: - 已归档会话浏览与恢复

struct T3ArchivedThreadsSheet: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.dismiss) private var dismiss

    var environmentId: String = ""

    @State private var threads: [T3ThreadSummary] = []
    @State private var loading = true
    @State private var errorMessage: String?

    var body: some View {
        NavigationStack {
            Group {
                if loading && threads.isEmpty {
                    VStack(spacing: 10) {
                        ProgressView().tint(palette.inkMuted)
                        Text("拉取已归档会话…")
                            .hkFont(13.5)
                            .foregroundStyle(palette.inkMuted)
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else if let errorMessage, threads.isEmpty {
                    VStack(spacing: 12) {
                        Text(errorMessage)
                            .hkFont(14)
                            .foregroundStyle(palette.coral)
                            .multilineTextAlignment(.center)
                            .padding(.horizontal, 24)
                        SpaceActionPill(label: "重试", style: .secondary) {
                            Task { await load() }
                        }
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else if threads.isEmpty {
                    VStack(spacing: 8) {
                        Image(systemName: "archivebox")
                            .font(.system(size: 26, weight: .light))
                            .foregroundStyle(palette.inkMuted)
                        Text("暂无已归档会话")
                            .hkFont(15, .medium)
                            .foregroundStyle(palette.inkSecondary)
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    List {
                        ForEach(threads) { item in
                            Button {
                                HibiHaptics.light()
                                dismiss()
                                life.openT3Thread(T3ThreadJumpTarget(
                                    threadId: item.threadId,
                                    environmentId: item.environmentId,
                                    title: item.title
                                ))
                            } label: {
                                VStack(alignment: .leading, spacing: 4) {
                                    HStack(spacing: 6) {
                                        Text(item.project)
                                            .hkFont(11.5, .semibold)
                                            .foregroundStyle(palette.accentText)
                                        Text("· \(item.deviceShortLabel)")
                                            .hkFont(11.5)
                                            .foregroundStyle(palette.inkMuted)
                                        Spacer()
                                        let rel = T3TimeFormat.relative(item.updatedAt)
                                        if !rel.isEmpty {
                                            Text(rel)
                                                .hkFont(11, .regular, mono: true)
                                                .foregroundStyle(palette.inkMuted)
                                        }
                                    }
                                    Text(item.title)
                                        .hkFont(15, .medium)
                                        .foregroundStyle(palette.inkPrimary)
                                        .lineLimit(2)
                                }
                                .padding(.vertical, 4)
                            }
                            .buttonStyle(.plain)
                            .listRowBackground(Color.clear)
                            .swipeActions(edge: .trailing, allowsFullSwipe: true) {
                                Button {
                                    Task { await restore(item) }
                                } label: {
                                    Label("恢复", systemImage: "arrow.uturn.backward")
                                }
                                .tint(palette.mint)
                            }
                        }
                    }
                    .listStyle(.plain)
                    .scrollContentBackground(.hidden)
                    .refreshable { await load() }
                }
            }
            .background(palette.canvas.ignoresSafeArea())
            .navigationTitle("已归档会话")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("完成") { dismiss() }
                }
            }
            .task {
                await load()
            }
        }
        .preferredColorScheme(palette.preferredColorScheme)
        .tint(palette.accent)
    }

    private func load() async {
        loading = true
        errorMessage = nil
        do {
            threads = try await life.fetchT3ArchivedThreads(environmentId: environmentId)
        } catch {
            errorMessage = error.localizedDescription
        }
        loading = false
    }

    private func restore(_ item: T3ThreadSummary) async {
        do {
            try await life.organizeT3Thread(
                threadId: item.threadId,
                environmentId: item.environmentId,
                action: "unarchive"
            )
            threads.removeAll { $0.id == item.id }
        } catch {
            errorMessage = error.localizedDescription
        }
    }
}
