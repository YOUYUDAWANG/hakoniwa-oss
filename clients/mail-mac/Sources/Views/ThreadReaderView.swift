import AppKit
import QuickLookUI
import SwiftUI
import UniformTypeIdentifiers

struct ThreadReaderView: View {
    @Environment(MailStore.self) private var store
    @Environment(\.colorScheme) private var colorScheme
    @State private var showSnoozePopover = false
    @State private var showWaitPopover = false
    @State private var customSnoozeDate = Date().addingTimeInterval(3600 * 4)
    @State private var showHeaderDetails = false
    @State private var expandedOlderIDs: Set<String> = []
    @State private var plainTextOverrideIDs: Set<String> = []
    @State private var primaryHTMLHeight: CGFloat = 240
    @State private var olderHTMLHeights: [String: CGFloat] = [:]
    @State private var quickReplyExpanded = false
    @State private var quickReplyBody = ""
    @State private var quickReplySending = false
    @State private var activeQuickReplyThreadID: String = ""
    @State private var pendingExternalURL: URL?
    @State private var previewCoordinator = AttachmentQuickLookCoordinator()
    @State private var downloadingAttachmentKeys: Set<String> = []
    @State private var isSavingAllAttachments = false

    // 正文内查找（⌘F）
    @State private var showInMessageFind = false
    @State private var findQuery = ""
    @State private var findStepToken = 0
    @State private var findStepDelta = 0
    @State private var findResult = MailWebFindResult(current: 0, total: 0)

    @FocusState private var quickReplyFocused: Bool
    @FocusState private var findFieldFocused: Bool

    private func resolvedDarkSurface(for msgID: String) -> Bool {
        if store.forcePaperMsgIDs.contains(msgID) { return false }
        if store.forceDarkMsgIDs.contains(msgID) { return true }
        switch store.readerTheme {
        case .auto: return colorScheme == .dark
        case .paper: return false
        case .dark: return true
        }
    }

    private func toggleSingleMessageSurface(msgID: String) {
        let currentlyDark = resolvedDarkSurface(for: msgID)
        if currentlyDark {
            store.forceDarkMsgIDs.remove(msgID)
            store.forcePaperMsgIDs.insert(msgID)
        } else {
            store.forcePaperMsgIDs.remove(msgID)
            if store.readerTheme == .paper {
                store.forceDarkMsgIDs.insert(msgID)
            } else {
                store.forceDarkMsgIDs.remove(msgID)
            }
        }
    }

    private func threadIdentity(for detail: MailThreadDetail) -> String {
        "\(detail.thread.account.lowercased())::\(detail.thread.threadKey)"
    }

