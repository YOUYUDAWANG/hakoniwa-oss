import SwiftUI

struct SidebarView: View {
    @Environment(MailStore.self) private var store
    @State private var editingAccount: MailAccount?
    @AppStorage("hk.mail.sidebar.trackingExpanded") private var trackingExpanded = false
    @AppStorage("hk.mail.sidebar.foldersExpanded") private var foldersExpanded = false

    private var activeAccount: MailAccount? {
        guard store.selectedAccount != "all" else { return nil }
        return store.accounts.first(where: { $0.email.lowercased() == store.selectedAccount.lowercased() })
    }

    private var totalAccountsUnread: Int {
        store.accounts.reduce(0) { $0 + max(0, $1.unreadCount) }
    }

    private var trackingGroupBadge: Int {
        MailTab.trackingSidebarTabs.reduce(0) { $0 + store.counts.count(for: $1) }
    }

    private var folderGroupBadge: Int {
        MailTab.folderSidebarTabs.reduce(0) { acc, tab in
            if tab == .bundle {
                return acc + (store.counts.bundlePlatforms > 0 ? store.counts.bundlePlatforms : store.counts.bundle)
            }
            return acc + store.counts.count(for: tab)
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            // 顶部紧凑账号切换胶囊（直达全部或任意账号，完整保留未读数）
            accountSwitcherCapsule
                .padding(.horizontal, 12)
                .padding(.top, 10)
                .padding(.bottom, 8)

            ScrollView(.vertical, showsIndicators: false) {
                VStack(alignment: .leading, spacing: 2) {
                    // 高频核心视图置顶（一屏尽览）
                    ForEach(MailTab.primarySidebarTabs) { tab in
                        sidebarTabRow(tab)
                    }

                    // 轻盈可折叠分组：追踪与延后
                    collapsibleGroupHeader(
                        title: "追踪与延后",
                        isExpanded: $trackingExpanded,
                        collapsedCount: trackingGroupBadge
                    )
                    .padding(.top, 12)

                    if trackingExpanded || MailTab.trackingSidebarTabs.contains(store.selectedTab) {
                        ForEach(MailTab.trackingSidebarTabs) { tab in
                            sidebarTabRow(tab)
                        }
                    }

                    // 轻盈可折叠分组：智能分流与文件夹
                    collapsibleGroupHeader(
                        title: "分流与文件夹",
                        isExpanded: $foldersExpanded,
                        collapsedCount: folderGroupBadge
                    )
                    .padding(.top, 10)

                    if foldersExpanded || MailTab.folderSidebarTabs.contains(store.selectedTab) {
                        ForEach(MailTab.folderSidebarTabs) { tab in
                            sidebarTabRow(tab)
                        }
                    }
                }
                .padding(.horizontal, 10)
                .padding(.bottom, 16)
            }

            // 去老式 .bar 状态栏：无框极轻状态尾行，融入暖底
            HStack(spacing: 6) {
                Circle()
                    .fill(statusDotColor)
                    .frame(width: 5.5, height: 5.5)
                Text(statusDescription)
                    .font(.system(size: 11))
                    .foregroundStyle(store.syncState.hasIssues || store.isOfflineFallback ? MailTheme.warning : MailTheme.inkMuted)
                    .lineLimit(1)
                Spacer(minLength: 4)
                Button {
                    store.showAccountsSheet = true
                } label: {
                    Image(systemName: "person.2")
                }
                .buttonStyle(MailIconActionButtonStyle(diameter: 22))
                .help("管理聚合邮箱账号")

                Button {
                    store.openSettingsWindow()
                } label: {
                    Image(systemName: "gearshape")
                }
                .buttonStyle(MailIconActionButtonStyle(diameter: 22))
                .help("偏好设置 (⌘,)")
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 9)
        }
        .background(MailTheme.sidebarCanvas)
        .onChange(of: store.selectedTab) { _, tab in
            if MailTab.trackingSidebarTabs.contains(tab) {
                trackingExpanded = true
            } else if MailTab.folderSidebarTabs.contains(tab) {
                foldersExpanded = true
            }
        }
        .popover(item: $editingAccount) { acct in
            AccountMetaPopover(account: acct) { label, color in
                Task { await store.updateAccountMeta(email: acct.email, displayLabel: label, colorTag: color) }
                editingAccount = nil
            }
        }
    }

    // MARK: - Top Account Switcher Capsule

