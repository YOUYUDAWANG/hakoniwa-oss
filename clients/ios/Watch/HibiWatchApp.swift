import AppIntents
import SwiftUI
import WatchKit

/// 仅保留在 watchOS 主 App target，避免与 Widget Extension 重复声明导致系统丢弃快捷指令元数据。
struct HakoniwaWatchShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(
            intent: OpenHakoniwaWatchIntent(),
            phrases: [
                "打开\(.applicationName)",
                "打开\(.applicationName)表盘",
                "切到\(.applicationName)",
            ],
            shortTitle: "打开箱庭",
            systemImageName: "sun.max.fill"
        )
        AppShortcut(
            intent: TalkToNijikaWatchIntent(),
            phrases: [
                "用\(.applicationName)跟虹夏说",
                "在\(.applicationName)说话",
            ],
            shortTitle: "跟虹夏说",
            systemImageName: "waveform"
        )
        AppShortcut(
            intent: HakoniwaWatchCaptureIntent(),
            phrases: [
                "用\(.applicationName)标记此刻",
                "在\(.applicationName)记一下此刻",
            ],
            shortTitle: "标记此刻",
            systemImageName: "sparkle"
        )
    }
}

final class HibiWatchDelegate: NSObject, WKApplicationDelegate {
    func applicationDidFinishLaunching() {
        HakoniwaWatchShortcuts.updateAppShortcutParameters()
        // 后台冷唤醒瞬间第一时间登记 watchOS HealthKit 后台交付并激活 WCSession，不依赖 SwiftUI 视图挂载。
        WatchHealthSync.shared.startBackgroundDelivery()
        Task { @MainActor in
            _ = WatchRecorder.shared
        }
    }
}

@main
struct HibiWatchApp: App {
    @WKApplicationDelegateAdaptor(HibiWatchDelegate.self) private var watchDelegate
    @ObservedObject private var rec = WatchRecorder.shared
    @State private var selectedTab: Int = HibiWatchApp.initialTab
    @Environment(\.scenePhase) private var scenePhase
    #if DEBUG
    @Environment(\.isLuminanceReduced) private var dimmed
    private static let launch = UUID().uuidString.prefix(6)
    #endif

    private static var initialTab: Int {
        #if DEBUG
        return WatchDesignShot.page
        #else
        return 0
        #endif
    }

    var body: some Scene {
        WindowGroup {
            rootView
                .ignoresSafeArea(.all)
                .toolbar(.hidden, for: .navigationBar)
                .task {
                    WatchActionBridge.onAction = { cmd in
                        Task { @MainActor in
                            await handleActionCommand(cmd)
                        }
                    }
                    await rec.restoreIfNeeded()
                    if let pending = WatchActionBridge.consumePending() {
                        await handleActionCommand(pending)
                    }
                }
                #if DEBUG
                .onChange(of: dimmed) { _, value in rec.traceScreen(value ? "暗屏" : "亮屏") }
                .onChange(of: scenePhase, initial: true) { _, phase in
                    rec.traceScreen("\(phase) \(Self.launch)")
                }
                #endif
                .onChange(of: scenePhase) { _, phase in
                    if phase == .active, let pending = WatchActionBridge.consumePending() {
                        Task { @MainActor in
                            await handleActionCommand(pending)
                        }
                    }
                }
                .onOpenURL { url in
                    selectedTab = 0
                    Task {
                        if WatchComplicationStore.parseRoute(from: url) == .start, !rec.isRecording {
                            WKInterfaceDevice.current().play(.click)
                        }
                        await rec.handleIncomingURL(url)
                    }
                }
        }
    }

    @MainActor
    private func handleActionCommand(_ cmd: WatchActionCommand) async {
        switch cmd {
        case .openFace:
            selectedTab = 0
            WKInterfaceDevice.current().play(.click)
        case .startTalk:
            selectedTab = 1
            if rec.raiseToSpeak.isCapturing {
                rec.raiseToSpeak.finishCapture()
            } else if !rec.raiseToSpeak.isSending {
                rec.beginTalk(source: .manualTalk)
            }
        case .captureOrMark:
            if rec.isRecording {
                selectedTab = 0
                rec.addBookmark()
            } else {
                selectedTab = 1
                if case .capturing(.memo) = rec.raiseToSpeak.phase {
                    rec.raiseToSpeak.finishCapture()
                } else {
                    rec.beginTalk(source: .memo)
                }
            }
        }
    }