    private func saveQuickReplyDraft(for threadID: String, text: String) {
        guard !threadID.isEmpty else { return }
        if text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            store.quickReplyDraftsByThread.removeValue(forKey: threadID)
        } else {
            store.quickReplyDraftsByThread[threadID] = text
        }
    }

    private func syncReaderStateForThread(_ detail: MailThreadDetail, latestMsg: MailMessage) {
        let newID = threadIdentity(for: detail)
        if !activeQuickReplyThreadID.isEmpty && activeQuickReplyThreadID != newID {
            saveQuickReplyDraft(for: activeQuickReplyThreadID, text: quickReplyBody)
        }
        activeQuickReplyThreadID = newID
        showHeaderDetails = false
        expandedOlderIDs = []

        let restored = store.quickReplyDraftsByThread[newID] ?? ""
        quickReplyBody = restored
        quickReplyExpanded = !restored.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty

        let targetH = store.measuredHTMLHeights[latestMsg.id] ?? 240
        var tx = Transaction()
        tx.disablesAnimations = true
        withTransaction(tx) { primaryHTMLHeight = targetH }

        if showInMessageFind && !findQuery.isEmpty {
            findStepDelta = 0
            findStepToken += 1
        }
    }

    var body: some View {
        ZStack {
            MailTheme.readerCanvas.ignoresSafeArea()

            if let detail = store.currentDetail, let latestMsg = detail.messages.last {
                let primaryForcedPaper = (colorScheme == .dark && !resolvedDarkSurface(for: latestMsg.id))
                let replyTarget = detail.messages.last(where: { !$0.isOutbound }) ?? latestMsg

                VStack(spacing: 0) {
                    // 归位后的极简读信动作行（高度 36pt，与列表头行齐平，鼠标动线极短）
                    readerActionBar(detail: detail, primaryMsg: latestMsg)
                    MailHairline()

                    if showInMessageFind {
                        inMessageFindBar
                        MailHairline()
                    }

                    ZStack(alignment: .bottom) {
                        ScrollView {
                            VStack(alignment: .leading, spacing: 0) {
                                // 大号主题独立置顶 + 单行克制元信息（统一左侧 28pt 基准线，零灰圆头像）
                                readerHeaderBlock(detail: detail, primaryMsg: latestMsg)
                                    .padding(.horizontal, 28)
                                    .padding(.top, 22)
                                    .padding(.bottom, 16)

                                if !detail.thread.action.isEmpty {
                                    compactActionStrip(detail.thread)
                                        .padding(.horizontal, 28)
                                        .padding(.bottom, 14)
                                }

                                MailHairline()
                                    .padding(.horizontal, 28)

                                // 历史往来（无灰盒、完整保真）
                                if detail.messages.count > 1 {
                                    let older = Array(detail.messages.dropLast())
                                    VStack(spacing: 0) {
                                        ForEach(older) { msg in
                                            olderMessageRow(detail: detail, msg: msg)
                                            MailHairline()
                                        }
                                    }
                                    .padding(.horizontal, 28)
                                }

                                // 最新主邮件正文（暗色态切原纸白时，自然满幅暖纸无圆角补丁）
                                primaryMessageBody(detail: detail, msg: latestMsg)
                                    .padding(.horizontal, 28)
                                    .padding(.top, 16)
                                    .padding(.bottom, detail.thread.canReply && !quickReplyExpanded ? 78 : 32)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .background(primaryForcedPaper ? MailTheme.forcedPaperSurface : Color.clear)
                            }
                        }

                        // 未展开时：轻盈贴底悬浮胶囊（绝不焊死厚重 .bar 吃掉阅读高度）
                        if detail.thread.canReply && !quickReplyExpanded {
                            floatingQuickReplyCapsule(detail: detail, target: replyTarget)
                                .padding(.bottom, 16)
                                .transition(.move(edge: .bottom).combined(with: .opacity))
                        }
                    }

                    // 展开态：轻盈无框暖抬升快回面板
                    if detail.thread.canReply && quickReplyExpanded {
                        MailHairline()
                        expandedQuickReplyComposer(detail: detail, target: replyTarget)
                            .transition(.move(edge: .bottom).combined(with: .opacity))
                    }
                }
                .animation(.easeOut(duration: 0.16), value: quickReplyExpanded)
                .onAppear {
                    syncReaderStateForThread(detail, latestMsg: latestMsg)
                }
                .onChange(of: threadIdentity(for: detail)) { _, _ in
                    syncReaderStateForThread(detail, latestMsg: latestMsg)
                }
                .onChange(of: quickReplyBody) { _, newVal in
                    saveQuickReplyDraft(for: activeQuickReplyThreadID, text: newVal)
                }
            } else if store.isLoadingDetail {
                ProgressView()
                    .controlSize(.small)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if let err = store.detailError {
                VStack(spacing: 10) {
                    Image(systemName: "exclamationmark.triangle")
                        .font(.system(size: 24, weight: .light))
                        .foregroundStyle(MailTheme.inkMuted)
                    Text("无法读取邮件")
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundStyle(MailTheme.inkPrimary)
                    Text(err)
                        .font(.system(size: 12.5))
                        .foregroundStyle(MailTheme.inkSecondary)
                        .multilineTextAlignment(.center)
                        .frame(maxWidth: 320)
                    Button("重试") { Task { await store.reloadCurrentDetail() } }
                        .buttonStyle(MailPrimaryButtonStyle(size: .compact))
                        .padding(.top, 4)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                VStack(spacing: 8) {
                    Image(systemName: "envelope.open")
                        .font(.system(size: 26, weight: .ultraLight))
                        .foregroundStyle(MailTheme.inkMuted)
                    Text("未选择邮件")
                        .font(.system(size: 14, weight: .medium))
                        .foregroundStyle(MailTheme.inkSecondary)
                    Text("在左侧选择一封邮件开始阅读")
                        .font(.system(size: 12))
                        .foregroundStyle(MailTheme.inkMuted)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .onChange(of: store.requestInMessageFindToken) { _, _ in
            guard store.currentDetail != nil else { return }
            withAnimation(.easeOut(duration: 0.14)) { showInMessageFind = true }
            findFieldFocused = true
        }
        .onChange(of: store.requestQuickReplyFocusToken) { _, _ in
            if store.currentDetail?.thread.canReply == true {
                withAnimation(.easeOut(duration: 0.16)) { quickReplyExpanded = true }
                quickReplyFocused = true
            }
        }
        .onChange(of: store.requestSnoozePopoverToken) { _, _ in
            if store.currentDetail?.thread.canModify == true {
                showSnoozePopover = true
            }
        }
        .onChange(of: store.requestWaitReplyPopoverToken) { _, _ in
            if store.currentDetail?.thread.canModify == true {
                showWaitPopover = true
            }
        }
        .onChange(of: store.requestToggleHeadersToken) { _, _ in
            if store.currentDetail != nil {
                withAnimation(.easeOut(duration: 0.14)) { showHeaderDetails.toggle() }
            }
        }
        .onChange(of: store.dismissQuickReplyToken) { _, _ in
            if showInMessageFind {
                closeFindBar()
            } else if quickReplyExpanded {
                withAnimation(.easeOut(duration: 0.14)) { quickReplyExpanded = false }
            }
        }
        .alert(
            "确认打开外部链接",
            isPresented: Binding(
                get: { pendingExternalURL != nil },
                set: { if !$0 { pendingExternalURL = nil } }
            ),
            presenting: pendingExternalURL
        ) { url in
            Button("信任此域名并打开") {
                if let host = url.host?.lowercased() {
                    store.trustedLinkHosts.insert(host)
                }
                NSWorkspace.shared.open(url)
                pendingExternalURL = nil
            }
            Button("取消", role: .cancel) { pendingExternalURL = nil }
        } message: { url in
            Text("该链接指向与发件人不同的外部域名，请确认可信：\n\(url.host ?? url.absoluteString)\n\n\(url.absoluteString.prefix(180))")
        }
    }

    // MARK: - Top Reader Action Bar (收束全部读信操作，极短鼠标动线)

    private func readerActionBar(detail: MailThreadDetail, primaryMsg: MailMessage) -> some View {
        let th = detail.thread
        let threadID = threadIdentity(for: detail)
        let flagged = store.isFlagged(threadID)
        let trMap = store.translationsByMsgID[primaryMsg.id]
        let trMode = store.translationModeByMsgID[primaryMsg.id] ?? .original
        let isTranslating = store.translatingMsgIDs.contains(primaryMsg.id)

        return HStack(spacing: 3) {
            if th.canReply {
                Button { store.openReply(all: false) } label: {
                    Image(systemName: "arrowshape.turn.up.left")
                }
                .buttonStyle(MailIconActionButtonStyle(diameter: 26))
                .help("回复 (⌘R)")

                Button { store.openReply(all: true) } label: {
                    Image(systemName: "arrowshape.turn.up.left.2")
                }
                .buttonStyle(MailIconActionButtonStyle(diameter: 26))
                .help("全部回复 (⇧⌘R)")

                Button { store.openForward() } label: {
                    Image(systemName: "arrowshape.turn.up.right")
                }
                .buttonStyle(MailIconActionButtonStyle(diameter: 26))
                .help("转发 (⇧⌘F)")

                MailHairline(axis: .vertical)
                    .frame(height: 14)
                    .padding(.horizontal, 4)
            }

            if th.canModify {
                if th.isTrashed {
                    Button {
                        Task { await store.performThreadAction("untrash") }
                    } label: {
                        Image(systemName: "arrow.uturn.backward")
                    }
                    .buttonStyle(MailIconActionButtonStyle(diameter: 26))
                    .help("从废纸篓恢复到收件箱")
                } else {
                    Button {
                        Task { await store.performThreadAction(th.isArchived ? "unarchive" : "archive") }
                    } label: {
                        Image(systemName: th.isArchived ? "tray.and.arrow.down" : "archivebox")
                    }
                    .buttonStyle(MailIconActionButtonStyle(diameter: 26))
                    .help(th.isArchived ? "移回收件箱" : "归档 (⌃⌘A / E)")

                    Button {
                        Task { await store.performThreadAction("trash") }
                    } label: {
                        Image(systemName: "trash")
                    }
                    .buttonStyle(MailIconActionButtonStyle(destructive: true, diameter: 26))
                    .help("移入废纸篓 (⌫)")
                }
            }

            Button {
                store.toggleFlag()
            } label: {
                Image(systemName: flagged ? "flag.fill" : "flag")
            }
            .buttonStyle(MailIconActionButtonStyle(accentActive: flagged, diameter: 26))
            .help(flagged ? "取消旗标 (⇧⌘L)" : "添加旗标 (⇧⌘L)")

            Spacer(minLength: 8)

            // 右侧辅助阅读工具：翻译 / 延后 / 等回复 / 查找 / 更多
            if trMap != nil {
                MailSegmentedControl(
                    options: MailTranslationMode.allCases,
                    selection: Binding(
                        get: { trMode },
                        set: { store.setTranslationMode($0, for: primaryMsg.id) }
                    ),
                    label: \.label,
                    compact: true
                )
                .padding(.trailing, 4)
            } else if isTranslating {
                ProgressView()
                    .controlSize(.mini)
                    .padding(.horizontal, 6)
            } else if !primaryMsg.isOutbound {
                Button {
                    Task { await store.translateMessage(primaryMsg, targetLang: "zh-CN") }
                } label: {
                    Image(systemName: "translate")
                }
                .buttonStyle(MailIconActionButtonStyle(diameter: 26))
                .help("AI 双语对照翻译 (⇧⌘T)")
            }

            if th.canModify {
                Button {
                    showSnoozePopover = true
                } label: {
                    Image(systemName: "moon.zzz")
                }
                .buttonStyle(MailIconActionButtonStyle(active: th.isSnoozed, diameter: 26))
                .help("延后提醒 (H)")
                .popover(isPresented: $showSnoozePopover, arrowEdge: .bottom) {
                    snoozePopoverContent(th)
                }

                Button {
                    showWaitPopover = true
                } label: {
                    Image(systemName: "clock.arrow.circlepath")
                }
                .buttonStyle(MailIconActionButtonStyle(active: th.waitingReplySince != nil, diameter: 26))
                .help("等待对方回复 (W)")
                .popover(isPresented: $showWaitPopover, arrowEdge: .bottom) {
                    waitReplyPopoverContent(th)
                }
            }

            Button {
                withAnimation(.easeOut(duration: 0.14)) { showInMessageFind.toggle() }
                if showInMessageFind { findFieldFocused = true } else { closeFindBar() }
            } label: {
                Image(systemName: "magnifyingglass")
            }
            .buttonStyle(MailIconActionButtonStyle(active: showInMessageFind, diameter: 26))
            .help("在正文内查找 (⌘F)")

            compactMoreMenu(detail: detail, msg: primaryMsg)
        }
        .padding(.horizontal, 24)
        .frame(height: 36)
    }

    // MARK: - In-Message Find Bar (⌘F)

    private var inMessageFindBar: some View {
        HStack(spacing: 8) {
            Image(systemName: "magnifyingglass")
                .font(.system(size: 11.5))
                .foregroundStyle(MailTheme.inkMuted)
            TextField("在当前邮件正文中查找…", text: $findQuery)
                .textFieldStyle(.plain)
                .font(.system(size: 12.5))
                .foregroundStyle(MailTheme.inkPrimary)
                .focused($findFieldFocused)
                .onSubmit {
                    findStepDelta = 1
                    findStepToken += 1
                }
                .onKeyPress(.escape) {
                    closeFindBar()
                    return .handled
                }

            if !findQuery.trimmingCharacters(in: .whitespaces).isEmpty {
                Text(findResult.total > 0 ? "\(findResult.current) / \(findResult.total)" : "0 处匹配")
                    .font(.system(size: 11).monospacedDigit())
                    .foregroundStyle(MailTheme.inkSecondary)
            }

            Button {
                findStepDelta = -1
                findStepToken += 1
            } label: {
                Image(systemName: "chevron.up")
            }
            .buttonStyle(MailIconActionButtonStyle(diameter: 22))
            .disabled(findResult.total == 0)

            Button {
                findStepDelta = 1
                findStepToken += 1
            } label: {
                Image(systemName: "chevron.down")
            }
            .buttonStyle(MailIconActionButtonStyle(diameter: 22))
            .disabled(findResult.total == 0)

            Button("完成") { closeFindBar() }
                .buttonStyle(MailGhostButtonStyle(compact: true))
        }
        .padding(.horizontal, 28)
        .padding(.vertical, 6)
        .background(MailTheme.elevatedSurface)
    }

    private func closeFindBar() {
        findQuery = ""
        findResult = MailWebFindResult(current: 0, total: 0)
        withAnimation(.easeOut(duration: 0.14)) { showInMessageFind = false }
    }

    // MARK: - Editorial Header (大号主题置顶 + 统一左对齐基准线 + 单行克制元信息)

    private func readerHeaderBlock(detail: MailThreadDetail, primaryMsg: MailMessage) -> some View {
        let th = detail.thread
        let recipientHint = primaryMsg.to.isEmpty ? th.accountLabel : primaryMsg.to

        return VStack(alignment: .leading, spacing: 10) {
            Text(th.subject.isEmpty ? "（无主题）" : th.subject)
                .font(.system(size: 20, weight: .semibold))
                .tracking(-0.35)
                .foregroundStyle(MailTheme.inkPrimary)
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)

            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Button {
                    withAnimation(.easeOut(duration: 0.14)) { showHeaderDetails.toggle() }
                } label: {
                    HStack(spacing: 5) {
                        Text(primaryMsg.fromName)
                            .font(.system(size: 13.5, weight: .medium))
                            .foregroundStyle(MailTheme.inkPrimary)
                        if !recipientHint.isEmpty {
                            Text("至 \(recipientHint)")
                                .font(.system(size: 12))
                                .foregroundStyle(MailTheme.inkMuted)
                                .lineLimit(1)
                                .truncationMode(.tail)
                        }
                        Image(systemName: showHeaderDetails ? "chevron.up" : "chevron.down")
                            .font(.system(size: 8.5, weight: .semibold))
                            .foregroundStyle(MailTheme.inkMuted)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help("展开 / 收起发件与收件人详情 (⇧⌘H)")

                if let fin = primaryMsg.financeLinks.badgeText {
                    Text(fin)
                        .font(.system(size: 11, weight: .medium).monospacedDigit())
                        .foregroundStyle(MailTheme.inkSecondary)
                        .padding(.horizontal, 7)
                        .padding(.vertical, 2)
                        .background(MailTheme.subtleFill, in: Capsule())
                }

                Spacer(minLength: 8)

                if primaryMsg.hasRemoteImages && !primaryMsg.imagesLoaded {
                    Button {
                        Task { await store.reloadCurrentDetail(showImages: true) }
                    } label: {
                        Label("加载图片", systemImage: "photo")
                    }
                    .buttonStyle(MailCapsuleButtonStyle(size: .mini))
                    .help("经隐私代理加载远程图片 (I)")
                }

                Text(MailDateFormatter.fullDateTime(primaryMsg.date))
                    .font(.system(size: 11.5).monospacedDigit())
                    .foregroundStyle(MailTheme.inkMuted)
                    .fixedSize()
            }

            if showHeaderDetails {
                VStack(alignment: .leading, spacing: 4) {
                    if !primaryMsg.fromAddr.isEmpty {
                        headerMetaLine("发件", primaryMsg.fromAddr)
                    }
                    headerMetaLine("收件", primaryMsg.to.isEmpty ? th.account : primaryMsg.to)
                    if !primaryMsg.cc.isEmpty {
                        headerMetaLine("抄送", primaryMsg.cc)
                    }
                    headerMetaLine("邮箱", "\(th.accountLabel) (\(th.account))")
                    if let cur = detail.senderProfile?.currentRoute {
                        headerMetaLine("分流", cur.routeLabel)
                    }
                }
                .padding(.top, 4)
            }
        }
    }

    private func headerMetaLine(_ label: String, _ value: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(label)
                .font(.system(size: 11.5))
                .foregroundStyle(MailTheme.inkMuted)
                .frame(width: 30, alignment: .leading)
            Text(value)
                .font(.system(size: 11.5))
                .foregroundStyle(MailTheme.inkSecondary)
                .textSelection(.enabled)
        }
    }

    private func compactMoreMenu(detail: MailThreadDetail, msg: MailMessage) -> some View {
        let th = detail.thread
        let forcePlain = plainTextOverrideIDs.contains(msg.id)
        return Menu {
            if msg.hasRemoteImages && !msg.imagesLoaded {
                Button("加载远程图片") {
                    Task { await store.reloadCurrentDetail(showImages: true) }
                }
                if !msg.fromAddr.isEmpty {
                    Button("始终自动加载此发件人图片") {
                        Task { await store.trustImagesAndReload(senderEmail: msg.fromAddr) }
                    }
                }
                Divider()
            }

            if msg.hasHTML {
                let isDark = resolvedDarkSurface(for: msg.id)
                Button(forcePlain ? "切换为 HTML 原排版" : "切换为纯文本") {
                    if forcePlain { plainTextOverrideIDs.remove(msg.id) }
                    else { plainTextOverrideIDs.insert(msg.id) }
                }
                Button(isDark ? "以原纸白底色查看此邮件" : "以暗房底色查看此邮件") {
                    toggleSingleMessageSurface(msgID: msg.id)
                }
            }

            Button(showHeaderDetails ? "隐藏完整邮件头" : "显示完整邮件头") {
                withAnimation(.easeOut(duration: 0.14)) { showHeaderDetails.toggle() }
            }

            if let profile = detail.senderProfile, !profile.domain.isEmpty || !profile.senderEmail.isEmpty {
                Divider()
                Menu("发件人分流（\(profile.currentRoute?.routeLabel ?? "未设置")）") {
                    Button("直达「值得看」") {
                        Task { await store.applyScreenerRoute(profile: profile, route: "focus", allowUrgent: true, label: "值得看") }
                    }
                    Button("归入「自动聚合」") {
                        Task { await store.applyScreenerRoute(profile: profile, route: "bundle", allowUrgent: false, label: "按平台聚合") }
                    }
                    Button("留要紧 · 其余分流存档") {
                        Task { await store.applyScreenerRoute(profile: profile, route: "archive", allowUrgent: true, label: "留要紧·其余存档") }
                    }
                    Button("不值得看 · 全部存档") {
                        Task { await store.applyScreenerRoute(profile: profile, route: "archive", allowUrgent: false, label: "全归存档") }
                    }
                    if let cur = profile.currentRoute, cur.id > 0 {
                        Divider()
                        Button("撤销分流规则", role: .destructive) {
                            Task { await store.deleteScreenerRoute(routeID: cur.id, name: profile.displayName) }
                        }
                    }
                }
            }

            if th.canModify {
                Divider()
                Button("标为未读") { Task { await store.performThreadAction("unread") } }
                if !msg.isOutbound {
                    Button("静音发件人并归档同类") {
                        Task { await store.muteAndOptionallyUnsubscribe(msg: msg, unsubscribe: false) }
                    }
                    if th.hasUnsubscribe {
                        Button("静音并一键退订") {
                            Task { await store.muteAndOptionallyUnsubscribe(msg: msg, unsubscribe: true) }
                        }
                    }
                }
            }

            if !th.gmailURL.isEmpty, let gURL = URL(string: th.gmailURL) {
                Divider()
                Button("在浏览器打开原信") { NSWorkspace.shared.open(gURL) }
            }
        } label: {
            Image(systemName: "ellipsis")
                .font(.system(size: 12.5))
                .foregroundStyle(MailTheme.inkSecondary)
                .frame(width: 26, height: 26)
        }
        .menuStyle(.borderlessButton)
        .menuIndicator(.hidden)
        .frame(width: 26)
        .help("更多邮件操作")
    }

    /// 去灰盒待办条：左侧 2pt 琥珀竖线 + 干净对齐 + 轻胶囊动作
    private func compactActionStrip(_ th: MailThreadMeta) -> some View {
        HStack(spacing: 10) {
            Rectangle()
                .fill(MailTheme.subtleAccent)
                .frame(width: 2, height: 18)

            Text(th.action)
                .font(.system(size: 12.5, weight: .medium))
                .foregroundStyle(MailTheme.inkPrimary)

            if let due = th.due, !due.isEmpty {
                Text("截止 \(String(due.prefix(10)))")
                    .font(.system(size: 11.5).monospacedDigit())
                    .foregroundStyle(MailTheme.inkMuted)
            }

            Spacer()

            if !th.actionMsgID.isEmpty {
                Button("标记已办") {
                    Task { await store.markActionDone(msgID: th.actionMsgID) }
                }
                .buttonStyle(MailCapsuleButtonStyle(size: .mini))
            }
        }
        .padding(.vertical, 3)
    }

    // MARK: - Older Messages (去灰盒 + 左侧细竖线引导上下文 + 完整功能保真)

    private func olderMessageRow(detail: MailThreadDetail, msg: MailMessage) -> some View {
        let expanded = expandedOlderIDs.contains(msg.id)
        let forcePlain = plainTextOverrideIDs.contains(msg.id)
        let trMap = store.translationsByMsgID[msg.id]
        let trMode = store.translationModeByMsgID[msg.id] ?? .original
        let isTranslating = store.translatingMsgIDs.contains(msg.id)

        return VStack(alignment: .leading, spacing: 0) {
            Button {
                withAnimation(.easeOut(duration: 0.14)) {
                    if expanded { expandedOlderIDs.remove(msg.id) }
                    else { expandedOlderIDs.insert(msg.id) }
                }
            } label: {
                HStack(spacing: 8) {
                    Text(msg.fromName)
                        .font(.system(size: 12.5, weight: .medium))
                        .foregroundStyle(expanded ? MailTheme.inkPrimary : MailTheme.inkSecondary)
                    if !expanded {
                        Text(msg.snippet)
                            .font(.system(size: 12))
                            .foregroundStyle(MailTheme.inkMuted)
                            .lineLimit(1)
                    }
                    Spacer()
                    if msg.security != nil {
                        Image(systemName: "exclamationmark.triangle.fill")
                            .font(.system(size: 10.5))
                            .foregroundStyle(msg.security?.isDanger == true ? MailTheme.danger : MailTheme.warning)
                    }
                    if msg.icsInvite != nil {
                        Image(systemName: "calendar")
                            .font(.system(size: 10.5))
                            .foregroundStyle(MailTheme.inkMuted)
                    }
                    if !msg.attachments.isEmpty {
                        HStack(spacing: 2) {
                            Image(systemName: "paperclip").font(.system(size: 10))
                            Text("\(msg.attachments.count)").font(.system(size: 10).monospacedDigit())
                        }
                        .foregroundStyle(MailTheme.inkMuted)
                    }
                    Text(MailDateFormatter.listTime(msg.date))
                        .font(.system(size: 11).monospacedDigit())
                        .foregroundStyle(MailTheme.inkMuted)
                    Image(systemName: expanded ? "chevron.up" : "chevron.down")
                        .font(.system(size: 9))
                        .foregroundStyle(MailTheme.inkMuted)
                }
                .padding(.vertical, 10)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            if expanded {
                VStack(alignment: .leading, spacing: 12) {
                    // 无灰盒历史邮件头 + 轻图标动作
                    HStack(alignment: .top, spacing: 10) {
                        VStack(alignment: .leading, spacing: 2.5) {
                            headerMetaLine("发件", msg.from.isEmpty ? msg.fromName : msg.from)
                            if !msg.to.isEmpty { headerMetaLine("收件", msg.to) }
                            if !msg.cc.isEmpty { headerMetaLine("抄送", msg.cc) }
                            headerMetaLine("时间", MailDateFormatter.fullDateTime(msg.date))
                        }

                        Spacer(minLength: 8)

                        HStack(spacing: 3) {
                            if msg.hasRemoteImages && !msg.imagesLoaded {
                                Button {
                                    Task { await store.reloadCurrentDetail(showImages: true) }
                                } label: {
                                    Label("加载图片", systemImage: "photo")
                                }
                                .buttonStyle(MailCapsuleButtonStyle(size: .mini))
                            }
                            if trMap != nil {
                                MailSegmentedControl(
                                    options: MailTranslationMode.allCases,
                                    selection: Binding(
                                        get: { trMode },
                                        set: { store.setTranslationMode($0, for: msg.id) }
                                    ),
                                    label: \.label,
                                    compact: true
                                )
                            } else if isTranslating {
                                ProgressView().controlSize(.mini)
                            } else if !msg.isOutbound {
                                Button {
                                    Task { await store.translateMessage(msg, targetLang: "zh-CN") }
                                } label: {
                                    Image(systemName: "translate")
                                }
                                .buttonStyle(MailIconActionButtonStyle(diameter: 24))
                                .help("翻译此封邮件")
                            }

                            if detail.thread.canReply {
                                Button {
                                    store.openReply(to: msg, all: false, account: detail.thread.account)
                                } label: {
                                    Image(systemName: "arrowshape.turn.up.left")
                                }
                                .buttonStyle(MailIconActionButtonStyle(diameter: 24))
                                .help("回复此封邮件")

                                Button {
                                    store.openReply(to: msg, all: true, account: detail.thread.account)
                                } label: {
                                    Image(systemName: "arrowshape.turn.up.left.2")
                                }
                                .buttonStyle(MailIconActionButtonStyle(diameter: 24))
                                .help("回复全部")

                                Button {
                                    store.openForward(msg: msg, account: detail.thread.account)
                                } label: {
                                    Image(systemName: "arrowshape.turn.up.right")
                                }
                                .buttonStyle(MailIconActionButtonStyle(diameter: 24))
                                .help("转发此封邮件")
                            }

                            if msg.hasHTML {
                                Menu {
                                    Button(forcePlain ? "切换为 HTML 原排版" : "切换为纯文本") {
                                        if forcePlain { plainTextOverrideIDs.remove(msg.id) }
                                        else { plainTextOverrideIDs.insert(msg.id) }
                                    }
                                    Button(resolvedDarkSurface(for: msg.id) ? "以原纸白查看" : "以暗房底色查看") {
                                        toggleSingleMessageSurface(msgID: msg.id)
                                    }
                                    if msg.hasRemoteImages && !msg.imagesLoaded && !msg.fromAddr.isEmpty {
                                        Button("始终自动加载此发件人图片") {
                                            Task { await store.trustImagesAndReload(senderEmail: msg.fromAddr) }
                                        }
                                    }
                                } label: {
                                    Image(systemName: "ellipsis")
                                        .font(.system(size: 11.5))
                                        .foregroundStyle(MailTheme.inkSecondary)
                                        .frame(width: 24, height: 24)
                                }
                                .menuStyle(.borderlessButton)
                                .menuIndicator(.hidden)
                                .frame(width: 24)
                            }
                        }
                    }

                    if let sec = msg.security {
                        PhishingBannerView(security: sec)
                    }

                    if let ics = msg.icsInvite {
                        ICSInviteCardView(invite: ics) { status in
                            await store.respondICS(msg: msg, status: status)
                        }
                    }

                    if msg.hasHTML && !forcePlain {
                        let h = olderHTMLHeights[msg.id] ?? store.measuredHTMLHeights[msg.id] ?? 180
                        let olderForcedPaper = (colorScheme == .dark && !resolvedDarkSurface(for: msg.id))
                        MailHTMLWebView(
                            messageID: msg.id,
                            rawHTML: msg.html,
                            allowRemoteImages: msg.imagesLoaded,
                            isDarkSurface: resolvedDarkSurface(for: msg.id),
                            fontScale: store.readerFontScale,
                            senderDomain: msg.senderDomain,
                            translationMap: trMap,
                            translationMode: trMode,
                            api: store.api,
                            contentHeight: Binding(
                                get: { olderHTMLHeights[msg.id] ?? store.measuredHTMLHeights[msg.id] ?? 180 },
                                set: { olderHTMLHeights[msg.id] = $0 }
                            ),
                            onHeightMeasured: { id, measured in store.measuredHTMLHeights[id] = measured },
                            onExternalLink: { url in handleLinkClick(url, senderDomain: msg.senderDomain) }
                        )
                        .frame(height: h)
                        .background(olderForcedPaper ? MailTheme.forcedPaperSurface : Color.clear)
                    } else {
                        PlainBodyView(
                            text: msg.body,
                            fontScale: store.readerFontScale,
                            translationMap: trMap,
                            mode: trMode
                        )
                    }

                    if !msg.attachments.isEmpty {
                        attachmentsSection(msg: msg)
                    }
                }
                .padding(.leading, 14)
                .padding(.bottom, 14)
                .overlay(alignment: .leading) {
                    Rectangle()
                        .fill(MailTheme.hairline)
                        .frame(width: 1.5)
                        .padding(.bottom, 14)
                }
            }
        }
    }

    // MARK: - Primary Message Body

    private func primaryMessageBody(detail: MailThreadDetail, msg: MailMessage) -> some View {
        let forcePlain = plainTextOverrideIDs.contains(msg.id)
        let trMap = store.translationsByMsgID[msg.id]
        let trMode = store.translationModeByMsgID[msg.id] ?? .original

        return VStack(alignment: .leading, spacing: 14) {
            if let sec = msg.security {
                PhishingBannerView(security: sec)
            }

            if let ics = msg.icsInvite {
                ICSInviteCardView(invite: ics) { status in
                    await store.respondICS(msg: msg, status: status)
                }
            }

            if msg.hasHTML && !forcePlain {
                let effectiveH = store.measuredHTMLHeights[msg.id] ?? primaryHTMLHeight
                MailHTMLWebView(
                    messageID: msg.id,
                    rawHTML: msg.html,
                    allowRemoteImages: msg.imagesLoaded,
                    isDarkSurface: resolvedDarkSurface(for: msg.id),
                    fontScale: store.readerFontScale,
                    senderDomain: msg.senderDomain,
                    translationMap: trMap,
                    translationMode: trMode,
                    findQuery: showInMessageFind ? findQuery : "",
                    findStepToken: findStepToken,
                    findStepDelta: findStepDelta,
                    api: store.api,
                    contentHeight: $primaryHTMLHeight,
                    onHeightMeasured: { id, measured in store.measuredHTMLHeights[id] = measured },
                    onExternalLink: { url in
                        handleLinkClick(url, senderDomain: msg.senderDomain)
                    },
                    onFindResult: { res in
                        findResult = res
                    }
                )
                .frame(height: effectiveH)
            } else {
                PlainBodyView(
                    text: msg.body,
                    fontScale: store.readerFontScale,
                    translationMap: trMap,
                    mode: trMode,
                    highlightQuery: showInMessageFind ? findQuery : "",
                    onMatchCountChanged: { count in
                        if showInMessageFind {
                            findResult = MailWebFindResult(current: count > 0 ? 1 : 0, total: count)
                        }
                    }
                )
            }

            if !msg.attachments.isEmpty {
                attachmentsSection(msg: msg)
            }
        }
    }

    // MARK: - Attachments (轻胶囊去灰盒 + QuickLook + 保存全部 + 拖拽)

    private func attachmentsSection(msg: MailMessage) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            MailHairline()
            HStack {
                Text("附件 · \(msg.attachments.count)")
                    .font(.system(size: 11.5, weight: .medium).monospacedDigit())
                    .foregroundStyle(MailTheme.inkSecondary)
                Spacer()
                if msg.attachments.count > 1 {
                    Button {
                        Task { await saveAllAttachments(msg.attachments, msg: msg) }
                    } label: {
                        HStack(spacing: 4) {
                            if isSavingAllAttachments { ProgressView().controlSize(.mini) }
                            Text(isSavingAllAttachments ? "正在保存…" : "全部保存")
                        }
                    }
                    .buttonStyle(MailGhostButtonStyle(compact: true))
                    .disabled(isSavingAllAttachments)
                }
            }

            FlowLayout(spacing: 8) {
                ForEach(msg.attachments) { att in
                    attachmentChip(att, msg: msg)
                }
            }
        }
        .padding(.top, 4)
    }

    private func attachmentChip(_ att: MailAttachment, msg: MailMessage) -> some View {
        let key = "\(msg.id)::\(att.partID)::\(att.name)"
        let busy = downloadingAttachmentKeys.contains(key)

        return HStack(spacing: 7) {
            Button {
                Task { await previewAttachment(att, msg: msg) }
            } label: {
                HStack(spacing: 7) {
                    if busy {
                        ProgressView().controlSize(.mini).frame(width: 14, height: 14)
                    } else {
                        Image(systemName: iconForMime(att.type, name: att.name))
                            .font(.system(size: 12))
                            .foregroundStyle(MailTheme.inkSecondary)
                    }
                    VStack(alignment: .leading, spacing: 0.5) {
                        Text(att.name)
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(MailTheme.inkPrimary)
                            .lineLimit(1)
                            .frame(maxWidth: 200, alignment: .leading)
                        Text(busy ? "正在加载…" : att.formattedSize)
                            .font(.system(size: 10.5).monospacedDigit())
                            .foregroundStyle(MailTheme.inkMuted)
                    }
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(busy)
            .help("点击快速预览（可拖出到桌面或访达）")

            Button {
                Task { await saveAttachment(att, msg: msg) }
            } label: {
                Image(systemName: "arrow.down")
                    .font(.system(size: 10.5, weight: .medium))
            }
            .buttonStyle(MailIconActionButtonStyle(diameter: 22))
            .disabled(busy)
            .help("下载保存")
        }
        .padding(.leading, 11)
        .padding(.trailing, 7)
        .padding(.vertical, 6)
        .background(MailTheme.elevatedSurface, in: Capsule(style: .continuous))
        .overlay(
            Capsule(style: .continuous)
                .strokeBorder(MailTheme.hairline, lineWidth: 0.5)
        )
        .onDrag {
            dragProvider(for: att, msg: msg)
        }
    }

    private func dragProvider(for att: MailAttachment, msg: MailMessage) -> NSItemProvider {
        let cacheKey = "\(msg.id)::\(att.partID)::\(att.name)"
        let dest = MailPreviewFileManager.cachedFileURL(cacheKey: cacheKey, filename: att.name)
        if FileManager.default.fileExists(atPath: dest.path), let prov = NSItemProvider(contentsOf: dest) {
            prov.suggestedName = att.name
            return prov
        }
        let provider = NSItemProvider()
        provider.suggestedName = att.name
        let api = store.api
        let msgID = msg.id
        let partID = att.partID
        let account = msg.account
        provider.registerFileRepresentation(
            forTypeIdentifier: UTType.data.identifier,
            fileOptions: [],
            visibility: .all
        ) { completion in
            let task = Task {
                do {
                    let (data, _) = try await api.downloadAttachment(msgID: msgID, partID: partID, account: account, inline: false)
                    try data.write(to: dest, options: .atomic)
                    completion(dest, false, nil)
                } catch {
                    completion(nil, false, error)
                }
            }
            let progress = Progress(totalUnitCount: 1)
            progress.cancellationHandler = { task.cancel() }
            return progress
        }
        return provider
    }

    private func ensureCachedAttachmentURL(_ att: MailAttachment, msg: MailMessage, inline: Bool) async throws -> URL {
        let cacheKey = "\(msg.id)::\(att.partID)::\(att.name)"
        let cachedURL = MailPreviewFileManager.cachedFileURL(cacheKey: cacheKey, filename: att.name)
        if FileManager.default.fileExists(atPath: cachedURL.path) {
            return cachedURL
        }
        let (data, _) = try await store.api.downloadAttachment(msgID: msg.id, partID: att.partID, account: msg.account, inline: inline)
        try data.write(to: cachedURL, options: .atomic)
        return cachedURL
    }

    private func previewAttachment(_ att: MailAttachment, msg: MailMessage) async {
        let key = "\(msg.id)::\(att.partID)::\(att.name)"
        guard !downloadingAttachmentKeys.contains(key) else { return }
        downloadingAttachmentKeys.insert(key)
        defer { downloadingAttachmentKeys.remove(key) }
        do {
            let fileURL = try await ensureCachedAttachmentURL(att, msg: msg, inline: true)
            previewCoordinator.present(url: fileURL)
        } catch {
            store.showToast(error.localizedDescription, isError: true)
        }
    }

    private func saveAttachment(_ att: MailAttachment, msg: MailMessage) async {
        let key = "\(msg.id)::\(att.partID)::\(att.name)"
        guard !downloadingAttachmentKeys.contains(key) else { return }
        downloadingAttachmentKeys.insert(key)
        defer { downloadingAttachmentKeys.remove(key) }
        do {
            let cachedURL = try await ensureCachedAttachmentURL(att, msg: msg, inline: false)
            let data = try Data(contentsOf: cachedURL)
            let panel = NSSavePanel()
            panel.nameFieldStringValue = att.name
            panel.canCreateDirectories = true
            if await panel.begin() == .OK, let dest = panel.url {
                try data.write(to: dest, options: .atomic)
                store.showToast("已保存附件：\(dest.lastPathComponent)")
            }
        } catch {
            store.showToast(error.localizedDescription, isError: true)
        }
    }

    private func saveAllAttachments(_ list: [MailAttachment], msg: MailMessage) async {
        guard !isSavingAllAttachments, !list.isEmpty else { return }
        let panel = NSOpenPanel()
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.canCreateDirectories = true
        panel.prompt = "保存到此文件夹"
        guard await panel.begin() == .OK, let folder = panel.url else { return }

        isSavingAllAttachments = true
        defer { isSavingAllAttachments = false }
        var savedCount = 0
        var failedNames: [String] = []
        for att in list {
            do {
                let cached = try await ensureCachedAttachmentURL(att, msg: msg, inline: false)
                let data = try Data(contentsOf: cached)
                var dest = folder.appendingPathComponent(att.name)
                var suffix = 2
                let stem = dest.deletingPathExtension().lastPathComponent
                let ext = dest.pathExtension
                while FileManager.default.fileExists(atPath: dest.path) {
                    let alt = ext.isEmpty ? "\(stem)-\(suffix)" : "\(stem)-\(suffix).\(ext)"
                    dest = folder.appendingPathComponent(alt)
                    suffix += 1
                }
                try data.write(to: dest, options: .atomic)
                savedCount += 1
            } catch {
                failedNames.append(att.name)
            }
        }
        if failedNames.isEmpty {
            store.showToast("已保存全部 \(savedCount) 个附件到 \(folder.lastPathComponent)")
        } else {
            store.showToast("已保存 \(savedCount) 个附件，\(failedNames.count) 个失败：\(failedNames.joined(separator: "、"))", isError: true)
        }
    }

    // MARK: - Popovers & Floating Quick Reply Capsule

    private func snoozePopoverContent(_ th: MailThreadMeta) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("延后提醒")
                .font(.system(size: 12.5, weight: .semibold))
                .foregroundStyle(MailTheme.inkPrimary)
                .padding(.bottom, 2)

            ForEach(MailSnoozePreset.allCases) { p in
                Button {
                    showSnoozePopover = false
                    Task { await store.performThreadAction("snooze", preset: p.rawValue) }
                } label: {
                    HStack {
                        Text(p.label)
                        Spacer()
                    }
                }
                .buttonStyle(MailGhostButtonStyle())
            }

            MailHairline().padding(.vertical, 4)

            DatePicker("自定义", selection: $customSnoozeDate, in: Date().addingTimeInterval(120)...)
                .datePickerStyle(.compact)
                .font(.system(size: 12))

            HStack {
                if th.isSnoozed {
                    Button("取消延后") {
                        showSnoozePopover = false
                        Task { await store.performThreadAction("unsnooze") }
                    }
                    .buttonStyle(MailGhostButtonStyle(destructive: true, compact: true))
                }
                Spacer()
                Button("确定") {
                    showSnoozePopover = false
                    let iso = ISO8601DateFormatter().string(from: customSnoozeDate)
                    Task { await store.performThreadAction("snooze", untilISO: iso) }
                }
                .buttonStyle(MailPrimaryButtonStyle(size: .compact))
            }
            .padding(.top, 4)
        }
        .padding(14)
        .frame(width: 244)
        .background(MailTheme.elevatedSurface)
    }

    private func waitReplyPopoverContent(_ th: MailThreadMeta) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("等待对方回复")
                .font(.system(size: 12.5, weight: .semibold))
                .foregroundStyle(MailTheme.inkPrimary)
                .padding(.bottom, 2)

            ForEach([1, 3, 7, 14], id: \.self) { days in
                Button {
                    showWaitPopover = false
                    Task { await store.performThreadAction("wait_reply", days: days) }
                } label: {
                    HStack {
                        Text("\(days) 天未回提醒")
                        Spacer()
                    }
                }
                .buttonStyle(MailGhostButtonStyle())
            }
            if th.waitingReplySince != nil {
                MailHairline().padding(.vertical, 4)
                Button("取消追踪") {
                    showWaitPopover = false
                    Task { await store.performThreadAction("clear_wait") }
                }
                .buttonStyle(MailGhostButtonStyle(destructive: true, compact: true))
            }
        }
        .padding(14)
        .frame(width: 210)
        .background(MailTheme.elevatedSurface)
    }

    /// 轻盈贴底悬浮胶囊：未展开时不吃掉阅读区整条高度
    private func floatingQuickReplyCapsule(detail: MailThreadDetail, target: MailMessage) -> some View {
        HStack(spacing: 6) {
            Button {
                withAnimation(.easeOut(duration: 0.16)) { quickReplyExpanded = true }
                quickReplyFocused = true
            } label: {
                HStack(spacing: 7) {
                    Image(systemName: "arrowshape.turn.up.left")
                        .font(.system(size: 11.5))
                        .foregroundStyle(MailTheme.inkSecondary)
                    Text(quickReplyBody.isEmpty ? "快捷回复 \(target.fromName)…" : "继续编辑回复草稿…")
                        .font(.system(size: 12.5))
                        .foregroundStyle(quickReplyBody.isEmpty ? MailTheme.inkSecondary : MailTheme.inkPrimary)
                        .lineLimit(1)
                }
                .padding(.leading, 14)
                .padding(.trailing, 8)
                .padding(.vertical, 8)
                .contentShape(Capsule())
            }
            .buttonStyle(.plain)

            MailHairline(axis: .vertical)
                .frame(height: 14)

            Button {
                store.openReply(to: target, all: false, account: detail.thread.account)
            } label: {
                Image(systemName: "arrow.up.left.and.arrow.down.right")
                    .font(.system(size: 10.5))
            }
            .buttonStyle(MailIconActionButtonStyle(diameter: 24))
            .padding(.trailing, 6)
            .help("在独立窗口回复 (⌘R)")
        }
        .background(.ultraThinMaterial, in: Capsule(style: .continuous))
        .background(MailTheme.floatingGlass, in: Capsule(style: .continuous))
        .overlay(
            Capsule(style: .continuous)
                .strokeBorder(MailTheme.hairline, lineWidth: 0.5)
        )
        .shadow(color: .black.opacity(0.11), radius: 12, y: 4)
    }

    private func expandedQuickReplyComposer(detail: MailThreadDetail, target: MailMessage) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("回复 \(target.fromName)")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(MailTheme.inkSecondary)
                Spacer()
                Button("独立窗口") {
                    let sig = store.signature(for: detail.thread.account)
                    var seed = MailComposeDraftSeed.reply(to: target, all: false, selfAccount: detail.thread.account, signature: sig)
                    let typed = quickReplyBody.trimmingCharacters(in: .whitespacesAndNewlines)
                    if !typed.isEmpty {
                        seed.body = typed + (seed.body.isEmpty ? "" : "\n" + seed.body)
                    }
                    store.quickReplyDraftsByThread.removeValue(forKey: activeQuickReplyThreadID)
                    quickReplyExpanded = false
                    quickReplyBody = ""
                    store.openComposer(seed)
                }
                .buttonStyle(MailGhostButtonStyle(compact: true))

                Button("收起") {
                    withAnimation(.easeOut(duration: 0.14)) { quickReplyExpanded = false }
                }
                .buttonStyle(MailGhostButtonStyle(compact: true))
            }

            TextEditor(text: $quickReplyBody)
                .font(.system(size: 13.5))
                .foregroundStyle(MailTheme.inkPrimary)
                .scrollContentBackground(.hidden)
                .frame(minHeight: 74, maxHeight: 150)
                .padding(.vertical, 2)
                .focused($quickReplyFocused)

            HStack {
                Text("10 秒可撤回 · ⌘↩ 发送 · 切信自动留稿")
                    .font(.system(size: 11))
                    .foregroundStyle(MailTheme.inkMuted)
                Spacer()
                Button(quickReplySending ? "提交中…" : "发送") {
                    Task { await sendQuickReply(detail: detail, target: target) }
                }
                .buttonStyle(MailPrimaryButtonStyle(size: .compact))
                .keyboardShortcut(.return, modifiers: .command)
                .disabled(quickReplySending || quickReplyBody.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .padding(.horizontal, 28)
        .padding(.vertical, 12)
        .background(MailTheme.elevatedSurface)
    }

    private func sendQuickReply(detail: MailThreadDetail, target: MailMessage) async {
        let trimmed = quickReplyBody.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        let sig = store.signature(for: detail.thread.account)
        let finalBody: String
        if !sig.isEmpty && !trimmed.contains("--\n\(sig)") {
            finalBody = "\(trimmed)\n\n--\n\(sig)"
        } else {
            finalBody = trimmed
        }
        quickReplySending = true
        defer { quickReplySending = false }
        do {
            let toAddr = target.replyTo.isEmpty ? (target.fromAddr.isEmpty ? target.from : target.fromAddr) : target.replyTo
            let item = try await store.api.composeAndSend(
                outboxID: nil,
                account: detail.thread.account,
                to: toAddr,
                cc: "",
                bcc: "",
                subject: MailComposeHelper.prefixedSubject(target.subject, prefix: "Re: "),
                body: finalBody,
                replyTo: target.id,
                attachments: [],
                undoSeconds: 10
            )
            store.quickReplyDraftsByThread.removeValue(forKey: activeQuickReplyThreadID)
            quickReplyBody = ""
            quickReplyExpanded = false
            store.enqueueUndoSend(item: item)
        } catch {
            store.showToast(error.localizedDescription, isError: true)
        }
    }

    private func iconForMime(_ mime: String, name: String) -> String {
        let lower = (mime + " " + name).lowercased()
        if lower.contains("pdf") { return "doc.richtext" }
        if lower.contains("image") || lower.hasSuffix(".png") || lower.hasSuffix(".jpg") || lower.hasSuffix(".jpeg") { return "photo" }
        if lower.contains("zip") || lower.contains("tar") || lower.contains("gz") { return "doc.zipper" }
        if lower.contains("calendar") || lower.hasSuffix(".ics") { return "calendar" }
        return "doc"
    }

    private func handleLinkClick(_ url: URL, senderDomain: String) {
        if url.scheme?.lowercased() == "mailto" {
            store.handleDeepLink(url)
            return
        }
        if MailExternalLinkPolicy.needsConfirmation(url: url, senderDomain: senderDomain, trustedHosts: store.trustedLinkHosts) {
            pendingExternalURL = url
        } else {
            NSWorkspace.shared.open(url)
        }
    }
}

