import SafariServices
import SwiftUI
import WebKit

/// 邮箱（升格为一级底栏，同时兼容推入打开：悬浮顶底栏适配、内联玻璃搜索、多账号切换、左滑归档/删除、右滑标未读、写信回信）。
struct MailSpaceView: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var embeddedInTab: Bool = false
    @Binding var composeTrigger: Bool

    init(embeddedInTab: Bool = false, composeTrigger: Binding<Bool> = .constant(false)) {
        self.embeddedInTab = embeddedInTab
        _composeTrigger = composeTrigger
    }

    private struct FilterTab: Identifiable, Hashable {
        let key: String
        let title: String
        var id: String { key }
    }

    private static let filters: [FilterTab] = [
        FilterTab(key: "useful", title: "有用"),
        FilterTab(key: "important", title: "重要"),
        FilterTab(key: "direct", title: "单独给我"),
        FilterTab(key: "all", title: "全部"),
    ]

    @State private var selectedFilter = filters[0]
    @State private var searchInput = ""
    @State private var selectedMessage: MailboxMessageSummary?
    @State private var composingNew = false

    var body: some View {
        Group {
            if !life.owner {
                VStack(spacing: 12) {
                    Spacer()
                    Text("解锁后查看收件箱、处理来信与写信。").hkFont(15).foregroundStyle(palette.inkMuted)
                    SpaceActionPill(label: "解锁箱庭", style: .primary) {
                        Task { await life.loginWithPasskey() }
                    }
                    Spacer()
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollViewReader { proxy in
                List {
                    // 顶部标题 / 搜索胶囊 / 筛选分段（跟随列表自然滚动，让位顶栏悬浮头像）
                    Section {
                        VStack(alignment: .leading, spacing: 12) {
                            Color.clear.frame(height: 0).id("mail-top")
                            if embeddedInTab {
                                if let accts = life.mailbox?.accounts, accts.count > 1 {
                                    Menu {
                                        Button("全部邮箱（聚合）") {
                                            Task { await life.loadMailbox(filter: selectedFilter.key, account: "") }
                                        }
                                        Divider()
                                        ForEach(accts) { acct in
                                            Button(acct.email) {
                                                Task { await life.loadMailbox(filter: "all", account: acct.email) }
                                            }
                                        }
                                    } label: {
                                        HStack(spacing: 4) {
                                            Text(life.mailAccount.isEmpty ? "全部邮箱" : life.mailAccount)
                                                .hkFont(13, .medium)
                                            Image(systemName: "chevron.down")
                                                .font(.system(size: 10, weight: .semibold))
                                        }
                                        .foregroundStyle(palette.inkSecondary)
                                        .padding(.horizontal, 11)
                                        .padding(.vertical, 6)
                                        .background(palette.surface, in: Capsule())
                                        .overlay(Capsule().strokeBorder(palette.divider, lineWidth: 0.7))
                                    }
                                }

                                // 极简内联搜索胶囊
                                HStack(spacing: 8) {
                                    Image(systemName: "magnifyingglass")
                                        .font(.system(size: 14, weight: .medium))
                                        .foregroundStyle(palette.inkMuted)
                                    TextField("搜发件人、主题或关键词", text: $searchInput)
                                        .hkFont(14.5)
                                        .foregroundStyle(palette.inkPrimary)
                                        .submitLabel(.search)
                                        .onSubmit {
                                            Task { await life.loadMailbox(filter: selectedFilter.key, query: searchInput) }
                                        }
                                        .task(id: searchInput) {
                                            let q = searchInput.trimmingCharacters(in: .whitespacesAndNewlines)
                                            try? await Task.sleep(for: .milliseconds(220))
                                            guard !Task.isCancelled else { return }
                                            await life.loadMailbox(filter: selectedFilter.key, query: q)
                                        }
                                    if !searchInput.isEmpty {
                                        Button {
                                            searchInput = ""
                                            Task { await life.loadMailbox(filter: selectedFilter.key, query: "") }
                                        } label: {
                                            Image(systemName: "xmark.circle.fill")
                                                .font(.system(size: 14))
                                                .foregroundStyle(palette.inkMuted)
                                                .frame(width: 44, height: 44)
                                                .contentShape(Rectangle())
                                        }
                                        .buttonStyle(.plain)
                                        .padding(.trailing, -12)
                                        .accessibilityLabel("清除搜索")
                                    }
                                }
                                .padding(.horizontal, 14)
                                .frame(height: 40)
                                .background(palette.surface, in: Capsule())
                                .overlay(Capsule().strokeBorder(palette.divider, lineWidth: 0.75))
                            }

                            if life.mailAccount.isEmpty {
                                SpaceSegmentedControl(items: Self.filters, selection: $selectedFilter) { $0.title }
                                    .onChange(of: selectedFilter) { _, next in
                                        Task { await life.loadMailbox(filter: next.key) }
                                    }
                            }
                        }
                        .padding(.top, embeddedInTab ? 8 : 4)
                        .padding(.bottom, 4)
                        .listRowBackground(Color.clear)
                        .listRowSeparator(.hidden)
                        .listRowInsets(EdgeInsets(top: 0, leading: 18, bottom: 4, trailing: 18))
                    }

                    if life.mailbox?.needsReauth == true {
                        Text("部分邮箱授权已过期，请在电脑端重新连接以同步最新邮件。")
                            .hkFont(13, .medium)
                            .foregroundStyle(palette.coral)
                            .listRowBackground(Color.clear)
                            .listRowSeparator(.hidden)
                    }

                    if let err = life.spaceErrors[.mail] {
                        SpaceStatusBanner(message: err) {
                            Task { await life.loadMailbox(filter: selectedFilter.key, fresh: true) }
                        }
                        .listRowBackground(Color.clear)
                        .listRowSeparator(.hidden)
                    }

                    if searchInput.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty, !life.actionableDrafts.isEmpty {
                        Section {
                            SpaceSectionTitle(title: "待发草稿", count: life.actionableDrafts.count)
                                .listRowBackground(Color.clear)
                                .listRowSeparator(.hidden)
                                .listRowInsets(EdgeInsets(top: 8, leading: 20, bottom: 2, trailing: 20))
                            ForEach(Array(life.actionableDrafts.enumerated()), id: \.element.id) { idx, draft in
                                OutboxDraftRow(draft: draft, highlightPrimary: idx == 0, showKicker: false)
                                    .padding(.vertical, 6)
                                    .listRowBackground(Color.clear)
                                    .listRowInsets(EdgeInsets(top: 4, leading: 20, bottom: 8, trailing: 20))
                            }
                        }
                    }

                    Section {
                        SpaceSectionTitle(title: "收件箱", count: life.mailbox?.messages.count, trailing: "左滑归档 · 右滑切换已读")
                            .listRowBackground(Color.clear)
                            .listRowSeparator(.hidden)
                            .listRowInsets(EdgeInsets(top: 10, leading: 20, bottom: 2, trailing: 20))

                        if life.spaceLoading.contains(.mail) && life.mailbox == nil {
                            ProgressView()
                                .tint(palette.inkMuted)
                                .frame(maxWidth: .infinity, minHeight: 140)
                                .listRowBackground(Color.clear)
                                .listRowSeparator(.hidden)
                        } else if let msgs = life.mailbox?.messages, !msgs.isEmpty {
                            ForEach(msgs) { msg in
                                mailRow(msg)
                                    .listRowBackground(Color.clear)
                                    .listRowInsets(EdgeInsets(top: 10, leading: 20, bottom: 10, trailing: 20))
                                    .swipeActions(edge: .trailing, allowsFullSwipe: true) {
                                        Button("归档") {
                                            Task { await life.mailboxChange(id: msg.id, account: msg.account, action: "archive") }
                                        }
                                        .tint(palette.mint)
                                        Button("删除", role: .destructive) {
                                            Task { await life.mailboxChange(id: msg.id, account: msg.account, action: "trash") }
                                        }
                                    }
                                    .swipeActions(edge: .leading, allowsFullSwipe: true) {
                                        Button(msg.unread ? "标已读" : "标未读") {
                                            Task {
                                                await life.mailboxChange(
                                                    id: msg.id,
                                                    account: msg.account,
                                                    action: msg.unread ? "read" : "unread"
                                                )
                                            }
                                        }
                                        .tint(Color(red: 0.24, green: 0.45, blue: 0.78))
                                    }
                            }
                            if let nextPage = life.mailbox?.nextPage, !nextPage.isEmpty {
                                Button {
                                    Task { await life.loadMailbox(filter: selectedFilter.key, appendPage: nextPage) }
                                } label: {
                                    Text("加载更多邮件")
                                        .hkFont(13.5, .medium)
                                        .foregroundStyle(palette.inkSecondary)
                                        .spaceTextHalo()
                                        .frame(maxWidth: .infinity, minHeight: 44)
                                        .contentShape(Rectangle())
                                }
                                .buttonStyle(.plain)
                                .listRowBackground(Color.clear)
                                .listRowSeparator(.hidden)
                            }
                        } else {
                            let hasQuery = !searchInput.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || !life.mailQuery.isEmpty
                            VStack(alignment: .leading, spacing: 10) {
                                Text(hasQuery ? "没找到匹配的邮件。" : "这一栏里现在没有邮件。")
                                    .hkFont(14.5)
                                    .foregroundStyle(palette.inkMuted)
                                    .spaceTextHalo()
                                if hasQuery {
                                    SpaceActionPill(label: "清除搜索", style: .secondary) {
                                        searchInput = ""
                                        Task { await life.loadMailbox(filter: selectedFilter.key, query: "") }
                                    }
                                }
                            }
                            .padding(.vertical, 12)
                            .listRowBackground(Color.clear)
                            .listRowSeparator(.hidden)
                        }
                    }
                }
                .listStyle(.plain)
                .scrollContentBackground(.hidden)
                .scrollDismissesKeyboard(.interactively)
                .hkScrollEdgeSoft(.vertical)
                .hkTabBarScrollFade(embeddedInTab)
                .refreshable {
                    await life.loadMailbox(filter: selectedFilter.key, fresh: true)
                }
                .onChange(of: life.tabReselectTick) { _, _ in
                    guard embeddedInTab else { return }
                    withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) {
                        proxy.scrollTo("mail-top", anchor: .top)
                    }
                }
                }
            }
        }
        .background {
            if embeddedInTab {
                MusePageBackdrop()
            } else {
                palette.canvas.ignoresSafeArea()
            }
        }
        .onChange(of: composeTrigger) { _, fire in
            if fire {
                composeTrigger = false
                composingNew = true
            }
        }
        .onChange(of: searchInput) { _, next in
            if next.isEmpty && !life.mailQuery.isEmpty {
                Task { await life.loadMailbox(filter: selectedFilter.key, query: "") }
            }
        }
        .task(id: life.owner) {
            guard life.owner else { return }
            if let match = Self.filters.first(where: { $0.key == life.mailFilter }) {
                selectedFilter = match
            }
            await life.loadSpace(.mail)
        }
        .sheet(item: $selectedMessage) { msg in
            MailDetailSheet(summary: msg)
                .environment(life)
                .environment(\.hkPalette, palette)
        }
        .sheet(isPresented: $composingNew) {
            MailComposeSheet(replyTo: nil, initialTo: "", initialSubject: "", account: life.mailAccount.isEmpty ? nil : life.mailAccount)
                .environment(life)
                .environment(\.hkPalette, palette)
        }
    }

    private func mailRow(_ msg: MailboxMessageSummary) -> some View {
        Button {
            selectedMessage = msg
        } label: {
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 6) {
                    Text(msg.senderName)
                        .hkFont(14.5, msg.unread ? .bold : .medium)
                        .foregroundStyle(palette.inkPrimary)
                        .lineLimit(1)
                    Spacer(minLength: 6)
                    if !msg.date.isEmpty {
                        Text(String(msg.date.prefix(10)))
                            .hkFont(11.5, .regular, mono: true)
                            .foregroundStyle(palette.inkMuted)
                    }
                }
                Text(msg.subject)
                    .hkFont(15, msg.unread ? .semibold : .regular)
                    .foregroundStyle(msg.unread ? palette.inkPrimary : palette.inkSecondary)
                    .lineLimit(1)
                if !msg.snippet.isEmpty {
                    Text(msg.snippet)
                        .hkFont(13)
                        .foregroundStyle(palette.inkMuted)
                        .lineLimit(2)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .spaceTextHalo()
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}

/// 读信详情：优先安全沙盒渲染 HTML 正文 + 工具栏支持归档/删除/直接回信/让虹夏拟回信。
private struct MailDetailSheet: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.dismiss) private var dismiss
    let summary: MailboxMessageSummary

    @State private var detail: MailboxMessageDetail?
    @State private var loading = true
    @State private var errText: String?
    @State private var htmlHeight: CGFloat = 260
    @State private var showingReply = false
    @State private var safariURL: URL?
    @State private var allowRemoteImages = false

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    Text(detail?.subject ?? summary.subject)
                        .hkFont(20, .bold)
                        .foregroundStyle(palette.inkPrimary)

                    VStack(alignment: .leading, spacing: 4) {
                        Text("发件人：\(detail?.from ?? summary.from)")
                            .hkFont(13.5)
                            .foregroundStyle(palette.inkSecondary)
                        if let to = detail?.to, !to.isEmpty {
                            Text("收件人：\(to)")
                                .hkFont(12.5)
                                .foregroundStyle(palette.inkMuted)
                        }
                        if let date = detail?.date ?? (summary.date.isEmpty ? nil : summary.date) {
                            Text(date)
                                .hkFont(12, .regular, mono: true)
                                .foregroundStyle(palette.inkMuted)
                        }
                    }

                    HStack(spacing: 8) {
                        SpaceActionPill(label: "直接回信", style: .recommended) { showingReply = true }
                        SpaceActionPill(label: "归档", style: .secondary) {
                            Task {
                                if await life.mailboxChange(id: summary.id, account: summary.account, action: "archive") {
                                    dismiss()
                                } else {
                                    errText = life.spaceErrors[.mail]
                                }
                            }
                        }
                        SpaceQuietButton(label: "删除", tone: palette.coral) {
                            Task {
                                if await life.mailboxChange(id: summary.id, account: summary.account, action: "trash") {
                                    dismiss()
                                } else {
                                    errText = life.spaceErrors[.mail]
                                }
                            }
                        }
                    }

                    SpaceThinRule()

                    if loading {
                        ProgressView().tint(palette.inkMuted).frame(maxWidth: .infinity, minHeight: 120)
                    } else if let errText {
                        Text(errText).hkFont(14).foregroundStyle(palette.coral)
                    } else if let html = detail?.html, !html.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                        if !allowRemoteImages && (html.localizedCaseInsensitiveContains("http://") || html.localizedCaseInsensitiveContains("https://")) {
                            HStack(spacing: 10) {
                                Text("已默认拦截远程图片以防追踪")
                                    .hkFont(12.5)
                                    .foregroundStyle(palette.inkMuted)
                                Spacer()
                                SpaceQuietButton(label: "显示图片") {
                                    allowRemoteImages = true
                                }
                            }
                        }
                        MailSafeHTMLView(
                            html: html,
                            isDark: !palette.isLight,
                            allowRemoteImages: allowRemoteImages,
                            contentHeight: $htmlHeight,
                            onOpenLink: { url in safariURL = url }
                        )
                        .frame(height: max(220, htmlHeight))
                    } else if let bodyText = detail?.text, !bodyText.isEmpty {
                        Text(bodyText)
                            .hkFont(15)
                            .lineSpacing(4)
                            .foregroundStyle(palette.inkPrimary)
                            .textSelection(.enabled)
                    } else {
                        Text(summary.snippet.isEmpty ? "这封信没有可读正文。" : summary.snippet)
                            .hkFont(15)
                            .foregroundStyle(palette.inkSecondary)
                    }
                }
                .padding(20)
            }
            .background(palette.canvas.ignoresSafeArea())
            .navigationTitle("读信")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button("让虹夏拟稿") {
                        let subj = detail?.subject ?? summary.subject
                        let sender = summary.senderName
                        dismiss()
                        Task {
                            await life.askAboutSpace(.mail, object: summary.id, label: "邮件 · \(subj)", prefill: "帮我给 \(sender) 这封「\(subj)」拟一封回信草稿")
                        }
                    }
                    .hkFont(13.5, .medium)
                    .foregroundStyle(palette.inkSecondary)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("关闭") { dismiss() }
                }
            }
            .sheet(isPresented: $showingReply) {
                let rawFrom = detail?.from ?? summary.from
                let subj = detail?.subject ?? summary.subject
                let reSubj = subj.lowercased().hasPrefix("re:") ? subj : "Re: \(subj)"
                MailComposeSheet(replyTo: summary.id, initialTo: rawFrom, initialSubject: reSubj, account: summary.account)
                    .environment(life)
                    .environment(\.hkPalette, palette)
            }
            .sheet(isPresented: Binding(get: { safariURL != nil }, set: { if !$0 { safariURL = nil } })) {
                if let url = safariURL {
                    SafariPreviewView(url: url).ignoresSafeArea()
                }
            }
        }
        .preferredColorScheme(palette.preferredColorScheme)
        .tint(palette.accent)
        .task {
            loading = true
            do {
                detail = try await life.fetchMailDetail(id: summary.id, account: summary.account)
                errText = nil
                if summary.unread {
                    await life.mailboxChange(id: summary.id, account: summary.account, action: "read")
                }
            } catch {
                errText = error.localizedDescription
            }
            loading = false
        }
    }
}

