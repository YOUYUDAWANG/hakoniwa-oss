import SwiftUI

struct ShieldSheetView: View {
    @Environment(MailStore.self) private var store
    @Environment(\.dismiss) private var dismiss

    @State private var overview: MailShieldOverview?
    @State private var isLoading = true
    @State private var errorMessage: String?
    @State private var sweepPreview: MailTriageSweepResult?
    @State private var sweepBusy = false
    @State private var searchQuery = ""

    private var normalizedQuery: String {
        searchQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    }

    private func filteredRoutes(from list: [MailSenderRoute]) -> [MailSenderRoute] {
        guard !normalizedQuery.isEmpty else { return list }
        return list.filter { r in
            r.displayName.lowercased().contains(normalizedQuery)
                || r.matchValue.lowercased().contains(normalizedQuery)
                || r.routeLabel.lowercased().contains(normalizedQuery)
        }
    }

    private func filteredAttention(from list: [MailAttentionRule]) -> [MailAttentionRule] {
        guard !normalizedQuery.isEmpty else { return list }
        return list.filter { r in
            r.targetDisplay.lowercased().contains(normalizedQuery)
                || r.kindLabel.lowercased().contains(normalizedQuery)
                || r.note.lowercased().contains(normalizedQuery)
        }
    }

    private func filteredTrustedImages(from list: [MailTrustedImageSender]) -> [MailTrustedImageSender] {
        guard !normalizedQuery.isEmpty else { return list }
        return list.filter { $0.senderKey.lowercased().contains(normalizedQuery) }
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Text("邮件护盾与智能分流")
                    .font(.system(size: 16, weight: .semibold))
                    .tracking(-0.2)
                    .foregroundStyle(MailTheme.inkPrimary)
                Spacer()
                Button("完成") { dismiss() }
                    .buttonStyle(MailPrimaryButtonStyle(size: .compact))
            }
            .padding(.horizontal, 24)
            .padding(.vertical, 15)

            MailHairline()

