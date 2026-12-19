import SwiftUI

/// 1:1 复刻 Muse 第二段录屏：点顶栏正中「虹夏」头像缩放展开的全屏伴侣中控页。
/// 把所有后台任务、敏感审批、在线设备与手表采集、灵魂与记忆大卡、收件箱速览优雅收纳于此。
struct NijikaProfileSheet: View {
    @EnvironmentObject var model: AppModel
    @Environment(HakoniwaModel.self) private var life
    @EnvironmentObject var recorder: PhoneRecorder
    @EnvironmentObject var watch: WatchReceiver
    @Environment(\.hkPalette) private var palette
    @Environment(\.dismiss) private var dismiss
    @ObservedObject private var adhd = ADHDSessionStore.shared

    enum ProfileTab: String, CaseIterable, Identifiable {
        case tasks, soulMemory, devices
        var id: String { rawValue }
        var label: String {
            switch self {
            case .tasks: "在忙什么"
            case .soulMemory: "SOUL 与记忆"
            case .devices: "手表与设备"
            }
        }
    }

    @State private var tab: ProfileTab
    @State private var scheduledExpanded = true
    @State private var selectedTask: ChatBackgroundTask?
    @State private var readingCard: ReaderCardKind?
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    init(initialTab: ProfileTab = .tasks) {
        _tab = State(initialValue: initialTab)
    }

    enum ReaderCardKind: String, Identifiable {
        case soul, memory
        var id: String { rawValue }
    }

    private var onlineStatusText: String {
        if life.herSide?.her?.busy == true || !life.runningTasks.isEmpty {
            return "正在推进"
        }
        return (life.her?.online ?? true) ? "已连接" : "离线"
    }

