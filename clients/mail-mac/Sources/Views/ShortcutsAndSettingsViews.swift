import AppKit
import SwiftUI

struct ShortcutsSheetView: View {
    @Environment(\.dismiss) private var dismiss

    private let groups: [(String, [(String, String)])] = [
        ("选择与导航", [
            ("⌘A", "全选当前邮件列表（正文/输入框内全选文本）"),
            ("⌘点击 / ⇧点击 / ⇧↑↓", "多选或连续框选多封邮件"),
            ("⌥⌘A / Esc", "取消全选 / 退出搜索 / 收起浮层"),
            ("⇧⌘N", "获取所有新邮件"),
            ("⌘F", "在当前邮件正文内查找"),
            ("⌥⌘F / /", "聚焦顶栏搜索全部邮件"),
            ("⌘L", "开启 / 关闭邮件过滤（仅未读）"),
            ("⌃⌘S", "显示 / 隐藏边栏"),
            ("⌘1 – ⌘9", "切换视图（值得看、未读、旗标、等回复、已延后…）"),
            ("↑ / ↓ / J / K / ⌘] / ⌘[", "上一组 / 下一组会话"),
            ("⌘K", "打开命令面板"),
        ]),
        ("邮件处理", [
            ("⌘N / C", "新建邮件"),
            ("⌘R / R", "回复（⌘R 独立窗口，R 底部快回）"),
            ("⇧⌘R / A", "全部回复"),
            ("⇧⌘F / F", "转发"),
            ("⇧⌘L", "添加 / 取消旗标"),
            ("⌃⌘A / E", "归档当前或已选会话"),
            ("⌫ / ⌘⌫ / #", "移入废纸篓（输入框打字时自动交还系统删字）"),
            ("⇧⌘U / U", "标记为已读 / 未读"),
            ("⌥⇧⌘U", "将当前栏全部邮件标为已读（含未展开分页）"),
            ("⌃⇧⌘U", "将所有邮箱全部邮件标为已读"),
            ("⌘Z / Z", "撤销上一步操作（含批量归档/删除与 10 秒撤回发送）"),
            ("⌃⌘M", "静音发件人并归档同类"),
            ("⇧⌘H", "显示 / 隐藏完整邮件头"),
            ("⇧⌘T / T", "AI 双语对照翻译当前邮件"),
            ("H / W", "延后提醒 / 标记等待对方回复"),
            ("I / ⌘O", "加载远程图片 / 在浏览器打开原信"),
            ("⌘+ / ⌘- / ⌘0", "放大 / 缩小 / 实际正文字号"),
        ]),
        ("写信窗口", [
            ("⇧⌘D / ⌘↩", "发送邮件（10 秒内可撤回）"),
            ("⇧⌘A / ⌘V", "添加附件 / 直接粘贴剪贴板截图为附件"),
            ("⌘S", "立即保存草稿（断网自动本地暂存保护）"),
            ("⌥⌘B", "显示 / 隐藏抄送与密送"),
            ("⌘W", "关闭写信窗口（未发内容自动保存不丢字）"),
        ]),
    ]

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Text("快捷键一览")
                    .font(.system(size: 16, weight: .semibold))
                    .tracking(-0.2)
                    .foregroundStyle(MailTheme.inkPrimary)
                Spacer()
                Button("完成") { dismiss() }
                    .buttonStyle(MailPrimaryButtonStyle(size: .compact))
            }
            .padding(.horizontal, 22)
            .padding(.vertical, 15)

            MailHairline()

            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    ForEach(groups, id: \.0) { title, rows in
                        VStack(alignment: .leading, spacing: 0) {
                            Text(title)
                                .font(.system(size: 11.5, weight: .semibold))
                                .foregroundStyle(MailTheme.inkMuted)
                                .padding(.horizontal, 22)
                                .padding(.bottom, 6)
                            ForEach(rows, id: \.0) { key, desc in
                                HStack {
                                    Text(desc)
                                        .font(.system(size: 12.5))
                                        .foregroundStyle(MailTheme.inkPrimary)
                                    Spacer(minLength: 12)
                                    Text(key)
                                        .font(.system(size: 11, weight: .medium).monospaced())
                                        .foregroundStyle(MailTheme.inkSecondary)
                                        .padding(.horizontal, 7)
                                        .padding(.vertical, 2.5)
                                        .background(MailTheme.subtleFill, in: RoundedRectangle(cornerRadius: 5, style: .continuous))
                                        .overlay(
                                            RoundedRectangle(cornerRadius: 5, style: .continuous)
                                                .strokeBorder(MailTheme.hairline, lineWidth: 0.5)
                                        )
                                }
                                .padding(.horizontal, 22)
                                .padding(.vertical, 7)
                                MailHairline().padding(.horizontal, 22)
                            }
                        }
                    }
                }
                .padding(.vertical, 14)
            }
        }
        .frame(width: 530, height: 590)
        .background(MailTheme.elevatedSurface)
    }
}