    @ViewBuilder
    private var rootView: some View {
        #if DEBUG
        if WatchDesignShot.showsComplications {
            WatchComplicationPreviewPage()
        } else if WatchDesignShot.forcedDimmed {
            WatchView(rec: rec, selectedTab: $selectedTab)
                .environment(\.isLuminanceReduced, true)
        } else {
            WatchView(rec: rec, selectedTab: $selectedTab)
        }
        #else
        WatchView(rec: rec, selectedTab: $selectedTab)
        #endif
    }
}

/// 自研无安全区裁切的双页横向滑动容器（彻底绕开 watchOS `TabView(.page)` 强制预留顶部 38pt / 底部 26pt 黑边的系统裁切行为）。
struct WatchView: View {
    @ObservedObject var rec: WatchRecorder
    @ObservedObject private var talk: WatchRaiseToSpeakEngine
    @Binding var selectedTab: Int
    @Environment(\.isLuminanceReduced) private var isLuminanceReduced
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @GestureState private var dragX: CGFloat = 0
    @State private var destination = WatchFaceContextCard.Destination.talk

    init(rec: WatchRecorder, selectedTab: Binding<Int> = .constant(0)) {
        self.rec = rec
        self._talk = ObservedObject(wrappedValue: rec.raiseToSpeak)
        self._selectedTab = selectedTab
    }

    var body: some View {
        ZStack {
            // Ultra 2 双指互点全局唯一路由（表盘页/控制页通用，无论是否开启 24h 录音或抬腕即说，始终优先唤醒/结束跟虹夏说话）
            Button {
                switch WatchRaiseToSpeakConfig.doubleTapTalkAction(
                    isCapturing: talk.isCapturing,
                    isSending: talk.isSending
                ) {
                case .startTalk:
                    rec.beginTalk(source: .manualTalk)
                case .finishCapture:
                    talk.finishCapture()
                case .ignore:
                    break
                }
            } label: {
                Color.clear.frame(width: 1, height: 1)
            }
            .buttonStyle(.plain)
            .opacity(0.001)
            .accessibilityLabel(talk.isCapturing ? "说完了发给虹夏" : "开始跟虹夏说")
            .handGestureShortcut(.primaryAction)

            GeometryReader { geo in
            let width = max(1, geo.size.width)
            let baseOffset = -CGFloat(selectedTab) * width
            let clampedDrag: CGFloat = {
                if selectedTab == 0 && dragX > 0 { return dragX * 0.2 }
                if selectedTab == 1 && dragX < 0 { return dragX * 0.2 }
                return dragX
            }()

            HStack(spacing: 0) {
                WatchCompanionFaceView(rec: rec) { target in
                    destination = target
                    selectedTab = 1
                }
                    .frame(width: width, height: geo.size.height)
                    .accessibilityHidden(selectedTab != 0)

                WatchSecondControlPage(rec: rec, isVisible: selectedTab == 1, destination: $destination) {
                    selectedTab = 0
                }
                    .frame(width: width, height: geo.size.height)
                    .accessibilityHidden(selectedTab != 1)
            }
            .offset(x: baseOffset + clampedDrag)
            .animation(reduceMotion ? nil : .snappy(duration: 0.22, extraBounce: 0), value: selectedTab)
            .gesture(
                DragGesture(minimumDistance: 16, coordinateSpace: .local)
                    .updating($dragX) { value, state, _ in
                        if abs(value.translation.width) > abs(value.translation.height) {
                            state = value.translation.width
                        }
                    }
                    .onEnded { value in
                        guard abs(value.translation.width) > abs(value.translation.height) else { return }
                        let predicted = value.predictedEndTranslation.width
                        if selectedTab == 0 && (value.translation.width < -width * 0.24 || predicted < -width * 0.45) {
                            selectedTab = 1
                        } else if selectedTab == 1 && (value.translation.width > width * 0.24 || predicted > width * 0.45) {
                            selectedTab = 0
                        }
                    }
            )
            }
        }
        .ignoresSafeArea(.all)
        .toolbar(.hidden, for: .navigationBar)
        // 表盘页自己就是时间，收起系统右上角那个小时间；第 2 页照常显示。
        // 没有公开接口能做到，这个带下划线的修饰符在 watchOS 27 上仍然有效（仅自用，不上架）。
        ._statusBarHidden(selectedTab == 0)
        .onChange(of: selectedTab) { _, page in
            if page == 0 { destination = .talk }
        }
        .onChange(of: talk.phase) { _, phase in
            if case .capturing = phase {
                destination = .talk
                selectedTab = 1
            }
        }
        .onChange(of: isLuminanceReduced) { _, dimmed in
            if dimmed,
               selectedTab != 0,
               !WatchRaiseToSpeakEngine.shouldKeepControlPageOnDim(
                   isCapturing: rec.raiseToSpeak.isCapturing,
                   isSending: rec.raiseToSpeak.isSending,
                   lastReplyReceivedAt: rec.lastReplyReceivedAt
               ) {
                selectedTab = 0
            }
        }
    }
}

