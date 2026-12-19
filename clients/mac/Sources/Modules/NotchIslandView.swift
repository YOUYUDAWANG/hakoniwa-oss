import AppKit
import SwiftUI
import UniformTypeIdentifiers

/// 贴合 MacBook 硬件刘海的灵动岛轮廓：顶部两侧带顺滑内凹圆弧（与屏幕黑边无缝相接），底部大圆角。
struct NotchIslandShape: Shape {
    var topCornerRadius: CGFloat
    var bottomCornerRadius: CGFloat

    var animatableData: AnimatablePair<CGFloat, CGFloat> {
        get { AnimatablePair(topCornerRadius, bottomCornerRadius) }
        set {
            topCornerRadius = newValue.first
            bottomCornerRadius = newValue.second
        }
    }

    func path(in rect: CGRect) -> Path {
        let tr = min(topCornerRadius, rect.width / 6, rect.height / 2)
        let br = min(bottomCornerRadius, (rect.width - tr * 2) / 2, rect.height - tr)
        var p = Path()
        // 左上外沿贴顶边，向内凹折进竖边
        p.move(to: CGPoint(x: rect.minX, y: rect.minY))
        p.addQuadCurve(
            to: CGPoint(x: rect.minX + tr, y: rect.minY + tr),
            control: CGPoint(x: rect.minX + tr, y: rect.minY)
        )
        // 左侧竖边 → 左下圆角
        p.addLine(to: CGPoint(x: rect.minX + tr, y: rect.maxY - br))
        p.addQuadCurve(
            to: CGPoint(x: rect.minX + tr + br, y: rect.maxY),
            control: CGPoint(x: rect.minX + tr, y: rect.maxY)
        )
        // 底边 → 右下圆角
        p.addLine(to: CGPoint(x: rect.maxX - tr - br, y: rect.maxY))
        p.addQuadCurve(
            to: CGPoint(x: rect.maxX - tr, y: rect.maxY - br),
            control: CGPoint(x: rect.maxX - tr, y: rect.maxY)
        )
        // 右侧竖边 → 右上内凹圆弧贴回顶边
        p.addLine(to: CGPoint(x: rect.maxX - tr, y: rect.minY + tr))
        p.addQuadCurve(
            to: CGPoint(x: rect.maxX, y: rect.minY),
            control: CGPoint(x: rect.maxX - tr, y: rect.minY)
        )
        p.closeSubpath()
        return p
    }
}

/// 音栖播放时的 30fps 连续暖琥珀音浪（仅在播歌态驱动 TimelineView，静止零耗电）
private struct NotchWaveView: View {
    let active: Bool
    private let amber = Color(red: 0.94, green: 0.68, blue: 0.34)

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 30.0, paused: !active)) { ctx in
            let t = ctx.date.timeIntervalSinceReferenceDate
            HStack(spacing: 2.2) {
                ForEach(0..<4, id: \.self) { i in
                    let h = barHeight(index: i, t: t)
                    Capsule()
                        .fill(amber)
                        .frame(width: 2.2, height: h)
                }
            }
            .frame(height: 14)
        }
        .animation(.easeOut(duration: 0.18), value: active)
    }

    private func barHeight(index i: Int, t: TimeInterval) -> CGFloat {
        guard active else { return 3.5 }
        let freq: [Double] = [4.8, 6.2, 5.4, 7.0]
        let phase: [Double] = [0.0, 1.35, 2.6, 4.1]
        let s1 = sin(t * freq[i] + phase[i])
        let s2 = sin(t * (freq[i] * 0.57) + phase[i] * 1.7)
        let norm = max(0, min(1, 0.5 + 0.34 * s1 + 0.16 * s2))
        return 3.5 + CGFloat(norm) * 10.0
    }
}

struct HKNotchIslandRootView: View {
    @ObservedObject var island: NotchIslandModule
    @ObservedObject var prefs: HKNotchPreferences
    @ObservedObject var curtain: NotchCurtainClient
    @ObservedObject var call: VoiceCallEngine
    @ObservedObject var music: MusicWidgetBridge
    @ObservedObject var metrics: HKSystemMetrics
    @ObservedObject var focus: ADHDNotchController
    @ObservedObject var shelf: HKNotchShelfStore

    @Namespace private var tabNS
    @State private var scrubFraction: Double? = nil
    @State private var callTypedDraft: String = ""
    @State private var showCallTextInput: Bool = false
    @FocusState private var xiaoxiaInputFocused: Bool

    private let amber = Color(red: 0.94, green: 0.68, blue: 0.34)
    private let mint = Color(red: 0.16, green: 0.74, blue: 0.55)
    private let warn = Color(red: 0.90, green: 0.63, blue: 0.22)
    private let danger = Color(red: 0.90, green: 0.34, blue: 0.32)

    private var showVisibleIsland: Bool {
        island.isExpanded || island.hasLiveCompactActivity
    }

    private var islandWidth: CGFloat {
        if island.isExpanded { return island.expandedWidth }
        if island.hasLiveCompactActivity { return island.currentCompactWidth }
        return island.geometry.notchWidth
    }

    private var islandHeight: CGFloat {
        if island.isExpanded { return island.expandedHeight }
        return island.geometry.notchHeight + (island.hoverPeeking ? 2 : 0)
    }

    /// 顶部外扩内凹圆弧占据的横向偏移：真实黑框内壁位于左右各 inset 此宽度处
    private var flareInset: CGFloat {
        island.isExpanded ? 14 : (island.hoverPeeking ? 10 : 9)
    }

    private var shape: NotchIslandShape {
        NotchIslandShape(
            topCornerRadius: flareInset,
            bottomCornerRadius: island.isExpanded ? 24 : (island.hoverPeeking ? 14 : 13)
        )
    }

    var body: some View {
        ZStack(alignment: .top) {
            Color.clear
            ZStack(alignment: .top) {
                if showVisibleIsland {
                    ZStack {
                        shape.fill(Color.black)

                        if island.isExpanded && island.activeTab == .music && prefs.albumGlow,
                           let cover = music.coverImage {
                            Image(nsImage: cover)
                                .resizable()
                                .aspectRatio(contentMode: .fill)
                                .frame(width: islandWidth, height: islandHeight)
                                .blur(radius: 36)
                                .saturation(1.25)
                                .opacity(island.contentVisible ? 0.26 : 0)
                                .overlay(
                                    LinearGradient(
                                        colors: [
                                            Color.black.opacity(0.76),
                                            Color.black.opacity(0.46),
                                            Color.black.opacity(0.80),
                                        ],
                                        startPoint: .top,
                                        endPoint: .bottom
                                    )
                                )
                                .clipShape(shape)
                                .allowsHitTesting(false)
                                .animation(.easeInOut(duration: 0.35), value: music.currentSnapshot.coverKey)
                                .animation(.easeOut(duration: 0.22), value: island.contentVisible)
                        }
                    }
                    .overlay(
                        shape
                            .stroke(
                                island.isDropTargeted
                                    ? mint.opacity(0.78)
                                    : Color.white.opacity(island.isExpanded ? 0.14 : (island.hoverPeeking ? 0.12 : 0.08)),
                                lineWidth: island.isDropTargeted ? 1.5 : 0.8
                            )
                            .clipShape(shape)
                    )
                    .shadow(
                        color: Color.black.opacity(island.isExpanded ? 0.50 : 0.22),
                        radius: island.isExpanded ? 22 : 6,
                        x: 0,
                        y: island.isExpanded ? 11 : 2
                    )
                }

                if island.isExpanded {
                    expandedContent
                        .opacity(island.contentVisible ? 1 : 0)
                        .blur(radius: island.contentVisible ? 0 : 7)
                        .scaleEffect(island.contentVisible ? 1 : 0.93, anchor: .top)
                        .allowsHitTesting(island.contentVisible)
                } else if island.hasLiveCompactActivity {
                    compactEarsContent
                        .transition(.opacity)
                }
            }
            .frame(width: islandWidth, height: islandHeight, alignment: .top)
            .contentShape(Rectangle())
            .onTapGesture {
                if !island.isExpanded {
                    island.toggleExpanded()
                }
            }
            .contextMenu {
                Button("灵动岛设置…") {
                    island.collapse(force: true)
                    island.onOpenSettings?()
                }
                if island.isExpanded {
                    Button("收起灵动岛") { island.collapse(force: true) }
                } else {
                    Button("展开灵动岛") { island.toggleExpanded() }
                }
            }
            .onDrop(of: [.fileURL, .image], isTargeted: $island.isDropTargeted) { providers in
                handleDrop(providers)
            }
            .animation(island.isExpanded ? prefs.animStyle.openSpring : prefs.animStyle.closeSpring, value: island.isExpanded)
            .animation(prefs.animStyle.earSpring, value: islandWidth)
            .animation(prefs.animStyle.earSpring, value: islandHeight)
        }
        .frame(width: NotchIslandModule.canvasWidth, height: NotchIslandModule.canvasHeight, alignment: .top)
        .preferredColorScheme(.dark)
    }