/// 原生非模态 macOS 设置窗口（⌘,）：实时预览外观、列表密度与签名修改，绝不阻塞主窗
struct MailSettingsView: View {
    @Environment(MailStore.self) private var store

    private enum SettingsTab: String, CaseIterable, Identifiable {
        case appearance, signature, connection

        var id: String { rawValue }
        var label: String {
            switch self {
            case .appearance: return "外观与阅读"
            case .signature: return "邮件签名"
            case .connection: return "连接与缓存"
            }
        }
    }

    @State private var activeTab: SettingsTab = .appearance
    @State private var serverInput = ""
    @State private var clearedCacheNotice = false
    @State private var signatureTargetAccount = "__global__"

    var body: some View {
        @Bindable var store = store
        VStack(spacing: 0) {
            // 顶部极简暖胶囊页签（无框、零冷灰）
            HStack {
                MailSegmentedControl(
                    options: SettingsTab.allCases,
                    selection: $activeTab,
                    label: \.label
                )
            }
            .padding(.horizontal, 22)
            .padding(.vertical, 14)

            MailHairline()

            ScrollView {
                VStack(alignment: .leading, spacing: 0) {
                    switch activeTab {
                    case .appearance:
                        appearancePane(store: store)
                    case .signature:
                        signaturePane(store: store)
                    case .connection:
                        connectionPane(store: store)
                    }
                }
                .padding(.horizontal, 24)
                .padding(.vertical, 18)
            }
        }
        .frame(width: 500, height: 420)
        .background(MailTheme.elevatedSurface)
        .tint(MailTheme.subtleAccent)
        .background(SettingsWindowTagger())
        .onAppear {
            serverInput = store.auth.baseURL.absoluteString
        }
    }

    // MARK: - Appearance & Reading Pane

    private func appearancePane(store: MailStore) -> some View {
        @Bindable var store = store
        return VStack(alignment: .leading, spacing: 0) {
            settingsRow(title: "应用外观", subtitle: "暖纸浅色或暖黑暗房，立即作用于主窗") {
                MailSegmentedControl(
                    options: MailAppearanceMode.allCases,
                    selection: $store.appearanceMode,
                    label: \.label,
                    compact: true
                )
            }

            MailHairline()

            settingsRow(title: "邮件列表密度", subtitle: "调节每行摘要行数与垂直呼吸感") {
                MailSegmentedControl(
                    options: MailListDensity.allCases,
                    selection: $store.listDensity,
                    label: \.label,
                    compact: true
                )
            }

            MailHairline()

            settingsRow(title: "列表发件人头像", subtitle: "在邮件列表左侧显示克制首字母圆标") {
                Toggle("", isOn: $store.showListAvatars)
                    .labelsHidden()
                    .toggleStyle(.switch)
                    .controlSize(.small)
            }

            MailHairline()

            settingsRow(title: "默认正文底色", subtitle: "遇复杂浅色账单可在单封邮件菜单一键切原纸白") {
                MailSegmentedControl(
                    options: MailReaderTheme.allCases,
                    selection: $store.readerTheme,
                    label: \.label,
                    compact: true
                )
            }

            MailHairline()

            settingsRow(title: "阅读正文字号", subtitle: "也可使用 ⌘+ / ⌘- / ⌘0 随时缩放") {
                HStack(spacing: 6) {
                    Button {
                        store.adjustFontScale(delta: -0.1)
                    } label: {
                        Image(systemName: "minus")
                    }
                    .buttonStyle(MailIconActionButtonStyle(diameter: 24))

                    Text("\(Int((store.readerFontScale * 100).rounded()))%")
                        .font(.system(size: 12, weight: .medium).monospacedDigit())
                        .foregroundStyle(MailTheme.inkPrimary)
                        .frame(width: 42)

                    Button {
                        store.adjustFontScale(delta: 0.1)
                    } label: {
                        Image(systemName: "plus")
                    }
                    .buttonStyle(MailIconActionButtonStyle(diameter: 24))

                    if abs(store.readerFontScale - 1.0) > 0.01 {
                        Button("重置") { store.resetFontScale() }
                            .buttonStyle(MailGhostButtonStyle(compact: true))
                    }
                }
            }
        }
    }

    // MARK: - Signature Pane

