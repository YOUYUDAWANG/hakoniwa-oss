import SwiftUI
import AppKit

enum HKMonitorTab: String, CaseIterable {
    case stats = "状态"
    case studio = "Studio"
    case processes = "进程"
    case menubar = "菜单栏"
}

enum HKProcessTarget: String, CaseIterable {
    case local = "本机"
    case studio = "Studio"
}

/// 箱庭原生本机监控与菜单栏收纳面板：
/// 对齐 user-taste：无框留白、纯文字页签、唯一薄荷绿强调色、一行一件事、零裁切。
struct HKSystemMonitorPopoverView: View {
    @ObservedObject var metrics: HKSystemMetrics
    @ObservedObject var moduleManager: HKModuleManager
    @ObservedObject var vault: MenuBarVaultModule
    @ObservedObject var music: MusicWidgetBridge
    var onClose: () -> Void
    var onResizeNeeded: () -> Void

    @State private var activeTab: HKMonitorTab = .stats
    @State private var processTarget: HKProcessTarget = .local
    @State private var copiedIP = false
    @State private var copiedStudioIP = false
    @State private var tokenExpanded = false
    @State private var expandedNodeId: String? = nil

    private let mintAccent = Color(red: 0.14, green: 0.68, blue: 0.50)
    private let warnAmber = Color(red: 0.88, green: 0.62, blue: 0.20)
    private let alertRed = Color(red: 0.88, green: 0.30, blue: 0.28)

