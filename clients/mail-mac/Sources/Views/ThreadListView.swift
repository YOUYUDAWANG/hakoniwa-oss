import SwiftUI

struct ThreadListView: View {
    @Environment(MailStore.self) private var store

    private var showingClusters: Bool {
        store.isShowingBundleClusters
    }

    /// 原生 macOS 多选绑定：原生支持 ⌘A 全选、⌘点击 逐项增减、⇧点击 / ⇧↑↓ 连续框选
    private var multiSelectionBinding: Binding<Set<String>> {
        Binding(
            get: {
                if !store.multiSelectedIDs.isEmpty {
                    return store.multiSelectedIDs
                }
                if let id = store.selectedThreadID {
                    return [id]
                }
                return []
            },
            set: { newSet in
                if newSet.count > 1 {
                    if newSet != Set(store.threads.map(\.id)) {
                        store.allInCurrentViewSelected = false
                    }
                    store.multiSelectedIDs = newSet
                    if let cur = store.selectedThreadID, !newSet.contains(cur),
                       let firstMatch = store.threads.first(where: { newSet.contains($0.id) }) {
                        store.selectThread(firstMatch)
                    }
                } else if let only = newSet.first {
                    store.allInCurrentViewSelected = false
                    if !store.multiSelectedIDs.isEmpty {
                        store.multiSelectedIDs.removeAll()
                    }
                    if store.selectedThreadID != only,
                       let found = store.threads.first(where: { $0.id == only }) {
                        store.selectThread(found)
                    }
                } else {
                    store.allInCurrentViewSelected = false
                    store.multiSelectedIDs.removeAll()
                }
            }
        )
    }

