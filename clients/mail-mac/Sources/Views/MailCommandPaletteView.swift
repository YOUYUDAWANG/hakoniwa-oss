import SwiftUI

enum MailCommandGroup: String, CaseIterable, Identifiable {
    case currentThread
    case quickActions
    case navigation

    var id: String { rawValue }
    var title: String {
        switch self {
        case .currentThread: return "当前邮件"
        case .quickActions: return "快捷操作"
        case .navigation: return "前往视图"
        }
    }
}

struct MailCommandAction: Identifiable {
    let id: String
    let group: MailCommandGroup
    let title: String
    let subtitle: String
    let icon: String
    let shortcut: String
    let keywords: String
    let featuredInDefault: Bool
    let run: () -> Void

    init(
        id: String,
        group: MailCommandGroup,
        title: String,
        subtitle: String,
        icon: String,
        shortcut: String,
        keywords: String,
        featuredInDefault: Bool = false,
        run: @escaping () -> Void
    ) {
        self.id = id
        self.group = group
        self.title = title
        self.subtitle = subtitle
        self.icon = icon
        self.shortcut = shortcut
        self.keywords = keywords
        self.featuredInDefault = featuredInDefault
        self.run = run
    }
}

/// 温润暖玻璃命令面板（⌘K）：未输入按轻分组呈现，选中态采用克制中性暖胶囊 + 等宽键帽微标
struct MailCommandPaletteView: View {
    @Environment(MailStore.self) private var store
    @Environment(\.colorScheme) private var colorScheme
    @State private var query = ""
    @State private var selectedIndex = 0
    @FocusState private var inputFocused: Bool

    let onDismiss: () -> Void