    var body: some View {
        VStack(alignment: .leading, spacing: 13) {
            // 顶部极简页签栏（选中淡胶囊，一目了然）
            HStack(spacing: 3) {
                ForEach(HKMonitorTab.allCases, id: \.self) { tab in
                    let selected = activeTab == tab
                    Button {
                        switchTab(to: tab)
                    } label: {
                        HStack(spacing: 3.5) {
                            Text(tab.rawValue)
                                .font(.system(size: 11.5, weight: selected ? .semibold : .regular))
                                .foregroundStyle(selected ? .primary : .secondary)
                                .lineLimit(1)
                            if tab == .studio, let dotColor = studioTabAlertColor {
                                Circle()
                                    .fill(dotColor)
                                    .frame(width: 4.5, height: 4.5)
                            }
                            if tab == .menubar && vault.activeHiddenCount > 0 {
                                Text("\(vault.activeHiddenCount)")
                                    .font(.system(size: 9.5, weight: .semibold).monospacedDigit())
                                    .foregroundStyle(vault.isTemporarilyRevealed ? .secondary : mintAccent)
                                    .padding(.horizontal, 4.5)
                                    .padding(.vertical, 1)
                                    .background(Capsule().fill((vault.isTemporarilyRevealed ? Color.primary : mintAccent).opacity(0.14)))
                            }
                        }
                        .padding(.horizontal, 7.5)
                        .padding(.vertical, 4)
                        .background(Capsule().fill(selected ? Color.primary.opacity(0.10) : Color.clear))
                    }
                    .buttonStyle(.plain)
                    .fixedSize(horizontal: true, vertical: false)
                }

                Spacer(minLength: 4)

                if vault.isSupportedOnSystem {
                    if vault.activeHiddenCount > 0 {
                        Button {
                            vault.setTemporarilyRevealed(!vault.isTemporarilyRevealed)
                        } label: {
                            Text(vault.isTemporarilyRevealed ? "收回" : "临时展开")
                                .font(.system(size: 10, weight: .medium))
                                .foregroundStyle(vault.isTemporarilyRevealed ? mintAccent : .secondary)
                                .padding(.horizontal, 7)
                                .padding(.vertical, 3)
                                .background(Capsule().fill(Color.primary.opacity(0.07)))
                        }
                        .buttonStyle(.plain)
                        .fixedSize(horizontal: true, vertical: false)
                    } else {
                        Button {
                            vault.hideAllListedApps()
                        } label: {
                            Text("收纳其他")
                                .font(.system(size: 10, weight: .medium))
                                .foregroundStyle(mintAccent)
                                .padding(.horizontal, 7)
                                .padding(.vertical, 3)
                                .background(Capsule().fill(mintAccent.opacity(0.12)))
                        }
                        .buttonStyle(.plain)
                        .fixedSize(horizontal: true, vertical: false)
                        .help("一键隐藏其他第三方菜单栏图标")
                    }
                }
            }

            // 放歌时自动长出来的极简迷你听歌行（没放歌零占位）
            if activeTab == .stats && music.currentSnapshot.hasSong {
                miniMusicRow
                hairline
            }

            if activeTab == .stats {
                statsBody
            } else if activeTab == .studio {
                studioBody
            } else if activeTab == .processes {
                processesBody
            } else {
                HKMenuBarVaultManagerView(vault: vault, onClose: onClose)
            }

            hairline

            // 底栏：菜单栏样式 + 刷新频率 + 防休眠 + 打开箱庭
            HStack(spacing: 5) {
                HStack(spacing: 2) {
                    ForEach(HKBarDisplayMode.allCases, id: \.self) { mode in
                        let selected = metrics.displayMode == mode
                        Button {
                            withAnimation(.snappy(duration: 0.14)) {
                                metrics.displayMode = mode
                            }
                        } label: {
                            Text(mode.label)
                                .font(.system(size: 10, weight: selected ? .semibold : .regular))
                                .foregroundStyle(selected ? .primary : .secondary)
                                .padding(.horizontal, 5.5)
                                .padding(.vertical, 4)
                                .background(Capsule().fill(selected ? Color.primary.opacity(0.10) : Color.clear))
                        }
                        .buttonStyle(.plain)
                    }
                }

                Button {
                    let next: Double = metrics.refreshInterval == 1 ? 2 : (metrics.refreshInterval == 2 ? 3 : 1)
                    metrics.refreshInterval = next
                } label: {
                    Text("\(Int(metrics.refreshInterval))s")
                        .font(.system(size: 10.5, weight: .medium).monospacedDigit())
                        .foregroundStyle(.secondary)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 4)
                        .background(Capsule().fill(Color.primary.opacity(0.06)))
                }
                .buttonStyle(.plain)
                .help("切换刷新间隔 (1s / 2s / 3s)")

                Button {
                    withAnimation(.snappy(duration: 0.14)) {
                        metrics.toggleKeepAwake()
                    }
                } label: {
                    Image(systemName: metrics.keepAwakeEnabled ? "cup.and.saucer.fill" : "cup.and.saucer")
                        .font(.system(size: 10.5, weight: .medium))
                        .foregroundStyle(metrics.keepAwakeEnabled ? mintAccent : Color.secondary)
                        .padding(.horizontal, 7)
                        .padding(.vertical, 4)
                        .background(
                            Capsule().fill(metrics.keepAwakeEnabled ? mintAccent.opacity(0.14) : Color.primary.opacity(0.06))
                        )
                }
                .buttonStyle(.plain)
                .help(metrics.keepAwakeHelpText)

                Spacer(minLength: 4)

                Button {
                    onClose()
                    moduleManager.onOpenMainWindow?()
                } label: {
                    Text("打开箱庭")
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(.primary.opacity(0.88))
                        .padding(.horizontal, 9)
                        .padding(.vertical, 4)
                        .background(Capsule().fill(Color.primary.opacity(0.08)))
                }
                .buttonStyle(.plain)
            }
        }
        .padding(.horizontal, 18)
        .padding(.vertical, 15)
        .frame(width: 328)
        .fixedSize(horizontal: true, vertical: true)
        .onChange(of: music.currentSnapshot.hasSong) { _, _ in
            DispatchQueue.main.async { onResizeNeeded() }
        }
        .onChange(of: metrics.tokenFlow.nodes.count) { _, _ in
            DispatchQueue.main.async { onResizeNeeded() }
        }
        .onChange(of: metrics.studioDetail.available) { _, _ in
            DispatchQueue.main.async { onResizeNeeded() }
        }
        .onChange(of: expandedNodeId) { _, _ in
            DispatchQueue.main.async { onResizeNeeded() }
        }
    }

    private func switchTab(to tab: HKMonitorTab) {
        withAnimation(.snappy(duration: 0.14)) {
            activeTab = tab
        }
        if tab == .menubar {
            vault.refreshAppList(applyRestriction: false)
        }
        metrics.isProcessTabActive = (tab == .processes && processTarget == .local)
        metrics.isStudioDetailNeeded = (tab == .studio || (tab == .processes && processTarget == .studio))
        DispatchQueue.main.async { onResizeNeeded() }
    }

    private var studioTabAlertColor: Color? {
        if let studioNode = metrics.tokenFlow.nodes.first(where: { $0.id == "studio" }) {
            if studioNode.status == "offline" { return alertRed }
            if studioNode.status == "warn" { return warnAmber }
        }
        if metrics.studioDetail.available {
            if let hk = metrics.studioDetail.hakoniwa, !hk.healthy { return alertRed }
            if metrics.studioDetail.diskPct >= 88 { return warnAmber }
        }
        return nil
    }

    // MARK: - 状态页

    private var statsBody: some View {
        VStack(alignment: .leading, spacing: 11) {
            HStack(alignment: .top, spacing: 12) {
                speedColumn(
                    label: "下载",
                    parts: HKSystemMetrics.splitSpeed(metrics.downloadBps),
                    subtext: "峰值 \(HKSystemMetrics.compactSpeed(metrics.peakDownBps)) · 累 \(HKSystemMetrics.formatBytes(metrics.sessionDownBytes))",
                    dotColor: mintAccent
                )
                .frame(maxWidth: .infinity, alignment: .leading)

                speedColumn(
                    label: "上传",
                    parts: HKSystemMetrics.splitSpeed(metrics.uploadBps),
                    subtext: "峰值 \(HKSystemMetrics.compactSpeed(metrics.peakUpBps)) · 累 \(HKSystemMetrics.formatBytes(metrics.sessionUpBytes))",
                    dotColor: Color.primary.opacity(0.34)
                )
                .frame(maxWidth: .infinity, alignment: .leading)
            }

            HKSpeedSparkline(
                downPoints: metrics.downHistory,
                upPoints: metrics.upHistory,
                accent: mintAccent
            )
            .frame(height: 44)

            hairline

            VStack(spacing: 8.5) {
                vitalRow(
                    title: "CPU",
                    value: String(format: "%.0f%%", metrics.cpuUsage),
                    trailingTag: metrics.cpuTempC.map { String(format: "%.0f°", $0) },
                    trailingColor: tempColor(metrics.cpuTempC),
                    progress: metrics.cpuUsage / 100.0
                )
                .help(String(format: "用户 %.0f%% · 系统 %.0f%% · 负载 %.2f / %.2f", metrics.cpuUser, metrics.cpuSystem, metrics.loadAvg1m, metrics.loadAvg5m))

                vitalRow(
                    title: "GPU",
                    value: String(format: "%.0f%%", metrics.gpuUsage),
                    trailingTag: metrics.gpuTempC.map { String(format: "%.0f°", $0) },
                    trailingColor: tempColor(metrics.gpuTempC),
                    progress: metrics.gpuUsage / 100.0
                )
                .help(String(format: "GPU 显存占用 %.0f MB", metrics.gpuMemMB))

                vitalRow(
                    title: "内存",
                    value: String(format: "%.1f / %.0fG", metrics.memUsedGB, metrics.memTotalGB),
                    trailingTag: metrics.swapUsedGB >= 0.05
                        ? String(format: "交换 %.1fG", metrics.swapUsedGB)
                        : (metrics.memPressureText != "正常" ? metrics.memPressureText : nil),
                    trailingColor: metrics.memPressureText == "紧张"
                        ? Color(red: 0.88, green: 0.30, blue: 0.28)
                        : (metrics.memPressureText == "偏高" ? Color(red: 0.88, green: 0.62, blue: 0.20) : .secondary),
                    progress: metrics.memTotalGB > 0 ? metrics.memUsedGB / metrics.memTotalGB : 0
                )
                .help(String(format: "应用 %.1fG · 联动 %.1fG · 压缩 %.1fG · Swap %.2fG · 压力%@", metrics.memAppGB, metrics.memWiredGB, metrics.memCompressedGB, metrics.swapUsedGB, metrics.memPressureText))

                // 磁盘实时 IO + 剩余空间
                diskIORow

                // 整机功耗、风扇转速与系统负载
                thermalsRow

                // Token 实时流速（可点展开分源与订阅额度）
                tokenFlowRow

                // 多机脉搏（Mini / WSL / OCI / 网关）
                if !metrics.tokenFlow.nodes.isEmpty {
                    nodePulseRow
                }

                hairline

                // 网卡 IP + 电池健康/功率
                HStack(spacing: 6) {
                    Text(metrics.primaryInterface)
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(.secondary)

                    Button(action: copyIP) {
                        Text(copiedIP ? "已复制" : metrics.localIP)
                            .font(.system(size: 11).monospacedDigit())
                            .foregroundStyle(copiedIP ? mintAccent : .primary.opacity(0.78))
                    }
                    .buttonStyle(.plain)
                    .help("点击复制内网 IP")

                    Spacer(minLength: 6)

                    if metrics.hasBattery {
                        batterySummaryView
                    }
                }
            }
        }
    }

    private var thermalsRow: some View {
        let powerText = metrics.systemPowerW.map { String(format: "%.1fW", $0) } ?? "—"
        let fanText: String = {
            guard !metrics.fanRPMs.isEmpty else { return "—" }
            let maxRPM = metrics.fanRPMs.max() ?? 0
            if maxRPM < 100 { return "静音" }
            if metrics.fanRPMs.count >= 2 {
                return "\(metrics.fanRPMs[0])/\(metrics.fanRPMs[1])"
            }
            return "\(metrics.fanRPMs[0]) RPM"
        }()

        return HStack(spacing: 8) {
            Text("功耗")
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(.secondary)
                .frame(width: 34, alignment: .leading)

            Text(powerText)
                .font(.system(size: 11.5, weight: .semibold).monospacedDigit())
                .foregroundStyle(.primary.opacity(0.88))
                .lineLimit(1)

            HStack(spacing: 3) {
                Image(systemName: "fan")
                    .font(.system(size: 9.5, weight: .medium))
                    .foregroundStyle(.secondary)
                Text(fanText)
                    .font(.system(size: 11, weight: .medium).monospacedDigit())
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            }

            Spacer(minLength: 4)

            Text(String(format: "负载 %.1f", metrics.loadAvg1m))
                .font(.system(size: 10.5).monospacedDigit())
                .foregroundStyle(.secondary.opacity(0.82))
                .lineLimit(1)
        }
        .help("整机实时功耗 (SMC) · 左右风扇转速 (RPM) · 1 分钟系统平均负载")
    }

    private var batterySummaryView: some View {
        let powerHint: String = {
            if metrics.batteryExternalConnected, let aw = metrics.adapterWatts {
                return "\(aw)W"
            }
            if let bw = metrics.batteryPowerW {
                return String(format: "%.0fW", bw)
            }
            return ""
        }()
        let tooltip: String = {
            var parts: [String] = []
            if let h = metrics.batteryHealthPct { parts.append("健康 \(h)%") }
            if let c = metrics.batteryCycleCount { parts.append("\(c) 次循环") }
            if let bt = metrics.batteryTempC { parts.append(String(format: "电池 %.1f°C", bt)) }
            if let rem = metrics.batteryTimeRemainingMin, !metrics.batteryExternalConnected {
                parts.append("约剩 \(rem / 60)h\(rem % 60)m")
            }
            return parts.isEmpty ? "电池状态" : parts.joined(separator: " · ")
        }()

        return HStack(spacing: 4) {
            Image(systemName: metrics.batteryExternalConnected ? "bolt.fill" : "battery.100")
                .font(.system(size: 9.5, weight: .medium))
                .foregroundStyle(metrics.batteryCharging ? mintAccent : .secondary)
            Text("\(metrics.batteryPercent)%")
                .font(.system(size: 11, weight: .medium).monospacedDigit())
                .foregroundStyle(.secondary)
            if !powerHint.isEmpty {
                Text(powerHint)
                    .font(.system(size: 10.5).monospacedDigit())
                    .foregroundStyle(.secondary.opacity(0.76))
            }
        }
        .help(tooltip)
    }

    // MARK: - Mac Studio 详细监控页

    private var studioBody: some View {
        let sd = metrics.studioDetail
        let studioNode = metrics.tokenFlow.nodes.first(where: { $0.id == "studio" })
        let dotColor: Color = {
            if sd.available {
                if !sd.online { return alertRed }
                if let hk = sd.hakoniwa, !hk.healthy { return warnAmber }
                return mintAccent
            }
            if studioNode?.status == "online" { return mintAccent }
            if studioNode?.status == "warn" { return warnAmber }
            return alertRed
        }()
        let ageText: String = {
            guard sd.available else { return studioNode?.detail ?? "等待上报" }
            guard let age = sd.ageSec else { return sd.online ? "在线" : "离线" }
            if age <= 5 { return "刚刚" }
            if age < 60 { return "\(age)秒前" }
            if age < 3600 { return "\(age / 60)分钟前" }
            return "\(age / 3600)小时前"
        }()

        return VStack(alignment: .leading, spacing: 11) {
            // 顶部极简身份与在线行
            HStack(spacing: 6) {
                Circle()
                    .fill(dotColor)
                    .frame(width: 6, height: 6)

                Text("Mac Studio")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(.primary)

                if !sd.chip.isEmpty {
                    Text(sd.chip.replacingOccurrences(of: "Apple ", with: ""))
                        .font(.system(size: 10, weight: .medium))
                        .foregroundStyle(.secondary)
                }

                Spacer(minLength: 4)

                Text(ageText)
                    .font(.system(size: 10).monospacedDigit())
                    .foregroundStyle(sd.online || !sd.available ? Color.secondary.opacity(0.8) : alertRed)

                if sd.available && sd.localIP != "—" {
                    Button(action: copyStudioIP) {
                        Text(copiedStudioIP ? "已复制" : sd.localIP)
                            .font(.system(size: 10.5).monospacedDigit())
                            .foregroundStyle(copiedStudioIP ? mintAccent : .secondary)
                    }
                    .buttonStyle(.plain)
                    .help("点击复制 Mac Studio 内网 IP")
                }
            }

            if !sd.available {
                VStack(spacing: 6) {
                    Text("正在拉取 Mac Studio 实时遥测…")
                        .font(.system(size: 11.5))
                        .foregroundStyle(.secondary)
                    if let m = studioNode?.metrics {
                        Text(nodeMetricsOneLine(m, servicesSummary: studioNode?.servicesSummary ?? ""))
                            .font(.system(size: 10.5).monospacedDigit())
                            .foregroundStyle(.secondary.opacity(0.85))
                    }
                }
                .frame(maxWidth: .infinity, minHeight: 168, alignment: .center)
            } else {
                // Studio 实时网速与曲线
                HStack(alignment: .top, spacing: 12) {
                    speedColumn(
                        label: "下载",
                        parts: HKSystemMetrics.splitSpeed(sd.netDownBps),
                        subtext: "\(sd.netInterface) · 实时下行",
                        dotColor: mintAccent
                    )
                    .frame(maxWidth: .infinity, alignment: .leading)

                    speedColumn(
                        label: "上传",
                        parts: HKSystemMetrics.splitSpeed(sd.netUpBps),
                        subtext: "实时上行",
                        dotColor: Color.primary.opacity(0.34)
                    )
                    .frame(maxWidth: .infinity, alignment: .leading)
                }

                HKSpeedSparkline(
                    downPoints: sd.downHistory,
                    upPoints: sd.upHistory,
                    accent: mintAccent
                )
                .frame(height: 36)

                hairline

                VStack(spacing: 8) {
                    vitalRow(
                        title: "CPU",
                        value: String(format: "%.0f%%", sd.cpuPct),
                        trailingTag: sd.cpuTempC.map { String(format: "%.0f°", $0) },
                        trailingColor: tempColor(sd.cpuTempC),
                        progress: sd.cpuPct / 100.0
                    )
                    .help(String(format: "用户 %.0f%% · 系统 %.0f%% · 负载 %.2f / %.2f", sd.cpuUserPct, sd.cpuSysPct, sd.load1m, sd.load5m))

                    vitalRow(
                        title: "GPU",
                        value: String(format: "%.0f%%", sd.gpuPct),
                        trailingTag: sd.gpuTempC.map { String(format: "%.0f°", $0) },
                        trailingColor: tempColor(sd.gpuTempC),
                        progress: sd.gpuPct / 100.0
                    )
                    .help(String(format: "GPU 显存占用 %.0f MB", sd.gpuMemMB))

                    vitalRow(
                        title: "内存",
                        value: String(format: "%.1f / %.0fG", sd.memUsedGB, sd.memTotalGB),
                        trailingTag: sd.swapUsedGB >= 0.1
                            ? String(format: "交换 %.1fG", sd.swapUsedGB)
                            : (sd.memPressure != "正常" ? sd.memPressure : nil),
                        trailingColor: sd.memPressure == "紧张"
                            ? alertRed
                            : (sd.memPressure == "偏高" ? warnAmber : .secondary),
                        progress: sd.memTotalGB > 0 ? sd.memUsedGB / sd.memTotalGB : 0
                    )
                    .help(String(format: "应用 %.1fG · 联动 %.1fG · 压缩 %.1fG · Swap %.2fG · 压力%@", sd.memAppGB, sd.memWiredGB, sd.memCompressedGB, sd.swapUsedGB, sd.memPressure))

                    // Studio 磁盘读写 IO + 主盘剩余
                    studioDiskRow(sd)

                    // Studio 多卷剩余空间（内置盘 / 写真等）
                    if !sd.volumes.isEmpty {
                        studioVolumesRow(sd.volumes)
                    }

                    // Studio 功耗、双风扇与负载
                    studioThermalsRow(sd)
                }

                // Studio 专属业务脉搏（本地模型 / 箱庭服务 / Kettu）
                if sd.llm != nil || sd.hakoniwa != nil || sd.kettu != nil {
                    hairline
                    studioServicesSection(sd)
                }
            }
        }
    }

    private func studioDiskRow(_ sd: HKHostDetailSnapshot) -> some View {
        let writeHigh = sd.diskWriteBps >= 80 * 1_048_576
        let freeColor: Color = sd.diskPct >= 88 ? alertRed : (sd.diskPct >= 78 ? warnAmber : .secondary)
        return HStack(spacing: 8) {
            Text("磁盘")
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(.secondary)
                .frame(width: 34, alignment: .leading)

            HStack(spacing: 8) {
                Text("读 \(HKSystemMetrics.compactSpeed(sd.diskReadBps))")
                    .foregroundStyle(.primary.opacity(0.76))
                Text("写 \(HKSystemMetrics.compactSpeed(sd.diskWriteBps))")
                    .foregroundStyle(writeHigh ? alertRed : .primary.opacity(0.88))
            }
            .font(.system(size: 11.5, weight: .semibold).monospacedDigit())
            .lineLimit(1)

            Spacer(minLength: 4)

            if sd.diskTotalGB > 0 {
                Text(String(format: "剩 %.0fG", sd.diskFreeGB))
                    .font(.system(size: 11, weight: sd.diskPct >= 80 ? .semibold : .regular).monospacedDigit())
                    .foregroundStyle(freeColor)
                    .lineLimit(1)
            }
        }
    }

    private func studioVolumesRow(_ volumes: [HKHostVolume]) -> some View {
        HStack(spacing: 8) {
            Color.clear.frame(width: 34, height: 1)
            HStack(spacing: 10) {
                ForEach(volumes.prefix(3)) { vol in
                    let c: Color = vol.usedPct >= 88 ? alertRed : (vol.usedPct >= 78 ? warnAmber : .secondary)
                    HStack(spacing: 3) {
                        Text(vol.name)
                            .foregroundStyle(.secondary.opacity(0.85))
                        Text(String(format: "%.0f%%", vol.usedPct))
                            .fontWeight(vol.usedPct >= 78 ? .semibold : .medium)
                            .foregroundStyle(c)
                        Text(String(format: "剩%.0fG", vol.freeGB))
                            .foregroundStyle(.secondary.opacity(0.75))
                    }
                    .font(.system(size: 10).monospacedDigit())
                    .lineLimit(1)
                    .help(String(format: "%@（%@）：剩 %.1fG / %.1fG（已用 %.1f%%）", vol.name, vol.mount, vol.freeGB, vol.totalGB, vol.usedPct))
                }
            }
            Spacer(minLength: 0)
        }
        .padding(.top, -3)
    }

    private func studioThermalsRow(_ sd: HKHostDetailSnapshot) -> some View {
        let powerText = sd.systemPowerW.map { String(format: "%.1fW", $0) } ?? "—"
        let fanText: String = {
            guard !sd.fanRPMs.isEmpty else { return "—" }
            let maxRPM = sd.fanRPMs.max() ?? 0
            if maxRPM < 100 { return "静音" }
            if sd.fanRPMs.count >= 2 { return "\(sd.fanRPMs[0])/\(sd.fanRPMs[1])" }
            return "\(sd.fanRPMs[0]) RPM"
        }()

        return HStack(spacing: 8) {
            Text("功耗")
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(.secondary)
                .frame(width: 34, alignment: .leading)

            Text(powerText)
                .font(.system(size: 11.5, weight: .semibold).monospacedDigit())
                .foregroundStyle(.primary.opacity(0.88))
                .lineLimit(1)

            HStack(spacing: 3) {
                Image(systemName: "fan")
                    .font(.system(size: 9.5, weight: .medium))
                    .foregroundStyle(.secondary)
                Text(fanText)
                    .font(.system(size: 11, weight: .medium).monospacedDigit())
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            }

            Spacer(minLength: 4)

            Text(String(format: "负载 %.1f", sd.load1m))
                .font(.system(size: 10.5).monospacedDigit())
                .foregroundStyle(.secondary.opacity(0.82))
                .lineLimit(1)
        }
        .help(String(format: "Mac Studio 整机功耗 · 风扇转速 · 负载 %.2f / %.2f", sd.load1m, sd.load5m))
    }

    private func studioServicesSection(_ sd: HKHostDetailSnapshot) -> some View {
        VStack(alignment: .leading, spacing: 6.5) {
            if let llm = sd.llm {
                HStack(spacing: 8) {
                    Text("模型")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(.secondary)
                        .frame(width: 34, alignment: .leading)

                    Circle()
                        .fill(llm.online ? (llm.busySlots > 0 ? mintAccent : mintAccent.opacity(0.75)) : alertRed)
                        .frame(width: 5.5, height: 5.5)

                    Text(llm.name)
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(.primary.opacity(0.88))
                        .lineLimit(1)

                    Spacer(minLength: 4)

                    Text(llm.detail.isEmpty ? (llm.online ? "在线" : "离线") : llm.detail)
                        .font(.system(size: 10.5, weight: llm.busySlots > 0 ? .semibold : .regular).monospacedDigit())
                        .foregroundStyle(llm.online ? (llm.busySlots > 0 ? mintAccent : .secondary) : alertRed)
                        .lineLimit(1)
                }
            }

            if sd.hakoniwa != nil || sd.kettu != nil {
                HStack(spacing: 8) {
                    Text("服务")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(.secondary)
                        .frame(width: 34, alignment: .leading)

                    if let hk = sd.hakoniwa {
                        HStack(spacing: 4) {
                            Circle()
                                .fill(hk.healthy ? mintAccent : alertRed)
                                .frame(width: 5.5, height: 5.5)
                            if hk.healthy {
                                Text("箱庭 \(hk.okCount)/\(hk.totalCount)")
                                    .foregroundStyle(.primary.opacity(0.85))
                            } else {
                                Text(hk.failed.isEmpty ? "箱庭 \(hk.okCount)/\(hk.totalCount)" : "异常: \(hk.failed.prefix(2).joined(separator: "·"))")
                                    .foregroundStyle(alertRed)
                            }
                        }
                        .font(.system(size: 11, weight: hk.healthy ? .medium : .semibold).monospacedDigit())
                        .lineLimit(1)
                        .help(hk.healthy ? "网关/核心/书箱/影厅/音栖/看图/邮件/PG 全部在线" : "离线服务：\(hk.failed.joined(separator: "、"))")
                    }

                    Spacer(minLength: 4)

                    if let kt = sd.kettu {
                        Button {
                            processTarget = .studio
                            switchTab(to: .processes)
                        } label: {
                            HStack(spacing: 4) {
                                Circle()
                                    .fill(kt.workerOnline ? mintAccent : warnAmber)
                                    .frame(width: 5, height: 5)
                                Text("Kettu · \(kt.activeSessions) 路")
                                    .font(.system(size: 10.5, weight: .medium).monospacedDigit())
                                    .foregroundStyle(.secondary)
                            }
                        }
                        .buttonStyle(.plain)
                        .help("点击查看 Mac Studio 进程排行")
                    }
                }
            }
        }
    }

    private func copyStudioIP() {
        let ip = metrics.studioDetail.localIP
        guard ip != "—" && !ip.isEmpty else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(ip, forType: .string)
        withAnimation(.snappy(duration: 0.12)) { copiedStudioIP = true }
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.4) {
            withAnimation(.snappy(duration: 0.12)) { copiedStudioIP = false }
        }
    }

    // MARK: - 进程页（按需采样 Top 8，支持本机 / Studio 切换）

    private var processesBody: some View {
        let isStudio = processTarget == .studio
        let list: [HKProcessSample] = {
            if isStudio {
                return metrics.processSortMode == .cpu
                    ? metrics.studioDetail.topProcessesByCPU
                    : metrics.studioDetail.topProcessesByMem
            }
            return metrics.topProcesses
        }()
        let loadVal = isStudio ? metrics.studioDetail.load1m : metrics.loadAvg1m

        return VStack(alignment: .leading, spacing: 9) {
            HStack(spacing: 5) {
                // 本机 / Studio 轻量切换
                HStack(spacing: 2) {
                    ForEach(HKProcessTarget.allCases, id: \.self) { target in
                        let selected = processTarget == target
                        Button {
                            withAnimation(.snappy(duration: 0.14)) {
                                processTarget = target
                            }
                            metrics.isProcessTabActive = (target == .local)
                            metrics.isStudioDetailNeeded = (target == .studio)
                        } label: {
                            Text(target.rawValue)
                                .font(.system(size: 10, weight: selected ? .semibold : .regular))
                                .foregroundStyle(selected ? .primary : .secondary)
                                .padding(.horizontal, 6.5)
                                .padding(.vertical, 3)
                                .background(Capsule().fill(selected ? Color.primary.opacity(0.10) : Color.clear))
                        }
                        .buttonStyle(.plain)
                    }
                }
                .padding(1.5)
                .background(Capsule().fill(Color.primary.opacity(0.045)))

                ForEach(HKProcessSortMode.allCases, id: \.self) { mode in
                    let selected = metrics.processSortMode == mode
                    Button {
                        withAnimation(.snappy(duration: 0.14)) {
                            metrics.processSortMode = mode
                        }
                    } label: {
                        Text(mode == .cpu ? "CPU" : "内存")
                            .font(.system(size: 10, weight: selected ? .semibold : .regular))
                            .foregroundStyle(selected ? .primary : .secondary)
                            .padding(.horizontal, 6.5)
                            .padding(.vertical, 3.5)
                            .background(Capsule().fill(selected ? Color.primary.opacity(0.10) : Color.primary.opacity(0.04)))
                    }
                    .buttonStyle(.plain)
                }

                Spacer(minLength: 2)

                Text(String(format: "负载 %.1f", loadVal))
                    .font(.system(size: 10).monospacedDigit())
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            }

            if list.isEmpty {
                Text(isStudio ? "正在拉取 Studio 进程…" : "正在采样进程…")
                    .font(.system(size: 11.5))
                    .foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, minHeight: 196, alignment: .center)
            } else {
                VStack(spacing: 6) {
                    ForEach(list) { proc in
                        HStack(spacing: 8) {
                            Text(proc.name)
                                .font(.system(size: 11.5, weight: .regular))
                                .foregroundStyle(.primary.opacity(0.9))
                                .lineLimit(1)
                                .truncationMode(.middle)
                                .frame(maxWidth: .infinity, alignment: .leading)

                            Text(String(format: "%.0f%%", proc.cpuPercent))
                                .font(.system(size: 11, weight: metrics.processSortMode == .cpu ? .semibold : .regular).monospacedDigit())
                                .foregroundStyle(proc.cpuPercent >= 80 ? alertRed : (metrics.processSortMode == .cpu ? .primary : .secondary))
                                .frame(width: 42, alignment: .trailing)

                            Text(formatProcMemory(proc.memoryMB))
                                .font(.system(size: 11, weight: metrics.processSortMode == .memory ? .semibold : .regular).monospacedDigit())
                                .foregroundStyle(metrics.processSortMode == .memory ? .primary : .secondary)
                                .frame(width: 52, alignment: .trailing)
                        }
                        .padding(.vertical, 2)
                    }
                }
                .frame(minHeight: 196, alignment: .top)
            }
        }
    }

    private func formatProcMemory(_ mb: Double) -> String {
        if mb >= 1024 { return String(format: "%.1fG", mb / 1024.0) }
        return String(format: "%.0fM", mb)
    }

    private func tempColor(_ temp: Double?) -> Color {
        guard let t = temp else { return .secondary }
        if t >= 92 { return Color(red: 0.88, green: 0.30, blue: 0.28) }
        if t >= 80 { return Color(red: 0.88, green: 0.62, blue: 0.20) }
        return .secondary
    }

    private var diskIORow: some View {
        let writeHigh = metrics.diskWriteBps >= 80 * 1_048_576
        let readStr = HKSystemMetrics.compactSpeed(metrics.diskReadBps)
        let writeStr = HKSystemMetrics.compactSpeed(metrics.diskWriteBps)
        return HStack(spacing: 8) {
            Text("磁盘")
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(.secondary)
                .frame(width: 34, alignment: .leading)

            HStack(spacing: 8) {
                Text("读 \(readStr)")
                    .foregroundStyle(.primary.opacity(0.76))
                Text("写 \(writeStr)")
                    .foregroundStyle(writeHigh ? Color(red: 0.88, green: 0.30, blue: 0.28) : .primary.opacity(0.88))
            }
            .font(.system(size: 11.5, weight: .semibold).monospacedDigit())
            .lineLimit(1)

            Spacer(minLength: 4)

            if metrics.diskTotalGB > 0 {
                Text(String(format: "剩 %.0fG", metrics.diskFreeGB))
                    .font(.system(size: 11).monospacedDigit())
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            }
        }
    }

    private var miniMusicRow: some View {
        let snap = music.currentSnapshot
        let subline = snap.lyricLine.isEmpty ? snap.artist : snap.lyricLine
        let progress = snap.progressFraction()

        return VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 9) {
                Button {
                    onClose()
                    moduleManager.onOpenMainWindow?()
                } label: {
                    Group {
                        if let cover = music.coverImage {
                            Image(nsImage: cover)
                                .resizable()
                                .aspectRatio(contentMode: .fill)
                        } else {
                            ZStack {
                                Color.primary.opacity(0.07)
                                Image(systemName: "music.note")
                                    .font(.system(size: 13, weight: .medium))
                                    .foregroundStyle(.secondary)
                            }
                        }
                    }
                    .frame(width: 34, height: 34)
                    .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
                }
                .buttonStyle(.plain)
                .help("打开箱庭听歌")

                VStack(alignment: .leading, spacing: 1.5) {
                    Text(snap.title.isEmpty ? "正在播放" : snap.title)
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(.primary)
                        .lineLimit(1)
                    if !subline.isEmpty {
                        Text(subline)
                            .font(.system(size: 10.5))
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)

                HStack(spacing: 6) {
                    Button {
                        music.sendCommand(.previous)
                    } label: {
                        Image(systemName: "backward.fill")
                            .font(.system(size: 10.5, weight: .medium))
                            .foregroundStyle(snap.canPrevious ? Color.primary.opacity(0.74) : Color.secondary.opacity(0.35))
                            .frame(width: 22, height: 22)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .disabled(!snap.canPrevious)
                    .help("上一首")

                    Button {
                        music.sendCommand(.toggle)
                    } label: {
                        Image(systemName: snap.effectivePlaying ? "pause.fill" : "play.fill")
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundStyle(snap.effectivePlaying ? mintAccent : Color.primary)
                            .frame(width: 24, height: 24)
                            .background(Circle().fill(Color.primary.opacity(0.06)))
                    }
                    .buttonStyle(.plain)
                    .help(snap.effectivePlaying ? "暂停" : "播放")

                    Button {
                        music.sendCommand(.next)
                    } label: {
                        Image(systemName: "forward.fill")
                            .font(.system(size: 10.5, weight: .medium))
                            .foregroundStyle(snap.canNext ? Color.primary.opacity(0.74) : Color.secondary.opacity(0.35))
                            .frame(width: 22, height: 22)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .disabled(!snap.canNext)
                    .help("下一首")
                }
            }

            if snap.duration > 1 {
                GeometryReader { geo in
                    ZStack(alignment: .leading) {
                        Capsule().fill(Color.primary.opacity(0.07))
                        Capsule()
                            .fill(mintAccent.opacity(0.72))
                            .frame(width: max(geo.size.width * progress, 2))
                    }
                }
                .frame(height: 2)
            }
        }
    }

    private var nodePulseRow: some View {
        let nodes = metrics.tokenFlow.nodes
        let expandedNode = expandedNodeId.flatMap { id in nodes.first(where: { $0.id == id }) }

        return VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                Text("节点")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(.secondary)
                    .frame(width: 34, alignment: .leading)

                HStack(spacing: 0) {
                    ForEach(nodes) { node in
                        let isSelected = expandedNodeId == node.id
                        let baseColor: Color = node.status == "offline" ? alertRed : (node.status == "warn" ? warnAmber : (isSelected ? .primary : .secondary))
                        let dotColor: Color = node.status == "online" ? mintAccent : (node.status == "offline" ? alertRed : warnAmber)
                        Button {
                            handleNodeTap(node)
                        } label: {
                            HStack(spacing: 4) {
                                Circle()
                                    .fill(dotColor)
                                    .frame(width: 5.5, height: 5.5)
                                Text(node.label)
                                    .font(.system(size: 10.5, weight: (isSelected || node.status != "online") ? .semibold : .medium))
                                    .foregroundStyle(baseColor)
                                    .lineLimit(1)
                            }
                            .padding(.vertical, 2)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .help(nodeTooltip(node))
                    }
                }
            }

            if let node = expandedNode {
                nodeExpandedDetail(node)
                    .transition(.opacity)
            }
        }
    }

    private func nodeTooltip(_ node: HKNodePulse) -> String {
        var parts = [node.label]
        if !node.detail.isEmpty { parts.append(node.detail) }
        if let m = node.metrics {
            let line = nodeMetricsOneLine(m, servicesSummary: node.servicesSummary)
            if !line.isEmpty { parts.append(line) }
        } else if !node.servicesSummary.isEmpty {
            parts.append(node.servicesSummary)
        }
        if node.id == "studio" {
            parts.append("点击查看 Studio 详细监控")
        } else if node.metrics != nil {
            parts.append("点击展开资源摘要")
        }
        return parts.joined(separator: " · ")
    }

    private func nodeMetricsOneLine(_ m: HKNodeBriefMetrics, servicesSummary: String) -> String {
        var parts: [String] = []
        if let cpu = m.cpuPct {
            if let t = m.cpuTempC {
                parts.append(String(format: "CPU %.0f%% %.0f°", cpu, t))
            } else {
                parts.append(String(format: "CPU %.0f%%", cpu))
            }
        }
        if let u = m.memUsedGB, let tot = m.memTotalGB, tot > 0 {
            parts.append(String(format: "内存 %.1f/%.0fG", u, tot))
        } else if let mp = m.memPct {
            parts.append(String(format: "内存 %.0f%%", mp))
        }
        if let dp = m.diskPct {
            if let fg = m.diskFreeGB {
                parts.append(String(format: "盘 %.0f%%(剩%.0fG)", dp, fg))
            } else {
                parts.append(String(format: "盘 %.0f%%", dp))
            }
        }
        if let gp = m.gpuPct {
            if let gt = m.gpuTempC {
                parts.append(String(format: "GPU %.0f%% %.0f°", gp, gt))
            } else {
                parts.append(String(format: "GPU %.0f%%", gp))
            }
        }
        if !servicesSummary.isEmpty {
            parts.append(servicesSummary)
        }
        return parts.joined(separator: " · ")
    }

    private func nodeExpandedDetail(_ node: HKNodePulse) -> some View {
        let m = node.metrics
        let barColor: Color = node.status == "offline" ? alertRed : (node.status == "warn" ? warnAmber : mintAccent)
        return HStack(alignment: .top, spacing: 9) {
            Rectangle()
                .fill(barColor.opacity(0.32))
                .frame(width: 1.5)
                .padding(.vertical, 2)

            VStack(alignment: .leading, spacing: 5) {
                HStack(spacing: 6) {
                    Text(node.label)
                        .font(.system(size: 10.5, weight: .semibold))
                        .foregroundStyle(.primary.opacity(0.88))
                    if !node.detail.isEmpty {
                        Text(node.detail)
                            .font(.system(size: 10))
                            .foregroundStyle(.secondary)
                    }
                    Spacer()
                    if node.id == "mini" {
                        Button("打开 HG") {
                            onClose()
                            if let url = URL(string: "https://gateway.example.com") {
                                NSWorkspace.shared.open(url)
                            }
                        }
                        .font(.system(size: 9.8, weight: .medium))
                        .foregroundStyle(mintAccent)
                        .buttonStyle(.plain)
                    } else if node.id == "oci" || node.id == "wsl" {
                        Button("打开箱庭") {
                            onClose()
                            moduleManager.onOpenMainWindow?()
                        }
                        .font(.system(size: 9.8, weight: .medium))
                        .foregroundStyle(mintAccent)
                        .buttonStyle(.plain)
                    }
                }

                if let m {
                    HStack(spacing: 10) {
                        if let cpu = m.cpuPct {
                            Text(String(format: "CPU %.0f%%", cpu))
                                .foregroundStyle(cpu >= 85 ? alertRed : .primary.opacity(0.84))
                        }
                        if let u = m.memUsedGB, let tot = m.memTotalGB, tot > 0 {
                            let pct = u / tot * 100
                            Text(String(format: "内存 %.1f/%.0fG", u, tot))
                                .foregroundStyle(pct >= 85 ? alertRed : (pct >= 75 ? warnAmber : .primary.opacity(0.84)))
                        } else if let mp = m.memPct {
                            Text(String(format: "内存 %.0f%%", mp))
                                .foregroundStyle(mp >= 85 ? alertRed : .primary.opacity(0.84))
                        }
                        Spacer(minLength: 2)
                        if let dp = m.diskPct {
                            let dTxt = m.diskFreeGB.map { String(format: "盘 %.0f%% · 剩%.0fG", dp, $0) } ?? String(format: "盘 %.0f%%", dp)
                            Text(dTxt)
                                .foregroundStyle(dp >= 88 ? alertRed : (dp >= 78 ? warnAmber : .secondary))
                        }
                    }
                    .font(.system(size: 10.2, weight: .medium).monospacedDigit())
                    .lineLimit(1)

                    if m.gpuPct != nil || m.load1m != nil || !node.servicesSummary.isEmpty {
                        HStack(spacing: 10) {
                            if let gp = m.gpuPct {
                                let gStr: String = {
                                    if let gt = m.gpuTempC { return String(format: "GPU %.0f%% %.0f°", gp, gt) }
                                    return String(format: "GPU %.0f%%", gp)
                                }()
                                Text(gStr)
                                    .foregroundStyle(.secondary)
                            }
                            if let vu = m.vramUsedGB, let vt = m.vramTotalGB, vt > 0 {
                                Text(String(format: "显存 %.1f/%.0fG", vu, vt))
                                    .foregroundStyle(.secondary)
                            }
                            if let l1 = m.load1m {
                                Text(String(format: "负载 %.2f", l1))
                                    .foregroundStyle(.secondary)
                            }
                            Spacer(minLength: 2)
                            if !node.servicesSummary.isEmpty {
                                Text(node.servicesSummary)
                                    .foregroundStyle(node.servicesSummary.contains("异常") ? alertRed : mintAccent)
                            }
                        }
                        .font(.system(size: 10).monospacedDigit())
                        .lineLimit(1)
                    }
                } else {
                    Text("暂无实时资源读数")
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary.opacity(0.75))
                }
            }
        }
        .padding(.leading, 4)
        .padding(.top, 1)
    }

    private func handleNodeTap(_ node: HKNodePulse) {
        switch node.id {
        case "studio":
            switchTab(to: .studio)
        case "gateway":
            onClose()
            if let url = URL(string: "https://gateway.example.com") {
                NSWorkspace.shared.open(url)
            }
        default:
            withAnimation(.snappy(duration: 0.15)) {
                expandedNodeId = (expandedNodeId == node.id) ? nil : node.id
            }
            DispatchQueue.main.async { onResizeNeeded() }
        }
    }

    private var tokenFlowRow: some View {
        let tf = metrics.tokenFlow
        let rateStr = tf.available ? HKTokenFlowMonitor.compactRatePerSec(tf.effectiveTokensPerSec) : "未接入"
        let active = tf.available && tf.effectiveTokensPerSec >= 1
        let agentsText = tf.activeAgents.prefix(2).joined(separator: "·")
        let sourceTag = tf.source == "hg" ? "HG" : ""
        let canExpand = tf.available && (!tf.sources.isEmpty || !tf.quotas.isEmpty || tf.decodeTokensPerSec >= 1)
        let helpDetail: String = {
            guard tf.available else { return "未检测到 HG 令牌或本机 Magpie" }
            let prefix = tf.source == "hg" ? "HG 全网" : "本机"
            var parts = [prefix]
            if tf.activeStreams > 0 {
                parts.append("\(tf.activeStreams) 路活跃")
            }
            if tf.decodeTokensPerSec >= 1 {
                parts.append("单路均速 \(HKTokenFlowMonitor.compactRatePerSec(tf.decodeTokensPerSec))")
            }
            if tf.throughputTokensPerSec >= 1 {
                parts.append("净吞吐 \(HKTokenFlowMonitor.compactRatePerSec(tf.throughputTokensPerSec))")
            }
            parts.append("近 1 分钟 \(tf.windowRequests) 次")
            parts.append("今日 \(tf.todayRequests) 次")
            if tf.todayCostUSD > 0 {
                parts.append(String(format: "今日等效 API $%.2f", tf.todayCostUSD))
            }
            if canExpand {
                parts.append("点击展开明细与额度")
            }
            return parts.joined(separator: " · ")
        }()

        return VStack(alignment: .leading, spacing: 7) {
            Button {
                guard canExpand else { return }
                withAnimation(.snappy(duration: 0.16)) {
                    tokenExpanded.toggle()
                }
                DispatchQueue.main.async { onResizeNeeded() }
            } label: {
                HStack(spacing: 7) {
                    Text("Token")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(.secondary)
                        .frame(width: 38, alignment: .leading)

                    Text(rateStr)
                        .font(.system(size: 11.5, weight: .semibold).monospacedDigit())
                        .foregroundStyle(active ? mintAccent : .secondary)
                        .lineLimit(1)

                    if !agentsText.isEmpty {
                        Text(agentsText)
                            .font(.system(size: 10, weight: .medium))
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                    } else if !sourceTag.isEmpty {
                        Text(sourceTag)
                            .font(.system(size: 10, weight: .medium))
                            .foregroundStyle(.secondary.opacity(0.7))
                            .lineLimit(1)
                    }

                    Spacer(minLength: 4)

                    if tf.available && tf.todayCostUSD > 0 {
                        HStack(spacing: 4) {
                            Text(HKTokenFlowMonitor.compactUSD(tf.todayCostUSD))
                                .font(.system(size: 11, weight: .semibold).monospacedDigit())
                                .foregroundStyle(.primary.opacity(0.90))
                            if tf.todayTotalTokens > 0 {
                                Text(HKTokenFlowMonitor.compactCount(tf.todayTotalTokens))
                                    .font(.system(size: 10).monospacedDigit())
                                    .foregroundStyle(.secondary.opacity(0.72))
                            }
                        }
                        .lineLimit(1)
                    } else if tf.available && tf.todayTotalTokens > 0 {
                        Text("今日 \(HKTokenFlowMonitor.compactCount(tf.todayTotalTokens))")
                            .font(.system(size: 10.5).monospacedDigit())
                            .foregroundStyle(.secondary.opacity(0.8))
                            .lineLimit(1)
                    } else if tf.available && tf.windowRequests > 0 {
                        Text("1m \(HKTokenFlowMonitor.compactCount(tf.windowTotalTokens))")
                            .font(.system(size: 10.5).monospacedDigit())
                            .foregroundStyle(.secondary.opacity(0.8))
                            .lineLimit(1)
                    } else if tf.available {
                        Text("空闲")
                            .font(.system(size: 10.5))
                            .foregroundStyle(.secondary.opacity(0.65))
                    }

                    if canExpand {
                        Image(systemName: "chevron.right")
                            .font(.system(size: 8.5, weight: .semibold))
                            .foregroundStyle(.secondary.opacity(0.6))
                            .rotationEffect(.degrees(tokenExpanded ? 90 : 0))
                    }
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .help(helpDetail)

            if tokenExpanded && canExpand {
                tokenExpandedDetail(tf)
                    .transition(.opacity)
            }
        }
    }

    private func tokenExpandedDetail(_ tf: HKTokenFlowSnapshot) -> some View {
        let visibleSources = tf.sources.filter { $0.todayTokens > 0 || $0.effectiveTokensPerSec >= 1 }
        return HStack(alignment: .top, spacing: 9) {
            Rectangle()
                .fill(mintAccent.opacity(0.28))
                .frame(width: 1.5)
                .padding(.vertical, 2)

            VStack(alignment: .leading, spacing: 6) {
                // 单路解码均速 / 净吞吐 / 活跃路数摘要
                if tf.decodeTokensPerSec >= 1 || tf.throughputTokensPerSec >= 1 {
                    HStack(spacing: 8) {
                        if tf.decodeTokensPerSec >= 1 {
                            Text("单路 \(HKTokenFlowMonitor.compactRatePerSec(tf.decodeTokensPerSec))")
                        }
                        if tf.throughputTokensPerSec >= 1 {
                            Text("吞吐 \(HKTokenFlowMonitor.compactRatePerSec(tf.throughputTokensPerSec))")
                        }
                        Spacer()
                        if !tf.topModel.isEmpty {
                            Text(tf.topModel)
                                .lineLimit(1)
                                .truncationMode(.middle)
                        }
                    }
                    .font(.system(size: 10).monospacedDigit())
                    .foregroundStyle(.secondary.opacity(0.85))
                }

                // 分源明细（本机 / 虹夏 / 网关）
                if !visibleSources.isEmpty {
                    VStack(spacing: 4) {
                        ForEach(visibleSources.prefix(4)) { src in
                            let srcActive = src.effectiveTokensPerSec >= 1
                            HStack(spacing: 6) {
                                Text(src.label)
                                    .font(.system(size: 10.5, weight: .medium))
                                    .foregroundStyle(.primary.opacity(0.82))
                                    .frame(width: 34, alignment: .leading)
                                Text(HKTokenFlowMonitor.compactRatePerSec(src.effectiveTokensPerSec))
                                    .font(.system(size: 10.5, weight: .semibold).monospacedDigit())
                                    .foregroundStyle(srcActive ? mintAccent : Color.secondary.opacity(0.7))
                                Spacer()
                                if src.todayCostUSD > 0 {
                                    Text(HKTokenFlowMonitor.compactUSD(src.todayCostUSD))
                                        .font(.system(size: 10, weight: .semibold).monospacedDigit())
                                        .foregroundStyle(.primary.opacity(0.82))
                                    Text(HKTokenFlowMonitor.compactCount(src.todayTokens))
                                        .font(.system(size: 9.8).monospacedDigit())
                                        .foregroundStyle(.secondary.opacity(0.72))
                                } else {
                                    Text("今日 \(HKTokenFlowMonitor.compactCount(src.todayTokens))")
                                        .font(.system(size: 10).monospacedDigit())
                                        .foregroundStyle(.secondary.opacity(0.78))
                                }
                            }
                        }
                    }
                }

                // 订阅额度条（HG 网关实时缓存）
                if !tf.quotas.isEmpty {
                    Rectangle()
                        .fill(Color.primary.opacity(0.06))
                        .frame(height: 0.5)
                        .padding(.vertical, 1)

                    VStack(spacing: 5) {
                        ForEach(tf.quotas.prefix(4)) { q in
                            quotaRow(q)
                        }
                    }
                }
            }
        }
        .padding(.leading, 4)
        .padding(.top, 2)
    }

    private func quotaRow(_ q: HKQuotaSummary) -> some View {
        let frac = min(max(q.primaryPct / 100.0, 0), 1)
        let barColor: Color = q.primaryPct < 15
            ? alertRed
            : (q.primaryPct < 35 ? warnAmber : Color.primary.opacity(0.45))
        let pctColor: Color = q.primaryPct < 15
            ? alertRed
            : (q.primaryPct < 35 ? warnAmber : .primary.opacity(0.85))
        let resetText = HKTokenFlowMonitor.compactResetCountdown(q.resetAtMs)
        let tip: String = {
            var parts = ["\(q.label)（\(q.accounts) 账号）"]
            if let fh = q.fiveHourPct { parts.append(String(format: "5h %.0f%%", fh)) }
            if let wk = q.weeklyPct { parts.append(String(format: "周 %.0f%%", wk)) }
            if let r = resetText { parts.append("\(r) 后重置") }
            return parts.joined(separator: " · ")
        }()

        return HStack(spacing: 7) {
            Text(q.label)
                .font(.system(size: 10.5, weight: .medium))
                .foregroundStyle(.secondary)
                .frame(width: 48, alignment: .leading)
                .lineLimit(1)

            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(Color.primary.opacity(0.08))
                    Capsule()
                        .fill(barColor)
                        .frame(width: max(geo.size.width * frac, frac > 0 ? 3 : 0))
                }
            }
            .frame(height: 4)

            HStack(spacing: 3) {
                if !q.primaryWindow.isEmpty {
                    Text(q.primaryWindow)
                        .foregroundStyle(.secondary.opacity(0.75))
                }
                Text(String(format: "%.0f%%", q.primaryPct))
                    .fontWeight(.semibold)
                    .foregroundStyle(pctColor)
                if let r = resetText {
                    Text("· \(r)")
                        .foregroundStyle(.secondary.opacity(0.7))
                }
            }
            .font(.system(size: 10).monospacedDigit())
            .lineLimit(1)
            .frame(minWidth: 74, alignment: .trailing)
        }
        .help(tip)
    }

    private var hairline: some View {
        Rectangle()
            .fill(Color.primary.opacity(0.08))
            .frame(height: 0.5)
    }

    private func speedColumn(label: String, parts: HKSpeedParts, subtext: String, dotColor: Color) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack(spacing: 5) {
                Circle().fill(dotColor).frame(width: 5.5, height: 5.5)
                Text(label)
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundStyle(.secondary)
            }
            HStack(alignment: .firstTextBaseline, spacing: 3) {
                Text(parts.value)
                    .font(.system(size: 21, weight: .bold).monospacedDigit())
                    .tracking(-0.4)
                    .foregroundStyle(.primary)
                    .lineLimit(1)
                Text(parts.unit)
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            }
            Text(subtext)
                .font(.system(size: 9.8).monospacedDigit())
                .foregroundStyle(.secondary.opacity(0.75))
                .lineLimit(1)
        }
    }

    private func vitalRow(
        title: String,
        value: String,
        trailingTag: String? = nil,
        trailingColor: Color = .secondary,
        progress: Double
    ) -> some View {
        let clamped = min(max(progress, 0), 1)
        let tint: Color = clamped >= 0.85
            ? Color(red: 0.88, green: 0.30, blue: 0.28)
            : (clamped >= 0.72 ? Color(red: 0.88, green: 0.62, blue: 0.20) : Color.primary.opacity(0.55))

        return HStack(spacing: 8) {
            Text(title)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(.secondary)
                .frame(width: 34, alignment: .leading)

            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(Color.primary.opacity(0.08))
                    Capsule()
                        .fill(tint)
                        .frame(width: max(geo.size.width * clamped, 3))
                        .animation(.snappy(duration: 0.22), value: clamped)
                }
            }
            .frame(height: 4.5)

            HStack(spacing: 5) {
                Text(value)
                    .font(.system(size: 11.5, weight: .semibold).monospacedDigit())
                    .foregroundStyle(.primary.opacity(0.88))
                    .lineLimit(1)
                if let tag = trailingTag, !tag.isEmpty {
                    Text(tag)
                        .font(.system(size: 10.5, weight: .medium).monospacedDigit())
                        .foregroundStyle(trailingColor)
                        .lineLimit(1)
                }
            }
            .frame(minWidth: 78, alignment: .trailing)
        }
    }

    private func copyIP() {
        guard metrics.localIP != "—" else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(metrics.localIP, forType: .string)
        withAnimation(.snappy(duration: 0.12)) { copiedIP = true }
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.4) {
            withAnimation(.snappy(duration: 0.12)) { copiedIP = false }
        }
    }
}