/// 沙盒 HTML 邮件渲染器：禁用脚本、适配深浅文字、KVO 实时完整撑高（无 4800pt 硬截断），点击外链交 Safari 打开。
private struct MailSafeHTMLView: UIViewRepresentable {
    let html: String
    let isDark: Bool
    let allowRemoteImages: Bool
    @Binding var contentHeight: CGFloat
    var onOpenLink: (URL) -> Void

    func makeCoordinator() -> Coordinator { Coordinator(parent: self) }

    func makeUIView(context: Context) -> WKWebView {
        let cfg = WKWebViewConfiguration()
        cfg.websiteDataStore = .nonPersistent()
        cfg.defaultWebpagePreferences.allowsContentJavaScript = false
        let web = WKWebView(frame: .zero, configuration: cfg)
        web.isOpaque = false
        web.backgroundColor = .clear
        web.scrollView.isScrollEnabled = false
        web.navigationDelegate = context.coordinator
        context.coordinator.bindContentSize(of: web)
        load(in: web, coordinator: context.coordinator)
        return web
    }

    func updateUIView(_ uiView: WKWebView, context: Context) {
        context.coordinator.parent = self
        if context.coordinator.loadedHTML != html
            || context.coordinator.loadedIsDark != isDark
            || context.coordinator.loadedAllowRemote != allowRemoteImages {
            load(in: uiView, coordinator: context.coordinator)
        }
    }

