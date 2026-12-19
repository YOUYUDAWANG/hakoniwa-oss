import AppKit
import SwiftUI

struct AccountsSheetView: View {
    @Environment(MailStore.self) private var store
    @Environment(\.dismiss) private var dismiss

    @State private var status: MailAccountStatusResponse?
    @State private var isLoading = true
    @State private var errorMessage: String?

    // 添加 IMAP 表单
    @State private var showAddIMAP = false
    @State private var selectedPreset = MailIMAPProviderPreset.all[0]
    @State private var imapEmail = ""
    @State private var imapPassword = ""
    @State private var imapHost = MailIMAPProviderPreset.all[0].host
    @State private var imapPort = "993"
    @State private var imapBusy = false
    @State private var imapError: String?

    @State private var pendingDisconnectEmail: String?

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Text("聚合邮箱账号管理")
                    .font(.system(size: 16, weight: .semibold))
                    .tracking(-0.2)
                    .foregroundStyle(MailTheme.inkPrimary)
                Spacer()
                Button("刷新状态") { Task { await reload() } }
                    .buttonStyle(MailGhostButtonStyle(compact: true))
                Button("完成") { dismiss() }
                    .buttonStyle(MailPrimaryButtonStyle(size: .compact))
            }
            .padding(.horizontal, 24)
            .padding(.vertical, 15)

            MailHairline()

            ScrollView {
                VStack(alignment: .leading, spacing: 22) {
                    // 连接新邮箱（无框轻操作）
                    VStack(alignment: .leading, spacing: 10) {
                        Text("连接新邮箱")
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundStyle(MailTheme.inkMuted)

                        HStack(spacing: 8) {
                            Button {
                                NSWorkspace.shared.open(store.api.gmailConnectURL())
                                store.showToast("已在浏览器打开 Google 授权页，完成后点「刷新状态」")
                            } label: {
                                Label("连接 Gmail", systemImage: "envelope.badge.shield.half.filled")
                            }
                            .buttonStyle(MailPrimaryButtonStyle(size: .compact))

                            Button {
                                withAnimation(.easeOut(duration: 0.16)) { showAddIMAP.toggle() }
                            } label: {
                                Label(showAddIMAP ? "收起表单" : "添加 IMAP 邮箱（QQ / iCloud / Yahoo…）", systemImage: "plus")
                            }
                            .buttonStyle(MailCapsuleButtonStyle(size: .compact, active: showAddIMAP))
                        }

                        if showAddIMAP {
                            imapForm
                                .padding(.top, 4)
                        }
                    }

                    MailHairline()

                    // 已连邮箱列表（细线无盒）
                    VStack(alignment: .leading, spacing: 6) {
                        let list = status?.accounts ?? store.accounts
                        HStack(spacing: 6) {
                            Text("已连接的邮箱")
                                .font(.system(size: 12, weight: .semibold))
                                .foregroundStyle(MailTheme.inkMuted)
                            Text("\(list.count)")
                                .font(.system(size: 11).monospacedDigit())
                                .foregroundStyle(MailTheme.inkMuted)
                        }

                        if isLoading && status == nil {
                            ProgressView().controlSize(.small).padding(.vertical, 12)
                        } else if let err = errorMessage, status == nil {
                            Text(err).font(.system(size: 12.5)).foregroundStyle(MailTheme.danger)
                        } else if list.isEmpty {
                            Text("尚未连接任何邮箱。")
                                .font(.system(size: 12.5))
                                .foregroundStyle(MailTheme.inkSecondary)
                                .padding(.vertical, 6)
                        } else {
                            VStack(spacing: 0) {
                                ForEach(list) { acct in
                                    accountRow(acct)
                                    MailHairline()
                                }
                            }
                        }
                    }
                }
                .padding(24)
            }
        }
        .frame(width: 640, height: 580)
        .background(MailTheme.elevatedSurface)
        .task { await reload() }
        .alert(
            "确认断开此邮箱？",
            isPresented: Binding(
                get: { pendingDisconnectEmail != nil },
                set: { if !$0 { pendingDisconnectEmail = nil } }
            ),
            presenting: pendingDisconnectEmail
        ) { email in
            Button("断开连接", role: .destructive) {
                Task { await disconnect(email) }
                pendingDisconnectEmail = nil
            }
            Button("取消", role: .cancel) { pendingDisconnectEmail = nil }
        } message: { email in
            Text("断开 \(email) 后将停止同步该账号的新邮件，已收邮件仍保留在本地。")
        }
    }

    private func accountRow(_ acct: MailAccount) -> some View {
        HStack(alignment: .center, spacing: 12) {
            Circle()
                .fill(MailTheme.accountColor(acct.colorTag))
                .frame(width: 7.5, height: 7.5)

            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 6) {
                    Text(acct.email)
                        .font(.system(size: 13.5, weight: .semibold))
                        .foregroundStyle(MailTheme.inkPrimary)
                    if acct.primary {
                        Text("主邮箱")
                            .font(.system(size: 10.5, weight: .medium))
                            .foregroundStyle(MailTheme.inkSecondary)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 1.5)
                            .background(MailTheme.subtleFill, in: Capsule())
                    }
                    Text(acct.label)
                        .font(.system(size: 10.5))
                        .foregroundStyle(MailTheme.inkMuted)
                }

                if acct.needsReauth {
                    Text("授权已失效，需要重新连接")
                        .font(.system(size: 11.5))
                        .foregroundStyle(MailTheme.danger)
                } else if let err = acct.lastError, !err.isEmpty {
                    Text("最近同步异常：\(err)")
                        .font(.system(size: 11.5))
                        .foregroundStyle(MailTheme.warning)
                        .lineLimit(1)
                } else {
                    Text("发信：\(acct.canSend ? "可用" : "只读") · 归档删除：\(acct.canModify ? "可用" : "只读")")
                        .font(.system(size: 11.5))
                        .foregroundStyle(MailTheme.inkSecondary)
                }
            }

            Spacer()

            HStack(spacing: 6) {
                if !acct.primary {
                    Button("设为主箱") {
                        Task {
                            await store.setPrimaryAccount(acct.email)
                            await reload()
                        }
                    }
                    .buttonStyle(MailGhostButtonStyle(compact: true))
                }
                if acct.needsReauth && acct.kind == "gmail" {
                    Button("重新授权") {
                        NSWorkspace.shared.open(store.api.gmailConnectURL())
                    }
                    .buttonStyle(MailPrimaryButtonStyle(size: .compact))
                }
                Button("断开") {
                    pendingDisconnectEmail = acct.email
                }
                .buttonStyle(MailGhostButtonStyle(destructive: true, compact: true))
            }
        }
        .padding(.vertical, 11)
    }

    private var imapForm: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 10) {
                Text("服务商")
                    .font(.system(size: 12))
                    .foregroundStyle(MailTheme.inkMuted)
                Menu {
                    ForEach(MailIMAPProviderPreset.all) { p in
                        Button {
                            selectedPreset = p
                            if !p.host.isEmpty { imapHost = p.host }
                            imapPort = String(p.port)
                        } label: {
                            Label(p.label, systemImage: selectedPreset == p ? "checkmark" : "")
                        }
                    }
                } label: {
                    HStack(spacing: 5) {
                        Text(selectedPreset.label)
                            .font(.system(size: 12.5, weight: .medium))
                            .foregroundStyle(MailTheme.inkPrimary)
                        Image(systemName: "chevron.down")
                            .font(.system(size: 8.5, weight: .semibold))
                            .foregroundStyle(MailTheme.inkMuted)
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 5)
                    .background(MailTheme.subtleFill, in: Capsule(style: .continuous))
                    .overlay(
                        Capsule(style: .continuous)
                            .strokeBorder(MailTheme.hairline, lineWidth: 0.5)
                    )
                }
                .menuStyle(.borderlessButton)
                .menuIndicator(.hidden)
                Spacer()
            }

            Text(selectedPreset.guide)
                .font(.system(size: 11.5))
                .foregroundStyle(MailTheme.inkSecondary)

            HStack(spacing: 10) {
                warmField("邮箱地址", text: $imapEmail)
                warmSecureField("授权码 / 应用专用密码", text: $imapPassword)
            }

            HStack(spacing: 10) {
                warmField("IMAP 服务器（如 imap.qq.com）", text: $imapHost)
                warmField("端口", text: $imapPort)
                    .frame(width: 82)
            }

            if let err = imapError {
                Text(err)
                    .font(.system(size: 12))
                    .foregroundStyle(MailTheme.danger)
            }

            HStack {
                Spacer()
                Button {
                    Task { await submitIMAP() }
                } label: {
                    HStack(spacing: 5) {
                        if imapBusy { ProgressView().controlSize(.mini) }
                        Text(imapBusy ? "正在验证登录…" : "验证并添加邮箱")
                    }
                }
                .buttonStyle(MailPrimaryButtonStyle(size: .compact))
                .disabled(imapBusy || imapEmail.trimmingCharacters(in: .whitespaces).isEmpty || imapPassword.isEmpty)
            }
        }
        .padding(.leading, 12)
        .padding(.vertical, 8)
        .overlay(alignment: .leading) {
            Rectangle().fill(MailTheme.hairline).frame(width: 2)
        }
    }

    private func warmField(_ placeholder: String, text: Binding<String>) -> some View {
        TextField(placeholder, text: text)
            .textFieldStyle(.plain)
            .font(.system(size: 12.5))
            .foregroundStyle(MailTheme.inkPrimary)
            .padding(.horizontal, 10)
            .padding(.vertical, 6.5)
            .background(MailTheme.canvas, in: RoundedRectangle(cornerRadius: 7, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 7, style: .continuous)
                    .strokeBorder(MailTheme.hairline, lineWidth: 0.5)
            )
    }

    private func warmSecureField(_ placeholder: String, text: Binding<String>) -> some View {
        SecureField(placeholder, text: text)
            .textFieldStyle(.plain)
            .font(.system(size: 12.5))
            .foregroundStyle(MailTheme.inkPrimary)
            .padding(.horizontal, 10)
            .padding(.vertical, 6.5)
            .background(MailTheme.canvas, in: RoundedRectangle(cornerRadius: 7, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 7, style: .continuous)
                    .strokeBorder(MailTheme.hairline, lineWidth: 0.5)
            )
    }

    private func reload() async {
        isLoading = true
        errorMessage = nil
        defer { isLoading = false }
        do {
            status = try await store.api.fetchMailStatus()
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    private func submitIMAP() async {
        imapBusy = true
        imapError = nil
        defer { imapBusy = false }
        do {
            let port = Int(imapPort.trimmingCharacters(in: .whitespaces)) ?? 993
            try await store.api.addIMAPAccount(
                provider: selectedPreset.id,
                email: imapEmail.trimmingCharacters(in: .whitespacesAndNewlines),
                password: imapPassword.trimmingCharacters(in: .whitespacesAndNewlines),
                host: imapHost.trimmingCharacters(in: .whitespacesAndNewlines),
                port: port
            )
            imapEmail = ""
            imapPassword = ""
            showAddIMAP = false
            store.showToast("已连接 IMAP 邮箱，正在首次同步…")
            await reload()
            await store.loadThreads(fresh: false)
        } catch {
            imapError = error.localizedDescription
        }
    }

    private func disconnect(_ email: String) async {
        do {
            try await store.api.disconnectAccount(email)
            if store.selectedAccount.lowercased() == email.lowercased() {
                store.selectAccount("all")
            }
            store.showToast("已断开 \(email)")
            await reload()
            await store.loadThreads(fresh: false)
        } catch {
            store.showToast(error.localizedDescription, isError: true)
        }
    }
}
