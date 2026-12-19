import AppKit
import SwiftUI
import UniformTypeIdentifiers

struct ComposerWindowView: View {
    @Environment(MailStore.self) private var store
    @Environment(\.dismiss) private var dismiss

    let seed: MailComposeDraftSeed

    @State private var account: String
    @State private var toTokens: [String]
    @State private var ccTokens: [String]
    @State private var bccTokens: [String]
    @State private var toInput = ""
    @State private var ccInput = ""
    @State private var bccInput = ""
    @State private var showCcBcc: Bool
    @State private var subject: String
    @State private var bodyText: String
    @State private var outboxID: Int?
    @State private var attachments: [MailOutboxAttachment]
    @State private var waitReplyDays: Int = 0

    @State private var contactSuggestions: [MailContactSuggestion] = []
    @State private var selectedSuggestionIndex = 0
    @State private var activeContactField: ContactField?
    @State private var draftStatusText = ""
    @State private var isUploadingAttachment = false
    @State private var isSending = false
    @State private var didSend = false
    @State private var didDiscard = false
    @State private var hasEdited = false
    @State private var errorMessage: String?
    @State private var isDropTargeted = false
    @State private var localSaveTask: Task<Void, Never>?
    @State private var autoSaveTask: Task<Void, Never>?
    @State private var contactSearchTask: Task<Void, Never>?
    @State private var keyMonitor: Any?
    @State private var hostWindow: NSWindow?

    // 发件防呆确认弹窗
    @State private var showEmptySubjectAlert = false
    @State private var showMissingAttachmentAlert = false

    @FocusState private var focusedArea: FocusArea?

    private enum ContactField { case to, cc, bcc }
    private enum FocusArea { case to, cc, bcc, subject, body }

    init(seed: MailComposeDraftSeed) {
        self.seed = seed
        _account = State(initialValue: seed.account)
        _toTokens = State(initialValue: MailComposeHelper.splitAddresses(seed.to))
        _ccTokens = State(initialValue: MailComposeHelper.splitAddresses(seed.cc))
        _bccTokens = State(initialValue: MailComposeHelper.splitAddresses(seed.bcc))
        _showCcBcc = State(initialValue: !seed.cc.isEmpty || !seed.bcc.isEmpty)
        _subject = State(initialValue: seed.subject)
        _bodyText = State(initialValue: seed.body)
        _outboxID = State(initialValue: seed.outboxID)
        _attachments = State(initialValue: seed.attachments)
    }

    private var allToList: [String] {
        toTokens + MailComposeHelper.splitAddresses(toInput)
    }

    private var allCcList: [String] {
        ccTokens + MailComposeHelper.splitAddresses(ccInput)
    }

    private var allBccList: [String] {
        bccTokens + MailComposeHelper.splitAddresses(bccInput)
    }

    private var allToString: String { allToList.joined(separator: ", ") }
    private var allCcString: String { allCcList.joined(separator: ", ") }
    private var allBccString: String { allBccList.joined(separator: ", ") }

    private var selectedAccountObj: MailAccount? {
        store.accounts.first(where: { $0.email.lowercased() == account.lowercased() })
    }

    private var hasMeaningfulContent: Bool {
        !allToString.isEmpty
            || !allCcString.isEmpty
            || !allBccString.isEmpty
            || !subject.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            || !bodyText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            || !attachments.isEmpty
    }

    private func buildLocalDraft(syncState: String, lastError: String? = nil) -> MailLocalDraft {
        MailLocalDraft(
            draftKey: seed.draftKey,
            mode: seed.mode,
            outboxID: outboxID,
            account: account.isEmpty ? store.defaultSendAccount : account,
            to: allToString,
            cc: allCcString,
            bcc: allBccString,
            subject: subject,
            body: bodyText,
            replyToMsgID: seed.replyToMsgID,
            attachments: attachments,
            updatedAt: Date(),
            syncState: syncState,
            lastError: lastError
        )
    }