    // MARK: - 收起态：硬件刘海左右耳翼

    private var compactEarsContent: some View {
        let notchW = island.geometry.notchWidth
        let h = island.geometry.notchHeight
        let earPad = flareInset + 12
        return HStack(spacing: 0) {
            compactLeftEar
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.leading, earPad)

            Color.clear.frame(width: notchW)

            compactRightEar
                .frame(maxWidth: .infinity, alignment: .trailing)
                .padding(.trailing, earPad)
        }
        .frame(height: h)
    }

    @ViewBuilder
    private var compactLeftEar: some View {
        if island.isDropTargeted {
            HStack(spacing: 5) {
                Image(systemName: "tray.and.arrow.down.fill")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(mint)
                Text("松手暂存")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(.white)
            }
        } else if call.phase.isActive {
            HStack(spacing: 5) {
                Circle()
                    .fill(call.phase == .speaking ? amber : mint)
                    .frame(width: 6.5, height: 6.5)
                Text(call.selectedVoiceName)
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(.white.opacity(0.94))
                    .lineLimit(1)
            }
        } else if let firstTask = curtain.activeTasks.first {
            HStack(spacing: 5) {
                Circle()
                    .fill(firstTask.phase == "stalled" ? danger : amber)
                    .frame(width: 6, height: 6)
                Text(firstTask.needsAttention ? firstTask.attentionBadge : firstTask.kindLabel)
                    .font(.system(size: 10.5, weight: .semibold))
                    .foregroundStyle(firstTask.needsAttention ? (firstTask.phase == "stalled" ? danger : amber) : .white.opacity(0.9))
                    .lineLimit(1)
            }
        } else if curtain.dndActive {
            HStack(spacing: 4) {
                Image(systemName: "moon.fill")
                    .font(.system(size: 10, weight: .semibold))
                    .foregroundStyle(amber)
                Text("免打扰")
                    .font(.system(size: 10.5, weight: .semibold))
                    .foregroundStyle(.white.opacity(0.9))
            }
        } else if prefs.earMusic && music.currentSnapshot.effectivePlaying {
            Group {
                if let cover = music.coverImage {
                    Image(nsImage: cover)
                        .resizable()
                        .aspectRatio(contentMode: .fill)
                } else {
                    ZStack {
                        Color.white.opacity(0.12)
                        Image(systemName: "music.note")
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(amber)
                    }
                }
            }
            .frame(width: 20, height: 20)
            .clipShape(RoundedRectangle(cornerRadius: 5, style: .continuous))
        } else if prefs.earFocus && focus.hasActiveSession {
            HStack(spacing: 5) {
                Circle().fill(amber).frame(width: 6.5, height: 6.5)
                Text("专注")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(.white.opacity(0.92))
            }
        } else if prefs.earBurn && metrics.tokenFlow.effectiveTokensPerSec >= 15 {
            HStack(spacing: 4) {
                Circle().fill(mint).frame(width: 6, height: 6)
                Text(HKTokenFlowMonitor.compactRatePerSec(metrics.tokenFlow.effectiveTokensPerSec))
                    .font(.system(size: 10.5, weight: .semibold).monospacedDigit())
                    .foregroundStyle(mint)
                    .lineLimit(1)
            }
        } else {
            EmptyView()
        }
    }

    @ViewBuilder
    private var compactRightEar: some View {
        if island.isDropTargeted {
            Text("\(shelf.items.count) 项")
                .font(.system(size: 10.5, weight: .medium).monospacedDigit())
                .foregroundStyle(.white.opacity(0.75))
        } else if call.phase.isActive {
            HStack(spacing: 5) {
                NotchWaveView(active: call.phase == .speaking || call.micLevel > 0.08)
                Text(call.durationText)
                    .font(.system(size: 10.5, weight: .semibold).monospacedDigit())
                    .foregroundStyle(amber)
                    .lineLimit(1)
            }
        } else if !curtain.activeTasks.isEmpty {
            if curtain.attentionTaskCount > 0 {
                Text(curtain.attentionTaskCount == 1 ? "等你处理" : "\(curtain.attentionTaskCount) 项待处理")
                    .font(.system(size: 10.5, weight: .semibold).monospacedDigit())
                    .foregroundStyle(curtain.activeTasks.first?.phase == "stalled" ? danger : amber)
                    .lineLimit(1)
            } else {
                Text("\(curtain.activeTasks.count) 项进行中")
                    .font(.system(size: 10.5, weight: .semibold).monospacedDigit())
                    .foregroundStyle(amber)
                    .lineLimit(1)
            }
        } else if curtain.dndActive {
            Text(curtain.dndShortLabel.isEmpty ? "静默中" : curtain.dndShortLabel)
                .font(.system(size: 10.5, weight: .semibold).monospacedDigit())
                .foregroundStyle(amber)
                .lineLimit(1)
        } else if prefs.earMusic && music.currentSnapshot.effectivePlaying {
            NotchWaveView(active: true)
        } else if prefs.earFocus && focus.hasActiveSession {
            Text(focus.countdownText.isEmpty ? "进行中" : focus.countdownText)
                .font(.system(size: 11, weight: .semibold).monospacedDigit())
                .foregroundStyle(amber)
                .lineLimit(1)
        } else if prefs.earBurn && metrics.tokenFlow.effectiveTokensPerSec >= 15 {
            Text(HKTokenFlowMonitor.compactBarUSD(metrics.tokenFlow.todayCostUSD))
                .font(.system(size: 10.5, weight: .semibold).monospacedDigit())
                .foregroundStyle(.white.opacity(0.90))
                .lineLimit(1)
        } else {
            EmptyView()
        }
    }

    // MARK: - 展开态：刘海两翼动态页签 + 内容区

    private var expandedContent: some View {
        let isCompact = prefs.sizePreset == .compact
        let notchW = max(148, island.geometry.notchWidth - 10)
        let topH = island.geometry.notchHeight + 4
        let tabs = prefs.visibleNotchTabs
        let splitIdx = tabs.count <= 1 ? tabs.count : (tabs.count + 1) / 2
        let leftTabs = Array(tabs.prefix(splitIdx))
        let rightTabs = Array(tabs.dropFirst(splitIdx))
        // 内壁安全留白：在顶部外扩内凹圆弧（flareInset）之外，再额外留出充足的视觉边距
        let headerPad: CGFloat = flareInset + (isCompact ? 18 : 22)
        let bodyPad: CGFloat = flareInset + (isCompact ? 22 : 26)

        return VStack(spacing: 0) {
            HStack(spacing: 0) {
                HStack(spacing: isCompact ? 4 : 6) {
                    ForEach(leftTabs) { tab in
                        tabPill(tab, compact: isCompact)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.leading, headerPad)

                // 物理摄像头避让区
                Color.clear.frame(width: notchW)

                HStack(spacing: isCompact ? 4 : 6) {
                    ForEach(rightTabs) { tab in
                        tabPill(tab, compact: isCompact)
                    }
                    Button {
                        prefs.performHaptic(.alignment)
                        island.collapse(force: true)
                        island.onOpenSettings?()
                    } label: {
                        Image(systemName: "gearshape")
                            .font(.system(size: 11, weight: .medium))
                            .foregroundStyle(.white.opacity(0.45))
                            .frame(width: 22, height: 22)
                            .contentShape(Circle())
                    }
                    .buttonStyle(.plain)
                    .help("灵动岛设置")
                }
                .frame(maxWidth: .infinity, alignment: .trailing)
                .padding(.trailing, headerPad - 2)
            }
            .padding(.top, 2)
            .frame(height: topH)

            ZStack {
                if island.showCallView || call.phase.isActive {
                    xiaoxiaTabBody
                } else {
                    switch island.activeTab {
                    case .xiaoxia: xiaoxiaTabBody
                    case .music: musicTabBody
                    case .burn: burnTabBody
                    case .focus: focusTabBody
                    case .shelf: shelfTabBody
                    }
                }
            }
            .id(island.activeTab)
            .transition(.asymmetric(
                insertion: .opacity.combined(with: .scale(scale: 0.985)),
                removal: .opacity
            ))
            .animation(.easeOut(duration: 0.16), value: island.activeTab)
            .padding(.horizontal, bodyPad)
            .padding(.top, isCompact ? 12 : 14)
            .padding(.bottom, isCompact ? 16 : 20)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        }
    }

    private func iconForTab(_ tab: HKNotchTab) -> String {
        switch tab {
        case .xiaoxia: return "sparkles"
        case .music:   return "music.note"
        case .burn:    return "bolt.fill"
        case .focus:   return "timer"
        case .shelf:   return "tray.full"
        }
    }

    // MARK: - Tab 0: 小夏刘海幕布 + 实时角色语音电话

    private var xiaoxiaTabBody: some View {
        VStack(alignment: .leading, spacing: 9) {
            // 顶部一行：极简 4 控件（主窗直达 / 自动预备 / 免打扰 / 打电话）
            HStack(spacing: 6) {
                curtainQuickChip(icon: "arrow.up.right.square", title: "主窗") {
                    island.collapse(force: true)
                    island.onOpenPosture?("talk")
                }
                if curtain.decisionPreview.count > 0 {
                    Button {
                        island.collapse(force: true)
                        island.onOpenDecide?()
                    } label: {
                        HStack(spacing: 3.5) {
                            Circle().fill(amber).frame(width: 5, height: 5)
                            Text("定 \(curtain.decisionPreview.count)")
                                .font(.system(size: 10.5, weight: .semibold).monospacedDigit())
                        }
                        .foregroundStyle(amber)
                        .padding(.horizontal, 7.5)
                        .padding(.vertical, 3.5)
                        .background(Capsule().fill(amber.opacity(0.16)))
                    }
                    .buttonStyle(.plain)
                }

                Spacer(minLength: 4)

                // 自动预备一键切换（Grok Bot 主动预备状态）
                Button {
                    Task { await curtain.toggleEventTasksMode() }
                } label: {
                    HStack(spacing: 3.5) {
                        Circle()
                            .fill(curtain.eventTasksMode == "prepare" ? mint : (curtain.eventTasksMode == "observe" ? amber : Color.white.opacity(0.35)))
                            .frame(width: 5, height: 5)
                        Text(curtain.eventModeBusy ? "…" : curtain.eventModeShortLabel)
                            .font(.system(size: 10.5, weight: .medium))
                    }
                    .foregroundStyle(curtain.eventTasksMode == "prepare" ? mint : .white.opacity(0.76))
                    .padding(.horizontal, 7.5)
                    .padding(.vertical, 3.5)
                    .background(Capsule().fill(curtain.eventTasksMode == "prepare" ? mint.opacity(0.16) : Color.white.opacity(0.08)))
                }
                .buttonStyle(.plain)
                .disabled(curtain.eventModeBusy)

                // 免打扰快捷切换（Phase 3 /api/proactivity/policy）
                Menu {
                    Button("静默 30 分钟") { Task { await curtain.setDND(minutes: 30) } }
                    Button("静默 1 小时") { Task { await curtain.setDND(minutes: 60) } }
                    Button("静默 2 小时") { Task { await curtain.setDND(minutes: 120) } }
                    if curtain.dndActive {
                        Divider()
                        Button("立即恢复打扰") { Task { await curtain.setDND(minutes: 0) } }
                    }
                } label: {
                    HStack(spacing: 3.5) {
                        Image(systemName: curtain.dndActive ? "moon.fill" : "moon")
                            .font(.system(size: 10, weight: .semibold))
                        Text(curtain.dndActive ? (curtain.dndShortLabel.isEmpty ? "静默" : curtain.dndShortLabel) : "免打扰")
                            .font(.system(size: 10.5, weight: .medium).monospacedDigit())
                    }
                    .foregroundStyle(curtain.dndActive ? amber : .white.opacity(0.72))
                    .padding(.horizontal, 8)
                    .padding(.vertical, 3.5)
                    .background(Capsule().fill(curtain.dndActive ? amber.opacity(0.16) : Color.white.opacity(0.08)))
                }
                .menuStyle(.borderlessButton)
                .fixedSize()

                // 实时电话入口（点击直接开拨或切回通话条）
                Button {
                    if call.phase.isActive {
                        island.showCallView.toggle()
                    } else {
                        island.showCallView = true
                        call.startCall()
                    }
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: call.phase.isActive ? "waveform" : "phone.fill")
                            .font(.system(size: 10, weight: .semibold))
                        Text(call.phase.isActive ? call.durationText : "打电话")
                            .font(.system(size: 10.5, weight: .semibold).monospacedDigit())
                    }
                    .foregroundStyle(call.phase.isActive ? .black : .white)
                    .padding(.horizontal, 9)
                    .padding(.vertical, 3.5)
                    .background(Capsule().fill(call.phase.isActive ? amber : Color.white.opacity(0.14)))
                }
                .buttonStyle(.plain)
            }

            if island.showCallView || call.phase.isActive {
                xiaoxiaVoiceCallBody
            } else {
                xiaoxiaQuickTextBody
            }
        }
        .onChange(of: island.focusInputNonce) { _, _ in
            xiaoxiaInputFocused = true
        }
        .onChange(of: xiaoxiaInputFocused) { _, focused in
            island.isEditingInput = focused
        }
    }

    private func curtainQuickChip(icon: String, title: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 3.5) {
                Image(systemName: icon)
                    .font(.system(size: 9.5, weight: .medium))
                Text(title)
                    .font(.system(size: 10.5, weight: .medium))
            }
            .foregroundStyle(.white.opacity(0.76))
            .padding(.horizontal, 7.5)
            .padding(.vertical, 3.5)
            .background(Capsule().fill(Color.white.opacity(0.08)))
        }
        .buttonStyle(.plain)
    }

    private var xiaoxiaQuickTextBody: some View {
        VStack(alignment: .leading, spacing: 8) {
            // 输入行：点击自动获取焦点；回车发送；生成中展示诚实停止按钮
            HStack(spacing: 8) {
                TextField("问小夏一句，或交代后台事项…", text: $curtain.inputText)
                    .textFieldStyle(.plain)
                    .font(.system(size: 12.5))
                    .foregroundStyle(.white)
                    .focused($xiaoxiaInputFocused)
                    .onSubmit {
                        curtain.sendQuickMessage()
                    }
                    .onTapGesture {
                        island.requestInputFocus()
                    }

                if curtain.isSending {
                    Button {
                        curtain.stopActiveReply()
                    } label: {
                        HStack(spacing: 3) {
                            Image(systemName: "stop.fill")
                                .font(.system(size: 8.5, weight: .bold))
                            Text(curtain.isStopping ? "停…" : "停")
                                .font(.system(size: 11, weight: .semibold))
                        }
                        .foregroundStyle(.white)
                        .padding(.horizontal, 9)
                        .padding(.vertical, 4.5)
                        .background(Capsule().fill(danger))
                    }
                    .buttonStyle(.plain)
                    .disabled(curtain.isStopping)
                } else {
                    Button {
                        curtain.sendQuickMessage()
                    } label: {
                        Image(systemName: "arrow.up")
                            .font(.system(size: 11, weight: .bold))
                            .foregroundStyle(.black)
                            .frame(width: 24, height: 24)
                            .background(Circle().fill(amber))
                    }
                    .buttonStyle(.plain)
                    .disabled(curtain.inputText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
            .padding(.horizontal, 11)
            .padding(.vertical, 7)
            .background(
                RoundedRectangle(cornerRadius: 11, style: .continuous)
                    .fill(Color.white.opacity(0.08))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 11, style: .continuous)
                    .stroke(xiaoxiaInputFocused ? amber.opacity(0.55) : Color.white.opacity(0.10), lineWidth: 0.9)
            )

            // 回复区或后台活跃任务区
            if !curtain.replyText.isEmpty || curtain.isSending {
                VStack(alignment: .leading, spacing: 3) {
                    Text(curtain.replyText.isEmpty ? "小夏正在想…" : curtain.replyText)
                        .font(.system(size: 11.5))
                        .foregroundStyle(.white.opacity(0.90))
                        .lineLimit(3)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    if !curtain.statusNotice.isEmpty {
                        Text(curtain.statusNotice)
                            .font(.system(size: 10))
                            .foregroundStyle(amber.opacity(0.9))
                            .lineLimit(1)
                    }
                }
                .onTapGesture {
                    island.collapse(force: true)
                    island.onOpenPosture?("talk")
                }
            } else if !curtain.activeTasks.isEmpty {
                VStack(alignment: .leading, spacing: 5) {
                    ForEach(Array(curtain.activeTasks.prefix(2))) { task in
                        curtainTaskRow(task)
                    }
                    if curtain.activeTasks.count > 2 {
                        Button {
                            island.collapse(force: true)
                            island.onOpenPosture?("talk")
                        } label: {
                            HStack(spacing: 4) {
                                Text("还有 \(curtain.activeTasks.count - 2) 项任务 · 打开全部")
                                    .font(.system(size: 10, weight: .medium))
                                Image(systemName: "chevron.right")
                                    .font(.system(size: 8.5, weight: .semibold))
                            }
                            .foregroundStyle(.white.opacity(0.56))
                            .padding(.leading, 4)
                        }
                        .buttonStyle(.plain)
                    }
                }
            } else if !curtain.statusNotice.isEmpty {
                Text(curtain.statusNotice)
                    .font(.system(size: 11))
                    .foregroundStyle(amber.opacity(0.92))
                    .lineLimit(2)
            } else if !curtain.decisionPreview.topTitle.isEmpty {
                Button {
                    island.collapse(force: true)
                    island.onOpenDecide?()
                } label: {
                    HStack(spacing: 7) {
                        Circle().fill(amber).frame(width: 5.5, height: 5.5)
                        Text("等你定：\(curtain.decisionPreview.topTitle)")
                            .font(.system(size: 11.5))
                            .foregroundStyle(.white.opacity(0.84))
                            .lineLimit(1)
                        Spacer()
                        Image(systemName: "chevron.right")
                            .font(.system(size: 9.5, weight: .semibold))
                            .foregroundStyle(.white.opacity(0.4))
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 7)
                    .background(RoundedRectangle(cornerRadius: 10, style: .continuous).fill(Color.white.opacity(0.06)))
                }
                .buttonStyle(.plain)
            } else if let receipt = curtain.recentReceipts.first {
                Button {
                    island.collapse(force: true)
                    island.onOpenTaskThread?(receipt.taskThreadID)
                } label: {
                    HStack(spacing: 7) {
                        Circle()
                            .fill(receipt.receiptKind == "stalled" || receipt.receiptKind == "failed" ? danger : mint)
                            .frame(width: 5.5, height: 5.5)
                        VStack(alignment: .leading, spacing: 1) {
                            let tag = receipt.receiptKind == "done" ? "已完成"
                                : (receipt.receiptKind == "stalled" ? "已停滞"
                                : (receipt.receiptKind == "stopped" ? "已停止" : "未完成"))
                            Text("\(tag) · \(receipt.title)")
                                .font(.system(size: 11, weight: .medium))
                                .foregroundStyle(.white.opacity(0.86))
                                .lineLimit(1)
                            if !receipt.summary.isEmpty {
                                Text(receipt.summary)
                                    .font(.system(size: 9.8))
                                    .foregroundStyle(.white.opacity(0.50))
                                    .lineLimit(1)
                            }
                        }
                        Spacer(minLength: 4)
                        Image(systemName: "chevron.right")
                            .font(.system(size: 9.5, weight: .semibold))
                            .foregroundStyle(.white.opacity(0.42))
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 6.5)
                    .background(RoundedRectangle(cornerRadius: 10, style: .continuous).fill(Color.white.opacity(0.06)))
                }
                .buttonStyle(.plain)
            } else {
                Text("按 ⌃⌥Space 随时呼出 · ⌃⌥C 随时给小夏打电话")
                    .font(.system(size: 10.5))
                    .foregroundStyle(.white.opacity(0.45))
                    .lineLimit(1)
            }
        }
    }

    private func curtainTaskRow(_ task: HKCurtainTask) -> some View {
        let dotColor: Color = task.phase == "stalled" ? danger : (task.phase == "waiting_user" ? amber : mint)
        let rowBg: Color = task.needsAttention
            ? (task.phase == "stalled" ? danger.opacity(0.14) : amber.opacity(0.12))
            : Color.white.opacity(0.06)
        let rowStroke: Color = task.needsAttention
            ? (task.phase == "stalled" ? danger.opacity(0.35) : amber.opacity(0.35))
            : Color.white.opacity(0.08)

        return HStack(spacing: 8) {
            Button {
                island.collapse(force: true)
                if task.isTaskThread, let tid = task.threadID {
                    island.onOpenTaskThread?(tid)
                } else {
                    island.onOpenPosture?("talk")
                }
            } label: {
                HStack(spacing: 7.5) {
                    Circle().fill(dotColor).frame(width: 6, height: 6)
                    VStack(alignment: .leading, spacing: 1.5) {
                        HStack(spacing: 5) {
                            if task.needsAttention {
                                Text(task.attentionBadge)
                                    .font(.system(size: 9, weight: .bold))
                                    .foregroundStyle(task.phase == "stalled" ? .white : .black)
                                    .padding(.horizontal, 5)
                                    .padding(.vertical, 1)
                                    .background(Capsule().fill(dotColor))
                            }
                            if task.taskSource == "event" {
                                Text("自动预备")
                                    .font(.system(size: 8.8, weight: .semibold))
                                    .foregroundStyle(Color(red: 0.49, green: 0.83, blue: 0.99))
                                    .padding(.horizontal, 5)
                                    .padding(.vertical, 1)
                                    .background(Capsule().fill(Color(red: 0.22, green: 0.74, blue: 0.97).opacity(0.18)))
                            }
                            if !task.planBadge.isEmpty {
                                Text(task.planBadge)
                                    .font(.system(size: 8.8, weight: .semibold))
                                    .foregroundStyle(amber)
                                    .padding(.horizontal, 5)
                                    .padding(.vertical, 1)
                                    .background(Capsule().fill(amber.opacity(0.16)))
                            }
                            Text("\(task.kindLabel) · \(task.title)")
                                .font(.system(size: 11.2, weight: .medium))
                                .foregroundStyle(.white.opacity(0.94))
                                .lineLimit(1)
                        }
                        Text(task.statusText.isEmpty ? "正在后台推进…" : task.statusText)
                            .font(.system(size: 9.8))
                            .foregroundStyle(.white.opacity(0.56))
                            .lineLimit(1)
                    }
                    Spacer(minLength: 4)
                    if task.isTaskThread && task.needsAttention {
                        Text(task.phase == "waiting_user" ? "去确认" : "去查看")
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(task.phase == "stalled" ? .white : .black)
                            .padding(.horizontal, 7.5)
                            .padding(.vertical, 3)
                            .background(Capsule().fill(dotColor))
                    } else if task.isTaskThread && !task.stoppable && !task.stopping {
                        Image(systemName: "chevron.right")
                            .font(.system(size: 9.5, weight: .semibold))
                            .foregroundStyle(.white.opacity(0.42))
                    }
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            if task.stoppable && !task.stopping {
                Button("停止") {
                    curtain.stopBackgroundTask(task)
                }
                .font(.system(size: 10, weight: .semibold))
                .foregroundStyle(.white)
                .padding(.horizontal, 8)
                .padding(.vertical, 3)
                .background(Capsule().fill(danger.opacity(0.85)))
                .buttonStyle(.plain)
            } else if task.stopping {
                Text("停止中…")
                    .font(.system(size: 10))
                    .foregroundStyle(amber)
            }
        }
        .padding(.horizontal, 9.5)
        .padding(.vertical, 6)
        .background(RoundedRectangle(cornerRadius: 10, style: .continuous).fill(rowBg))
        .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous).stroke(rowStroke, lineWidth: 0.8))
    }

    private var xiaoxiaVoiceCallBody: some View {
        VStack(alignment: .leading, spacing: 8) {
            // 第一行：角色声线选择器（30 个 AnifLive 声线）+ 实时状态与电平
            HStack(spacing: 8) {
                Menu {
                    if call.voices.isEmpty {
                        Text("正在加载本地声线库…")
                    } else {
                        ForEach(call.voices) { v in
                            Button {
                                call.selectVoice(v.id)
                            } label: {
                                let mark = v.id == call.selectedVoiceID ? "✓ " : ""
                                let tag = v.ready ? "● 已就绪" : "○ 点选预热"
                                Text("\(mark)\(v.name)  [\(tag)]")
                            }
                        }
                    }
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "person.wave.2.fill")
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(amber)
                        Text(call.selectedVoiceName)
                            .font(.system(size: 11.5, weight: .semibold))
                            .foregroundStyle(.white)
                            .lineLimit(1)
                        if call.preparingVoiceID != nil {
                            Text("预热中…")
                                .font(.system(size: 9.5))
                                .foregroundStyle(amber)
                        }
                        Image(systemName: "chevron.down")
                            .font(.system(size: 8.5, weight: .semibold))
                            .foregroundStyle(.white.opacity(0.55))
                    }
                    .padding(.horizontal, 9)
                    .padding(.vertical, 4.5)
                    .background(Capsule().fill(Color.white.opacity(0.10)))
                }
                .menuStyle(.borderlessButton)
                .fixedSize()

                HStack(spacing: 5) {
                    Circle()
                        .fill(call.phase == .speaking ? amber : (call.phase.isActive ? mint : .white.opacity(0.35)))
                        .frame(width: 6, height: 6)
                    Text(call.phase.label)
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(.white.opacity(0.84))
                        .lineLimit(1)
                }

                Spacer(minLength: 4)

                // 麦克风实时电平或播音声浪
                NotchWaveView(active: call.phase == .speaking || (call.phase == .listening && call.micLevel > 0.08))
            }

            // 第二行：实时双工字幕（你说的 + 小夏日语口语回复）
            VStack(alignment: .leading, spacing: 3) {
                if !call.userCaption.isEmpty {
                    Text("你：\(call.userCaption)")
                        .font(.system(size: 10.5))
                        .foregroundStyle(.white.opacity(0.56))
                        .lineLimit(1)
                }
                Text(
                    !call.assistantCaption.isEmpty
                        ? call.assistantCaption
                        : (call.statusHint.isEmpty ? "中/日文都可以直接说，她会用角色声线实时回答你" : call.statusHint)
                )
                .font(.system(size: 12))
                .foregroundStyle(.white.opacity(0.92))
                .lineLimit(2)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 7)
            .background(RoundedRectangle(cornerRadius: 10, style: .continuous).fill(Color.white.opacity(0.06)))

            // 第三行：通话控制条（静音 / 打断 / 文字插话 / 拨打或挂断）
            HStack(spacing: 7) {
                if call.phase.isActive {
                    Button {
                        call.toggleMute()
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: call.isMuted ? "mic.slash.fill" : "mic.fill")
                                .font(.system(size: 10.5, weight: .semibold))
                            Text(call.isMuted ? "已静音" : "静音")
                                .font(.system(size: 11, weight: .medium))
                        }
                        .foregroundStyle(call.isMuted ? warn : .white.opacity(0.86))
                        .padding(.horizontal, 9.5)
                        .padding(.vertical, 5)
                        .background(Capsule().fill(Color.white.opacity(0.10)))
                    }
                    .buttonStyle(.plain)

                    if (call.phase == .listening || call.phase == .transcribing) && (call.isUserSpeaking || !call.pendingStitchedText.isEmpty) {
                        Button {
                            call.commitCurrentSpeechNow()
                        } label: {
                            HStack(spacing: 4) {
                                Image(systemName: "paperplane.fill")
                                    .font(.system(size: 10, weight: .semibold))
                                Text("说完了")
                                    .font(.system(size: 11, weight: .semibold))
                            }
                            .foregroundStyle(.black)
                            .padding(.horizontal, 10)
                            .padding(.vertical, 5)
                            .background(Capsule().fill(mint))
                        }
                        .buttonStyle(.plain)
                        .help("立即把刚才说的话发给小夏")
                    }

                    if call.phase == .speaking || call.phase == .thinking {
                        Button {
                            call.interruptAssistant()
                        } label: {
                            HStack(spacing: 4) {
                                Image(systemName: "hand.raised.fill")
                                    .font(.system(size: 10, weight: .semibold))
                                Text("打断")
                                    .font(.system(size: 11, weight: .semibold))
                            }
                            .foregroundStyle(.black)
                            .padding(.horizontal, 10)
                            .padding(.vertical, 5)
                            .background(Capsule().fill(amber))
                        }
                        .buttonStyle(.plain)
                    }

                    Button {
                        showCallTextInput.toggle()
                        if showCallTextInput { island.requestInputFocus() }
                    } label: {
                        Image(systemName: "keyboard")
                            .font(.system(size: 10.5, weight: .medium))
                            .foregroundStyle(.white.opacity(0.75))
                            .frame(width: 26, height: 24)
                            .background(Circle().fill(Color.white.opacity(0.09)))
                    }
                    .buttonStyle(.plain)
                    .help("安静环境用文字插话")

                    if showCallTextInput {
                        TextField("打字让她说…", text: $callTypedDraft)
                            .textFieldStyle(.plain)
                            .font(.system(size: 11.5))
                            .foregroundStyle(.white)
                            .padding(.horizontal, 8)
                            .padding(.vertical, 4)
                            .background(RoundedRectangle(cornerRadius: 8).fill(Color.white.opacity(0.09)))
                            .onSubmit {
                                let t = callTypedDraft
                                callTypedDraft = ""
                                call.sendTypedTurnInCall(t)
                            }
                    }

                    Spacer(minLength: 4)

                    Button {
                        call.endCall()
                        island.showCallView = false
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: "phone.down.fill")
                                .font(.system(size: 10.5, weight: .semibold))
                            Text("挂断")
                                .font(.system(size: 11, weight: .semibold))
                        }
                        .foregroundStyle(.white)
                        .padding(.horizontal, 11)
                        .padding(.vertical, 5)
                        .background(Capsule().fill(danger))
                    }
                    .buttonStyle(.plain)
                } else {
                    Button {
                        call.startCall()
                    } label: {
                        HStack(spacing: 5) {
                            Image(systemName: "phone.fill")
                                .font(.system(size: 10.5, weight: .semibold))
                            Text("立即拨通")
                                .font(.system(size: 11.5, weight: .semibold))
                        }
                        .foregroundStyle(.black)
                        .padding(.horizontal, 13)
                        .padding(.vertical, 5.5)
                        .background(Capsule().fill(amber))
                    }
                    .buttonStyle(.plain)

                    Spacer()

                    Button("返回文字") {
                        island.showCallView = false
                    }
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(.white.opacity(0.65))
                    .buttonStyle(.plain)
                }
            }
        }
    }

    private func tabPill(_ tab: HKNotchTab, compact: Bool) -> some View {
        let selected = island.activeTab == tab
        let badgeCount = tab == .shelf ? shelf.items.count : (tab == .xiaoxia ? curtain.attentionTaskCount : 0)
        let badgeFill = tab == .xiaoxia ? amber : mint
        return Button {
            island.selectTab(tab)
        } label: {
            HStack(spacing: compact ? 2.5 : 3.5) {
                Image(systemName: iconForTab(tab))
                    .font(.system(size: compact ? 9 : 9.5, weight: .semibold))
                Text(tab.rawValue)
                    .font(.system(size: compact ? 10.5 : 11, weight: selected ? .semibold : .medium))
                if badgeCount > 0 {
                    Text("\(badgeCount)")
                        .font(.system(size: 8.5, weight: .bold).monospacedDigit())
                        .foregroundStyle(.black)
                        .padding(.horizontal, 3.5)
                        .padding(.vertical, 0.5)
                        .background(Capsule().fill(badgeFill))
                }
            }
            .foregroundStyle(selected ? .white : .white.opacity(0.56))
            .padding(.horizontal, compact ? 7 : 9)
            .padding(.vertical, 4)
            .background {
                if selected {
                    Capsule()
                        .fill(Color.white.opacity(0.16))
                        .matchedGeometryEffect(id: "notchTabPill", in: tabNS)
                }
            }
            .fixedSize(horizontal: true, vertical: false)
        }
        .buttonStyle(.plain)
    }

    // MARK: - Tab 1: 音栖迷你播控 + 实时歌词

    private var musicTabBody: some View {
        let snap = music.currentSnapshot
        return Group {
            if !snap.hasSong {
                HStack(spacing: 14) {
                    ZStack {
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .fill(Color.white.opacity(0.06))
                        Image(systemName: "music.note")
                            .font(.system(size: 22, weight: .medium))
                            .foregroundStyle(.white.opacity(0.36))
                    }
                    .frame(width: 60, height: 60)

                    VStack(alignment: .leading, spacing: 6) {
                        Text("音栖暂未播放")
                            .font(.system(size: 13.5, weight: .semibold))
                            .foregroundStyle(.white.opacity(0.88))
                        Text("切回箱庭放首歌，这里会自动同步封面与歌词")
                            .font(.system(size: 11))
                            .foregroundStyle(.white.opacity(0.48))
                            .lineLimit(2)
                    }
                    Spacer(minLength: 4)
                    Button {
                        island.collapse(force: true)
                        HKModuleManager.shared.onOpenMainWindow?()
                    } label: {
                        Text("去听歌")
                            .font(.system(size: 11.5, weight: .semibold))
                            .foregroundStyle(.black)
                            .padding(.horizontal, 12)
                            .padding(.vertical, 6)
                            .background(Capsule().fill(amber))
                    }
                    .buttonStyle(.plain)
                }
                .frame(maxHeight: .infinity)
            } else {
                VStack(spacing: 14) {
                    HStack(spacing: 15) {
                        Button {
                            island.collapse(force: true)
                            HKModuleManager.shared.onOpenMainWindow?()
                        } label: {
                            Group {
                                if let cover = music.coverImage {
                                    Image(nsImage: cover)
                                        .resizable()
                                        .aspectRatio(contentMode: .fill)
                                } else {
                                    ZStack {
                                        Color.white.opacity(0.08)
                                        Image(systemName: "music.note")
                                            .font(.system(size: 20))
                                            .foregroundStyle(.white.opacity(0.5))
                                    }
                                }
                            }
                            .frame(width: 62, height: 62)
                            .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                            .shadow(color: .black.opacity(0.5), radius: 8, y: 4)
                        }
                        .buttonStyle(.plain)
                        .help("回到箱庭听歌")

                        VStack(alignment: .leading, spacing: 4) {
                            Text(snap.title.isEmpty ? "正在播放" : snap.title)
                                .font(.system(size: 14, weight: .semibold))
                                .foregroundStyle(.white)
                                .lineLimit(1)
                            if !snap.artist.isEmpty {
                                Text(snap.artist)
                                    .font(.system(size: 11.5))
                                    .foregroundStyle(.white.opacity(0.55))
                                    .lineLimit(1)
                            }
                            if !snap.lyricLine.isEmpty {
                                Text(snap.lyricLine)
                                    .font(.system(size: 12, weight: .medium))
                                    .foregroundStyle(amber.opacity(0.95))
                                    .lineLimit(1)
                                    .padding(.top, 2)
                            }
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)

                        HStack(spacing: 8) {
                            Button {
                                prefs.performHaptic(.alignment)
                                music.sendCommand(.previous)
                            } label: {
                                Image(systemName: "backward.fill")
                                    .font(.system(size: 12.5))
                                    .foregroundStyle(snap.canPrevious ? .white.opacity(0.82) : .white.opacity(0.28))
                                    .frame(width: 28, height: 28)
                            }
                            .buttonStyle(.plain)
                            .disabled(!snap.canPrevious)

                            Button {
                                prefs.performHaptic(.alignment)
                                music.sendCommand(.toggle)
                            } label: {
                                Image(systemName: snap.effectivePlaying ? "pause.fill" : "play.fill")
                                    .font(.system(size: 13.5, weight: .bold))
                                    .foregroundStyle(.black)
                                    .frame(width: 34, height: 34)
                                    .background(Circle().fill(amber))
                            }
                            .buttonStyle(.plain)

                            Button {
                                prefs.performHaptic(.alignment)
                                music.sendCommand(.next)
                            } label: {
                                Image(systemName: "forward.fill")
                                    .font(.system(size: 12.5))
                                    .foregroundStyle(snap.canNext ? .white.opacity(0.82) : .white.opacity(0.28))
                                    .frame(width: 28, height: 28)
                            }
                            .buttonStyle(.plain)
                            .disabled(!snap.canNext)
                        }
                    }

                    // 可点击/拖拽进度条（拖动时微微加粗、松手触觉反馈并通知音栖跳转）
                    let displayedFrac = scrubFraction ?? snap.progressFraction()
                    let displayedTime = scrubFraction.map { $0 * snap.duration } ?? snap.estimatedCurrentTime()
                    VStack(spacing: 3) {
                        GeometryReader { geo in
                            let w = max(geo.size.width, 1)
                            ZStack(alignment: .leading) {
                                Capsule()
                                    .fill(Color.white.opacity(scrubFraction != nil ? 0.22 : 0.14))
                                    .frame(height: scrubFraction != nil ? 5.5 : 3.5)
                                Capsule()
                                    .fill(amber)
                                    .frame(width: max(w * displayedFrac, 3), height: scrubFraction != nil ? 5.5 : 3.5)
                            }
                            .frame(height: 14)
                            .contentShape(Rectangle())
                            .gesture(
                                DragGesture(minimumDistance: 0)
                                    .onChanged { value in
                                        let f = min(max(Double(value.location.x / w), 0), 1)
                                        scrubFraction = f
                                    }
                                    .onEnded { value in
                                        let f = min(max(Double(value.location.x / w), 0), 1)
                                        scrubFraction = f
                                        prefs.performHaptic(.alignment)
                                        island.onSeekMusic?(f)
                                        DispatchQueue.main.asyncAfter(deadline: .now() + 0.35) {
                                            scrubFraction = nil
                                        }
                                    }
                            )
                            .animation(.easeOut(duration: 0.12), value: scrubFraction != nil)
                        }
                        .frame(height: 14)

                        HStack {
                            Text(formatMMSS(displayedTime))
                            Spacer()
                            Text(formatMMSS(snap.duration))
                        }
                        .font(.system(size: 9.5, weight: .medium).monospacedDigit())
                        .foregroundStyle(.white.opacity(scrubFraction != nil ? 0.72 : 0.42))
                    }
                }
                .frame(maxHeight: .infinity, alignment: .center)
            }
        }
    }

    // MARK: - Tab 2: AI 燃耗、今日等效 API 价格、额度与 4 节点

    private var burnTabBody: some View {
        let tf = metrics.tokenFlow
        let visibleSources = tf.sources.filter { $0.todayTokens > 0 || $0.todayCostUSD > 0 || $0.effectiveTokensPerSec >= 1 }
        return VStack(alignment: .leading, spacing: 10) {
            // 第一行：大数字今日等效 API 价格 + 实时流速 + HG 直达
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(tf.available ? HKTokenFlowMonitor.compactUSD(tf.todayCostUSD) : "$—")
                    .font(.system(size: 26, weight: .bold).monospacedDigit())
                    .tracking(-0.5)
                    .foregroundStyle(.white)

                Text("今日等效")
                    .font(.system(size: 10.5, weight: .medium))
                    .foregroundStyle(.white.opacity(0.48))

                Spacer()

                HStack(spacing: 6) {
                    Text(tf.available ? HKTokenFlowMonitor.compactRatePerSec(tf.effectiveTokensPerSec) : "离线")
                        .font(.system(size: 11.5, weight: .semibold).monospacedDigit())
                        .foregroundStyle(tf.effectiveTokensPerSec >= 1 ? mint : .white.opacity(0.5))
                        .padding(.horizontal, 8)
                        .padding(.vertical, 3)
                        .background(Capsule().fill((tf.effectiveTokensPerSec >= 1 ? mint : Color.white).opacity(0.13)))

                    if tf.todayTotalTokens > 0 {
                        Text(HKTokenFlowMonitor.compactCount(tf.todayTotalTokens))
                            .font(.system(size: 11, weight: .medium).monospacedDigit())
                            .foregroundStyle(.white.opacity(0.62))
                    }

                    Button {
                        island.collapse(force: true)
                        if let u = URL(string: "https://gateway.example.com") { NSWorkspace.shared.open(u) }
                    } label: {
                        Image(systemName: "arrow.up.right")
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(.white.opacity(0.65))
                            .frame(width: 22, height: 22)
                            .background(Circle().fill(Color.white.opacity(0.10)))
                    }
                    .buttonStyle(.plain)
                    .help("打开 HG 管理台")
                }
            }

            // 第二行：分源费用条（本机 / 网关 / 虹夏）
            if !visibleSources.isEmpty {
                HStack(spacing: 10) {
                    ForEach(visibleSources.prefix(3)) { src in
                        HStack(spacing: 4) {
                            Text(src.label)
                                .foregroundStyle(.white.opacity(0.54))
                            Text(src.todayCostUSD > 0 ? HKTokenFlowMonitor.compactUSD(src.todayCostUSD) : HKTokenFlowMonitor.compactCount(src.todayTokens))
                                .fontWeight(.semibold)
                                .foregroundStyle(.white.opacity(0.88))
                        }
                        .font(.system(size: 10.5).monospacedDigit())
                        .lineLimit(1)
                    }
                    Spacer()
                }
            }

            // 第三行：订阅额度条（Codex / Claude / xAI 横排紧凑展示）
            if !tf.quotas.isEmpty {
                HStack(spacing: 10) {
                    ForEach(tf.quotas.prefix(3)) { q in
                        let frac = min(max(q.primaryPct / 100.0, 0), 1)
                        let tint: Color = q.primaryPct < 15 ? danger : (q.primaryPct < 35 ? warn : mint)
                        VStack(alignment: .leading, spacing: 3) {
                            HStack(spacing: 3) {
                                Text(q.label)
                                    .foregroundStyle(.white.opacity(0.62))
                                Spacer(minLength: 2)
                                Text(String(format: "%.0f%%", q.primaryPct))
                                    .fontWeight(.semibold)
                                    .foregroundStyle(q.primaryPct < 35 ? tint : .white.opacity(0.88))
                            }
                            .font(.system(size: 10).monospacedDigit())
                            GeometryReader { geo in
                                ZStack(alignment: .leading) {
                                    Capsule().fill(Color.white.opacity(0.12))
                                    Capsule().fill(tint).frame(width: max(geo.size.width * frac, frac > 0 ? 3 : 0))
                                }
                            }
                            .frame(height: 3.5)
                        }
                        .frame(maxWidth: .infinity)
                    }
                }
            }

            Spacer(minLength: 0)

            // 第四行：4 节点脉搏
            if !tf.nodes.isEmpty {
                HStack(spacing: 12) {
                    ForEach(tf.nodes.prefix(4)) { node in
                        let dot: Color = node.status == "online" ? mint : (node.status == "warn" ? warn : danger)
                        HStack(spacing: 4) {
                            Circle().fill(dot).frame(width: 5.5, height: 5.5)
                            Text(node.label)
                                .font(.system(size: 10.5, weight: .medium))
                                .foregroundStyle(node.status == "online" ? .white.opacity(0.65) : dot)
                        }
                        .help(node.detail)
                    }
                    Spacer()
                }
            }
        }
    }

    // MARK: - Tab 3: 专注倒计时 & 工作断点（合并原专注浮条）

    private var focusTabBody: some View {
        VStack(alignment: .leading, spacing: 12) {
            if focus.hasActiveSession {
                HStack(alignment: .center, spacing: 12) {
                    VStack(alignment: .leading, spacing: 4) {
                        HStack(spacing: 6) {
                            Circle().fill(amber).frame(width: 7, height: 7)
                            Text(focus.displayTitle.isEmpty ? "专注进行中" : focus.displayTitle)
                                .font(.system(size: 13.5, weight: .semibold))
                                .foregroundStyle(.white)
                                .lineLimit(1)
                        }
                        Text("期间自动记录前景应用类别，完成时保存断点")
                            .font(.system(size: 10.5))
                            .foregroundStyle(.white.opacity(0.46))
                            .lineLimit(1)
                    }
                    Spacer()
                    Text(focus.countdownText.isEmpty ? "进行中" : focus.countdownText)
                        .font(.system(size: 24, weight: .bold).monospacedDigit())
                        .foregroundStyle(amber)
                }

                Spacer(minLength: 0)

                HStack(spacing: 8) {
                    Button { focus.finishActiveSession() } label: {
                        Text(focus.isBusy ? "收尾中…" : "完成并存断点")
                            .font(.system(size: 11.5, weight: .semibold))
                            .foregroundStyle(.black)
                            .padding(.horizontal, 14)
                            .padding(.vertical, 6.5)
                            .background(Capsule().fill(amber))
                    }
                    .buttonStyle(.plain)
                    .disabled(focus.isBusy)

                    Button { focus.saveCheckpoint() } label: {
                        Text("先记一下断点")
                            .font(.system(size: 11.5, weight: .medium))
                            .foregroundStyle(.white.opacity(0.85))
                            .padding(.horizontal, 12)
                            .padding(.vertical, 6.5)
                            .background(Capsule().fill(Color.white.opacity(0.11)))
                    }
                    .buttonStyle(.plain)
                    .disabled(focus.isBusy)

                    Spacer()
                }
            } else {
                VStack(alignment: .leading, spacing: 5) {
                    if focus.publishedUnauthorized {
                        Text("请先在箱庭主窗口登录")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(warn)
                    } else if !focus.publishedCheckpointNote.isEmpty {
                        Text("上次断点")
                            .font(.system(size: 10.5, weight: .medium))
                            .foregroundStyle(.white.opacity(0.46))
                        Text(focus.publishedCheckpointNote)
                            .font(.system(size: 13, weight: .medium))
                            .foregroundStyle(.white.opacity(0.92))
                            .lineLimit(2)
                    } else {
                        Text("随时开工")
                            .font(.system(size: 13.5, weight: .semibold))
                            .foregroundStyle(.white.opacity(0.92))
                        Text("选一档专注时长，或先把当前停手位置存成断点")
                            .font(.system(size: 11))
                            .foregroundStyle(.white.opacity(0.48))
                    }
                }

                Spacer(minLength: 0)

                HStack(spacing: 8) {
                    if focus.publishedUnauthorized {
                        Button { focus.retryAuth() } label: {
                            Text("重试同步")
                                .font(.system(size: 11.5, weight: .semibold))
                                .foregroundStyle(.black)
                                .padding(.horizontal, 14)
                                .padding(.vertical, 6.5)
                                .background(Capsule().fill(amber))
                        }
                        .buttonStyle(.plain)
                    } else {
                        Button { focus.startFocus(minutes: 25, prefix: "专注") } label: {
                            Text("25m 专注")
                                .font(.system(size: 11.5, weight: .semibold))
                                .foregroundStyle(.black)
                                .padding(.horizontal, 13)
                                .padding(.vertical, 6.5)
                                .background(Capsule().fill(amber))
                        }
                        .buttonStyle(.plain)
                        .disabled(focus.isBusy)

                        Button { focus.startFocus(minutes: 15, prefix: "短冲刺") } label: {
                            Text("15m 冲刺")
                                .font(.system(size: 11.5, weight: .medium))
                                .foregroundStyle(.white.opacity(0.90))
                                .padding(.horizontal, 12)
                                .padding(.vertical, 6.5)
                                .background(Capsule().fill(Color.white.opacity(0.12)))
                        }
                        .buttonStyle(.plain)
                        .disabled(focus.isBusy)

                        Button { focus.saveCheckpoint() } label: {
                            Text("存当前断点")
                                .font(.system(size: 11.5, weight: .medium))
                                .foregroundStyle(.white.opacity(0.78))
                                .padding(.horizontal, 11)
                                .padding(.vertical, 6.5)
                                .background(Capsule().fill(Color.white.opacity(0.08)))
                        }
                        .buttonStyle(.plain)
                        .disabled(focus.isBusy)
                    }
                    Spacer()
                }
            }
        }
    }

    // MARK: - Tab 4: 文件暂存架（拖进刘海暂存、拖出到任意 App、隔空投送）

    private var shelfTabBody: some View {
        VStack(alignment: .leading, spacing: 8) {
            if shelf.items.isEmpty {
                VStack(spacing: 8) {
                    Image(systemName: island.isDropTargeted ? "tray.and.arrow.down.fill" : "square.and.arrow.down.on.square")
                        .font(.system(size: 20, weight: .medium))
                        .foregroundStyle(island.isDropTargeted ? mint : .white.opacity(0.45))
                    Text(island.isDropTargeted ? "松手放进灵动岛暂存架" : "把文件或截图拖到顶部刘海暂存")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(island.isDropTargeted ? .white : .white.opacity(0.68))
                    Button {
                        shelf.pickFilesFromPanel()
                    } label: {
                        Text("从访达选文件")
                            .font(.system(size: 10.5, weight: .medium))
                            .foregroundStyle(.white.opacity(0.82))
                            .padding(.horizontal, 10)
                            .padding(.vertical, 4)
                            .background(Capsule().fill(Color.white.opacity(0.11)))
                    }
                    .buttonStyle(.plain)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(
                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                        .strokeBorder(
                            island.isDropTargeted ? mint.opacity(0.8) : Color.white.opacity(0.14),
                            style: StrokeStyle(lineWidth: 1, dash: [5, 4])
                        )
                )
            } else {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        ForEach(shelf.items) { item in
                            shelfCard(item)
                        }
                    }
                }
                .frame(maxHeight: 96)

                Spacer(minLength: 0)

                HStack(spacing: 8) {
                    Button {
                        shelf.airDrop(shelf.items.map(\.url))
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: "airplayaudio")
                                .font(.system(size: 10))
                            Text("隔空投送全部")
                        }
                        .font(.system(size: 10.5, weight: .semibold))
                        .foregroundStyle(.black)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 4.5)
                        .background(Capsule().fill(mint))
                    }
                    .buttonStyle(.plain)

                    Button { shelf.pickFilesFromPanel() } label: {
                        Text("添加")
                            .font(.system(size: 10.5, weight: .medium))
                            .foregroundStyle(.white.opacity(0.82))
                            .padding(.horizontal, 9)
                            .padding(.vertical, 4.5)
                            .background(Capsule().fill(Color.white.opacity(0.10)))
                    }
                    .buttonStyle(.plain)

                    Spacer()

                    Text("拖动卡片到任意 App 即可传出")
                        .font(.system(size: 10))
                        .foregroundStyle(.white.opacity(0.40))

                    Button { shelf.clearAll() } label: {
                        Text("清空")
                            .font(.system(size: 10.5, weight: .medium))
                            .foregroundStyle(.white.opacity(0.58))
                    }
                    .buttonStyle(.plain)
                }
            }
        }
    }

    private func shelfCard(_ item: HKNotchShelfItem) -> some View {
        VStack(spacing: 4) {
            ZStack(alignment: .topTrailing) {
                Image(nsImage: item.icon)
                    .resizable()
                    .interpolation(.high)
                    .aspectRatio(contentMode: .fit)
                    .frame(width: 36, height: 36)
                    .frame(maxWidth: .infinity)
                    .padding(.top, 6)

                Button { shelf.remove(item.id) } label: {
                    Image(systemName: "xmark.circle.fill")
                        .font(.system(size: 11))
                        .foregroundStyle(.white.opacity(0.45))
                }
                .buttonStyle(.plain)
                .padding(3)
            }

            Text(item.name)
                .font(.system(size: 10, weight: .medium))
                .foregroundStyle(.white.opacity(0.88))
                .lineLimit(1)
                .truncationMode(.middle)
                .padding(.horizontal, 5)

            Text(item.sizeText)
                .font(.system(size: 9).monospacedDigit())
                .foregroundStyle(.white.opacity(0.44))
                .lineLimit(1)
                .padding(.bottom, 5)
        }
        .frame(width: 82, height: 86)
        .background(
            RoundedRectangle(cornerRadius: 11, style: .continuous)
                .fill(Color.white.opacity(0.08))
                .overlay(
                    RoundedRectangle(cornerRadius: 11, style: .continuous)
                        .strokeBorder(Color.white.opacity(0.09), lineWidth: 0.5)
                )
        )
        .onDrag {
            NSItemProvider(contentsOf: item.url) ?? NSItemProvider()
        }
        .contextMenu {
            Button("隔空投送…") { shelf.airDrop([item.url]) }
            Button("拷贝文件") { shelf.copyToPasteboard(item) }
            Button("在访达中显示") { shelf.revealInFinder(item) }
            Divider()
            Button("移出暂存架") { shelf.remove(item.id) }
        }
        .help("\(item.name)（\(item.sizeText)）· 可直接拖到其他 App，右键隔空投送/拷贝")
    }

    // MARK: - Helpers

    private func formatMMSS(_ sec: Double) -> String {
        guard sec.isFinite, sec >= 0 else { return "0:00" }
        let s = Int(sec.rounded())
        return String(format: "%d:%02d", s / 60, s % 60)
    }

    private func handleDrop(_ providers: [NSItemProvider]) -> Bool {
        var accepted = false
        for p in providers {
            if p.hasItemConformingToTypeIdentifier(UTType.fileURL.identifier) {
                accepted = true
                p.loadItem(forTypeIdentifier: UTType.fileURL.identifier, options: nil) { raw, _ in
                    var url: URL?
                    if let u = raw as? URL { url = u }
                    else if let d = raw as? Data { url = URL(dataRepresentation: d, relativeTo: nil) }
                    else if let s = raw as? String { url = URL(string: s) }
                    if let url {
                        DispatchQueue.main.async {
                            shelf.addFiles([url])
                            prefs.performHaptic(.generic)
                            if prefs.autoOpenShelfOnDrag {
                                island.openTab(.shelf, pinned: false)
                            }
                        }
                    }
                }
            } else if p.hasItemConformingToTypeIdentifier(UTType.image.identifier) {
                accepted = true
                p.loadDataRepresentation(forTypeIdentifier: UTType.image.identifier) { data, _ in
                    if let data {
                        DispatchQueue.main.async {
                            shelf.addImageData(data)
                            prefs.performHaptic(.generic)
                            if prefs.autoOpenShelfOnDrag {
                                island.openTab(.shelf, pinned: false)
                            }
                        }
                    }
                }
            }
        }
        return accepted
    }
}