    var body: some View {
        ZStack(alignment: .top) {
            palette.canvas.ignoresSafeArea()

            ScrollView(showsIndicators: false) {
                VStack(spacing: 18) {
                    // 1. 大头像 + 名称 + 连接状态
                    VStack(spacing: 10) {
                        MuseLiveAvatarBadge(
                            mood: life.currentAvatarMood(focusActive: adhd.primarySession != nil),
                            size: 92,
                            showPill: false
                        )
                        Text("虹夏")
                            .hkFont(22, .bold)
                            .kerning(-0.3)
                            .foregroundStyle(palette.inkPrimary)
                        HStack(spacing: 6) {
                            Image(systemName: "bolt.circle.fill")
                                .font(.system(size: 16))
                                .foregroundStyle((life.her?.online ?? true) ? palette.mint : palette.inkMuted)
                            Text(onlineStatusText)
                                .hkFont(14, .medium)
                                .foregroundStyle(palette.inkSecondary)
                        }
                    }
                    .padding(.top, 6)

                    // 2. 统一采用 iOS 27 原生液态玻璃分段控件
                    profileSegmentedBar
                        .padding(.horizontal, 18)

                    // 3. 分段内容（精简聚焦虹夏本人、记忆与设备，不加外层整块弹簧避免短长页切换跳高）
                    Group {
                        switch tab {
                        case .tasks:
                            tasksSection
                        case .soulMemory:
                            soulAndMemorySection
                        case .devices:
                            devicesSection
                        }
                    }
                    .padding(.horizontal, 18)
                    .padding(.bottom, 36)
                }
            }
            .hkScrollEdgeSoft(.vertical)
            .hkTopSafeAreaBar {
                HStack {
                    MuseCircleGlassButton(accessibility: "同步状态") {
                        Task {
                            await life.refresh()
                            await life.loadSpace(.projects, force: true)
                            await model.refreshSensoryQueues()
                        }
                    } label: {
                        Image(systemName: "arrow.triangle.2.circlepath")
                            .font(.system(size: 15, weight: .medium))
                    }
                    Spacer()
                    MuseCircleGlassButton(accessibility: "关闭") {
                        dismiss()
                    } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 16, weight: .medium))
                    }
                }
                .padding(.horizontal, 16)
                .padding(.top, 4)
                .padding(.bottom, 6)
            }
        }
        .preferredColorScheme(palette.preferredColorScheme)
        .onChange(of: tab) { _, next in
            if next == .devices, life.observatory == nil {
                Task { await life.loadSpace(.projects) }
            }
        }
        .task {
            if life.owner, life.t3Overview == nil {
                await life.loadT3Overview()
            }
            if tab == .devices, life.observatory == nil {
                await life.loadSpace(.projects)
            }
        }
        .sheet(item: $selectedTask) { task in
            TaskDetailHalfSheet(task: task)
                .environment(life)
                .environment(\.hkPalette, palette)
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
        }
        .sheet(item: $readingCard) { kind in
            SoulMemoryReaderSheet(kind: kind, onDismissAll: { dismiss() })
                .environment(life)
                .environment(\.hkPalette, palette)
        }
    }

    // MARK: - 原生液态玻璃三分段控件

    private var profileSegmentedBar: some View {
        Picker("中控分栏", selection: $tab) {
            ForEach(ProfileTab.allCases) { item in
                Text(item.label)
                    .tag(item)
            }
        }
        .pickerStyle(.segmented)
        .labelsHidden()
        .onChange(of: tab) { _, _ in
            HibiHaptics.selection()
        }
    }

    // MARK: - 1. 后台任务与预定跟进

    private var tasksSection: some View {
        VStack(alignment: .leading, spacing: 20) {
            let remembers = life.herSide?.remembers ?? []
            Button {
                withAnimation(HakoniwaTheme.snappy) { scheduledExpanded.toggle() }
            } label: {
                HStack {
                    Text("\(remembers.count) 项记着跟进")
                        .hkFont(15.5, .semibold)
                        .foregroundStyle(palette.inkPrimary)
                    Spacer()
                    Image(systemName: scheduledExpanded ? "chevron.up" : "chevron.down")
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(palette.inkMuted)
                }
                .padding(.vertical, 4)
            }
            .buttonStyle(.plain)

            if scheduledExpanded, !remembers.isEmpty {
                VStack(alignment: .leading, spacing: 14) {
                    ForEach(remembers) { rem in
                        HStack(alignment: .top, spacing: 12) {
                            Circle()
                                .fill(palette.inkMuted.opacity(0.18))
                                .frame(width: 38, height: 38)
                                .overlay {
                                    Image(systemName: "clock")
                                        .font(.system(size: 16, weight: .medium))
                                        .foregroundStyle(palette.inkPrimary)
                                }
                            VStack(alignment: .leading, spacing: 3) {
                                Text(rem.title)
                                    .hkFont(15.5, .semibold)
                                    .foregroundStyle(palette.inkPrimary)
                                if !rem.waitingFor.isEmpty {
                                    Text(rem.waitingFor)
                                        .hkFont(13.5)
                                        .foregroundStyle(palette.inkMuted)
                                        .lineLimit(2)
                                }
                                if let next = rem.nextLook, !next.isEmpty {
                                    Text(next)
                                        .hkFont(12.5, .regular, mono: true)
                                        .foregroundStyle(palette.inkMuted)
                                }
                            }
                            Spacer()
                        }
                    }
                }
            }

            if !life.runningTasks.isEmpty {
                VStack(alignment: .leading, spacing: 14) {
                    Text("正在推进")
                        .hkFont(15.5, .semibold)
                        .foregroundStyle(palette.inkPrimary)
                    ForEach(life.runningTasks) { task in
                        Button {
                            if let tid = task.t3ThreadId, !tid.isEmpty {
                                let jump = T3ThreadJumpTarget(threadId: tid, environmentId: task.t3EnvId ?? "", title: task.title)
                                dismiss()
                                Task { @MainActor in
                                    try? await Task.sleep(for: .milliseconds(260))
                                    life.openT3Thread(jump)
                                }
                            } else {
                                selectedTask = task
                            }
                        } label: {
                            HStack(alignment: .top, spacing: 12) {
                                Circle()
                                    .fill(Color(red: 0.44, green: 0.45, blue: 0.56).opacity(0.22))
                                    .frame(width: 38, height: 38)
                                    .overlay {
                                        Image(systemName: "gearshape.2")
                                            .font(.system(size: 16, weight: .medium))
                                            .foregroundStyle(palette.inkPrimary)
                                    }
                                VStack(alignment: .leading, spacing: 3) {
                                    Text(task.title)
                                        .hkFont(15.5, .semibold)
                                        .foregroundStyle(palette.inkPrimary)
                                        .multilineTextAlignment(.leading)
                                    if !task.stepLabel.isEmpty {
                                        Text(task.stepLabel)
                                            .hkFont(13.5)
                                            .foregroundStyle(palette.inkMuted)
                                            .lineLimit(2)
                                    }
                                    Text(task.statusLabel)
                                        .hkFont(12.5, .medium)
                                        .foregroundStyle(palette.mint)
                                }
                                Spacer()
                            }
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                    }
                }
            } else if remembers.isEmpty && life.t3ActiveThreads.isEmpty {
                Text("现在没有挂在后台的任务。")
                    .hkFont(14.5)
                    .foregroundStyle(palette.inkMuted)
                    .padding(.top, 8)
            }

            if !life.t3ActiveThreads.isEmpty {
                VStack(alignment: .leading, spacing: 14) {
                    HStack {
                        Text("工坊会话")
                            .hkFont(15.5, .semibold)
                            .foregroundStyle(palette.inkPrimary)
                        Spacer()
                        Button {
                            HibiHaptics.selection()
                            life.stagePath = []
                            life.selectedTab = .workshop
                            dismiss()
                        } label: {
                            Text("进工坊 ›")
                                .hkFont(13, .medium)
                                .foregroundStyle(palette.accentText)
                        }
                        .buttonStyle(.plain)
                    }
                    ForEach(life.t3ActiveThreads.prefix(6)) { t3 in
                        Button {
                            let jump = t3.jumpTarget
                            dismiss()
                            Task { @MainActor in
                                try? await Task.sleep(for: .milliseconds(260))
                                life.openT3Thread(jump)
                            }
                        } label: {
                            HStack(alignment: .top, spacing: 12) {
                                Circle()
                                    .fill((t3.isWaiting ? palette.accent : palette.mint).opacity(0.18))
                                    .frame(width: 38, height: 38)
                                    .overlay {
                                        Image(systemName: t3.isWaiting ? "questionmark.bubble" : "terminal")
                                            .font(.system(size: 15, weight: .medium))
                                            .foregroundStyle(t3.isWaiting ? palette.accentText : palette.inkPrimary)
                                    }
                                VStack(alignment: .leading, spacing: 3) {
                                    Text(t3.title)
                                        .hkFont(15, .semibold)
                                        .foregroundStyle(palette.inkPrimary)
                                        .lineLimit(2)
                                        .multilineTextAlignment(.leading)
                                    Text("\(t3.project) · \(t3.deviceShortLabel)")
                                        .hkFont(13)
                                        .foregroundStyle(palette.inkMuted)
                                    Text(t3.statusLabel)
                                        .hkFont(12.5, .semibold)
                                        .foregroundStyle(t3.isWaiting ? palette.accentText : (t3.isFailed ? palette.coral : palette.mint))
                                }
                                Spacer()
                                Image(systemName: "chevron.right")
                                    .font(.system(size: 12, weight: .semibold))
                                    .foregroundStyle(palette.inkMuted)
                                    .padding(.top, 8)
                            }
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                    }
                }
            }
        }
    }

    // MARK: - 2. 在线设备与手表随身采集

    private var devicesSection: some View {
        VStack(alignment: .leading, spacing: 20) {
            if let nodes = life.observatory?.fleet?.nodes, !nodes.isEmpty {
                VStack(alignment: .leading, spacing: 10) {
                    Text("在线设备")
                        .hkFont(15.5, .semibold)
                        .foregroundStyle(palette.inkPrimary)
                    WrappingFlowRow(spacing: 8) {
                        ForEach(nodes) { node in
                            HStack(spacing: 6) {
                                Circle()
                                    .fill(node.online ? palette.mint : palette.inkMuted.opacity(0.4))
                                    .frame(width: 7, height: 7)
                                Text(node.name)
                                    .hkFont(13.5, .medium)
                                    .foregroundStyle(palette.inkPrimary)
                            }
                            .padding(.horizontal, 12)
                            .padding(.vertical, 7)
                            .background(palette.surface, in: Capsule())
                        }
                    }
                }
            }
            SpaceThinRule()
            SensoryCheckupSection()
        }
    }

    // MARK: - 4. 灵魂与记忆（1:1 Muse 并排质感渐变大方卡）

    private var soulAndMemorySection: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 12) {
                Button {
                    HibiHaptics.light()
                    readingCard = .soul
                } label: {
                    ZStack(alignment: .topLeading) {
                        LinearGradient(
                            colors: [
                                Color(red: 0x5E / 255.0, green: 0x40 / 255.0, blue: 0x3D / 255.0),
                                Color(red: 0x6B / 255.0, green: 0x4B / 255.0, blue: 0x47 / 255.0),
                                Color(red: 0x3A / 255.0, green: 0x27 / 255.0, blue: 0x25 / 255.0),
                            ],
                            startPoint: .topLeading,
                            endPoint: .bottomTrailing
                        )
                        VStack(alignment: .leading, spacing: 4) {
                            Text("SOUL")
                                .hkFont(19, .bold)
                                .foregroundStyle(.white)
                            Text("随笔与心事")
                                .hkFont(13, .medium)
                                .foregroundStyle(.white.opacity(0.90))
                            Spacer()
                            HStack {
                                Spacer()
                                Image(systemName: "heart.fill")
                                    .font(.system(size: 22))
                                    .foregroundStyle(.white.opacity(0.76))
                            }
                        }
                        .padding(16)
                    }
                    .frame(maxWidth: .infinity)
                    .aspectRatio(1.02, contentMode: .fit)
                    .clipShape(RoundedRectangle(cornerRadius: 24, style: .continuous))
                }
                .buttonStyle(HakoniwaPressStyle())

                Button {
                    HibiHaptics.light()
                    readingCard = .memory
                } label: {
                    ZStack(alignment: .topLeading) {
                        LinearGradient(
                            colors: [
                                Color(red: 0.24, green: 0.27, blue: 0.34),
                                Color(red: 0.31, green: 0.34, blue: 0.42),
                                Color(red: 0.16, green: 0.18, blue: 0.23),
                            ],
                            startPoint: .topLeading,
                            endPoint: .bottomTrailing
                        )
                        VStack(alignment: .leading, spacing: 4) {
                            Text("记忆")
                                .hkFont(19, .bold)
                                .foregroundStyle(.white)
                            Text("她眼里的你")
                                .hkFont(13, .medium)
                                .foregroundStyle(.white.opacity(0.90))
                            Spacer()
                            HStack {
                                Spacer()
                                Image(systemName: "bubble.left.fill")
                                    .font(.system(size: 22))
                                    .foregroundStyle(.white.opacity(0.76))
                            }
                        }
                        .padding(16)
                    }
                    .frame(maxWidth: .infinity)
                    .aspectRatio(1.02, contentMode: .fit)
                    .clipShape(RoundedRectangle(cornerRadius: 24, style: .continuous))
                }
                .buttonStyle(HakoniwaPressStyle())
            }
        }
    }
}