private struct WatchSecondControlPage: View {
    @ObservedObject var rec: WatchRecorder
    @ObservedObject private var talk: WatchRaiseToSpeakEngine
    @ObservedObject private var speaker = WatchVoiceSpeaker.shared
    @ObservedObject private var direct = WatchDirectClient.shared
    @AppStorage(WatchFaceStyle.storageKey) private var faceStyleRaw: String = WatchFaceStyle.modular.rawValue
    let isVisible: Bool
    @Binding var destination: WatchFaceContextCard.Destination
    let showFace: () -> Void
    @Environment(\.isLuminanceReduced) private var isLuminanceReduced
    @Environment(\.scenePhase) private var scenePhase

    init(rec: WatchRecorder, isVisible: Bool, destination: Binding<WatchFaceContextCard.Destination>, showFace: @escaping () -> Void) {
        self.rec = rec
        self._talk = ObservedObject(wrappedValue: rec.raiseToSpeak)
        self.isVisible = isVisible
        self._destination = destination
        self.showFace = showFace
    }

    @State private var settings = false
    @State private var expanded = false
    @State private var choices = false
    @State private var choosingFace = false

    private var faceList: some View {
        let sample = WatchFaceState(now: Date(), isRecording: false, flagged: false, needsAttention: false,
                                    dimmed: false, schedule: nil, battery: 86, sunFill: 0)
        return List(WatchFaceStyle.allCases) { style in
            Button {
                faceStyleRaw = style.rawValue
                choosingFace = false
                settings = false
                showFace()
            } label: {
                HStack(spacing: 9) {
                    style.face(sample).frame(width: 205, height: 251)
                        .scaleEffect(0.24).frame(width: 49.2, height: 60.24)
                        .clipShape(RoundedRectangle(cornerRadius: 10))
                        .allowsHitTesting(false).accessibilityHidden(true)
                    Text(style.title).font(.footnote)
                    Spacer(minLength: 0)
                    if faceStyleRaw == style.rawValue {
                        Image(systemName: "checkmark").foregroundStyle(WatchFacePalette.amber)
                    }
                }
            }
        }.navigationTitle("表盘")
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                if isLuminanceReduced {
                    Text(talk.isCapturing ? "正在听" : "箱庭").foregroundStyle(WatchFacePalette.sand)
                } else if destination == .recent {
                    Button("返回对话") { destination = .talk }
                    WristHistory(rec: rec)
                } else {
                    if destination == .decision, let card = rec.topDecision { decisionCard(card) }
                    if destination == .focus { focusSection }
                    if destination == .agenda {
                        if let schedule = rec.schedule {
                            TimelineView(.explicit([Date()] + schedule.boundaryDates(after: Date()))) { entry in
                                if let item = schedule.line(at: entry.date) { Text(item).font(.headline) }
                            }
                        } else if let previous = rec.previousSchedule {
                            Text("上次收到：\(previous)（待刷新）").font(.footnote)
                        }
                        if let weather = rec.weather, weather.isFresh {
                            Text(weather.rainHint ?? "\(weather.tempC)° · \(weather.condition)")
                                .foregroundStyle(WatchFacePalette.amberLight)
                        }
                    }
                    if talk.isCapturing {
                        HStack {
                            Text("正在听").foregroundStyle(WatchFacePalette.amberLight)
                            WatchMicLevelBars(level: rec.micLevel)
                        }
                    }
                    talkCard
                    if !talk.isCapturing {
                        if let spoken = rec.spoken {
                            Text(spoken).font(.footnote).foregroundStyle(WatchFacePalette.sand)
                                .lineLimit(expanded ? nil : 2)
                        }
                        if !talk.isSending {
                            if let status = rec.lastQuickNoteStatus {
                                Text(status).font(.footnote)
                            } else if let reply = rec.herLatestReply {
                                Button { expanded.toggle() } label: {
                                    Text(reply).font(.body).multilineTextAlignment(.leading)
                                        .lineLimit(expanded ? nil : 4).fixedSize(horizontal: false, vertical: true)
                                }.buttonStyle(.plain).accessibilityHint("展开或收起全文")
                                Button(speaker.isSpeaking ? "停播" : "朗读") { speaker.toggleSpeak(reply) }
                            }
                            if let status = rec.decisionStatus { Text(status).font(.footnote) }
                            if destination != .decision, let card = rec.topDecision { decisionCard(card) }
                            if destination != .focus, rec.activeFocus != nil { focusSection }
                            HStack {
                                Button("最近") { destination = .recent }
                                Button { choices = true } label: {
                                    Image(systemName: "ellipsis").frame(width: 44, height: 44)
                                }.accessibilityLabel("更多")
                            }
                        }
                    }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 15).padding(.top, 32).padding(.bottom, 18)
            .privacySensitive()
        }
        .id(destination)
        .confirmationDialog("更多", isPresented: $choices) {
            if rec.isRecording {
                Button("标记刚才") { rec.addBookmark(); destination = .recent }
            } else {
                Button("口述速记") { rec.beginTalk(source: .memo) }
            }
            Button("日语急救") { rec.beginTalk(source: .jpRescue) }
            Button("查记忆") { rec.beginTalk(source: .memoryLookup) }
            Button("设置") { settings = true }
        }
        .background(Color.black)
        .sheet(isPresented: $settings) {
            NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    Button { choosingFace = true } label: {
                        HStack {
                            Text("表盘")
                            Spacer()
                            Text((WatchFaceStyle(rawValue: faceStyleRaw) ?? .modular).title)
                                .foregroundStyle(.secondary)
                            Image(systemName: "chevron.right").font(.caption2)
                        }
                    }
                    Toggle("抬腕即说", isOn: $talk.autoRaiseEnabled)
                    Toggle("耳机播报", isOn: $speaker.autoSpeakOnHeadphones)
                    recordingFooterSection
                    #if DEBUG
                    FrontmostDiagnostics(rec: rec)
                    #endif
                }
            }.navigationDestination(isPresented: $choosingFace) { faceList }
            }
        }
        .onChange(of: settings) { _, shown in if !shown { choosingFace = false } }
        .onChange(of: talk.phase) { _, _ in
            if talk.isCapturing { settings = false; expanded = false }
            updateMetering()
        }
        .onChange(of: isVisible, initial: true) { _, visible in
            if !visible { expanded = false; settings = false }
            updateMetering()
        }
        .onChange(of: isLuminanceReduced) { _, dimmed in
            if dimmed { settings = false; choices = false }
            updateMetering()
        }
        .onChange(of: scenePhase) { _, _ in updateMetering() }
        .onChange(of: rec.herLatestReply) { _, _ in expanded = false }
    }

    // MARK: - 1. 虹夏对讲卡

    private var talkCard: some View {
        VStack(alignment: .leading, spacing: 8) {
            // 统一真语音对讲：无论 24h 录音开或关，均走 16kHz 真实录音 + 中文/日文/英文识别（彻底移除无中文的 watchOS 听写框）
            switch talk.phase {
            case .capturing(let src):
                let captureLabel: String = {
                    switch src {
                    case .memo: return "保存速记"
                    case .jpRescue: return "日语急救 · 说完了"
                    case .memoryLookup: return "查记忆 · 说完了"
                    case .raiseToSpeak, .manualTalk: return "说完了"
                    }
                }()
                HStack(spacing: 6) {
                    Button {
                        talk.finishCapture()
                    } label: {
                        HStack(spacing: 5) {
                            Image(systemName: "waveform")
                                .font(.system(size: 13, weight: .bold))
                            Text(captureLabel)
                                .font(.system(size: 13.5, weight: .semibold))
                                .lineLimit(1)
                        }
                        .foregroundStyle(WatchFacePalette.amberInk)
                        .frame(maxWidth: .infinity, minHeight: 44)
                        .background(WatchFacePalette.amber, in: Capsule())
                    }
                    .buttonStyle(.plain)

                    Button {
                        talk.cancelCapture()
                    } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(WatchFacePalette.bone)
                            .frame(width: 44, height: 44)
                            .background(WatchFacePalette.surfaceMuted, in: Circle())
                    }
                    .buttonStyle(.plain)
                }
            case .sending:
                HStack(spacing: 6) {
                    ProgressView().tint(WatchFacePalette.amber)
                    Text(rec.lastQuickNoteStatus ?? "正在发送…")
                        .font(.system(size: 14, weight: .medium))
                        .foregroundStyle(WatchFacePalette.amber)
                }
                .frame(maxWidth: .infinity, minHeight: 44)
                .background(WatchFacePalette.surfaceMuted, in: Capsule())
            case .idle, .armed:
                Button {
                    rec.beginTalk(source: .manualTalk)
                } label: {
                    HStack(spacing: 6) {
                        Image(systemName: "mic.fill")
                            .font(.system(size: 13, weight: .semibold))
                        Text(talk.phase == .armed ? "直接开口即可…" : "跟虹夏说")
                            .font(.system(size: 14.5, weight: .semibold))
                            .lineLimit(1)
                    }
                    .foregroundStyle(WatchFacePalette.amberInk)
                    .frame(maxWidth: .infinity, minHeight: 44)
                    .background(WatchFacePalette.amber, in: Capsule())
                }
                .buttonStyle(.plain)

            }

        }
    }

    // MARK: - 2. 专注 & 出门节拍器

    @ViewBuilder
    private var focusSection: some View {
        if rec.activeFocus != nil && isVisible && !isLuminanceReduced {
            TimelineView(.periodic(from: .now, by: 1.0)) { context in
                focusCard(now: context.date)
            }
        } else {
            focusCard(now: Date())
        }
    }

    private func focusCard(now: Date) -> some View {
        VStack(alignment: .leading, spacing: 7) {
            if let focus = rec.activeFocus, focus.targetAt > now.timeIntervalSince1970 {
                let rem = max(0, Int((focus.targetAt - now.timeIntervalSince1970).rounded(.up)))
                HStack(alignment: .center) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(focus.title)
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(WatchFacePalette.bone)
                            .lineLimit(1)
                        Text(String(format: "%02d:%02d", rem / 60, rem % 60))
                            .font(.system(size: 22, weight: .bold, design: .rounded).monospacedDigit())
                            .foregroundStyle(WatchFacePalette.amber)
                    }
                    Spacer()
                    Button("收尾") {
                        rec.endFocus()
                    }
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(WatchFacePalette.bone)
                    .padding(.horizontal, 12)
                    .frame(height: 44)
                    .background(WatchFacePalette.surfaceMuted, in: Capsule())
                    .buttonStyle(.plain)
                }

            }
        }
    }

    // MARK: - 3. 腕上 1 秒拍板

    private func decisionCard(_ card: WatchDecisionCard) -> some View {
        VStack(alignment: .leading, spacing: 7) {
            Text("待你拍板")
                .font(.system(size: 11.5, weight: .semibold))
                .foregroundStyle(WatchFacePalette.amber)
            Text(card.title)
                .font(.system(size: 14, weight: .semibold))
                .foregroundStyle(WatchFacePalette.bone)
                .lineLimit(2)
            if !card.detail.isEmpty {
                Text(card.detail)
                    .font(.system(size: 12))
                    .foregroundStyle(WatchFacePalette.inkMuted)
                    .lineLimit(2)
            }
            if card.kind == "draft" || card.kind == "handoff" {
                Text("请在手机查看全文并确认").font(.footnote)
            } else {
                VStack(spacing: 6) {
                    Button(card.confirmLabel.isEmpty ? "确认" : card.confirmLabel) {
                        rec.triggerDecisionAction(card, approve: true)
                    }.tint(WatchFacePalette.amber)
                    Button(card.secondaryLabel.isEmpty ? "留电脑" : card.secondaryLabel) {
                        rec.triggerDecisionAction(card, approve: false)
                    }
                }
            }
        }

    }

    // MARK: - 6. 底部收纳：24h 录音状态与书签

    @ViewBuilder
    private var recordingFooterSection: some View {
        if rec.isRecording && isVisible && !isLuminanceReduced {
            TimelineView(.periodic(from: .now, by: 1.0)) { context in
                recordingFooter(now: context.date)
            }
        } else {
            recordingFooter(now: Date())
        }
    }

    private func recordingFooter(now: Date) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Circle()
                    .fill(rec.isRecording ? WatchFacePalette.amber : WatchFacePalette.inkMuted.opacity(0.5))
                    .frame(width: 7, height: 7)
                Text(rec.isRecording ? "24h 录音中 · \(WatchComplicationStore.formatElapsed(since: rec.since, now: now))" : "未在录音（长按表盘开）")
                    .font(.system(size: 12, weight: .medium).monospacedDigit())
                    .foregroundStyle(WatchFacePalette.inkSecondary)
                Spacer()
            }

            if rec.isRecording {
                Button {
                    rec.addBookmark(playHaptic: true)
                } label: {
                    HStack(spacing: 5) {
                        HakoniwaFourPointStar()
                            .fill(WatchFacePalette.amber)
                            .frame(width: 10, height: 10)
                        Text(rec.currentBookmarksCount > 0 ? "标记重点 · 已标 \(rec.currentBookmarksCount)" : "标记此刻重点")
                            .font(.system(size: 13, weight: .medium))
                    }
                    .foregroundStyle(WatchFacePalette.bone)
                    .frame(maxWidth: .infinity, minHeight: 44)
                    .background(WatchFacePalette.surfaceMuted, in: Capsule())
                }
                .buttonStyle(.plain)
            }

            Text("今日已传 \(rec.sentTodayCount) 段 · 待传 \(rec.pendingTransfers) · \(direct.isConfigured ? "直连云端就绪" : "待打开手机同步一次")")
                .font(.system(size: 11.5).monospacedDigit())
                .foregroundStyle(WatchFacePalette.inkMuted)

            Text("延长显示：设置 → 通用 → 返回表盘 → 箱庭 → 1 小时后")
                .font(.system(size: 10.5))
                .foregroundStyle(WatchFacePalette.inkMuted.opacity(0.75))
                .fixedSize(horizontal: false, vertical: true)

            if let err = rec.error {
                Text(err)
                    .font(.system(size: 12))
                    .foregroundStyle(WatchFacePalette.errorCoral)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(.top, 4)
    }

    private func updateMetering() {
        rec.setMeteringActive(isVisible && talk.isCapturing && !isLuminanceReduced && scenePhase == .active)
    }
}

#if DEBUG
private struct FrontmostDiagnostics: View {
    let rec: WatchRecorder
    @AppStorage(WatchRecorder.probeKey) private var enabled = false
    @State private var events: [String] = []
    @State private var showing = false

    var body: some View {
        Toggle("前台测试", isOn: $enabled)
            .onChange(of: enabled) { _, on in
                if on {
                    UserDefaults.standard.removeObject(forKey: WatchRecorder.eventsKey)
                    rec.traceScreen(rec.raiseToSpeak.autoRaiseEnabled ? "开始·抬腕开" : "开始·抬腕关")
                }
            }
        Button("查看记录") {
            events = UserDefaults.standard.stringArray(forKey: WatchRecorder.eventsKey) ?? []
            showing = true
        }
        .sheet(isPresented: $showing) {
            List {
                ForEach(events.indices.reversed(), id: \.self) { i in
                    Text(events[i]).font(.caption2.monospacedDigit())
                }
                Button("清除记录", role: .destructive) {
                    enabled = false
                    UserDefaults.standard.removeObject(forKey: WatchRecorder.eventsKey)
                    showing = false
                }
            }
        }
    }
}
#endif