    private var allActions: [MailCommandAction] {
        var list: [MailCommandAction] = []

        // 1. 当前邮件动作
        if let detail = store.currentDetail {
            let th = detail.thread
            let threadID = "\(th.account.lowercased())::\(th.threadKey)"
            let flagged = store.isFlagged(threadID)

            if th.canReply {
                list.append(.init(id: "reply", group: .currentThread, title: "回复当前邮件", subtitle: th.subject, icon: "arrowshape.turn.up.left", shortcut: "⌘R", keywords: "reply 回复", featuredInDefault: true, run: { store.openReply(all: false) }))
                list.append(.init(id: "reply_all", group: .currentThread, title: "全部回复", subtitle: th.subject, icon: "arrowshape.turn.up.left.2", shortcut: "⇧⌘R", keywords: "reply all 全部回复 全回", run: { store.openReply(all: true) }))
                list.append(.init(id: "forward", group: .currentThread, title: "转发当前邮件", subtitle: th.subject, icon: "arrowshape.turn.up.right", shortcut: "⇧⌘F", keywords: "forward 转发", run: { store.openForward() }))
            }
            if th.canModify {
                if th.isTrashed {
                    list.append(.init(id: "untrash", group: .currentThread, title: "从废纸篓恢复到收件箱", subtitle: th.subject, icon: "arrow.uturn.backward", shortcut: "", keywords: "untrash restore 恢复 废纸篓", featuredInDefault: true, run: { Task { await store.performThreadAction("untrash") } }))
                } else {
                    list.append(.init(id: "archive", group: .currentThread, title: th.isArchived ? "移回收件箱" : "归档当前会话", subtitle: th.subject, icon: "archivebox", shortcut: "⌃⌘A", keywords: "archive unarchive 归档 收件箱", featuredInDefault: true, run: { Task { await store.performThreadAction(th.isArchived ? "unarchive" : "archive") } }))
                    list.append(.init(id: "trash", group: .currentThread, title: "移入废纸篓", subtitle: th.subject, icon: "trash", shortcut: "⌫", keywords: "trash delete 删除 废纸篓", run: { Task { await store.performThreadAction("trash") } }))
                }
                list.append(.init(id: "unread", group: .currentThread, title: "标记为已读 / 未读", subtitle: th.subject, icon: "envelope.badge", shortcut: "⇧⌘U", keywords: "unread read 未读 已读", run: { Task { await store.toggleCurrentReadUnread() } }))
                list.append(.init(id: "snooze_tonight", group: .currentThread, title: "延后至今晚 20:00", subtitle: th.subject, icon: "moon.zzz", shortcut: "H", keywords: "snooze tonight 延后 今晚", run: { Task { await store.performThreadAction("snooze", preset: "tonight") } }))
                list.append(.init(id: "snooze_tomorrow", group: .currentThread, title: "延后至明早 09:00", subtitle: th.subject, icon: "sunrise", shortcut: "", keywords: "snooze tomorrow 延后 明早 明天", run: { Task { await store.performThreadAction("snooze", preset: "tomorrow") } }))
                list.append(.init(id: "snooze_week", group: .currentThread, title: "延后至下周一 09:00", subtitle: th.subject, icon: "calendar", shortcut: "", keywords: "snooze week 延后 下周", run: { Task { await store.performThreadAction("snooze", preset: "next_week") } }))
                list.append(.init(id: "wait_3d", group: .currentThread, title: "标记等回复（3 天提醒）", subtitle: th.subject, icon: "clock.arrow.circlepath", shortcut: "W", keywords: "wait reply 等回复", run: { Task { await store.performThreadAction("wait_reply", days: 3) } }))
            }
            list.append(.init(id: "flag", group: .currentThread, title: flagged ? "取消当前会话旗标" : "为当前会话添加旗标", subtitle: th.subject, icon: flagged ? "flag.slash" : "flag", shortcut: "⇧⌘L", keywords: "flag star 星标 旗标 收藏", featuredInDefault: true, run: { store.toggleFlag() }))
            list.append(.init(id: "find_in_msg", group: .currentThread, title: "在当前邮件正文内查找", subtitle: "高亮匹配文字并跳转", icon: "text.magnifyingglass", shortcut: "⌘F", keywords: "find search 正文 查找", run: { store.requestInMessageFindToken += 1 }))
            list.append(.init(id: "toggle_headers", group: .currentThread, title: "显示 / 隐藏完整邮件头", subtitle: "展开收件人、抄送、所属邮箱与分流状态", icon: "info.circle", shortcut: "⇧⌘H", keywords: "header detail 邮件头 详情", run: { store.requestToggleHeadersToken += 1 }))
            if let latest = detail.messages.last, !latest.isOutbound {
                list.append(.init(id: "translate", group: .currentThread, title: "AI 双语对照翻译", subtitle: "保留原排版对照翻译正文", icon: "translate", shortcut: "⇧⌘T", keywords: "translate 翻译 双语", featuredInDefault: true, run: { Task { await store.translateMessage(latest) } }))
                if latest.hasHTML {
                    let isForcedPaper = store.forcePaperMsgIDs.contains(latest.id)
                    list.append(.init(
                        id: "toggle_paper",
                        group: .currentThread,
                        title: isForcedPaper ? "恢复跟随系统底色" : "以原纸白查看此邮件",
                        subtitle: "适合浅色表格/账单/商户海报邮件",
                        icon: isForcedPaper ? "moon" : "doc.plaintext",
                        shortcut: "",
                        keywords: "paper light dark 原纸白 浅色 暗黑",
                        run: {
                            if isForcedPaper {
                                store.forcePaperMsgIDs.remove(latest.id)
                            } else {
                                store.forceDarkMsgIDs.remove(latest.id)
                                store.forcePaperMsgIDs.insert(latest.id)
                            }
                        }
                    ))
                }
            }
            if !th.actionMsgID.isEmpty {
                list.append(.init(id: "mark_done", group: .currentThread, title: "标记待办已处理", subtitle: th.action, icon: "checkmark.circle", shortcut: "", keywords: "done todo 已办 完成", run: { Task { await store.markActionDone(msgID: th.actionMsgID) } }))
            }
        }

        // 2. 快捷操作
        list.append(.init(id: "compose", group: .quickActions, title: "新建邮件", subtitle: "打开独立写信窗口", icon: "square.and.pencil", shortcut: "⌘N", keywords: "compose new write 写信 新邮件", featuredInDefault: true, run: { store.openNewCompose() }))
        list.append(.init(id: "refresh", group: .quickActions, title: "获取所有新邮件", subtitle: "从所有已连邮箱拉取最新邮件", icon: "arrow.clockwise", shortcut: "⇧⌘N", keywords: "sync refresh 刷新 收信 同步", featuredInDefault: true, run: { Task { await store.refreshNow() } }))
        list.append(.init(id: "global_search", group: .quickActions, title: "搜索全部邮件", subtitle: "聚焦顶栏全局搜索框", icon: "magnifyingglass", shortcut: "⌥⌘F", keywords: "search global 全局 搜索", run: { store.requestSearchFocusToken += 1 }))
        list.append(.init(id: "mark_all_read_view", group: .quickActions, title: "将当前栏全部标为已读", subtitle: "清空「\(store.selectedTab.label)」全部未读（含未展开分页）", icon: "envelope.open", shortcut: "⌥⇧⌘U", keywords: "mark all read 全部已读 标为已读 清空未读", featuredInDefault: true, run: { Task { await store.markAllRead() } }))
        list.append(.init(id: "mark_all_read_global", group: .quickActions, title: "将所有邮箱全部标为已读", subtitle: "清空全部聚合账号所有未读并同步远端", icon: "checkmark.circle", shortcut: "⌃⇧⌘U", keywords: "mark all read global 所有 全部已读 清零", run: { Task { await store.markAllRead(allMailboxes: true) } }))
        list.append(.init(id: "select_all", group: .quickActions, title: "全选当前邮件列表", subtitle: "选中当前已加载的邮件会话", icon: "checklist", shortcut: "⌘A", keywords: "select all 全选 批量", run: { store.selectAllThreads() }))
        list.append(.init(id: "shield", group: .quickActions, title: "邮件护盾与智能分流", subtitle: "管理分流规则、静音与图片信任名单", icon: "shield.lefthalf.filled", shortcut: "⇧⌘S", keywords: "shield screen filter 护盾 筛查 分流", featuredInDefault: true, run: { store.showShieldSheet = true }))
        list.append(.init(id: "accounts", group: .quickActions, title: "聚合邮箱账号管理", subtitle: "连接 Gmail / IMAP、设主箱、改色标", icon: "person.2", shortcut: "", keywords: "accounts imap gmail 账号 连接", run: { store.showAccountsSheet = true }))
        list.append(.init(id: "settings", group: .quickActions, title: "外观、签名与偏好设置", subtitle: "打开非模态设置窗口实时预览更改", icon: "gearshape", shortcut: "⌘,", keywords: "settings preference signature 设置 偏好 签名", featuredInDefault: true, run: { store.openSettingsWindow() }))

        for d in MailListDensity.allCases {
            list.append(.init(
                id: "density:\(d.rawValue)",
                group: .quickActions,
                title: "列表密度：\(d.label)",
                subtitle: d == .compact ? "无正文预览，一屏容纳最多邮件" : (d == .comfortable ? "1 行摘要预览（推荐）" : "2 行完整摘要预览"),
                icon: "list.bullet",
                shortcut: "",
                keywords: "density list 密度 紧凑 标准 舒展",
                run: { store.listDensity = d }
            ))
        }
        list.append(.init(
            id: "toggle_avatars",
            group: .quickActions,
            title: store.showListAvatars ? "隐藏列表发件人头像" : "显示列表发件人头像",
            subtitle: "在邮件列表左侧显示或隐藏发件人首字母圆标",
            icon: "person.crop.circle",
            shortcut: "",
            keywords: "avatar 头像 列表",
            run: { store.showListAvatars.toggle() }
        ))

        // 3. 前往视图与账号
        let featuredTabs: Set<MailTab> = [.todo, .unread, .flagged, .all, .outbox]
        for tab in MailTab.allCases {
            list.append(.init(
                id: "tab:\(tab.rawValue)",
                group: .navigation,
                title: "前往「\(tab.label)」",
                subtitle: "切换视图",
                icon: tab.systemImage,
                shortcut: shortcutForTab(tab),
                keywords: "go tab view \(tab.rawValue) \(tab.label) 前往 切换",
                featuredInDefault: featuredTabs.contains(tab),
                run: { store.selectTab(tab) }
            ))
        }

        list.append(.init(id: "acct:all", group: .navigation, title: "查看全部聚合邮箱", subtitle: "跨账号统一收件箱", icon: "tray.full", shortcut: "", keywords: "account all 全部 聚合 邮箱", run: { store.selectAccount("all") }))
        for acct in store.accounts {
            list.append(.init(
                id: "acct:\(acct.email)",
                group: .navigation,
                title: "仅看邮箱：\(acct.shortName)",
                subtitle: acct.email,
                icon: "envelope",
                shortcut: "",
                keywords: "account \(acct.shortName) \(acct.email) 邮箱 账号",
                run: { store.selectAccount(acct.email) }
            ))
        }

        return list
    }

