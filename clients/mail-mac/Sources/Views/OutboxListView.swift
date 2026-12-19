import AppKit
import SwiftUI

struct OutboxListView: View {
    @Environment(MailStore.self) private var store

    private var filteredLocalDrafts: [MailLocalDraft] {
        guard store.selectedAccount != "all" else { return store.localDrafts }
        return store.localDrafts.filter {
            $0.account.isEmpty || $0.account.lowercased() == store.selectedAccount.lowercased()
        }
    }
    private var filteredAwaitingSend: [MailOutboxItem] {
        filterAccount(store.outbox.queued) + filterAccount(store.outbox.pending)
    }
    private var filteredCloudDrafts: [MailOutboxItem] { filterAccount(store.outbox.drafts) }
    private var filteredRecent: [MailOutboxItem] { filterAccount(store.outbox.recent) }

    private var totalDraftsCount: Int {
        filteredLocalDrafts.count + filteredCloudDrafts.count
    }

    private func filterAccount(_ list: [MailOutboxItem]) -> [MailOutboxItem] {
        guard store.selectedAccount != "all" else { return list }
        return list.filter { $0.account.lowercased() == store.selectedAccount.lowercased() }
    }

    private var selectionBinding: Binding<MailOutboxSelection?> {
        Binding(
            get: { store.outboxSelection },
            set: { store.outboxSelection = $0 }
        )
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                let total = filteredAwaitingSend.count + totalDraftsCount
                Text(total > 0 ? "\(total) 封待处理" : "发件箱与草稿")
                    .font(.system(size: 11.5).monospacedDigit())
                    .foregroundStyle(MailTheme.inkMuted)
                Spacer()
                Button {
                    store.openNewCompose()
                } label: {
                    Image(systemName: "square.and.pencil")
                }
                .buttonStyle(MailIconActionButtonStyle(diameter: 24))
                .help("新建邮件 (⌘N)")
            }
            .padding(.horizontal, 12)
            .frame(height: 36)

            MailHairline()