// MARK: - Subcomponents (全面去灰盒)

private struct PhishingBannerView: View {
    let security: MailSecurityReport
    @State private var showAuthDetail = false

    var body: some View {
        let tint: Color = security.isDanger ? MailTheme.danger : MailTheme.warning
        VStack(alignment: .leading, spacing: 5) {
            HStack(spacing: 6) {
                Image(systemName: security.isDanger ? "exclamationmark.octagon.fill" : "exclamationmark.triangle.fill")
                    .font(.system(size: 12))
                    .foregroundStyle(tint)
                Text(security.title)
                    .font(.system(size: 12.5, weight: .semibold))
                    .foregroundStyle(tint)
                Spacer()
                Button(showAuthDetail ? "收起" : "验真详情") { showAuthDetail.toggle() }
                    .buttonStyle(MailGhostButtonStyle(compact: true))
            }
            if !security.detail.isEmpty {
                Text(security.detail)
                    .font(.system(size: 12))
                    .foregroundStyle(MailTheme.inkSecondary)
            }
            if showAuthDetail {
                Text("SPF: \(security.spf) · DKIM: \(security.dkim) · DMARC: \(security.dmarc)")
                    .font(.system(size: 11).monospaced())
                    .foregroundStyle(MailTheme.inkMuted)
            }
        }
        .padding(.leading, 12)
        .padding(.vertical, 6)
        .overlay(alignment: .leading) {
            Rectangle().fill(tint).frame(width: 2.5)
        }
    }
}