struct HKSpeedSparkline: View {
    let downPoints: [Double]
    let upPoints: [Double]
    let accent: Color

    var body: some View {
        Canvas { ctx, size in
            let maxVal = max(downPoints.max() ?? 0, upPoints.max() ?? 0, 16_384)
            let w = size.width
            let h = size.height
            let padTop: CGFloat = 4
            let padBottom: CGFloat = 2
            let usableH = h - padTop - padBottom

            func makePath(_ values: [Double]) -> Path {
                var path = Path()
                guard values.count > 1 else { return path }
                let step = w / CGFloat(values.count - 1)
                let pts: [CGPoint] = values.enumerated().map { idx, val in
                    let norm = min(max(val / maxVal, 0), 1)
                    let curved = pow(norm, 0.65)
                    return CGPoint(x: CGFloat(idx) * step, y: h - padBottom - CGFloat(curved) * usableH)
                }
                path.move(to: pts[0])
                for i in 1..<pts.count {
                    let mid = CGPoint(x: (pts[i - 1].x + pts[i].x) / 2, y: (pts[i - 1].y + pts[i].y) / 2)
                    path.addQuadCurve(to: mid, control: pts[i - 1])
                }
                if let last = pts.last { path.addLine(to: last) }
                return path
            }

            let upPath = makePath(upPoints)
            ctx.stroke(upPath, with: .color(Color.primary.opacity(0.22)), style: StrokeStyle(lineWidth: 1.1, lineCap: .round, lineJoin: .round))

            let downPath = makePath(downPoints)
            var fillPath = downPath
            fillPath.addLine(to: CGPoint(x: w, y: h))
            fillPath.addLine(to: CGPoint(x: 0, y: h))
            fillPath.closeSubpath()

            ctx.fill(
                fillPath,
                with: .linearGradient(
                    Gradient(colors: [accent.opacity(0.22), accent.opacity(0.0)]),
                    startPoint: CGPoint(x: 0, y: 0),
                    endPoint: CGPoint(x: 0, y: h)
                )
            )
            ctx.stroke(downPath, with: .color(accent.opacity(0.92)), style: StrokeStyle(lineWidth: 1.6, lineCap: .round, lineJoin: .round))
        }
    }
}