    private func load(in web: WKWebView, coordinator: Coordinator) {
        coordinator.loadedHTML = html
        coordinator.loadedIsDark = isDark
        coordinator.loadedAllowRemote = allowRemoteImages
        let textHex = isDark ? "#FFFDF8" : "#1C1B19"
        let linkHex = isDark ? "#FFCC78" : "#9E5406"
        let scheme = isDark ? "dark" : "light"
        let imgSrc = allowRemoteImages ? "https: http: data:" : "data:"
        let wrapped = """
        <!doctype html><html><head>
        <meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1">
        <meta name="color-scheme" content="\(scheme)">
        <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src \(imgSrc); font-src data:;">
        <style>
          :root{color-scheme:\(scheme);}
          body{margin:0;padding:0;background:transparent;color:\(textHex);font:15px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;overflow-wrap:anywhere;}
          a{color:\(linkHex);}
          img{max-width:100%;height:auto;border-radius:8px;}
          table{max-width:100%!important;width:auto!important;}
          pre,code{white-space:pre-wrap;word-break:break-word;}
        </style></head><body>\(html)</body></html>
        """
        web.loadHTMLString(wrapped, baseURL: nil)
    }

    final class Coordinator: NSObject, WKNavigationDelegate {
        var parent: MailSafeHTMLView
        var loadedHTML = ""
        var loadedIsDark: Bool?
        var loadedAllowRemote: Bool?
        private var sizeObservation: NSKeyValueObservation?