private struct ICSInviteCardView: View {
    let invite: MailICSInvite
    let onRespond: (String) async -> MailICSRSVPResponse?

    @State private var busy = false
    @State private var statusNote: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline) {
                HStack(spacing: 6) {
                    Image(systemName: "calendar")
                        .font(.system(size: 12))
                        .foregroundStyle(MailTheme.inkSecondary)
                    Text(invite.title)
                        .font(.system(size: 13.5, weight: .semibold))
                        .foregroundStyle(MailTheme.inkPrimary)
                }
                Spacer()
                let hasConflict = !invite.conflicts.isEmpty
                Text(statusNote ?? (hasConflict ? "与 \(invite.conflicts.count) 项日程冲突" : "该时段空闲"))
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundStyle(hasConflict ? MailTheme.warning : MailTheme.inkMuted)
            }

            Text(MailDateFormatter.icsRange(start: invite.startAt, end: invite.endAt) + (invite.rrule.isEmpty ? "" : " · 周期会议"))
                .font(.system(size: 12).monospacedDigit())
                .foregroundStyle(MailTheme.inkSecondary)

            if !invite.location.isEmpty {
                Text("地点：\(invite.location)")
                    .font(.system(size: 12))
                    .foregroundStyle(MailTheme.inkMuted)
            }

            HStack(spacing: 8) {
                Button("接受并入日历") { respond("accept", label: "已接受") }
                    .buttonStyle(MailPrimaryButtonStyle(size: .compact))
                    .disabled(busy)
                Button("暂定") { respond("tentative", label: "已暂定") }
                    .buttonStyle(MailCapsuleButtonStyle(size: .compact))
                    .disabled(busy)
                Button("谢绝") { respond("decline", label: "已谢绝") }
                    .buttonStyle(MailGhostButtonStyle(compact: true))
                    .disabled(busy)
                if !invite.meetingLink.isEmpty, let url = URL(string: invite.meetingLink) {
                    Spacer()
                    Button("线上会议 ↗") { NSWorkspace.shared.open(url) }
                        .buttonStyle(MailGhostButtonStyle(compact: true))
                }
            }
            .padding(.top, 2)
        }
        .padding(.leading, 12)
        .padding(.vertical, 8)
        .overlay(alignment: .leading) {
            Rectangle().fill(MailTheme.hairline).frame(width: 2)
        }
    }

    private func respond(_ status: String, label: String) {
        busy = true
        Task {
            defer { busy = false }
            if let res = await onRespond(status) {
                statusNote = (!res.calendarUpdated && !res.calendarNote.isEmpty) ? res.calendarNote : label
            }
        }
    }
}