    var body: some View {
        VStack(spacing: 0) {
            if let err = errorMessage {
                HStack(spacing: 8) {
                    Rectangle().fill(MailTheme.danger).frame(width: 2.5, height: 16)
                    Text(err)
                        .font(.system(size: 12))
                        .foregroundStyle(MailTheme.danger)
                    Spacer()
                    Button { errorMessage = nil } label: {
                        Image(systemName: "xmark").font(.system(size: 10, weight: .semibold))
                    }
                    .buttonStyle(MailIconActionButtonStyle(diameter: 20))
                }
                .padding(.horizontal, 20)
                .padding(.vertical, 8)
                .background(MailTheme.danger.opacity(0.06))
                MailHairline()
            }

            if let selectedAcct = selectedAccountObj, !selectedAcct.canSend {
                HStack(spacing: 8) {
                    Rectangle().fill(MailTheme.warning).frame(width: 2.5, height: 16)
                    Text("该邮箱当前为只读权限，无法发信；请切换其他账号或在「账号管理」重新授权。")
                        .font(.system(size: 11.5))
                        .foregroundStyle(MailTheme.warning)
                    Spacer()
                }
                .padding(.horizontal, 20)
                .padding(.vertical, 7)
                .background(MailTheme.warning.opacity(0.06))
                MailHairline()
            }

            // 发件人与收件人头区
            VStack(spacing: 0) {
                senderRow
                MailHairline().padding(.horizontal, 20)
                tokenRecipientRow(label: "收件人", tokens: $toTokens, input: $toInput, field: .to, focus: .to)

                if showCcBcc {
                    MailHairline().padding(.horizontal, 20)
                    tokenRecipientRow(label: "抄送", tokens: $ccTokens, input: $ccInput, field: .cc, focus: .cc)
                    MailHairline().padding(.horizontal, 20)
                    tokenRecipientRow(label: "密送", tokens: $bccTokens, input: $bccInput, field: .bcc, focus: .bcc)
                }
            }
            .background(MailTheme.readerCanvas)

            MailHairline().padding(.horizontal, 20)

            // 主题 + 正文放在同一 ZStack：候选联系人以悬浮下拉层出现，绝不撑跳下方主题行！
            ZStack(alignment: .topLeading) {
                VStack(spacing: 0) {
                    HStack(spacing: 10) {
                        Text("主题")
                            .font(.system(size: 12))
                            .foregroundStyle(MailTheme.inkMuted)
                            .frame(width: 44, alignment: .leading)
                        TextField("输入邮件主题", text: $subject)
                            .textFieldStyle(.plain)
                            .font(.system(size: 14.5, weight: .semibold))
                            .foregroundStyle(MailTheme.inkPrimary)
                            .focused($focusedArea, equals: .subject)
                    }
                    .padding(.horizontal, 20)
                    .padding(.vertical, 10)

                    MailHairline().padding(.horizontal, 20)

                    // 正文区
                    ZStack {
                        TextEditor(text: $bodyText)
                            .font(.system(size: 14))
                            .lineSpacing(3.5)
                            .foregroundStyle(MailTheme.inkPrimary)
                            .scrollContentBackground(.hidden)
                            .padding(.horizontal, 16)
                            .padding(.vertical, 14)
                            .background(MailTheme.readerCanvas)
                            .focused($focusedArea, equals: .body)

                        if isDropTargeted {
                            RoundedRectangle(cornerRadius: 10, style: .continuous)
                                .strokeBorder(MailTheme.subtleAccent, style: StrokeStyle(lineWidth: 1.5, dash: [6, 4]))
                                .background(MailTheme.subtleAccent.opacity(0.06), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                                .padding(12)
                                .overlay(
                                    Label("松开以添加附件（单文件 ≤ 15 MB）", systemImage: "paperclip")
                                        .font(.system(size: 13, weight: .medium))
                                        .foregroundStyle(MailTheme.inkPrimary)
                                )
                        }
                    }
                    .onDrop(of: [.fileURL], isTargeted: $isDropTargeted) { providers in
                        handleDroppedFiles(providers)
                    }
                }

                // 悬浮联系人候选列表（不撑跳主题行，支持 ↑↓↵ 键盘选择）
                if !contactSuggestions.isEmpty, let field = activeContactField {
                    floatingContactDropdown(field: field)
                        .padding(.leading, 72)
                        .padding(.top, 4)
                        .zIndex(30)
                        .transition(.opacity.combined(with: .offset(y: -4)))
                }
            }
            .animation(.easeOut(duration: 0.12), value: contactSuggestions.isEmpty)

            if !attachments.isEmpty || isUploadingAttachment {
                MailHairline()
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        if isUploadingAttachment {
                            HStack(spacing: 5) {
                                ProgressView().controlSize(.mini)
                                Text("正在上传附件…")
                                    .font(.system(size: 11.5))
                                    .foregroundStyle(MailTheme.inkSecondary)
                            }
                        }
                        ForEach(attachments) { att in
                            HStack(spacing: 6) {
                                Image(systemName: "paperclip")
                                    .font(.system(size: 10.5))
                                    .foregroundStyle(MailTheme.inkSecondary)
                                Text(att.filename)
                                    .font(.system(size: 12, weight: .medium))
                                    .foregroundStyle(MailTheme.inkPrimary)
                                    .lineLimit(1)
                                Text(att.formattedSize)
                                    .font(.system(size: 10.5).monospacedDigit())
                                    .foregroundStyle(MailTheme.inkMuted)
                                Button {
                                    attachments.removeAll(where: { $0.id == att.id })
                                    scheduleAutoSave()
                                } label: {
                                    Image(systemName: "xmark")
                                        .font(.system(size: 8.5, weight: .semibold))
                                        .foregroundStyle(MailTheme.inkMuted)
                                }
                                .buttonStyle(.plain)
                            }
                            .padding(.horizontal, 10)
                            .padding(.vertical, 5)
                            .background(MailTheme.elevatedSurface, in: Capsule(style: .continuous))
                            .overlay(
                                Capsule(style: .continuous)
                                    .strokeBorder(MailTheme.hairline, lineWidth: 0.5)
                            )
                        }
                    }
                    .padding(.horizontal, 20)
                    .padding(.vertical, 9)
                }
                .background(MailTheme.canvas)
            }

            MailHairline()

            // 极简底部动作栏：左侧辅助与「丢弃草稿」，右侧独立锚定高对比墨/白胶囊「发送」主键
            composerBottomBar
        }
        .background(MailTheme.readerCanvas)
        .tint(MailTheme.subtleAccent)
        .frame(minWidth: 640, minHeight: 520)
        .navigationTitle(subject.trimmingCharacters(in: .whitespaces).isEmpty ? "新邮件" : subject)
        .navigationSubtitle(draftStatusText)
        .background(ComposerWindowTagger { win in
            hostWindow = win
        })
        .background {
            // 写信窗口原生快捷键（⇧⌘D 发送、⌘S 存草稿、⌥⌘B 抄送/密送、⇧⌘A 添加附件）
            Group {
                Button("") { validateAndTriggerSend() }
                    .keyboardShortcut("d", modifiers: [.command, .shift])
                    .disabled(isSending || isUploadingAttachment)
                Button("") { Task { await saveDraftNow() } }
                    .keyboardShortcut("s", modifiers: .command)
                Button("") { withAnimation(.easeOut(duration: 0.14)) { showCcBcc.toggle() } }
                    .keyboardShortcut("b", modifiers: [.command, .option])
                Button("") { pickAttachmentFiles() }
                    .keyboardShortcut("a", modifiers: [.command, .shift])
                    .disabled(isUploadingAttachment)
            }
            .opacity(0)
            .frame(width: 0, height: 0)
        }
        .alert("似乎忘了添加附件", isPresented: $showMissingAttachmentAlert) {
            Button("添加附件") { pickAttachmentFiles() }
            Button("仍要发送") {
                if subject.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    showEmptySubjectAlert = true
                } else {
                    Task { await sendMail() }
                }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("邮件中提到了附件，但当前还没有添加任何附件。")
        }
        .alert("确认发送无主题邮件？", isPresented: $showEmptySubjectAlert) {
            Button("仍要发送") { Task { await sendMail() } }
            Button("返回填写", role: .cancel) { focusedArea = .subject }
        } message: {
            Text("这封邮件还没有填写主题，确定直接发送吗？")
        }
        .task {
            if account.isEmpty { account = store.defaultSendAccount }
            if seed.mode == "reply" || seed.mode == "reply_all" {
                focusedArea = .body
            } else if toTokens.isEmpty {
                focusedArea = .to
            } else {
                focusedArea = .subject
            }
            installWindowKeyMonitor()
            await copyForwardAttachmentsIfNeeded()
        }
        .onChange(of: focusedArea) { _, newArea in
            if newArea != .to && newArea != .cc && newArea != .bcc {
                contactSuggestions = []
                activeContactField = nil
            }
        }
        .onChange(of: account) { _, _ in markDirtyAndAutoSave() }
        .onChange(of: toTokens) { _, _ in markDirtyAndAutoSave() }
        .onChange(of: ccTokens) { _, _ in markDirtyAndAutoSave() }
        .onChange(of: bccTokens) { _, _ in markDirtyAndAutoSave() }
        .onChange(of: toInput) { _, _ in markDirtyAndAutoSave() }
        .onChange(of: ccInput) { _, _ in markDirtyAndAutoSave() }
        .onChange(of: bccInput) { _, _ in markDirtyAndAutoSave() }
        .onChange(of: subject) { _, _ in markDirtyAndAutoSave() }
        .onChange(of: bodyText) { _, _ in markDirtyAndAutoSave() }
        .onDisappear {
            localSaveTask?.cancel()
            autoSaveTask?.cancel()
            contactSearchTask?.cancel()
            if let m = keyMonitor {
                NSEvent.removeMonitor(m)
                keyMonitor = nil
            }
            if !didSend && !didDiscard && hasEdited && hasMeaningfulContent {
                let snap = buildLocalDraft(syncState: "local_only")
                store.flushDraftOnWindowClose(snap)
            }
        }
    }

    // MARK: - Borderless Minimal Sender Menu

    private var senderRow: some View {
        HStack(spacing: 10) {
            Text("发件人")
                .font(.system(size: 12))
                .foregroundStyle(MailTheme.inkMuted)
                .frame(width: 44, alignment: .leading)

            Menu {
                ForEach(store.accounts) { acct in
                    Button {
                        account = acct.email
                    } label: {
                        let readonly = acct.canSend ? "" : "（只读）"
                        let check = acct.email.lowercased() == account.lowercased() ? "checkmark" : ""
                        Label("\(acct.shortName) <\(acct.email)>\(readonly)", systemImage: check)
                    }
                }
            } label: {
                HStack(spacing: 6) {
                    if let cur = selectedAccountObj {
                        Circle()
                            .fill(MailTheme.accountColor(cur.colorTag))
                            .frame(width: 6.5, height: 6.5)
                        Text(cur.shortName)
                            .font(.system(size: 12.5, weight: .medium))
                            .foregroundStyle(MailTheme.inkPrimary)
                        Text("<\(cur.email)>")
                            .font(.system(size: 12))
                            .foregroundStyle(MailTheme.inkSecondary)
                            .lineLimit(1)
                    } else {
                        Text(account.isEmpty ? "选择发件邮箱" : account)
                            .font(.system(size: 12.5))
                            .foregroundStyle(MailTheme.inkPrimary)
                    }
                    Image(systemName: "chevron.down")
                        .font(.system(size: 8.5, weight: .semibold))
                        .foregroundStyle(MailTheme.inkMuted)
                }
                .padding(.horizontal, 6)
                .padding(.vertical, 4)
                .contentShape(Rectangle())
            }
            .menuStyle(.borderlessButton)
            .menuIndicator(.hidden)

            Spacer()

            Button(showCcBcc ? "隐藏抄送/密送" : "抄送 / 密送") {
                withAnimation(.easeOut(duration: 0.14)) { showCcBcc.toggle() }
            }
            .buttonStyle(MailGhostButtonStyle(compact: true))
        }
        .padding(.horizontal, 20)
        .padding(.vertical, 6)
    }

    // MARK: - Recipient Token Row & Floating Suggestion Dropdown

    private func tokenRecipientRow(
        label: String,
        tokens: Binding<[String]>,
        input: Binding<String>,
        field: ContactField,
        focus: FocusArea
    ) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Text(label)
                .font(.system(size: 12))
                .foregroundStyle(MailTheme.inkMuted)
                .frame(width: 44, alignment: .leading)
                .padding(.top, 5)

            FlowLayout(spacing: 6) {
                ForEach(Array(tokens.wrappedValue.enumerated()), id: \.offset) { idx, addr in
                    let invalid = !MailComposeHelper.isValidEmail(addr)
                    HStack(spacing: 5) {
                        Text(addr)
                            .font(.system(size: 12, weight: invalid ? .medium : .regular))
                            .foregroundStyle(invalid ? MailTheme.danger : MailTheme.inkPrimary)
                            .lineLimit(1)
                        Button {
                            if idx < tokens.wrappedValue.count {
                                tokens.wrappedValue.remove(at: idx)
                            }
                        } label: {
                            Image(systemName: "xmark")
                                .font(.system(size: 8.5, weight: .semibold))
                                .foregroundStyle(invalid ? MailTheme.danger.opacity(0.8) : MailTheme.inkMuted)
                        }
                        .buttonStyle(.plain)
                    }
                    .padding(.horizontal, 9)
                    .padding(.vertical, 3.5)
                    .background(
                        Capsule(style: .continuous)
                            .fill(invalid ? MailTheme.danger.opacity(0.11) : MailTheme.subtleFill)
                    )
                    .overlay(
                        Capsule(style: .continuous)
                            .strokeBorder(invalid ? MailTheme.danger.opacity(0.35) : MailTheme.hairline, lineWidth: 0.5)
                    )
                }

                TextField(tokens.wrappedValue.isEmpty ? "输入邮箱按回车添加" : "", text: input)
                    .textFieldStyle(.plain)
                    .font(.system(size: 13))
                    .foregroundStyle(MailTheme.inkPrimary)
                    .frame(minWidth: 150)
                    .padding(.vertical, 3)
                    .focused($focusedArea, equals: focus)
                    .onSubmit {
                        if !contactSuggestions.isEmpty, activeContactField == field {
                            let idx = max(0, min(contactSuggestions.count - 1, selectedSuggestionIndex))
                            applyContactSuggestion(contactSuggestions[idx], to: field)
                        } else {
                            commitInput(tokens: tokens, input: input)
                        }
                    }
                    .onChange(of: input.wrappedValue) { _, val in
                        activeContactField = field
                        if val.contains(",") || val.contains(";") || val.contains("、") {
                            commitInput(tokens: tokens, input: input)
                        } else {
                            triggerContactAutocomplete(val)
                        }
                    }
            }
        }
        .padding(.horizontal, 20)
        .padding(.vertical, 6)
    }

    private func floatingContactDropdown(field: ContactField) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            ForEach(Array(contactSuggestions.enumerated()), id: \.element.id) { idx, item in
                let isSelected = (idx == selectedSuggestionIndex)
                Button {
                    applyContactSuggestion(item, to: field)
                } label: {
                    HStack(spacing: 8) {
                        Image(systemName: item.source == "people" ? "person.crop.circle" : "envelope")
                            .font(.system(size: 12))
                            .foregroundStyle(isSelected ? MailTheme.inkPrimary : MailTheme.inkMuted)
                            .frame(width: 16)
                        VStack(alignment: .leading, spacing: 1) {
                            if !item.name.isEmpty {
                                Text(item.name)
                                    .font(.system(size: 12.5, weight: .medium))
                                    .foregroundStyle(MailTheme.inkPrimary)
                                    .lineLimit(1)
                            }
                            Text(item.email)
                                .font(.system(size: item.name.isEmpty ? 12.5 : 11))
                                .foregroundStyle(item.name.isEmpty ? MailTheme.inkPrimary : MailTheme.inkSecondary)
                                .lineLimit(1)
                        }
                        Spacer(minLength: 8)
                        if isSelected {
                            Text("↵")
                                .font(.system(size: 10.5, weight: .medium).monospaced())
                                .foregroundStyle(MailTheme.inkMuted)
                        }
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 6)
                    .background(
                        RoundedRectangle(cornerRadius: 6, style: .continuous)
                            .fill(isSelected ? MailTheme.selectedFill : Color.clear)
                    )
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .onHover { hovering in
                    if hovering { selectedSuggestionIndex = idx }
                }
            }
        }
        .padding(6)
        .frame(width: 340)
        .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        .background(MailTheme.floatingGlass, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .strokeBorder(MailTheme.hairline, lineWidth: 0.5)
        )
        .shadow(color: .black.opacity(0.16), radius: 16, y: 6)
    }

    // MARK: - Bottom Bar (高对比墨/白「发送」主键独立右侧锚定，彻底远离「丢弃草稿」)

    private var composerBottomBar: some View {
        HStack(spacing: 8) {
            if outboxID != nil || hasEdited {
                Button {
                    Task { await discardDraft() }
                } label: {
                    Label("丢弃草稿", systemImage: "trash")
                }
                .buttonStyle(MailGhostButtonStyle(destructive: true, compact: true))
                .help("丢弃当前草稿")

                MailHairline(axis: .vertical)
                    .frame(height: 14)
            }

            Button {
                pickAttachmentFiles()
            } label: {
                Label("附件", systemImage: "paperclip")
            }
            .buttonStyle(MailGhostButtonStyle(compact: true))
            .disabled(isUploadingAttachment)
            .help("添加附件（⇧⌘A，或直接 ⌘V 粘贴截图）")

            Menu {
                Button("不追踪回复") { waitReplyDays = 0 }
                Button("1 天未回提醒") { waitReplyDays = 1 }
                Button("3 天未回提醒") { waitReplyDays = 3 }
                Button("7 天未回提醒") { waitReplyDays = 7 }
            } label: {
                HStack(spacing: 4) {
                    Image(systemName: "clock.arrow.circlepath")
                        .font(.system(size: 11))
                    Text(waitReplyDays > 0 ? "等回复 \(waitReplyDays)天" : "等回复")
                        .font(.system(size: 11.5, weight: waitReplyDays > 0 ? .medium : .regular))
                }
                .foregroundStyle(waitReplyDays > 0 ? MailTheme.inkPrimary : MailTheme.inkSecondary)
                .padding(.horizontal, 8)
                .padding(.vertical, 4)
                .background(
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .fill(waitReplyDays > 0 ? MailTheme.subtleFill : Color.clear)
                )
            }
            .menuStyle(.borderlessButton)
            .menuIndicator(.hidden)
            .help("发件后自动追踪对方回复")

            Spacer()

            Button {
                validateAndTriggerSend()
            } label: {
                HStack(spacing: 6) {
                    if isSending {
                        ProgressView().controlSize(.mini)
                    } else {
                        Image(systemName: "paperplane.fill")
                            .font(.system(size: 11))
                    }
                    Text(isSending ? "提交中…" : "发送")
                }
            }
            .buttonStyle(MailPrimaryButtonStyle(size: .regular))
            .keyboardShortcut(.return, modifiers: .command)
            .disabled(isSending || isUploadingAttachment)
            .help("发送邮件（10 秒内可撤回，⌘↩ 或 ⇧⌘D）")
        }
        .padding(.horizontal, 18)
        .padding(.vertical, 10)
        .background(MailTheme.elevatedSurface)
    }

    private func commitInput(tokens: Binding<[String]>, input: Binding<String>) {
        let pieces = MailComposeHelper.splitAddresses(input.wrappedValue)
        for p in pieces where !tokens.wrappedValue.contains(p) {
            tokens.wrappedValue.append(p)
        }
        input.wrappedValue = ""
        contactSuggestions = []
        selectedSuggestionIndex = 0
    }

    private func triggerContactAutocomplete(_ token: String) {
        contactSearchTask?.cancel()
        let q = token.trimmingCharacters(in: .whitespaces)
        guard !q.isEmpty else {
            contactSuggestions = []
            selectedSuggestionIndex = 0
            return
        }
        contactSearchTask = Task {
            try? await Task.sleep(nanoseconds: 160_000_000)
            guard !Task.isCancelled else { return }
            if let items = try? await store.api.suggestContacts(query: q, limit: 8), !Task.isCancelled {
                contactSuggestions = items
                selectedSuggestionIndex = 0
            }
        }
    }

    private func applyContactSuggestion(_ item: MailContactSuggestion, to field: ContactField) {
        let formatted = item.formattedAddress
        switch field {
        case .to:
            if !toTokens.contains(formatted) { toTokens.append(formatted) }
            toInput = ""
        case .cc:
            if !ccTokens.contains(formatted) { ccTokens.append(formatted) }
            ccInput = ""
        case .bcc:
            if !bccTokens.contains(formatted) { bccTokens.append(formatted) }
            bccInput = ""
        }
        contactSuggestions = []
        selectedSuggestionIndex = 0
    }

    // MARK: - Window Key Monitor (↑↓↵ 候选联系人导航 + ⌘V 粘贴截图附件)

    private func installWindowKeyMonitor() {
        guard keyMonitor == nil else { return }
        keyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { event in
            guard let host = hostWindow, NSApp.keyWindow === host else { return event }
            let mods = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
            let chars = (event.charactersIgnoringModifiers ?? "").lowercased()

            // 1) 候选联系人打开时，支持 ↑ ↓ ↵ Esc 零延迟键盘选择
            if !contactSuggestions.isEmpty, let field = activeContactField, mods.isEmpty {
                switch event.keyCode {
                case 125: // Down Arrow
                    selectedSuggestionIndex = MailListCursor.moved(current: selectedSuggestionIndex, delta: 1, count: contactSuggestions.count)
                    return nil
                case 126: // Up Arrow
                    selectedSuggestionIndex = MailListCursor.moved(current: selectedSuggestionIndex, delta: -1, count: contactSuggestions.count)
                    return nil
                case 36, 76: // Return / Enter
                    let idx = max(0, min(contactSuggestions.count - 1, selectedSuggestionIndex))
                    applyContactSuggestion(contactSuggestions[idx], to: field)
                    return nil
                case 53: // Esc
                    contactSuggestions = []
                    selectedSuggestionIndex = 0
                    return nil
                default:
                    break
                }
            }

            // 2) ⌘V 粘贴截图/文件为附件
            if mods == .command && chars == "v" {
                if handlePasteboardAttachmentIfPresent() {
                    return nil
                }
            }
            return event
        }
    }

    private func handlePasteboardAttachmentIfPresent() -> Bool {
        let pb = NSPasteboard.general
        if let str = pb.string(forType: .string), !str.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            let hasFileURL = (pb.readObjects(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) as? [URL])?.isEmpty == false
            if !hasFileURL {
                return false
            }
        }
        if let urls = pb.readObjects(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) as? [URL], !urls.isEmpty {
            let validFiles = urls.filter { (try? $0.resourceValues(forKeys: [.isDirectoryKey]).isDirectory) != true }
            if !validFiles.isEmpty {
                Task {
                    for u in validFiles { await uploadFile(u) }
                }
                return true
            }
        }
        var pngData: Data?
        if let rawPNG = pb.data(forType: .png), !rawPNG.isEmpty {
            pngData = rawPNG
        } else if let img = NSImage(pasteboard: pb),
                  let tiff = img.tiffRepresentation,
                  let rep = NSBitmapImageRep(data: tiff) {
            pngData = rep.representation(using: .png, properties: [:])
        }
        if let data = pngData, !data.isEmpty {
            let stamp = Self.attachmentTimestampFormatter.string(from: Date())
            let filename = "粘贴图片-\(stamp).png"
            Task { await uploadRawData(data, filename: filename, mime: "image/png") }
            return true
        }
        return false
    }

    private static let attachmentTimestampFormatter: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "yyyyMMdd-HHmmss"
        return f
    }()

    private static let hmFormatter: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "HH:mm"
        return f
    }()

    // MARK: - Local + Cloud Auto-Draft

    private func markDirtyAndAutoSave() {
        hasEdited = true
        scheduleAutoSave()
    }

    private func saveDraftNow() async {
        guard !isSending else { return }
        localSaveTask?.cancel()
        autoSaveTask?.cancel()
        commitInput(tokens: $toTokens, input: $toInput)
        commitInput(tokens: $ccTokens, input: $ccInput)
        commitInput(tokens: $bccTokens, input: $bccInput)
        hasEdited = true

        let localSnap = buildLocalDraft(syncState: "local_only")
        _ = store.saveLocalDraftSync(localSnap)
        draftStatusText = "已本地暂存 \(Self.hmFormatter.string(from: Date()))，正在同步…"

        await syncDraftToCloud(isManual: true)
    }

    private func scheduleAutoSave() {
        localSaveTask?.cancel()
        autoSaveTask?.cancel()

        localSaveTask = Task {
            try? await Task.sleep(nanoseconds: 350_000_000)
            guard !Task.isCancelled, !isSending, !didSend, !didDiscard, hasMeaningfulContent else { return }
            _ = store.saveLocalDraftSync(buildLocalDraft(syncState: "local_only"))
            let nowStr = Self.hmFormatter.string(from: Date())
            if draftStatusText.isEmpty || draftStatusText.contains("本地暂存") || draftStatusText.contains("同步失败") {
                draftStatusText = "已本地暂存 \(nowStr)"
            }
        }

        autoSaveTask = Task {
            try? await Task.sleep(nanoseconds: 2_000_000_000)
            guard !Task.isCancelled, !isSending, !didSend, !didDiscard, hasMeaningfulContent else { return }
            await syncDraftToCloud(isManual: false)
        }
    }

    private func syncDraftToCloud(isManual: Bool) async {
        let effAccount = account.isEmpty ? store.defaultSendAccount : account
        let preservePending = (seed.mode == "edit_pending")
        do {
            let saved = try await store.api.saveDraft(
                outboxID: outboxID,
                account: effAccount,
                to: allToString,
                cc: allCcString,
                bcc: allBccString,
                subject: subject,
                body: bodyText,
                replyTo: seed.replyToMsgID,
                attachments: attachments,
                preservePending: preservePending
            )
            outboxID = saved.id
            store.removeLocalDraft(key: seed.draftKey)
            let nowStr = Self.hmFormatter.string(from: Date())
            draftStatusText = preservePending ? "待发拟稿已同步 \(nowStr)" : "已同步云端 \(nowStr)"
            if isManual {
                await store.refreshOutbox(silent: true)
            }
        } catch let err as MailClientError where err.isConflict && (seed.mode == "edit_failed" || seed.mode == "edit_draft") {
            do {
                let oldFailedID = outboxID
                let fresh = try await store.api.saveDraft(
                    outboxID: nil,
                    account: effAccount,
                    to: allToString,
                    cc: allCcString,
                    bcc: allBccString,
                    subject: subject,
                    body: bodyText,
                    replyTo: seed.replyToMsgID,
                    attachments: attachments
                )
                outboxID = fresh.id
                if let oldFailedID, seed.mode == "edit_failed" {
                    try? await store.api.cancelOutbox(outboxID: oldFailedID)
                }
                store.removeLocalDraft(key: seed.draftKey)
                draftStatusText = "已另存为云端草稿 \(Self.hmFormatter.string(from: Date()))"
                await store.refreshOutbox(silent: true)
            } catch {
                recordCloudSaveFailure(error, isManual: isManual)
            }
        } catch let err as MailClientError where err.isConflict && preservePending {
            let snap = buildLocalDraft(syncState: "local_only")
            _ = store.saveLocalDraftSync(snap)
            draftStatusText = "已本地暂存 \(Self.hmFormatter.string(from: Date()))"
        } catch {
            recordCloudSaveFailure(error, isManual: isManual)
        }
    }

    private func recordCloudSaveFailure(_ error: Error, isManual: Bool) {
        let failedSnap = buildLocalDraft(syncState: "failed", lastError: error.localizedDescription)
        _ = store.saveLocalDraftSync(failedSnap)
        let nowStr = Self.hmFormatter.string(from: Date())
        draftStatusText = "本地暂存 \(nowStr) · 云端同步失败"
        if isManual {
            errorMessage = "云端保存失败，内容已安全暂存在本地：\(error.localizedDescription)"
        }
    }

    // MARK: - Attachments & Send

    private func copyForwardAttachmentsIfNeeded() async {
        guard seed.mode == "forward",
              let msgID = seed.forwardSourceMsgID,
              !seed.forwardAttachments.isEmpty else { return }
        isUploadingAttachment = true
        defer { isUploadingAttachment = false }
        var failedNames: [String] = []
        for att in seed.forwardAttachments {
            do {
                let copied = try await store.api.copyAttachmentFromMessage(
                    msgID: msgID,
                    partID: att.partID,
                    account: seed.forwardSourceAccount
                )
                attachments.append(copied)
            } catch {
                failedNames.append(att.name)
            }
        }
        if !failedNames.isEmpty {
            errorMessage = "以下原信附件未能自动带入转发，请手动检查：\(failedNames.joined(separator: "、"))"
        }
    }

    private func pickAttachmentFiles() {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = true
        panel.canChooseDirectories = false
        if panel.runModal() == .OK {
            Task {
                for url in panel.urls { await uploadFile(url) }
            }
        }
    }

    private func handleDroppedFiles(_ providers: [NSItemProvider]) -> Bool {
        var handled = false
        for provider in providers where provider.hasItemConformingToTypeIdentifier(UTType.fileURL.identifier) {
            handled = true
            provider.loadItem(forTypeIdentifier: UTType.fileURL.identifier, options: nil) { item, _ in
                if let data = item as? Data, let url = URL(dataRepresentation: data, relativeTo: nil) {
                    Task { @MainActor in await uploadFile(url) }
                } else if let url = item as? URL {
                    Task { @MainActor in await uploadFile(url) }
                }
            }
        }
        return handled
    }

    private func uploadFile(_ url: URL) async {
        do {
            let data = try Data(contentsOf: url)
            let mime = UTType(filenameExtension: url.pathExtension)?.preferredMIMEType ?? "application/octet-stream"
            await uploadRawData(data, filename: url.lastPathComponent, mime: mime)
        } catch {
            errorMessage = "读取文件失败：\(error.localizedDescription)"
        }
    }

    private func uploadRawData(_ data: Data, filename: String, mime: String) async {
        isUploadingAttachment = true
        errorMessage = nil
        defer { isUploadingAttachment = false }
        if data.count > 15 * 1024 * 1024 {
            errorMessage = "单个附件不能超过 15 MB（\(filename)）"
            return
        }
        do {
            let meta = try await store.api.uploadAttachment(data: data, filename: filename, mime: mime)
            attachments.append(meta)
            hasEdited = true
            draftStatusText = "已添加附件：\(meta.filename)"
            scheduleAutoSave()
        } catch {
            errorMessage = "上传附件失败：\(error.localizedDescription)"
        }
    }

    private func validateAndTriggerSend() {
        guard !isSending && !isUploadingAttachment else { return }
        errorMessage = nil
        commitInput(tokens: $toTokens, input: $toInput)
        commitInput(tokens: $ccTokens, input: $ccInput)
        commitInput(tokens: $bccTokens, input: $bccInput)

        let allRecipients = allToList + allCcList + allBccList
        guard !allRecipients.isEmpty else {
            errorMessage = "请至少填写一位收件人"
            focusedArea = .to
            return
        }

        let invalid = MailComposeHelper.invalidAddresses(in: allRecipients)
        if !invalid.isEmpty {
            errorMessage = "收件人邮箱格式有误：\(invalid.joined(separator: "、"))"
            return
        }

        if MailComposeHelper.mentionsMissingAttachment(subject: subject, body: bodyText, attachmentCount: attachments.count) {
            showMissingAttachmentAlert = true
            return
        }

        if subject.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            showEmptySubjectAlert = true
            return
        }

        Task { await sendMail() }
    }

    private func sendMail() async {
        localSaveTask?.cancel()
        autoSaveTask?.cancel()
        errorMessage = nil
        isSending = true
        defer { isSending = false }
        do {
            let item: MailOutboxItem
            let effAccount = account.isEmpty ? store.defaultSendAccount : account
            if let oid = outboxID {
                item = try await store.api.sendExistingOutbox(
                    outboxID: oid,
                    edits: [
                        "account": effAccount,
                        "to": allToString,
                        "cc": allCcString,
                        "bcc": allBccString,
                        "subject": subject,
                        "body": bodyText,
                        "attachments": attachments.map(\.jsonPayload),
                    ],
                    undoSeconds: 10,
                    waitReplyDays: waitReplyDays > 0 ? waitReplyDays : nil
                )
            } else {
                item = try await store.api.composeAndSend(
                    outboxID: nil,
                    account: effAccount,
                    to: allToString,
                    cc: allCcString,
                    bcc: allBccString,
                    subject: subject,
                    body: bodyText,
                    replyTo: seed.replyToMsgID,
                    attachments: attachments,
                    undoSeconds: 10,
                    waitReplyDays: waitReplyDays > 0 ? waitReplyDays : nil
                )
            }
            didSend = true
            store.removeLocalDraft(key: seed.draftKey)
            store.enqueueUndoSend(item: item)
            dismiss()
        } catch {
            _ = store.saveLocalDraftSync(buildLocalDraft(syncState: "failed", lastError: error.localizedDescription))
            errorMessage = error.localizedDescription
        }
    }

    private func discardDraft() async {
        localSaveTask?.cancel()
        autoSaveTask?.cancel()
        didDiscard = true
        store.removeLocalDraft(key: seed.draftKey)
        if let oid = outboxID {
            try? await store.api.cancelOutbox(outboxID: oid)
            await store.refreshOutbox(silent: true)
        }
        dismiss()
    }
}

/// 给写信窗口打上明确标识，确保主窗快捷键与写信窗键监精准隔离
private struct ComposerWindowTagger: NSViewRepresentable {
    let onWindow: (NSWindow) -> Void

    func makeNSView(context: Context) -> NSView {
        let v = NSView()
        DispatchQueue.main.async {
            if let win = v.window {
                win.contentView?.identifier = NSUserInterfaceItemIdentifier("hkmail-composer-root")
                onWindow(win)
            }
        }
        return v
    }

    func updateNSView(_ nsView: NSView, context: Context) {
        if let win = nsView.window {
            win.contentView?.identifier = NSUserInterfaceItemIdentifier("hkmail-composer-root")
            onWindow(win)
        }
    }
}