    private var accountSwitcherCapsule: some View {
        Menu {
            Button {
                store.selectAccount("all")
            } label: {
                let badge = totalAccountsUnread > 0 ? "（\(totalAccountsUnread) 未读）" : ""
                Label("全部邮箱\(badge)", systemImage: store.selectedAccount == "all" ? "checkmark" : "tray.full")
            }

            if !store.accounts.isEmpty {
                Divider()
                ForEach(store.accounts) { acct in
                    let isActive = store.selectedAccount.lowercased() == acct.email.lowercased()
                    let unreadStr = acct.unreadCount > 0 ? " · \(acct.unreadCount) 未读" : ""
                    let reauthStr = acct.needsReauth ? "（需重连）" : ""
                    Button {
                        store.selectAccount(acct.email)
                    } label: {
                        Label("\(acct.shortName)\(unreadStr)\(reauthStr)", systemImage: isActive ? "checkmark" : "envelope")
                    }
                }
            }

            if let cur = activeAccount {
                Divider()
                Button("编辑「\(cur.shortName)」短名与色标…") {
                    editingAccount = cur
                }
                if !cur.primary {
                    Button("将「\(cur.shortName)」设为主邮箱") {
                        Task { await store.setPrimaryAccount(cur.email) }
                    }
                }
                Button("将「\(cur.shortName)」全部标为已读") {
                    Task { await store.markAllRead(tab: .all, account: cur.email) }
                }
            }

            Divider()
            Button("管理邮箱账号…") {
                store.showAccountsSheet = true
            }
        } label: {
            HStack(spacing: 7) {
                if let acct = activeAccount {
                    Circle()
                        .fill(MailTheme.accountColor(acct.colorTag))
                        .frame(width: 7, height: 7)
                    Text(acct.shortName)
                        .font(.system(size: 12.5, weight: .semibold))
                        .foregroundStyle(MailTheme.inkPrimary)
                        .lineLimit(1)
                    if acct.needsReauth {
                        Image(systemName: "exclamationmark.triangle.fill")
                            .font(.system(size: 10))
                            .foregroundStyle(MailTheme.warning)
                    }
                } else {
                    Image(systemName: "tray.full")
                        .font(.system(size: 11.5))
                        .foregroundStyle(MailTheme.inkSecondary)
                    Text("全部邮箱")
                        .font(.system(size: 12.5, weight: .semibold))
                        .foregroundStyle(MailTheme.inkPrimary)
                        .lineLimit(1)
                }

                Spacer(minLength: 4)

                let shownUnread = activeAccount?.unreadCount ?? totalAccountsUnread
                if shownUnread > 0 {
                    Text("\(shownUnread)")
                        .font(.system(size: 11, weight: .medium).monospacedDigit())
                        .foregroundStyle(MailTheme.inkSecondary)
                }

                Image(systemName: "chevron.up.chevron.down")
                    .font(.system(size: 9, weight: .medium))
                    .foregroundStyle(MailTheme.inkMuted)
            }
            .padding(.horizontal, 11)
            .padding(.vertical, 6.5)
            .background(MailTheme.elevatedSurface.opacity(0.82), in: Capsule(style: .continuous))
            .overlay(
                Capsule(style: .continuous)
                    .strokeBorder(MailTheme.hairline, lineWidth: 0.5)
            )
            .contentShape(Capsule())
        }
        .menuStyle(.borderlessButton)
        .menuIndicator(.hidden)
        .help("切换查看全部邮箱或单个账号")
    }

    // MARK: - Sidebar Rows & Collapsible Section Headers