            if filteredLocalDrafts.isEmpty && filteredAwaitingSend.isEmpty && filteredCloudDrafts.isEmpty && filteredRecent.isEmpty {
                VStack(spacing: 10) {
                    Image(systemName: "paperplane")
                        .font(.system(size: 24, weight: .light))
                        .foregroundStyle(MailTheme.inkMuted)
                    Text("发件箱与草稿为空")
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundStyle(MailTheme.inkPrimary)
                    Text("写新邮件时会自动保存草稿，待发拟稿也会统一收在这里")
                        .font(.system(size: 12))
                        .foregroundStyle(MailTheme.inkSecondary)
                        .multilineTextAlignment(.center)
                        .frame(maxWidth: 220)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                List(selection: selectionBinding) {
                    // 1) 待发送与撤回队列
                    if !filteredAwaitingSend.isEmpty {
                        Section {
                            ForEach(filteredAwaitingSend) { item in
                                OutboxRowCell(
                                    recipients: item.to.isEmpty ? "（未填收件人）" : item.to.joined(separator: "、"),
                                    subject: item.subject.isEmpty ? "（无主题）" : item.subject,
                                    statusText: item.statusLabel,
                                    statusColor: statusColor(item.status),
                                    account: item.account,
                                    timeText: MailDateFormatter.listTime(item.sentAt ?? item.createdAt),
                                    errorText: item.error,
                                    canEdit: item.status != "queued",
                                    canDelete: item.status != "queued",
                                    onEdit: { store.openComposer(.fromOutbox(item)) },
                                    onDelete: { Task { await store.cancelOutboxItem(item) } }
                                )
                                .tag(MailOutboxSelection.cloud(item.id))
                                .listRowSeparatorTint(MailTheme.hairline)
                                .contextMenu {
                                    if item.status == "queued" {
                                        Button("撤回并退回草稿") { Task { await store.undoQueuedSend(outboxID: item.id) } }
                                        Button("立即发出") { Task { await store.flushQueuedSend(outboxID: item.id) } }
                                    } else {
                                        Button("继续编辑") { store.openComposer(.fromOutbox(item)) }
                                        Button("立即发送") { Task { await store.sendPendingOutboxItem(item) } }
                                        Divider()
                                        Button("丢弃", role: .destructive) { Task { await store.cancelOutboxItem(item) } }
                                    }
                                }
                            }
                        } header: {
                            sectionHeader("待发送", count: filteredAwaitingSend.count)
                        }
                    }

                    // 2) 草稿（统一本地暂存 + 云端草稿，零扎眼行内红蓝大按钮）
                    if totalDraftsCount > 0 {
                        Section {
                            ForEach(filteredLocalDrafts) { draft in
                                OutboxRowCell(
                                    recipients: draft.to.isEmpty ? "（未填收件人）" : draft.to,
                                    subject: draft.subject.isEmpty ? "（无主题）" : draft.subject,
                                    statusText: draft.syncState == "failed" ? "待重同步" : "本地暂存",
                                    statusColor: MailTheme.warning,
                                    account: draft.account,
                                    timeText: MailDateFormatter.listTime(date: draft.updatedAt),
                                    errorText: draft.lastError ?? "",
                                    canEdit: true,
                                    canDelete: true,
                                    onEdit: { store.openComposer(draft.toSeed()) },
                                    onDelete: { store.removeLocalDraft(key: draft.draftKey) }
                                )
                                .tag(MailOutboxSelection.localDraft(draft.draftKey))
                                .listRowSeparatorTint(MailTheme.hairline)
                                .contextMenu {
                                    Button("继续编辑") { store.openComposer(draft.toSeed()) }
                                    Divider()
                                    Button("删除暂存", role: .destructive) { store.removeLocalDraft(key: draft.draftKey) }
                                }
                            }

                            ForEach(filteredCloudDrafts) { item in
                                OutboxRowCell(
                                    recipients: item.to.isEmpty ? "（未填收件人）" : item.to.joined(separator: "、"),
                                    subject: item.subject.isEmpty ? "（无主题）" : item.subject,
                                    statusText: item.statusLabel,
                                    statusColor: statusColor(item.status),
                                    account: item.account,
                                    timeText: MailDateFormatter.listTime(item.sentAt ?? item.createdAt),
                                    errorText: item.error,
                                    canEdit: true,
                                    canDelete: true,
                                    onEdit: { store.openComposer(.fromOutbox(item)) },
                                    onDelete: { Task { await store.cancelOutboxItem(item) } }
                                )
                                .tag(MailOutboxSelection.cloud(item.id))
                                .listRowSeparatorTint(MailTheme.hairline)
                                .contextMenu {
                                    Button("继续编辑") { store.openComposer(.fromOutbox(item)) }
                                    Button("发送") { Task { await store.sendPendingOutboxItem(item) } }
                                    Divider()
                                    Button("丢弃草稿", role: .destructive) { Task { await store.cancelOutboxItem(item) } }
                                }
                            }
                        } header: {
                            sectionHeader("草稿", count: totalDraftsCount)
                        }
                    }

                    // 3) 发件记录
                    if !filteredRecent.isEmpty {
                        Section {
                            ForEach(filteredRecent) { item in
                                let retryable = (item.status == "failed" || item.status == "unknown")
                                OutboxRowCell(
                                    recipients: item.to.isEmpty ? "（未填收件人）" : item.to.joined(separator: "、"),
                                    subject: item.subject.isEmpty ? "（无主题）" : item.subject,
                                    statusText: item.statusLabel,
                                    statusColor: statusColor(item.status),
                                    account: item.account,
                                    timeText: MailDateFormatter.listTime(item.sentAt ?? item.createdAt),
                                    errorText: item.error,
                                    canEdit: retryable,
                                    canDelete: retryable,
                                    onEdit: { store.openComposer(.fromOutbox(item)) },
                                    onDelete: { Task { await store.cancelOutboxItem(item) } }
                                )
                                .tag(MailOutboxSelection.cloud(item.id))
                                .listRowSeparatorTint(MailTheme.hairline)
                                .contextMenu {
                                    if retryable {
                                        Button("重新编辑") { store.openComposer(.fromOutbox(item)) }
                                        Button("重试发送") { Task { await store.sendPendingOutboxItem(item) } }
                                        Divider()
                                        Button("丢弃", role: .destructive) { Task { await store.cancelOutboxItem(item) } }
                                    }
                                }
                            }
                        } header: {
                            sectionHeader("发件记录", count: filteredRecent.count)
                        }
                    }
                }
                .listStyle(.inset)
                .scrollContentBackground(.hidden)
                .background(MailTheme.listCanvas)
            }
        }
        .background(MailTheme.listCanvas)
    }

    private func sectionHeader(_ title: String, count: Int) -> some View {
        HStack(spacing: 5) {
            Text(title)
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(MailTheme.inkMuted)
            Text("\(count)")
                .font(.system(size: 10.5).monospacedDigit())
                .foregroundStyle(MailTheme.inkMuted)
        }
    }

    private func statusColor(_ status: String) -> Color {
        switch status {
        case "pending", "queued": return MailTheme.subtleAccent
        case "failed", "unknown": return MailTheme.danger
        default: return MailTheme.inkMuted
        }
    }
}