    private func signaturePane(store: MailStore) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text("签名适用账号")
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(MailTheme.inkPrimary)
                    Text(signatureTargetAccount == "__global__"
                         ? "未设专属签名的账号自动使用此全局签名"
                         : "留空时自动回落使用全局默认签名")
                        .font(.system(size: 11.5))
                        .foregroundStyle(MailTheme.inkMuted)
                }

                Spacer()

                if !store.accounts.isEmpty {
                    Menu {
                        Button {
                            signatureTargetAccount = "__global__"
                        } label: {
                            Label("全局默认签名", systemImage: signatureTargetAccount == "__global__" ? "checkmark" : "")
                        }
                        Divider()
                        ForEach(store.accounts) { acct in
                            let key = acct.email.lowercased()
                            Button {
                                signatureTargetAccount = key
                            } label: {
                                Label("\(acct.shortName)（\(acct.email)）", systemImage: signatureTargetAccount == key ? "checkmark" : "")
                            }
                        }
                    } label: {
                        HStack(spacing: 5) {
                            Text(selectedSignatureAccountLabel(store: store))
                                .font(.system(size: 12, weight: .medium))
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
                }
            }

            MailHairline()

            TextEditor(text: signatureBinding)
                .font(.system(size: 13))
                .foregroundStyle(MailTheme.inkPrimary)
                .scrollContentBackground(.hidden)
                .frame(height: 160)
                .padding(10)
                .background(MailTheme.canvas, in: RoundedRectangle(cornerRadius: 8, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .strokeBorder(MailTheme.hairline, lineWidth: 0.5)
                )

            Text("新建、回复、转发与底部快捷回复时会自动附带在正文末尾。")
                .font(.system(size: 11.5))
                .foregroundStyle(MailTheme.inkMuted)
        }
    }

    private func selectedSignatureAccountLabel(store: MailStore) -> String {
        if signatureTargetAccount == "__global__" { return "全局默认签名" }
        if let found = store.accounts.first(where: { $0.email.lowercased() == signatureTargetAccount }) {
            return found.shortName
        }
        return signatureTargetAccount
    }

    // MARK: - Connection & Cache Pane

    private func connectionPane(store: MailStore) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 8) {
                Text("箱庭服务器地址")
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(MailTheme.inkPrimary)
                HStack(spacing: 8) {
                    TextField("https://hakoniwa.example.com", text: $serverInput)
                        .textFieldStyle(.plain)
                        .font(.system(size: 12.5).monospaced())
                        .foregroundStyle(MailTheme.inkPrimary)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 6.5)
                        .background(MailTheme.canvas, in: RoundedRectangle(cornerRadius: 7, style: .continuous))
                        .overlay(
                            RoundedRectangle(cornerRadius: 7, style: .continuous)
                                .strokeBorder(MailTheme.hairline, lineWidth: 0.5)
                        )
                    Button("更新") {
                        Task { await store.updateServerURL(serverInput) }
                    }
                    .buttonStyle(MailPrimaryButtonStyle(size: .compact))
                }
                if let sess = store.auth.currentSession {
                    Text("当前会话：\(sess.method.displayName)\(sess.deviceName.map { " · \($0)" } ?? "")")
                        .font(.system(size: 11.5))
                        .foregroundStyle(MailTheme.inkMuted)
                }
            }
            .padding(.bottom, 16)

            MailHairline()

            settingsRow(title: "本地离线缓存", subtitle: "清理已缓存列表与正文，保留本地未同步草稿与旗标") {
                Button(clearedCacheNotice ? "已清空" : "清空缓存") {
                    Task {
                        await store.cache.clearAll(includeLocalDrafts: false)
                        store.measuredHTMLHeights.removeAll()
                        clearedCacheNotice = true
                        store.showToast("已清空离线缓存（本地未同步草稿与旗标已保留）")
                    }
                }
                .buttonStyle(MailCapsuleButtonStyle(size: .compact))
            }

            MailHairline()

            settingsRow(title: "登录状态", subtitle: "退出后会清除本机信箱登录凭证与缓存") {
                Button("退出登录") {
                    Task { await store.signOut() }
                }
                .buttonStyle(MailCapsuleButtonStyle(size: .compact, destructive: true))
            }
        }
    }

    private func settingsRow<Control: View>(
        title: String,
        subtitle: String,
        @ViewBuilder control: () -> Control
    ) -> some View {
        HStack(alignment: .center, spacing: 14) {
            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(MailTheme.inkPrimary)
                Text(subtitle)
                    .font(.system(size: 11.5))
                    .foregroundStyle(MailTheme.inkMuted)
                    .lineLimit(2)
            }
            Spacer(minLength: 10)
            control()
        }
        .padding(.vertical, 13)
    }

    private var signatureBinding: Binding<String> {
        Binding(
            get: {
                if signatureTargetAccount == "__global__" {
                    return store.mailSignature
                }
                return store.signaturesByAccount[signatureTargetAccount] ?? ""
            },
            set: { newValue in
                if signatureTargetAccount == "__global__" {
                    store.mailSignature = newValue
                } else {
                    store.setSignature(newValue, for: signatureTargetAccount)
                }
            }
        )
    }
}

/// 兼容别名，避免外部遗留引用断裂
typealias SettingsSheetView = MailSettingsView

/// 给原生 Settings 窗口打标，确保主窗本地快捷键监视器绝不劫持设置窗键盘输入
private struct SettingsWindowTagger: NSViewRepresentable {
    func makeNSView(context: Context) -> NSView {
        let v = NSView()
        DispatchQueue.main.async {
            v.window?.contentView?.identifier = NSUserInterfaceItemIdentifier("hkmail-settings-root")
        }
        return v
    }

    func updateNSView(_ nsView: NSView, context: Context) {
        nsView.window?.contentView?.identifier = NSUserInterfaceItemIdentifier("hkmail-settings-root")
    }
}