            if isLoading && overview == nil {
                VStack(spacing: 8) {
                    Spacer()
                    ProgressView().controlSize(.small)
                    Text("正在加载护盾状态…")
                        .font(.system(size: 12.5))
                        .foregroundStyle(MailTheme.inkSecondary)
                    Spacer()
                }
            } else if let err = errorMessage, overview == nil {
                VStack(spacing: 10) {
                    Spacer()
                    Text(err).font(.system(size: 12.5)).foregroundStyle(MailTheme.danger)
                    Button("重试") { Task { await reload() } }
                        .buttonStyle(MailPrimaryButtonStyle(size: .compact))
                    Spacer()
                }
            } else if let data = overview {
                let routes = filteredRoutes(from: data.senderRoutes)
                let attention = filteredAttention(from: data.attentionRules)
                let trusted = filteredTrustedImages(from: data.trustedImageSenders)

                ScrollView {
                    VStack(alignment: .leading, spacing: 22) {
                        // 无框大数字 + 小灰标签（去厚重灰统计卡片套娃）
                        VStack(spacing: 14) {
                            HStack(spacing: 0) {
                                statColumn(value: data.stats.focusThreads, label: "值得看")
                                MailHairline(axis: .vertical).frame(height: 36)
                                statColumn(value: data.stats.bundleThreads, label: "自动聚合")
                                    .padding(.leading, 22)
                                MailHairline(axis: .vertical).frame(height: 36)
                                statColumn(value: data.stats.archivedNoiseThreads, label: "分流存档")
                                    .padding(.leading, 22)
                            }
                            MailHairline()
                        }

                        // 一键智能筛查
                        VStack(alignment: .leading, spacing: 10) {
                            Text("一键智能筛查")
                                .font(.system(size: 12, weight: .semibold))
                                .foregroundStyle(MailTheme.inkMuted)

                            HStack(spacing: 8) {
                                Button {
                                    Task { await runSweep(mode: "smart", dryRun: true) }
                                } label: {
                                    Label("扫描高频自动平台", systemImage: "sparkles")
                                }
                                .buttonStyle(MailPrimaryButtonStyle(size: .compact))
                                .disabled(sweepBusy)

                                Button {
                                    Task { await runSweep(mode: "read_noise", dryRun: true) }
                                } label: {
                                    Label("收起已读低价值通知", systemImage: "archivebox")
                                }
                                .buttonStyle(MailCapsuleButtonStyle(size: .compact))
                                .disabled(sweepBusy)

                                if sweepBusy { ProgressView().controlSize(.mini) }
                            }

                            if let prev = sweepPreview {
                                sweepPreviewStrip(prev)
                            }
                        }

                        // 规则实时搜索栏
                        HStack(spacing: 8) {
                            Image(systemName: "magnifyingglass")
                                .font(.system(size: 12))
                                .foregroundStyle(MailTheme.inkMuted)
                            TextField("搜索发件人、域名或规则…", text: $searchQuery)
                                .textFieldStyle(.plain)
                                .font(.system(size: 12.5))
                                .foregroundStyle(MailTheme.inkPrimary)
                            if !searchQuery.isEmpty {
                                Button { searchQuery = "" } label: {
                                    Image(systemName: "xmark.circle.fill")
                                        .font(.system(size: 12))
                                        .foregroundStyle(MailTheme.inkMuted)
                                }
                                .buttonStyle(.plain)
                            }
                        }
                        .padding(.horizontal, 12)
                        .padding(.vertical, 7)
                        .background(MailTheme.canvas, in: Capsule(style: .continuous))
                        .overlay(
                            Capsule(style: .continuous)
                                .strokeBorder(MailTheme.hairline, lineWidth: 0.5)
                        )

                        // 发件人分流规则（改为直接 Menu 选择，告别盲猜循环按钮）
                        VStack(alignment: .leading, spacing: 6) {
                            HStack(spacing: 6) {
                                Text("发件人分流规则")
                                    .font(.system(size: 12, weight: .semibold))
                                    .foregroundStyle(MailTheme.inkMuted)
                                Text("\(routes.count)")
                                    .font(.system(size: 11).monospacedDigit())
                                    .foregroundStyle(MailTheme.inkMuted)
                            }

                            if routes.isEmpty {
                                Text(normalizedQuery.isEmpty
                                     ? "读信时在「⋯」菜单设置发件人分流规则后会记在这里，随时可改可撤。"
                                     : "没有匹配「\(searchQuery)」的分流规则。")
                                    .font(.system(size: 12))
                                    .foregroundStyle(MailTheme.inkSecondary)
                                    .padding(.vertical, 6)
                            } else {
                                VStack(spacing: 0) {
                                    ForEach(routes) { r in
                                        HStack(spacing: 10) {
                                            VStack(alignment: .leading, spacing: 2) {
                                                Text(r.displayName)
                                                    .font(.system(size: 13, weight: .medium))
                                                    .foregroundStyle(MailTheme.inkPrimary)
                                                Text("\(r.matchValue)\(r.hitCount > 0 ? " · 已分流 \(r.hitCount)" : "")")
                                                    .font(.system(size: 11.5).monospacedDigit())
                                                    .foregroundStyle(MailTheme.inkMuted)
                                            }
                                            Spacer()

                                            routePickerMenu(for: r)

                                            Button {
                                                Task { await deleteRoute(r) }
                                            } label: {
                                                Image(systemName: "trash")
                                            }
                                            .buttonStyle(MailIconActionButtonStyle(destructive: true, diameter: 24))
                                            .help("删除此规则")
                                        }
                                        .padding(.vertical, 9)
                                        MailHairline()
                                    }
                                }
                            }
                        }

                        // 注意力静音与放行规则
                        VStack(alignment: .leading, spacing: 6) {
                            HStack(spacing: 6) {
                                Text("注意力静音与放行")
                                    .font(.system(size: 12, weight: .semibold))
                                    .foregroundStyle(MailTheme.inkMuted)
                                Text("\(attention.count)")
                                    .font(.system(size: 11).monospacedDigit())
                                    .foregroundStyle(MailTheme.inkMuted)
                            }

                            if attention.isEmpty {
                                Text(normalizedQuery.isEmpty ? "暂无注意力规则。" : "没有匹配的注意力规则。")
                                    .font(.system(size: 12))
                                    .foregroundStyle(MailTheme.inkSecondary)
                                    .padding(.vertical, 6)
                            } else {
                                VStack(spacing: 0) {
                                    ForEach(attention) { r in
                                        HStack {
                                            VStack(alignment: .leading, spacing: 2) {
                                                Text("\(r.kindLabel) · \(r.targetDisplay)")
                                                    .font(.system(size: 13, weight: .medium))
                                                    .foregroundStyle(MailTheme.inkPrimary)
                                                if !r.note.isEmpty {
                                                    Text(r.note)
                                                        .font(.system(size: 11.5))
                                                        .foregroundStyle(MailTheme.inkMuted)
                                                }
                                            }
                                            Spacer()
                                            Button("停用") {
                                                Task { await deleteAttention(r) }
                                            }
                                            .buttonStyle(MailGhostButtonStyle(destructive: true, compact: true))
                                        }
                                        .padding(.vertical, 8)
                                        MailHairline()
                                    }
                                }
                            }
                        }

                        // 图片信任名单
                        VStack(alignment: .leading, spacing: 6) {
                            HStack(spacing: 6) {
                                Text("图片自动加载信任名单")
                                    .font(.system(size: 12, weight: .semibold))
                                    .foregroundStyle(MailTheme.inkMuted)
                                Text("\(trusted.count)")
                                    .font(.system(size: 11).monospacedDigit())
                                    .foregroundStyle(MailTheme.inkMuted)
                            }

                            if trusted.isEmpty {
                                Text(normalizedQuery.isEmpty
                                     ? "所有外部图片默认拦截防追踪，仅你信任过的发件人会经隐私代理自动显示。"
                                     : "没有匹配的图片信任记录。")
                                    .font(.system(size: 12))
                                    .foregroundStyle(MailTheme.inkSecondary)
                                    .padding(.vertical, 6)
                            } else {
                                VStack(spacing: 0) {
                                    ForEach(trusted) { it in
                                        HStack {
                                            Text(it.senderKey)
                                                .font(.system(size: 12.5))
                                                .foregroundStyle(MailTheme.inkPrimary)
                                            Spacer()
                                            Button("撤销信任") {
                                                Task { await untrustImage(it.senderKey) }
                                            }
                                            .buttonStyle(MailGhostButtonStyle(compact: true))
                                        }
                                        .padding(.vertical, 7)
                                        MailHairline()
                                    }
                                }
                            }
                        }
                    }
                    .padding(24)
                }
            }
        }
        .frame(width: 660, height: 620)
        .background(MailTheme.elevatedSurface)
        .task { await reload() }
    }

    private func statColumn(value: Int, label: String) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text("\(value)")
                .font(.system(size: 28, weight: .semibold).monospacedDigit())
                .tracking(-0.5)
                .foregroundStyle(MailTheme.inkPrimary)
            Text(label)
                .font(.system(size: 11.5))
                .foregroundStyle(MailTheme.inkMuted)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func routePickerMenu(for r: MailSenderRoute) -> some View {
        let currentLabel: String = {
            if r.route == "archive" {
                return r.allowUrgent ? "留要紧·其余存档" : "全部存档"
            }
            return r.routeLabel
        }()

        return Menu {
            Button {
                Task { await setRoute(r, route: "focus", allowUrgent: true) }
            } label: {
                Label("直达「值得看」", systemImage: r.route == "focus" ? "checkmark" : "")
            }

            Button {
                Task { await setRoute(r, route: "bundle", allowUrgent: false) }
            } label: {
                Label("归入「自动聚合」", systemImage: r.route == "bundle" ? "checkmark" : "")
            }

            Button {
                Task { await setRoute(r, route: "archive", allowUrgent: true) }
            } label: {
                Label("留要紧 · 其余存档", systemImage: (r.route == "archive" && r.allowUrgent) ? "checkmark" : "")
            }

            Button {
                Task { await setRoute(r, route: "archive", allowUrgent: false) }
            } label: {
                Label("全部存档", systemImage: (r.route == "archive" && !r.allowUrgent) ? "checkmark" : "")
            }
        } label: {
            HStack(spacing: 4) {
                Text(currentLabel)
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundStyle(MailTheme.inkPrimary)
                Image(systemName: "chevron.down")
                    .font(.system(size: 8.5, weight: .semibold))
                    .foregroundStyle(MailTheme.inkMuted)
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 4.5)
            .background(MailTheme.subtleFill, in: Capsule(style: .continuous))
            .overlay(
                Capsule(style: .continuous)
                    .strokeBorder(MailTheme.hairline, lineWidth: 0.5)
            )
        }
        .menuStyle(.borderlessButton)
        .menuIndicator(.hidden)
    }

    private func sweepPreviewStrip(_ prev: MailTriageSweepResult) -> some View {
        let count = prev.mode == "read_noise" ? prev.affected : prev.archivedNoise
        return VStack(alignment: .leading, spacing: 9) {
            if count == 0 && prev.platforms.isEmpty {
                Text("当前很干净，没有待清理的高频自动噪声。")
                    .font(.system(size: 12.5))
                    .foregroundStyle(MailTheme.inkSecondary)
            } else {
                Text(prev.mode == "read_noise"
                     ? "扫到 \(prev.affected) 组已读且无待办的自动通知，可一键收进「分流存档」。"
                     : "扫到 \(prev.platforms.count) 个高频自动平台：预计将 \(prev.archivedNoise) 组常规通知归入「分流存档」，保留 \(prev.keptFocus) 组需处理事项。")
                    .font(.system(size: 12.5))
                    .foregroundStyle(MailTheme.inkPrimary)

                if !prev.platforms.isEmpty {
                    FlowLayout(spacing: 6) {
                        ForEach(prev.platforms.prefix(10)) { p in
                            Text("\(p.displayName) · \(p.shownCount)")
                                .font(.system(size: 11).monospacedDigit())
                                .foregroundStyle(MailTheme.inkSecondary)
                                .padding(.horizontal, 8)
                                .padding(.vertical, 3)
                                .background(MailTheme.subtleFill, in: Capsule())
                        }
                    }
                }

                HStack(spacing: 8) {
                    Button("确认执行") {
                        Task { await runSweep(mode: prev.mode, dryRun: false) }
                    }
                    .buttonStyle(MailPrimaryButtonStyle(size: .compact))

                    Button("先不了") { sweepPreview = nil }
                        .buttonStyle(MailGhostButtonStyle(compact: true))
                }
            }
        }
        .padding(.leading, 12)
        .padding(.vertical, 6)
        .overlay(alignment: .leading) {
            Rectangle().fill(MailTheme.subtleAccent).frame(width: 2)
        }
    }

    private func reload() async {
        isLoading = true
        errorMessage = nil
        defer { isLoading = false }
        do {
            overview = try await store.api.fetchShieldOverview()
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    private func runSweep(mode: String, dryRun: Bool) async {
        sweepBusy = true
        defer { sweepBusy = false }
        do {
            let res = try await store.api.triageSweep(mode: mode, dryRun: dryRun)
            if dryRun {
                sweepPreview = res
            } else {
                sweepPreview = nil
                store.showToast(mode == "read_noise"
                                ? "已归档 \(res.affected) 组已读自动通知"
                                : "已新建 \(res.rulesCount) 条分流规则并归档 \(res.archivedNoise) 组")
                await reload()
                await store.loadThreads(fresh: false, silent: true)
            }
        } catch {
            store.showToast(error.localizedDescription, isError: true)
        }
    }

    private func setRoute(_ r: MailSenderRoute, route: String, allowUrgent: Bool) async {
        do {
            try await store.api.applySenderRoute(
                matchType: r.matchType,
                matchValue: r.matchValue,
                displayName: r.displayName,
                route: route,
                allowUrgent: allowUrgent,
                source: "user"
            )
            await reload()
            await store.loadThreads(fresh: false, silent: true)
        } catch {
            store.showToast(error.localizedDescription, isError: true)
        }
    }

    private func deleteRoute(_ r: MailSenderRoute) async {
        do {
            try await store.api.deleteSenderRoute(routeID: r.id)
            await reload()
            await store.loadThreads(fresh: false, silent: true)
        } catch {
            store.showToast(error.localizedDescription, isError: true)
        }
    }

    private func deleteAttention(_ r: MailAttentionRule) async {
        do {
            try await store.api.deleteAttentionRule(ruleID: r.id)
            await reload()
            await store.loadThreads(fresh: false, silent: true)
        } catch {
            store.showToast(error.localizedDescription, isError: true)
        }
    }

    private func untrustImage(_ sender: String) async {
        do {
            try await store.api.untrustImageSender(sender)
            await reload()
        } catch {
            store.showToast(error.localizedDescription, isError: true)
        }
    }
}