    private func shortcutForTab(_ tab: MailTab) -> String {
        switch tab {
        case .todo: return "⌘1"
        case .unread: return "⌘2"
        case .flagged: return "⌘3"
        case .waiting: return "⌘4"
        case .snoozed: return "⌘5"
        case .bundle: return "⌘6"
        case .finance: return "⌘7"
        case .all: return "⌘8"
        case .outbox: return "⌘9"
        default: return ""
        }
    }

    private var trimmedQuery: String {
        query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    }

    private struct CommandSection: Identifiable {
        let id: String
        let title: String
        let items: [(globalIndex: Int, action: MailCommandAction)]
    }

    /// 展示用的扁平与分组结构：未输入时按轻分组展示精选动作，输入时实时全量模糊匹配
    private var displayData: (flat: [MailCommandAction], sections: [CommandSection]) {
        if trimmedQuery.isEmpty {
            var flat: [MailCommandAction] = []
            var sections: [CommandSection] = []
            for grp in MailCommandGroup.allCases {
                let items = allActions.filter { $0.group == grp && $0.featuredInDefault }
                guard !items.isEmpty else { continue }
                let mapped = items.map { act -> (Int, MailCommandAction) in
                    let idx = flat.count
                    flat.append(act)
                    return (idx, act)
                }
                sections.append(CommandSection(id: grp.rawValue, title: grp.title, items: mapped))
            }
            return (flat, sections)
        } else {
            let terms = trimmedQuery.split(separator: " ").map(String.init)
            let matched = allActions.filter { act in
                let hay = (act.title + " " + act.subtitle + " " + act.keywords).lowercased()
                return terms.allSatisfy { hay.contains($0) }
            }
            let mapped = matched.enumerated().map { ($0.offset, $0.element) }
            let section = CommandSection(id: "search", title: "匹配结果 · \(matched.count)", items: mapped)
            return (matched, matched.isEmpty ? [] : [section])
        }
    }