private struct PlainBodyView: View {
    let text: String
    let fontScale: Double
    let translationMap: [String: String]?
    let mode: MailTranslationMode
    var highlightQuery: String = ""
    var onMatchCountChanged: ((Int) -> Void)? = nil
    @State private var showQuoted = false

    var body: some View {
        let lines = text.replacingOccurrences(of: "\r\n", with: "\n").components(separatedBy: "\n")
        let splitIndex = findQuoteSplit(lines)
        let mainLines = splitIndex > 0 ? Array(lines.prefix(splitIndex)) : lines
        let quotedLines = splitIndex > 0 ? Array(lines.dropFirst(splitIndex)) : []

        VStack(alignment: .leading, spacing: 4) {
            renderLines(mainLines)
            if !quotedLines.isEmpty {
                Button(showQuoted ? "收起引用" : "··· 展开引用（\(quotedLines.count) 行）") {
                    showQuoted.toggle()
                }
                .buttonStyle(MailCapsuleButtonStyle(size: .mini))
                .padding(.top, 6)

                if showQuoted {
                    renderLines(quotedLines)
                        .padding(.leading, 10)
                        .overlay(alignment: .leading) {
                            Rectangle().fill(MailTheme.hairline).frame(width: 2)
                        }
                        .opacity(0.8)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.vertical, 4)
        .onChange(of: highlightQuery) { _, q in
            notifyMatchCount(for: q)
        }
        .onAppear {
            if !highlightQuery.isEmpty { notifyMatchCount(for: highlightQuery) }
        }
    }

    private func notifyMatchCount(for query: String) {
        let needle = query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !needle.isEmpty else {
            onMatchCountChanged?(0)
            return
        }
        let hay = text.lowercased()
        var count = 0
        var range = hay.startIndex..<hay.endIndex
        while let hit = hay.range(of: needle, range: range) {
            count += 1
            range = hit.upperBound..<hay.endIndex
        }
        onMatchCountChanged?(count)
    }

    private func highlightedAttributed(_ line: String) -> AttributedString {
        var attr = AttributedString(line.isEmpty ? " " : line)
        let needle = highlightQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !needle.isEmpty else { return attr }
        var searchRange = attr.startIndex..<attr.endIndex
        while let found = attr[searchRange].range(of: needle, options: [.caseInsensitive]) {
            attr[found].backgroundColor = MailTheme.subtleAccent.opacity(0.38)
            searchRange = found.upperBound..<attr.endIndex
        }
        return attr
    }

    private func renderLines(_ arr: [String]) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            ForEach(Array(arr.enumerated()), id: \.offset) { _, line in
                let norm = line.replacingOccurrences(of: "\\s+", with: " ", options: .regularExpression).trimmingCharacters(in: .whitespaces)
                let tr = (mode != .original && !norm.isEmpty) ? translationMap?[norm] : nil
                if let tr, tr != norm, mode == .translated {
                    Text(highlightedAttributed(tr))
                        .font(.system(size: 14 * fontScale))
                        .foregroundStyle(MailTheme.inkPrimary)
                        .textSelection(.enabled)
                } else {
                    Text(highlightedAttributed(line))
                        .font(.system(size: 14 * fontScale))
                        .foregroundStyle(MailTheme.inkPrimary)
                        .textSelection(.enabled)
                    if let tr, tr != norm, mode == .bilingual {
                        Text(tr)
                            .font(.system(size: 13 * fontScale))
                            .foregroundStyle(MailTheme.inkSecondary)
                            .padding(.leading, 8)
                            .overlay(alignment: .leading) {
                                Rectangle().fill(MailTheme.subtleAccent.opacity(0.45)).frame(width: 2)
                            }
                            .textSelection(.enabled)
                    }
                }
            }
        }
    }