/// 点击单条后台任务弹出的 Muse 同款半屏详情卡。
private struct TaskDetailHalfSheet: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.dismiss) private var dismiss
    let task: ChatBackgroundTask

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack {
                Text(task.statusLabel)
                    .hkFont(12.5, .semibold)
                    .foregroundStyle(palette.mint)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 4)
                    .background(palette.mint.opacity(0.14), in: Capsule())
                Spacer()
                MuseCircleGlassButton(size: 44, accessibility: "关闭") { dismiss() } label: {
                    Image(systemName: "xmark").font(.system(size: 14, weight: .semibold))
                }
            }
            Text(task.title)
                .hkFont(20, .bold)
                .foregroundStyle(palette.inkPrimary)
            if !task.stepLabel.isEmpty {
                Text(task.stepLabel)
                    .hkFont(15)
                    .foregroundStyle(palette.inkSecondary)
            }
            if let tid = task.t3ThreadId, !tid.isEmpty {
                SpaceActionPill(label: "进工坊查看", style: .recommended) {
                    let jump = T3ThreadJumpTarget(threadId: tid, environmentId: task.t3EnvId ?? "", title: task.title)
                    dismiss()
                    Task { @MainActor in
                        try? await Task.sleep(for: .milliseconds(260))
                        life.openT3Thread(jump)
                    }
                }
            } else if let did = task.deliverableId, did > 0 {
                SpaceActionPill(label: "查看改动与截图", style: .recommended) {
                    dismiss()
                    life.activeDeliverableID = did
                }
            }
            Spacer()
        }
        .padding(20)
        .background(palette.canvas.ignoresSafeArea())
    }
}