private struct OutboxRowCell: View {
    let recipients: String
    let subject: String
    let statusText: String
    let statusColor: Color
    let account: String
    let timeText: String
    let errorText: String
    let canEdit: Bool
    let canDelete: Bool
    let onEdit: () -> Void
    let onDelete: () -> Void

    @State private var isHovered = false

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack(alignment: .center, spacing: 6) {
                Text(recipients)
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(MailTheme.inkPrimary)
                    .lineLimit(1)

                Spacer(minLength: 6)

                if isHovered && (canEdit || canDelete) {
                    HStack(spacing: 1) {
                        if canEdit {
                            Button(action: onEdit) {
                                Image(systemName: "pencil")
                            }
                            .buttonStyle(MailIconActionButtonStyle(diameter: 20))
                            .help("继续编辑")
                        }
                        if canDelete {
                            Button(action: onDelete) {
                                Image(systemName: "trash")
                            }
                            .buttonStyle(MailIconActionButtonStyle(destructive: true, diameter: 20))
                            .help("删除")
                        }
                    }
                } else {
                    Text(timeText)
                        .font(.system(size: 11).monospacedDigit())
                        .foregroundStyle(MailTheme.inkMuted)
                }
            }
            .frame(height: 20)

            HStack(spacing: 6) {
                Text(subject)
                    .font(.system(size: 12.5))
                    .foregroundStyle(MailTheme.inkSecondary)
                    .lineLimit(1)
                Spacer(minLength: 4)
                Text(statusText)
                    .font(.system(size: 10.5, weight: .medium))
                    .foregroundStyle(statusColor)
            }

            if !account.isEmpty {
                Text(account)
                    .font(.system(size: 11))
                    .foregroundStyle(MailTheme.inkMuted)
                    .lineLimit(1)
            }

            if !errorText.isEmpty {
                Text(errorText)
                    .font(.system(size: 11))
                    .foregroundStyle(MailTheme.danger)
                    .lineLimit(2)
            }
        }
        .padding(.vertical, 5)
        .contentShape(Rectangle())
        .onHover { isHovered = $0 }
    }
}

// MARK: - Outbox Detail (与 ThreadReaderView 共享大标题置顶排版语言)

struct OutboxDetailView: View {
    @Environment(MailStore.self) private var store
    @State private var previewCoordinator = AttachmentQuickLookCoordinator()
    @State private var loadingBlobKeys: Set<String> = []