    var body: some View {
        let data = displayData

        ZStack {
            // 温润柔幕（去重黑死板遮罩）
            Color.black.opacity(colorScheme == .dark ? 0.28 : 0.10)
                .ignoresSafeArea()
                .onTapGesture { onDismiss() }

            VStack(spacing: 0) {
                HStack(spacing: 10) {
                    Image(systemName: "magnifyingglass")
                        .font(.system(size: 14, weight: .medium))
                        .foregroundStyle(MailTheme.inkMuted)
                    TextField("输入命令、视图或账号…", text: $query)
                        .textFieldStyle(.plain)
                        .font(.system(size: 14.5))
                        .foregroundStyle(MailTheme.inkPrimary)
                        .focused($inputFocused)
                        .onSubmit { executeSelected(from: data.flat) }
                    Text("ESC")
                        .font(.system(size: 10, weight: .medium).monospaced())
                        .foregroundStyle(MailTheme.inkMuted)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2.5)
                        .background(MailTheme.subtleFill, in: RoundedRectangle(cornerRadius: 4, style: .continuous))
                        .overlay(
                            RoundedRectangle(cornerRadius: 4, style: .continuous)
                                .strokeBorder(MailTheme.hairline, lineWidth: 0.5)
                        )
                }
                .padding(.horizontal, 18)
                .padding(.vertical, 14)

                MailHairline()

                if data.flat.isEmpty {
                    Text("没有匹配的命令")
                        .font(.system(size: 13))
                        .foregroundStyle(MailTheme.inkMuted)
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 32)
                } else {
                    ScrollViewReader { proxy in
                        ScrollView {
                            LazyVStack(alignment: .leading, spacing: 2) {
                                ForEach(data.sections) { sec in
                                    Text(sec.title)
                                        .font(.system(size: 10.5, weight: .semibold))
                                        .foregroundStyle(MailTheme.inkMuted)
                                        .padding(.horizontal, 12)
                                        .padding(.top, sec.id == data.sections.first?.id ? 4 : 10)
                                        .padding(.bottom, 3)

                                    ForEach(sec.items, id: \.action.id) { entry in
                                        commandRow(entry.action, selected: entry.globalIndex == selectedIndex)
                                            .id(entry.globalIndex)
                                            .onHover { hovering in
                                                if hovering { selectedIndex = entry.globalIndex }
                                            }
                                            .onTapGesture {
                                                onDismiss()
                                                entry.action.run()
                                            }
                                    }
                                }
                            }
                            .padding(.horizontal, 8)
                            .padding(.vertical, 8)
                        }
                        .frame(maxHeight: 390)
                        .onChange(of: selectedIndex) { _, newIdx in
                            proxy.scrollTo(newIdx, anchor: .center)
                        }
                    }
                }
            }
            .frame(width: 540)
            .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
            .background(MailTheme.floatingGlass, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 14, style: .continuous)
                    .strokeBorder(MailTheme.hairline, lineWidth: 0.5)
            )
            .shadow(color: .black.opacity(colorScheme == .dark ? 0.42 : 0.16), radius: 28, y: 12)
            .padding(.bottom, 72)
        }
        .onAppear {
            selectedIndex = 0
            inputFocused = true
        }
        .onChange(of: query) { _, _ in
            selectedIndex = 0
        }
        .onKeyPress(.downArrow) {
            let count = displayData.flat.count
            if count > 0 { selectedIndex = MailListCursor.moved(current: selectedIndex, delta: 1, count: count) }
            return .handled
        }
        .onKeyPress(.upArrow) {
            let count = displayData.flat.count
            if count > 0 { selectedIndex = MailListCursor.moved(current: selectedIndex, delta: -1, count: count) }
            return .handled
        }
        .onKeyPress(.escape) {
            onDismiss()
            return .handled
        }
    }

    private func executeSelected(from items: [MailCommandAction]) {
        guard !items.isEmpty else { return }
        let idx = max(0, min(items.count - 1, selectedIndex))
        let act = items[idx]
        onDismiss()
        act.run()
    }

    private func commandRow(_ act: MailCommandAction, selected: Bool) -> some View {
        HStack(spacing: 11) {
            Image(systemName: act.icon)
                .font(.system(size: 13))
                .foregroundStyle(selected ? MailTheme.inkPrimary : MailTheme.inkSecondary)
                .frame(width: 20)

            VStack(alignment: .leading, spacing: 1) {
                Text(act.title)
                    .font(.system(size: 13, weight: selected ? .semibold : .regular))
                    .foregroundStyle(MailTheme.inkPrimary)
                    .lineLimit(1)
                if !act.subtitle.isEmpty {
                    Text(act.subtitle)
                        .font(.system(size: 11))
                        .foregroundStyle(selected ? MailTheme.inkSecondary : MailTheme.inkMuted)
                        .lineLimit(1)
                }
            }

            Spacer(minLength: 8)

            if !act.shortcut.isEmpty {
                Text(act.shortcut)
                    .font(.system(size: 10.5, weight: .medium).monospaced())
                    .foregroundStyle(selected ? MailTheme.inkPrimary : MailTheme.inkMuted)
                    .padding(.horizontal, 6.5)
                    .padding(.vertical, 2.5)
                    .background(
                        RoundedRectangle(cornerRadius: 4.5, style: .continuous)
                            .fill(selected ? MailTheme.elevatedSurface.opacity(0.9) : MailTheme.subtleFill)
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: 4.5, style: .continuous)
                            .strokeBorder(MailTheme.hairline, lineWidth: 0.5)
                    )
            }
        }
        .padding(.horizontal, 11)
        .padding(.vertical, 7.5)
        .background(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(selected ? MailTheme.selectedFill : Color.clear)
        )
        .contentShape(Rectangle())
    }
}