    private func findQuoteSplit(_ lines: [String]) -> Int {
        for i in 1..<lines.count {
            let ln = lines[i].trimmingCharacters(in: .whitespaces)
            if ln.isEmpty { continue }
            if ln.hasPrefix("-----Original Message") || ln.hasPrefix("---------- 转发") || ln.hasPrefix("-----原始邮件") || ln.hasPrefix("差出人:") || ln.hasPrefix("差出人：") {
                return i
            }
            if ln.hasPrefix(">") && i + 1 < lines.count && lines[i + 1].trimmingCharacters(in: .whitespaces).hasPrefix(">") {
                return i
            }
        }
        return -1
    }
}

final class AttachmentQuickLookCoordinator: NSObject, QLPreviewPanelDataSource {
    private var previewURL: URL?

    func present(url: URL) {
        self.previewURL = url
        guard let panel = QLPreviewPanel.shared() else { return }
        panel.dataSource = self
        panel.reloadData()
        panel.makeKeyAndOrderFront(nil)
    }

    func numberOfPreviewItems(in panel: QLPreviewPanel!) -> Int {
        previewURL == nil ? 0 : 1
    }

    func previewPanel(_ panel: QLPreviewPanel!, previewItemAt index: Int) -> (any QLPreviewItem)! {
        previewURL as NSURL?
    }
}

struct FlowLayout: Layout {
    var spacing: CGFloat = 8

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let maxW = proposal.width ?? .infinity
        var x: CGFloat = 0
        var y: CGFloat = 0
        var rowH: CGFloat = 0
        for view in subviews {
            let sz = view.sizeThatFits(.unspecified)
            if x + sz.width > maxW && x > 0 {
                x = 0
                y += rowH + spacing
                rowH = 0
            }
            rowH = max(rowH, sz.height)
            x += sz.width + spacing
        }
        return CGSize(width: min(maxW, x), height: y + rowH)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var x = bounds.minX
        var y = bounds.minY
        var rowH: CGFloat = 0
        for view in subviews {
            let sz = view.sizeThatFits(.unspecified)
            if x + sz.width > bounds.maxX && x > bounds.minX {
                x = bounds.minX
                y += rowH + spacing
                rowH = 0
            }
            view.place(at: CGPoint(x: x, y: y), proposal: ProposedViewSize(sz))
            rowH = max(rowH, sz.height)
            x += sz.width + spacing
        }
    }
}