    var body: some View {
        ZStack {
            MailTheme.readerCanvas.ignoresSafeArea()

            if let draft = store.selectedLocalDraft {
                localDraftDetail(draft)
            } else if let item = store.selectedOutboxItem {
                cloudOutboxDetail(item)
            } else {
                VStack(spacing: 8) {
                    Image(systemName: "doc.text")
                        .font(.system(size: 26, weight: .ultraLight))
                        .foregroundStyle(MailTheme.inkMuted)
                    Text("未选择草稿或发件记录")
                        .font(.system(size: 14, weight: .medium))
                        .foregroundStyle(MailTheme.inkSecondary)
                    Text("在左侧选择一条记录查看或继续编辑")
                        .font(.system(size: 12))
                        .foregroundStyle(MailTheme.inkMuted)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
    }

    private func localDraftDetail(_ draft: MailLocalDraft) -> some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                Button("继续编辑") {
                    store.openComposer(draft.toSeed())
                }
                .buttonStyle(MailPrimaryButtonStyle(size: .compact))

                Button("删除暂存") {
                    store.removeLocalDraft(key: draft.draftKey)
                }
                .buttonStyle(MailGhostButtonStyle(destructive: true, compact: true))

                Spacer()

                Text(draft.syncState == "failed" ? "待重同步" : "本地暂存")
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundStyle(MailTheme.warning)
            }
            .padding(.horizontal, 24)
            .frame(height: 36)

            MailHairline()

            ScrollView {
                VStack(alignment: .leading, spacing: 0) {
                    VStack(alignment: .leading, spacing: 10) {
                        Text(draft.subject.isEmpty ? "（无主题）" : draft.subject)
                            .font(.system(size: 20, weight: .semibold))
                            .tracking(-0.35)
                            .foregroundStyle(MailTheme.inkPrimary)
                            .textSelection(.enabled)

                        VStack(alignment: .leading, spacing: 4) {
                            metaRow("发件", draft.account)
                            metaRow("收件", draft.to)
                            if !draft.cc.isEmpty { metaRow("抄送", draft.cc) }
                            if !draft.bcc.isEmpty { metaRow("密送", draft.bcc) }
                            metaRow("更新", MailDateFormatter.listTime(date: draft.updatedAt))
                        }

                        if let err = draft.lastError, !err.isEmpty {
                            HStack(spacing: 8) {
                                Rectangle().fill(MailTheme.danger).frame(width: 2.5)
                                Text("云端同步失败：\(err)")
                                    .font(.system(size: 12))
                                    .foregroundStyle(MailTheme.danger)
                            }
                            .padding(.vertical, 4)
                        }
                    }
                    .padding(.horizontal, 28)
                    .padding(.top, 22)
                    .padding(.bottom, 16)

                    MailHairline().padding(.horizontal, 28)

                    Text(draft.body.isEmpty ? "（无正文内容）" : draft.body)
                        .font(.system(size: 14))
                        .lineSpacing(3.5)
                        .foregroundStyle(MailTheme.inkPrimary)
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.horizontal, 28)
                        .padding(.top, 16)
                        .padding(.bottom, 28)

                    if !draft.attachments.isEmpty {
                        attachmentsBlock(draft.attachments)
                            .padding(.horizontal, 28)
                            .padding(.bottom, 28)
                    }
                }
            }
        }
    }

    private func cloudOutboxDetail(_ item: MailOutboxItem) -> some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                if item.status == "draft" || item.status == "pending" || item.status == "failed" || item.status == "unknown" {
                    Button(item.status == "failed" || item.status == "unknown" ? "重发" : "发送") {
                        Task { await store.sendPendingOutboxItem(item) }
                    }
                    .buttonStyle(MailPrimaryButtonStyle(size: .compact))

                    Button("编辑") { store.openComposer(.fromOutbox(item)) }
                        .buttonStyle(MailCapsuleButtonStyle(size: .compact))

                    Button("丢弃") {
                        Task { await store.cancelOutboxItem(item) }
                    }
                    .buttonStyle(MailGhostButtonStyle(destructive: true, compact: true))
                } else if item.status == "queued" {
                    Button("撤回并退回草稿") {
                        Task { await store.undoQueuedSend(outboxID: item.id) }
                    }
                    .buttonStyle(MailPrimaryButtonStyle(size: .compact))

                    Button("立即发出") {
                        Task { await store.flushQueuedSend(outboxID: item.id) }
                    }
                    .buttonStyle(MailGhostButtonStyle(compact: true))
                }

                Spacer()

                Text(item.statusLabel)
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundStyle(item.status == "failed" || item.status == "unknown" ? MailTheme.danger : MailTheme.inkSecondary)
            }
            .padding(.horizontal, 24)
            .frame(height: 36)

            MailHairline()

            ScrollView {
                VStack(alignment: .leading, spacing: 0) {
                    VStack(alignment: .leading, spacing: 10) {
                        Text(item.subject.isEmpty ? "（无主题）" : item.subject)
                            .font(.system(size: 20, weight: .semibold))
                            .tracking(-0.35)
                            .foregroundStyle(MailTheme.inkPrimary)
                            .textSelection(.enabled)

                        if !item.why.isEmpty {
                            HStack(spacing: 8) {
                                Rectangle().fill(MailTheme.subtleAccent).frame(width: 2, height: 15)
                                Text("拟稿说明：\(item.why)")
                                    .font(.system(size: 12.5))
                                    .foregroundStyle(MailTheme.inkSecondary)
                            }
                        }

                        VStack(alignment: .leading, spacing: 4) {
                            metaRow("发件", item.account)
                            metaRow("收件", item.to.joined(separator: "、"))
                            if !item.cc.isEmpty { metaRow("抄送", item.cc.joined(separator: "、")) }
                            if !item.bcc.isEmpty { metaRow("密送", item.bcc.joined(separator: "、")) }
                            metaRow("时间", MailDateFormatter.fullDateTime(item.sentAt ?? item.createdAt))
                        }

                        if !item.error.isEmpty {
                            HStack(spacing: 8) {
                                Rectangle().fill(MailTheme.danger).frame(width: 2.5)
                                Text(item.error)
                                    .font(.system(size: 12))
                                    .foregroundStyle(MailTheme.danger)
                            }
                            .padding(.vertical, 4)
                        }
                    }
                    .padding(.horizontal, 28)
                    .padding(.top, 22)
                    .padding(.bottom, 16)

                    MailHairline().padding(.horizontal, 28)

                    Text(item.body.isEmpty ? "（无正文内容）" : item.body)
                        .font(.system(size: 14))
                        .lineSpacing(3.5)
                        .foregroundStyle(MailTheme.inkPrimary)
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.horizontal, 28)
                        .padding(.top, 16)
                        .padding(.bottom, 28)

                    if !item.attachments.isEmpty {
                        attachmentsBlock(item.attachments)
                            .padding(.horizontal, 28)
                            .padding(.bottom, 28)
                    }
                }
            }
        }
    }

    private func attachmentsBlock(_ attachments: [MailOutboxAttachment]) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            MailHairline()
            Text("附件 · \(attachments.count)")
                .font(.system(size: 11.5, weight: .medium).monospacedDigit())
                .foregroundStyle(MailTheme.inkSecondary)
            FlowLayout(spacing: 8) {
                ForEach(attachments) { att in
                    outboxAttachmentChip(att)
                }
            }
        }
    }

    private func outboxAttachmentChip(_ att: MailOutboxAttachment) -> some View {
        let busy = loadingBlobKeys.contains(att.blobKey)
        return HStack(spacing: 7) {
            Button {
                Task { await previewOutboxAttachment(att) }
            } label: {
                HStack(spacing: 7) {
                    if busy {
                        ProgressView().controlSize(.mini).frame(width: 14, height: 14)
                    } else {
                        Image(systemName: "paperclip").font(.system(size: 11.5)).foregroundStyle(MailTheme.inkSecondary)
                    }
                    VStack(alignment: .leading, spacing: 0.5) {
                        Text(att.filename)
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
            .disabled(busy || att.blobKey.isEmpty)
            .help("点击预览附件")

            Button {
                Task { await saveOutboxAttachment(att) }
            } label: {
                Image(systemName: "arrow.down")
                    .font(.system(size: 10.5, weight: .medium))
            }
            .buttonStyle(MailIconActionButtonStyle(diameter: 22))
            .disabled(busy || att.blobKey.isEmpty)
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
    }

    private func ensureCachedOutboxAttachment(_ att: MailOutboxAttachment, inline: Bool) async throws -> URL {
        let dest = MailPreviewFileManager.cachedFileURL(cacheKey: "outbox::\(att.blobKey)", filename: att.filename)
        if FileManager.default.fileExists(atPath: dest.path) {
            return dest
        }
        let (data, _) = try await store.api.downloadOutboxAttachment(blobKey: att.blobKey, inline: inline)
        try data.write(to: dest, options: .atomic)
        return dest
    }

    private func previewOutboxAttachment(_ att: MailOutboxAttachment) async {
        guard !att.blobKey.isEmpty, !loadingBlobKeys.contains(att.blobKey) else { return }
        loadingBlobKeys.insert(att.blobKey)
        defer { loadingBlobKeys.remove(att.blobKey) }
        do {
            let url = try await ensureCachedOutboxAttachment(att, inline: true)
            previewCoordinator.present(url: url)
        } catch {
            store.showToast(error.localizedDescription, isError: true)
        }
    }

    private func saveOutboxAttachment(_ att: MailOutboxAttachment) async {
        guard !att.blobKey.isEmpty, !loadingBlobKeys.contains(att.blobKey) else { return }
        loadingBlobKeys.insert(att.blobKey)
        defer { loadingBlobKeys.remove(att.blobKey) }
        do {
            let url = try await ensureCachedOutboxAttachment(att, inline: false)
            let data = try Data(contentsOf: url)
            let panel = NSSavePanel()
            panel.nameFieldStringValue = att.filename
            panel.canCreateDirectories = true
            if await panel.begin() == .OK, let dest = panel.url {
                try data.write(to: dest, options: .atomic)
                store.showToast("已保存附件：\(dest.lastPathComponent)")
            }
        } catch {
            store.showToast(error.localizedDescription, isError: true)
        }
    }

    private func metaRow(_ k: String, _ v: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(k)
                .font(.system(size: 11.5))
                .foregroundStyle(MailTheme.inkMuted)
                .frame(width: 30, alignment: .leading)
            Text(v.isEmpty ? "—" : v)
                .font(.system(size: 11.5))
                .foregroundStyle(MailTheme.inkSecondary)
                .textSelection(.enabled)
        }
    }
}