        init(parent: MailSafeHTMLView) { self.parent = parent }

        func bindContentSize(of webView: WKWebView) {
            sizeObservation = webView.scrollView.observe(\.contentSize, options: [.new]) { [weak self] scrollView, _ in
                let h = scrollView.contentSize.height
                guard h > 40 else { return }
                DispatchQueue.main.async {
                    guard let self else { return }
                    let next = ceil(h) + 16
                    if abs(self.parent.contentHeight - next) > 1 {
                        self.parent.contentHeight = next
                    }
                }
            }
        }

        func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
            let h = webView.scrollView.contentSize.height
            if h > 40 {
                let next = ceil(h) + 16
                if abs(parent.contentHeight - next) > 1 {
                    parent.contentHeight = next
                }
            }
        }

        func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction) async -> WKNavigationActionPolicy {
            if navigationAction.navigationType == .linkActivated, let url = navigationAction.request.url {
                await MainActor.run { parent.onOpenLink(url) }
                return .cancel
            }
            return navigationAction.navigationType == .other ? .allow : .cancel
        }
    }
}

/// 原生写新邮件 / 直接回信表单。
private struct MailComposeSheet: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.dismiss) private var dismiss

    let replyTo: String?
    let account: String?
    @State private var toText: String
    @State private var subject: String
    @State private var bodyText = ""
    @State private var confirming = false
    @State private var sending = false
    @State private var errText: String?

    init(replyTo: String?, initialTo: String, initialSubject: String, account: String?) {
        self.replyTo = replyTo
        self.account = account
        _toText = State(initialValue: initialTo)
        _subject = State(initialValue: initialSubject)
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    if let errText {
                        Text(errText).hkFont(13).foregroundStyle(palette.coral)
                    }
                    TextField("收件人（多个用逗号隔开）", text: $toText)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .hkFont(15)
                        .padding(12)
                        .background(palette.surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))

                    TextField("主题", text: $subject)
                        .hkFont(16, .medium)
                        .padding(12)
                        .background(palette.surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))

                    TextEditor(text: $bodyText)
                        .hkFont(15)
                        .scrollContentBackground(.hidden)
                        .frame(minHeight: 220)
                        .padding(10)
                        .background(palette.surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                }
                .padding(18)
            }
            .scrollDismissesKeyboard(.interactively)
            .hkKeyboardDismissToolbar()
            .background(palette.canvas.ignoresSafeArea())
            .navigationTitle(replyTo == nil ? "写新邮件" : "回信")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(sending ? "发送中…" : "发送") { confirming = true }
                        .disabled(sending || toText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || bodyText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
            .confirmationDialog("确认发出这封邮件？", isPresented: $confirming, titleVisibility: .visible) {
                Button("确认发送") { sendNow() }
                Button("取消", role: .cancel) {}
            } message: {
                Text("收件人：\(toText)\n主题：\(subject)")
            }
        }
        .preferredColorScheme(palette.preferredColorScheme)
        .tint(palette.accent)
    }

    private func sendNow() {
        let recipients = toText.split(separator: ",").map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
        sending = true
        errText = nil
        Task {
            do {
                try await life.composeAndSendMail(
                    to: recipients,
                    subject: subject.trimmingCharacters(in: .whitespacesAndNewlines),
                    body: bodyText,
                    replyTo: replyTo,
                    account: account
                )
                dismiss()
            } catch {
                errText = error.localizedDescription
            }
            sending = false
        }
    }
}