/// SOUL / 记忆 杂志风阅读器（1:1 复刻 `SOUL.md` / `MEMORY.md` 弹窗）。
private struct SoulMemoryReaderSheet: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.dismiss) private var dismiss
    let kind: NijikaProfileSheet.ReaderCardKind
    var onDismissAll: () -> Void = {}

    var body: some View {
        NavigationStack {
            ScrollView(showsIndicators: false) {
                VStack(alignment: .leading, spacing: 18) {
                    if kind == .soul {
                        Text("这是虹夏最近在想的事和随手记下的念头。")
                            .hkFont(14.5)
                            .italic()
                            .foregroundStyle(palette.inkMuted)
                        let thoughts = (life.companionPulse?.nijikaThoughts ?? []).filter { !$0.displayLine.isEmpty }
                        if thoughts.isEmpty {
                            Text("她今天很安静，还没写新随笔。")
                                .hkFont(15)
                                .foregroundStyle(palette.inkSecondary)
                        } else {
                            ForEach(thoughts) { t in
                                VStack(alignment: .leading, spacing: 6) {
                                    Text(t.displayLine)
                                        .hkFont(16, .medium)
                                        .lineSpacing(4)
                                        .foregroundStyle(palette.inkPrimary)
                                    Button("接着聊这句 ›") {
                                        HibiHaptics.light()
                                        dismiss()
                                        onDismissAll()
                                        Task {
                                            await life.askAboutSpace(.sanctuary, object: t.id, label: "她的随笔", prefill: "刚才看到你写的「\(t.displayLine)」，聊聊这个吧")
                                        }
                                    }
                                    .hkFont(13, .medium)
                                    .foregroundStyle(palette.inkMuted)
                                    .buttonStyle(.plain)
                                }
                                SpaceThinRule()
                            }
                        }
                    } else {
                        Text("虹夏从日常对话里记下对你的理解。如果哪条不准，可以直接改或让她别记。")
                            .hkFont(14.5)
                            .italic()
                            .foregroundStyle(palette.inkMuted)
                        let portraits = life.actionablePortraits
                        if portraits.isEmpty {
                            Text("目前没有待确认的新记忆条目。")
                                .hkFont(15)
                                .foregroundStyle(palette.inkSecondary)
                        } else {
                            ForEach(portraits) { item in
                                PortraitDecideRow(item: item, highlightPrimary: false)
                                SpaceThinRule()
                            }
                        }
                    }
                }
                .padding(20)
            }
            .background(palette.canvas.ignoresSafeArea())
            .navigationTitle(kind == .soul ? "SOUL" : "记忆")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        HibiHaptics.light()
                        dismiss()
                    } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 14, weight: .semibold))
                    }
                    .accessibilityLabel("关闭")
                }
            }
        }
        .preferredColorScheme(palette.preferredColorScheme)
    }
}