    var body: some View {
        VStack(spacing: 0) {
            listHeaderStrip
            MailHairline()

            Group {
                if let err = store.listError, store.threads.isEmpty && store.clusters.isEmpty {
                    emptyStateView(
                        icon: "wifi.exclamationmark",
                        title: "无法加载邮件",
                        subtitle: err,
                        actionTitle: "重试"
                    ) {
                        Task { await store.loadThreads(fresh: false) }
                    }
                } else if showingClusters {
                    clustersList
                } else if store.threads.isEmpty && !store.isLoadingList {
                    emptyStateView(
                        icon: store.searchQuery.isEmpty ? "tray" : "magnifyingglass",
                        title: store.searchQuery.isEmpty ? "这里很干净" : "没有本地匹配",
                        subtitle: store.searchQuery.isEmpty
                            ? store.selectedTab.emptyHint
                            : "未找到本地匹配邮件，可继续搜索远端邮箱全部历史",
                        actionTitle: (!store.searchQuery.isEmpty && !store.isOfflineFallback) ? "搜索远端历史邮件" : nil
                    ) {
                        Task { await store.runRemoteSearch() }
                    }
                } else {
                    rockSteadyNativeList
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .background(MailTheme.listCanvas)
    }

    // MARK: - Minimal List Header Strip (筛选 + 安全收纳高危「全部已读」到二级菜单)

    private var listHeaderStrip: some View {
        @Bindable var store = store
        return HStack(spacing: 6) {
            if !store.activeBundleDomain.isEmpty {
                Button {
                    store.exitBundleCluster()
                } label: {
                    HStack(spacing: 3) {
                        Image(systemName: "chevron.left").font(.system(size: 10, weight: .semibold))
                        Text("自动聚合").font(.system(size: 11.5, weight: .medium))
                    }
                }
                .buttonStyle(MailGhostButtonStyle(active: true, compact: true))
            } else if store.isOfflineFallback {
                HStack(spacing: 4) {
                    Image(systemName: "wifi.slash").font(.system(size: 10))
                    Text("离线缓存").font(.system(size: 11, weight: .medium))
                }
                .foregroundStyle(MailTheme.warning)
            } else if store.unreadOnly || store.hasAttachmentOnly {
                if store.unreadOnly {
                    filterChip("仅未读") { store.toggleUnreadOnly() }
                }
                if store.hasAttachmentOnly {
                    filterChip("有附件") { store.toggleHasAttachmentOnly() }
                }
            } else {
                Text(headerSummaryLabel)
                    .font(.system(size: 11.5).monospacedDigit())
                    .foregroundStyle(MailTheme.inkMuted)
                    .lineLimit(1)
            }

            Spacer(minLength: 4)

            if !store.searchQuery.trimmingCharacters(in: .whitespaces).isEmpty && !store.isOfflineFallback {
                Button {
                    Task { await store.runRemoteSearch() }
                } label: {
                    Label(store.isRemoteSearchMode ? "远端结果" : "查远端历史", systemImage: "globe")
                }
                .buttonStyle(MailCapsuleButtonStyle(size: .mini, active: store.isRemoteSearchMode))
            }

            Button {
                store.toggleUnreadOnly()
            } label: {
                Image(systemName: store.unreadOnly ? "line.3.horizontal.decrease.circle.fill" : "line.3.horizontal.decrease")
            }
            .buttonStyle(MailIconActionButtonStyle(active: store.unreadOnly, accentActive: store.unreadOnly, diameter: 24))
            .help(store.unreadOnly ? "已开启：仅看未读 (⌘L)" : "仅看未读 (⌘L)")

            Menu {
                Toggle("仅有附件", isOn: Binding(
                    get: { store.hasAttachmentOnly },
                    set: { _ in store.toggleHasAttachmentOnly() }
                ))
                if store.selectedTab == .bundle {
                    Toggle("按平台聚合", isOn: Binding(
                        get: { store.bundleGrouped },
                        set: { _ in store.toggleBundleGrouped() }
                    ))
                }
                Menu("列表密度") {
                    ForEach(MailListDensity.allCases) { d in
                        Button {
                            store.listDensity = d
                        } label: {
                            Label(d.label, systemImage: store.listDensity == d ? "checkmark" : "")
                        }
                    }
                }
                Toggle("显示发件人头像", isOn: $store.showListAvatars)
                Divider()
                Button("将当前栏全部标为已读") {
                    Task { await store.markAllRead() }
                }
                .disabled(store.isMarkingAllRead)
                Button("将所有邮箱全部标为已读") {
                    Task { await store.markAllRead(allMailboxes: true) }
                }
                .disabled(store.isMarkingAllRead)
            } label: {
                Image(systemName: "ellipsis")
                    .font(.system(size: 12))
                    .foregroundStyle(MailTheme.inkSecondary)
                    .frame(width: 24, height: 24)
            }
            .menuStyle(.borderlessButton)
            .menuIndicator(.hidden)
            .frame(width: 24)
            .help("筛选与批量已读选项")
        }
        .padding(.horizontal, 12)
        .frame(height: 36)
    }

    private var headerSummaryLabel: String {
        if showingClusters {
            return "\(store.clusters.count) 个平台"
        }
        let n = store.threads.count
        if n == 0 { return store.isLoadingList ? "正在加载…" : "空" }
        return "\(n)\(store.hasMore ? "+" : "") 组会话"
    }

    private func filterChip(_ title: String, onRemove: @escaping () -> Void) -> some View {
        HStack(spacing: 4) {
            Text(title)
                .font(.system(size: 11, weight: .medium))
            Button(action: onRemove) {
                Image(systemName: "xmark")
                    .font(.system(size: 8.5, weight: .bold))
            }
            .buttonStyle(.plain)
        }
        .foregroundStyle(MailTheme.inkPrimary)
        .padding(.horizontal, 8)
        .padding(.vertical, 3)
        .background(MailTheme.selectedFill, in: Capsule(style: .continuous))
        .overlay(
            Capsule(style: .continuous)
                .strokeBorder(MailTheme.hairline, lineWidth: 0.5)
        )
    }

    private func emptyStateView(icon: String, title: String, subtitle: String, actionTitle: String?, action: @escaping () -> Void) -> some View {
        VStack(spacing: 10) {
            Image(systemName: icon)
                .font(.system(size: 24, weight: .light))
                .foregroundStyle(MailTheme.inkMuted)
            Text(title)
                .font(.system(size: 14, weight: .semibold))
                .foregroundStyle(MailTheme.inkPrimary)
            Text(subtitle)
                .font(.system(size: 12.5))
                .foregroundStyle(MailTheme.inkSecondary)
                .multilineTextAlignment(.center)
                .frame(maxWidth: 240)
            if let actionTitle {
                Button(actionTitle, action: action)
                    .buttonStyle(MailPrimaryButtonStyle(size: .compact))
                    .padding(.top, 4)
            }
        }
        .padding(24)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    // MARK: - Clean Native List with Hover Micro-Actions

    private var rockSteadyNativeList: some View {
        let showAccountDot = store.selectedAccount == "all" && store.accounts.count > 1

        return List(selection: multiSelectionBinding) {
            if !store.remoteSearchErrors.isEmpty {
                VStack(alignment: .leading, spacing: 2) {
                    ForEach(store.remoteSearchErrors, id: \.account) { e in
                        Text("\(e.account)：\(e.error)")
                            .font(.system(size: 11))
                            .foregroundStyle(MailTheme.warning)
                    }
                }
                .listRowBackground(Color.clear)
            }

            ForEach(store.groupedSections) { section in
                Section {
                    ForEach(section.items) { thread in
                        AppleMailRowCell(
                            thread: thread,
                            showAccountDot: showAccountDot,
                            isMultiSelected: store.multiSelectedIDs.contains(thread.id),
                            isFlagged: store.isFlagged(thread.id),
                            isTrashTab: store.selectedTab == .trash,
                            density: store.listDensity,
                            showAvatar: store.showListAvatars,
                            dayStamp: store.currentDayStamp,
                            onArchiveOrRestore: {
                                let act = (thread.isTrashed || store.selectedTab == .trash)
                                    ? "untrash"
                                    : (thread.isArchived ? "unarchive" : "archive")
                                Task { await store.performThreadAction(act, on: thread) }
                            },
                            onToggleRead: {
                                Task { await store.performThreadAction(thread.isUnread ? "read" : "unread", on: thread) }
                            },
                            onToggleFlag: {
                                store.toggleFlag(on: thread)
                            },
                            onTrash: {
                                Task { await store.performThreadAction("trash", on: thread) }
                            }
                        )
                        .tag(thread.id)
                        .listRowSeparatorTint(MailTheme.hairline)
                        .swipeActions(edge: .leading, allowsFullSwipe: true) {
                            if thread.canModify {
                                Button {
                                    Task { await store.performThreadAction(thread.isUnread ? "read" : "unread", on: thread) }
                                } label: {
                                    Label(thread.isUnread ? "已读" : "未读",
                                          systemImage: thread.isUnread ? "envelope.open" : "envelope.badge")
                                }
                                .tint(MailTheme.inkSecondary)
                            }
                            Button {
                                store.toggleFlag(on: thread)
                            } label: {
                                Label(store.isFlagged(thread.id) ? "取消旗标" : "旗标",
                                      systemImage: store.isFlagged(thread.id) ? "flag.slash" : "flag")
                            }
                            .tint(MailTheme.subtleAccent)
                        }
                        .swipeActions(edge: .trailing, allowsFullSwipe: true) {
                            if thread.canModify {
                                if thread.isTrashed || store.selectedTab == .trash {
                                    Button {
                                        Task { await store.performThreadAction("untrash", on: thread) }
                                    } label: {
                                        Label("恢复", systemImage: "arrow.uturn.backward")
                                    }
                                    .tint(MailTheme.success)
                                } else {
                                    Button(role: .destructive) {
                                        Task { await store.performThreadAction("trash", on: thread) }
                                    } label: {
                                        Label("删除", systemImage: "trash")
                                    }
                                    Button {
                                        Task { await store.performThreadAction(thread.isArchived ? "unarchive" : "archive", on: thread) }
                                    } label: {
                                        Label(thread.isArchived ? "移回收件" : "归档",
                                              systemImage: thread.isArchived ? "tray.and.arrow.down" : "archivebox")
                                    }
                                    .tint(MailTheme.inkSecondary)
                                }
                            }
                        }
                        .contextMenu {
                            let isBatchTarget = store.multiSelectedIDs.count > 1 && store.multiSelectedIDs.contains(thread.id)
                            if isBatchTarget {
                                if store.allInCurrentViewSelected && store.selectedTab != .flagged {
                                    Button("将当前栏全部邮件标为已读") {
                                        Task { await store.markAllRead() }
                                    }
                                } else {
                                    Button("将已选 \(store.multiSelectedIDs.count) 组标为已读") {
                                        Task { await store.performBatchAction("read") }
                                    }
                                }
                                Button("将已选 \(store.multiSelectedIDs.count) 组标为未读") {
                                    Task { await store.performBatchAction("unread") }
                                }
                                Button("添加 / 取消旗标（已选 \(store.multiSelectedIDs.count) 组）") {
                                    store.toggleFlagSelectedOrCurrent()
                                }
                                if store.selectedTab == .trash {
                                    Button("恢复已选 \(store.multiSelectedIDs.count) 组到收件箱") {
                                        Task { await store.performBatchAction("untrash") }
                                    }
                                } else {
                                    Button("归档已选 \(store.multiSelectedIDs.count) 组") {
                                        Task { await store.performBatchAction("archive") }
                                    }
                                }
                                Divider()
                                Button("将所有邮箱全部标为已读") {
                                    Task { await store.markAllRead(allMailboxes: true) }
                                }
                                Button("取消多选") {
                                    store.deselectAllThreads()
                                }
                                if store.selectedTab != .trash {
                                    Divider()
                                    Button("将已选 \(store.multiSelectedIDs.count) 组移入废纸篓", role: .destructive) {
                                        Task { await store.performBatchAction("trash") }
                                    }
                                }
                            } else {
                                Button(store.isFlagged(thread.id) ? "取消旗标" : "添加旗标") {
                                    store.toggleFlag(on: thread)
                                }
                                if thread.isTrashed || store.selectedTab == .trash {
                                    Button("从废纸篓恢复到收件箱") {
                                        Task { await store.performThreadAction("untrash", on: thread) }
                                    }
                                } else {
                                    Button(thread.isArchived ? "移回收件箱" : "归档") {
                                        Task { await store.performThreadAction(thread.isArchived ? "unarchive" : "archive", on: thread) }
                                    }
                                }
                                Button(thread.isUnread ? "标为已读" : "标为未读") {
                                    Task { await store.performThreadAction(thread.isUnread ? "read" : "unread", on: thread) }
                                }
                                Button("将当前栏全部标为已读") {
                                    Task { await store.markAllRead() }
                                }
                                Menu("延后提醒") {
                                    ForEach(MailSnoozePreset.allCases) { p in
                                        Button(p.label) {
                                            Task { await store.performThreadAction("snooze", on: thread, preset: p.rawValue) }
                                        }
                                    }
                                }
                                if thread.waitingReplySince != nil {
                                    Button("取消等回复追踪") { Task { await store.performThreadAction("clear_wait", on: thread) } }
                                } else {
                                    Button("标记等回复（3 天）") { Task { await store.performThreadAction("wait_reply", on: thread, days: 3) } }
                                }
                                Divider()
                                Button(store.multiSelectedIDs.contains(thread.id) ? "取消多选" : "加入批量选择") {
                                    store.toggleMultiSelect(thread.id)
                                }
                                if !thread.isTrashed && store.selectedTab != .trash {
                                    Divider()
                                    Button("移入废纸篓", role: .destructive) {
                                        Task { await store.performThreadAction("trash", on: thread) }
                                    }
                                }
                            }
                        }
                    }
                } header: {
                    Text(section.label)
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(MailTheme.inkMuted)
                }
            }

            if store.hasMore {
                HStack {
                    Spacer()
                    if store.isLoadingMore { ProgressView().controlSize(.small) }
                    Text(store.isLoadingMore ? "正在加载…" : "加载更多")
                        .font(.system(size: 12))
                        .foregroundStyle(MailTheme.inkMuted)
                    Spacer()
                }
                .padding(.vertical, 8)
                .onAppear {
                    Task { await store.loadMoreThreads() }
                }
            }
        }
        .listStyle(.inset)
        .scrollContentBackground(.hidden)
        .background(MailTheme.listCanvas)
        // safeAreaInset 确保批量操作悬浮胶囊绝不遮挡最后一行
        .safeAreaInset(edge: .bottom, spacing: 0) {
            if !store.multiSelectedIDs.isEmpty {
                batchActionBar
                    .padding(.horizontal, 10)
                    .padding(.vertical, 10)
                    .transition(.move(edge: .bottom).combined(with: .opacity))
            }
        }
        .animation(.easeOut(duration: 0.16), value: store.multiSelectedIDs.isEmpty)
    }

    private var clustersList: some View {
        List {
            ForEach(store.clusters) { cluster in
                Button {
                    store.enterBundleCluster(cluster)
                } label: {
                    HStack(spacing: 10) {
                        Text(cluster.glyph)
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundStyle(MailTheme.inkSecondary)
                            .frame(width: 26, height: 26)
                            .background(MailTheme.subtleFill, in: Circle())

                        VStack(alignment: .leading, spacing: 2.5) {
                            HStack(spacing: 6) {
                                Text(cluster.displayName)
                                    .font(.system(size: 13, weight: cluster.unreadCount > 0 ? .semibold : .regular))
                                    .foregroundStyle(cluster.unreadCount > 0 ? MailTheme.inkPrimary : MailTheme.inkSecondary)
                                    .lineLimit(1)
                                Spacer()
                                if cluster.unreadCount > 0 {
                                    HStack(spacing: 3.5) {
                                        Circle()
                                            .fill(MailTheme.subtleAccent)
                                            .frame(width: 5, height: 5)
                                        Text("\(cluster.unreadCount)")
                                            .font(.system(size: 11, weight: .semibold).monospacedDigit())
                                            .foregroundStyle(MailTheme.inkPrimary)
                                    }
                                }
                                Text("\(cluster.threadCount) 组")
                                    .font(.system(size: 11).monospacedDigit())
                                    .foregroundStyle(MailTheme.inkMuted)
                            }
                            Text(cluster.latestSubject.isEmpty ? cluster.latestSnippet : cluster.latestSubject)
                                .font(.system(size: 12))
                                .foregroundStyle(MailTheme.inkMuted)
                                .lineLimit(1)
                        }
                    }
                    .padding(.vertical, 5)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .listRowSeparatorTint(MailTheme.hairline)
                .swipeActions(edge: .leading) {
                    if cluster.unreadCount > 0 {
                        Button("全已读") {
                            Task { await store.runBundleClusterAction(cluster, action: "read_all") }
                        }
                        .tint(MailTheme.inkSecondary)
                    }
                }
                .swipeActions(edge: .trailing) {
                    Button("全归存档") {
                        Task { await store.runBundleClusterAction(cluster, action: "archive_all") }
                    }
                    .tint(MailTheme.inkMuted)
                }
                .contextMenu {
                    if cluster.unreadCount > 0 {
                        Button("将该平台全部标为已读") {
                            Task { await store.runBundleClusterAction(cluster, action: "read_all") }
                        }
                    }
                    Button("该平台以后全部归入分流存档") {
                        Task { await store.runBundleClusterAction(cluster, action: "archive_all") }
                    }
                    Button("移回「值得看」") {
                        Task { await store.runBundleClusterAction(cluster, action: "to_focus") }
                    }
                }
            }
        }
        .listStyle(.inset)
        .scrollContentBackground(.hidden)
        .background(MailTheme.listCanvas)
    }

    // MARK: - Floating Batch Action Capsule

    private var batchActionBar: some View {
        HStack(spacing: 6) {
            Text(store.allInCurrentViewSelected && store.hasMore
                 ? "已选 \(store.multiSelectedIDs.count)+"
                 : "已选 \(store.multiSelectedIDs.count)")
                .font(.system(size: 11.5, weight: .semibold).monospacedDigit())
                .foregroundStyle(MailTheme.inkPrimary)
                .padding(.leading, 2)

            if !store.allInCurrentViewSelected {
                Button("全选") { store.selectAllThreads() }
                    .buttonStyle(MailGhostButtonStyle(compact: true))
            }

            Spacer(minLength: 2)

            Button(store.allInCurrentViewSelected && store.selectedTab != .flagged ? "全栏已读" : "已读") {
                Task { await store.performBatchAction("read") }
            }
            .buttonStyle(MailPrimaryButtonStyle(size: .compact))
            .disabled(store.isMarkingAllRead)

            Button {
                Task { await store.performBatchAction("unread") }
            } label: {
                Image(systemName: "envelope.badge")
            }
            .buttonStyle(MailIconActionButtonStyle(diameter: 24))
            .help("标为未读")

            if store.selectedTab == .trash {
                Button {
                    Task { await store.performBatchAction("untrash") }
                } label: {
                    Image(systemName: "arrow.uturn.backward")
                }
                .buttonStyle(MailIconActionButtonStyle(diameter: 24))
                .help("恢复到收件箱")
            } else {
                Button {
                    Task { await store.performBatchAction("archive") }
                } label: {
                    Image(systemName: "archivebox")
                }
                .buttonStyle(MailIconActionButtonStyle(diameter: 24))
                .help("归档所选")

                Button {
                    Task { await store.performBatchAction("trash") }
                } label: {
                    Image(systemName: "trash")
                }
                .buttonStyle(MailIconActionButtonStyle(destructive: true, diameter: 24))
                .help("移入废纸篓")
            }

            MailHairline(axis: .vertical)
                .frame(height: 14)

            Button { store.deselectAllThreads() } label: {
                Image(systemName: "xmark")
                    .font(.system(size: 10, weight: .semibold))
            }
            .buttonStyle(MailIconActionButtonStyle(diameter: 22))
            .help("取消选择 (Esc)")
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 7)
        .background(.ultraThinMaterial, in: Capsule(style: .continuous))
        .background(MailTheme.floatingGlass, in: Capsule(style: .continuous))
        .overlay(
            Capsule(style: .continuous)
                .strokeBorder(MailTheme.hairline, lineWidth: 0.5)
        )
        .shadow(color: .black.opacity(0.14), radius: 12, y: 4)
    }
}

/// 三级字重明度阶差 + Hover 快扫微动作 + 零布局抖动的纯净邮件行
private struct AppleMailRowCell: View {
    let thread: MailThreadSummary
    let showAccountDot: Bool
    let isMultiSelected: Bool
    let isFlagged: Bool
    let isTrashTab: Bool
    let density: MailListDensity
    let showAvatar: Bool
    let dayStamp: Int
    let onArchiveOrRestore: () -> Void
    let onToggleRead: () -> Void
    let onToggleFlag: () -> Void
    let onTrash: () -> Void

    @State private var isHovered = false

    var body: some View {
        let _ = dayStamp // 跨午夜触发相对时间刷新
        let unread = thread.isUnread

        HStack(alignment: .top, spacing: 9) {
            // 左侧状态轨道（克制琥珀未读点 / 多选标 / 可选轻头像）
            if showAvatar {
                ZStack(alignment: .topLeading) {
                    Circle()
                        .fill(MailTheme.subtleFill)
                        .frame(width: 28, height: 28)
                        .overlay(
                            Text(String(thread.fromName.prefix(1)).uppercased())
                                .font(.system(size: 11.5, weight: .medium))
                                .foregroundStyle(MailTheme.inkSecondary)
                        )
                    if isMultiSelected {
                        Image(systemName: "checkmark.circle.fill")
                            .font(.system(size: 12))
                            .foregroundStyle(MailTheme.inkPrimary)
                            .background(Circle().fill(MailTheme.listCanvas))
                            .offset(x: -3, y: -3)
                    } else if unread {
                        Circle()
                            .fill(MailTheme.subtleAccent)
                            .frame(width: 7.5, height: 7.5)
                            .overlay(Circle().stroke(MailTheme.listCanvas, lineWidth: 1.5))
                            .offset(x: -1.5, y: -1)
                    }
                }
                .padding(.top, 2)
            } else {
                Group {
                    if isMultiSelected {
                        Image(systemName: "checkmark.circle.fill")
                            .font(.system(size: 11))
                            .foregroundStyle(MailTheme.inkPrimary)
                    } else if unread {
                        Circle()
                            .fill(MailTheme.subtleAccent)
                            .frame(width: 6.5, height: 6.5)
                    } else {
                        Color.clear.frame(width: 6.5, height: 6.5)
                    }
                }
                .frame(width: 10, height: 17, alignment: .center)
                .padding(.top, 2)
            }

            VStack(alignment: .leading, spacing: density == .compact ? 2 : 3) {
                // 第一行：极度纯净——发件人 + 右侧时间（Hover 时无缝切换为快扫微动作图标）
                HStack(alignment: .center, spacing: 6) {
                    Text(thread.fromName)
                        .font(.system(size: 13.5, weight: unread ? .semibold : .regular))
                        .foregroundStyle(unread ? MailTheme.inkPrimary : MailTheme.inkSecondary)
                        .lineLimit(1)

                    Spacer(minLength: 6)

                    if isHovered {
                        hoverQuickActions
                    } else {
                        Text(thread.formattedListTime())
                            .font(.system(size: 11.5, weight: unread ? .medium : .regular).monospacedDigit())
                            .foregroundStyle(unread ? MailTheme.inkSecondary : MailTheme.inkMuted)
                            .fixedSize()
                    }
                }
                .frame(height: 20)

                // 第二行：主题 + 会话数 + 静默元图标（旗标 / 回形针 / 账号色点）
                HStack(alignment: .center, spacing: 5) {
                    Text(thread.subject)
                        .font(.system(size: 12.5, weight: unread ? .medium : .regular))
                        .foregroundStyle(unread ? MailTheme.inkPrimary : MailTheme.inkPrimary.opacity(0.78))
                        .lineLimit(1)

                    if thread.messageCount > 1 {
                        Text("\(thread.messageCount)")
                            .font(.system(size: 10.5, weight: .medium).monospacedDigit())
                            .foregroundStyle(MailTheme.inkMuted)
                    }

                    Spacer(minLength: 4)

                    if isFlagged {
                        Image(systemName: "flag.fill")
                            .font(.system(size: 9))
                            .foregroundStyle(MailTheme.subtleAccent)
                    }

                    if thread.hasAttachments {
                        Image(systemName: "paperclip")
                            .font(.system(size: 9.5))
                            .foregroundStyle(MailTheme.inkMuted)
                    }

                    if showAccountDot {
                        Circle()
                            .fill(MailTheme.accountColor(thread.accountColor))
                            .frame(width: 5.5, height: 5.5)
                            .help(thread.accountLabel.isEmpty ? thread.account : thread.accountLabel)
                    }
                }

                // 第三行：最轻明度摘要（拉开三级层次）
                if density.previewLines > 0, !thread.cachedDisplaySnippet.isEmpty {
                    Text(thread.cachedDisplaySnippet)
                        .font(.system(size: 12))
                        .foregroundStyle(MailTheme.inkMuted)
                        .lineLimit(density.previewLines)
                }

                // 第四行：仅必要状态提示（极克制无盒）
                if thread.hasAction || thread.isSnoozed || thread.cachedWaitingBadge != nil {
                    HStack(spacing: 8) {
                        if thread.hasAction {
                            HStack(spacing: 3) {
                                Circle()
                                    .fill(MailTheme.subtleAccent.opacity(0.8))
                                    .frame(width: 4.5, height: 4.5)
                                Text("待处理")
                                    .font(.system(size: 10.5, weight: .medium))
                                    .foregroundStyle(MailTheme.inkSecondary)
                            }
                        }
                        if thread.isSnoozed, let t = thread.cachedSnoozeShortTime {
                            Text("延至 \(t)")
                                .font(.system(size: 10.5).monospacedDigit())
                                .foregroundStyle(MailTheme.inkMuted)
                        }
                        if let wb = thread.cachedWaitingBadge {
                            Text(wb)
                                .font(.system(size: 10.5, weight: thread.waitingOverdue ? .medium : .regular))
                                .foregroundStyle(thread.waitingOverdue ? MailTheme.danger : MailTheme.inkMuted)
                        }
                    }
                    .padding(.top, 1)
                }
            }
        }
        .padding(.vertical, density == .compact ? 4.5 : (density == .comfortable ? 6.5 : 8))
        .contentShape(Rectangle())
        .onHover { hovering in
            isHovered = hovering
        }
    }

    private var hoverQuickActions: some View {
        HStack(spacing: 1) {
            if thread.canModify {
                let isTrash = thread.isTrashed || isTrashTab
                Button(action: onArchiveOrRestore) {
                    Image(systemName: isTrash ? "arrow.uturn.backward" : (thread.isArchived ? "tray.and.arrow.down" : "archivebox"))
                }
                .buttonStyle(MailIconActionButtonStyle(diameter: 20))
                .help(isTrash ? "恢复到收件箱" : (thread.isArchived ? "移回收件箱" : "归档 (E)"))

                Button(action: onToggleRead) {
                    Image(systemName: thread.isUnread ? "envelope.open" : "envelope.badge")
                }
                .buttonStyle(MailIconActionButtonStyle(diameter: 20))
                .help(thread.isUnread ? "标为已读 (U)" : "标为未读 (U)")
            }

            Button(action: onToggleFlag) {
                Image(systemName: isFlagged ? "flag.fill" : "flag")
            }
            .buttonStyle(MailIconActionButtonStyle(accentActive: isFlagged, diameter: 20))
            .help(isFlagged ? "取消旗标 (⇧⌘L)" : "添加旗标 (⇧⌘L)")

            if thread.canModify && !thread.isTrashed && !isTrashTab {
                Button(action: onTrash) {
                    Image(systemName: "trash")
                }
                .buttonStyle(MailIconActionButtonStyle(destructive: true, diameter: 20))
                .help("移入废纸篓 (⌫)")
            }
        }
    }
}