    private func collapsibleGroupHeader(title: String, isExpanded: Binding<Bool>, collapsedCount: Int) -> some View {
        Button {
            withAnimation(.easeOut(duration: 0.16)) {
                isExpanded.wrappedValue.toggle()
            }
        } label: {
            HStack(spacing: 5) {
                Image(systemName: isExpanded.wrappedValue ? "chevron.down" : "chevron.right")
                    .font(.system(size: 8.5, weight: .semibold))
                    .foregroundStyle(MailTheme.inkMuted)
                    .frame(width: 10)
                Text(title)
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(MailTheme.inkMuted)
                Spacer()
                if !isExpanded.wrappedValue && collapsedCount > 0 {
                    Text("\(collapsedCount)")
                        .font(.system(size: 10.5).monospacedDigit())
                        .foregroundStyle(MailTheme.inkMuted)
                }
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 4)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private func sidebarTabRow(_ tab: MailTab) -> some View {
        let isSelected = store.selectedTab == tab
        let badge = badgeCount(for: tab)
        return SidebarTabRowButton(
            tab: tab,
            isSelected: isSelected,
            badge: badge,
            accentDot: tab == .unread && badge > 0
        ) {
            store.selectTab(tab)
        }
        .contextMenu {
            if tab.isThreadTab {
                Button("将「\(tab.label)」全部标为已读") {
                    Task { await store.markAllRead(tab: tab, account: store.selectedAccount) }
                }
                Divider()
            }
            Button("将所有邮箱全部标为已读") {
                Task { await store.markAllRead(allMailboxes: true) }
            }
        }
    }

    private func badgeCount(for tab: MailTab) -> Int {
        switch tab {
        case .outbox:
            return store.outbox.actionableCount + store.localDrafts.count
        case .bundle:
            return store.counts.bundlePlatforms > 0 ? store.counts.bundlePlatforms : store.counts.bundle
        default:
            return store.counts.count(for: tab)
        }
    }

    private var statusDotColor: Color {
        if store.isOfflineFallback || store.syncState.hasIssues { return MailTheme.warning }
        if store.isRefreshingSync { return MailTheme.subtleAccent }
        return store.isLiveStreamConnected ? MailTheme.success.opacity(0.75) : MailTheme.inkMuted.opacity(0.5)
    }

    private var statusDescription: String {
        if store.isOfflineFallback { return "离线缓存" }
        if !store.syncState.needsReauth.isEmpty { return "\(store.syncState.needsReauth.count) 个邮箱需重连" }
        if !store.syncState.errors.isEmpty { return "同步异常" }
        if store.isRefreshingSync { return "正在收信…" }
        if store.isLiveStreamConnected { return "实时收信" }
        if let oldest = store.syncState.oldestSync { return "更新于 \(MailDateFormatter.relativeAgo(oldest))" }
        return "已连箱庭"
    }
}

private struct SidebarTabRowButton: View {
    let tab: MailTab
    let isSelected: Bool
    let badge: Int
    let accentDot: Bool
    let action: () -> Void

    @State private var isHovered = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 8) {
                Image(systemName: tab.systemImage)
                    .font(.system(size: 12.5, weight: isSelected ? .medium : .regular))
                    .foregroundStyle(isSelected ? MailTheme.inkPrimary : MailTheme.inkSecondary)
                    .frame(width: 17, alignment: .center)

                Text(tab.label)
                    .font(.system(size: 13, weight: isSelected ? .semibold : .regular))
                    .foregroundStyle(isSelected ? MailTheme.inkPrimary : MailTheme.inkPrimary.opacity(0.84))
                    .lineLimit(1)

                Spacer(minLength: 4)

                if badge > 0 {
                    HStack(spacing: 4) {
                        if accentDot {
                            Circle()
                                .fill(MailTheme.subtleAccent)
                                .frame(width: 5, height: 5)
                        }
                        Text("\(badge)")
                            .font(.system(size: 11, weight: isSelected ? .semibold : .regular).monospacedDigit())
                            .foregroundStyle(isSelected ? MailTheme.inkPrimary : MailTheme.inkMuted)
                    }
                }
            }
            .padding(.horizontal, 9)
            .padding(.vertical, 6)
            .background(
                RoundedRectangle(cornerRadius: 7, style: .continuous)
                    .fill(isSelected ? MailTheme.selectedFill : (isHovered ? MailTheme.hoverFill.opacity(0.75) : Color.clear))
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { isHovered = $0 }
    }
}

private struct AccountMetaPopover: View {
    let account: MailAccount
    let onSave: (String, String) -> Void

    @State private var label: String
    @State private var colorTag: String

    init(account: MailAccount, onSave: @escaping (String, String) -> Void) {
        self.account = account
        self.onSave = onSave
        _label = State(initialValue: account.displayLabel.isEmpty ? account.badgeLabel : account.displayLabel)
        _colorTag = State(initialValue: account.colorTag)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(account.email)
                .font(.system(size: 11.5, weight: .medium))
                .foregroundStyle(MailTheme.inkSecondary)
                .lineLimit(1)

            TextField("短标签（如 主箱、早大、QQ）", text: $label)
                .textFieldStyle(.plain)
                .font(.system(size: 13))
                .padding(.horizontal, 9)
                .padding(.vertical, 6)
                .background(MailTheme.subtleFill, in: RoundedRectangle(cornerRadius: 6, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .strokeBorder(MailTheme.hairline, lineWidth: 0.5)
                )

            HStack(spacing: 10) {
                ForEach(MailAccountColor.allCases) { col in
                    Button { colorTag = col.rawValue } label: {
                        Circle()
                            .fill(MailTheme.accountColor(col.rawValue))
                            .frame(width: 20, height: 20)
                            .overlay(
                                Circle()
                                    .strokeBorder(MailTheme.elevatedSurface, lineWidth: colorTag == col.rawValue ? 2 : 0)
                                    .padding(2)
                            )
                            .overlay(
                                Circle()
                                    .strokeBorder(MailTheme.inkPrimary.opacity(colorTag == col.rawValue ? 0.55 : 0), lineWidth: 1.2)
                            )
                    }
                    .buttonStyle(.plain)
                    .help(col.label)
                }
            }

            HStack {
                Spacer()
                Button("保存") {
                    onSave(String(label.trimmingCharacters(in: .whitespaces).prefix(16)), colorTag)
                }
                .buttonStyle(MailPrimaryButtonStyle(size: .compact))
            }
        }
        .padding(14)
        .frame(width: 244)
        .background(MailTheme.elevatedSurface)
    }
}
